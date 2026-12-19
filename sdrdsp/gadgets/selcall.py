"""5-tone selective calling: ZVEI, CCIR, EEA, EIA sequences, made and read.

Fire brigades, taxis, utilities and some amateur repeaters call a radio with
a short sequence of audio tones (usually five), one tone per digit, no
gaps; a digit sent twice in a row is sent as the repeat tone "E" instead
(12245 goes out as 12E45). The standards differ in their tone tables and
tone length. multimon-ng reads them live (the Pagers panel); this reads
them in a recording and makes test calls, numpy only.

Reading: the audio is cut into overlapping windows (about half a tone
long), each window's energy at the 16 tones of each standard is measured
(at the nominal frequency and 1.5 % either side, for radios whose
oscillator is off) and a window counts when one tone holds most of its
energy. Runs of the same tone are digits; digits closer together than a
tone length form a call. When two standards read the same call, the one
whose tone length fits best wins.
"""

from __future__ import annotations

import itertools

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .common import GadgetError, check_channel, fm_audio, lowpass, wav_audio

# Index = digit 0..9 then A..F; E (index 14) is the repeat tone.
TABLES = {
    "ZVEI1": (2400, 1060, 1160, 1270, 1400, 1530, 1670, 1830,
              2000, 2200, 2800, 810, 970, 885, 2600, 680),
    "ZVEI2": (2400, 1060, 1160, 1270, 1400, 1530, 1670, 1830,
              2000, 2200, 885, 825, 740, 680, 970, 2600),
    "ZVEI3": (2400, 1060, 1160, 1270, 1400, 1530, 1670, 1830,
              2000, 2200, 885, 810, 2800, 680, 970, 2600),
    "PZVEI": (2400, 1060, 1160, 1270, 1400, 1530, 1670, 1830,
              2000, 2200, 970, 810, 2800, 885, 2400, 680),
    "DZVEI": (2200, 970, 1060, 1160, 1270, 1400, 1530, 1670,
              1830, 2000, 825, 740, 2600, 885, 2400, 680),
    "CCIR": (1981, 1124, 1197, 1275, 1358, 1446, 1540, 1640,
             1747, 1860, 2400, 930, 2247, 991, 2110, 1055),
    "EEA": (1981, 1124, 1197, 1275, 1358, 1446, 1540, 1640,
            1747, 1860, 1055, 930, 2400, 991, 2110, 2247),
    "EIA": (600, 741, 882, 1023, 1164, 1305, 1446, 1587,
            1728, 1869, 2151, 2433, 2010, 2292, 459, 1091),
}  # fmt: skip
TONE_MS = {"ZVEI1": 70, "ZVEI2": 70, "ZVEI3": 70, "PZVEI": 70, "DZVEI": 70,
           "CCIR": 100, "EEA": 40, "EIA": 33}  # fmt: skip
STANDARDS = tuple(TABLES)  # also the order of preference on a tie
# Digits 0-9 sound the same in these: a call without letters is named after the first.
FAMILY_NAME = {"ZVEI2": "ZVEI1", "ZVEI3": "ZVEI1", "PZVEI": "ZVEI1"}
DIGITS = "0123456789ABCDEF"
REPEAT = "E"
MIN_TONES, MAX_TONES = 3, 16
MAX_TONE_FACTOR = 3.0  # a tone longer than this many tone lengths is not a digit
DOMINANCE = 0.15  # share of a window's (0..3.2 kHz) energy the tone must hold,
SECOND = 0.5  # the next strongest tone at most this much of it,
ABOVE_FLOOR = 20.0  # and the tone this many times the median of the 16
FREQ_SCALES = (0.985, 1.0, 1.015)
WINDOW_FRACTION = 0.5  # window length, in tone lengths
HOP_S = 0.005
ANALYSIS_RATE = 8000.0
AUDIO_RATE = 22050  # what the encoder writes (multimon-ng's rate)
CHANNEL_BW = 12e3
AMPLITUDE = 0.5
BLOCK_S = 60.0
OVERLAP_S = 2.0  # longer than the longest call (16 x 100 ms) and two edges
EDGE_S = 0.15  # a call this close to a block edge may be cut: the next block has it
MAX_SECONDS = 3600.0
DEDUPE_S = 0.3  # the same call read in two overlapping blocks starts within this


def tones_for(digits: str) -> str:
    """The tones sent for a call: a digit equal to the one before becomes E."""
    digits = digits.upper()
    bad = [c for c in digits if c not in DIGITS]
    if bad or not digits:
        raise GadgetError(f"a call is 1..{MAX_TONES} of 0-9 and A-F, not {digits!r}")
    if len(digits) > MAX_TONES:
        raise GadgetError(f"a call is at most {MAX_TONES} tones")
    out = ""
    for c in digits:
        out += REPEAT if out and c == out[-1] and c != REPEAT else c
    return out


