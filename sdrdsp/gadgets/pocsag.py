"""POCSAG pages: make them (to test pager decoders) and read them back.

POCSAG (ITU-R M.584): 576 bits of 1010 preamble, then batches of a sync
word and 8 frames of two 32-bit codewords. A page is an address codeword
(in frame RIC mod 8) followed by message codewords; each codeword carries
21 bits protected by a BCH(31,21) code plus an even parity bit. 2-FSK,
+-4.5 kHz, 512/1200/2400 baud; a 1 is the lower tone.

encode() and decode() are exact inverses. The receiver is built for weak
and imperfect signals: it fixes up to two wrong bits per codeword (the
code's limit, as good pagers do), accepts a sync word with up to two wrong
bits, keeps the batch timing across a sync word it cannot read while a
message is running, removes the carrier offset, and follows a bit clock
that runs fast or slow. Each page can report how many bits were fixed and
how many codewords could not be. multimon-ng (decoder: multimon) reads the
same signals; this module lets you make known-good pages for it without a
transmitter, or, as a licensed amateur, page your own pager on 70 cm
(gadget pocsag send --tx, through the TX guard).
"""

from __future__ import annotations

import numpy as np

from .common import fm_demod, lowpass, mix, smooth

SYNC = 0x7CD215D8
IDLE = 0x7A89C197
PREAMBLE_BITS = 576
DEVIATION = 4500.0
GEN = 0x769  # x^10 + x^9 + x^8 + x^6 + x^5 + x^3 + 1
FUNCTIONS = {"numeric": 0, "tone": 1, "alpha": 3}
NUMERIC = "0123456789*U -)("  # BCD digits as pagers show them
MAX_BIT_ERRORS = 2  # per codeword: BCH(31,21) corrects two
SYNC_ERRORS = 2  # wrong bits allowed in a sync word that starts a lock
FLYWHEEL_SYNC_ERRORS = 6  # ... and in the next one, where it is expected
FLYWHEEL_BATCHES = 2  # batches read on without a sync word, mid-message
LOCK_WORDS_FIXED_SYNC = 12  # codewords of 16 that must check after an imperfect sync
MAX_OFFSET_HZ = 4000.0  # carrier offset the receiver removes
CHARSETS = ("US", "DE")
# German pagers show umlauts in place of these 7-bit codes (multimon-ng -C DE).
_DE = str.maketrans({"[": "Ä", "\\": "Ö", "]": "Ü", "{": "ä", "|": "ö", "}": "ü", "~": "ß"})
_CONTROL = [
    "NUL",
    "SOH",
    "STX",
    "ETX",
    "EOT",
    "ENQ",
    "ACK",
    "BEL",
    "BS",
    "HT",
    "LF",
    "VT",
    "FF",
    "CR",
    "SO",
    "SI",
    "DLE",
    "DC1",
    "DC2",
    "DC3",
    "DC4",
    "NAK",
    "SYN",
    "ETB",
    "CAN",
    "EM",
    "SUB",
    "ESC",
    "FS",
    "GS",
    "RS",
    "US",
]


def _remainder(word: int) -> int:
    """BCH remainder of the 31-bit word (21 data bits, then 10 check bits)."""
    for i in range(30, 9, -1):
        if word & (1 << i):
            word ^= GEN << (i - 10)
    return word & 0x3FF


def _bch(data21: int) -> int:
    return (data21 << 10) | _remainder(data21 << 10)


def codeword(data21: int) -> int:
    cw = _bch(data21) << 1
    return cw | (bin(cw).count("1") & 1)


def _error_table() -> dict[int, tuple[int, int]]:
    """Syndrome -> (error pattern, wrong bits) for every one- and two-bit error."""
    table: dict[int, tuple[int, int]] = {}
    for i in range(31):
        table[_remainder(1 << i)] = (1 << i, 1)
        for j in range(i):
            table[_remainder((1 << i) | (1 << j))] = ((1 << i) | (1 << j), 2)
    return table


_ERRORS = _error_table()


def syndrome_ok(cw: int) -> bool:
    if bin(cw).count("1") & 1:
        return False
    return _remainder(cw >> 1) == 0


