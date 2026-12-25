"""DMR channel coding: the block codes around slot types, control blocks and the CACH.

ETSI TS 102 361-1 annex B. Bits are numpy uint8 arrays, most significant
first. Every decoder says whether the word was good; nothing here guesses.

* Golay (20,8,7) protects the slot type, a quadratic-residue (16,7,6) code
  the embedded signalling field, Hamming (7,4,3) the CACH's TACT bits;
* BPTC (196,96) carries one 96-bit block per data burst;
* a 4 x 17 product code carries the 36-bit Short LC over four CACHs;
* an 8 x 16 product code carries the 72-bit embedded LC over four voice bursts;
* CRC-CCITT and Reed-Solomon (12,9) check the blocks, XORed with a mask that
  depends on the block's type, so one kind never passes for another.
"""

from __future__ import annotations

import numpy as np

# Rows of the parity part of each systematic generator matrix, as integers.
_GOLAY_20_8 = (0x3DA, 0xD99, 0x6CD, 0x367, 0xDC6, 0xA97, 0x93E, 0x8EB)
_QR_16_7 = (0x04F, 0x11E, 0x1B7, 0x1E2, 0x1C9, 0x0E5, 0x073)
_HAMMING_7_4 = (5, 7, 6, 3)
_HAMMING_13_9 = (15, 14, 7, 10, 5, 11, 12, 6, 3)
_HAMMING_15_11 = (9, 13, 15, 14, 7, 10, 5, 11, 12, 6, 3)
_HAMMING_16_11 = (19, 26, 31, 28, 14, 21, 11, 22, 25, 13, 7)
_HAMMING_17_12 = (27, 31, 29, 28, 14, 7, 17, 26, 13, 20, 10, 5)

CRC_MASK = {"pi": 0x6969, "csbk": 0xA5A5, "mbc": 0xAAAA, "mbc-last": 0, "data": 0xCCCC}
RS_MASK = {"header": 0x96, "terminator": 0x99}


def int_bits(value: int, n: int) -> np.ndarray:
    return np.array([(value >> i) & 1 for i in range(n - 1, -1, -1)], np.uint8)


def bits_int(bits) -> int:
    out = 0
    for b in bits:
        out = out << 1 | int(b)
    return out


def _generator(parity: tuple[int, ...], n: int) -> np.ndarray:
    k = len(parity)
    return np.array(
        [np.concatenate([np.eye(k, dtype=np.uint8)[i], int_bits(p, n - k)])
         for i, p in enumerate(parity)]
    )  # fmt: skip


