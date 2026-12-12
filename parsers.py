"""Pure parsing / normalisation functions: raw command output -> compact, validated dicts.

No I/O happens in the parse_* functions (sysfs readers take a root path so they can be tested).
Every number the user might ask about is computed here so the LLM never has to do arithmetic.
"""
from __future__ import annotations

import csv
import io
import json
import re
import shlex
from pathlib import Path
from typing import Any, Dict, List, Optional

from .units import floor_pow2, fmt_ram, fmt_storage, parse_size_to_bytes


# ----------------------------------------------------------------------------- helpers
def _to_int(v: Any) -> Optional[int]:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def _to_float(v: Any) -> Optional[float]:
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def _to_bool(v: Any) -> Optional[bool]:
    if isinstance(v, bool):
        return v
    if v is None:
        return None
    s = str(v).strip().lower()
    if s in ("1", "true", "yes"):
        return True
    if s in ("0", "false", "no"):
        return False
    return None


def _read(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


# ----------------------------------------------------------------------------- CPU
def _cpu_from_fields(f: Dict[str, str]) -> Dict[str, Any]:
    sockets = _to_int(f.get("Socket(s)"))
    cores_per_socket = _to_int(f.get("Core(s) per socket"))
    threads_per_core = _to_int(f.get("Thread(s) per core"))
    logical = _to_int(f.get("CPU(s)"))
    cores = sockets * cores_per_socket if sockets and cores_per_socket else None
    threads = logical or (cores * threads_per_core if cores and threads_per_core else None)
    flags = (f.get("Flags") or f.get("Features") or "").split()
    notable = [x for x in ("avx", "avx2", "avx512f", "aes", "vmx", "svm") if x in flags]
    model = f.get("Model name") or f.get("Model") or f.get("Vendor ID") or "unknown"
    max_mhz = _to_float(f.get("CPU max MHz"))
    data: Dict[str, Any] = {
        "status": "ok",
        "model_name": model,
        "vendor": f.get("Vendor ID"),
        "architecture": f.get("Architecture"),
        "sockets": sockets,
        "physical_cores": cores,
        "logical_cpus": threads,
        "threads_per_core": threads_per_core,
        "max_mhz": max_mhz,
        "caches": {k: f[k] for k in ("L1d cache", "L1i cache", "L2 cache", "L3 cache") if k in f},
        "hardware_virtualization": ("vmx" in flags) or ("svm" in flags),
        "notable_flags": notable,
    }
    parts = [model]
    if cores and threads:
        parts.append(f"{cores} cores / {threads} threads")
    if max_mhz:
        parts.append(f"up to {max_mhz / 1000:.2f} GHz")
    data["summary"] = ", ".join(parts)
    return data


def parse_lscpu_json(stdout: str) -> Dict[str, Any]:
    obj = json.loads(stdout)
    fields: Dict[str, str] = {}

    def walk(items: List[Dict[str, Any]]) -> None:
        for it in items:
            name = str(it.get("field", "")).rstrip(":").strip()
            if name:
                fields[name] = "" if it.get("data") is None else str(it["data"])
            if it.get("children"):
                walk(it["children"])

    walk(obj.get("lscpu", []))
    if not fields:
        raise ValueError("empty lscpu json")
    return _cpu_from_fields(fields)


def parse_lscpu_text(stdout: str) -> Dict[str, Any]:
    fields: Dict[str, str] = {}
    for line in stdout.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            fields[k.strip()] = v.strip()
    if not fields:
        raise ValueError("empty lscpu output")
    return _cpu_from_fields(fields)


def parse_proc_cpuinfo(text: str) -> Dict[str, Any]:
    """Last-resort fallback when lscpu is missing."""
    model, count = None, 0
    for line in text.splitlines():
        if line.startswith("processor"):
            count += 1
        elif line.lower().startswith(("model name", "hardware")) and ":" in line and not model:
            model = line.split(":", 1)[1].strip()
    if not count:
        raise ValueError("no cpu info")
    return {
        "status": "ok", "model_name": model or "unknown", "logical_cpus": count,
        "summary": f"{model or 'Unknown CPU'}, {count} logical CPUs (limited detail: lscpu unavailable)",
    }


# ----------------------------------------------------------------------------- memory usage
def parse_free_bytes(stdout: str) -> Dict[str, Any]:
    mem: Dict[str, int] = {}
    swap: Dict[str, int] = {}
    for line in stdout.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0].lower() == "mem:" and len(parts) >= 3:
            nums = [_to_int(p) for p in parts[1:]]
            keys = ["total", "used", "free", "shared", "buff_cache", "available"]
            mem = {k: v for k, v in zip(keys, nums) if v is not None}
        elif parts[0].lower() == "swap:" and len(parts) >= 4:
            swap = {"total": _to_int(parts[1]), "used": _to_int(parts[2]), "free": _to_int(parts[3])}
    if "total" not in mem:
        raise ValueError("could not parse free output")
    return _usage_dict(mem["total"], mem.get("available"), mem.get("used"), swap.get("total"))


