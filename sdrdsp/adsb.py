"""Aircraft from 1090 MHz samples: a Mode S / ADS-B receiver in numpy.

    sdrdsp adsb rtlsdr --json-dir DIR --lat 47.4 --lon 8.5
    sdrdsp adsb file:recording.sigmf-meta
    some-program | sdrdsp adsb - --rate 2.4M          (ci16_le samples)

On Linux readsb does this, and better tested. It has no Windows version, so
sdrbox runs this module there for the same station (sdrbox/commands.py).

How it works. A transponder sends pulses of half a microsecond: a preamble of
four, then 56 or 112 bits as "pulse, pause" (1) or "pause, pulse" (0). Time is
counted in ticks of about 12 MHz, and the mean level of any half microsecond is a
difference of two running sums (:class:`_Levels`), with its share of the samples at
both ends. So one frame is read at the time it really arrived, not at the nearest
sample. Where the four preamble pulses stand out from the pauses between them and
what follows is louder than the noise, the bits are read and the 24 parity bits
decide whether it was a frame.

The bits are read twice. Once from the levels, pulse against pause. And once with
the phase, which reads weaker frames: all pulses of a frame are pieces of one
carrier, so its half microseconds, taken as a series, have a line in their
spectrum (:class:`_Sums`, :func:`_by_phase`). The line tells the carrier's offset
and phase, noise has none, and a bit is the sign of pulse minus pause along the
carrier. At 2.4 MS/s a sample often covers the end of one bit and the start of the
next; what the neighbours left in it is taken out (:func:`_unmixed`).

Wrong bits are repaired where the parity leaves room for it, among the least certain
ones, where pulse and pause were almost equal:

- Extended squitters (DF 17, 18) carry their address in clear: any single bit, or up
  to three of the twelve least certain ones. Such a frame names a new aircraft only
  when a second one brings the same address.
- For an aircraft that is known, type and address are given (:func:`_of_known`), so up
  to four of the twenty least certain among the other bits. Its all-call replies (DF 11)
  have hardly anything else to say.
- Answers to radars (DF 0, 4, 5, 16, 20, 21) have the address mixed into the parity,
  so they count only for aircraft that were named within the last minute. Up to two of
  the twelve, but such an answer must say what that aircraft said before.

What an aircraft says must also fit its track (:class:`Sky`). Known is only what this
antenna heard itself.
An aircraft is shown from its second message on, as readsb does it.

aircraft.json has the fields of readsb that sdrbox reads, and one of its own: `es`, how
many extended squitters of each kind were read from this aircraft since it is followed,
[position in the air, position on the ground, velocity, identity, mark]. Aircraft send
those at known rates, so the difference of two such rows says how much of it arrives here
(sdrbox/reachcount.py). The mark is a number that changes when the counts start again.
Positions follow
ICAO Annex 10 (sdrdsp/modes.py; "The 1090 MHz Riddle" by Junzi Sun). An even and an odd
message within ten seconds say where an aircraft is. A weak antenna seldom hears both, so
:meth:`Sky._alone` also takes the place from one message, where it can be sure of the zone.
"""

from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import math
import os
import signal
import sys
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from . import modes
from .fastfft import backend
from .helpers import HelperGone, Helpers, Later

PULSE = 0.5e-6  # seconds
# In pulses from the start of the preamble:
PULSES = (0, 2, 7, 9)
PAUSES = (1, 3, 4, 5, 6, 8, 10, 11, 12, 13)
DATA = 16
FRAME = DATA + 2 * 112
SHORTEST = DATA + 2 * 56
LAST = max(PAUSES) + 1
STEP = 2  # ticks between two looks for a preamble
ROWS = 8192  # so many looks at a time stay in the processor's cache
FINE = 10e6  # ticks a second, at least
MIN_RATE, MAX_RATE = 2_400_000, 12_000_000
ABOVE = 1.2  # pulses less half the pauses, over the median level
CONTRAST = 1.4  # pulses over pauses, at least
LOUD, LATE = 1.12, 1.08  # what follows a preamble, and its second half, over the noise's
CALM = 16  # mean level, which is the median over so many half microseconds
CLEAR = 2.0  # the same where the levels alone may be enough
LINE = 22.0  # the carrier's line over the power of all half microseconds; noise hardly gets to 20
WHOLE = {112: 24.0, 224: 45.0}  # the same for the data of whole frames
PREAMBLE = 0.3  # pulses over pauses in the preamble, of what a pulse in the data has
PULSE_LEVEL = 1.5  # of a pulse, over the mean difference of pulse and pause
MOMENTS = np.arange(-2, 3)  # ticks beside a preamble where a frame is read with the phase,
KEEP = 3  # at the best ones of them
ROUNDS = 4  # in which each bit tells its neighbours what is left of it in them
SURE = 0.5  # of the first bit, in pulses: read only the length it stands for

SQUITTER = (17, 18)
# Who sent a DF 18, by its last three bits, in readsb's words. 3 (coarse) and 4 (about the
# ground station) have another form.
RELAYED = {2: "tisb_icao", 5: "tisb_other", 6: "adsr_icao"}
SENT_BY = {0: "adsb_icao_nt", 1: "adsb_other", **RELAYED}
LONG = (16, 17, 18, 20, 21)
SHORT = (0, 4, 5, 11)
MASKED = (0, 4, 5, 16, 20, 21)  # address and parity in one
AIRBORNE, SURFACE, VELOCITY, IDENTITY = range(4)  # places in Aircraft.counts
KNOWN_S = 60.0
BLOCK_S = 0.1
PACE_S, BUSY, REST_S = 5.0, 0.9, 60.0  # look so often if the decoder takes more of the time
SLOW = 3  # so many looks in a row before it says that a lighter decoder is needed
HELP = 0.5  # above that other processes help
WAITING = 50e6  # bytes of samples kept while something else keeps the computer busy
TELL_S = 10
# The rate and gain a radio starts at here; its other defaults are in devices.py.
RADIO_RATE = {"rtlsdr": 2_400_000, "hackrf": 4_000_000, "bladerf": 4_000_000, "sdrplay": 3_000_000}
RADIO_GAIN = {"rtlsdr": 49.6, "airspy": 18}
BAND_USED = 2e6  # Hz around 1090 MHz: a HackRF's filter keeps the rest out (hackrf.py)
FORGET_S = 300.0
UNSURE, REPAIRS = 12, 3  # look for so many wrong bits among so many that were unsure
WIDER = 20  # the same for an aircraft known already, with up to 4 wrong bits
DOUBT = 2.0  # what may speak against such a frame, in bits of the usual strength
FEET, FEET_S = 2000, 200  # an altitude, and
CLIMB, CLIMB_S = 200, 100  # that of a repaired answer to a radar, and
KM, KM_S = 2.0, 0.4  # a position, may move so far, and so much more each second
# A position from one message is right only within half a zone of the place it is counted from.
HALF_KM = {modes.AIR: 333.0, modes.GROUND: 83.0}
LOW_FT = 5000  # so low, the Earth's curve hides an aircraft before that: 300 km from an antenna
# that stands 1000 m above the land
HALVES_S = {modes.AIR: 60.0, modes.GROUND: 30.0}  # an even and an odd one so far apart,
AGREE_KM = {modes.AIR: 3.0, modes.GROUND: 1.0}  # that agree so well, were in the same zone:
# otherwise they would differ by 11 km and more, on the ground 2.8 km


# -- parity -------------------------------------------------------------------------


def _syndromes(size: int) -> np.ndarray:
    """What one wrong bit at each place of a frame of `size` bits does to its parity."""
    out = np.zeros(size, np.int64)
    for k in range(size):
        bits = np.zeros(size, np.uint8)
        bits[k] = 1
        frame = np.packbits(bits).tobytes()
        out[k] = modes.crc24(frame[:-3]) ^ int.from_bytes(frame[-3:], "big")
    return out


_BITS = {112: _syndromes(112), 56: _syndromes(56)}
# Every choice of up to REPAIRS among UNSURE bits; UNSURE itself stands for none.
_CHOICES = np.array(
    [
        c + (UNSURE,) * (REPAIRS - len(c))
        for n in range(1, REPAIRS + 1)
        for c in itertools.combinations(range(UNSURE), n)
    ]
)
_PAIRS = np.array(  # up to two of WIDER bits; WIDER itself stands for none
    [(WIDER, WIDER), *((k, WIDER) for k in range(WIDER)), *itertools.combinations(range(WIDER), 2)]
)
_TYPE = np.array([16, 8, 4, 2, 1])
_LONG, _SHORT, _MASKED, _SQUITTER = (
    np.isin(np.arange(32), kinds) for kinds in (LONG, SHORT, MASKED, SQUITTER)
)
_PULSES = np.array(PULSES)
_ADDRESS = 1 << np.arange(23, -1, -1, dtype=np.int64)
_WRONG = {int(s): k for k, s in enumerate(_BITS[112]) if k >= 5}  # not in the format itself


