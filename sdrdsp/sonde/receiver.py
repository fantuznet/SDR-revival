"""RS41 frames out of a radio signal: 4800 bit/s frequency shift keying.

Each second the sonde sends 40 bytes of alternating bits, a fixed header of 64
bits and the frame. The header gives the place, the centre frequency and the
polarity. Then the bit clock is fitted over the whole frame, because the clocks
of sonde and radio differ a little.
"""

from __future__ import annotations

from typing import NamedTuple

import numpy as np

from .. import fastfft
from . import rs41

BIT_RATE = 4800
STEPS = 8  # places looked at per bit
HALF_HZ = 6_000  # half the width of the signal
MIN_MATCH = 0.75  # correlation with the header: 1 is perfect, noise stays under 0.6
DRIFT = np.arange(-200, 201, 25) * 1e-6  # clock error
SHIFT = np.arange(-2, 2.5, 0.5)  # in steps

HEADER_BITS = np.unpackbits(
    np.frombuffer(rs41.scramble(rs41.HEADER), np.uint8), bitorder="little"
).astype(float)


class Burst(NamedTuple):
    at: float  # seconds from the start to the header
    raw: bytes  # descrambled, not yet repaired
    centre: float  # centre of the two tones (Hz)


def discriminate(iq: np.ndarray, rate: float) -> np.ndarray:
    """Frequency over time (Hz) of one signal around 0 Hz."""
    n = round(rate / 2000)
    taps = np.sinc((2 * HALF_HZ / rate) * np.arange(-n, n + 1)) * np.hamming(2 * n + 1)
    x = fastfft.filter_same(iq, taps / taps.sum())
    return np.angle(x[1:] * x[:-1].conj()) * (rate / (2 * np.pi))


def _bit_means(signal: np.ndarray, rate: float) -> np.ndarray:
    """The mean over one bit around every step."""
    total = np.concatenate([[0.0], np.cumsum(signal - signal.mean())])
    bit = rate / BIT_RATE
    at = np.arange(0, len(signal) - bit, bit / STEPS)
    grid = np.arange(len(total))
    return (np.interp(at + bit, grid, total) - np.interp(at, grid, total)) / bit


def _headers(bits: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Where the header is, and its correlation (negative: the spectrum is mirrored)."""
    span = (len(HEADER_BITS) - 1) * STEPS + 1
    if len(bits) < span:
        return np.zeros(0, int), np.zeros(0)
    pattern = np.zeros(span)
    pattern[::STEPS] = HEADER_BITS - HEADER_BITS.mean()
    ones = np.zeros(span)
    ones[::STEPS] = 1
    size = len(HEADER_BITS)
    match = _correlate(bits, pattern)
    mean = _correlate(bits, ones) / size
    power = np.maximum(_correlate(bits**2, ones) / size - mean**2, 0)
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


def _slice(bits: np.ndarray, start: int, count: int, sign: float) -> tuple[bytes, float]:
    """`count` bits from `start`, on the clock that opens the eye widest."""
    first = max(0, start - STEPS)
    bits = bits[first : start + (count + 2) * STEPS]  # with room for the clock error
    start -= first
    grid = np.arange(len(bits))
    steps = STEPS * np.arange(count)
    head = bits[start + steps[: len(HEADER_BITS)]]
    centre = (head[HEADER_BITS > 0].mean() + head[HEADER_BITS == 0].mean()) / 2
    best, value = -1.0, head
    for drift in DRIFT:
        for shift in SHIFT:
            y = np.interp(start + shift + steps * (1 + drift), grid, bits) - centre
            if (opening := np.abs(y).sum()) > best:
                best, value = opening, y
    middle = (value[value > 0].mean() + value[value < 0].mean()) / 2 if np.ptp(value) else 0.0
    ones = (value - middle) * sign > 0
    raw = np.packbits(ones[: count // 8 * 8], bitorder="little").tobytes()
    return rs41.scramble(raw), centre + middle


def frames_in(signal: np.ndarray, rate: float) -> list[Burst]:
    """Whole frames in an FM demodulated signal (frequency over time, in any unit)."""
    if len(signal) < rate * 8 * rs41.FRAME / BIT_RATE:
        return []
    mean = float(np.mean(signal))
    bits = _bit_means(signal, rate)
    out = []
    for start, match in zip(*_headers(bits), strict=True):
        left = (len(bits) - 1 - start) // STEPS + 1
        if left < 8 * rs41.FRAME:
            break
        count = 8 * min(rs41.EXTENDED, left // 8)
        sign = 1.0 if match > 0 else -1.0
        raw, centre = _slice(bits, start, 8 * rs41.FRAME, sign)
        flag = raw[rs41.LENGTH_AT]
        if (flag ^ rs41.LONG).bit_count() < 4 and count == 8 * rs41.EXTENDED:
            raw, centre = _slice(bits, start, count, sign)
        out.append(Burst(start / STEPS / BIT_RATE, raw, centre + mean))
    return out


def frames(iq: np.ndarray, rate: float) -> list[Burst]:
    """Whole frames in the I/Q samples of one signal around 0 Hz."""
    if len(iq) < 2:
        return []
    return frames_in(discriminate(iq, rate), rate)
