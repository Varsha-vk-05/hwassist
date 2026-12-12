"""Tool registry: the only interface between the LLM and the machine.

Each Tool has a JSON-schema for its arguments. Arguments are validated against that schema
in code (types, enums, regex, no unknown keys) before any handler runs, and handler output
is sanitised before it is handed back to the model.
"""
from __future__ import annotations

import json
import platform
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import audit, parsers
from .config import Settings
from .executor import is_available, run_command

JsonDict = Dict[str, Any]


class ToolArgumentError(ValueError):
    pass


# ----------------------------------------------------------------------------- validation
def validate_args(schema: JsonDict, args: Any) -> JsonDict:
    """Validate and normalise model-supplied arguments. Raises ToolArgumentError."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ToolArgumentError("arguments must be a JSON object")
    props: JsonDict = schema.get("properties", {})
    unknown = set(args) - set(props)
    if unknown and not schema.get("additionalProperties", True):
        raise ToolArgumentError(f"unknown argument(s): {', '.join(sorted(map(str, unknown)))}")
    clean: JsonDict = {}
    for key, value in args.items():
        if value is None:  # small models often send null for "unset"
            continue
        spec = props[key]
        typ = spec.get("type")
        if typ == "boolean":
            if isinstance(value, str) and value.lower() in ("true", "false"):
                value = value.lower() == "true"
            if not isinstance(value, bool):
                raise ToolArgumentError(f"{key} must be a boolean")
        elif typ == "string":
            if not isinstance(value, str):
                raise ToolArgumentError(f"{key} must be a string")
            if len(value) > spec.get("maxLength", 64):
                raise ToolArgumentError(f"{key} is too long")
            if "pattern" in spec and not re.fullmatch(spec["pattern"], value):
                raise ToolArgumentError(f"{key} has an invalid format")
            if "enum" in spec and value not in spec["enum"]:
                raise ToolArgumentError(f"{key} must be one of {spec['enum']}")
        else:
            raise ToolArgumentError(f"unsupported schema type for {key}")
        clean[key] = value
    for req in schema.get("required", []):
        if req not in clean:
            raise ToolArgumentError(f"missing required argument: {req}")
    return clean


_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def sanitize(obj: Any) -> Any:
    """Hardware strings (model names etc.) are untrusted: strip control chars, cap length."""
    if isinstance(obj, str):
        return _CTRL.sub("", obj)[:300]
    if isinstance(obj, list):
        return [sanitize(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k)[:100]: sanitize(v) for k, v in obj.items()}
    return obj


def error(code: str, message: str, **extra: Any) -> JsonDict:
    return {"status": "error", "error": code, "message": message, **extra}


# ----------------------------------------------------------------------------- tool + registry
@dataclass
class Tool:
    name: str
    description: str
    handler: Callable[[JsonDict], JsonDict]
    parameters: JsonDict = field(default_factory=lambda: {
        "type": "object", "properties": {}, "additionalProperties": False})
    is_available: Callable[[], bool] = lambda: True
    unavailable_reason: str = ""
    needs_root: bool = False
    cache_ttl: float = 300.0  # seconds; 0 disables caching (for live values)


class ToolRegistry:
    def __init__(self, tools: List[Tool], settings: Optional[Settings] = None):
        self._tools: Dict[str, Tool] = {t.name: t for t in tools}
        self._cache: Dict[Tuple[str, str], Tuple[float, JsonDict]] = {}
        self.settings = settings or Settings()

    @property
    def available(self) -> List[Tool]:
        return [t for t in self._tools.values() if t.is_available()]

    @property
    def unavailable(self) -> List[Tool]:
        return [t for t in self._tools.values() if not t.is_available()]

    def schemas(self) -> List[JsonDict]:
        """Tool definitions handed to the LLM (only tools that can actually run here)."""
        return [{"name": t.name, "description": t.description, "parameters": t.parameters}
                for t in self.available]

    def call(self, name: str, args: Any) -> Tuple[JsonDict, bool]:
        """Execute a tool by name. Returns (result, served_from_cache). Never raises."""
        tool = self._tools.get(name) if isinstance(name, str) else None
        if tool is None:
            audit.log_event({"event": "tool_rejected", "tool": str(name)[:80], "reason": "unknown"})
            return error("unknown_tool", f"There is no tool named {str(name)[:60]!r}. "
                         f"Available tools: {', '.join(t.name for t in self.available)}"), False
        if not tool.is_available():
            return error("tool_unavailable", tool.unavailable_reason or "Tool unavailable on this system."), False
        try:
            clean = validate_args(tool.parameters, args)
        except ToolArgumentError as exc:
            audit.log_event({"event": "tool_rejected", "tool": name, "reason": f"bad_args: {exc}"})
            return error("invalid_arguments", str(exc)), False

        key = (name, json.dumps(clean, sort_keys=True))
        hit = self._cache.get(key)
        if hit and tool.cache_ttl and time.monotonic() - hit[0] < tool.cache_ttl:
            return hit[1], True
        try:
            result = sanitize(tool.handler(clean))
        except Exception as exc:  # a parser bug must never crash the chat
            audit.log_event({"event": "tool_error", "tool": name, "exc": type(exc).__name__})
            return error("internal_error", f"The {name} tool failed unexpectedly."), False
        audit.log_event({"event": "tool_call", "tool": name, "args": clean,
                         "status": result.get("status"), "error": result.get("error")})
        if tool.cache_ttl and result.get("status") == "ok":
            self._cache[key] = (time.monotonic(), result)
        return result, False

    def clear_cache(self) -> None:
        self._cache.clear()


# ----------------------------------------------------------------------------- tool handlers
def build_registry(settings: Optional[Settings] = None,
                   sysfs_root: Path = Path("/sys"), proc_root: Path = Path("/proc")) -> ToolRegistry:
    settings = settings or Settings()

    def _fail(res) -> JsonDict:
        return error(res.error or "failed", res.message)

    # --- system overview -------------------------------------------------------------
    def system_overview(_: JsonDict) -> JsonDict:
        osr = parsers.read_os_release()
        dmi = parsers.read_dmi_id(sysfs_root / "class" / "dmi" / "id")
        data: JsonDict = {
            "status": "ok",
            "os": osr.get("PRETTY_NAME") or platform.system(),
            "kernel": platform.release(),
            "architecture": platform.machine(),
            "machine": {k: dmi[k] for k in ("sys_vendor", "product_name", "product_version",
                                           "chassis_type") if k in dmi},
            "board": {k: dmi[k] for k in ("board_vendor", "board_name") if k in dmi},
            "bios": {k: dmi[k] for k in ("bios_vendor", "bios_version", "bios_date") if k in dmi},
        }
        if not dmi:
            data["note"] = "Machine/BIOS identity is not exposed here (virtual machine or non-DMI system)."
        m = data["machine"]
        name = " ".join(x for x in (m.get("sys_vendor"), m.get("product_name")) if x) or "unknown machine"
        data["summary"] = f"{name}; {data['os']}; kernel {data['kernel']} ({data['architecture']})"
        return data

    # --- cpu ---------------------------------------------------------------------------
    def cpu_info(_: JsonDict) -> JsonDict:
        res = run_command("lscpu_json", settings)
        if res.ok:
            try:
                return parsers.parse_lscpu_json(res.stdout)
            except ValueError:
                pass
        res = run_command("lscpu_text", settings)  # older util-linux has no -J
        if res.ok:
            try:
                return parsers.parse_lscpu_text(res.stdout)
            except ValueError:
                pass
        try:  # lscpu missing entirely
            return parsers.parse_proc_cpuinfo((proc_root / "cpuinfo").read_text(errors="replace"))
        except (OSError, ValueError):
            return error("unavailable", "Could not read CPU information on this system.")

    # --- memory usage ------------------------------------------------------------------
    def memory_usage(_: JsonDict) -> JsonDict:
        res = run_command("free", settings)
        if res.ok:
            try:
                return parsers.parse_free_bytes(res.stdout)
            except ValueError:
                pass
        try:
            return parsers.parse_meminfo((proc_root / "meminfo").read_text(errors="replace"))
        except (OSError, ValueError):
            return error("unavailable", "Could not read memory information.")

    # --- memory slots (root) --------------------------------------------------------------
    def memory_slots(args: JsonDict) -> JsonDict:
        res = run_command("dmidecode_memory", settings)
        if not res.ok:
            out = _fail(res)
            try:  # still give the model something true to say
                fb = parsers.parse_meminfo((proc_root / "meminfo").read_text(errors="replace"))
                out["fallback"] = {"usable_ram": fb["usable_total"],
                                   "note": "Slot count, installed modules and maximum capacity "
                                           "cannot be determined without dmidecode."}
            except (OSError, ValueError):
                pass
            return out
        try:
            return parsers.parse_dmidecode_memory(res.stdout, bool(args.get("include_empty_slots")))
        except ValueError:
            return error("no_dmi_data", "The firmware did not expose memory-slot information "
                         "(common in virtual machines and on some ARM systems).")

    # --- storage ----------------------------------------------------------------------------
    def storage(args: JsonDict) -> JsonDict:
        res = run_command("lsblk", settings)
        if not res.ok:
            return _fail(res)
        try:
            return parsers.parse_lsblk_json(res.stdout, args.get("device"))
        except (ValueError, KeyError, TypeError):
            return error("parse_error", "Could not parse lsblk output.")

    # --- gpu -----------------------------------------------------------------------------------
    def gpu(_: JsonDict) -> JsonDict:
        lspci_gpus: List[JsonDict] = []
        res = run_command("lspci", settings)
        if res.ok:
            lspci_gpus = parsers.gpus_from_lspci(parsers.parse_lspci_mm(res.stdout))
        nvidia: List[JsonDict] = []
        if is_available("nvidia_smi"):
            nres = run_command("nvidia_smi", settings)
            if nres.ok:
                nvidia = parsers.parse_nvidia_smi(nres.stdout)
        if not res.ok and not nvidia:
            return _fail(res)
        return parsers.build_gpu_result(lspci_gpus, nvidia)

    # --- battery --------------------------------------------------------------------------------
    def battery(_: JsonDict) -> JsonDict:
        return parsers.read_batteries(sysfs_root / "class" / "power_supply")

    # --- network adapters ---------------------------------------------------------------------
    def network(_: JsonDict) -> JsonDict:
        res = run_command("lspci", settings)
        if not res.ok:
            return _fail(res)
        return parsers.build_network_result(parsers.parse_lspci_mm(res.stdout))

    tools = [
        Tool("get_system_overview",
             "OS name, kernel, architecture, machine make/model, chassis type (laptop/desktop), "
             "motherboard and BIOS/UEFI version.",
             system_overview),
        Tool("get_cpu_info",
             "CPU model, core and thread counts, max frequency, cache sizes, virtualization support.",
             cpu_info, is_available=lambda: True),
        Tool("get_memory_usage",
             "Total usable RAM and how much is currently available/used, plus swap. Does NOT say "
             "how many slots exist or whether RAM can be upgraded (use get_memory_slots for that).",
             memory_usage, cache_ttl=5.0),
        Tool("get_memory_slots",
             "Installed RAM modules, total/used/free memory slots, memory type and speed, the "
             "maximum capacity the firmware reports, and an upgrade estimate. Use for any question "
             "about RAM upgrades, slots, DDR type or speed. Needs privileged read access.",
             memory_slots,
             parameters={"type": "object", "additionalProperties": False, "properties": {
                 "include_empty_slots": {"type": "boolean",
                                         "description": "Also list empty slot locators."}}},
             is_available=lambda: is_available("dmidecode_memory"),
             unavailable_reason="`dmidecode` is not installed (try: sudo apt install dmidecode).",
             needs_root=True),
        Tool("get_storage_devices",
             "Physical disks: model, capacity, and whether each is NVMe SSD, SATA/other SSD or HDD, "
             "with partitions and mount points.",
             storage,
             parameters={"type": "object", "additionalProperties": False, "properties": {
                 "device": {"type": "string", "pattern": r"[A-Za-z0-9]{1,32}",
                            "description": "Optional kernel device name to filter on, e.g. nvme0n1 or sda."}}},
             is_available=lambda: is_available("lsblk"),
             unavailable_reason="`lsblk` is not installed (package: util-linux)."),
        Tool("get_gpu_info",
             "Graphics adapters (integrated and discrete) and, for NVIDIA, VRAM and driver version.",
             gpu, is_available=lambda: is_available("lspci"),
             unavailable_reason="`lspci` is not installed (package: pciutils)."),
        Tool("get_battery_info",
             "Battery charge, status, charge cycles and health (capacity vs design). Reports if no battery.",
             battery, cache_ttl=10.0),
        Tool("get_network_adapters",
             "PCI network adapters (Wi-Fi and Ethernet chips). Does not include IP/MAC addresses.",
             network, is_available=lambda: is_available("lspci"),
             unavailable_reason="`lspci` is not installed (package: pciutils)."),
    ]
    return ToolRegistry(tools, settings)
