"""The channel code of TETRAPOL: from 152 soft bits of a frame to a checked block, and back.

A frame lasts 20 ms: 8 bits of synchronisation and 152 coded bits (PAS 0001-2, clause 6).
A data frame carries 68 bits: two flag bits that say where a longer message begins and ends,
64 bits of the message and two bits of associated signalling. Coding, in the order of sending:

* a first bit that tells data (1) from voice (0), the 68 bits, five check bits;
* a rate 1/2 convolutional code, 1+D+D2 and 1+D2, over the first 26 bits (its start is its
  own end) and over the other 48 bits with two zeros behind them;
* interleaving by a table, then the precoding of the UHF version, where each bit is added to
  the one or two before it;
* scrambling with a sequence of 127 bits, which starts at one of 127 places (0 = none).

Soft bits are positive for a 0 and negative for a 1, so that adding two bits is multiplying
their signs. The version for VHF (below 150 MHz) has another table and no precoding; it is
not read here.

Of a voice frame only the first 26 bits are looked at, and only whether their check bits fit.
"""

from __future__ import annotations

import numpy as np

SYNC = np.array([0, 1, 1, 0, 0, 0, 1, 0], np.uint8)
FRAME_BITS = 160
CODED_BITS = 152
FIRST = 26  # bits of the first block, the better protected one
SECOND = 50  # of the second, its two zeros included
DATA_BITS = 74  # of a data frame before coding: 1 + 68 + 5
PAYLOAD = slice(3, 67)  # the 64 bits of the message among them
SCRAMBLES = 128

# Where coded bit j goes in the frame (6.2.4.1, UHF, data frames). The first 52 places are
# the same for voice frames.
INTERLEAVE = np.array([
    1, 77, 38, 114, 20, 96, 59, 135, 3, 79, 41, 117, 23, 99, 62, 138, 5, 81, 44, 120,
    26, 102, 65, 141, 8, 84, 47, 123, 29, 105, 68, 144, 11, 87, 50, 126, 32, 108, 71, 147,
    14, 90, 53, 129, 35, 111, 74, 150, 17, 93, 56, 132, 37, 112, 76, 148, 2, 88, 40, 115,
    19, 97, 58, 133, 4, 75, 43, 118, 22, 100, 61, 136, 7, 85, 46, 121, 25, 103, 64, 139,
    10, 82, 49, 124, 28, 106, 67, 142, 13, 91, 52, 127, 31, 109, 73, 145, 16, 94, 55, 130,
    34, 113, 70, 151, 0, 80, 39, 116, 21, 95, 57, 134, 6, 78, 42, 119, 24, 98, 60, 137,
    9, 83, 45, 122, 27, 101, 63, 140, 12, 86, 48, 125, 30, 104, 66, 143, 15, 89, 51, 128,
    33, 107, 69, 146, 18, 92, 54, 131, 36, 110, 72, 149,
])  # fmt: skip

# How far back the bit lies that the precoding adds to each one (6.2.4.2).
_BACK = np.ones(CODED_BITS, int)
_BACK[[*range(7, 77, 3), *range(83, 117, 3), *range(119, 150, 3)]] = 2


def _scrambling() -> np.ndarray:
    """[code, bit] -> what scrambling adds (6.2.5.1). Code 0 adds nothing."""
    s = np.ones(127, np.uint8)
    for k in range(7, 127):
        s[k] = s[k - 1] ^ s[k - 7]
    at = np.arange(CODED_BITS) + np.arange(SCRAMBLES)[:, None]
    out = s[at % 127]
    out[0] = 0
    return out


SCRAMBLING = _scrambling()


def crc(bits: np.ndarray, taps: tuple[int, ...]) -> np.ndarray:
    """Remainder of bits (N, n) after division by 1 + the powers in taps, highest power first."""
    size = max(taps)
    r = np.zeros((len(bits), size), np.uint8)
    for col in np.asarray(bits, np.uint8).T:
        back = col ^ r[:, 0]
        r = np.column_stack([r[:, 1:], np.zeros(len(r), np.uint8)])
        for t in (0, *taps[:-1]):
            r[:, size - 1 - t] ^= back
    return r