class Short:
    """A short code decoded by comparing with every codeword."""

    def __init__(self, parity: tuple[int, ...], n: int):
        self.k = len(parity)
        g = _generator(parity, n)
        info = np.array([int_bits(i, self.k) for i in range(1 << self.k)])
        self.words = (info @ g % 2).astype(np.uint8)
        self._signs = 2.0 * self.words - 1

    def encode(self, info: int) -> np.ndarray:
        return self.words[info].copy()

    def decode(self, soft: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Best information word and wrong hard bits, for each row of soft bits (>0 is 1)."""
        soft = np.atleast_2d(soft)
        best = np.argmax(soft @ self._signs.T, axis=1)
        return best, ((soft > 0) != self.words[best]).sum(axis=1)


GOLAY = Short(_GOLAY_20_8, 20)
QR = Short(_QR_16_7, 16)
TACT = Short(_HAMMING_7_4, 7)


class Hamming:
    """Single-error-correcting code, applied along the last axis of a bit array."""

    def __init__(self, parity: tuple[int, ...], n: int):
        self.k, self.n = len(parity), n
        self.p = _generator(parity, n)[:, self.k :]
        m = n - self.k
        self.h = np.concatenate([self.p.T, np.eye(m, dtype=np.uint8)], axis=1)
        self.weights = 1 << np.arange(m - 1, -1, -1)
        self.where = np.full(1 << m, -1)  # syndrome -> wrong bit; -1: not correctable
        self.where[self.h.T @ self.weights] = np.arange(n)

    def parity(self, info: np.ndarray) -> np.ndarray:
        return (info @ self.p % 2).astype(np.uint8)

    def syndrome(self, words: np.ndarray) -> np.ndarray:
        return (words @ self.h.T % 2) @ self.weights

    def correct(self, words: np.ndarray) -> None:
        """Repair one wrong bit per word, in place."""
        s = self.syndrome(words)
        at = np.nonzero((s > 0) & (self.where[s] >= 0))
        words[(*at, self.where[s[at]])] ^= 1


ROW15, COL13 = Hamming(_HAMMING_15_11, 15), Hamming(_HAMMING_13_9, 13)
ROW16, ROW17 = Hamming(_HAMMING_16_11, 16), Hamming(_HAMMING_17_12, 17)

# --- BPTC (196,96) ----------------------------------------------------------

_INTERLEAVE_196 = np.arange(196) * 181 % 196
MAX_REPAIRS = 14  # of 195 bits


def bptc_encode(info: np.ndarray) -> np.ndarray:
    m = np.zeros((13, 15), np.uint8)
    m[:9, :11] = np.concatenate([np.zeros(3, np.uint8), info]).reshape(9, 11)
    m[:9, 11:] = ROW15.parity(m[:9, :11])
    m[9:] = COL13.parity(m[:9].T).T
    out = np.zeros(196, np.uint8)
    out[_INTERLEAVE_196[1:]] = m.ravel()
    return out


def bptc_decode(blocks: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(n, 196) hard bits -> (n, 96) information bits and whether each is a codeword."""
    m = np.atleast_2d(blocks)[:, _INTERLEAVE_196[1:]].reshape(-1, 13, 15).astype(np.uint8)
    received = m
    for _ in range(4):
        columns = m.transpose(0, 2, 1).copy()
        COL13.correct(columns)
        m = columns.transpose(0, 2, 1).copy()
        ROW15.correct(m)  # the parity rows are sums of rows, so they are codewords too
    clean = ~ROW15.syndrome(m).any(axis=1)
    clean &= ~COL13.syndrome(m.transpose(0, 2, 1)).any(axis=1)
    clean &= (m != received).sum(axis=(1, 2)) <= MAX_REPAIRS  # noise turns into codewords too
    return m[:, :9, :11].reshape(-1, 99)[:, 3:], clean


# --- Checks -----------------------------------------------------------------


def crc16(bits: np.ndarray, kind: str) -> np.ndarray:
    """CRC-CCITT of the bits, inverted and masked for this kind of block."""
    crc = 0
    for b in bits:
        crc = (crc << 1) ^ (0x1021 if (crc >> 15) ^ int(b) else 0)
        crc &= 0xFFFF
    return int_bits(crc ^ 0xFFFF ^ CRC_MASK[kind], 16)


def crc16_ok(block: np.ndarray, kind: str) -> bool:
    return bool((crc16(block[:-16], kind) == block[-16:]).all())


def crc8(bits: np.ndarray) -> np.ndarray:
    crc = 0
    for b in bits:
        crc = ((crc << 1) ^ (0x07 if (crc >> 7) ^ int(b) else 0)) & 0xFF
    return int_bits(crc, 8)


def _gf_mul(a: int, b: int) -> int:
    out = 0
    while b:
        if b & 1:
            out ^= a
        a = a << 1 ^ (0x11D if a & 0x80 else 0)
        b >>= 1
    return out


def rs_parity(lc: np.ndarray, kind: str) -> np.ndarray:
    """Reed-Solomon (12,9) parity of a 72-bit link control, masked."""
    p = [0, 0, 0]
    for octet in np.packbits(lc):
        d = int(octet) ^ p[0]
        p = [p[1] ^ _gf_mul(d, 14), p[2] ^ _gf_mul(d, 56), _gf_mul(d, 64)]
    return np.unpackbits(np.array([x ^ RS_MASK[kind] for x in p], np.uint8))


def rs_ok(block: np.ndarray, kind: str) -> bool:
    return bool((rs_parity(block[:72], kind) == block[72:]).all())


# --- Short LC over four CACHs -------------------------------------------------

# Transmitted CACH bit -> TACT bit (0-6) or payload bit (7-23).
CACH_ORDER = np.array(
    [0, 7, 8, 9, 1, 10, 11, 12, 2, 13, 14, 15, 3, 16, 4, 17, 18, 19, 5, 20, 21, 22, 6, 23]
)


def short_lc_encode(info: np.ndarray) -> np.ndarray:
    """28 bits (opcode and data) -> the 68 bits four CACHs carry."""
    m = np.zeros((4, 17), np.uint8)
    m[:3, :12] = np.concatenate([info, crc8(info)]).reshape(3, 12)
    m[:3, 12:] = ROW17.parity(m[:3, :12])
    m[3] = m[:3].sum(axis=0) % 2
    return m.T.ravel()


def short_lc_decode(bits: np.ndarray) -> np.ndarray | None:
    m = np.asarray(bits, np.uint8).reshape(17, 4).T.copy()
    rows = m[:3].copy()
    ROW17.correct(rows)
    info = rows[:, :12].ravel()
    if ROW17.syndrome(rows).any() or (rows.sum(axis=0) % 2 != m[3]).sum() > 2:
        return None
    return info[:28] if (crc8(info[:28]) == info[28:]).all() else None


# --- Embedded LC over four voice bursts ----------------------------------------


def _checksum5(lc: np.ndarray) -> np.ndarray:
    return int_bits(int(np.packbits(lc).astype(int).sum()) % 31, 5)


def embedded_lc_encode(lc: np.ndarray) -> np.ndarray:
    m = np.zeros((8, 16), np.uint8)
    m[:2, :11] = lc[:22].reshape(2, 11)
    m[2:7, :10] = lc[22:].reshape(5, 10)
    m[2:7, 10] = _checksum5(lc)
    m[:7, 11:] = ROW16.parity(m[:7, :11])
    m[7] = m[:7].sum(axis=0) % 2
    return m.T.ravel()


def embedded_lc_decode(bits: np.ndarray) -> np.ndarray | None:
    m = np.asarray(bits, np.uint8).reshape(16, 8).T.copy()
    rows = m[:7].copy()
    ROW16.correct(rows)
    if ROW16.syndrome(rows).any() or (rows.sum(axis=0) % 2 != m[7]).sum() > 2:
        return None
    lc = np.concatenate([rows[:2, :11].ravel(), rows[2:, :10].ravel()])
    return lc if (_checksum5(lc) == rows[2:, 10]).all() else None
