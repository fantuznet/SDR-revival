"""Parse and format frequencies and rates written the way people type them."""

_SUFFIX = {"k": 1e3, "m": 1e6, "g": 1e9}


def parse_hz(value) -> float:
    """Return Hz for 145.5M, 7.074m, 2.4G, 48k, 1e6 or a plain number."""
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("_", "")
    if text.lower().endswith("hz"):
        text = text[:-2]
    if not text:
        raise ValueError("empty frequency")
    mult = _SUFFIX.get(text[-1].lower())
    if mult:
        text = text[:-1]
    try:
        return float(text) * (mult or 1.0)
    except ValueError:
        raise ValueError(f"not a frequency: {value!r}") from None


def fmt_hz(hz: float) -> str:
    """145500000 -> '145.500 MHz'."""
    for div, unit in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")):
        if abs(hz) >= div:
            return f"{hz / div:.3f} {unit}"
    return f"{hz:.0f} Hz"