def crc_data(bits: np.ndarray) -> np.ndarray:
    return crc(bits, (2, 5))


def crc_voice(bits: np.ndarray) -> np.ndarray:
    return 1 - crc(bits, (1, 3))


# --- the convolutional code -------------------------------------------------

# State = the last bit + 2 * the one before. From state s, bit b goes to _NEXT.
_OUT = np.array([[[b ^ (s & 1) ^ (s >> 1), b ^ (s >> 1)] for b in (0, 1)] for s in range(4)])
_SIGN = 1.0 - 2.0 * _OUT  # [state, bit, output]
# The two ways into a state: from (state >> 1) and (state >> 1) + 2, with bit state & 1.
_FROM = np.array([[s >> 1, (s >> 1) + 2] for s in range(4)])


def convolve(bits: np.ndarray, before: tuple[int, int] = (0, 0)) -> np.ndarray:
    """Coded bits of one block. `before` = the bits one and two places before its start."""
    b = np.concatenate([[before[1], before[0]], np.asarray(bits, np.uint8)]).astype(np.uint8)
    out = np.empty(2 * (len(b) - 2), np.uint8)
    out[0::2] = b[2:] ^ b[1:-1] ^ b[:-2]
    out[1::2] = b[2:] ^ b[:-2]
    return out


def _paths(soft: np.ndarray, start: int) -> tuple[np.ndarray, np.ndarray]:
    """Best way through the code from one state back to it: (score, bits) for (N, T, 2)."""
    n, steps, _ = soft.shape
    pairs = soft.astype(np.float32).transpose(1, 2, 0)  # [step, output, N]
    both, apart = pairs[:, 0] + pairs[:, 1], pairs[:, 0] - pairs[:, 1]
    score = np.full((4, n), -1e30, np.float32)
    score[start] = 0.0
    came = np.empty((steps, 4, n), bool)
    # What a step gains: the two outputs are +1 or -1, so it is the sum or the difference, or
    # the opposite of one. [state, way] -> which of the two, and its sign.
    signs = _SIGN[_FROM, (np.arange(4) & 1)[:, None]].astype(np.float32)
    for t in range(steps):
        new = np.empty_like(score)
        for s in range(4):
            ways = [
                score[_FROM[s, w]]
                + signs[s, w, 0] * (both[t] if signs[s, w, 0] == signs[s, w, 1] else apart[t])
                for w in (0, 1)
            ]
            np.greater(ways[1], ways[0], out=came[t, s])
            np.maximum(ways[0], ways[1], out=new[s])
        score = new
    bits = np.empty((n, steps), np.uint8)
    at = np.full(n, start)
    rows = np.arange(n)
    for t in range(steps - 1, -1, -1):
        bits[:, t] = at & 1
        at = _FROM[at, came[t, at, rows].astype(int)]
    return score[start], bits


def decode_blocks(soft: np.ndarray, closed: bool) -> tuple[np.ndarray, np.ndarray]:
    """(bits, score) of blocks of soft coded bits (N, 2 T). `closed`: the end is the start."""
    pairs = np.asarray(soft, float).reshape(len(soft), -1, 2)
    if not closed:
        score, bits = _paths(pairs, 0)
        return bits, score
    tries = [_paths(pairs, s) for s in range(4)]
    best = np.argmax([score for score, _ in tries], axis=0)
    rows = np.arange(len(pairs))
    bits = np.stack([b for _, b in tries])[best, rows]
    return bits, np.stack([score for score, _ in tries])[best, rows]


# --- whole frames -----------------------------------------------------------


def encode_data(info: np.ndarray, scramble: int) -> np.ndarray:
    """The 160 bits of a data frame that carries 68 bits."""
    d = np.concatenate([[1], np.asarray(info, np.uint8)]).astype(np.uint8)
    d = np.concatenate([d, crc_data(d[None])[0]])
    first, second = d[:FIRST], np.concatenate([d[FIRST:], [0, 0]]).astype(np.uint8)
    coded = np.concatenate([convolve(first, (first[-1], first[-2])), convolve(second)])
    return _frame(coded, scramble)


