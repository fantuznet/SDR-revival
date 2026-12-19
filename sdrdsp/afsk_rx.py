"""AFSK1200 receive: Bell 202 audio or NBFM IQ to AX.25 frames (APRS, packet).

Built in and numpy only, so a recording can be read without Dire Wolf
(`sdrdsp gadget aprs decode`, the chat gadget). How it reads a frame:

1. Tone energy over one bit for the mark (1200 Hz) and space (2200 Hz)
   tones. Radios tilt one tone against the other (pre- and de-emphasis, the
   "twist"), so several slicers weigh the space tone differently
   (SPACE_GAINS, 0.25x to 4x, as Dire Wolf's multiple slicers do) and each
   decodes on its own.
2. The bit clock follows the transmitter: a phase-locked loop on the tone
   transitions (each placed between samples by interpolation) corrects the
   timing and tracks up to MAX_SPEED_ERROR of speed. Each bit is read at the
   middle of its slot, so a short glitch inside a bit does no harm.
3. NRZI, HDLC flags and bit stuffing, the X.25 frame check. A frame that
   fails the check is tried again with one bit, or one symbol (two adjacent
   bits), changed among the REPAIR_CANDIDATES bits read with the least
   margin; it is kept only if the check then passes and the result is a valid
   AX.25 frame. Trying a few weak bits instead of every bit keeps the chance
   of a wrong "repair" of a badly damaged frame near 2 * 12 / 65536.
4. The frames of all slicers are merged: each frame once, the unrepaired
   copy first.

Bounded: frames of MIN_FRAME..MAX_FRAME bytes and at most MAX_ADDRESSES
addresses; files are read in chunks and decoded in overlapping blocks, up
to max_seconds.
"""

from __future__ import annotations

import itertools
import re
import wave

import numpy as np

from .gadgets.common import GadgetError, fm_demod, lowpass, mix

BAUD = 1200.0
MARK, SPACE = 1200.0, 2200.0
MIN_FRAME = 17  # bytes with the FCS: two addresses, control, FCS
MAX_FRAME = 330  # ten addresses, control, PID, 256 bytes of information, FCS
MAX_ADDRESSES = 10
GOOD_RESIDUE = 0xF0B8  # the X.25 CRC register after a good frame and its FCS
SPACE_GAINS = (0.25, 0.5, 1.0, 2.0, 4.0)
OVERSAMPLE = 8  # discriminator samples per bit
PLL_ALPHA = 0.3  # share of each transition's timing error taken at once ...
PLL_BETA = 0.02  # ... and into the bit period (speed tracking)
MAX_SPEED_ERROR = 0.03
MAX_RUN = 8  # bits without a transition: no longer data (stuffing allows 6)
REPAIR_CANDIDATES = 12
DEDUPE_S = 1.0
AUDIO_RATE = 48000
CHANNEL_BW = 16e3  # NBFM APRS: 2 * (3 kHz deviation + 2.2 kHz) + margin
BLOCK_S = 30.0  # decode in blocks this long ...
OVERLAP_S = 3.5  # ... overlapping by more than the longest frame (2.7 s)
CHUNK_SAMPLES = 1 << 21  # IQ read at a time (16 MB as complex64)
MARGIN = 8192  # IQ samples either side of a chunk for the filter's edges
MAX_SECONDS = 3600.0

_CALL = re.compile(r"^[A-Z0-9]{1,6}$")


def _crc_table() -> list[int]:
    out = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0x8408 if c & 1 else c >> 1
        out.append(c)
    return out


_CRC = _crc_table()


def crc_register(data: bytes, crc: int = 0xFFFF) -> int:
    """X.25 CRC register over data (GOOD_RESIDUE after a frame with its FCS)."""
    for b in data:
        crc = (crc >> 8) ^ _CRC[(crc ^ b) & 0xFF]
    return crc


# -- AX.25 ----------------------------------------------------------------


