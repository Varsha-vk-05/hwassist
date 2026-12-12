"""The agent loop: user question -> (LLM picks tools -> we validate+run them -> results back) -> answer."""
from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional

from .config import Settings
from .llm import Backend, BackendError, Message
from .prompts import build_system_prompt
from .tools import ToolRegistry

EventHook = Callable[[str, Dict[str, Any]], None]


class Agent:
    def __init__(self, backend: Backend, registry: ToolRegistry, settings: Optional[Settings] = None,
                 on_event: Optional[EventHook] = None):
        self.backend = backend
        self.registry = registry
        self.settings = settings or registry.settings
        self.on_event = on_event or (lambda kind, payload: None)
        self.messages: List[Message] = []
        self.system = build_system_prompt(registry)

    def reset(self) -> None:
        self.messages.clear()
        self.registry.clear_cache()

    # keep memory bounded without ever starting the history in the middle of a tool exchange
    def _trim(self) -> None:
        limit = self.settings.max_history_messages
        while len(self.messages) > limit:
            self.messages.pop(0)
        while self.messages and self.messages[0]["role"] != "user":
            self.messages.pop(0)

    def _tool_content(self, result: Dict[str, Any]) -> str:
        text = json.dumps(result, separators=(",", ":"), default=str)
        cap = self.settings.max_tool_result_chars
        if len(text) > cap:
            text = json.dumps({"status": "error", "error": "result_too_large",
                               "message": "Tool output was too large to process.",
                               "partial_summary": str(result.get("summary", ""))[:500]})
        return text

    def ask(self, question: str) -> str:
        self.messages.append({"role": "user", "content": question})
        self._trim()
        schemas = self.registry.schemas()
        for _ in range(self.settings.max_agent_steps):
            try:
                turn = self.backend.chat(self.system, self.messages, schemas)
            except BackendError as exc:
                self.messages.pop()  # don't keep a dangling unanswered question
                return f"[model error] {exc}"
            self.messages.append({
                "role": "assistant", "content": turn.text,
                "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in turn.tool_calls],
            })
            if not turn.tool_calls:
                return turn.text or "I couldn't produce an answer."
            for call in turn.tool_calls:
                self.on_event("tool_call", {"name": call.name, "arguments": call.arguments})
                result, cached = self.registry.call(call.name, call.arguments)
                self.on_event("tool_result", {"name": call.name, "status": result.get("status"),
                                              "error": result.get("error"), "cached": cached})
                self.messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name,
                                      "content": self._tool_content(result)})
        return ("I wasn't able to finish gathering the information for that question. "
                "Please try rephrasing it.")
