"""LLM backends. All backends share one tiny interface so the agent loop is model-agnostic.

Internal message format (neutral):
  {"role": "user", "content": str}
  {"role": "assistant", "content": str, "tool_calls": [{"id", "name", "arguments"}]}
  {"role": "tool", "tool_call_id": str, "name": str, "content": str(JSON)}
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .config import Settings

Message = Dict[str, Any]


class BackendError(RuntimeError):
    """A user-presentable problem talking to the model."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: Dict[str, Any]


@dataclass
class AssistantTurn:
    text: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)


class Backend:
    name = "base"
    sends_data_off_machine = False

    def chat(self, system: str, messages: List[Message], tools: List[Dict[str, Any]]) -> AssistantTurn:
        raise NotImplementedError

    def healthcheck(self) -> Tuple[bool, str]:
        return True, "ok"


# ----------------------------------------------------------------------------- Ollama (local, private)
class OllamaBackend(Backend):
    name = "ollama"

    def __init__(self, settings: Settings):
        self.host = settings.ollama_host
        self.model = settings.resolved_model()

    def _post(self, path: str, payload: Dict[str, Any], timeout: float = 180) -> Dict[str, Any]:
        req = urllib.request.Request(
            self.host + path, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (fixed local URL)
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")[:300]
            if exc.code == 404:
                raise BackendError(f"Model {self.model!r} not found in Ollama. Run: ollama pull {self.model}")
            if "does not support tools" in body:
                raise BackendError(f"Model {self.model!r} does not support tool calling. "
                                   "Try qwen2.5:7b or llama3.1:8b.")
            raise BackendError(f"Ollama returned HTTP {exc.code}: {body}")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise BackendError(f"Cannot reach Ollama at {self.host} ({exc}). "
                               "Is it running? Start it with: ollama serve")

    @staticmethod
    def _convert(system: str, messages: List[Message]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "assistant" and m.get("tool_calls"):
                out.append({"role": "assistant", "content": m.get("content", ""),
                            "tool_calls": [{"function": {"name": c["name"], "arguments": c["arguments"]}}
                                           for c in m["tool_calls"]]})
            elif m["role"] == "tool":
                out.append({"role": "tool", "tool_name": m["name"], "content": m["content"]})
            else:
                out.append({"role": m["role"], "content": m.get("content", "")})
        return out

    def chat(self, system, messages, tools):
        payload = {
            "model": self.model,
            "messages": self._convert(system, messages),
            "tools": [{"type": "function", "function": t} for t in tools],
            "stream": False,
            "options": {"temperature": 0},
        }
        msg = self._post("/api/chat", payload).get("message", {})
        calls: List[ToolCall] = []
        for c in msg.get("tool_calls") or []:
            fn = c.get("function", {})
            args = fn.get("arguments", {})
            if isinstance(args, str):  # some models return arguments as a JSON string
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            calls.append(ToolCall(id=f"call_{uuid.uuid4().hex[:8]}", name=str(fn.get("name", "")),
                                  arguments=args if isinstance(args, dict) else {}))
        return AssistantTurn(text=(msg.get("content") or "").strip(), tool_calls=calls)

    def healthcheck(self) -> Tuple[bool, str]:
        try:
            with urllib.request.urlopen(self.host + "/api/tags", timeout=5) as resp:  # noqa: S310
                names = [m.get("name", "") for m in json.load(resp).get("models", [])]
        except Exception as exc:  # noqa: BLE001
            return False, f"Ollama not reachable at {self.host}: {exc}"
        if not any(n == self.model or n.split(":")[0] == self.model.split(":")[0] and ":" not in self.model
                   for n in names):
            return False, f"Ollama is running but model {self.model!r} is not pulled (ollama pull {self.model}). " \
                          f"Installed: {', '.join(names) or 'none'}"
        return True, f"Ollama reachable, model {self.model} installed"


# ----------------------------------------------------------------------------- Anthropic (cloud, optional)
class AnthropicBackend(Backend):
    name = "anthropic"
    sends_data_off_machine = True

    def __init__(self, settings: Settings):
        self.model = settings.resolved_model()
        try:
            import anthropic  # lazy: the project has zero required dependencies
        except ImportError:
            raise BackendError("The 'anthropic' package is not installed. Run: pip install anthropic")
        if not os.getenv("ANTHROPIC_API_KEY"):
            raise BackendError("ANTHROPIC_API_KEY is not set.")
        self._anthropic = anthropic
        self._client = anthropic.Anthropic()

    @staticmethod
    def _convert(messages: List[Message]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                blocks: List[Dict[str, Any]] = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                for c in m.get("tool_calls", []):
                    blocks.append({"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["arguments"]})
                if blocks:
                    out.append({"role": "assistant", "content": blocks})
            elif m["role"] == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                prev = out[-1] if out else None
                if prev and prev["role"] == "user" and isinstance(prev["content"], list) \
                        and prev["content"] and prev["content"][0].get("type") == "tool_result":
                    prev["content"].append(block)  # all results for one turn go in one user message
                else:
                    out.append({"role": "user", "content": [block]})
        return out

    def chat(self, system, messages, tools):
        try:
            resp = self._client.messages.create(
                model=self.model, max_tokens=1024, system=system,
                tools=[{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                       for t in tools],
                messages=self._convert(messages))
        except self._anthropic.APIError as exc:
            raise BackendError(f"Anthropic API error: {getattr(exc, 'message', exc)}")
        text, calls = [], []
        for block in resp.content:
            if block.type == "text":
                text.append(block.text)
            elif block.type == "tool_use":
                calls.append(ToolCall(id=block.id, name=block.name, arguments=dict(block.input or {})))
        return AssistantTurn(text="".join(text).strip(), tool_calls=calls)

    def healthcheck(self) -> Tuple[bool, str]:
        return True, f"Anthropic client configured, model {self.model} (data is sent to the API)"


# ----------------------------------------------------------------------------- rules (no LLM at all)
_RULES: List[Tuple[Tuple[str, ...], List[str]]] = [
    (("upgrade", "slot", "dimm", "ddr", "max ram", "maximum", "add more", "add ram", "expand"),
     ["get_memory_slots"]),
    (("ram", "memory"), ["get_memory_usage"]),
    (("cpu", "processor", "core", "thread", "clock"), ["get_cpu_info"]),
    (("ssd", "nvme", "disk", "drive", "storage", "hdd", "partition"), ["get_storage_devices"]),
    (("gpu", "graphics", "video card", "nvidia", "vram"), ["get_gpu_info"]),
    (("battery", "charge", "cycle"), ["get_battery_info"]),
    (("wifi", "wi-fi", "ethernet", "network", "wireless"), ["get_network_adapters"]),
    (("os", "kernel", "distro", "bios", "model", "laptop", "motherboard", "machine", "uefi"),
     ["get_system_overview"]),
]


class RulesBackend(Backend):
    """Deterministic keyword router + template answers. Needs no model; used for tests,
    for the demo when no LLM is installed, and as a baseline in the evaluation."""

    name = "rules"

    def chat(self, system, messages, tools):
        available = {t["name"] for t in tools}
        last = messages[-1]
        if last["role"] == "user":
            text = last["content"].lower()
            chosen: List[str] = []
            wanted_but_missing: List[str] = []
            for words, names in _RULES:
                if any(w in text for w in words):
                    chosen += [n for n in names if n in available and n not in chosen]
                    wanted_but_missing += [n for n in names if n not in available]
                    if names == ["get_memory_slots"]:
                        break  # an upgrade question is fully answered by the slots tool
            if not chosen and wanted_but_missing:
                return AssistantTurn(
                    text="I can't check that on this machine because a required system tool is "
                         "not installed (" + ", ".join(wanted_but_missing) + "). "
                         "Run `hwassist --doctor` to see what is missing.")
            if not chosen:
                return AssistantTurn(
                    text="I can answer questions about this machine's CPU, RAM, storage, GPU, "
                         "battery, network adapters and system model. Try: \"How much RAM do I have?\"")
            return AssistantTurn(tool_calls=[ToolCall(f"call_{i}", n, {}) for i, n in enumerate(chosen)])
        # tool results are in: compose an answer from the pre-computed summaries
        lines: List[str] = []
        for m in reversed(messages):
            if m["role"] != "tool":
                break
            try:
                data = json.loads(m["content"])
            except json.JSONDecodeError:
                continue
            if data.get("status") == "ok":
                lines.insert(0, str(data.get("summary", "No details available.")))
            else:
                msg = data.get("message", "unknown error")
                fb = data.get("fallback")
                extra = f" (I can only tell you: {fb['usable_ram']} usable RAM.)" if fb else ""
                lines.insert(0, f"I couldn't determine that: {msg}{extra}")
        return AssistantTurn(text="\n".join(lines))


def make_backend(settings: Settings) -> Backend:
    if settings.backend == "ollama":
        return OllamaBackend(settings)
    if settings.backend == "anthropic":
        return AnthropicBackend(settings)
    if settings.backend == "rules":
        return RulesBackend()
    raise BackendError(f"Unknown backend {settings.backend!r} (choose ollama, anthropic or rules).")
