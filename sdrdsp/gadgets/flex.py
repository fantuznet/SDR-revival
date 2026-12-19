"""FLEX 1600: pager frames made and read, numpy only.

FLEX is the other big paging protocol (after POCSAG): 2-FSK at 1600 bit/s
and ±4.8 kHz, frames of 1.875 s, 128 frames a cycle, 15 cycles an hour.
This reads the 1600 bit/s 2-level mode (the 3200 and 4-level modes are
named when their sync is heard, not decoded) and writes frames of it for
testing decoders. multimon-ng reads the live channel (the Pagers panel);
tests/test_flex.py checks that multimon-ng reads what this writes.

A frame, in order (written from the protocol's published layout; the
BCH code is the same BCH(31,21) as POCSAG with the bits the other way):

- bit sync (32 alternating bits), then 64 bits: the mode code (0x870C for
  1600/2), 0xA6C6AAAA, the mode code inverted; 16 more sync bits;
- the frame information word: cycle and frame number, 4-bit checksum;
- 40 bits of second sync, then 11 blocks of 8 words of 32 bits, each block
  interleaved (bit 0 of words 0..7, then bit 1, ...): 88 words;
- word 0 (block information word) says where the addresses and the vectors
  start; one address and one vector per page; the vectors point at the
  message words (alphanumeric 7-bit, three characters a word; numeric
  4-bit digits; tone only).

Each word is repaired up to two wrong bits (the parity bit refuses three).
A word that cannot be repaired costs only the page it belongs to.
"""

from __future__ import annotations

import numpy as np

from . import pocsag
from .common import GadgetError, channel, check_channel, fm_demod, lowpass, mix, smooth

BAUD = 1600
DEVIATION = 4800.0
SYNC_MARKER = 0xA6C6AAAA
MODES = {0x870C: (1600, 2), 0xB068: (1600, 4), 0x7B18: (3200, 2), 0xDEA0: (3200, 4),
         0x4C7C: (3200, 4)}  # fmt: skip
CODE = 0x870C  # 1600 bit/s, 2 levels
SYNC_ERRORS = 3  # wrong bits allowed in the marker and in the mode code
BLOCKS, BLOCK_WORDS = 11, 8
PHASE_WORDS = BLOCKS * BLOCK_WORDS
DATA_BITS = PHASE_WORDS * 32  # 2816 bits, 1.76 s
FRAME_BITS = 32 + 64 + 16 + 32 + 40 + DATA_BITS  # 3000 bits, 1.875 s
FIW_AT, DATA_AT = 64 + 16, 64 + 16 + 32 + 40  # from the start of the 64-bit sync
SHORT_MIN, SHORT_MAX = 1, 0x1E0000 - 0x8000  # capcodes with a one-word address
IDLE = 0x1FFFFF
TYPES = {0: "secure", 1: "instruction", 2: "tone", 3: "numeric", 4: "special numeric",
         5: "alpha", 6: "binary", 7: "numbered numeric"}  # fmt: skip
KIND_TYPE = {"alpha": 5, "numeric": 3, "tone": 2}
BCD = "0123456789 U -]["
FILL_DIGIT, FILL_CHAR = 0xC, 0x03
CHANNEL_BW = 25e3
CHANNEL_RATE = 48000
BLOCK_S = 60.0
OVERLAP_S = 4.0  # more than a frame
MAX_SECONDS = 3600.0
DEDUPE_S = 1.0


# -- words ----------------------------------------------------------------


def _rev31(x: int) -> int:
    return int(f"{x & 0x7FFFFFFF:031b}"[::-1], 2)


def bch_word(data: int) -> int:
    """A 21-bit value as a FLEX codeword: data in bits 0..20, BCH parity in
    21..30 (bit b is the coefficient of x^(30-b)), even parity in bit 31."""
    poly = _rev31(data & IDLE)  # data bit b -> x^(30-b)
    rem = poly
    for deg in range(30, 9, -1):
        if rem >> deg & 1:
            rem ^= pocsag.GEN << (deg - 10)
    word = _rev31(poly | rem)
    return word | (bin(word).count("1") & 1) << 31


