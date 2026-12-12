"""Central settings. Everything can be overridden with environment variables or CLI flags."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

DEFAULT_MODELS = {
    "ollama": "qwen2.5:7b",
    "anthropic": "claude-haiku-5-5",
    "rules": "keyword-router",
}


def _normalize_host(host: str) -> str:
    host = host.strip()
    if not host.startswith(("http://", "https://")):
        host = "http://" + host
    return host.rstrip("/")


def default_audit_path() -> Path:
    base = os.getenv("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "hwassist" / "audit.log"


@dataclass
class Settings:
    backend: str = field(default_factory=lambda: os.getenv("HWASSIST_BACKEND", "ollama"))
    model: Optional[str] = field(default_factory=lambda: os.getenv("HWASSIST_MODEL"))
    ollama_host: str = field(
        default_factory=lambda: _normalize_host(os.getenv("OLLAMA_HOST", "127.0.0.1:11434"))
    )
    # Command execution limits
    command_timeout: float = 8.0
    max_output_bytes: int = 1_000_000
    allow_sudo: bool = True
    # Agent loop limits
    max_agent_steps: int = 6
    max_history_messages: int = 40
    max_tool_result_chars: int = 8000
    audit_log_path: Path = field(default_factory=default_audit_path)

    def resolved_model(self) -> str:
        return self.model or DEFAULT_MODELS.get(self.backend, "unknown")