def ax25_decode(body: bytes) -> dict | None:
    """An AX.25 frame (no FCS) to {src, dst, path, control, pid, info, ui,
    tnc2}, or None when its addresses are not valid callsigns."""
    addrs: list[tuple[str, bool]] = []
    i = 0
    while True:
        if i + 7 > len(body) or len(addrs) >= MAX_ADDRESSES:
            return None
        a = body[i : i + 7]
        if any(c & 1 for c in a[:6]):
            return None
        name = "".join(chr(c >> 1) for c in a[:6]).rstrip(" ")
        if not _CALL.match(name):
            return None
        ssid = (a[6] >> 1) & 0x0F
        addrs.append((f"{name}-{ssid}" if ssid else name, bool(a[6] & 0x80)))
        i += 7
        if a[6] & 1:
            break
    if len(addrs) < 2 or i >= len(body):
        return None
    control = body[i]
    i += 1
    pid = None
    if control & 0x01 == 0 or control & 0xEF == 0x03:  # I and UI frames carry a PID
        if i >= len(body):
            return None
        pid = body[i]
        i += 1
    info = body[i:].decode("latin-1")
    digis = addrs[2:]
    last = max((k for k, (_, h) in enumerate(digis) if h), default=-1)
    path = [c + ("*" if k == last else "") for k, (c, _) in enumerate(digis)]
    src, dst = addrs[1][0], addrs[0][0]
    return {
        "src": src,
        "dst": dst,
        "path": path,
        "control": control,
        "pid": pid,
        "ui": control & 0xEF == 0x03 and pid == 0xF0,
        "info": info,
        "tnc2": f"{src}>{dst}{''.join(',' + p for p in path)}:{info}",
    }


# -- HDLC -----------------------------------------------------------------


def _frame_bytes(chunk: str) -> bytes | None:
    """Stuffed bits between two flags to bytes with a good check, or None."""
    if "111111" in chunk:
        return None
    bits = chunk.replace("111110", "11111")
    if len(bits) % 8 or not MIN_FRAME * 8 <= len(bits) <= MAX_FRAME * 8:
        return None
    a = np.frombuffer(bits.encode(), np.uint8) - 48
    data = np.packbits(a, bitorder="little").tobytes()
    return data if crc_register(data) == GOOD_RESIDUE else None


def _flip(chunk: str, at: list[int]) -> str:
    s = list(chunk)
    for i in at:
        s[i] = "1" if s[i] == "0" else "0"
    return "".join(s)


def hdlc_frames(bits, margin=None, times=None, repair: bool = True) -> list[dict]:
    """Frames between flags: [{frame (no FCS), repaired (bits changed), time}].

    margin: how clearly each bit was read (lower = weaker); a frame that fails
    the check is retried with its weakest bits changed (no margin: no
    repair). times: the time of each bit."""
    s = bits if isinstance(bits, str) else "".join("1" if b else "0" for b in bits)
    flags = [m.start() for m in re.finditer("(?=01111110)", s)]
    out = []
    for a, b in itertools.pairwise(flags):
        lo, hi = a + 8, b
        if not MIN_FRAME * 8 <= hi - lo <= MAX_FRAME * 8 * 6 // 5 + 8:
            continue
        chunk = s[lo:hi]
        data, fixed = _frame_bytes(chunk), 0
        if data is None and repair and margin is not None:
            seg = np.asarray(margin[lo:hi])
            cand = np.argsort(seg, kind="stable")[:REPAIR_CANDIDATES].tolist()
            for flips in [[i] for i in cand] + [[i, i + 1] for i in cand if i + 1 < hi - lo]:
                data = _frame_bytes(_flip(chunk, flips))
                if data is not None and ax25_decode(data[:-2]) is not None:
                    fixed = len(flips)
                    break
                data = None
        if data is None or ax25_decode(data[:-2]) is None:
            continue
        t = float(times[lo]) if times is not None and lo < len(times) else None
        out.append({"frame": data[:-2], "repaired": fixed, "time": t})
    return out


# -- demodulation ---------------------------------------------------------


def _box(x: np.ndarray, n: int) -> np.ndarray:
    return np.convolve(x, np.full(n, 1.0 / n, np.float32), "same")