def fix(cw: int, max_errors: int = MAX_BIT_ERRORS) -> tuple[int | None, int]:
    """(corrected codeword, bits fixed), or (None, -1) when it cannot be fixed.

    Up to two wrong bits among the 31 BCH bits are found from the syndrome;
    the parity bit then catches a third: two fixes plus a parity failure is
    refused rather than guessed (a miscorrected address pages someone else).
    """
    s = _remainder(cw >> 1)
    if s:
        hit = _ERRORS.get(s)
        if hit is None or hit[1] > max_errors:
            return None, -1
        cw, flips = cw ^ (hit[0] << 1), hit[1]
    else:
        flips = 0
    if bin(cw).count("1") & 1:  # the parity bit is wrong, or a third bit is
        if flips == 2 or flips + 1 > max_errors:
            return None, -1
        cw, flips = cw ^ 1, flips + 1
    return cw, flips


def correct(cw: int, max_errors: int = MAX_BIT_ERRORS) -> int | None:
    """The codeword itself if it checks, else its fix (up to two bits), else None."""
    return fix(cw, max_errors)[0]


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
    bits: list[int], baud: float = 1200, rate: int = 48000, dev: float = DEVIATION
) -> np.ndarray:
    """2-FSK complex baseband: 1 = -dev, 0 = +dev, continuous phase."""
    sps = rate / baud
    idx = (np.arange(int(len(bits) * sps)) / sps).astype(int)
    f = np.where(np.asarray(bits)[idx] == 1, -dev, dev)
    return (0.7 * np.exp(2j * np.pi * np.cumsum(f) / rate)).astype(np.complex64)


def page_iq(ric: int, text: str, kind: str = "alpha", baud: int = 1200, rate: int = 48000):
    return modulate(to_bits(encode(ric, text, kind)), baud, rate)


# -- receive -------------------------------------------------------------------------


def carrier_offset(iq: np.ndarray, rate: float, baud: int = 1200) -> float:
    """Hz the FSK carrier sits off 0: the middle of its two tones."""
    bw = min(rate * 0.95, 2 * (DEVIATION + baud + MAX_OFFSET_HZ))
    f = fm_demod(lowpass(iq, rate, bw)) * rate
    if f.size < 64:
        return 0.0
    f = smooth(f, max(1, int(rate / baud / 2)))
    lo, hi = np.percentile(f, [10, 90])
    centre = float((lo + hi) / 2)
    return float(np.clip(centre, -MAX_OFFSET_HZ, MAX_OFFSET_HZ))


def _active(y: np.ndarray, sps: float) -> np.ndarray:
    """True where a signal is on: smoothed power well above the quiet floor."""
    p = smooth((np.abs(y) ** 2).astype(np.float32), max(1, int(sps)))
    db = 10 * np.log10(p + 1e-20)
    lo, hi = np.percentile(db, [10, 90]) if db.size else (0.0, 0.0)
    if hi - lo < 6.0:
        return np.ones(db.size, bool)  # all signal, or all noise
    return db > (lo + hi) / 2


