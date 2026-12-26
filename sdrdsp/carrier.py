"""Keep a satellite's signal in the middle of a narrow recording.

A decoder finds a signal only close to the frequency it expects. SatDump 1.2.2
follows Meteor-M2-4 when it has it, but after a fade it finds it again only
within some 1.5 kHz. The satellite sends 3.5 kHz too low, and the Doppler shift
adds 3 kHz to either side, so whole parts of a strong pass were lost, or not,
with every small change of the input (GitHub issue 407).

The square of an offset QPSK signal has a line one symbol rate above and one
below twice its carrier. `follow` looks for that pair every quarter of a
second and takes the best path a passing satellite can take: its frequency
falls, by at most FALL_HZ_S. No orbit and no clock are needed. `centre` turns
the samples back by that frequency.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import fastfft

HOP_S = 0.25  # one look; the lines are then 4 Hz wide, 2 Hz of the carrier
SPAN_HZ = 9000.0  # the carrier is looked for this far from the middle
FALL_HZ_S = 48.0  # 137 MHz from 800 km up falls by at most 30 Hz/s
RISE_HZ_S = 8.0  # room for a drifting transmitter
BESIDE_HZ = 20e3  # the level around a line is taken from here
STRONGEST = 40.0  # a line counts up to this much, over the median beside it
CLEAR = 12.0  # both lines, average of 2 s. Noise alone gives about 7 on its best path
CLEAR_S = 3.0  # less than this is no signal
SMOOTH_S = 4.0
MAX_S = 45 * 60.0  # a pass; the search needs 72 kB of memory per second
BLOCK = 1 << 18


@dataclass(frozen=True)
class Track:
    """The carrier through a recording."""

    seconds: np.ndarray  # the middle of each look
    hz: np.ndarray
    clear: np.ndarray  # whether the signal was clearly there

    @property
    def clear_s(self) -> float:
        return float(np.count_nonzero(self.clear)) * HOP_S

    def at(self, seconds):
        return np.interp(seconds, self.seconds, self.hz)

    def ends(self) -> tuple[float, float]:
        """The carrier where the signal was clear first and last."""
        seen = np.flatnonzero(self.clear)
        return float(self.hz[seen[0]]), float(self.hz[seen[-1]])


def _complex(pairs: np.ndarray) -> np.ndarray:
    x = np.ascontiguousarray(pairs, dtype=np.float32)
    return x.view(np.complex64)[..., 0]


def _lines(samples: np.ndarray, rate: float, baud: float) -> np.ndarray:
    """Looks x carriers: how far the pair of lines stands out, in thirds, as uint8."""
    size = round(rate * HOP_S)
    looks = len(samples) // size
    bin_hz = rate / size
    grid = np.arange(-round(SPAN_HZ / 2), round(SPAN_HZ / 2) + 1) * 2.0
    pairs = [np.rint((2 * grid + side * baud) / bin_hz).astype(int) % size for side in (1, -1)]
    beside = np.arange(-BESIDE_HZ, BESIDE_HZ, 40.0)
    around = [np.rint((side * baud + beside) / bin_hz).astype(int) % size for side in (1, -1)]
    window = np.hanning(size).astype(np.float32)
    out = np.empty((looks, len(grid)), np.uint8)
    for k in range(looks):
        z = _complex(samples[k * size : (k + 1) * size])
        power = fastfft.power(z * z * window)
        both = np.zeros(len(grid), np.float32)
        for pick, near in zip(pairs, around, strict=True):
            level = float(np.median(power[near]))
            if level > 0:
                both += np.minimum(power[pick] / level, STRONGEST)
        out[k] = np.rint(3 * both)
    return out


def _path(lines: np.ndarray) -> np.ndarray:
    """The column in each look with the largest sum that a satellite can follow."""
    looks, width = lines.shape
    down, up = round(FALL_HZ_S * HOP_S / 2), round(RISE_HZ_S * HOP_S / 2)
    came = np.zeros((looks, width), np.int8)
    total = lines[0].astype(np.int32)
    for k in range(1, looks):
        best = np.full(width, -1, np.int32)
        for move in range(-down, up + 1):
            here = slice(max(0, move), width + min(0, move))
            there = slice(max(0, -move), width + min(0, -move))
            better = total[there] > best[here]
            best[here][better] = total[there][better]
            came[k][here][better] = move
        total = best + lines[k]
    path = np.empty(looks, int)
    at = int(total.argmax())
    for k in range(looks - 1, -1, -1):
        path[k] = at
        at -= int(came[k, at])
    return path


def _smooth(hz: np.ndarray, weight: np.ndarray) -> np.ndarray:
    """A straight line through the looks around each one, the clear ones first."""
    reach = min(round(SMOOTH_S / HOP_S), (len(hz) - 1) // 2)
    k = np.arange(-reach, reach + 1.0)
    bell = np.cos(np.pi / 2 * k / (reach + 1)) ** 2
    # Around look i: the sums of w, w*k, w*k*k, w*y and w*y*k, with k from i.
    sums = [np.correlate(weight, bell * k**p, "same") for p in range(3)]
    flat, tilt = (np.correlate(weight * hz, bell * k**p, "same") for p in range(2))
    s0, s1, s2 = sums
    return (s2 * flat - s1 * tilt) / (s0 * s2 - s1 * s1)


def check(rate: float, baud: float, seconds: float) -> None:
    """Refuse what `follow` cannot do."""
    if not baud > 0:
        raise ValueError("The symbol rate must be above zero")
    if rate < (need := 2 * (baud + 2 * SPAN_HZ + BESIDE_HZ)):
        raise ValueError(f"Following {baud:g} baud needs {need:g} S/s or more")
    if seconds > MAX_S:
        raise ValueError(f"Only a pass can be followed, at most {MAX_S / 60:g} minutes")


def follow(samples: np.ndarray, rate: float, baud: float) -> Track | None:
    """The carrier of an offset QPSK signal, or None if there is none.

    samples: pairs of I and Q (n x 2), of one pass of a satellite."""
    check(rate, baud, len(samples) / rate)
    if len(samples) < rate * 2 * CLEAR_S:
        return None
    lines = _lines(samples, rate, baud)
    path = _path(lines)
    strength = lines[np.arange(len(path)), path] / 3.0
    average = np.convolve(strength, np.ones(8) / 8, "same")
    clear = average > CLEAR
    if np.count_nonzero(clear) * HOP_S < CLEAR_S:
        return None
    hz = (path - lines.shape[1] // 2) * 2.0
    weight = np.maximum(average - CLEAR / 2, 0.01)
    seconds = (np.arange(len(path)) + 0.5) * round(rate * HOP_S) / rate
    return Track(seconds, _smooth(hz, weight), clear)


def centre(samples: np.ndarray, rate: float, track: Track) -> None:
    """Turn the samples (I and Q, int16) back by the carrier, in place."""
    turns = 0.0
    for start in range(0, len(samples), BLOCK):
        part = samples[start : start + BLOCK]
        hz = track.at((start + np.arange(len(part))) / rate)
        phase = turns + np.cumsum(hz) / rate
        turns = float(phase[-1] % 1.0)
        z = _complex(part) * np.exp(-2j * np.pi * (phase % 1.0)).astype(np.complex64)
        whole = np.rint(z.view(np.float32)).reshape(-1, 2)
        samples[start : start + len(part)] = np.clip(whole, -32767, 32767)
