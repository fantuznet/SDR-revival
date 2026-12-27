"""TETRAPOL physical layer: GMSK at 8000 bit/s, timing, frequency and the frame grid.

One carrier is 8000 bit/s of GMSK (BT 0.25) in a channel of 12.5 or 10 kHz, in frames of
160 bits (20 ms) that begin with the same 8 bits (PAS 0001-2, clauses 5 and 6). The bits are
sent differentially: whether a bit differs from the one before it decides which way the phase
turns. A base station turns it the opposite way to a radio, so the sign of the
synchronisation bits also tells who is sending.

The receiver is coherent. Turned back a quarter turn per bit, GMSK is one pulse per bit with
the bit as its sign (Laurent, 1986), so one wrong bit does not spoil the next one too, as it
would in a receiver that compares neighbours:

1. The square of the signal has two lines, half a bit rate above and below twice the
   frequency error. Their places give the error, their phases the middle of a bit.
2. A filter shaped like the pulse, then one sample per bit.
3. What is left of the phase comes from the square again, averaged over a hundredth of a second.

The sign stays unknown and may change on the way. That does no harm: the coding of the UHF
version only looks at products of neighbours.

All chunks share one count of bits, so a clock that is off by some parts per million moves
the bits but never drops one.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .. import fastfft
from .coding import FRAME_BITS, SYNC

BIT_RATE = 8_000.0
SPS = 8
WORK_RATE = BIT_RATE * SPS  # 64 kS/s
BT = 0.25
PULSE_BITS = 4  # the Gauss filter is cut to this length
FRAME_S = FRAME_BITS / BIT_RATE
KEEP_HZ = 7_500.0  # what is kept of a channel, each side
CHUNK_S = 0.4  # frequency and timing are taken anew this often
SEARCH_HZ = 2_500.0  # how far a carrier may lie from where it is looked for
MIN_QUALITY = 0.05  # strength of the two lines: noise 0.03, a DMR channel to 0.08, TETRAPOL 0.12
OTHER_HZ = 100.0  # a chunk that is off by more than this from the others is tried twice
SMOOTH = 81  # bits the phase is averaged over
MARGIN = 64  # bits read before and after a chunk
MIN_MATCH = 0.4  # of the synchronisation bits, averaged over the frames of a run
NEXT_MATCH = 0.65  # a place that fits this much as well as the best one may be the right one
MAX_PLACES = 8
DOWN, UP = "down", "up"

# The synchronisation bits, each against the one before it: +1 = the same, -1 = another.
_SYNC_STEPS = 1.0 - 2.0 * (SYNC[1:] ^ SYNC[:-1])


# --- the pulse --------------------------------------------------------------


def frequency_pulse() -> np.ndarray:
    """How one bit turns the phase over time: a bit long, smoothed by the Gauss filter, sum 1."""
    t = (np.arange(PULSE_BITS * SPS) + 0.5) / SPS - PULSE_BITS / 2
    k = math.pi * BT * math.sqrt(2 / math.log(2))
    g = np.array([math.erf(k * (x + 0.5)) - math.erf(k * (x - 0.5)) for x in t])
    return g / g.sum()


def main_pulse() -> np.ndarray:
    """The amplitude pulse that carries almost all of a GMSK signal, five bits long, energy 1."""
    turned = np.concatenate([[0.0], np.cumsum(frequency_pulse())]) * math.pi / 2
    s = np.sin(np.concatenate([turned, turned[-2::-1]]))
    n = (PULSE_BITS + 1) * SPS + 1
    pulse = np.prod([s[i * SPS : i * SPS + n] for i in range(PULSE_BITS)], axis=0)
    return pulse / math.sqrt(np.sum(pulse**2))


_PULSE = main_pulse()


def modulate(bits: np.ndarray, direction: str = DOWN, phase: float = 0.0) -> np.ndarray:
    """Baseband of a bit stream at 64 kS/s, amplitude 1."""
    bits = np.asarray(bits, np.uint8)
    steps = bits ^ np.concatenate([[0], bits[:-1]]).astype(np.uint8)
    turns = 1.0 - 2.0 * steps
    if direction == DOWN:
        turns = -turns
    up = np.zeros(len(turns) * SPS)
    up[::SPS] = turns
    freq = np.convolve(up, frequency_pulse())
    return np.exp(1j * (phase + np.cumsum(freq) * math.pi / 2))[: len(up)]


# --- one channel out of a wide recording --------------------------------------


def channel(spec: np.ndarray, rate: float, offset_hz: float) -> np.ndarray:
    """The channel at offset_hz as baseband at 64 kS/s, from the FFT of a recording."""
    n = len(spec)
    m = max(1, round(n * WORK_RATE / rate))
    shift = round(offset_hz * n / rate)
    half = min(round(KEEP_HZ * n / rate), m // 2, n // 2)
    keep = np.zeros(m, complex)
    bins = np.arange(-half, half)
    keep[bins] = spec[(bins + shift) % n]
    x = np.fft.ifft(keep) * (m / n)
    # A shift by whole bins leaves a rest: take it off here.
    rest = offset_hz - shift * rate / n
    return x * np.exp(-2j * math.pi * rest / WORK_RATE * np.arange(m)) if rest else x


# --- from samples to bits -----------------------------------------------------

_BEAT = np.exp(-1j * math.pi * BIT_RATE / WORK_RATE * np.arange(2 * SPS))  # half the bit rate


@dataclass
class Bits:
    """What a stretch of one carrier gave: one soft value per bit, sign unknown."""

    soft: np.ndarray  # median size 1; positive or negative = one of two bits
    runs: list[tuple[int, int]] = field(default_factory=list)  # bits [from, to) with a signal
    offsets_hz: list[float] = field(default_factory=list)  # of every chunk with a signal
    quality: list[float] = field(default_factory=list)  # of every chunk


def _lines(x: np.ndarray) -> float:
    """The frequency error (Hz) at which the square of x has its two lines."""
    size = fastfft.good_size(2 * len(x))
    longer = np.zeros(size, np.complex64)
    longer[: len(x)] = x * x
    power = np.abs(fastfft.fft(longer))
    hz = WORK_RATE / size
    half, reach = round(BIT_RATE / 2 / hz), round(2 * SEARCH_HZ / hz)
    at = np.arange(-reach, reach + 1)
    both = power[(at + half) % size] * power[(at - half) % size]
    return float(at[int(np.argmax(both))]) * hz / 2


def _tuned(x: np.ndarray, n: np.ndarray, error: float) -> tuple[np.ndarray, float, float]:
    """(samples at the right frequency and filtered, where the middle of a bit is, quality).

    `n`: the numbers of the samples of x. Quality is the strength of the two lines."""
    y = fastfft.filter_same(x * np.exp(-2j * math.pi * error / WORK_RATE * n), _PULSE)
    square = y * y
    beat = _BEAT[n % len(_BEAT)]
    above, below = np.sum(square * beat), np.sum(square * np.conj(beat))
    quality = 2 * math.sqrt(abs(above) * abs(below)) / max(np.sum(np.abs(square)), 1e-30)
    return y, float(np.angle(below * np.conj(above))) / (2 * math.pi) * SPS, quality


def demodulate(x: np.ndarray) -> Bits:
    """Soft bits of a channel at 64 kS/s whose carrier lies within SEARCH_HZ of its middle."""
    x = np.asarray(x, complex)
    core = round(CHUNK_S * WORK_RATE)
    chunks = max(1, len(x) // core)
    out = Bits(np.zeros(len(x) // SPS + 1))
    margin = MARGIN * SPS
    turn = np.exp(-0.5j * math.pi * np.arange(4))
    ends = [len(x) if c == chunks - 1 else (c + 1) * core for c in range(chunks)]
    spans = [(max(0, c * core - margin), min(len(x), end + margin)) for c, end in enumerate(ends)]
    if spans[-1][1] - spans[-1][0] < 4 * margin:
        return out
    errors = [_lines(x[lo:hi]) for lo, hi in spans]
    usual = float(np.median(errors))
    middle = None  # of bit 0, in samples; follows the clock from chunk to chunk
    done = 0
    for c, ((lo, hi), end, error) in enumerate(zip(spans, ends, errors, strict=True)):
        n = np.arange(lo, hi)
        y, here, quality = _tuned(x[lo:hi], n, error)
        if abs(error - usual) > OTHER_HZ:
            # The lines of a frame that repeats may lie as the right ones do, somewhere else.
            other = _tuned(x[lo:hi], n, usual)
            if other[2] > quality:
                error, (y, here, quality) = usual, other
        out.quality.append(quality)
        good = quality >= MIN_QUALITY
        if good:
            near = SPS / 2 if middle is None else middle
            middle = here + SPS * round((near - here) / SPS)
        elif middle is None:
            continue
        first = max(done, math.ceil((c * core - middle) / SPS), 0)
        last = min(math.ceil((end - middle) / SPS), len(out.soft))
        done = last
        if not good:
            continue
        out.offsets_hz.append(error)
        k = np.arange(first - MARGIN, last + MARGIN)
        at = middle + k * SPS - lo
        inside = (at >= 0) & (at < len(y) - 1)
        k, at = k[inside], at[inside]
        whole = at.astype(int)
        part = at - whole
        s = (y[whole] * (1 - part) + y[whole + 1] * part) * turn[k % 4]
        slow = np.convolve(s * s, np.ones(SMOOTH), mode="same")
        s = (s * np.exp(-0.5j * np.unwrap(np.angle(slow)))).real
        s /= max(float(np.median(np.abs(s))), 1e-30)
        mine = (k >= first) & (k < last)
        out.soft[k[mine]] = s[mine]
        if out.runs and out.runs[-1][1] == first:
            out.runs[-1] = (out.runs[-1][0], last)
        else:
            out.runs.append((first, last))
    return out


# --- the frame grid -------------------------------------------------------------


@dataclass
class Frames:
    """Frames that follow each other without a gap."""

    direction: str
    first_bit: int  # where the first one begins in the count of bits
    soft: np.ndarray  # (N, 160), positive = 0, up to one sign for all
    match: float  # of the synchronisation bits, 1 = all


def find_frames(bits: Bits) -> list[list[Frames]]:
    """For every stretch with a signal: the places where its frames may begin, best first.

    A channel at rest repeats one frame for ever. Then seven bits that look like the
    synchronisation may stand elsewhere in every frame too, and only reading tells which.
    """
    out = []
    for start, end in bits.runs:
        a = bits.soft[start:end]
        rows = (len(a) - len(SYNC)) // FRAME_BITS
        if rows < 4:
            continue
        steps = np.clip(a[1:] * a[:-1], -1.5, 1.5)
        fits = np.correlate(steps, _SYNC_STEPS, mode="valid")[: rows * FRAME_BITS]
        match = fits.reshape(rows, FRAME_BITS).mean(axis=0) / len(_SYNC_STEPS)
        order = np.argsort(-np.abs(match))[:MAX_PLACES]
        least = max(MIN_MATCH, 5 / math.sqrt(rows * len(_SYNC_STEPS)))
        if abs(match[order[0]]) < least:
            continue
        least = max(least, NEXT_MATCH * abs(match[order[0]]))
        out.append([_cut(a, start, p, match[p]) for p in order if abs(match[p]) >= least])
    return out


def _cut(a: np.ndarray, start: int, place: int, match: float) -> Frames:
    """The frames of a stretch that begin at one place of it."""
    direction = UP if match > 0 else DOWN
    whole = (len(a) - place) // FRAME_BITS
    a = a[place : place + whole * FRAME_BITS]
    if direction == DOWN:
        a = a * (1.0 - 2.0 * (np.arange(len(a)) & 1))
    return Frames(direction, start + int(place), a.reshape(-1, FRAME_BITS), float(abs(match)))
