"""The speech of a TETRA timeslot: how it is protected on the air, both directions.

A slot of a speech channel (TCH/S) holds 60 ms in two speech frames of 137 bits. The
ear forgives a wrong bit in some of them more than in others, so each belongs to one of
three classes: 51 bits of a frame go out as they are, 56 are protected with rate 2/3,
and the 30 that matter most with rate 8/18 and a checksum of 8 bits. The 432 bits that
come out are spread over the slot and scrambled like every other block. ETSI
EN 300 395-2 clause 5 and table 4, compared with tetra-bluestation (Apache-2.0) and, in
CI, with ETSI's own channel decoder.

What comes out are the numbers of a voice model, which only a voice decoder turns into
sound (sound.py). There is no cipher here, and an encrypted call cannot be told from
these bits: tetra.py decides from the signalling what may be kept.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

from ..tetra import coding

FRAME_BITS = 137  # 30 ms
SPEECH_BITS = 2 * FRAME_BITS
SLOT_BITS = 432
CODED_BITS = 330  # of these, the ones a wrong bit shows in

# Table 4: which bits of a frame are in each class, in the order they are sent.
_CLASS_0 = (
    *range(35, 44), 47, 48, 56, *range(61, 71), 74, 75, 83, *range(88, 98), 101, 102, 110,
    *range(115, 125), 128, 129, 137,
)  # fmt: skip
_CLASS_1 = (
    58, 85, 112, 54, 81, 108, 135, 50, 77, 104, 131, 45, 72, 99, 126, 55, 82, 109, 136, 5, 13,
    34, 8, 16, 17, 22, 23, 24, 25, 26, 6, 14, 7, 15, 60, 87, 114, 46, 73, 100, 127, 44, 71, 98,
    125, 33, 49, 76, 103, 130, 59, 86, 113, 57, 84, 111,
)  # fmt: skip
_CLASS_2 = (
    18, 19, 20, 21, 31, 32, 53, 80, 107, 134, 1, 2, 3, 4, 9, 10, 11, 12, 27, 28, 29, 30, 52, 79,
    106, 133, 51, 78, 105, 132,
)  # fmt: skip
# The two frames of a slot take turns, bit by bit.
ORDER = np.array([p - 1 + FRAME_BITS * f for p in _CLASS_0 + _CLASS_1 + _CLASS_2 for f in (0, 1)])
N0, N1, N2 = 2 * len(_CLASS_0), 2 * len(_CLASS_1), 2 * len(_CLASS_2)
CHECK, TAIL = 8, 4
STEPS = N1 + N2 + CHECK + TAIL

# Rate 1/3 mother code: 1+D+D2+D3+D4, 1+D+D3+D4, 1+D2+D4. State bit 0 is the newest bit.
_TAPS = ((0, 1, 2, 3), (0, 2, 3), (1, 3))
_OUT = np.array(
    [[[b ^ (sum(s >> t & 1 for t in taps) & 1) for taps in _TAPS] for b in (0, 1)]
     for s in range(16)], np.uint8,
)  # fmt: skip
_FROM = np.array([[(s >> 1) | (d << 3) for d in (0, 1)] for s in range(16)])
_SIGN = 2.0 * np.array([[_OUT[_FROM[s, j], s & 1] for j in (0, 1)] for s in range(16)]) - 1.0


@lru_cache(maxsize=1)
def _kept() -> np.ndarray:
    """Which bits of the mother code are sent: 3 of 6 for class 1, then 9 of 12."""
    first = 6 * np.arange(N1 // 2)[:, None] + np.array([0, 1, 3])
    second = 12 * np.arange((STEPS - N1) // 4)[:, None] + np.array([0, 1, 2, 3, 4, 6, 7, 9, 10])
    return np.concatenate([first.ravel(), 3 * N1 + second.ravel()])


def _checksum(bits: np.ndarray) -> np.ndarray:
    """1 + X3 + X7 over the bits of class 2, and the parity of all of it: (..., 60) to (..., 8)."""
    work = np.concatenate([np.zeros((*bits.shape[:-1], 7), np.uint8), bits], axis=-1)
    for d in range(work.shape[-1] - 1, 6, -1):
        work[..., d - 4] ^= work[..., d]
        work[..., d - 7] ^= work[..., d]
    rest = work[..., :7]
    parity = (bits.sum(axis=-1) + rest.sum(axis=-1)) & 1
    return np.concatenate([rest, parity[..., None].astype(np.uint8)], axis=-1)


def _protect(bits: np.ndarray) -> np.ndarray:
    """The bits of classes 1 and 2 with their checksum and tail: (n, 184) to (n, 330) sent."""
    out = np.empty((len(bits), 3 * STEPS), np.uint8)
    state = np.zeros(len(bits), int)
    for i in range(STEPS):
        b = bits[:, i].astype(int)
        out[:, 3 * i : 3 * i + 3] = _OUT[state, b]
        state = (state << 1 | b) & 15
    return out[:, _kept()]


def _viterbi(sent: np.ndarray) -> np.ndarray:
    """Soft bits as sent, (n, 330), to the likeliest (n, 184)."""
    mother = np.zeros((len(sent), 3 * STEPS))
    mother[:, _kept()] = sent
    mother = mother.reshape(len(sent), STEPS, 3)
    metric = np.full((len(sent), 16), -1e9)
    metric[:, 0] = 0.0
    choice = np.empty((STEPS, len(sent), 16), np.uint8)
    for t in range(STEPS):
        paths = metric[:, _FROM] + np.einsum("bk,sjk->bsj", mother[:, t], _SIGN)
        choice[t] = pick = np.argmax(paths, axis=2)
        metric = np.take_along_axis(paths, pick[..., None], axis=2)[..., 0]
        metric -= metric.max(axis=1, keepdims=True)
    out = np.empty((len(sent), STEPS), np.uint8)
    state, rows = np.zeros(len(sent), int), np.arange(len(sent))
    for t in range(STEPS - 1, -1, -1):
        out[:, t] = state & 1
        state = _FROM[state, choice[t, rows, state]]
    return out


def encode(speech, seed: int) -> np.ndarray:
    """Two speech frames per row, (n, 274), to the 432 bits of their slots."""
    speech = np.atleast_2d(np.asarray(speech, np.uint8))[:, ORDER]
    last = speech[:, N0 + N1 :]
    coded = np.concatenate(
        [speech[:, N0:], _checksum(last), np.zeros((len(speech), TAIL), np.uint8)], axis=1
    )
    sent = np.concatenate([speech[:, :N0], _protect(coded)], axis=1)
    spread = sent.reshape(-1, 24, 18).transpose(0, 2, 1).reshape(-1, SLOT_BITS)
    return coding.scramble(spread, seed)


def decode(soft, seed: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Soft bits of slots, (n, 432), to their speech (n, 274), whether the checksum fits,
    and how many of the CODED_BITS were wrong."""
    soft = coding.descramble_soft(np.atleast_2d(np.asarray(soft, float)), seed)
    sent = soft.reshape(-1, 18, 24).transpose(0, 2, 1).reshape(-1, SLOT_BITS)
    coded = _viterbi(sent[:, N0:])
    last = coded[:, N1 : N1 + N2]
    good = (_checksum(last) == coded[:, N1 + N2 : N1 + N2 + CHECK]).all(axis=1)
    wrong = (_protect(coded) != (sent[:, N0:] > 0)).sum(axis=1)
    speech = np.empty((len(sent), SPEECH_BITS), np.uint8)
    speech[:, ORDER[:N0]] = sent[:, :N0] > 0
    speech[:, ORDER[N0:]] = coded[:, : N1 + N2]
    return speech, good, wrong