def tone_levels(audio: np.ndarray, rate: float) -> tuple[np.ndarray, np.ndarray, float]:
    """Mark and space energy over one bit, OVERSAMPLE values per bit: (m, s, rate)."""
    n = max(2, round(rate / BAUD))
    x = np.asarray(audio, np.float32)
    x = x - _box(x, 4 * n)  # the demodulator's offset (carrier error)
    k = np.arange(x.size, dtype=np.float64)
    step = max(1, n // OVERSAMPLE)
    out = []
    for f in (MARK, SPACE):
        osc = np.exp(-1j * np.mod(2 * np.pi * f / rate * k, 2 * np.pi)).astype(np.complex64)
        out.append(np.abs(_box(x * osc, n))[::step].astype(np.float32))
    return out[0], out[1], rate / step


def bit_centres(d: np.ndarray, sps: float) -> np.ndarray:
    """The middle of each bit slot (in samples of d), from a PLL on d's zero crossings."""
    pos = d > 0
    idx = np.flatnonzero(pos[1:] != pos[:-1])
    if idx.size < 2:
        return np.zeros(0)
    a, b = d[idx], d[idx + 1]
    cross = (idx + a / (a - b)).tolist()
    t0 = sps
    period = sps
    lo, hi = sps * (1 - MAX_SPEED_ERROR), sps * (1 + MAX_SPEED_ERROR)
    edge = cross[0]
    edges, periods, counts = [], [], []
    for c in cross[1:]:
        k = int((c - edge) / period + 0.5)
        if k == 0:
            continue  # a glitch inside a bit
        edges.append(edge)
        periods.append(period)
        if k > MAX_RUN:  # no transition for too long: not data, start again here
            counts.append(MAX_RUN)
            edge, period = c, t0
            continue
        counts.append(k)
        err = c - (edge + k * period)
        edge += k * period + PLL_ALPHA * err
        period = min(max(period + PLL_BETA * err / k, lo), hi)
    if not counts:
        return np.zeros(0)
    n = np.asarray(counts)
    first = np.repeat(np.cumsum(n) - n, n)
    j = np.arange(first.size) - first
    return np.repeat(edges, n) + (j + 0.5) * np.repeat(periods, n)


def _slicer(m: np.ndarray, s: np.ndarray, gain: float, rate: float, t0: float) -> list[dict]:
    gs = gain * s
    d = (m - gs) / (m + gs + 1e-12)
    centres = bit_centres(d, rate / BAUD)
    if centres.size < MIN_FRAME * 8:
        return []
    v = np.interp(centres, np.arange(d.size), d)
    sym = v > 0
    bits = sym[1:] == sym[:-1]
    margin = np.minimum(np.abs(v[1:]), np.abs(v[:-1]))
    s_bits = (bits.astype(np.uint8) + 48).tobytes().decode()
    return hdlc_frames(s_bits, margin=margin, times=t0 + centres[1:] / rate)


def decode_audio(audio: np.ndarray, rate: float, t0: float = 0.0) -> list[dict]:
    """Every AX.25 frame in demodulated FM audio: [{time, src, dst, path,
    info, tnc2, ui, repaired}], oldest first, each frame once."""
    if np.asarray(audio).size < rate / BAUD * MIN_FRAME * 8:
        return []
    m, s, r = tone_levels(audio, rate)
    found = []
    for g in SPACE_GAINS:
        found += _slicer(m, s, g, r, t0)
    return _merge(found)


def _merge(found: list[dict]) -> list[dict]:
    found.sort(key=lambda f: (f["time"] or 0.0, f["repaired"]))
    out: list[dict] = []
    last: dict[bytes, dict] = {}
    for f in found:
        prev = last.get(f["frame"])
        if prev is not None and abs((f["time"] or 0) - (prev["time"] or 0)) < DEDUPE_S:
            if f["repaired"] < prev["repaired"]:
                prev["repaired"] = f["repaired"]
            continue
        row = ax25_decode(f["frame"])
        if row is None:
            continue
        row = {"time": round(f["time"] or 0.0, 3), **row, "repaired": f["repaired"]}
        row["frame"] = f["frame"]
        last[f["frame"]] = row
        out.append(row)
    for row in out:
        row.pop("frame", None)
    return out


def decode_iq(iq: np.ndarray, rate: float, offset: float = 0.0, t0: float = 0.0) -> list[dict]:
    """Frames in NBFM IQ (the channel `offset` Hz from the centre)."""
    step = max(1, round(rate / AUDIO_RATE))
    y = lowpass(mix(iq, rate, offset), rate, CHANNEL_BW)[::step]
    return decode_audio(fm_demod(y), rate / step, t0)


# -- files ----------------------------------------------------------------


def _wav_audio(path: str, limit_s: float):
    """(rate, generator of float32 audio pieces) of a PCM WAV, first channel."""
    with wave.open(path, "rb") as w:
        rate = float(w.getframerate())
        width, chans = w.getsampwidth(), w.getnchannels()
    if width not in (1, 2, 4):
        raise GadgetError(f"{path}: {8 * width}-bit WAV is not supported (8, 16 or 32-bit PCM)")
    dt = {1: np.uint8, 2: "<i2", 4: "<i4"}[width]
    limit = int(limit_s * rate)

    def pieces():
        done = 0
        with wave.open(path, "rb") as w:
            while done < limit:
                raw = w.readframes(min(1 << 18, limit - done))
                if not raw:
                    return
                a = np.frombuffer(raw, dt).astype(np.float32)[::chans]
                if width == 1:
                    a -= 128.0
                done += a.size
                yield a

    return rate, pieces()


def _sigmf_audio(path: str, offset: float, limit_s: float):
    """(audio rate, generator of FM-demodulated audio pieces) of a SigMF recording,
    read CHUNK_SAMPLES at a time with MARGIN either side for the filter."""
    from . import sigmf_io

    meta = sigmf_io.read_meta(path)
    rate = float(meta["sample_rate"])
    step = max(1, round(rate / AUDIO_RATE))
    chunk = max(step, CHUNK_SAMPLES - CHUNK_SAMPLES % step)
    margin = MARGIN - MARGIN % step + step
    limit = int(limit_s * rate)

    def pieces():
        start, prev = 0, None
        while start < limit:
            lo = max(0, start - margin)
            iq = sigmf_io.read_samples(path, lo, min(chunk, limit - start) + (start - lo) + margin)
            if iq.size <= start - lo:
                return
            y = lowpass(mix(iq, rate, offset, lo), rate, CHANNEL_BW)
            keep = y[start - lo : start - lo + min(chunk, limit - start)][::step]
            if keep.size == 0:
                return
            # The phase difference across the chunk edge comes from the last sample.
            z = keep if prev is None else np.concatenate(([prev], keep))
            a = fm_demod(z)
            yield a if prev is None else a[1:]
            prev = keep[-1]
            if iq.size < (start - lo) + min(chunk, limit - start):
                return
            start += chunk

    return rate / step, meta, pieces()


def decode_file(path, freq: float | None = None, max_seconds: float = MAX_SECONDS) -> dict:
    """Every frame in a recording: SigMF NBFM IQ, or a WAV of FM audio (a
    scanner, a sound card, Dire Wolf's input). Decoded in overlapping blocks."""
    path = str(path)
    frequency = None
    if path.lower().endswith(".wav"):
        if freq:
            raise GadgetError("--freq is for IQ recordings; a WAV is already audio")
        try:
            rate, pieces = _wav_audio(path, max_seconds)
        except (wave.Error, EOFError) as exc:
            raise GadgetError(f"{path}: not a PCM WAV file ({exc})") from exc
    else:
        from . import sigmf_io

        meta = sigmf_io.read_meta(path)
        r = float(meta["sample_rate"])
        offset = (freq - meta["frequency"]) if freq else 0.0
        if abs(offset) > r / 2 - CHANNEL_BW / 2:
            raise GadgetError(
                f"{freq / 1e6:.4f} MHz is outside this recording "
                f"({meta['frequency'] / 1e6:.4f} MHz +- {r / 2e6:.3f} MHz)"
            )
        frequency = float(freq or meta["frequency"])
        rate, _, pieces = _sigmf_audio(path, offset, max_seconds)
    block = int(BLOCK_S * rate)
    overlap = int(min(OVERLAP_S, BLOCK_S / 2) * rate)
    frames: list[dict] = []
    buf = np.zeros(0, np.float32)
    t_buf, total = 0.0, 0
    for piece in pieces:
        total += piece.size
        buf = np.concatenate((buf, piece))
        while buf.size >= block:
            frames += decode_audio(buf[:block], rate, t_buf)
            buf = buf[block - overlap :]
            t_buf += (block - overlap) / rate
    if buf.size:
        frames += decode_audio(buf, rate, t_buf)
    seconds = total / rate
    return {
        "frequency": frequency,
        "seconds": round(seconds, 3),
        "truncated": seconds >= max_seconds - 1 / rate,
        "frames": _dedupe(frames),
    }


def _dedupe(frames: list[dict]) -> list[dict]:
    """The same frame from two overlapping blocks once."""
    out: list[dict] = []
    seen: dict[str, float] = {}
    for f in sorted(frames, key=lambda f: (f["time"], f["repaired"])):
        key = f["tnc2"]
        if key in seen and f["time"] - seen[key] < DEDUPE_S:
            continue
        seen[key] = f["time"]
        out.append(f)
    return out


def escape(text: str) -> str:
    """Non-printable characters as <0xNN>, the way Dire Wolf prints them."""
    return "".join(c if " " <= c <= "~" else f"<0x{ord(c):02x}>" for c in text)
