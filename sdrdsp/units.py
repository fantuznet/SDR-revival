"""Parse and format frequencies, rates and distances the way people write them."""

import math

KM_PER_MILE = 1.609344
_SUFFIX = {"k": 1e3, "m": 1e6, "g": 1e9}


def parse_hz(value) -> float:
    """Return Hz for 145.5M, 7.074m, 2.4G, 48k, 1e6 or a plain number."""
    if isinstance(value, (int, float)):
        if isinstance(value, bool) or not math.isfinite(value):
            raise ValueError(f"not a frequency: {value!r}")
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
        hz = float(text) * (mult or 1.0)
        if not math.isfinite(hz):  # "inf", "nan", "1e400"
            raise ValueError
        return hz
    except ValueError:
        raise ValueError(f"not a frequency: {value!r}") from None


def fmt_hz(hz: float) -> str:
    """145500000 -> '145.500 MHz'."""
    for div, unit in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")):
        if abs(hz) >= div:
            return f"{hz / div:.3f} {unit}"
    return f"{hz:.0f} Hz"


def distance(km: float, units: str) -> tuple[float, str]:
    """A distance in what the reader uses: (5.0, "miles") -> (3.1, "mi")."""
    return (km / KM_PER_MILE, "mi") if units == "miles" else (km, "km")
