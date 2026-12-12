from pathlib import Path

import pytest

from hwassist import parsers
from hwassist.units import fmt_ram, fmt_storage, floor_pow2, parse_size_to_bytes

FX = Path(__file__).parent / "fixtures"
GB = 1024 ** 3


def fx(name: str) -> str:
    return (FX / name).read_text()


# --- units ------------------------------------------------------------------
@pytest.mark.parametrize("text,expected", [
    ("16 GB", 16 * GB), ("8192 MB", 8 * GB), ("64 GB", 64 * GB),
    ("No Module Installed", 0), ("Unknown", None), ("Not Specified", None), (None, None),
])
def test_parse_size(text, expected):
    assert parse_size_to_bytes(text) == expected


def test_formatters():
    assert fmt_ram(16 * GB) == "16 GB"
    assert fmt_ram(int(15.5 * GB)) == "15.5 GB"
    assert fmt_storage(512110190592) == "512 GB"
    assert fmt_storage(1000204886016) == "1.00 TB"
    assert [floor_pow2(n) for n in (1, 3, 32, 48, 0)] == [1, 2, 32, 32, 0]


# --- dmidecode: the interview-critical parser ----------------------------------
def test_dmidecode_spec_example_matches_assignment():
    """16 GB in 1 of 2 slots, board max 64 GB -> can add a stick of up to 32 GB."""
    d = parsers.parse_dmidecode_memory(fx("dmidecode_2slots_1used.txt"))
    assert (d["slots_total"], d["slots_used"], d["slots_free"]) == (2, 1, 1)
    assert d["installed_total"] == "16 GB"
    assert d["firmware_max_capacity"] == "64 GB"
    assert d["modules"][0]["type"] == "DDR4"
    assert d["modules"][0]["speed"] == "3200 MT/s"
    assert d["upgrade_estimate"]["possible"] is True
    assert d["upgrade_estimate"]["largest_single_module_estimate"] == "32 GB"
    assert d["soldered_memory_suspected"] is False
    assert "serial" not in str(d).lower()  # serial/part numbers must never leak through


def test_dmidecode_not_fooled_by_other_size_fields():
    """Regression for the naive regex r'Size:' which also matches 'Cache Size' etc."""
    text = fx("dmidecode_2slots_1used.txt") + "\n\nHandle 0x1, DMI type 7, 19 bytes\nCache Information\n\tInstalled Size: 256 kB\n"
    assert parsers.parse_dmidecode_memory(text)["slots_total"] == 2


def test_dmidecode_soldered_lpddr_is_not_upgradable():
    d = parsers.parse_dmidecode_memory(fx("dmidecode_soldered_lpddr.txt"))
    assert d["soldered_memory_suspected"] is True
    assert d["slots_free"] == 0
    assert d["upgrade_estimate"]["possible"] is False
    assert d["installed_total"] == "16 GB"


def test_dmidecode_no_data_raises():
    with pytest.raises(ValueError):
        parsers.parse_dmidecode_memory("# dmidecode 3.3\nSMBIOS 3.3.0 present.\n")


def test_dmidecode_include_empty_slots():
    d = parsers.parse_dmidecode_memory(fx("dmidecode_2slots_1used.txt"), include_empty_slots=True)
    assert d["empty_slots"] == ["DIMM B"]


# --- cpu / memory / storage / pci -------------------------------------------------
def test_lscpu_json():
    c = parsers.parse_lscpu_json(fx("lscpu.json"))
    assert c["model_name"].startswith("Intel(R) Core(TM) i5")
    assert (c["physical_cores"], c["logical_cpus"]) == (4, 8)
    assert c["max_mhz"] == 4200.0
    assert c["hardware_virtualization"] is True
    assert "4 cores / 8 threads" in c["summary"]


def test_lscpu_text_fallback():
    text = "Architecture: x86_64\nCPU(s): 4\nModel name: Test CPU\nThread(s) per core: 1\nCore(s) per socket: 4\nSocket(s): 1\n"
    c = parsers.parse_lscpu_text(text)
    assert c["physical_cores"] == 4 and c["model_name"] == "Test CPU"


def test_free_and_meminfo():
    m = parsers.parse_free_bytes(fx("free_b.txt"))
    assert m["usable_total"] == "15.5 GB" and m["swap_total_bytes"] == 2147479552
    mi = parsers.parse_meminfo("MemTotal: 8000000 kB\nMemAvailable: 4000000 kB\nSwapTotal: 0 kB\n")
    assert mi["usable_total_bytes"] == 8000000 * 1024


def test_lsblk_classification_and_filtering():
    d = parsers.parse_lsblk_json(fx("lsblk.json"))
    names = {x["name"]: x for x in d["devices"]}
    assert set(names) == {"nvme0n1", "sda"}  # zram and loop are not physical disks
    assert names["nvme0n1"]["kind"] == "NVMe SSD"
    assert names["sda"]["kind"].startswith("HDD")
    assert len(names["nvme0n1"]["partitions"]) == 2
    only = parsers.parse_lsblk_json(fx("lsblk.json"), device="sda")
    assert [x["name"] for x in only["devices"]] == ["sda"]


def test_lsblk_handles_string_booleans_and_sizes():
    old = '{"blockdevices":[{"name":"sdb","size":"500107862016","type":"disk","rota":"0","tran":"sata","rm":"0"}]}'
    d = parsers.parse_lsblk_json(old)
    assert d["devices"][0]["kind"].startswith("SSD") and d["devices"][0]["size"] == "500 GB"


def test_lspci_gpu_and_network():
    entries = parsers.parse_lspci_mm(fx("lspci_mm.txt"))
    gpus = parsers.gpus_from_lspci(entries)
    assert [g["vendor"] for g in gpus] == ["Intel Corporation", "NVIDIA Corporation"]
    assert gpus[1]["likely_type"].startswith("discrete")
    net = parsers.build_network_result(entries)
    assert len(net["adapters"]) == 2


def test_nvidia_smi_parse():
    g = parsers.parse_nvidia_smi("NVIDIA GeForce RTX 2050, 4096, 550.54.14\n")
    assert g[0]["vram"] == "4 GB" and g[0]["driver_version"] == "550.54.14"


# --- sysfs readers ---------------------------------------------------------------------
def test_battery_health(tmp_path):
    bat = tmp_path / "BAT0"
    bat.mkdir()
    for k, v in {"type": "Battery", "capacity": "81", "status": "Discharging", "cycle_count": "212",
                 "energy_full": "40000000", "energy_full_design": "50000000", "technology": "Li-ion"}.items():
        (bat / k).write_text(v + "\n")
    (tmp_path / "AC").mkdir()
    (tmp_path / "AC" / "type").write_text("Mains\n")
    r = parsers.read_batteries(tmp_path)
    assert r["battery_present"] is True
    assert r["batteries"][0]["health_percent_of_design_capacity"] == 80.0
    assert "80.0%" in r["summary"]


def test_no_battery(tmp_path):
    assert parsers.read_batteries(tmp_path)["battery_present"] is False


def test_dmi_id_never_reads_serials(tmp_path):
    (tmp_path / "sys_vendor").write_text("Dell Inc.\n")
    (tmp_path / "product_name").write_text("Latitude 5420\n")
    (tmp_path / "product_serial").write_text("ABC123\n")
    (tmp_path / "chassis_type").write_text("10\n")
    d = parsers.read_dmi_id(tmp_path)
    assert d["sys_vendor"] == "Dell Inc." and d["chassis_type"] == "Notebook"
    assert "product_serial" not in d