def address(tones: str) -> str:
    """The number a call stands for: each E repeats the digit before it."""
    out = ""
    for c in tones:
        out += out[-1] if c == REPEAT and out else c
    return out


def encode(
    digits: str,
    standard: str = "ZVEI1",
    rate: float = AUDIO_RATE,
    tone_ms: float | None = None,
    freq_scale: float = 1.0,
) -> np.ndarray:
    """Audio (float32, phase-continuous) of one call."""
    table = _table(standard)
    tones = tones_for(digits)
    n = round((tone_ms or TONE_MS[standard]) / 1000 * rate)
    freq = np.repeat([table[DIGITS.index(c)] * freq_scale for c in tones], n)
    phase = 2 * np.pi * np.cumsum(freq) / rate
    return (AMPLITUDE * np.sin(phase)).astype(np.float32)


def _table(standard: str) -> tuple[int, ...]:
    if standard not in TABLES:
        raise GadgetError(f"standard: one of {', '.join(STANDARDS)}, not {standard!r}")
    return TABLES[standard]


def _decimate(audio: np.ndarray, rate: float) -> tuple[np.ndarray, float]:
    step = max(1, int(rate // ANALYSIS_RATE))
    x = np.asarray(audio, np.float32)
    if step == 1:
        return x, rate
    y = lowpass(x.astype(np.complex64), rate, 2 * 3200.0).real
    return y[::step].astype(np.float32), rate / step


def _segments(x: np.ndarray, rate: float, standard: str) -> list[tuple[float, float, int, float]]:
    """(first, last window centre in s, tone index, mean dominance) of each steady tone."""
    tone_s = TONE_MS[standard] / 1000
    n = max(16, int(WINDOW_FRACTION * tone_s * rate))
    hop = max(1, int(HOP_S * rate))
    if x.size < n + hop:
        return []
    w = np.hanning(n).astype(np.float32)
    frames = sliding_window_view(x, n)[::hop] * w
    k = np.arange(n) / rate
    table = _table(standard)
    # PZVEI lists 2400 Hz twice (0 and E): measure each frequency once, read it as
    # its first digit, so the next strongest tone is always another frequency.
    freqs = np.asarray(sorted(set(table), key=table.index), float)
    digit = [table.index(int(f)) for f in freqs]
    basis = np.exp(-2j * np.pi * np.outer(k, np.outer(freqs, FREQ_SCALES).ravel()))
    e = np.abs(frames @ basis.astype(np.complex64)) ** 2
    e = e.reshape(len(frames), len(freqs), len(FREQ_SCALES)).max(axis=2)
    total = np.einsum("ij,ij->i", frames, frames) * (n / 3) + 1e-20
    order = np.argsort(e, axis=1)
    best, second = order[:, -1], order[:, -2]
    rows = np.arange(len(frames))
    dom = e[rows, best] / total
    floor = np.median(e, axis=1) + 1e-20  # the other tones: noise in a tone-wide band
    ok = (
        (dom >= DOMINANCE)
        & (e[rows, second] <= SECOND * e[rows, best])
        & (e[rows, best] >= ABOVE_FLOOR * floor)
    )
    segs: list[list] = []
    half = n / 2 / rate
    for i in np.flatnonzero(ok).tolist():
        t = i * hop / rate + half
        if (
            segs
            and segs[-1][2] == best[i]
            and t - segs[-1][1] <= max(2.5 * hop / rate, 0.4 * tone_s)
        ):
            segs[-1][1] = t
            segs[-1][3].append(dom[i])
        else:
            segs.append([t, t, int(best[i]), [dom[i]]])
    for seg in segs:
        seg[2] = digit[seg[2]]
    return [(a, b, tone, float(np.mean(d))) for a, b, tone, d in segs if b > a]


def _calls(segs: list, standard: str, t0: float) -> list[dict]:
    """Segments a tone length apart (no gaps between tones) as calls, with a
    score: mean dominance, less the tone-length misfit and 0.1 per letter."""
    tone_s = TONE_MS[standard] / 1000
    groups: list[list] = []
    for s in segs:
        if groups and (s[0] + s[1]) / 2 - sum(groups[-1][-1][:2]) / 2 <= 1.6 * tone_s:
            groups[-1].append(s)
        else:
            groups.append([s])
    out = []
    for g in groups:
        if not MIN_TONES <= len(g) <= MAX_TONES:
            continue
        if max(b - a for a, b, _, _ in g) > MAX_TONE_FACTOR * tone_s:
            continue
        tones = "".join(DIGITS[t] for _, _, t, _ in g)
        if tones[0] == REPEAT or any(a == b for a, b in itertools.pairwise(tones)):
            continue  # E repeats the digit before it; a digit twice in a row is sent as E
        centres = [(a + b) / 2 for a, b, _, _ in g]
        measured = float(np.median(np.diff(centres)))  # tones follow without gaps
        misfit = abs(measured - tone_s) / tone_s
        letters = sum(c not in DIGITS[:10] + REPEAT for c in tones)
        out.append(
            {
                "time": round(t0 + centres[0] - measured / 2, 3),
                "end": t0 + centres[-1] + measured / 2,
                "protocol": standard,
                "tones": tones,
                "address": address(tones),
                "tone_ms": round(measured * 1000),
                # More tones read beats fewer when the fit is the same.
                "score": float(np.mean([d for *_, d in g]))
                - misfit
                - 0.1 * letters
                + 0.02 * len(g),
            }
        )
    return out


def decode_audio(audio: np.ndarray, rate: float, standards=None, t0: float = 0.0) -> list[dict]:
    """Every call in FM audio: [{time, protocol, tones, address, tone_ms}]."""
    standards = list(standards or STANDARDS)
    for s in standards:
        _table(s)
    x, r = _decimate(audio, rate)
    found = []
    for s in standards:
        found += _calls(_segments(x, r, s), s, t0)
    return _best(found, standards)


def _best(found: list[dict], standards: list[str]) -> list[dict]:
    """Where standards read the same stretch, the best fit; family names for plain digits."""
    rank = {s: i for i, s in enumerate(standards)}
    found.sort(key=lambda c: (-round(c["score"], 2), rank[c["protocol"]]))
    kept: list[dict] = []
    for c in found:
        if any(c["time"] < k["end"] and k["time"] < c["end"] for k in kept):
            continue
        kept.append(c)
    for c in kept:
        name = FAMILY_NAME.get(c["protocol"])
        if name and name in standards and all(t in DIGITS[:10] + REPEAT for t in c["tones"]):
            c["protocol"] = name
        c.pop("score")
        c.pop("end")
    return sorted(kept, key=lambda c: c["time"])


def decode_file(
    path, freq: float | None = None, standards=None, max_seconds: float = MAX_SECONDS
) -> dict:
    """Every call in a recording: SigMF NBFM IQ, or a WAV of FM audio."""
    path = str(path)
    frequency = None
    if path.lower().endswith(".wav"):
        if freq:
            raise GadgetError("--freq is for IQ recordings; a WAV is already audio")
        rate, pieces = wav_audio(path, max_seconds)
    else:
        offset, frequency = check_channel(path, freq, CHANNEL_BW)
        rate, pieces = fm_audio(path, offset, max_seconds, CHANNEL_BW, AUDIO_RATE)
    block = int(BLOCK_S * rate)
    overlap = int(min(OVERLAP_S, BLOCK_S / 2) * rate)
    calls: list[dict] = []
    buf = np.zeros(0, np.float32)
    t_buf, total = 0.0, 0

    def whole(found: list[dict], start: float, end: float | None) -> list[dict]:
        # A call cut by a block edge comes again whole in the next block.
        keep = []
        for c in found:
            c_end = c["time"] + len(c["tones"]) * c["tone_ms"] / 1000
            if start > 0 and c["time"] < start + EDGE_S:
                continue
            if end is not None and c_end > end - EDGE_S:
                continue
            keep.append(c)
        return keep

    for piece in pieces:
        total += piece.size
        buf = np.concatenate((buf, piece))
        while buf.size >= block:
            found = decode_audio(buf[:block], rate, standards, t_buf)
            calls += whole(found, t_buf, t_buf + block / rate)
            buf = buf[block - overlap :]
            t_buf += (block - overlap) / rate
    if buf.size:
        calls += whole(decode_audio(buf, rate, standards, t_buf), t_buf, None)
    out: list[dict] = []
    for c in sorted(calls, key=lambda c: c["time"]):
        if out and c["time"] - out[-1]["time"] < DEDUPE_S:  # the same call from two blocks
            if len(c["tones"]) > len(out[-1]["tones"]):
                out[-1] = c
            continue
        out.append(c)
    seconds = total / rate
    return {
        "frequency": frequency,
        "seconds": round(seconds, 3),
        "truncated": seconds >= max_seconds - 1 / rate,
        "calls": out,
    }
