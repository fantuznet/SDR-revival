"""Frames out of a radio signal: the frequency shift keying all makes use.

A sonde repeats a fixed header in front of every frame. The header gives the
place, the centre frequency and the polarity. Then the symbol clock is fitted
over the whole frame, because the clocks of sonde and radio differ a little.
Each make has its own symbol rate, header and width (`Air`). What the symbols
mean is up to its module.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import NamedTuple

import numpy as np

from .. import fastfft
from . import rs41

STEPS = 8  # places looked at per symbol
MIN_MATCH = 0.75  # correlation with the header: 1 is perfect, noise stays under 0.6
DRIFT = np.arange(-200, 201, 25) * 1e-6  # clock error
SHIFT = np.arange(-2, 2.5, 0.5)  # in steps


class Air(NamedTuple):
    """How one make sends."""

    rate: float  # symbols per second
    header: np.ndarray  # its symbols, 0 or 1
    half_hz: float  # half the width of the signal
    least: int  # symbols of the shortest frame, with the header
    drift: np.ndarray = DRIFT


RS41 = Air(
    4800,
    np.unpackbits(np.frombuffer(rs41.scramble(rs41.HEADER), np.uint8), bitorder="little").astype(
        float
    ),
    6_000,
    8 * rs41.FRAME,
)
BIT_RATE = RS41.rate


class Burst(NamedTuple):
    at: float  # seconds from the start to the header
    raw: bytes  # descrambled, not yet repaired
    centre: float  # centre of the two tones (Hz)


def discriminate(iq: np.ndarray, rate: float, half_hz: float = RS41.half_hz) -> np.ndarray:
    """Frequency over time (Hz) of one signal around 0 Hz."""
    n = round(rate / 2000)
    taps = np.sinc((2 * half_hz / rate) * np.arange(-n, n + 1)) * np.hamming(2 * n + 1)
    x = fastfft.filter_same(iq, taps / taps.sum())
    return np.angle(x[1:] * x[:-1].conj()) * (rate / (2 * np.pi))


class Signal:
    """One signal around 0 Hz, demodulated once for each width asked for."""

    def __init__(self, iq: np.ndarray, rate: float):
        self.iq, self.rate = iq, rate
        self._seen: dict[float, np.ndarray] = {}

    def frequency(self, half_hz: float) -> np.ndarray:
        if len(self.iq) < 2:
            return np.zeros(0)
        if half_hz not in self._seen:
            self._seen[half_hz] = discriminate(self.iq, self.rate, half_hz)
        return self._seen[half_hz]


def _means(signal: np.ndarray, rate: float, symbols: float) -> np.ndarray:
    """The mean over one symbol around every step."""
    total = np.concatenate([[0.0], np.cumsum(signal - signal.mean())])
    size = rate / symbols
    at = np.arange(0, len(signal) - size, size / STEPS)
    grid = np.arange(len(total))
    return (np.interp(at + size, grid, total) - np.interp(at, grid, total)) / size


def _headers(means: np.ndarray, header: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Where the header is, and its correlation (negative: the spectrum is mirrored)."""
    size = len(header)
    span = (size - 1) * STEPS + 1
    if len(means) < span:
        return np.zeros(0, int), np.zeros(0)
    pattern = np.zeros(span)
    pattern[::STEPS] = header - header.mean()
    ones = np.zeros(span)
    ones[::STEPS] = 1
    match = _correlate(means, pattern)
    mean = _correlate(means, ones) / size
    power = np.maximum(_correlate(means**2, ones) / size - mean**2, 0)
    match /= np.sqrt(power) * np.linalg.norm(pattern) * np.sqrt(size) + 1e-9
    near = 4 * STEPS
    strongest = np.lib.stride_tricks.sliding_window_view(np.pad(np.abs(match), near), 2 * near + 1)
    loud = np.flatnonzero(np.abs(match) >= MIN_MATCH)
    peaks = loud[np.argmax(strongest[loud], axis=1) == near]
    return peaks, match[peaks]


def _correlate(x: np.ndarray, pattern: np.ndarray) -> np.ndarray:
    n = len(x)
    size = 1 << int(np.ceil(np.log2(n + len(pattern))))
    y = np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(pattern, size).conj(), size)
    return y[: n - len(pattern) + 1]


class Start(NamedTuple):
    """A header, and whatever follows it."""

    at: float  # seconds from the start of the signal
    room: int  # symbols from the header to the end
    upright: bool  # False: the two tones are swapped
    means: np.ndarray
    step: int
    air: Air
    mean: float

    def symbols(self, count: int) -> tuple[np.ndarray, float]:
        """`count` symbols on the clock that opens the eye widest, and the centre (Hz).

        A positive value is a one, a small one is a doubtful one.
        """
        header = self.air.header
        first = max(0, self.step - STEPS)
        # with room for the clock error
        stretch = 1 + np.abs(self.air.drift).max()
        means = self.means[first : self.step + round((count + 2) * STEPS * stretch)]
        start = self.step - first
        grid = np.arange(len(means))
        steps = STEPS * np.arange(count)
        head = means[start + steps[: len(header)]]
        centre = (head[header > 0].mean() + head[header == 0].mean()) / 2
        best, value = -1.0, head
        for drift in self.air.drift:
            for shift in SHIFT:
                y = np.interp(start + shift + steps * (1 + drift), grid, means) - centre
                if (opening := np.abs(y).sum()) > best:
                    best, value = opening, y
        middle = (value[value > 0].mean() + value[value < 0].mean()) / 2 if np.ptp(value) else 0.0
        return (value - middle) * (1 if self.upright else -1), centre + middle + self.mean


def starts(signal: np.ndarray, rate: float, air: Air) -> Iterator[Start]:
    """Every header with a whole frame behind it in an FM demodulated signal."""
    if len(signal) < rate * air.least / air.rate:
        return
    mean = float(np.mean(signal))
    means = _means(signal, rate, air.rate)
    for step, match in zip(*_headers(means, air.header), strict=True):
        room = (len(means) - 1 - step) // STEPS + 1
        if room < air.least:
            return
        yield Start(step / STEPS / air.rate, room, match > 0, means, int(step), air, mean)


def frames_in(signal: np.ndarray, rate: float) -> list[Burst]:
    """Whole RS41 frames in an FM demodulated signal (frequency over time, in any unit)."""

    def cut(start: Start, size: int) -> tuple[bytes, float]:
        values, centre = start.symbols(8 * size)
        return rs41.scramble(np.packbits(values > 0, bitorder="little").tobytes()), centre

    out = []
    for start in starts(signal, rate, RS41):
        size = min(rs41.EXTENDED, start.room // 8)
        raw, centre = cut(start, rs41.FRAME)
        if (raw[rs41.LENGTH_AT] ^ rs41.LONG).bit_count() < 4 and size == rs41.EXTENDED:
            raw, centre = cut(start, size)
        out.append(Burst(start.at, raw, centre))
    return out


def frames(iq: np.ndarray, rate: float) -> list[Burst]:
    """Whole RS41 frames in the I/Q samples of one signal around 0 Hz."""
    return frames_in(Signal(iq, rate).frequency(RS41.half_hz), rate)
