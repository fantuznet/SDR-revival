"""TETRA downlink channel coding (ETSI EN 300 392-2 clause 8), both directions.

Type-1 bits (a MAC PDU) gain a CRC-16 and four tail bits (type-2), pass a
rate-1/4 convolutional "mother" code punctured to rate 2/3 (type-3), a block
interleaver (type-4) and a scrambler seeded from the network's identity
(type-5). The access-assignment field instead uses a (30,14) Reed-Muller
block code. Everything here is written from the standard; the bit layouts
were cross-checked against osmo-tetra, which CI uses as the reference
decoder (`tests/test_tetra.py` and the "TETRA reference" CI job).

Soft bits follow one convention throughout: a float, positive for a 1 and
negative for a 0, 0.0 for "no idea" (a punctured or erased position).

Only signalling and broadcast blocks are coded here. There is deliberately
no traffic (voice) channel coding and no air-interface decryption.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

# --- CRC-16 (ITU-T X.25 frame check sequence, 8.2.3.3) -------------------

CRC_GOOD = 0x1D0F  # register left after a block plus its own (inverted) CRC


def crc16(bits) -> int:
    crc = 0xFFFF
    for b in bits:
        crc ^= (int(b) & 1) << 15
        crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def add_crc_tail(type1) -> np.ndarray:
    """Type-1 bits -> type-2 bits: inverted CRC-16 (MSB first) and four zero tail bits."""
    t1 = np.asarray(type1, np.uint8)
    fcs = crc16(t1) ^ 0xFFFF
    crc_bits = [(fcs >> (15 - i)) & 1 for i in range(16)]
    return np.concatenate([t1, np.array(crc_bits, np.uint8), np.zeros(4, np.uint8)])


def crc_ok(type2, n_type1: int) -> bool:
    return crc16(np.asarray(type2[: n_type1 + 16], np.uint8)) == CRC_GOOD


# --- Rate-1/4 mother code, K=5 (8.2.3.1.1) --------------------------------
# G1 = 1+D+D^4, G2 = 1+D^2+D^3+D^4, G3 = 1+D+D^2+D^4, G4 = 1+D+D^3+D^4.
# State s holds the last four input bits, s bit 0 the newest (D), bit 3 D^4.

_TAPS = ((0, 3), (1, 2, 3), (0, 1, 3), (0, 2, 3))


def _outputs(state: int, bit: int) -> tuple[int, ...]:
    return tuple(bit ^ (sum((state >> t) & 1 for t in taps) & 1) for taps in _TAPS)


_OUT = np.array([[_outputs(s, b) for b in (0, 1)] for s in range(16)], np.int8)  # [s][b][4]


def conv_encode(type2) -> np.ndarray:
    out = np.empty(4 * len(type2), np.uint8)
    s = 0
    for i, b in enumerate(np.asarray(type2, np.uint8)):
        out[4 * i : 4 * i + 4] = _OUT[s, b]
        s = ((s << 1) | int(b)) & 0xF
    return out


# --- Rate-compatible puncturing to 2/3 (8.2.3.1.2) -----------------------
# Of every 8 mother bits (two input bits) keep positions 1, 2 and 5.


@lru_cache(maxsize=8)
def _punct_index(n_type3: int) -> np.ndarray:
    j = np.arange(1, n_type3 + 1)
    p = np.array([0, 1, 2, 5])
    k = 8 * ((j - 1) // 3) + p[j - 3 * ((j - 1) // 3)]
    return k - 1


def puncture(mother, n_type3: int) -> np.ndarray:
    return np.asarray(mother)[_punct_index(n_type3)]


def depuncture(soft3, n_type2: int) -> np.ndarray:
    """Soft type-3 bits back into the mother code; punctured places stay 0.0."""
    soft3 = np.asarray(soft3, float)
    out = np.zeros((*soft3.shape[:-1], 4 * n_type2))
    out[..., _punct_index(soft3.shape[-1])] = soft3
    return out


# --- Block interleaver (8.2.4.1): bit i goes to 1 + (a*i mod K) -----------


@lru_cache(maxsize=8)
def _interleave_index(k: int, a: int) -> np.ndarray:
    i = np.arange(1, k + 1)
    return (a * i) % k  # zero-based destination of source bit i-1


def interleave(bits, a: int) -> np.ndarray:
    bits = np.asarray(bits)
    out = np.empty_like(bits)
    out[..., _interleave_index(bits.shape[-1], a)] = bits
    return out


def deinterleave(bits, a: int) -> np.ndarray:
    bits = np.asarray(bits)
    return bits[..., _interleave_index(bits.shape[-1], a)]


# --- Scrambling (8.2.5) ---------------------------------------------------
# 32-bit LFSR, taps 32 26 23 22 16 12 11 10 8 7 5 4 2 1; the seed is the
# colour code, MNC and MCC followed by two ones. The synchronisation block
# uses the seed with all identity bits zero, so any receiver can read it.

BSCH_SEED = 3
_LFSR_TAPS = (32, 26, 23, 22, 16, 12, 11, 10, 8, 7, 5, 4, 2, 1)


def scramble_seed(mcc: int, mnc: int, colour: int) -> int:
    ident = (colour & 0x3F) | ((mnc & 0x3FFF) << 6) | ((mcc & 0x3FF) << 20)
    return ((ident << 2) | 3) & 0xFFFFFFFF


@lru_cache(maxsize=64)
def scramble_sequence(seed: int, n: int) -> np.ndarray:
    lfsr = seed & 0xFFFFFFFF
    out = np.empty(n, np.uint8)
    for i in range(n):
        bit = 0
        for t in _LFSR_TAPS:
            bit ^= (lfsr >> (32 - t)) & 1
        lfsr = (lfsr >> 1) | (bit << 31)
        out[i] = bit
    out.setflags(write=False)
    return out


def scramble(bits, seed: int) -> np.ndarray:
    bits = np.asarray(bits, np.uint8)
    return bits ^ scramble_sequence(seed, bits.shape[-1])


def descramble_soft(soft, seed: int) -> np.ndarray:
    soft = np.asarray(soft, float)
    return soft * (1.0 - 2.0 * scramble_sequence(seed, soft.shape[-1]))


# --- Reed-Muller (30,14) for the access-assignment channel (8.2.3.2) ------

_RM_PARITY = np.array(
    [
        [1, 0, 0, 1, 1, 0, 1, 1, 0, 1, 1, 0, 0, 0, 0, 0],
        [0, 0, 1, 0, 1, 1, 0, 1, 1, 1, 1, 0, 0, 0, 0, 0],
        [1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0],
        [1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 0, 0],
        [1, 0, 0, 1, 1, 0, 0, 0, 0, 0, 1, 1, 1, 0, 1, 0],
        [0, 1, 0, 1, 0, 1, 0, 0, 0, 0, 1, 1, 0, 1, 1, 0],
        [0, 0, 1, 0, 1, 1, 0, 0, 0, 0, 1, 0, 1, 1, 1, 0],
        [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 1, 1, 1, 1, 1],
        [1, 0, 0, 0, 0, 0, 1, 1, 0, 0, 1, 1, 1, 0, 0, 1],
        [0, 1, 0, 0, 0, 0, 1, 0, 1, 0, 1, 1, 0, 1, 0, 1],
        [0, 0, 1, 0, 0, 0, 0, 1, 1, 0, 1, 0, 1, 1, 0, 1],
        [0, 0, 0, 1, 0, 0, 1, 0, 0, 1, 1, 1, 0, 0, 1, 1],
        [0, 0, 0, 0, 1, 0, 0, 1, 0, 1, 1, 0, 1, 0, 1, 1],
        [0, 0, 0, 0, 0, 1, 0, 0, 1, 1, 1, 0, 0, 1, 1, 1],
    ],
    np.uint8,
)


def rm3014_encode(bits14) -> np.ndarray:
    info = np.asarray(bits14, np.uint8)
    return np.concatenate([info, (info @ _RM_PARITY) % 2]).astype(np.uint8)


@lru_cache(maxsize=1)
def _rm_codebook() -> np.ndarray:
    words = (np.arange(1 << 14)[:, None] >> np.arange(13, -1, -1)) & 1
    parity = (words @ _RM_PARITY) % 2
    book = np.concatenate([words, parity], axis=1).astype(float)
    return 2.0 * book - 1.0  # +1 for a one, -1 for a zero


def rm3014_decode_many(soft) -> tuple[np.ndarray, np.ndarray]:
    """Maximum-likelihood decode of blocks (n, 30) against all 16 384 code words:
    the bits (n, 14) and the bit errors of each. One matrix product for all of them."""
    soft = np.asarray(soft, float).reshape(-1, 30)
    book = _rm_codebook()
    words = book[np.argmax(soft @ book.T, axis=1)]
    return (words[:, :14] > 0).astype(np.uint8), np.sum((soft > 0) != (words > 0), axis=1)


def rm3014_decode(soft30) -> tuple[np.ndarray, int]:
    """One block: its 14 bits and the bit errors."""
    bits, errors = rm3014_decode_many(soft30)
    return bits[0], int(errors[0])


# --- Soft Viterbi decoder for many blocks at once -------------------------

_PREV = np.array([[(ns >> 1) | (d3 << 3) for d3 in (0, 1)] for ns in range(16)])  # [ns][2]
_SIGN = (
    2.0 * np.array([[_OUT[_PREV[ns, j], ns & 1] for j in range(2)] for ns in range(16)], float)
    - 1.0
)  # [ns][2][4], +1 where the branch emits a one


def viterbi(mother_soft) -> np.ndarray:
    """Soft mother-code bits (..., 4*n) -> decoded type-2 bits (..., n).

    Starts and ends in state 0 (the four tail bits). Blocks along the
    leading axes are decoded together, which is what makes this fast
    enough in numpy for a whole recording.
    """
    m = np.asarray(mother_soft, float)
    lead = m.shape[:-1]
    n = m.shape[-1] // 4
    m = m.reshape(-1, n, 4)
    blocks = m.shape[0]
    metric = np.full((blocks, 16), -1e9)
    metric[:, 0] = 0.0
    choice = np.empty((n, blocks, 16), np.uint8)
    for t in range(n):
        branch = np.einsum("bk,sjk->bsj", m[:, t, :], _SIGN)  # [b][ns][2]
        cand = metric[:, _PREV] + branch
        pick = np.argmax(cand, axis=2)
        choice[t] = pick
        metric = np.take_along_axis(cand, pick[..., None], axis=2)[..., 0]
        metric -= metric.max(axis=1, keepdims=True)
    out = np.empty((blocks, n), np.uint8)
    state = np.zeros(blocks, int)
    rows = np.arange(blocks)
    for t in range(n - 1, -1, -1):
        out[:, t] = state & 1
        state = _PREV[state, choice[t, rows, state]]
    return out.reshape((*lead, n))


# --- Whole logical channels ----------------------------------------------


class Channel:
    """One signalling block type: sizes, interleaver step and its name."""

    def __init__(self, name: str, n_type1: int, a: int):
        self.name = name
        self.n_type1 = n_type1
        self.n_type2 = n_type1 + 16 + 4
        self.n_type5 = self.n_type2 * 3 // 2
        self.a = a

    def encode(self, type1, seed: int) -> np.ndarray:
        if len(type1) != self.n_type1:
            raise ValueError(f"{self.name} carries {self.n_type1} bits, got {len(type1)}")
        t3 = puncture(conv_encode(add_crc_tail(type1)), self.n_type5)
        return scramble(interleave(t3, self.a), seed)

    def decode(self, soft5, seed: int) -> list[tuple[np.ndarray, bool]]:
        """Soft type-5 blocks (n, n_type5) -> [(type-1 bits, crc ok)] per block."""
        soft5 = np.atleast_2d(np.asarray(soft5, float))
        if soft5.shape[-1] != self.n_type5:
            raise ValueError(f"{self.name} blocks are {self.n_type5} bits")
        if not len(soft5):
            return []
        t3 = deinterleave(descramble_soft(soft5, seed), self.a)
        t2 = viterbi(depuncture(t3, self.n_type2))
        return [(row[: self.n_type1].copy(), crc_ok(row, self.n_type1)) for row in t2]


BSCH = Channel("BSCH", 60, 11)  # synchronisation block 1
SCH_HD = Channel("SCH/HD", 124, 101)  # half slot: BNCH, SCH/HD, STCH
SCH_F = Channel("SCH/F", 268, 103)  # full slot signalling
