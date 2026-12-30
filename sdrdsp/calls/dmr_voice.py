"""Speech frames as a DMR radio would send them, to try a voice decoder with.

A frame holds nine numbers of a voice model: pitch, which bands are voiced, loudness
and the shape of the spectrum. This packs them, protects them and spreads them over
72 bits, as the receiving side undoes it. It is no voice encoder: the numbers are
picked by whoever calls it, for example a steady vowel at a known pitch.
"""

from __future__ import annotations

import numpy as np

from . import dmr, sound

# Where the bits of each number sit among the 49 bits, the highest first.
PLACES = (
    (0, 1, 2, 3, 37, 38, 39),
    (4, 5, 6, 7, 35),
    (8, 9, 10, 11, 36),
    (12, 13, 14, 15, 16, 17, 18, 19, 40),
    (20, 21, 22, 23, 41, 42, 43),
    (24, 25, 26, 27, 44),
    (28, 29, 30, 45),
    (31, 32, 33, 46),
    (34, 47, 48),
)
SILENCE = 124


def pitch_hz(number: int) -> float:
    """The pitch that the first number stands for: 45.4 steps in an octave."""
    return 8000 * 2 ** (-(number + 196.126) / 45.368)


def packed(pitch: int, voiced: int = 0, loudness: int = 16, *shape: int) -> np.ndarray:
    """The 49 bits that hold the numbers of one frame."""
    data = np.zeros(49, np.uint8)
    for value, places in zip((pitch, voiced, loudness, *shape), PLACES, strict=False):
        for i, at in enumerate(reversed(places)):
            data[at] = value >> i & 1
    return data


def frame(*numbers: int) -> np.ndarray:
    data = packed(*numbers)
    first = int("".join(map(str, data[:12])), 2)
    second = int("".join(map(str, data[12:24])), 2)
    code = np.empty((4, 24), np.uint8)
    code[0] = dmr.GOLAY_24.encode(first)[::-1]
    code[1, :23] = dmr.GOLAY_24.encode(second)[:23][::-1]
    state = 16 * first  # the second codeword is mixed with a sequence that the first one sets
    for column in range(22, -1, -1):
        state = (173 * state + 13849) % 65536
        code[1, column] ^= state >> 15
    code[2, :11] = data[24:35][::-1]
    code[3, :14] = data[35:49][::-1]
    return np.array([code[row, column] for row, column in sound.LAYOUT], np.uint8)


def anything(r: np.random.Generator) -> tuple[int, ...]:
    """Numbers of a frame, picked at random."""
    most = (SILENCE - 4, *(2 ** len(places) for places in PLACES[1:]))
    return tuple(int(r.integers(0, n)) for n in most)


def burst(*frames: np.ndarray) -> bytes:
    return np.packbits(np.concatenate(frames)).tobytes()


def vowel(pitch: int, bursts: int = 1) -> tuple[bytes, ...]:
    return (burst(*[frame(pitch, 0, 14, 100, 30, 5, 5, 5, 3)] * 3),) * bursts