def fix_word(word: int) -> tuple[int | None, int]:
    """(the 21 data bits, bits repaired), or (None, -1) when it cannot be repaired."""
    as_pocsag = (_rev31(word) << 1) | (word >> 31 & 1)
    fixed, flips = pocsag.fix(as_pocsag)
    if fixed is None:
        return None, -1
    return _rev31(fixed >> 1) & IDLE, flips


def with_checksum(value: int) -> int:
    """value (21 bits) with its low 4 bits set so the nibbles add up to 0xF."""
    v = value & 0x1FFFF0
    s = sum((v >> k) & 0xF for k in (4, 8, 12, 16)) + ((v >> 20) & 1)
    return v | ((0xF - s) & 0xF)


def checksum_ok(value: int) -> bool:
    return (sum((value >> k) & 0xF for k in (0, 4, 8, 12, 16)) + ((value >> 20) & 1)) & 0xF == 0xF


# -- making a frame -------------------------------------------------------


def _alpha_words(text: str, number: int) -> list[int]:
    try:
        chars = list(text.encode("ascii"))
    except UnicodeEncodeError as exc:
        raise GadgetError("an alphanumeric page is 7-bit ASCII") from exc
    signature = (~sum(chars)) & 0x7F  # the first fragment's signature slot
    slots = [signature, *chars]
    slots += [FILL_CHAR] * (-len(slots) % 3)
    body = [slots[i] | slots[i + 1] << 7 | slots[i + 2] << 14 for i in range(0, len(slots), 3)]
    header = (3 << 11) | ((number & 0x3F) << 13)  # one fragment (F=3), not continued
    header |= sum(body) & 0x3FF  # a message checksum, not checked on reading
    return [header, *body]


def _numeric_words(text: str) -> list[int]:
    if any(c not in BCD for c in text):
        raise GadgetError(f"numeric pages are digits, space, U, - and brackets, not {text!r}")
    bits = [0, 0]  # two header bits
    for c in text:
        d = BCD.index(c)
        bits += [(d >> k) & 1 for k in range(4)]
    while len(bits) % 21:
        bits += [(FILL_DIGIT >> k) & 1 for k in range(4)][: 21 - len(bits) % 21]
    words = [sum(b << k for k, b in enumerate(bits[i : i + 21])) for i in range(0, len(bits), 21)]
    if len(words) > 8:
        raise GadgetError("a numeric page is at most 40 digits")
    return words


def message_start(pages: list[dict]) -> int:
    return 1 + 2 * len(pages)


def frame_words(pages: list[dict]) -> list[int]:
    """The 88 data words (BCH-encoded) of one frame carrying the pages."""
    if not pages:
        raise GadgetError("a frame carries at least one page")
    n = len(pages)
    vstart, at = 1 + n, message_start(pages)
    data = [with_checksum(vstart << 10)]  # BIW: addresses from word 1, vectors after
    vectors, messages = [], []
    for i, p in enumerate(pages):
        cap = int(p["capcode"])
        if not SHORT_MIN <= cap <= SHORT_MAX:
            raise GadgetError(f"capcode {cap}: short addresses are {SHORT_MIN}..{SHORT_MAX}")
        data.append(cap + 0x8000)
        kind = p.get("kind", "alpha")
        if kind == "alpha":
            words = _alpha_words(str(p.get("text", "")), i)
            vectors.append(with_checksum(5 << 4 | at << 7 | len(words) << 14))
        elif kind == "numeric":
            words = _numeric_words(str(p.get("text", "")))
            vectors.append(with_checksum(3 << 4 | at << 7 | (len(words) - 1) << 14))
        elif kind == "tone":
            words = []
            vectors.append(with_checksum(2 << 4 | 1 << 7))
        else:
            raise GadgetError(f"kind: alpha, numeric or tone, not {kind!r}")
        messages += words
        at += len(words)
    data += vectors + messages
    if len(data) > PHASE_WORDS or at > 0x7F:
        raise GadgetError(f"the pages do not fit one frame ({len(data)} of {PHASE_WORDS} words)")
    data += [IDLE] * (PHASE_WORDS - len(data))
    return [bch_word(v) for v in data]


def _word_bits(word: int) -> list[int]:
    return [(word >> k) & 1 for k in range(32)]  # least significant bit first


