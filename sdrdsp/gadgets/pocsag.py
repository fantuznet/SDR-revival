"""POCSAG pages: make them (to test pager decoders) and read them back.

POCSAG (ITU-R M.584): 576 bits of 1010 preamble, then batches of a sync
word and 8 frames of two 32-bit codewords. A page is an address codeword
(in frame RIC mod 8) followed by message codewords; each codeword carries
21 bits protected by a BCH(31,21) code plus an even parity bit. 2-FSK,
+-4.5 kHz, 512/1200/2400 baud; a 1 is the lower tone.

encode() and decode() are exact inverses, and decode() fixes one wrong bit
per codeword, like real pagers. multimon-ng (decoder: multimon) reads the
same signals; this module lets you make known-good pages for it without a
transmitter, or, as a licensed amateur, page your own pager on 70 cm
(gadget pocsag send --tx, through the TX guard).
"""

from __future__ import annotations

import numpy as np

from .common import fm_demod, lowpass, smooth

SYNC = 0x7CD215D8
IDLE = 0x7A89C197
PREAMBLE_BITS = 576
DEVIATION = 4500.0
GEN = 0x769  # x^10 + x^9 + x^8 + x^6 + x^5 + x^3 + 1
FUNCTIONS = {"numeric": 0, "tone": 1, "alpha": 3}
NUMERIC = "0123456789*U -)("  # BCD digits as pagers show them


def _bch(data21: int) -> int:
    reg = data21 << 10
    for i in range(30, 9, -1):
        if reg & (1 << i):
            reg ^= GEN << (i - 10)
    return (data21 << 10) | (reg & 0x3FF)


def codeword(data21: int) -> int:
    cw = _bch(data21) << 1
    return cw | (bin(cw).count("1") & 1)


def syndrome_ok(cw: int) -> bool:
    if bin(cw).count("1") & 1:
        return False
    return _bch(cw >> 11) == cw >> 1


def correct(cw: int) -> int | None:
    """The codeword itself if it checks, else the one-bit fix, else None."""
    if syndrome_ok(cw):
        return cw
    for i in range(32):
        c = cw ^ (1 << i)
        if syndrome_ok(c):
            return c
    return None


def _alpha_bits(text: str) -> list[int]:
    bits = []
    for ch in text:
        v = ord(ch) & 0x7F
        bits += [(v >> i) & 1 for i in range(7)]  # 7-bit ASCII, LSB first
    return bits


def _numeric_bits(text: str) -> list[int]:
    bits = []
    for ch in text:
        if ch not in NUMERIC:
            raise ValueError(f"numeric pages hold only {NUMERIC!r}")
        v = NUMERIC.index(ch)
        bits += [(v >> i) & 1 for i in range(4)]
    return bits


def encode(ric: int, text: str, kind: str = "alpha") -> list[int]:
    """Codewords (with sync words) for one page; idle words fill the batches."""
    if not 0 <= ric < (1 << 21):
        raise ValueError("RIC (pager address) must be 0..2097151")
    func = FUNCTIONS[kind]
    msg_words: list[int] = []
    if kind != "tone":
        if kind == "alpha":
            bits = _alpha_bits(text + "\x04")  # EOT, as most encoders do
            bits += [0] * ((-len(bits)) % 20)
        else:
            bits = _numeric_bits(text + " " * ((-len(text)) % 5))
        for i in range(0, len(bits), 20):
            chunk = bits[i : i + 20]
            val = 0
            for b in chunk:
                val = (val << 1) | b
            msg_words.append(codeword((1 << 20) | val))
    addr = codeword(((ric >> 3) << 2) | func)
    words = [IDLE] * (2 * (ric & 7)) + [addr] + msg_words
    words += [IDLE] * ((-len(words)) % 16)
    out = []
    for i in range(0, len(words), 16):
        out += [SYNC, *words[i : i + 16]]
    return out


