"""Parse and format frequencies and sample rates like '1090M' or '2.4M'."""

from __future__ import annotations

_SUFFIX = {"": 1, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}


def parse_hz(value: int | float | str) -> int:
    """Return a value in Hz. Accepts numbers or strings such as '433.92M'."""
    if isinstance(value, bool):
        raise ValueError(f"not a frequency: {value!r}")
    if isinstance(value, (int, float)):
        return int(round(value))
    text = str(value).strip().replace("_", "")
    if text.lower().endswith("hz"):
        text = text[:-2]
    suffix = text[-1:] if text[-1:] in _SUFFIX and text[-1:] != "" else ""
    number = text[:-1] if suffix else text
    try:
        return int(round(float(number) * _SUFFIX[suffix]))
    except ValueError:
        raise ValueError(f"not a frequency: {value!r}") from None


def format_hz(hz: int) -> str:
    """Short human form: 1090000000 -> '1.09 GHz'."""
    for unit, scale in (("GHz", 1e9), ("MHz", 1e6), ("kHz", 1e3)):
        if abs(hz) >= scale:
            return f"{hz / scale:g} {unit}"
    return f"{hz} Hz"