def frame_bits(words: list[int], cycle: int = 0, frame: int = 0) -> list[int]:
    """One frame as line bits, 1 = the lower tone (pocsag.modulate's convention).

    The sync is written so that a 1 is the lower tone, the data so that a 1
    is the upper one, as multimon-ng reads them."""
    if not (0 <= cycle < 16 and 0 <= frame < 128):
        raise GadgetError("cycle is 0..15 and frame 0..127")
    sync = (CODE << 48) | (SYNC_MARKER << 16) | (~CODE & 0xFFFF)
    out = [1, 0] * 16
    out += [(sync >> (63 - k)) & 1 for k in range(64)]
    tail = ~(SYNC_MARKER >> 16) & 0xFFFF  # the inverted A word goes on
    out += [(tail >> (15 - k)) & 1 for k in range(16)]
    data = _word_bits(bch_word(with_checksum(cycle << 4 | frame << 8)))
    data += [1, 0] * 20  # second sync
    blocks = np.array([_word_bits(w) for w in words], np.uint8).reshape(BLOCKS, BLOCK_WORDS, 32)
    data += blocks.transpose(0, 2, 1).ravel().tolist()  # bit 0 of each word, then bit 1, ...
    return out + [1 - b for b in data]


def page_iq(
    pages: list[dict],
    rate: int = CHANNEL_RATE,
    cycle: int = 0,
    frame: int = 0,
    baud: float = BAUD,
) -> np.ndarray:
    """NBFM complex baseband of one frame carrying the pages."""
    bits = [1, 0] * 80 + frame_bits(frame_words(pages), cycle, frame)  # a little more bit sync
    return pocsag.modulate(bits, baud, rate, DEVIATION)


# -- reading --------------------------------------------------------------


def tone_centre(f_hz: np.ndarray) -> float:
    """The middle of the two tones in a frequency track (Hz), also when one
    tone takes nearly all the time (a frame of idle words is all ones)."""
    if f_hz.size < 64:
        return 0.0
    span = DEVIATION + pocsag.MAX_OFFSET_HZ + 2000.0
    hist, edges = np.histogram(f_hz, bins=int(2 * span / 200), range=(-span, span))
    mid = (edges[:-1] + edges[1:]) / 2
    peak = float(mid[int(np.argmax(hist))])
    other = peak - 2 * DEVIATION if peak > 0 else peak + 2 * DEVIATION
    near = np.abs(mid - other) <= 800
    if hist[near].sum() >= 0.01 * hist.sum():
        other = float(mid[near][int(np.argmax(hist[near]))])
        a = f_hz[np.abs(f_hz - peak) <= 600].mean()
        b = f_hz[np.abs(f_hz - other) <= 600].mean()
        centre = float(a + b) / 2
    else:  # one tone only: the other is where the offset stays in range
        centre = peak - DEVIATION if peak > 0 else peak + DEVIATION
    return float(np.clip(centre, -pocsag.MAX_OFFSET_HZ, pocsag.MAX_OFFSET_HZ))


def demod_bits(iq: np.ndarray, rate: float) -> list[int]:
    """FSK baseband near 0 Hz -> hard bits (1 = lower tone), offset removed, clock followed."""
    sps = rate / BAUD
    bw = min(rate * 0.95, 2 * (DEVIATION + BAUD + pocsag.MAX_OFFSET_HZ))
    f0 = smooth(fm_demod(lowpass(iq, rate, bw)), max(1, int(sps / 2))) * rate
    offset = tone_centre(f0)
    if abs(offset) > 50.0:
        iq = mix(iq, rate, offset)
    y = lowpass(iq, rate, 2 * (DEVIATION + BAUD))
    f = smooth(fm_demod(y), max(1, int(sps / 2)))
    if f.size:
        f = f - tone_centre(f * rate) / rate  # what the mixer left
    return pocsag._clock(f, sps, pocsag._active(y, sps))


