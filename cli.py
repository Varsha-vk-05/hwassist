"""Command-line interface: interactive chat, one-shot mode and a self-diagnosis (--doctor)."""
from __future__ import annotations

import argparse
import sys
from typing import Any, Dict, List, Optional

from . import __version__, audit
from .agent import Agent
from .config import DEFAULT_MODELS, Settings
from .executor import run_command
from .llm import BackendError, make_backend
from .tools import ToolRegistry, build_registry

_USE_COLOR = sys.stdout.isatty()


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _USE_COLOR else text


def doctor(settings: Settings, registry: ToolRegistry) -> int:
    print(f"hwassist {__version__} - system check\n")
    print("Tools:")
    for t in registry.available:
        print(f"  [ok]      {t.name}")
    for t in registry.unavailable:
        print(f"  [missing] {t.name}: {t.unavailable_reason}")
    print("\nPrivileged access (needed for RAM slot / max-capacity info):")
    if any(t.name == "get_memory_slots" for t in registry.available):
        res = run_command("dmidecode_memory", settings)
        if res.ok:
            print("  [ok]      `sudo -n dmidecode -t memory` works without a password")
        else:
            print(f"  [limited] {res.message}")
    else:
        print("  [missing] dmidecode is not installed")
    print(f"\nModel backend: {settings.backend} ({settings.resolved_model()})")
    try:
        backend = make_backend(settings)
        ok, msg = backend.healthcheck()
        print(f"  [{'ok' if ok else 'problem'}]  {msg}")
        if backend.sends_data_off_machine:
            print("  [privacy] this backend sends hardware data to a cloud API")
        else:
            print("  [privacy] all processing stays on this machine")
    except BackendError as exc:
        print(f"  [problem] {exc}")
    return 0


def _event_printer(show: bool):
    def hook(kind: str, payload: Dict[str, Any]) -> None:
        if not show:
            return
        if kind == "tool_call":
            print(_c("2", f"  -> tool: {payload['name']}({payload['arguments'] or ''})"))
        elif kind == "tool_result":
            tag = "cached" if payload.get("cached") else payload.get("status")
            err = f" [{payload['error']}]" if payload.get("error") else ""
            print(_c("2", f"  <- {payload['name']}: {tag}{err}"))
    return hook


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="hwassist", description="Ask questions about this Linux machine's hardware.")
    ap.add_argument("--backend", choices=["ollama", "anthropic", "rules"], help="LLM backend (default: ollama)")
    ap.add_argument("--model", help=f"model name (defaults: {DEFAULT_MODELS})")
    ap.add_argument("--ask", metavar="QUESTION", help="answer one question and exit")
    ap.add_argument("--show-tools", action="store_true", help="print which tools the model calls")
    ap.add_argument("--no-sudo", action="store_true", help="never attempt privileged commands")
    ap.add_argument("--doctor", action="store_true", help="check tools, privileges and the model backend")
    ap.add_argument("--version", action="version", version=f"hwassist {__version__}")
    args = ap.parse_args(argv)

    if sys.platform != "linux":
        print("hwassist only supports Linux.", file=sys.stderr)
        return 2

    settings = Settings()
    if args.backend:
        settings.backend = args.backend
    if args.model:
        settings.model = args.model
    if args.no_sudo:
        settings.allow_sudo = False
    audit.configure(settings.audit_log_path)

    registry = build_registry(settings)
    if args.doctor:
        return doctor(settings, registry)

    try:
        backend = make_backend(settings)
    except BackendError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    agent = Agent(backend, registry, settings, on_event=_event_printer(args.show_tools))

    if args.ask:
        print(agent.ask(args.ask))
        return 0

    try:
        import readline  # noqa: F401  (line editing / history in the prompt)
    except ImportError:
        pass
    print(f"hwassist {__version__} - backend: {backend.name} ({settings.resolved_model()})")
    if backend.sends_data_off_machine:
        print(_c("33", "Note: this backend sends hardware details to a cloud API. "
                       "Use --backend ollama to keep everything local."))
    print("Ask about this machine's hardware. Commands: /tools  /reset  /quit\n")
    while True:
        try:
            q = input(_c("1;36", "you> ")).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not q:
            continue
        if q in ("/quit", "/exit", "quit", "exit"):
            return 0
        if q == "/reset":
            agent.reset()
            print("Conversation cleared.")
            continue
        if q == "/tools":
            for t in registry.available:
                print(f"  {t.name}{'  (needs root access)' if t.needs_root else ''}")
            continue
        print(_c("1;32", "hw> ") + agent.ask(q) + "\n")