def _clock(f: np.ndarray, sps: float, on: np.ndarray | None = None, gain: float = 0.08):
    """Hard bits from a frequency track centred on 0, the bit clock followed.

    The first phase comes from where the zero crossings bunch up (the
    preamble crosses at every bit edge; noise crosses anywhere); after that
    every crossing near an expected bit edge, where a signal is on, pulls
    the clock towards it, so a sender a little fast or slow stays in step."""
    neg = np.signbit(f)
    k = np.flatnonzero(neg[1:] != neg[:-1])
    a, b = f[k].astype(np.float64), f[k + 1].astype(np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        frac = np.where(a != b, a / (a - b), 0.5)
    cross = k + frac
    if on is not None and on.size == f.size:
        cross = cross[on[k]]
    first = cross[cross < (cross[0] if cross.size else 0) + 800 * sps]
    if first.size:
        ang = 2 * np.pi * (first % sps) / sps
        edge = (np.angle(np.mean(np.exp(1j * ang))) / (2 * np.pi)) % 1.0 * sps
        phase = (edge + sps / 2) % sps
    else:
        phase = sps / 2
    crossings = cross.tolist()
    window = 0.4 * sps
    out: list[int] = []
    t, j, last = phase, 0, f.size - 1
    fl = f.tolist()
    nc = len(crossings)
    while t < last:
        edge_t = t - sps / 2
        while j < nc and crossings[j] < edge_t - window:
            j += 1
        if j < nc and crossings[j] <= edge_t + window:
            t += gain * (crossings[j] - edge_t)
        i = int(t + 0.5)
        if i > last:
            break
        out.append(1 if fl[i] < 0 else 0)
        t += sps
    return out


def demod_bits(iq: np.ndarray, rate: float, baud: int = 1200) -> list[int]:
    """FSK baseband near 0 Hz -> hard bits: carrier offset removed, clock followed."""
    offset = carrier_offset(iq, rate, baud)
    if abs(offset) > 50.0:
        iq = mix(iq, rate, offset)
    y = lowpass(iq, rate, 2 * (DEVIATION + baud))
    sps = rate / baud
    f = smooth(fm_demod(y), max(1, int(sps / 2)))
    if f.size:
        lo, hi = np.percentile(f, [10, 90])
        f = f - (lo + hi) / 2  # what the mixer left
    return _clock(f, sps, _active(y, sps))


def _sync_hits(b: np.ndarray, max_errors: int) -> list[tuple[int, bool, int]]:
    """(bit index, inverted, wrong bits) of every sync word with at most max_errors wrong."""
    if b.size < 32:
        return []
    ref = np.array([1 if (SYNC >> (31 - i)) & 1 else -1 for i in range(32)], np.int32)
    c = np.correlate(b.astype(np.int32) * 2 - 1, ref, mode="valid")
    need = 32 - 2 * max_errors
    hits = [(int(k), False, int(32 - c[k]) // 2) for k in np.flatnonzero(c >= need)]
    hits += [(int(k), True, int(32 + c[k]) // 2) for k in np.flatnonzero(c <= -need)]
    return sorted(hits)


def _escape(chars: list[int], charset: str) -> str:
    out = []
    for v in chars:
        if v < 32:
            out.append(f"<{_CONTROL[v]}>")
        elif v == 127:
            out.append("<DEL>")
        else:
            out.append(chr(v))
    text = "".join(out)
    return text.translate(_DE) if charset == "DE" else text


def _alpha(bits: list[int]) -> tuple[list[int], float]:
    """7-bit characters up to the EOT/NUL padding, and the share that is text."""
    chars = []
    for k in range(0, len(bits) - 6, 7):
        v = sum(bits[k + j] << j for j in range(7))
        if v in (0, 4):  # NUL padding, EOT
            break
        chars.append(v)
    if not chars:
        return chars, 1.0
    good = sum(1 for v in chars if 32 <= v < 127 or v in (9, 10, 13))
    return chars, good / len(chars)


def _numeric(bits: list[int]) -> tuple[str, float]:
    digits = []
    for k in range(0, len(bits) - 3, 4):
        digits.append(NUMERIC[sum(bits[k + j] << j for j in range(4))])
    text = "".join(digits).rstrip()
    if not text:
        return text, 1.0
    return text, sum(1 for c in text if c in "0123456789 -") / len(text)


def message(bits: list[int], function: int, charset: str = "US") -> tuple[str, str]:
    """(kind, text) of a page's message bits.

    The function bits say what the sender meant (0 numeric, 3 alphanumeric
    on most networks) but nothing enforces it, so the content decides when
    the expected reading makes no sense and the other one does."""
    if not bits:
        return "tone", ""
    chars, alpha_ok = _alpha(bits)
    num, num_ok = _numeric(bits)
    if function == 0:
        use_alpha = num_ok < 0.9 and alpha_ok >= 0.95 and len(chars) > 0
    elif function == 3:
        use_alpha = not (alpha_ok < 0.9 and num_ok >= 0.95)
    else:
        use_alpha = alpha_ok >= 0.9 or num_ok < 0.9
    if use_alpha:
        return "alpha", _escape(chars, charset)
    return "numeric", num


def _text(bits: list[int], function: int, charset: str = "US") -> str:
    return message(bits, function, charset)[1]


def decode_bits(
    bits: list[int],
    positions: bool = False,
    details: bool = False,
    max_errors: int = MAX_BIT_ERRORS,
    charset: str = "US",
) -> list[dict]:
    """Find sync words (either polarity) and read the pages that follow.

    positions: also give each page "bit", the index of its address codeword.
    details: also "kind" (what the message holds), "errors" (bits fixed) and
    "bad" (codewords that could not be fixed and were read as received)."""
    b = np.asarray(bits, np.uint8).ravel()
    n = b.size
    pages: list[dict] = []
    cur: dict | None = None
    msg_bits: list[int] = []

    def word_at(k: int, inv: bool) -> int:
        v = 0
        for x in b[k : k + 32].tolist():
            v = (v << 1) | x
        return (~v & 0xFFFFFFFF) if inv else v

    def close():
        nonlocal cur, msg_bits
        if cur is not None:
            kind, cur["text"] = message(msg_bits, cur["function"], charset)
            if details:
                cur["kind"] = kind
            else:
                cur.pop("errors")
                cur.pop("bad")
            pages.append(cur)
        cur, msg_bits = None, []

    def batch(start: int, inv: bool) -> int:
        """Read one batch's 16 codewords; the number that checked (or were fixed)."""
        nonlocal cur, msg_bits
        good = 0
        for frame_word in range(16):
            k = start + 32 * frame_word
            if k + 32 > n:
                break
            raw = word_at(k, inv)
            cw, flips = fix(raw, max_errors)
            good += cw is not None
            if cw is None:
                if cur is not None and raw >> 31:  # most likely more of the message
                    cur["bad"] += 1
                    chunk = (raw >> 11) & 0xFFFFF
                    msg_bits += [(chunk >> (19 - x)) & 1 for x in range(20)]
                else:
                    close()
                continue
            if cw == IDLE:
                close()
                continue
            data = cw >> 11
            if data & (1 << 20):  # message codeword
                if cur is not None:
                    cur["errors"] += flips
                    chunk = data & 0xFFFFF
                    msg_bits += [(chunk >> (19 - x)) & 1 for x in range(20)]
            else:
                close()
                cur = {
                    "ric": ((data >> 2) << 3) | (frame_word // 2),
                    "function": data & 3,
                    "errors": flips,
                    "bad": 0,
                }
                if positions:
                    cur["bit"] = k
        return good

    def readable(start: int, inv: bool) -> bool:
        """Mostly codewords: a batch whose sync word was lost, not noise."""
        good = sum(
            1
            for w in range(16)
            if start + 32 * (w + 1) <= n and fix(word_at(start + 32 * w, inv), max_errors)[0]
        )
        return good >= 10

    hits = _sync_hits(b, SYNC_ERRORS)
    h, pos = 0, 0
    while h < len(hits):
        at, inv, wrong = hits[h]
        if at < pos:
            h += 1
            continue
        # Noise makes a near-sync now and then, and about a quarter of random
        # words "fix" into some codeword: a sync word that needed fixing starts
        # a lock only when nearly its whole batch checks.
        if batch(at + 32, inv) < (LOCK_WORDS_FIXED_SYNC if wrong else 4):
            close()
            pos = at + 1
            h += 1
            continue
        coast = 0
        while True:
            nxt = at + 32 + 512
            if nxt + 32 > n:
                at = nxt
                break
            dist = bin(word_at(nxt, inv) ^ SYNC).count("1")
            if dist <= FLYWHEEL_SYNC_ERRORS:
                coast = 0
            elif cur is not None and coast < FLYWHEEL_BATCHES and readable(nxt + 32, inv):
                coast += 1
            else:
                at = nxt
                break
            at = nxt
            batch(at + 32, inv)
        close()
        pos = at
    close()
    return pages


def decode(iq: np.ndarray, rate: float, baud: int = 1200) -> list[dict]:
    return decode_bits(demod_bits(iq, rate, baud))


# -- a recording, every speed --------------------------------------------------------

BAUDS = (512, 1200, 2400)
KINDS = {v: k for k, v in FUNCTIONS.items()} | {2: "alpha?"}
CHANNEL_RATE = 48000
CHANNEL_BW = 25e3
BLOCK_S = 60.0  # decode a long recording in blocks this long ...
OVERLAP_S = 12.0  # ... overlapping by more than the longest page at 512 baud
MAX_SECONDS = 3600.0


def bursts(iq: np.ndarray, rate: float, min_s: float = 0.4) -> list[tuple[int, int]]:
    """(start, end) samples where something transmits: power well above the floor.

    Pagers key up for a page and drop; decoding each burst on its own keeps
    the bit clock of one sender from being judged by another's."""
    win = max(1, int(rate * 0.02))
    n = iq.size // win
    if n < 4:
        return [(0, iq.size)]
    p = np.mean(np.abs(iq[: n * win].reshape(n, win)) ** 2, axis=1) + 1e-20
    db = 10 * np.log10(p)
    floor = float(np.percentile(db, 20))
    if float(np.percentile(db, 95)) - floor < 6.0:
        return [(0, iq.size)]  # all signal (or all noise): one piece
    on = db > floor + 6.0
    out, start = [], None
    pad = int(rate * 0.1)
    for k, v in enumerate([*on, False]):
        if v and start is None:
            start = k
        elif not v and start is not None:
            if (k - start) * win >= min_s * rate:
                out.append((max(0, start * win - pad), min(iq.size, k * win + pad)))
            start = None
    return out


def burst_level_db(iq: np.ndarray) -> float:
    """Mean power of a burst, dB relative to full scale (comparable across files)."""
    p = float(np.mean(np.abs(iq.astype(np.complex64)) ** 2)) if iq.size else 0.0
    return round(10 * np.log10(max(p, 1e-20)), 1)


def decode_auto(
    iq: np.ndarray, rate: float, bauds=BAUDS, t0: float = 0.0, charset: str = "US"
) -> list[dict]:
    """Pages at any of `bauds` in channel-filtered baseband at 0 Hz, each with
    "baud", "protocol" (as multimon-ng names it), "kind", "time" (s),
    "errors" and "bad" (bits fixed, codewords not fixable) and "level_db"."""
    out: list[dict] = []
    for a, b in bursts(iq, rate):
        seg = iq[a:b]
        level = burst_level_db(seg)
        for baud in bauds:
            pages = decode_bits(demod_bits(seg, rate, baud), True, True, charset=charset)
            for page in pages:
                bit = page.pop("bit")
                out.append(
                    {
                        **page,
                        "baud": baud,
                        "protocol": f"POCSAG{baud}",
                        "time": round(t0 + (a + bit * rate / baud) / rate, 2),
                        "level_db": level,
                    }
                )
    return dedupe(out)


def dedupe(pages: list[dict], within_s: float = 2.0) -> list[dict]:
    """One copy of a page seen twice (overlapping blocks, a neighbour speed).

    Of two copies, the one with fewer unfixable codewords and fixed bits is kept."""
    out: list[dict] = []
    for p in sorted(pages, key=lambda x: x["time"]):
        twin = next(
            (
                k
                for k in range(max(0, len(out) - 8), len(out))
                if out[k]["ric"] == p["ric"]
                and out[k]["function"] == p["function"]
                and abs(out[k]["time"] - p["time"]) <= within_s
                and (out[k]["text"] == p["text"] or out[k].get("bad") or p.get("bad"))
            ),
            None,
        )
        if twin is None:
            out.append(p)
        elif (p.get("bad", 0), p.get("errors", 0)) < (
            out[twin].get("bad", 0),
            out[twin].get("errors", 0),
        ):
            out[twin] = p
    return out


def decode_file(
    path,
    freq: float | None = None,
    bauds=BAUDS,
    max_seconds: float = MAX_SECONDS,
    charset: str = "US",
) -> dict:
    """Every page in a SigMF recording, read in overlapping blocks.

    freq: the pager channel when it is not the recording's centre."""
    from .. import sigmf_io
    from .common import GadgetError, channel, mix

    meta = sigmf_io.read_meta(path)
    rate = float(meta["sample_rate"])
    offset = (freq - meta["frequency"]) if freq else 0.0
    if abs(offset) > rate / 2 - CHANNEL_BW / 2:
        raise GadgetError(
            f"{freq / 1e6:.4f} MHz is outside this recording "
            f"({meta['frequency'] / 1e6:.4f} MHz +- {rate / 2e6:.3f} MHz)"
        )
    if charset not in CHARSETS:
        raise GadgetError(f"charset: one of {', '.join(CHARSETS)}")
    block, step = int(BLOCK_S * rate), int((BLOCK_S - OVERLAP_S) * rate)
    limit = int(max_seconds * rate)
    pages: list[dict] = []
    start, seconds = 0, 0.0
    while start < limit:
        iq = sigmf_io.read_samples(path, start, min(block, limit - start))
        if iq.size == 0:
            break
        # start=: the mixer's phase runs on across blocks
        y, r = channel(mix(iq, rate, offset, start), rate, 0.0, CHANNEL_BW, CHANNEL_RATE)
        pages += decode_auto(y, r, bauds, t0=start / rate, charset=charset)
        seconds = (start + iq.size) / rate
        if iq.size < block:
            break
        start += step
    return {
        "frequency": float(freq or meta["frequency"]),
        "seconds": round(seconds, 2),
        "truncated": seconds >= max_seconds - 1 / rate,
        "bauds": list(bauds),
        "pages": dedupe(pages),
    }