def _sync_hits(b: np.ndarray) -> list[tuple[int, bool, int]]:
    """(start of the 64-bit sync, inverted, mode code) wherever it is heard."""
    if b.size < 64:
        return []
    ref = np.array([1 if (SYNC_MARKER >> (31 - i)) & 1 else -1 for i in range(32)], np.int32)
    c = np.correlate(b.astype(np.int32) * 2 - 1, ref, mode="valid")
    need = 32 - 2 * SYNC_ERRORS
    out = []
    for k in np.flatnonzero(np.abs(c) >= need).tolist():
        start = k - 16
        if start < 0 or start + 64 > b.size:
            continue
        inv = c[k] < 0
        w = b[start : start + 64] ^ (1 if inv else 0)
        code = int("".join(map(str, w[:16])), 2)
        low = int("".join(map(str, w[48:64])), 2)
        if bin(code ^ (~low & 0xFFFF)).count("1") >= SYNC_ERRORS + 1:
            continue
        mode = next((m for m in MODES if bin(m ^ code).count("1") <= SYNC_ERRORS), None)
        if mode is not None:
            out.append((start, bool(inv), mode))
    return out


def _bits_word(bits) -> int:
    return sum(int(b) << k for k, b in enumerate(bits))


def decode_bits(bits, t0: float = 0.0, baud: float = BAUD) -> list[dict]:
    """Pages in a stream of hard bits (1 = lower tone)."""
    b = np.asarray(bits, np.uint8)
    pages: list[dict] = []
    last_end = -1
    for start, inv, mode in _sync_hits(b):
        if start < last_end:
            continue  # inside a frame already read
        head = {"time": round(t0 + max(0, start - 32) / baud, 3)}  # the frame's bit sync
        if MODES[mode] != (1600, 2):
            pages.append(head | {"protocol": f"FLEX{MODES[mode][0]}", "levels": MODES[mode][1],
                                 "kind": "unsupported mode", "text": ""})  # fmt: skip
            last_end = start + 64
            continue
        flip = 0 if inv else 1  # data: a 1 is the upper tone
        fiw_bits = b[start + FIW_AT : start + FIW_AT + 32] ^ flip
        if fiw_bits.size < 32:
            break
        fiw, _ = fix_word(_bits_word(fiw_bits))
        if fiw is None or not checksum_ok(fiw):
            continue
        data = b[start + DATA_AT : start + DATA_AT + DATA_BITS] ^ flip
        if data.size < DATA_BITS:  # the recording ends inside the frame
            data = np.concatenate((data, np.zeros(DATA_BITS - data.size, np.uint8)))
        grid = data.reshape(BLOCKS, 32, BLOCK_WORDS).transpose(0, 2, 1).reshape(PHASE_WORDS, 32)
        weights = (1 << np.arange(32, dtype=np.uint64)).astype(np.uint64)
        words = (grid.astype(np.uint64) * weights).sum(axis=1).astype(np.int64).tolist()
        head |= {"cycle": (fiw >> 4) & 0xF, "frame": (fiw >> 8) & 0x7F}
        pages += [head | p for p in decode_words(words)]
        last_end = start + FRAME_BITS - 64
    return pages


def decode_words(words: list[int]) -> list[dict]:
    """Pages in the 88 received words of a frame (phase A)."""
    fixed = [fix_word(int(w)) for w in words]
    data = [v for v, _ in fixed]
    flips = [n for _, n in fixed]
    biw = data[0]
    if biw is None or biw in (0, IDLE):
        return []
    a0, v0 = ((biw >> 8) & 3) + 1, (biw >> 10) & 0x3F
    if v0 < a0 or v0 + (v0 - a0) > PHASE_WORDS:
        return []
    out = []
    for i in range(a0, v0):
        aw, vw = data[i], data[v0 + i - a0]
        if aw is None or vw is None or aw in (0, IDLE):
            continue
        cap = aw - 0x8000
        page = {"protocol": "FLEX1600", "levels": 2, "phase": "A"}
        if not SHORT_MIN <= cap <= SHORT_MAX:
            continue  # a long (two-word) address: not read here
        kind_no = (vw >> 4) & 7
        page |= {"capcode": cap, "kind": TYPES[kind_no]}
        used = [0, i, v0 + i - a0]
        if kind_no in (0, 5):  # secure and alphanumeric: 7-bit text
            first, n = (vw >> 7) & 0x7F, (vw >> 14) & 0x7F
            idx = list(range(first, first + n))
            if not n or idx[-1] >= PHASE_WORDS:
                continue
            page |= _alpha(data, idx)
        elif kind_no in (3, 4, 7):
            first, n = (vw >> 7) & 0x7F, ((vw >> 14) & 7) + 1
            idx = list(range(first, first + n))
            if idx[-1] >= PHASE_WORDS:
                continue
            page["text"] = _numeric(data, idx, 10 if kind_no == 7 else 2)
        elif kind_no == 2:
            idx = []
            if (vw >> 7) & 3:
                page["text"] = ""  # tone only
            else:  # a short numeric message inside the vector: three digits
                page["text"] = "".join(
                    BCD[(vw >> k) & 0xF] for k in (9, 13, 17) if (vw >> k) & 0xF != FILL_DIGIT
                )
        else:
            idx = []
            page["text"] = ""
        used += idx
        page["errors"] = sum(max(flips[k], 0) for k in used)
        page["bad"] = sum(data[k] is None for k in idx)
        out.append(page)
    return out


