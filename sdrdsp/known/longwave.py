"""Time senders on long wave: DCF77, MSF, ALS162, WWVB and JJY.

They are always on, strong, and at one place each. A steady line on 77.5 kHz can also be
a power supply next door, so a sender counts only by the shape of its seconds
(BIPM, Time signals 2025):

    DCF77   the carrier drops to 15 % for 0.1 or 0.2 s
    MSF     it is off for 0.1, 0.2, 0.3 or 0.5 s
    WWVB    it drops for 0.2, 0.5 or 0.8 s
    JJY     it is full for 0.2, 0.5 or 0.8 s, then drops
    ALS162  its phase swings by one radian either way in the first 0.1 s
"""

from __future__ import annotations

from typing import NamedTuple

import numpy as np

from ._tools import channel, db, whole


class Sender(NamedTuple):
    name: str
    hz: float
    lat: float
    lon: float
    lengths: tuple[float, ...]  # s, of what follows the second; empty: by its phase
    depth: tuple[float, float]  # the low carrier against the full one, amplitude
    low_first: bool = True


SENDERS = (
    Sender("DCF77", 77.5e3, 50.0167, 9.0, (0.1, 0.2), (0.05, 0.35)),
    Sender("MSF", 60e3, 54.9, -3.2667, (0.1, 0.2, 0.3, 0.5), (0.0, 0.2)),
    Sender("WWVB", 60e3, 40.6833, -105.05, (0.2, 0.5, 0.8), (0.05, 0.4)),
    Sender("JJY", 40e3, 37.3667, 140.85, (0.2, 0.5, 0.8), (0.15, 0.5), False),
    Sender("JJY", 60e3, 33.4667, 130.1833, (0.2, 0.5, 0.8), (0.15, 0.5), False),
    Sender("ALS162", 162e3, 47.1667, 2.2, (), (0.0, 0.0)),
)
RATE = 1000.0
SLIP_HZ = 250.0  # a converter for short wave adds its own error
HALF_HZ = 60.0
RIGHT = 0.8  # of the seconds have to fit
LEVEL_HZ = 100.0
LEAST_S = 20


def _carrier(x: np.ndarray, rate: float, offset: float) -> tuple[np.ndarray, float, float]:
    """(the carrier near `offset` brought to zero at RATE, its offset, noise in 1 Hz)."""
    wide = channel(x, rate, offset, SLIP_HZ + 2 * HALF_HZ, RATE)
    n = wide.size
    power = np.abs(np.fft.fft(wide * np.hanning(n))) ** 2
    f = np.fft.fftfreq(n, 1 / RATE)
    here = np.where(np.abs(f) <= SLIP_HZ, power, 0)
    off = float(f[int(np.argmax(here))])
    beside = (np.abs(f) < SLIP_HZ + HALF_HZ) & (np.abs(f - off) > 1.5 * HALF_HZ)
    noise = float(np.median(np.abs(np.fft.fft(wide)[beside]) ** 2)) / np.log(2) / n / RATE
    base = wide * np.exp(-2j * np.pi * off * np.arange(n) / RATE)
    spec = np.fft.fft(base)
    spec[np.abs(f) > HALF_HZ] = 0
    return np.fft.ifft(spec), off, noise


def _mean(base: np.ndarray) -> np.ndarray:
    """Over 24 ms each: a quarter of the shortest part of a second."""
    return np.convolve(base, np.ones(24) / 24, "same")


