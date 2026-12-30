"""What the readers of this package share."""

from __future__ import annotations

import re

import numpy as np

from .. import fastfft

# A callsign: a prefix, a figure and one to four letters. Many beacons add /B.
CALL = re.compile(r"(?:[A-Z]{1,2}|[A-Z][0-9]|[0-9][A-Z])[0-9][A-Z]{1,4}")
LOCATOR = re.compile(r"[A-R]{2}[0-9]{2}(?:[A-X]{2})?")


def whole(path, spike: bool = False) -> tuple[np.ndarray, float]:
    """All samples of a short recording; spike: less that of a radio tuned right on it."""
    from ..inventions._common import read_iq

    x, rate, _ = read_iq(path)
    x = np.asarray(x, np.complex64)
    return x - x.mean() if spike and x.size else x, float(rate)


def bring_to(x: np.ndarray, rate: float, want: float) -> np.ndarray:
    """The same signal at another sample rate, cut off at the narrower of both bands."""
    n = x.size
    m = round(n * want / rate)
    if m == n or not n:
        return x
    spec = fastfft.fft(np.asarray(x, np.complex64)[None])[0]
    out = np.zeros(m, np.complex64)
    k = min(n, m) // 2
    out[:k] = spec[:k]
    out[-k:] = spec[-k:]
    return (fastfft.ifft(out[None])[0] * (m / n)).astype(np.complex64)


def channel(x: np.ndarray, rate: float, offset: float, half: float, want: float) -> np.ndarray:
    """What lies within `half` Hz of `offset`, brought to zero and to `want` samples a second.
    `want` must be a good deal more than twice `half`."""
    n = x.size
    m = round(n * want / rate)
    k = round(offset * n / rate)
    spec = fastfft.fft(np.asarray(x, np.complex64)[None])[0]
    return cut(spec, k, round(half * n / rate), m)


def cut(spec: np.ndarray, k: int, wide: int, m: int) -> np.ndarray:
    """m samples of the lines k - wide to k + wide of a whole spectrum."""
    n = spec.size
    wide = min(wide, m // 2 - 1)
    at = np.arange(-wide, wide + 1)
    out = np.zeros(m, np.complex64)
    # Edges that fall slowly ring less.
    soft = np.sin(np.pi / 2 * np.clip((wide - np.abs(at)) / max(1, wide / 5), 0, 1)) ** 2
    out[at % m] = spec[(k + at) % n] * soft
    return (fastfft.ifft(out[None])[0] * (m / n)).astype(np.complex64)


def place_of(locator: str) -> tuple[float, float]:
    """The middle of a locator square."""
    a = locator.upper()
    lon = (ord(a[0]) - 65) * 20 - 180 + int(a[2]) * 2
    lat = (ord(a[1]) - 65) * 10 - 90 + int(a[3])
    if len(a) >= 6:
        return lat + (ord(a[5]) - 65) / 24 + 1 / 48, lon + (ord(a[4]) - 65) / 12 + 1 / 24
    return lat + 0.5, lon + 1.0


def db(ratio: float) -> float:
    return float(10 * np.log10(max(ratio, 1e-9)))