def _alpha(data: list, idx: list[int]) -> dict:
    header = data[idx[0]]
    frag = (header >> 11) & 3 if header is not None else 3
    cont = (header >> 10) & 1 if header is not None else 0
    text = []
    for n, k in enumerate(idx[1:]):
        v = data[k]
        slots = [None, None, None] if v is None else [v & 0x7F, v >> 7 & 0x7F, v >> 14 & 0x7F]
        if n == 0 and frag == 3:
            slots = slots[1:]  # the first fragment starts with its signature
        for ch in slots:
            if ch is None:
                text.append("?")
            elif ch != FILL_CHAR:
                text.append(chr(ch))
    return {"text": "".join(text), "fragment": "F" if cont else ("K" if frag == 3 else "C")}


def _numeric(data: list, idx: list[int], skip: int) -> str:
    bits: list[int] = []
    for k in idx:
        v = data[k]
        bits += [None] * 21 if v is None else [(v >> j) & 1 for j in range(21)]
    out = []
    for p in range(skip, len(bits) - 3, 4):
        nib = bits[p : p + 4]
        if any(x is None for x in nib):
            out.append("?")
            continue
        d = sum(x << j for j, x in enumerate(nib))
        if d != FILL_DIGIT:
            out.append(BCD[d])
    return "".join(out)


def decode_auto(iq: np.ndarray, rate: float, t0: float = 0.0) -> list[dict]:
    """Pages in channel-filtered baseband at 0 Hz."""
    if rate > CHANNEL_RATE * 1.5:
        iq, rate = channel(iq, rate, 0.0, CHANNEL_BW, CHANNEL_RATE)
    return decode_bits(demod_bits(iq, rate), t0)


def decode_file(path, freq: float | None = None, max_seconds: float = MAX_SECONDS) -> dict:
    """Every page in a SigMF recording, read in overlapping blocks."""
    from .. import sigmf_io

    path = str(path)
    offset, frequency = check_channel(path, freq, CHANNEL_BW)
    meta = sigmf_io.read_meta(path)
    rate = float(meta["sample_rate"])
    block = int(BLOCK_S * rate)
    step = int((BLOCK_S - min(OVERLAP_S, BLOCK_S / 2)) * rate)
    limit = int(max_seconds * rate)
    pages: list[dict] = []
    start, seconds = 0, 0.0
    while start < limit:
        iq = sigmf_io.read_samples(path, start, min(block, limit - start))
        if iq.size == 0:
            break
        y, r = channel(mix(iq, rate, offset, start), rate, 0.0, CHANNEL_BW, CHANNEL_RATE)
        pages += decode_auto(y, r, t0=start / rate)
        seconds = (start + iq.size) / rate
        if iq.size < block:
            break
        start += step
    out: list[dict] = []
    seen: dict[tuple, float] = {}
    for p in sorted(pages, key=lambda p: (p["time"], p.get("bad", 0))):
        key = (p.get("capcode"), p.get("text"), p.get("frame"))
        if key in seen and p["time"] - seen[key] < DEDUPE_S:
            continue
        seen[key] = p["time"]
        out.append(p)
    return {
        "frequency": frequency,
        "seconds": round(seconds, 2),
        "truncated": seconds >= max_seconds - 1 / rate,
        "pages": out,
    }