def parity(bits: np.ndarray) -> np.ndarray:
    """The parity of frames (one a row) against what they carry: 0 for a clean
    squitter, the address for a masked answer."""
    return np.bitwise_xor.reduce(bits * _BITS[bits.shape[1]], axis=1)


# -- samples to frames --------------------------------------------------------------


def grid_step(rate: int) -> int:
    """Ticks a sample, so that a pulse is a whole number of ticks."""
    # Not below 2.4 MS/s: with two samples a bit, a frame that arrives a quarter
    # sample off has every pulse spread evenly over two of them.
    if not MIN_RATE <= rate <= MAX_RATE:
        raise ValueError("aircraft need a sample rate of 2.4 to 12 MS/s")
    for step in range(1, 21):
        ticks = rate * step * PULSE
        if rate * step >= FINE and abs(ticks - round(ticks)) < 1e-6:
            return step
    raise ValueError(f"no pulse grid for {rate} samples a second; try 2.4M, 2.5M, 3M, 4M or 10M")


@dataclass(frozen=True)
class Frame:
    tick: int  # of its preamble, on the grid of the block
    msg: bytes
    level: float  # mean level of the preamble's pulses, full scale = 1
    address: int
    repaired: int = 0  # bits


class _Sums:
    """Sums of samples over half microseconds, from any tick on. A tick is a part of a
    sample, so the samples at the ends count by the share that is covered."""

    def __init__(self, samples: np.ndarray, half: int, step: int):
        self.samples, self.half, self.step = samples, half, step
        ticks = np.arange(step)[:, None] + half * np.arange(FRAME + 1)
        self.sample = ticks // step
        self.part = (ticks % step / step).astype(np.float32)

    def __call__(self, base: np.ndarray, count: int) -> np.ndarray:
        """The first `count` half microseconds from each tick in `base` on, one row each."""
        phase = base % self.step
        ends = self.sample[:, : count + 1]
        wide = int(ends[-1, -1]) + 1
        rows = sliding_window_view(self.samples, wide)[base // self.step]  # a copy
        at = ends[phase] + wide * np.arange(len(base))[:, None]
        edge = rows.reshape(-1)[at]
        edge *= self.part[phase, : count + 1]
        rows[:, 1:] = np.cumsum(rows, axis=1)[:, :-1]
        rows[:, 0] = 0
        edge += rows.reshape(-1)[at]
        return edge[:, 1:] - edge[:, :-1]


class _Levels(_Sums):
    """The same for the level, which goes without its mean: sums over a whole block stay
    small then, and exact enough in single precision."""

    def __init__(self, iq: np.ndarray, half: int, step: int):
        level = np.abs(iq)
        self.mean = float(level.mean())
        level -= np.float32(self.mean)
        super().__init__(level, half, step)
        self.before = np.cumsum(level) - level

    def until(self, tick) -> np.ndarray:
        """The sum of all before a tick."""
        at = tick // self.step
        return self.before[at] + self.samples[at] * ((tick % self.step) / np.float32(self.step))

    def over(self, tick, halves: int) -> np.ndarray:
        """The mean level of so many half microseconds."""
        ticks = halves * self.half
        return (self.until(tick + ticks) - self.until(tick)) * (self.step / ticks) + self.mean

    def differences(self, base: np.ndarray, bits: int) -> np.ndarray:
        """Pulse minus pause of the data's first bits."""
        sums = self(base + DATA * self.half, 2 * bits)
        return sums[:, ::2] - sums[:, 1::2]


class _Until:
    """The level's running sums at the same phases of many rows, each worked out once."""

    def __init__(self, levels: _Levels, row: int, begin: int, count: int):
        self.levels, self.row, self.begin, self.count = levels, row, begin, count
        self.ends: dict[int, np.ndarray] = {}
        self.pairs: dict[int, np.ndarray] = {}

    def __call__(self, tick: int, count: int) -> np.ndarray:
        """Until this tick of each row."""
        rows, phase = divmod(tick, self.row)
        if (out := self.ends.get(phase)) is None:
            step = self.levels.step
            skip, first = self.row // step, phase // step
            part = slice(self.begin * skip + first, (self.begin + self.count) * skip, skip)
            out = self.levels.before[part]
            if phase % step:
                out = self.levels.samples[part] * np.float32(phase % step / step) + out
            self.ends[phase] = out
        return out[rows : rows + count]

    def pair(self, tick: int, count: int) -> np.ndarray:
        """Two pulses, one of them two half microseconds after the other: the preamble has
        two such pairs."""
        rows, phase = divmod(tick, self.row)
        if (out := self.pairs.get(phase)) is None:
            half = self.levels.half
            some = self.count - (phase + 3 * half) // self.row
            out = self(phase + half, some) - self(phase, some)
            out += self(phase + 3 * half, some)
            out -= self(phase + 2 * half, some)
            self.pairs[phase] = out
        return out[rows : rows + count]


def _candidates(levels: _Levels, end: int) -> tuple[np.ndarray, np.ndarray]:
    """Ticks before `end` where a preamble may start, and how clear each one is: pulses
    over pauses."""
    half, step = levels.half, levels.step
    size = len(levels.samples)
    n = min(end, size * step - (FRAME + 1) * half - 2)
    if n <= STEP:
        return np.empty(0, np.int64), np.empty(0, np.float32)
    # The noise is much the same everywhere, so it is taken from all samples. The pauses
    # of one preamble tell it badly: noise passed for ten times as many preambles, and a
    # quarter of the weakest frames did not.
    noise = float(np.median(levels.over(np.arange(0, n, 41), 1)))
    # Every STEP-th tick is looked at, those of one phase together: then all it takes are a
    # few sums and differences of whole arrays. A row is the time until the same phases
    # come again.
    row = math.lcm(step, STEP)
    looks, rows = row // STEP, (n + row - 1) // row
    width = half / step  # samples
    # Pulses less half the pauses is 0.3 of the pulses' sum less 0.05 of the whole
    # preamble's, over `width`. The mean level is missing in both.
    limit = np.float32((ABOVE * noise - 0.5 * levels.mean) * width / 0.3)
    sixth = np.float32(1 / 6)
    peaks = []
    for first in range(0, rows, ROWS):
        begin = max(0, first - 1)  # one row more at both ends, to compare with
        count = min(first + ROWS, rows) + 1 - begin
        until = _Until(levels, row, begin, count + (LAST * half) // row + 3)
        over, whole = np.empty((looks, count), np.float32), np.empty(count, np.float32)
        for k in range(looks):
            tick = STEP * k
            np.add(until.pair(tick, count), until.pair(tick + 7 * half, count), out=over[k])
            np.subtract(until(tick + LAST * half, count), until(tick, count), out=whole)
            whole *= sixth
            over[k] -= whole
        high = np.flatnonzero(over > limit)
        look, place = np.divmod(high, count)
        inner = (place > 0) & (place < count - 1)
        high, look, place = high[inner], look[inner], place[inner]
        round_ = (looks - 1) * count - 1  # from a row's first look to the last of the row before
        over = over.reshape(-1)
        here = over[high]
        peak = here >= over[np.where(look > 0, high - count, high + round_)]
        peak &= here > over[np.where(look < looks - 1, high + count, high - round_)]
        peaks.append((place[peak] + begin) * row + look[peak] * STEP)
    at = np.sort(np.concatenate(peaks))
    at = at[at < n]
    pulses = levels.over(at[:, None] + _PULSES * half, 1).mean(1)
    whole = levels.over(at, LAST)
    pauses = (whole * LAST - pulses * len(PULSES)) / len(PAUSES)
    clear = (pulses / np.maximum(pauses, 1e-9)).astype(np.float32)
    good = clear > CONTRAST  # not all of a strong frame
    at, clear = at[good], clear[good]
    # A preamble in the noise is mostly noise itself: then there is nothing behind it. An
    # answer of the old kind (Mode A/C) has pulses like a preamble as well, and ends sooner.
    # The noise's mean, because a stick with little gain has noise of one or two steps of its
    # 8 bits, and the median of that says little.
    calm = float(np.median(levels.over(np.arange(0, max(1, n - CALM * half), 397), CALM)))
    size = (SHORTEST - DATA) // 2
    early, late = (levels.over(at + k * half, size) for k in (DATA, DATA + size))
    loud = (early + late > 2 * LOUD * calm) & (late > LATE * calm)
    return at[loud], clear[loud]


def frames(
    iq: np.ndarray,
    rate: int,
    known: Iterable[int] = (),
    end: int | None = None,
    phase: bool = True,
) -> list[Frame]:
    """The frames in a block of samples, in order.
    `known`: addresses that may stand behind a masked answer.
    `phase`: read the weak ones too, which takes most of the time."""
    if not len(iq):
        return []
    step = grid_step(rate)
    half = round(rate * step * PULSE)
    iq = iq - np.complex64(iq.mean())  # the constant part a radio adds
    levels = _Levels(iq, half, step)
    at, clear = _candidates(levels, len(iq) * step if end is None else end)
    known = np.fromiter(known, np.int64)
    # The preamble tells the time to a pulse's tenth only: read beside it as well, unless
    # the frame is so weak that only the phase can read it.
    beside = at[clear > CLEAR] if phase else at
    found = _by_level(levels, np.concatenate([at, beside - 1, beside + 1]), known)
    if phase:
        at = at[_outside(at, found, half)]
        found += _by_phase(_Sums(iq, half, step), levels, at, known)
    return _once(found, FRAME * half // 2)


def _outside(at: np.ndarray, found: list[Frame], half: int) -> np.ndarray:
    """Which places are not in the middle of a frame that was read without repairs."""
    ends = sorted((f.tick, 16 * len(f.msg) * half) for f in found if not f.repaired)
    if not ends:
        return np.ones(len(at), bool)
    start, length = np.array(ends).T
    end = np.maximum.accumulate(start + length)
    k = np.searchsorted(start, at + 2, side="right") - 1
    return (k < 0) | (at >= end[k])


def _unmixed(over, base, half: int, step: int, strength) -> np.ndarray:
    """How sure each bit is, from pulse minus pause, without its neighbours' part.
    A sample that covers the end of one bit and the start of the next counts for both,
    by its shares of time, wherever in it the pulse was. So a bit leans on its
    neighbours, and those on theirs: weighed along the frame, both ways, as Viterbi
    would. `strength`: of a pulse that fills a sample."""
    size = over.shape[1]
    share = (half * (DATA + 2 * np.arange(1, size)) + np.arange(step)[:, None]) % step / step
    most = (0.5 * share * (1 - share)).astype(np.float32)[base % step]
    most *= strength.astype(np.float32)[:, None]
    least = -most
    out = over.copy()
    # A bit hands on at most `most`, whatever it was handed, so all bits at once are settled
    # after a few rounds. One bit after the other would be hundreds of steps.
    for here, there, inner, moved in (
        (over[:, :-1], out[:, 1:], np.s_[:, 1:], np.s_[:, :-1]),
        (over[:, 1:], out[:, :-1], np.s_[:, :-1], np.s_[:, 1:]),
    ):
        lean = np.minimum(np.maximum(here, least), most)
        for _ in range(ROUNDS):
            both = here.copy()
            both[inner] += lean[moved]
            np.maximum(both, least, out=both)
            lean = np.minimum(both, most, out=both)
        there += lean
    return out


def _by_level(levels: _Levels, at: np.ndarray, known: np.ndarray) -> list[Frame]:
    found: list[Frame] = []
    half, step = levels.half, levels.step
    at = at[at >= 0]
    kind = (levels.differences(at, 5) > 0) @ _TYPE
    for size, kinds in ((112, _LONG), (56, _SHORT)):
        base = at[kinds[kind]]  # spares three of four
        if not len(base):
            continue
        part = levels.differences(base, size)
        strength = PULSE_LEVEL * np.abs(part).mean(1) * step / half
        part = _unmixed(part, base, half, step, strength)
        now = (part[:, :5] > 0) @ _TYPE
        if len(good := np.flatnonzero(kinds[now])):
            found += _checked(levels, base[good], part[good], now[good], known, False)
    return found


def _turned(chips: np.ndarray, turn: np.ndarray) -> np.ndarray:
    """Without a carrier's turn, given in radians each half microsecond."""
    turn = turn.astype(np.float32)[:, None] * np.complex64(-1j)
    few = 16  # that many at a time: powers cost time
    small = np.exp(turn * np.arange(few, dtype=np.float32))
    large = np.exp(turn * np.arange(0, chips.shape[1], few, dtype=np.float32))
    turns = (large[:, :, None] * small[:, None, :]).reshape(len(chips), few * large.shape[1])
    turns = turns[:, : chips.shape[1]]
    turns *= chips
    return turns


def _carriers(chips: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The rows with a carrier, and its turn."""
    fft, keywords = backend()
    size = 2 * chips.shape[1]
    parts = chips.view(np.float32)
    power = np.einsum("ij,ij->i", parts, parts)
    line = np.abs(fft.fft(chips, size, axis=1, **keywords))
    best, each = line.argmax(1), np.arange(len(line))
    rows = np.flatnonzero(line[each, best] ** 2 > LINE * power)
    best = best[rows]
    low, top, high = line[rows, best - 1], line[rows, best], line[rows, (best + 1) % size]
    between = 0.5 * (low - high) / np.minimum(low - 2 * top + high, -1e-12)
    return rows, 2 * np.pi / size * (best + between)


_PART = (np.arange(8) - 3.5).astype(np.float32)
_BENDS = np.linspace(-0.5, 0.5, 41).astype(np.float32)  # every 4th is tried first
_BENT = np.exp(-1j * _BENDS[::4, None] * _PART**2).astype(np.complex64)
_UNBEND = {
    2 * size: np.exp(
        -1j * _BENDS[:, None] * ((np.arange(2 * size) + 0.5) / (size // 4) - 4) ** 2
    ).astype(np.complex64)
    for size in (56, 112)
}


def _straight(chips: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The data with a carrier to its end, and in which rows: without what is left of the
    carrier's turn, nor the change of that. A transmitter may drift while it sends."""
    width = chips.shape[1]
    size = width // 8
    parts = chips.reshape(len(chips), 8, size).sum(2)
    bent = parts[:, None] * _BENT
    step = np.angle(np.einsum("fbp,fbp->fb", bent[:, :, 1:], bent[:, :, :-1].conj()))
    bent *= np.exp(-1j * step[:, :, None] * _PART)
    sums = np.abs(bent.sum(2))
    best = sums.argmax(1)
    parts = chips.view(np.float32)
    power = np.einsum("ij,ij->i", parts, parts)
    rows = np.flatnonzero(sums[np.arange(len(sums)), best] ** 2 > WHOLE[width] * power)
    sums, best = sums[rows], best[rows]
    each, last = np.arange(len(rows)), len(_BENT) - 1
    low, top = sums[each, np.maximum(best - 1, 0)], sums[each, best]
    high = sums[each, np.minimum(best + 1, last)]
    between = 0.5 * (low - high) / np.minimum(low - 2 * top + high, -1e-12)
    fine = np.where((best > 0) & (best < last), np.rint(4 * between), 0).astype(int)
    bent = bent[rows, best]  # its two halves tell the rest of the turn best
    rest = np.angle(bent[:, 4:].sum(1) * bent[:, :4].sum(1).conj()) / 4
    chips = chips[rows] * _UNBEND[width][4 * best + fine]
    return rows, _turned(chips, (step[rows, best] + rest) / size)


def _preamble(chips: np.ndarray) -> np.ndarray:
    """How much more pulses have than pauses where the preamble should be, in pulses of
    the data. Little in the middle of a frame.
    Its four pulses share a phase, but not always that of the data: some transmitters turn
    by 140 degrees between the two."""
    pulse = np.abs(chips[:, DATA:].sum(1)) / ((chips.shape[1] - DATA) / 2)
    pulses, pauses = (np.abs(chips[:, list(at)].mean(1)) for at in (PULSES, PAUSES))
    return (pulses - pauses) / np.maximum(pulse, 1e-12)


def _by_phase(chips: _Sums, levels: _Levels, at: np.ndarray, known: np.ndarray) -> list[Frame]:
    places = [(np.empty(0, np.int64), np.empty(0, np.float32), np.empty(0, np.float32))]
    for i in range(0, len(at), 1024):
        base = at[i : i + 1024]
        first = chips(base, SHORTEST)
        rows, turn = _carriers(first)
        clear = _preamble(_turned(first[rows], turn))
        good = clear > PREAMBLE
        places.append((base[rows[good]], turn[good], clear[good]))
    base, turn, clear = (np.concatenate(part) for part in zip(*places, strict=True))
    # A frame has more places like a preamble. The clearest one goes first, and none of
    # the others is read when that one was right.
    half = levels.half
    first = clear >= _highest(base, clear, SHORTEST * half)
    found = _read(chips, levels, base[first], turn[first], known)
    first |= ~_outside(base, found, half)
    return found + _read(chips, levels, base[~first], turn[~first], known)


def _highest(at: np.ndarray, value: np.ndarray, near: int) -> np.ndarray:
    """The highest value among the places (in order) closer than `near` to each one."""
    out = value.copy()
    for k in range(1, len(at)):
        close = at[k:] - at[:-k] < near
        if not close.any():
            break
        np.maximum(out[k:], np.where(close, value[:-k], 0), out=out[k:])
        np.maximum(out[:-k], np.where(close, value[k:], 0), out=out[:-k])
    return out


def _read(chips: _Sums, levels: _Levels, at, turns, known) -> list[Frame]:
    found: list[Frame] = []
    for i in range(0, len(at), 512):
        base, turn = np.maximum(at[i : i + 512], -MOMENTS[0]), turns[i : i + 512]
        # The right moment is where pulses and pauses differ most.
        near = base[:, None] + MOMENTS
        open_ = np.abs(levels.differences(near.reshape(-1), 56)).sum(1).reshape(near.shape)
        best = np.argpartition(-open_, KEEP - 1, axis=1)[:, :KEEP]
        base = (base[:, None] + MOMENTS[best]).reshape(-1)
        turn = turn.repeat(KEEP)
        frame = _turned(chips(base, FRAME), turn)
        # Long frames begin with a 1, short ones with a 0.
        line = frame[:, DATA:SHORTEST].sum(1).conj()
        first = ((frame[:, DATA] - frame[:, DATA + 1]) * line).real
        sure = SURE * np.abs(line) ** 2 / 56
        for size, kinds, rows in ((56, _SHORT, first < sure), (112, _LONG, first > -sure)):
            if rows.any():
                part = frame[rows, DATA : DATA + 2 * size]
                found += _along(levels, base[rows], part, kinds, known)
    return found


def _along(levels: _Levels, base, frame, kinds, known) -> list[Frame]:
    """Read the data of whole frames of one length along their carrier."""
    size = frame.shape[1] // 2
    rows, frame = _straight(frame)
    if not len(rows):
        return []
    base = base[rows]
    line = frame.sum(1)
    strength = np.abs(line)
    along = (frame * (line.conj() / np.maximum(strength, 1e-12))[:, None]).real
    over = along[:, ::2] - along[:, 1::2]
    half, step = levels.half, levels.step
    over = _unmixed(over, base, half, step, strength / (size * half / step))
    found = _of_known(levels, base, over, known)
    kind = (over[:, :5] > 0) @ _TYPE
    if len(rows := np.flatnonzero(kinds[kind])):
        found += _checked(levels, base[rows], over[rows], kind[rows], known, True)
    return found


def _repairs(over: np.ndarray, rest: np.ndarray) -> list[tuple[int, ...]]:
    """The wrong bits of squitters that do not fit their parity, () where none are found."""
    unsure = 5 + np.argpartition(np.abs(over[:, 5:]), UNSURE, axis=1)[:, :UNSURE]
    does = np.zeros((len(over), UNSURE + 1), np.int64)
    does[:, :UNSURE] = _BITS[112][unsure]
    fits = np.bitwise_xor.reduce(does[:, _CHOICES], axis=2) == rest[:, None]
    out = []
    for row in range(len(over)):
        if (one := _WRONG.get(int(rest[row]))) is not None:
            out.append((one,))
        elif fits[row].any():
            choice = _CHOICES[fits[row].argmax()]  # the first one is the one with fewest bits
            out.append(tuple(int(unsure[row, k]) for k in choice if k < UNSURE))
        else:
            out.append(())
    return out


def _signs(values: np.ndarray, size: int) -> np.ndarray:
    """Numbers as rows of `size` bits, 1 or -1."""
    bits = np.asarray(values)[..., None] >> np.arange(size - 1, -1, -1) & 1
    return (2 * bits - 1).astype(np.float32)


def _against(over: np.ndarray, signs: np.ndarray) -> np.ndarray:
    """How much speaks against each of some patterns (rows of signs), for each frame."""
    # Not with @: its library wakes a thread on every core for so little.
    return 0.5 * (np.abs(over).sum(1)[:, None] - np.einsum("fb,pb->fp", over, signs))


def _of_known(levels, base, over, known) -> list[Frame]:
    """Frames that name an aircraft known already. Their type and address are given then,
    29 bits less to be unsure of, so more of the others may be wrong."""
    if not len(known) or not len(over):
        return []
    limit = DOUBT * np.abs(over).mean(1)
    against = _against(over[:, 8:32], _signs(known, 24))
    plane = against.argmin(1)
    kinds = SQUITTER if over.shape[1] == 112 else (11,)
    other = _against(over[:, :5], _signs(np.array(kinds), 5))
    kind = other.argmin(1)
    against = against.min(1) + other.min(1)
    if not len(rows := np.flatnonzero(against < limit)):
        return []
    over, limit, against = over[rows], limit[rows], against[rows]
    given = np.concatenate(
        [_signs(np.array(kinds)[kind[rows]], 5), over[:, 5:8], _signs(known[plane[rows]], 24)], 1
    )
    bits = (np.concatenate([given, over[:, 32:]], 1) > 0).astype(np.uint8)
    fill = _fill_squitter if over.shape[1] == 112 else _fill_all_call
    good = np.flatnonzero(fill(bits, over, against) < limit)
    changed = (bits != (over > 0)).sum(1)
    rows, data = rows[good], np.packbits(bits[good], axis=1)
    return [
        Frame(tick, msg.tobytes(), level, address, repaired)
        for tick, msg, level, address, repaired in zip(
            base[rows].tolist(),
            data,
            _strengths(levels, base[rows]),
            known[plane[rows]].tolist(),
            changed[good].tolist(),
            strict=True,
        )
    ]


def _fill_squitter(bits, over, against) -> np.ndarray:
    """Turn the bits that make the parity fit, up to four of the least certain ones.
    What speaks against the result, for each row."""
    places = np.r_[5:8, 32:112]
    size = np.abs(over[:, places])
    unsure = np.argpartition(size, WIDER, axis=1)[:, :WIDER]
    each = np.arange(len(bits))[:, None]
    does = np.pad(_BITS[112][places[unsure]], ((0, 0), (0, 1)))
    costs = np.pad(size[each, unsure], ((0, 0), (0, 1)))
    # Two halves of up to two bits each that do the same but for `rest`:
    first, second = _PAIRS.T
    half = does[:, first] ^ does[:, second]
    cost = costs[:, first] + costs[:, second]
    keys = (each << 24 | half).reshape(-1)
    order = np.argsort(keys, kind="stable")
    wanted = (each << 24 | half ^ parity(bits)[:, None]).reshape(-1)
    at = np.minimum(np.searchsorted(keys, wanted, sorter=order), len(keys) - 1)
    fits = keys[order[at]] == wanted
    both = np.where(fits, cost.reshape(-1) + cost.reshape(-1)[order[at]], np.inf)
    both = both.reshape(half.shape)
    best = both.argmin(1)
    out = against + both.min(1)
    one = np.stack([best, order[at].reshape(half.shape)[each[:, 0], best] % len(_PAIRS)], 1)
    turn = np.zeros((len(bits), WIDER + 1), np.uint8)
    for pair in one.T:
        for k in _PAIRS[pair].T:
            turn[each[:, 0], k] ^= 1
    bits[each, places[unsure]] ^= turn[:, :WIDER]
    return out


def _fill_all_call(bits, over, against) -> np.ndarray:
    """The aircraft's state (3 bits) and the radar's number (7) are all that is open in an
    all-call reply: the rest of its parity follows from them."""
    out = np.full(len(bits), np.inf, np.float32)
    best = bits.copy()
    for state in range(8):
        now = bits.copy()
        now[:, 5:8] = state >> np.array([2, 1, 0]) & 1
        now[:, 32:49] = 0
        rest = parity(now)
        now[:, 32:49] = rest[:, None] >> np.arange(23, 6, -1) & 1
        radar = rest & 127 < 80
        turned = (now[:, 5:8] != (over[:, 5:8] > 0), now[:, 32:49] != (over[:, 32:49] > 0))
        cost = against + (np.abs(over[:, 5:8]) * turned[0]).sum(1)
        cost += (np.abs(over[:, 32:49]) * turned[1]).sum(1)
        better = radar & (cost < out)
        best[better], out[better] = now[better], cost[better]
    bits[:] = best
    return out


def _strengths(levels: _Levels, at: np.ndarray) -> list[float]:
    """The mean level of the four pulses of each preamble."""
    return levels.over(at[:, None] + _PULSES * levels.half, 1).mean(1).tolist()


def _among(values: np.ndarray, known: np.ndarray) -> np.ndarray:
    return (values[..., None] == known).any(-1)  # np.isin takes ten times as long for so few


def _answers(over: np.ndarray, rest: np.ndarray, known: np.ndarray) -> list[tuple[int, ...]]:
    """One or two wrong bits of answers to radars that leave the address of a known
    aircraft, () where none do. Many choices fit something, so `Sky` counts such a
    frame only if it says what that aircraft said before."""
    size = np.abs(over)
    unsure = 5 + np.argpartition(size[:, 5:], UNSURE, axis=1)[:, :UNSURE]
    each = np.arange(len(over))[:, None]
    does = np.pad(_BITS[over.shape[1]][unsure], ((0, 0), (0, 1)))
    costs = np.pad(size[each, unsure], ((0, 0), (0, 1)))
    first, second = _CHOICES[_CHOICES[:, 2] == UNSURE][:, :2].T
    fits = _among(does[:, first] ^ does[:, second] ^ rest[:, None], known)
    costs = np.where(fits, costs[:, first] + costs[:, second], np.inf)
    best = costs.argmin(1)
    good = costs[each[:, 0], best] < DOUBT / 2 * size.mean(1)
    return [
        tuple(int(unsure[row, k]) for k in (first[best[row]], second[best[row]]) if k < UNSURE)
        if good[row]
        else ()
        for row in range(len(over))
    ]


def _checked(levels, base, over, kind, known, carrier: bool) -> Iterator[Frame]:
    bits = (over > 0).astype(np.uint8)
    rest = parity(bits)
    masked = _MASKED[kind]
    good = np.where(masked, _among(rest, known), rest == 0)
    # An all-call reply has the number of the radar it answers, 0 to 79, mixed into the
    # parity. 80 values that fit instead of one let noise through, so a reply to a radar
    # counts for known aircraft only. Every aircraft also sends one with 0 each second.
    named = _among(bits[:, 8:32] @ _ADDRESS, known)
    good |= (kind == 11) & (rest < 80) & named
    wrong: dict[int, tuple[int, ...]] = {}
    if len(broken := np.flatnonzero(_SQUITTER[kind] & ~good)):
        found = zip(broken.tolist(), _repairs(over[broken], rest[broken]), strict=True)
        wrong = {row: places for row, places in found if places}
    # Without a carrier, too much noise gets here for that.
    if carrier and len(known) and len(broken := np.flatnonzero(masked & ~good)):
        found = zip(broken.tolist(), _answers(over[broken], rest[broken], known), strict=True)
        wrong |= {row: places for row, places in found if places}
    rows = [*np.flatnonzero(good).tolist(), *wrong]
    if not rows:
        return
    for row, level in zip(rows, _strengths(levels, base[rows]), strict=True):
        places = wrong.get(row, ())
        bits[row, list(places)] ^= 1
        address = int(rest[row]) if masked[row] else int(bits[row, 8:32] @ _ADDRESS)
        if masked[row] and places:
            address = int(parity(bits[row : row + 1])[0])
        msg = np.packbits(bits[row]).tobytes()
        yield Frame(int(base[row]), msg, level, address, len(places))


def _once(found: list[Frame], near: int) -> list[Frame]:
    """One entry a frame, the one with the fewest repairs: its neighbours on the grid
    read the same one."""
    out: list[Frame] = []
    for f in sorted(found, key=lambda f: f.tick):
        if out and f.tick - out[-1].tick < near:
            if (f.repaired, -f.level) < (out[-1].repaired, -out[-1].level):
                out[-1] = f
        else:
            out.append(f)
    return out


def suppress_interference(iq: np.ndarray, rate: int) -> np.ndarray:
    """Optional off-centre filter. The input and all sample positions are preserved.

    A bin must stay strong in at least half of 32 overlapping spectra. A
    single 120 µs reply occupies only a few. Keep the centre for the aircraft
    carrier and skip groups where too much of the band would be attenuated.
    """
    size, group, batch = 384, 32, 8
    hop = size // 2
    if len(iq) < (group + 1) * hop:
        return iq
    fft, keywords = backend()
    window = np.sin(np.pi * (np.arange(size) + 0.5) / size).astype(np.float32)
    outside = np.abs(np.fft.fftfreq(size, 1 / rate)) > 200e3
    frames = sliding_window_view(iq, size)[::hop]
    groups = len(frames) // group
    out = iq
    for first in range(0, groups, batch):
        count = min(batch, groups - first)
        start, end = first * group, (first + count) * group
        # The last partial group borrows the last complete group's estimate.
        chunk = frames[start : None if first + count == groups else end]
        spec = fft.fft(chunk * window, axis=1, **keywords)
        full = spec[: count * group].reshape(count, group, size)
        power = full.real**2 + full.imag**2
        typical = np.partition(power, group // 2, axis=1)[:, group // 2]
        floor = np.median(typical, axis=1, keepdims=True)
        strong = (typical > 5 * floor) & outside & (floor > 0)
        strong[np.count_nonzero(strong, axis=1) > size // 4] = False
        if not strong.any():
            continue
        # Subtract only the excess. Squared sine windows sum to unity
        # across the two halves and taper the change at both block edges.
        delta = np.zeros_like(typical)
        np.divide(floor, typical, out=delta, where=strong)
        delta[strong] = np.sqrt(delta[strong]) - 1
        full *= delta[:, None, :]
        spec[count * group :] *= delta[-1]
        change = fft.ifft(spec, axis=1, **keywords) * window
        if out is iq:
            out = iq.copy()
        for parity in (0, 1):
            diff = change[parity::2].ravel()
            at = (start + parity) * hop
            out[at : at + len(diff)] += diff
    return out


class Steady:
    """Takes steady carriers out of the samples: what electronics near the antenna, or
    the receiver itself, send all the time near 1090 MHz. They add to the noise, and look
    like the carrier of a frame everywhere. A frame lasts a tenth of a millisecond and
    fills the band, and a bit is the difference of a pulse and a pause, so it loses
    nothing."""

    SIZE = 1 << 16  # samples a spectrum: 37 Hz at 2.4 MS/s
    OVER, NARROW = 300.0, 20.0  # a line over the noise, and over what is beside it
    PIECES = 2000  # a second: it follows the receiver's own unsteadiness that fast
    MOST = 8

    def __init__(self, rate: int):
        self.rate, self.chunk = rate, rate // self.PIECES
        self.lines: list[float] = []  # turns a sample
        self.wait = 0.0  # seconds until the next look for them

    def _find(self, quiet: np.ndarray) -> list[float]:
        fft, keywords = backend()
        size = self.SIZE
        parts = quiet[: len(quiet) // size * size].reshape(-1, size)[:3]
        window = np.hanning(size).astype(np.float32)
        power = np.abs(fft.fft(parts * window, axis=1, **keywords)) ** 2
        power = power.mean(0)
        floor = np.median(power.reshape(32, -1), axis=1).repeat(size // 32)
        around = sum(np.roll(power, k) for k in (-30, -20, -12, 12, 20, 30)) / 6
        out: list[float] = []
        high = np.flatnonzero((power > self.OVER * floor) & (power > self.NARROW * around))
        for k in high[np.argsort(-power[high])].tolist():
            low, top, up = np.log(power[[k - 1, k, (k + 1) % size]])
            line = (k + 0.5 * (low - up) / min(low - 2 * top + up, -1e-9)) / size
            if all(abs((line - other + 0.5) % 1 - 0.5) > 12 / size for other in out):
                out.append(line)
            if len(out) == self.MOST:
                break
        return out

    def remove(self, iq: np.ndarray) -> np.ndarray:
        self.wait -= len(iq) / self.rate
        if self.wait > 0 and not self.lines:
            return iq
        level = np.abs(iq)
        quiet = iq * (level < 3.5 * np.median(level[::16]))  # without the frames near by
        if self.wait <= 0 and len(iq) >= self.SIZE:
            self.lines, self.wait = self._find(quiet), 1.0
        whole = len(iq) // self.chunk
        if not self.lines or not whole:
            return iq
        size = self.chunk
        quiet = quiet[: whole * size].reshape(whole, size)
        used = np.maximum(np.count_nonzero(quiet, axis=1), 1)
        lines = np.array(self.lines)[:, None]
        turns = np.exp(2j * np.pi * lines * np.arange(size)).astype(np.complex64)
        starts = np.exp(2j * np.pi * (lines * size % 1) * np.arange(whole + 1))
        # How strong each line is and in which phase, piece by piece, from its own start:
        parts = (quiet @ turns.conj().T).T * starts[:, :-1].conj() / used
        edges = np.concatenate(
            [parts[:, :1], (parts[:, 1:] + parts[:, :-1]) / 2, parts[:, -1:]], axis=1
        )
        # Within a piece it goes in a straight line from one edge to the next.
        along = np.concatenate([edges[:, :-1], np.diff(edges)]) * np.tile(starts[:, :-1], (2, 1))
        along = along.T.astype(np.complex64)
        ramp = np.arange(size, dtype=np.float32) / size
        shapes = np.concatenate([turns, turns * ramp])
        out = np.empty_like(iq)
        few = 10  # pieces at a time stay in the processor's cache
        for k in range(0, whole, few):
            now = np.s_[k * size : min(k + few, whole) * size]
            there = out[now].reshape(-1, size)
            np.matmul(along[k : k + few], shapes, out=there)
            np.subtract(iq[now], out[now], out=out[now])
        rest = iq[whole * size :]
        last = (parts[:, -1] * starts[:, -1]).astype(np.complex64)
        out[whole * size :] = rest - last @ turns[:, : len(rest)]
        if whole > 1:  # where each line goes by the next block
            step = np.angle((parts[:, :-1].conj() * parts[:, 1:]).sum(1))
            self.lines = (lines[:, 0] + step / (2 * np.pi * size)).tolist()
        return out


class Receiver:
    """Feed blocks of complex samples; get the frames, each once, with its time."""

    def __init__(self, rate: int, *, suppress: bool = False):
        self.rate, self.step = int(rate), grid_step(int(rate))
        self.suppress = suppress
        self.phase = True
        self._steady = Steady(self.rate)
        self._keep = math.ceil(FRAME * PULSE * rate) + 8  # a frame may start in the last samples
        self._rest = np.empty(0, np.complex64)
        self._taken = 0  # samples before self._rest

    def cut(self, iq: np.ndarray, known: Iterable[int] = ()) -> tuple[int, tuple]:
        """The next piece to read: the number of its first sample, and what `frames` needs."""
        if self.suppress:
            iq = suppress_interference(iq, self.rate)
        iq = np.concatenate([self._rest, self._steady.remove(iq)])
        first, done = self._taken, max(0, len(iq) - self._keep)
        self._rest, self._taken = iq[done:].copy(), first + done
        if not done:
            iq = iq[:0]
        return first, (iq, self.rate, tuple(known), done * self.step, self.phase)

    def timed(self, first: int, found: list[Frame]) -> list[tuple[float, Frame]]:
        return [((first + f.tick / self.step) / self.rate, f) for f in found]

    def feed(self, iq: np.ndarray, known: Iterable[int] = ()) -> list[tuple[float, Frame]]:
        first, job = self.cut(iq, known)
        return self.timed(first, frames(*job))


# -- frames to aircraft --------------------------------------------------------------

CHARSET = "#ABCDEFGHIJKLMNOPQRSTUVWXYZ#####_###############0123456789######"


def callsign(msg: bytes) -> str:
    me = int.from_bytes(msg[5:11], "big")
    text = "".join(CHARSET[(me >> (42 - 6 * k)) & 63] for k in range(8))
    return text.replace("_", " ").replace("#", "").strip()


def category(msg: bytes) -> str:
    return f"{'DCBA'[max(1, modes.typecode(msg)) - 1]}{msg[4] & 7}"


def _gray(value: int) -> int:
    out = 0
    while value:
        out ^= value
        value >>= 1
    return out


def altitude13(code: int) -> int | None:
    """The altitude in feet of a 13-bit field (DF 0, 4, 16, 20), None when it has none."""
    if not code or code & 0x40:  # nothing, or metres (not in use)
        return None
    if code & 0x10:
        n = (code & 0x1F80) >> 2 | (code & 0x20) >> 1 | code & 0xF
        return n * 25 - 1000
    # Steps of 100 ft in Gillham code: C1 A1 C2 A2 C4 A4 - B1 (D1) B2 D2 B4 D4
    c1, a1, c2, a2, c4, a4, _, b1, _, b2, d2, b4, d4 = (code >> (12 - k) & 1 for k in range(13))
    hundreds = _gray(c1 << 2 | c2 << 1 | c4)
    five = _gray(d2 << 7 | d4 << 6 | a1 << 5 | a2 << 4 | a4 << 3 | b1 << 2 | b2 << 1 | b4)
    if hundreds not in (1, 2, 3, 4, 7):
        return None
    hundreds = min(hundreds, 5)
    if five % 2:
        hundreds = 6 - hundreds
    return five * 500 + hundreds * 100 - 1300


def altitude12(code: int) -> int | None:
    """The same for the 12 bits of a position squitter, which leave out the metre bit."""
    return altitude13((code & 0xFC0) << 1 | code & 0x3F)


def squawk(code: int) -> str:
    c1, a1, c2, a2, c4, a4, _, b1, d1, b2, d2, b4, d4 = (code >> (12 - k) & 1 for k in range(13))
    digits = ((a4, a2, a1), (b4, b2, b1), (c4, c2, c1), (d4, d2, d1))
    return "".join(str(4 * hi + 2 * mid + lo) for hi, mid, lo in digits)


def squitter_altitude(msg: bytes) -> int | None:
    if modes.df(msg) not in SQUITTER or not 9 <= modes.typecode(msg) <= 18:
        return None
    return altitude12((msg[5] << 4) | (msg[6] >> 4))


def velocity(msg: bytes) -> dict:
    """gs, track and baro_rate of a type 19 squitter; airspeed and heading instead
    of the first two when the aircraft sends those."""
    me = int.from_bytes(msg[4:11], "big")
    sub = (me >> 48) & 7
    out: dict = {}
    if sub in (1, 2):
        unit = 4 if sub == 2 else 1
        east, north = (me >> 32) & 0x3FF, (me >> 21) & 0x3FF
        if east and north:
            vx = (east - 1) * unit * (-1 if (me >> 42) & 1 else 1)
            vy = (north - 1) * unit * (-1 if (me >> 31) & 1 else 1)
            out["gs"] = round(math.hypot(vx, vy), 1)
            out["track"] = round(math.degrees(math.atan2(vx, vy)) % 360, 1)
    elif sub in (3, 4):
        speed = (me >> 21) & 0x3FF
        if (me >> 42) & 1:
            out["mag_heading"] = round(((me >> 32) & 0x3FF) * 360 / 1024, 1)
        if speed:
            out["tas" if (me >> 31) & 1 else "ias"] = (speed - 1) * (4 if sub == 4 else 1)
    rate = (me >> 10) & 0x1FF
    if rate:
        feet = (rate - 1) * 64 * (-1 if (me >> 19) & 1 else 1)
        out["baro_rate" if (me >> 20) & 1 else "geom_rate"] = feet
    return out


def height_above(msg: bytes) -> int | None:
    """Feet from the height by air pressure to the one by GPS, in a type 19 squitter."""
    steps = msg[10] & 0x7F
    return (steps - 1) * 25 * (-1 if msg[10] >> 7 else 1) if 0 < steps < 127 else None


def taxiing(msg: bytes) -> dict:
    """gs and track of a position on the ground (types 5 to 8)."""
    me = int.from_bytes(msg[4:11], "big")
    code, out = (me >> 44) & 0x7F, {}
    if 0 < code < 125:
        first, knots, step = next(r for r in reversed(TAXI) if code >= r[0])
        out["gs"] = knots + (code - first) * step
    if (me >> 43) & 1:
        out["track"] = round(((me >> 36) & 0x7F) * 360 / 128, 1)
    return out


# Speeds on the ground: from this code on, so many knots, and so many more each code.
TAXI = ((1, 0.0, 0), (2, 0.125, 0.125), (9, 1.0, 0.25), (13, 2.0, 0.5), (39, 15.0, 1.0),
        (94, 70.0, 2.0), (109, 100.0, 5.0), (124, 175.0, 0))  # fmt: skip


@dataclass
class Aircraft:
    address: int
    seen: float = 0.0
    named: float = -1e9  # when a frame last gave its address in clear
    messages: int = 0
    level: float = 0.0
    seen_pos: float | None = None
    data: dict = field(default_factory=dict)
    odd: dict = field(default_factory=dict)  # values that did not fit, and when
    own: float = -1e9  # when it last sent a squitter itself, not a ground station for it
    moved: float = -1e9  # when it last said how fast it flies
    above: tuple[float, int] | None = None  # when, and feet by GPS over those by pressure
    halves: dict = field(default_factory=dict)  # positions counted from the antenna
    # Squitters of its own that were read: AIRBORNE, SURFACE, VELOCITY, IDENTITY
    counts: list[int] = field(default_factory=lambda: [0, 0, 0, 0])
    since: int | None = None  # tells these counts from those of an earlier flight


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    turn = (b[1] - a[1] + 180) % 360 - 180
    return math.hypot(b[0] - a[0], turn * math.cos(math.radians(b[0]))) * 111.2


class Sky:
    """The aircraft heard lately, from frames with their times (seconds)."""

    def __init__(self, near: tuple[float, float] | None = None, reach_km: float = 600):
        self.near, self.reach_km = near, reach_km
        self.aircraft: dict[int, Aircraft] = {}
        self.messages = 0
        self._tracker = modes.Tracker()
        # The last repaired frame of each unknown address, and when it came:
        self._maybe: dict[int, tuple[float, Frame]] = {}

    def known(self, now: float) -> list[int]:
        return [a.address for a in self.aircraft.values() if now - a.named < KNOWN_S]

    def add(self, t: float, frame: Frame) -> None:
        msg, kind = frame.msg, modes.df(frame.msg)
        plane = self.aircraft.get(frame.address)
        if plane is None:
            if kind in MASKED or not frame.address:
                return
            before = self._before(frame, t)
            if frame.repaired and not before:
                return
            plane = self.aircraft[frame.address] = Aircraft(frame.address)
            if before and self._near_or_none(before[1].msg, msg, t - before[0]):
                self.add(*before)
                self.add(t, frame)
                return
        elif (frame.repaired > 1 and not self._fits(plane, t, msg)) or (
            kind in MASKED and not self._believed(plane, t, msg, frame.repaired)
        ):
            return
        self.messages += 1
        plane.messages += 1
        plane.seen = t
        plane.level = 0.8 * plane.level + 0.2 * frame.level if plane.level else frame.level
        if kind not in MASKED:
            plane.named = t
        if kind in (4, 20, 0, 16):
            self._set(plane, "alt_baro", altitude13(int.from_bytes(msg[2:4], "big") & 0x1FFF))
        elif kind in (5, 21):
            plane.data["squawk"] = squawk(int.from_bytes(msg[2:4], "big") & 0x1FFF)
        elif kind in SQUITTER:
            self._squitter(plane, t, msg, frame.repaired)

    def _before(self, frame: Frame, t: float) -> tuple[float, Frame] | None:
        """The repaired frame that came lately from this unknown address. One can be noise
        that came close, so it is kept until another frame has the same address."""
        self._maybe = {a: kept for a, kept in self._maybe.items() if t - kept[0] < KNOWN_S}
        before = self._maybe.pop(frame.address, None)
        if before is None and frame.repaired:
            self._maybe[frame.address] = t, frame
        return before

    def _fits(self, plane: Aircraft, t: float, msg: bytes) -> bool:
        """Is the altitude of this frame near the last one? After several repairs the
        parity alone does not make sure that they were the right ones."""
        before, now = plane.data.get("alt_baro"), squitter_altitude(msg)
        return not isinstance(before, int) or now is None or self._near(before, now, t - plane.seen)

    def _near_or_none(self, earlier: bytes, later: bytes, seconds: float) -> bool:
        feet = squitter_altitude(earlier), squitter_altitude(later)
        return None in feet or self._near(*feet, seconds)

    @staticmethod
    def _near(before, now, seconds: float) -> bool:
        if isinstance(before, int) and isinstance(now, int):  # altitudes
            return abs(now - before) <= FEET + FEET_S * seconds
        return before == now

    def _believed(self, plane: Aircraft, t: float, msg: bytes, repaired: int) -> bool:
        """The parity of an answer to a radar has the address mixed in, so noise, or an
        answer of the next aircraft with one wrong bit, can fit. Such an altitude or
        squawk is far from the last one. A right one that is comes again."""
        code = int.from_bytes(msg[2:4], "big") & 0x1FFF
        if modes.df(msg) in (5, 21):
            key, value = "squawk", squawk(code)
        else:
            key, value = "alt_baro", altitude13(code)
            if value is None:
                return code == 0  # "I have none"; aircraft send no other such code
        before = plane.data.get(key)
        if repaired:
            return before == value or (
                isinstance(before, int)
                and abs(value - before) <= CLIMB + CLIMB_S * (t - plane.seen)
            )
        if before is None or self._near(before, value, t - plane.seen):
            return True
        at, other = plane.odd.get(key, (-math.inf, None))
        plane.odd[key] = t, value
        return t - at < KNOWN_S and self._near(other, value, t - at)

    @staticmethod
    def _set(plane: Aircraft, key: str, value) -> None:
        if value is not None:
            plane.data[key] = value

    def _squitter(self, plane: Aircraft, t: float, msg: bytes, repaired: int) -> None:
        tc = modes.typecode(msg)
        own = modes.df(msg) == 17 or msg[0] & 7 < 2  # not what a ground station sends for it
        if modes.df(msg) == 17:
            plane.own = t
            if plane.data.get("type") in RELAYED.values():
                del plane.data["type"]
        elif msg[0] & 7 not in SENT_BY or (msg[0] & 7 > 1 and t - plane.own < KNOWN_S):
            return  # of another form, or a ground station repeats what the aircraft says itself
        else:
            plane.data["type"] = SENT_BY[msg[0] & 7]
        said = None
        if 1 <= tc <= 4:
            said = IDENTITY
            self._set(plane, "flight", callsign(msg) or None)
            if msg[4] & 7:
                plane.data["category"] = category(msg)
        elif 5 <= tc <= 8:
            said = SURFACE
            plane.data["alt_baro"] = "ground"
            plane.data.update(taxiing(msg))
            self._put(plane, t, self._alone(plane, t, msg, repaired, modes.GROUND))
        elif 9 <= tc <= 18 or 20 <= tc <= 22:
            code = (msg[5] << 4) | (msg[6] >> 4)
            if tc < 19:
                self._set(plane, "alt_baro", altitude12(code))
            pos = self._tracker.update(msg, t)
            if pos is None:
                pos = self._alone(plane, t, msg, repaired, modes.AIR)
            if pos and repaired > 1 and self._jumps(plane, t, pos):
                return  # repaired to something it did not say
            said = AIRBORNE
            self._put(plane, t, pos)
        elif tc == 19:
            said = VELOCITY
            speed, feet = velocity(msg), height_above(msg)
            plane.data.update(speed)
            if "gs" in speed:
                plane.moved = t
            if feet is not None:
                plane.above = t, feet
        if own and said is not None:
            plane.counts[said] += 1

    def _put(self, plane: Aircraft, t: float, pos: tuple[float, float] | None) -> None:
        if pos and self._plausible(pos):
            plane.data["lat"], plane.data["lon"] = round(pos[0], 6), round(pos[1], 6)
            plane.seen_pos = t

    def _alone(self, plane: Aircraft, t: float, msg: bytes, repaired: int, span: int):
        """The place from this message where no fresh pair of an even and an odd one says it.
        It has to be counted from a place that is near enough: where this aircraft was
        last, or the antenna once it is sure that the aircraft is not a zone further away."""
        now = modes.cpr(msg)
        if plane.seen_pos is not None:
            before = plane.data["lat"], plane.data["lon"]
            reach = KM + KM_S * (t - plane.seen_pos)
            if reach < HALF_KM[span] / 2:
                pos = modes.cpr_local(now, *before, span)
                return pos if _km(before, pos) <= reach else None
        if self.near is None or repaired:
            return None
        pos = modes.cpr_local(now, *self.near, span)
        halves = plane.halves.setdefault(span, [None, None])
        halves[now.odd] = t, pos
        height = plane.data.get("alt_baro")
        if span == modes.AIR and isinstance(height, int) and height <= LOW_FT:
            return pos
        other = halves[1 - now.odd]
        if other is None or t - other[0] > HALVES_S[span]:
            return None
        was = other[1]
        if modes.nl(was[0]) != modes.nl(pos[0]):  # their zones can be of one width there
            return None
        if span == modes.AIR:  # as far as it flew since then
            if t - plane.moved > HALVES_S[span]:
                return None
            flown = plane.data["gs"] * 1.852 / 3600 * (t - other[0]) / 111.2
            way = math.radians(plane.data["track"])
            was = (
                was[0] + flown * math.cos(way),
                was[1] + flown * math.sin(way) / math.cos(math.radians(was[0])),
            )
        return pos if _km(was, pos) <= AGREE_KM[span] else None

    def _plausible(self, pos: tuple[float, float]) -> bool:
        return self.near is None or _km(self.near, pos) < self.reach_km

    @staticmethod
    def _jumps(plane: Aircraft, t: float, pos: tuple[float, float]) -> bool:
        if plane.seen_pos is None:
            return False
        before = plane.data["lat"], plane.data["lon"]
        return _km(before, pos) > KM + KM_S * (t - plane.seen_pos)

    def report(self, t: float, now: float) -> dict:
        """aircraft.json at time `t` of the samples, `now` on the clock."""
        for address in [a for a, p in self.aircraft.items() if t - p.seen > FORGET_S]:
            del self.aircraft[address]
        rows = []
        for p in self.aircraft.values():
            if p.messages < 2:  # one alone may be noise that happened to fit
                continue
            row = {
                "hex": f"{p.address:06x}",
                "type": "mode_s" if p.seen_pos is None else "adsb_icao",
                **p.data,
            }
            if p.above and t - p.above[0] < KNOWN_S and isinstance(row.get("alt_baro"), int):
                row["alt_geom"] = row["alt_baro"] + p.above[1]
            if p.seen_pos is not None:
                row["seen_pos"] = round(t - p.seen_pos, 1)
            row["messages"] = p.messages
            if any(p.counts):
                if p.since is None:
                    p.since = int(now) % 1000
                row["es"] = [*p.counts, p.since]
            row["seen"] = round(t - p.seen, 1)
            row["rssi"] = round(20 * math.log10(max(p.level, 1e-5)), 1)
            rows.append(row)
        return {"now": round(now, 1), "messages": self.messages, "aircraft": rows}


# -- command ---------------------------------------------------------------------------


def write_json(path: Path, doc: dict) -> None:
    """In one step, so a reader never sees half a file. On Windows the step fails
    while somebody has the file open: the next second brings another."""
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")
    with contextlib.suppress(PermissionError):
        os.replace(part, path)


def stream_blocks(stream, rate: int, seconds: float = BLOCK_S) -> Iterator[np.ndarray]:
    """Complex samples from a binary stream of ci16_le until it ends."""
    size = 4 * int(rate * seconds)
    while data := stream.read(size):
        whole = np.frombuffer(data[: len(data) // 4 * 4], "<i2").astype(np.float32)
        if len(whole):
            yield (whole / 32768).view(np.complex64)


class Pace:
    """Gets help when reading takes much of the time. Leaves the weak frames out for a while
    when a radio still brings samples faster than this computer reads them: lost samples
    would cost more. If it is late even then, it says so: only a lighter decoder helps."""

    def __init__(
        self,
        receiver: Receiver,
        tell: Callable[[str], None],
        ask: Callable[[], bool] = lambda: False,  # for help; True if it comes now
    ):
        self.receiver, self.tell, self.ask = receiver, tell, ask
        self.spent = self.brought = self.rest = 0.0
        self.pause = 0.0
        self.slow = 0  # looks in a row that were late without the weak frames too

    def add(self, spent: float, brought: float) -> None:
        self.spent += spent
        self.brought += brought
        if self.brought < PACE_S:
            return
        late, self.rest = self.spent > BUSY * self.brought, self.rest - self.brought
        if self.spent > HELP * self.brought and self.ask():
            late = False  # see first what the help does
        if late and not self.receiver.phase:
            self.slow += 1
            if self.slow == SLOW:
                lost = 100 * (1 - self.brought / self.spent) if self.spent > self.brought else 0
                self.tell(
                    f"this computer is too slow for this decoder, about {lost:.0f} % of the"
                    " samples are lost: use a lighter one (docs/adsb.md, own decoder)"
                )
        else:
            self.slow = 0
        self.spent = self.brought = 0.0
        if late and self.receiver.phase:
            self.receiver.phase = False
            # Each try costs samples, so the next one comes later if this one failed at once.
            again = self.pause and self.rest > -REST_S
            self.pause = min(2 * self.pause, 16 * REST_S) if again else REST_S
            self.rest = self.pause
            when = "a minute" if self.pause == REST_S else f"{self.pause / 60:.0f} minutes"
            self.tell(f"this computer is too busy to read the weakest aircraft; again in {when}")
        elif not self.receiver.phase and self.rest <= 0:
            self.receiver.phase = True


def run(
    blocks: Iterable[np.ndarray],
    rate: int,
    sky: Sky,
    on_second,
    clock: Callable[[], float],
    live: bool = False,
    helpers: Helpers | None = None,
    later: Later | None = None,
    *,
    suppress: bool = False,
) -> None:
    """Decode blocks of samples until they end; a report each second of samples.
    `helpers`: read them from the start. `later`: only if a radio brings too much for one."""

    def tell(text: str) -> None:
        print(text, file=sys.stderr, flush=True)

    receiver = Receiver(rate, suppress=suppress)
    pace = Pace(receiver, tell, later.ask) if later else Pace(receiver, tell)
    waiting: deque[tuple[int, tuple, float]] = deque()  # what the helpers read now
    samples, told = 0, 0.0

    def add(first: int, found: list[Frame], until: float) -> None:
        nonlocal told
        for when, frame in receiver.timed(first, found):
            sky.add(when, frame)
        if until - told >= 1:
            told = until
            on_second(sky.report(told, clock()))

    def read(first: int, job: tuple, until: float) -> None:
        nonlocal helpers, later
        if later and (helpers := later.ready()):
            later = None
        if helpers:
            try:
                if not helpers.free:
                    add(waiting[0][0], helpers.take(), waiting[0][2])
                    waiting.popleft()
                helpers.give(job)
                waiting.append((first, job, until))
                return
            except HelperGone as exc:
                tell(f"adsb: goes on with one core ({exc})")
                helpers = None
        while waiting:
            old, its, end = waiting.popleft()
            add(old, frames(*its), end)
        add(first, frames(*job), until)

    for iq in blocks:
        began = time.monotonic()
        first, job = receiver.cut(iq, sky.known(samples / rate))
        samples += len(iq)
        read(first, job, samples / rate)
        if live:
            pace.add(time.monotonic() - began, len(iq) / rate)
    while waiting:
        first, job, until = waiting[0]
        try:
            found = helpers.take() if helpers else frames(*job)
        except HelperGone:
            helpers = None
            continue
        waiting.popleft()
        add(first, found, until)
    on_second(sky.report(samples / rate, clock()))


def radio_blocks(args) -> tuple[Iterator[np.ndarray], int]:
    """Samples of a radio or a SigMF recording, at the rate they come."""
    from .devices import airspy_rate, parse_spec
    from .inventions.live import iq_blocks
    from .sources import open_source
    from .units import parse_hz

    spec = parse_spec(args.source)
    rate = parse_hz(args.rate) if args.rate else RADIO_RATE.get(spec.kind)
    if spec.kind == "airspy" and not rate:
        rate = airspy_rate(spec.soapy_args())  # 2.5M on an R2, 3M on a Mini
    settings = dict(pair.partition("=")[::2] for pair in args.setting or [])
    source = open_source(
        spec,
        freq=parse_hz(args.freq),
        rate=rate,
        gain=RADIO_GAIN.get(spec.kind) if args.gain is None else args.gain,
        settings=settings,
        upconverter=parse_hz(args.upconverter),
        ppm=args.ppm,
        used=BAND_USED,
    )
    live = spec.kind != "file"
    held = max(4, int(WAITING / (8 * BLOCK_S * source.sample_rate)))
    blocks = iq_blocks(source, source.center, None, BLOCK_S, drop=live, name="adsb", waiting=held)
    return (iq for iq, _rate, _centre in blocks), round(source.sample_rate)


def cmd_adsb(args) -> None:
    backend()  # ready before the radio brings samples
    with contextlib.closing(Later()) as later:
        _adsb(args, later)


def _adsb(args, later: Later) -> None:
    near = None if args.lat is None or args.lon is None else (args.lat, args.lon)
    path = None
    if args.json_dir:
        path = Path(args.json_dir) / "aircraft.json"
        path.parent.mkdir(parents=True, exist_ok=True)
    if args.source == "-":
        from .units import parse_hz

        rate = round(parse_hz(args.rate or "2.4M"))
        grid_step(rate)
        blocks = stream_blocks(sys.stdin.buffer, rate)
    else:
        blocks, rate = radio_blocks(args)
    # sdrbox stops a job with SIGTERM, on Windows with Ctrl-Break.
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.default_int_handler)
    reports: deque = deque(maxlen=TELL_S + 1)
    seconds = itertools.count(1)

    def on_second(doc: dict) -> None:
        reports.append(doc)
        if path:
            write_json(path, doc)
        if next(seconds) % TELL_S == 0:
            planes = doc["aircraft"]
            rate_s = (doc["messages"] - reports[0]["messages"]) / max(1, len(reports) - 1)
            text = f"{len(planes)} aircraft, {sum('lat' in p for p in planes)} with a position"
            print(f"{text}, {rate_s:.0f} messages/s", file=sys.stderr, flush=True)

    with contextlib.suppress(KeyboardInterrupt):
        live = args.source != "-" and not args.source.startswith("file:")
        run(
            blocks,
            rate,
            Sky(near),
            on_second,
            time.time,
            live,
            later=later,
            suppress=args.suppress_interference,
        )
    if not path and reports:  # no file to keep: say at the end what was heard
        for plane in reports[-1]["aircraft"]:
            print(json.dumps(plane))


def add_parser(sub) -> None:
    p = sub.add_parser("adsb", help="aircraft (Mode S, ADS-B) from a radio or a recording")
    p.add_argument(
        "source", help="rtlsdr[:serial=..], airspy, hackrf, bladerf, file:<x.sigmf-meta>, or -"
    )
    p.add_argument("--freq", default="1090M")
    p.add_argument("--rate", help="sample rate, 2.4M to 12M (default per radio; - : 2.4M)")
    p.add_argument("--gain", type=float, help="gain in dB, on an Airspy a step 0-21")
    p.add_argument("--setting", action="append", metavar="KEY=VALUE", help="e.g. biastee=true")
    p.add_argument("--upconverter", default="0", help=argparse.SUPPRESS)
    p.add_argument("--ppm", type=float, default=0.0, help="frequency correction")
    p.add_argument("--json-dir", help="keep aircraft.json there, as readsb --write-json does")
    p.add_argument(
        "--suppress-interference",
        action="store_true",
        help="experimental off-centre spectral suppression before normal decoding (extra CPU)",
    )
    p.add_argument("--lat", type=float, help="the antenna: positions out of reach are dropped")
    p.add_argument("--lon", type=float)
    p.set_defaults(fn=cmd_adsb)