def _lengths(amp: np.ndarray, low_first: bool) -> tuple[np.ndarray, float]:
    """(how long the first part of every second lasts, the low amplitude over the high)."""
    size = int(RATE)
    rows = amp[: amp.size // size * size].reshape(-1, size)
    high = float(np.percentile(amp, 90))
    middle = rows.mean(axis=0)
    # The second begins where all of them fall (or rise) together: steepest over 30 ms.
    step = np.roll(middle, -15) - np.roll(middle, 15)
    start = int(np.argmin(step) if low_first else np.argmax(step))
    amp = amp[start:]
    rows = amp[: amp.size // size * size].reshape(-1, size)
    early = rows[:, 30:70] if low_first else rows[:, 880:970]
    low = float(np.median(early))
    is_low = rows < (high + low) / 2
    first = is_low if low_first else ~is_low
    first[:, :20] = first[:, 20:21]  # the edge itself
    ends = np.where(first.all(axis=1), size, np.argmin(first, axis=1))
    return ends / RATE, low / (high + 1e-30)


def fits(base: np.ndarray, s: Sender) -> tuple[bool, float]:
    """(whether the seconds have the shape of this sender, the share that does)."""
    if base.size < LEAST_S * RATE:
        return False, 0.0
    if not s.lengths:
        return _swings(base)
    lengths, low = _lengths(np.abs(_mean(base)), s.low_first)
    good = np.zeros(lengths.size, bool)
    for want in s.lengths:
        good |= np.abs(lengths - want) < 0.035
    share = float(good.mean())
    # A carrier with one length only is a machine that blinks. A minute has both.
    kinds = sum(bool((np.abs(lengths - want) < 0.035).any()) for want in s.lengths)
    return share >= RIGHT and s.depth[0] <= low <= s.depth[1] and kinds > 1, share


def _swings(base: np.ndarray) -> tuple[bool, float]:
    """ALS162: the mean second holds one swing of the phase, up and down, 0.1 s long.
    What else it sends by its phase cancels out in the mean."""
    amp = np.abs(_mean(base))
    if np.percentile(amp, 5) < 0.4 * np.percentile(amp, 95):
        return False, 0.0  # its carrier never drops
    turn = np.angle(base[1:] * np.conj(base[:-1]))
    phase = np.cumsum(turn - np.median(turn))
    size = int(RATE)
    rows = phase[: phase.size // size * size].reshape(-1, size)
    ends = np.arange(size) / size
    rows = rows - rows[:, :1] - (rows[:, -1:] - rows[:, :1]) * ends
    mean = np.median(rows, axis=0)
    t = np.arange(100) / 1000
    shape = np.interp(t, [0, 0.025, 0.075, 0.1], [0, 1, -1, 0])
    wide = np.zeros(size)
    wide[:100] = shape
    both = np.fft.ifft(np.fft.fft(mean - mean.mean()) * np.conj(np.fft.fft(wide))).real
    size_of = both / float((shape**2).sum())  # rad
    k = int(np.argmax(np.abs(size_of)))
    left = np.roll(mean, -k)
    left = left[150:900] - left[150:900].mean()
    against = abs(float(size_of[k])) / (float(np.std(left)) + 1e-9)
    return bool(0.5 < abs(size_of[k]) < 2.5 and against > 4), round(min(1.0, against / 10), 2)


def read(path, centre: float, t0=None, memory=None) -> dict:
    x, rate = whole(path)
    out = []
    for s in SENDERS:
        if abs(s.hz - centre) > 0.4 * rate:
            continue
        base, off, noise = _carrier(x, rate, s.hz - centre)
        good, share = fits(base, s)
        if good:
            high = float(np.percentile(np.abs(_mean(base)), 80)) ** 2
            out.append({"frequency_hz": round(s.hz), "name": s.name, "lat": s.lat, "lon": s.lon,
                        "seconds_right": round(share, 2), "error_hz": round(off, 1),
                        "level_db": round(db(high / (noise * LEVEL_HZ)), 1)})  # fmt: skip
    return {"senders": out}


def simulate(name: str, snr_db: float, seconds: float = 60, rate: float = 8000.0,
             off: float = 3.0, seed: int = 1, hz: float | None = None) -> np.ndarray:  # fmt: skip
    """Made-up seconds of one sender, with its carrier `off` Hz beside its frequency."""
    s = next(s for s in SENDERS if s.name == name and hz in (None, s.hz))
    rng = np.random.default_rng(seed)
    n = int(seconds * rate)
    amp, phase = np.ones(n), np.zeros(n)
    low = {"DCF77": 0.15, "MSF": 0.0, "WWVB": 0.14, "JJY": 0.32}.get(name, 1.0)
    for k in range(int(seconds) + 1):
        a = round((k + 0.37) * rate)
        if name == "ALS162":
            t = np.arange(round(0.1 * rate)) / rate
            swing = np.interp(t, [0, 0.025, 0.075, 0.1], [0, 1, -1, 0])[: max(0, n - a)]
            phase[a : a + swing.size] = swing if k % 60 != 59 else 0
            b = a + round(0.3 * rate)  # and what else it sends
            other = rng.choice([-0.4, 0.4]) * swing
            phase[b : b + other.size] = other[: max(0, n - b)]
            continue
        if name == "DCF77" and k % 60 == 59:
            continue
        length = round(rng.choice(s.lengths) * rate)
        if s.low_first:
            amp[a : a + length] = low
        else:
            amp[a + length : a + int(rate)] = low
    x = amp * np.exp(1j * (phase + 2 * np.pi * off * np.arange(n) / rate))
    noise = rng.normal(size=n) + 1j * rng.normal(size=n)
    level = 10 ** (snr_db / 20) * np.sqrt(2 * LEVEL_HZ / rate)
    return (level * x + noise).astype(np.complex64)