def encode_voice(info: np.ndarray, scramble: int) -> np.ndarray:
    """The 160 bits of a voice frame: 122 bits that stand for speech, made up."""
    info = np.asarray(info, np.uint8)
    d = np.concatenate([[0], info[:22]]).astype(np.uint8)
    d = np.concatenate([d, crc_voice(d[None])[0]])
    return _frame(np.concatenate([convolve(d, (d[-1], d[-2])), info[22:122]]), scramble)


def _frame(coded: np.ndarray, scramble: int) -> np.ndarray:
    e = np.empty(CODED_BITS, np.uint8)
    e[INTERLEAVE] = coded
    e[0] ^= SYNC[-1]
    for j in range(1, CODED_BITS):
        e[j] ^= e[j - _BACK[j]]
    return np.concatenate([SYNC, e ^ SCRAMBLING[scramble]]).astype(np.uint8)


def _add(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """The sum of two soft bits: as sure as the less sure one."""
    return np.sign(a) * np.sign(b) * np.minimum(np.abs(a), np.abs(b))


# Undoing the precoding adds two bits next to each other, so scrambling can be taken off after
# it too: it only turns some signs.
_J = np.arange(CODED_BITS)
_FLIPS = SCRAMBLING ^ np.where(_J >= _BACK, SCRAMBLING[:, _J - _BACK], 0)
_FLIPS = (1.0 - 2.0 * _FLIPS)[:, INTERLEAVE]  # [code, coded bit]


def coded_soft(frames: np.ndarray) -> np.ndarray:
    """Coded bits, still scrambled, from the 160 soft bits of each frame (N, 160)."""
    frames = np.asarray(frames, float)
    at = np.arange(len(SYNC), FRAME_BITS)
    back = np.where(_J >= _BACK, _BACK, 1)  # the first bit is added to the last of the sync
    return _add(frames[:, at], frames[:, at - back])[:, INTERLEAVE]


def find_scramble(coded: np.ndarray) -> tuple[int, float, float]:
    """(code, how much better than the next one, how well) that fits all these frames best.

    Every code is tried on the first block, which data and voice frames share: the right one
    leaves bits that the convolutional code could have made.
    """
    n = len(coded)
    if not n:
        return 0, 0.0, 0.0
    first = coded[:, : 2 * FIRST]
    tried = first[:, None, :] * _FLIPS[None, :, : 2 * FIRST]
    _, score = decode_blocks(tried.reshape(n * SCRAMBLES, -1), closed=True)
    total = score.reshape(n, SCRAMBLES).sum(axis=0) / max(np.abs(first).sum(), 1e-30)
    order = np.argsort(total)
    best = float(total[order[-1]])
    return int(order[-1]), best - float(total[order[-2]]), best


DATA, VOICE, BROKEN = 1, 0, -1


def decode_frames(coded: np.ndarray, scramble: int) -> tuple[np.ndarray, np.ndarray]:
    """(kind, bits) of frames whose scrambling code is known.

    The bits are those of a data frame, 74 with its check bits. A voice frame and one that
    fits neither check leaves zeros: nothing of it is handed on.
    """
    soft = coded * _FLIPS[scramble]
    first, _ = decode_blocks(soft[:, : 2 * FIRST], closed=True)
    out = np.zeros((len(soft), DATA_BITS), np.uint8)
    kind = np.full(len(soft), BROKEN)
    voice = (first[:, 0] == 0) & (crc_voice(first[:, :23]) == first[:, 23:]).all(axis=1)
    kind[voice] = VOICE
    data = np.flatnonzero(first[:, 0] == 1)
    if len(data):
        second, _ = decode_blocks(soft[data, 2 * FIRST :], closed=False)
        bits = np.hstack([first[data], second[:, : DATA_BITS - FIRST]])
        good = (crc_data(bits[:, :69]) == bits[:, 69:]).all(axis=1)
        out[data[good]] = bits[good]
        kind[data[good]] = DATA
    return kind, out