def parse_meminfo(text: str) -> Dict[str, Any]:
    kv: Dict[str, int] = {}
    for line in text.splitlines():
        m = re.match(r"^(\w+):\s+(\d+)\s*kB", line)
        if m:
            kv[m.group(1)] = int(m.group(2)) * 1024
    if "MemTotal" not in kv:
        raise ValueError("no MemTotal")
    used = kv["MemTotal"] - kv.get("MemAvailable", kv.get("MemFree", 0))
    return _usage_dict(kv["MemTotal"], kv.get("MemAvailable"), used, kv.get("SwapTotal"))


def _usage_dict(total: int, available: Optional[int], used: Optional[int],
                swap_total: Optional[int]) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "status": "ok",
        "usable_total_bytes": total,
        "available_bytes": available,
        "used_bytes": used,
        "swap_total_bytes": swap_total,
        "usable_total": fmt_ram(total),
        "note": "usable_total is what the OS can use; it is slightly below installed RAM "
                "because firmware/GPU reserve some. Use get_memory_slots for installed modules.",
    }
    s = f"{fmt_ram(total)} usable RAM"
    if available is not None:
        s += f", {fmt_ram(available)} currently available"
    if swap_total:
        s += f"; swap {fmt_ram(swap_total)}"
    data["summary"] = s
    return data


# ----------------------------------------------------------------------------- memory slots (DMI)
def _dmi_blocks(text: str) -> List[Dict[str, Any]]:
    blocks: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    for raw in text.splitlines():
        if not raw.strip():
            if cur is not None:
                blocks.append(cur)
                cur = None
            continue
        if raw.startswith("Handle "):
            if cur is not None:
                blocks.append(cur)
            cur = {"title": None, "fields": {}}
            continue
        if cur is None:
            continue  # header lines such as "# dmidecode 3.3"
        if cur["title"] is None and not raw[:1].isspace():
            cur["title"] = raw.strip()
            continue
        if ":" in raw:
            k, v = raw.split(":", 1)
            cur["fields"][k.strip()] = v.strip()
    if cur is not None:
        blocks.append(cur)
    return blocks


_CAVEATS_BASE = [
    "Maximum capacity is what the firmware (BIOS/UEFI) reports; some vendors report it wrongly "
    "and the CPU/OS can impose lower limits. Check the laptop's service manual to be sure.",
    "Mixing module sizes/speeds may work but can reduce performance.",
]


