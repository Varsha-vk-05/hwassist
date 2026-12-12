"""Safe command execution.

Security model (the part interviewers care about):

1. The LLM never produces a command string. It can only name a *tool*; each tool maps to
   one or more keys in ALLOWED_COMMANDS, which are fixed argv lists defined in this file.
2. Commands run with shell=False (no /bin/sh, so no ;, &&, |, $(), globbing, redirection).
3. Binaries are resolved only from fixed system directories, never from $PATH, so a
   poisoned PATH cannot substitute a different binary.
4. The environment is replaced with a minimal one (LC_ALL=C for stable output).
5. Every command has a timeout, an output-size cap and stdin=/dev/null.
6. The only privileged command is `dmidecode -t memory`, run as `sudo -n <abs path> -t memory`,
   which matches a single sudoers rule (scripts/install_sudoers.sh). The app itself never
   runs as root and never prompts for a password.
7. Every execution is written to an audit log.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from . import audit
from .config import Settings

# Order matters: the sudoers installer resolves binaries with the same order.
SYSTEM_DIRS: Tuple[str, ...] = ("/usr/sbin", "/usr/bin", "/sbin", "/bin")
_SAFE_ENV = {"LC_ALL": "C", "LANG": "C", "PATH": ":".join(SYSTEM_DIRS)}


@dataclass(frozen=True)
class CommandSpec:
    binary: str
    args: Tuple[str, ...] = ()
    needs_root: bool = False


# The complete list of things this program is able to execute. Nothing else, ever.
ALLOWED_COMMANDS: Dict[str, CommandSpec] = {
    "lscpu_json": CommandSpec("lscpu", ("-J",)),
    "lscpu_text": CommandSpec("lscpu"),
    "free": CommandSpec("free", ("-b",)),
    "lsblk": CommandSpec(
        "lsblk", ("-J", "-b", "-o", "NAME,SIZE,TYPE,MOUNTPOINT,FSTYPE,MODEL,ROTA,TRAN,RM")
    ),
    "lspci": CommandSpec("lspci", ("-mm",)),
    "dmidecode_memory": CommandSpec("dmidecode", ("-t", "memory"), needs_root=True),
    "nvidia_smi": CommandSpec(
        "nvidia-smi",
        ("--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"),
    ),
}


@dataclass
class CommandResult:
    ok: bool
    stdout: str = ""
    error: Optional[str] = None  # missing_tool | needs_privilege | timeout | failed
    message: str = ""
    returncode: Optional[int] = None


def resolve_binary(name: str) -> Optional[str]:
    """Find a binary in fixed system directories only (never via $PATH)."""
    return shutil.which(name, path=os.pathsep.join(SYSTEM_DIRS))


def is_available(command_key: str) -> bool:
    spec = ALLOWED_COMMANDS.get(command_key)
    return bool(spec and resolve_binary(spec.binary))


_SUDO_DENIED_HINTS = (
    "a password is required",
    "a terminal is required",
    "may not run sudo",
    "is not allowed to execute",
    "not in the sudoers",
    "sorry, user",
)
_NEEDS_ROOT_MSG = (
    "This information needs root access, and passwordless access has not been set up. "
    "Run `sudo scripts/install_sudoers.sh` once to allow exactly one read-only command "
    "(`dmidecode -t memory`), or re-run with sudo."
)


def run_command(key: str, settings: Optional[Settings] = None) -> CommandResult:
    settings = settings or Settings()
    spec = ALLOWED_COMMANDS.get(key)
    if spec is None:
        # Defence in depth: callers only pass constants, but refuse anyway.
        audit.log_event({"event": "command_rejected", "key": key})
        return CommandResult(False, error="failed", message=f"Command {key!r} is not allow-listed.")

    path = resolve_binary(spec.binary)
    if path is None:
        return CommandResult(False, error="missing_tool", message=f"`{spec.binary}` is not installed.")

    argv = [path, *spec.args]
    if spec.needs_root and os.geteuid() != 0:
        sudo = resolve_binary("sudo")
        if not settings.allow_sudo or sudo is None:
            return CommandResult(False, error="needs_privilege", message=_NEEDS_ROOT_MSG)
        argv = [sudo, "-n", *argv]  # -n: never prompt; fail fast instead of hanging

    try:
        proc = subprocess.run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=settings.command_timeout,
            env=_SAFE_ENV,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired:
        audit.log_event({"event": "command", "key": key, "argv": argv, "outcome": "timeout"})
        return CommandResult(False, error="timeout", message=f"`{spec.binary}` timed out.")
    except OSError as exc:
        audit.log_event({"event": "command", "key": key, "argv": argv, "outcome": f"oserror:{exc.errno}"})
        return CommandResult(False, error="failed", message=f"Could not execute `{spec.binary}`.")

    stdout = proc.stdout[: settings.max_output_bytes]
    stderr = (proc.stderr or "").lower()
    audit.log_event({"event": "command", "key": key, "argv": argv, "rc": proc.returncode})

    if proc.returncode != 0:
        if spec.needs_root and (
            any(h in stderr for h in _SUDO_DENIED_HINTS) or "permission denied" in stderr
        ):
            return CommandResult(False, error="needs_privilege", message=_NEEDS_ROOT_MSG,
                                 returncode=proc.returncode)
        return CommandResult(
            False, stdout=stdout, error="failed",
            message=f"`{spec.binary}` exited with status {proc.returncode}.",
            returncode=proc.returncode,
        )
    return CommandResult(True, stdout=stdout, returncode=0)
