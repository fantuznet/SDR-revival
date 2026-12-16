"""Fox-hunt meter (Mayhem's Fox Hunt / Level): find a hidden transmitter by ear.

The channel level becomes a bar with a peak marker and a beep whose pitch
(and repeat rate) rises as the signal gets stronger, so you can walk with a
directional antenna and listen instead of staring at a screen. The range
follows the signal: the lowest level of the last minute is the bottom of
the scale, so the meter does not pin when you get close; add an attenuator
(or use the body-shielding trick) in the last metres anyway.
"""

from __future__ import annotations

import math
from collections import deque

import numpy as np

from .common import channel

LOW_HZ, HIGH_HZ = 300.0, 2000.0
SPAN_DB = 40.0


def level_db(iq: np.ndarray, rate: float, offset: float, bw: float) -> float:
    y, _ = channel(iq, rate, offset, bw)
    p = float(np.mean(np.abs(y) ** 2)) if y.size else 0.0
    return 10 * math.log10(max(p, 1e-20))


def pitch(level: float, floor: float, span: float = SPAN_DB) -> float:
    """Level to beep pitch: floor -> 300 Hz, floor + span -> 2 kHz (log scale)."""
    x = min(1.0, max(0.0, (level - floor) / span))
    return LOW_HZ * (HIGH_HZ / LOW_HZ) ** x


def beep(
    freq: float,
    rate: int = 8000,
    period: float = 0.25,
    duty: float = 0.5,
    seconds: float = 0.1,
    phase: float = 0.0,
) -> tuple[np.ndarray, float]:
    """`seconds` of beeping audio (int16) at freq; returns (audio, next phase)."""
    n = int(rate * seconds)
    t = phase + np.arange(n) / rate
    on = (t % period) < period * duty
    ramp = np.sin(2 * np.pi * freq * t) * on
    return (0.5 * 32767 * ramp).astype("<i2"), phase + n / rate


def bar(level: float, floor: float, peak: float, width: int = 40, span: float = SPAN_DB) -> str:
    def col(v):
        return round(min(1.0, max(0.0, (v - floor) / span)) * width)

    n, p = col(level), col(peak)
    cells = ["█" if i < n else " " for i in range(width)]
    if 0 <= p < width:
        cells[p] = "|"
    return "[" + "".join(cells) + f"] {level:6.1f} dB (+{level - floor:4.1f})"


class Meter:
    """Running floor (lowest of the last minute) and a peak that decays slowly."""

    def __init__(self, updates_per_s: float = 10.0, history_s: float = 60.0):
        self.hist: deque[float] = deque(maxlen=max(2, int(updates_per_s * history_s)))
        self.peak = -200.0
        self.decay = 3.0 / updates_per_s  # dB per update

    def update(self, level: float) -> tuple[float, float]:
        self.hist.append(level)
        self.peak = max(level, self.peak - self.decay)
        return min(self.hist), self.peak


def simulated_walk(rate: float, steps: int = 40, block: int = 20000, seed: int = 3):
    """A fox that gets closer: a carrier whose level climbs 1 dB per update."""
    rng = np.random.default_rng(seed)
    t = np.arange(block) / rate
    tone = np.exp(2j * np.pi * 10e3 * t).astype(np.complex64)
    for i in range(steps):
        amp = 10 ** ((-70 + i) / 20)
        noise = 1e-4 * (rng.standard_normal(block) + 1j * rng.standard_normal(block))
        yield i * block, (amp * tone + noise).astype(np.complex64)
