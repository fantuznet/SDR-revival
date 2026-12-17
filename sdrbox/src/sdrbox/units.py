"""Parse and format frequencies and sample rates like '1090M' or '2.4M'."""

from __future__ import annotations

import math

_SUFFIX = {"": 1, "k": 1e3, "K": 1e3, "M": 1e6, "m": 1e6, "G": 1e9, "g": 1e9}

# A plain number typed into a frequency box (dashboard, CLI) below this is
# MHz: nobody tunes 144.8 Hz, and 144800000 still reads as Hz.
PLAIN_MHZ_BELOW = 1e5


def parse_hz(value: int | float | str) -> int:
    """Return a value in Hz. Accepts numbers or strings such as '433.92M'.

    The suffix is case-blind ('145.5m' is MHz: no radio tunes millihertz)."""
    if isinstance(value, bool):
        raise ValueError(f"not a frequency: {value!r}")
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError(f"not a frequency: {value!r}")
        return round(value)
    text = str(value).strip().replace("_", "")
    if text.lower().endswith("hz"):
        text = text[:-2]
    suffix = text[-1:] if text[-1:] in _SUFFIX and text[-1:] != "" else ""
    number = text[:-1] if suffix else text
    try:
        hz = float(number) * _SUFFIX[suffix]
        if not math.isfinite(hz):  # "inf", "nan", "1e400"
            raise ValueError
        return round(hz)
    except ValueError:
        raise ValueError(f"not a frequency: {value!r}") from None


def parse_freq(value: int | float | str, unit: str = "") -> int:
    """A frequency as people type it into a box: '144.8M', '144.8 MHz',
    '144.8m', '433920k', '1.09G', or a plain number.

    A plain number takes `unit` when one is given ('k', 'M'), else it is
    MHz below 100 000 ('144.8', '1296') and Hz above ('144800000'). Every
    dashboard box and CLI argument that takes a frequency reads it this way,
    so the same text means the same frequency everywhere."""
    if isinstance(value, bool):
        raise ValueError(f"not a frequency: {value!r}")
    text = str(value).strip().replace("_", "").replace(" ", "")
    try:
        plain = float(text)
    except ValueError:
        return parse_hz(text)
    if not math.isfinite(plain):
        raise ValueError(f"not a frequency: {value!r}")
    if unit:
        return parse_hz(f"{text}{unit}")
    if 0 < abs(plain) < PLAIN_MHZ_BELOW:
        return round(plain * 1e6)
    return parse_hz(text)


def format_hz(hz: int) -> str:
    """Short human form: 1090000000 -> '1.09 GHz'."""
    for unit, scale in (("GHz", 1e9), ("MHz", 1e6), ("kHz", 1e3)):
        if abs(hz) >= scale:
            return f"{hz / scale:g} {unit}"
    return f"{hz} Hz"
