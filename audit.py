"""Append-only JSONL audit log of every tool / command execution (who ran what, when, outcome)."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, Optional

_path: Optional[Path] = None


def configure(path: Optional[Path]) -> None:
    global _path
    _path = path


def log_event(event: Dict[str, Any]) -> None:
    """Best-effort: auditing must never crash the assistant."""
    if _path is None:
        return
    try:
        _path.parent.mkdir(parents=True, exist_ok=True)
        record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **event}
        with _path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, default=str) + "\n")
    except OSError:
        pass
