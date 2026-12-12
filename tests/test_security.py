"""Tests for the safety properties the assignment calls out: read-only, allow-listed, no shell."""
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from hwassist import executor
from hwassist.config import Settings
from hwassist.tools import (Tool, ToolArgumentError, ToolRegistry, build_registry, sanitize, validate_args)

PKG = Path(executor.__file__).parent
SCHEMA = {"type": "object", "additionalProperties": False, "properties": {
    "device": {"type": "string", "pattern": r"[A-Za-z0-9]{1,32}"},
    "flag": {"type": "boolean"}}}


def test_source_never_uses_shell_or_dangerous_calls():
    banned = [r"shell\s*=\s*True", r"os\.system", r"os\.popen", r"\beval\(", r"\bexec\(", r"shell=1"]
    for py in PKG.glob("*.py"):
        text = py.read_text()
        for pat in banned:
            assert not re.search(pat, text), f"{py.name} contains {pat}"


def test_every_allowed_command_is_a_fixed_argv_without_shell_metacharacters():
    for key, spec in executor.ALLOWED_COMMANDS.items():
        for part in (spec.binary, *spec.args):
            assert not re.search(r"[;&|`$<>\n]", part), (key, part)


def test_only_dmidecode_is_privileged():
    assert [k for k, s in executor.ALLOWED_COMMANDS.items() if s.needs_root] == ["dmidecode_memory"]


def test_unknown_command_key_is_refused():
    r = executor.run_command("lscpu; rm -rf /")
    assert not r.ok and "not allow-listed" in r.message


def test_unknown_tool_is_refused_not_executed():
    reg = build_registry()
    result, _ = reg.call("run_command", {"cmd": "rm -rf /"})
    assert result["error"] == "unknown_tool"


@pytest.mark.parametrize("bad", [
    {"device": "sda; rm -rf /"}, {"device": "../../etc/passwd"}, {"device": "a" * 100},
    {"device": 5}, {"extra": 1}, {"flag": "maybe"}, "not a dict",
])
def test_argument_validation_rejects(bad):
    with pytest.raises(ToolArgumentError):
        validate_args(SCHEMA, bad)


def test_argument_validation_accepts_and_normalises():
    assert validate_args(SCHEMA, {"device": "nvme0n1", "flag": "true"}) == {"device": "nvme0n1", "flag": True}
    assert validate_args(SCHEMA, {"device": None}) == {}


def test_model_supplied_device_never_reaches_a_command():
    reg = build_registry()
    result, _ = reg.call("get_storage_devices", {"device": "sda;reboot"})
    assert result["error"] == "invalid_arguments"


def test_sanitize_strips_control_characters_and_caps_length():
    assert sanitize("ok\x1b[31m\x00evil") == "ok[31mevil"
    assert len(sanitize("x" * 5000)) == 300


def _fake_run(returncode, stderr="", stdout=""):
    def run(argv, **kw):
        assert kw["shell"] is False and kw["stdin"] == subprocess.DEVNULL
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)
    return run


def test_privileged_command_uses_sudo_n_and_absolute_path(monkeypatch):
    seen = {}

    def run(argv, **kw):
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, stdout="x", stderr="")

    monkeypatch.setattr(executor, "resolve_binary", lambda n: f"/usr/sbin/{n}")
    monkeypatch.setattr(executor.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(executor.subprocess, "run", run)
    assert executor.run_command("dmidecode_memory").ok
    assert seen["argv"] == ["/usr/sbin/sudo", "-n", "/usr/sbin/dmidecode", "-t", "memory"]


def test_sudo_password_required_becomes_needs_privilege(monkeypatch):
    monkeypatch.setattr(executor, "resolve_binary", lambda n: f"/usr/sbin/{n}")
    monkeypatch.setattr(executor.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(executor.subprocess, "run", _fake_run(1, "sudo: a password is required"))
    r = executor.run_command("dmidecode_memory")
    assert r.error == "needs_privilege" and "install_sudoers" in r.message


def test_no_sudo_flag_never_attempts_privilege(monkeypatch):
    monkeypatch.setattr(executor, "resolve_binary", lambda n: f"/usr/sbin/{n}")
    monkeypatch.setattr(executor.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(executor.subprocess, "run", lambda *a, **k: pytest.fail("must not execute"))
    assert executor.run_command("dmidecode_memory", Settings(allow_sudo=False)).error == "needs_privilege"


def test_missing_binary_and_timeout(monkeypatch):
    monkeypatch.setattr(executor, "resolve_binary", lambda n: None)
    assert executor.run_command("lscpu_json").error == "missing_tool"
    monkeypatch.setattr(executor, "resolve_binary", lambda n: f"/usr/bin/{n}")

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("x", 1)

    monkeypatch.setattr(executor.subprocess, "run", boom)
    assert executor.run_command("lscpu_json").error == "timeout"


def test_memory_slots_error_includes_honest_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(executor, "resolve_binary", lambda n: f"/usr/sbin/{n}")
    monkeypatch.setattr(executor.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(executor.subprocess, "run", _fake_run(1, "sudo: a password is required"))
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "meminfo").write_text("MemTotal: 8000000 kB\nMemAvailable: 4000000 kB\n")
    from hwassist import tools
    monkeypatch.setattr(tools, "is_available", lambda k: True)
    reg = build_registry(proc_root=proc)
    result, _ = reg.call("get_memory_slots", {})
    assert result["status"] == "error" and result["error"] == "needs_privilege"
    assert "fallback" in result and "slot" in result["fallback"]["note"].lower()