def to_bits(words: list[int]) -> list[int]:
    bits = [1, 0] * (PREAMBLE_BITS // 2)
    for w in words:
        bits += [(w >> (31 - i)) & 1 for i in range(32)]
    return bits


def modulate(
    bits: list[int], baud: int = 1200, rate: int = 48000, dev: float = DEVIATION
) -> np.ndarray:
    """2-FSK complex baseband: 1 = -dev, 0 = +dev, continuous phase."""
    sps = rate / baud
    idx = (np.arange(int(len(bits) * sps)) / sps).astype(int)
    f = np.where(np.asarray(bits)[idx] == 1, -dev, dev)
    return (0.7 * np.exp(2j * np.pi * np.cumsum(f) / rate)).astype(np.complex64)


def page_iq(ric: int, text: str, kind: str = "alpha", baud: int = 1200, rate: int = 48000):
    return modulate(to_bits(encode(ric, text, kind)), baud, rate)


# -- receive -------------------------------------------------------------------------


def demod_bits(iq: np.ndarray, rate: float, baud: int = 1200) -> list[int]:
    """FSK baseband (signal at 0 Hz) -> hard bits, clock from the preamble."""
    y = lowpass(iq, rate, 2 * (DEVIATION + baud))
    f = smooth(fm_demod(y), max(1, int(rate / baud / 2)))
    sps = rate / baud
    # Clock phase: the sampling point where the eye is widest.
    best, best_phase = -1.0, 0.0
    for ph in np.linspace(0, sps, 8, endpoint=False):
        pts = f[(np.arange(int((f.size - ph) / sps)) * sps + ph).astype(int)]
        score = float(np.mean(np.abs(pts)))
        if score > best:
            best, best_phase = score, ph
    pts = f[(np.arange(int((f.size - best_phase) / sps)) * sps + best_phase).astype(int)]
    return [1 if v < 0 else 0 for v in pts]


def decode_bits(bits: list[int]) -> list[dict]:
    """Find sync words (either polarity) and read the pages that follow."""
    pages: list[dict] = []
    n = len(bits)
    i = 0
    cur: dict | None = None
    msg_bits: list[int] = []

    def word_at(k):
        v = 0
        for b in bits[k : k + 32]:
            v = (v << 1) | b
        return v

    def close():
        nonlocal cur, msg_bits
        if cur is not None:
            cur["text"] = _text(msg_bits, cur["function"])
            pages.append(cur)
        cur, msg_bits = None, []

    invert = False
    while i + 32 <= n:
        w = word_at(i)
        if w == SYNC or w == (~SYNC & 0xFFFFFFFF):
            invert = w != SYNC
            i += 32
            for frame_word in range(16):
                if i + 32 > n:
                    break
                cw = word_at(i)
                if invert:
                    cw = ~cw & 0xFFFFFFFF
                i += 32
                fixed = correct(cw)
                if fixed is None or fixed == IDLE:
                    close()
                    continue
                data = fixed >> 11
                if data & (1 << 20):  # message codeword
                    if cur is not None:
                        chunk = data & 0xFFFFF
                        msg_bits += [(chunk >> (19 - k)) & 1 for k in range(20)]
                else:
                    close()
                    addr = ((data >> 2) << 3) | (frame_word // 2)
                    cur = {"ric": addr, "function": data & 3}
            continue
        i += 1
    close()
    return pages


def _text(bits: list[int], function: int) -> str:
    if function == 3:
        chars = []
        for k in range(0, len(bits) - 6, 7):
            v = sum(bits[k + j] << j for j in range(7))
            if v in (0, 4):  # NUL padding, EOT
                break
            chars.append(chr(v))
        return "".join(chars)
    if function == 0:
        out = []
        for k in range(0, len(bits) - 3, 4):
            v = sum(bits[k + j] << j for j in range(4))
            out.append(NUMERIC[v])
        return "".join(out).rstrip()
    return ""


def decode(iq: np.ndarray, rate: float, baud: int = 1200) -> list[dict]:
    return decode_bits(demod_bits(iq, rate, baud))
