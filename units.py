"""Unit parsing / formatting. All math is done here in code, never by the LLM."""
from __future__ import annotations

import re
from typing import Optional

_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(b|kb|kib|mb|mib|gb|gib|tb|tib)\s*$", re.IGNORECASE)
_MULT = {
    "b": 1,
    "kb": 1024, "kib": 1024,
    "mb": 1024 ** 2, "mib": 1024 ** 2,
    "gb": 1024 ** 3, "gib": 1024 ** 3,
    "tb": 1024 ** 4, "tib": 1024 ** 4,
}


def parse_size_to_bytes(text: Optional[str]) -> Optional[int]:
    """Parse DMI-style sizes ("16 GB", "8192 MB", "64 GB"). DMI units are binary.

    Returns 0 for "No Module Installed" and None for anything unparseable
    ("Unknown", "Not Specified", ...), so callers can tell "empty" from "don't know".
    """
    if text is None:
        return None
    t = str(text).strip()
    if t.lower().startswith("no module"):
        return 0
    m = _SIZE_RE.match(t)
    if not m:
        return None
    return int(float(m.group(1)) * _MULT[m.group(2).lower()])


def fmt_ram(n: Optional[int]) -> str:
    """Format RAM the way people say it ("16 GB"). Here 1 GB = 1024^3 bytes, as DMI reports it."""
    if n is None:
        return "unknown"
    gib = 1024 ** 3
    if n >= gib:
        return f"{n // gib} GB" if n % gib == 0 else f"{n / gib:.1f} GB"
    return f"{n / 1024 ** 2:g} MB"


def fmt_storage(n: Optional[int]) -> str:
    """Format storage capacity the way drive vendors do (decimal: 1 GB = 10^9 bytes)."""
    if n is None:
        return "unknown"
    if n >= 10 ** 12:
        return f"{n / 10 ** 12:.2f} TB"
    if n >= 10 ** 9:
        return f"{n / 10 ** 9:.0f} GB" if n >= 100 * 10 ** 9 else f"{n / 10 ** 9:.1f} GB"
    return f"{n / 10 ** 6:.0f} MB"


def floor_pow2(n: int) -> int:
    """Largest power of two <= n (memory sticks come in power-of-two sizes)."""
    if n < 1:
        return 0
    return 1 << (n.bit_length() - 1)