def parse_dmidecode_memory(stdout: str, include_empty_slots: bool = False) -> Dict[str, Any]:
    blocks = _dmi_blocks(stdout)
    arrays = [b for b in blocks if b["title"] == "Physical Memory Array"]
    devices = [b for b in blocks if b["title"] == "Memory Device"]
    if not devices and not arrays:
        raise ValueError("no memory information in DMI data")

    sys_arrays = [a for a in arrays if a["fields"].get("Use", "").lower() == "system memory"] or arrays
    max_caps = [parse_size_to_bytes(a["fields"].get("Maximum Capacity")) for a in sys_arrays]
    known = [m for m in max_caps if m]
    firmware_max = sum(known) if known else None

    modules: List[Dict[str, Any]] = []
    empty: List[str] = []
    installed_total = 0
    soldered = False
    for d in devices:
        f = d["fields"]
        size = parse_size_to_bytes(f.get("Size"))
        locator = f.get("Locator", "?")
        if not size:  # None (unknown) or 0 (empty)
            if size == 0:
                empty.append(locator)
            continue
        installed_total += size
        mem_type = f.get("Type", "unknown")
        form = f.get("Form Factor", "")
        if form.lower() in ("row of chips", "chip", "die") or "onboard" in locator.lower() \
                or "on board" in locator.lower() or mem_type.upper().startswith("LPDDR"):
            soldered = True
        speed = f.get("Configured Memory Speed") or f.get("Configured Clock Speed") or f.get("Speed")
        modules.append({
            "slot": locator,
            "size_bytes": size,
            "size": fmt_ram(size),
            "type": mem_type,
            "speed": speed,
            "form_factor": form or None,
            "manufacturer": (f.get("Manufacturer") or "").strip() or None,
        })

    slots_total = len(devices)
    slots_used = len(modules)
    slots_free = len(empty)
    data: Dict[str, Any] = {
        "status": "ok",
        "slots_total": slots_total,
        "slots_used": slots_used,
        "slots_free": slots_free,
        "installed_total_bytes": installed_total,
        "installed_total": fmt_ram(installed_total),
        "firmware_max_capacity_bytes": firmware_max,
        "firmware_max_capacity": fmt_ram(firmware_max) if firmware_max else "unknown",
        "modules": modules,
        "soldered_memory_suspected": soldered,
    }
    if include_empty_slots:
        data["empty_slots"] = empty

    caveats = list(_CAVEATS_BASE)
    upgrade: Dict[str, Any] = {"possible": None}
    if soldered:
        upgrade["possible"] = False if slots_free == 0 else None
        caveats.append("Some or all memory looks soldered to the board (LPDDR / row-of-chips / "
                       "onboard), which cannot be upgraded.")
    if firmware_max and slots_total:
        remaining = firmware_max - installed_total
        if slots_free > 0 and remaining > 0:
            per_slot_cap = firmware_max // slots_total
            largest = floor_pow2(min(per_slot_cap, remaining // slots_free))
            upgrade.update({
                "possible": True if not soldered else None,
                "free_slots": slots_free,
                "remaining_capacity_bytes": remaining,
                "remaining_capacity": fmt_ram(remaining),
                "largest_single_module_estimate_bytes": largest,
                "largest_single_module_estimate": fmt_ram(largest),
                "estimate_basis": "firmware max capacity split evenly across slots, rounded down "
                                  "to a power of two",
            })
        elif slots_free == 0:
            upgrade.update({"possible": False,
                            "reason": "all memory slots are occupied (you could only replace modules)"})
        else:
            upgrade.update({"possible": False, "reason": "installed memory already at firmware maximum"})
    data["upgrade_estimate"] = upgrade
    data["caveats"] = caveats

    mem_type = modules[0]["type"] if modules else None
    speed = modules[0]["speed"] if modules else None
    s = f"{fmt_ram(installed_total)} installed in {slots_used} of {slots_total} slots"
    if mem_type:
        s += f" ({mem_type}{', ' + speed if speed else ''})"
    s += f". Firmware reports a maximum of {data['firmware_max_capacity']}."
    if upgrade.get("largest_single_module_estimate"):
        s += (f" Estimated largest module you could add: "
              f"{upgrade['largest_single_module_estimate']} (see caveats).")
    if soldered:
        s += " Memory appears to be soldered, so it may not be upgradable."
    data["summary"] = s
    return data


# ----------------------------------------------------------------------------- storage
_SKIP_PREFIXES = ("loop", "zram", "ram", "sr", "fd")


def _classify_disk(dev: Dict[str, Any]) -> str:
    name = str(dev.get("name", ""))
    tran = str(dev.get("tran") or "").lower()
    rota = _to_bool(dev.get("rota"))
    if tran == "nvme" or name.startswith("nvme"):
        return "NVMe SSD"
    if name.startswith(("vd", "xvd")) and not tran:
        return "virtual disk (VM; real media type not visible)"
    if rota is True:
        return "HDD (rotational)"
    if rota is False:
        return "SSD or flash storage (non-rotational, " + (tran or "unknown interface") + ")"
    return "unknown"


def parse_lsblk_json(stdout: str, device: Optional[str] = None) -> Dict[str, Any]:
    obj = json.loads(stdout)
    disks: List[Dict[str, Any]] = []
    for dev in obj.get("blockdevices", []):
        name = str(dev.get("name", ""))
        if dev.get("type") != "disk" or name.startswith(_SKIP_PREFIXES):
            continue
        size = _to_int(dev.get("size"))
        parts = []
        for ch in dev.get("children") or []:
            if ch.get("type") in ("part", "crypt", "lvm"):
                psize = _to_int(ch.get("size"))
                parts.append({"name": ch.get("name"), "size": fmt_storage(psize),
                              "mountpoint": ch.get("mountpoint"), "fstype": ch.get("fstype")})
        disks.append({
            "name": name,
            "model": (dev.get("model") or "").strip() or None,
            "kind": _classify_disk(dev),
            "interface": dev.get("tran"),
            "size_bytes": size,
            "size": fmt_storage(size),
            "removable": _to_bool(dev.get("rm")),
            "partitions": parts,
        })
    if device:
        disks = [d for d in disks if d["name"] == device]
    if not disks:
        return {"status": "ok", "devices": [], "summary": "No matching physical disks found."}
    lines = [f"{d['name']}: {d['size']} {d['kind']}" + (f" ({d['model']})" if d["model"] else "")
             for d in disks]
    return {"status": "ok", "devices": disks, "summary": "; ".join(lines)}


# ----------------------------------------------------------------------------- PCI (GPU / network)
def parse_lspci_mm(stdout: str) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            tok = shlex.split(line)
        except ValueError:
            continue
        if len(tok) >= 4:
            out.append({"slot": tok[0], "class": tok[1], "vendor": tok[2], "device": tok[3]})
    return out


_GPU_CLASSES = ("vga compatible", "3d controller", "display controller")
_NET_CLASSES = ("network controller", "ethernet controller")


def _likely_type(vendor: str) -> str:
    v = vendor.lower()
    if "nvidia" in v:
        return "discrete (NVIDIA)"
    if "intel" in v:
        return "integrated (Intel)"
    if "advanced micro devices" in v or "amd" in v or "ati" in v:
        return "AMD (could be integrated or discrete)"
    return "unknown"


def gpus_from_lspci(entries: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    return [{"pci_slot": e["slot"], "vendor": e["vendor"], "device": e["device"],
             "likely_type": _likely_type(e["vendor"])}
            for e in entries if any(c in e["class"].lower() for c in _GPU_CLASSES)]


def parse_nvidia_smi(stdout: str) -> List[Dict[str, Any]]:
    gpus = []
    for row in csv.reader(io.StringIO(stdout.strip())):
        if len(row) >= 3:
            mem = _to_int(row[1].strip())
            gpus.append({"name": row[0].strip(),
                         "vram_bytes": mem * 1024 ** 2 if mem else None,
                         "vram": fmt_ram(mem * 1024 ** 2) if mem else "unknown",
                         "driver_version": row[2].strip()})
    return gpus


def build_gpu_result(lspci_gpus: List[Dict[str, Any]], nvidia: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not lspci_gpus and not nvidia:
        return {"status": "ok", "gpus": [], "summary": "No GPU / display controller detected."}
    data: Dict[str, Any] = {"status": "ok", "gpus": lspci_gpus}
    if nvidia:
        data["nvidia_smi"] = nvidia
    names = [f"{g['vendor']} {g['device']}" for g in lspci_gpus] or [n["name"] for n in nvidia]
    s = "; ".join(names)
    if nvidia:
        s += " | NVIDIA driver view: " + ", ".join(f"{n['name']} {n['vram']} VRAM" for n in nvidia)
    data["summary"] = s
    return data


def build_network_result(entries: List[Dict[str, str]]) -> Dict[str, Any]:
    adapters = [{"pci_slot": e["slot"], "kind": e["class"], "vendor": e["vendor"], "device": e["device"]}
                for e in entries if any(c in e["class"].lower() for c in _NET_CLASSES)]
    if not adapters:
        return {"status": "ok", "adapters": [], "summary": "No PCI network adapters detected "
                "(USB adapters are not covered by this tool)."}
    return {"status": "ok", "adapters": adapters,
            "summary": "; ".join(f"{a['kind']}: {a['vendor']} {a['device']}" for a in adapters)}


# ----------------------------------------------------------------------------- sysfs readers
_CHASSIS = {"3": "Desktop", "4": "Low Profile Desktop", "6": "Mini Tower", "7": "Tower",
            "8": "Portable", "9": "Laptop", "10": "Notebook", "11": "Handheld",
            "13": "All-in-one", "14": "Sub Notebook", "30": "Tablet", "31": "Convertible",
            "32": "Detachable"}


def read_dmi_id(root: Path = Path("/sys/class/dmi/id")) -> Dict[str, Any]:
    """Unprivileged DMI fields. Serial numbers / UUIDs are deliberately never read."""
    out: Dict[str, Any] = {}
    for key in ("sys_vendor", "product_name", "product_version", "board_vendor", "board_name",
                "bios_vendor", "bios_version", "bios_date"):
        val = _read(root / key)
        if val:
            out[key] = val
    chassis = _read(root / "chassis_type")
    if chassis:
        out["chassis_type"] = _CHASSIS.get(chassis, f"type {chassis}")
    return out


def read_os_release(path: Path = Path("/etc/os-release")) -> Dict[str, str]:
    text = _read(path) or ""
    out: Dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"')
    return out


def read_batteries(root: Path = Path("/sys/class/power_supply")) -> Dict[str, Any]:
    batteries: List[Dict[str, Any]] = []
    try:
        entries = sorted(root.iterdir())
    except OSError:
        entries = []
    for p in entries:
        if _read(p / "type") != "Battery" or _read(p / "scope") == "Device":
            continue
        full = _to_int(_read(p / "energy_full")) or _to_int(_read(p / "charge_full"))
        design = _to_int(_read(p / "energy_full_design")) or _to_int(_read(p / "charge_full_design"))
        health = round(full / design * 100, 1) if full and design else None
        b: Dict[str, Any] = {
            "name": p.name,
            "charge_percent": _to_int(_read(p / "capacity")),
            "status": _read(p / "status"),
            "technology": _read(p / "technology"),
            "cycle_count": _to_int(_read(p / "cycle_count")),
            "model": _read(p / "model_name"),
            "health_percent_of_design_capacity": health,
        }
        if _to_int(_read(p / "energy_full_design")):
            b["design_capacity_wh"] = round(_to_int(_read(p / "energy_full_design")) / 1e6, 1)
        batteries.append({k: v for k, v in b.items() if v is not None})
    if not batteries:
        return {"status": "ok", "battery_present": False, "batteries": [],
                "summary": "No battery detected (desktop, or the firmware does not expose one)."}
    b0 = batteries[0]
    s = f"{b0.get('charge_percent', '?')}% charged ({b0.get('status', 'unknown')})"
    if b0.get("health_percent_of_design_capacity") is not None:
        s += f", battery health {b0['health_percent_of_design_capacity']}% of design capacity"
    if b0.get("cycle_count") is not None:
        s += f", {b0['cycle_count']} charge cycles"
    return {"status": "ok", "battery_present": True, "batteries": batteries, "summary": s}
