"""Name a digital-voice mode from its frame sync pattern, without decoding.

Where the system identifier (trunk-id) tells the modulation family apart from
the waveform — bandwidth, levels, symbol rate, burst timing — this one goes one
step further and looks for each mode's *frame synchronisation word*: the short,
fixed symbol pattern every frame starts with. Finding it, and finding it recur,
names the mode and tells real signals of the same modulation apart: P25, NXDN,
dPMR, D-STAR, System Fusion (YSF) and M17 all sit in the 4FSK/C4FM family that
trunk-id lumps together, and DMR too.

It reads only the sync word — a fixed, public preamble, the same on every call
and carrying nothing private — never the voice or data that follow, so it works
the same on encrypted traffic and stores only a label, a confidence and the
match scores.

How: FM-demodulate the channel, narrow and decimate it to a few samples per
symbol, then slide each mode's known sync pattern over the demodulated stream
and measure the normalised correlation (both polarities, since FM can invert).
A strong peak that recurs is the frame sync; the mode with the best, most
repeated match wins. A mode whose sync is short enough to line up by chance (M17,
eight symbols) is held to its own frame length as well, so another mode's frame —
a TETRA time slot, say — is left unnamed rather than mistaken for it.

The sync words are public constants from the mode specifications, cross-checked
against op25 (frame_sync_magics.h) and DSDcc (dsd_sync.cpp); only the values are
used, as facts, not any code.
"""

from __future__ import annotations

import numpy as np

from ._common import cnoise, fft_filter, read_iq, rng
from .trunk_id import fm_demod

META = {
    "name": "sync-id",
    "title": "Digital-voice mode by its frame sync pattern",
    "hardware": "Any receiver; the VHF/UHF antennas; 48-96 kS/s around one channel",
    "input": "SigMF recording centred on one channel",
    "inventiveness": 4,
    "usefulness": 4,
    "difficulty": 3,
    "summary": "Name P25, NXDN, dPMR, D-STAR, YSF, M17 or DMR from the frame sync word, without decoding",
    "references": [
        (
            "op25 frame_sync_magics.h (sync constants)",
            "https://github.com/boatbod/op25/blob/master/op25/gr-op25_repeater/lib/frame_sync_magics.h",
        ),
        ("DSDcc dsd_sync.cpp (sync symbol patterns)", "https://github.com/f4exb/dsdcc"),
        (
            "M17 specification (sync bursts, dibit mapping)",
            "https://m17-protocol-specification.readthedocs.io/",
        ),
        ("Signal Identification Wiki", "https://www.sigidwiki.com/"),
    ],
}

# C4FM / 4FSK dibit -> symbol, most-significant bit first. Confirmed against the
# P25 frame sync (gophertrunk) and the M17 specification, and the resulting symbol
# signs match DSDcc's sync rows for P25, DMR, YSF, NXDN and dPMR exactly.
_MAP = {0b01: 3.0, 0b00: 1.0, 0b10: -1.0, 0b11: -3.0}


def _c4fm(hexval: str, nbits: int) -> np.ndarray:
    """A sync word, given as the spec's hex, as its sequence of 4FSK symbols."""
    v = int(hexval, 16)
    return np.array([_MAP[(v >> (2 * i)) & 0b11] for i in range(nbits // 2 - 1, -1, -1)])


def _signs(seq: str) -> np.ndarray:
    """A 2-level (GMSK) sync, written as + and -, as +-1 symbols."""
    return np.array([1.0 if c == "+" else -1.0 for c in seq])


# Each mode: the symbol rate(s) to try, the modulation family, and its sync words
# as symbol templates. D-STAR is GMSK (two levels); the rest are 4FSK/C4FM.
MODES: dict[str, dict] = {
    "P25 Phase 1": {"rates": (4800,), "syncs": [_c4fm("5575F5FF77FF", 48)]},
    "DMR": {
        "rates": (4800,),
        "syncs": [
            _c4fm("755FD7DF75F7", 48),  # base station, voice
            _c4fm("DFF57D75DF5D", 48),  # base station, data
            _c4fm("7F7D5DD57DFD", 48),  # mobile station, voice
            _c4fm("D5D7F77FD757", 48),  # mobile station, data
        ],
    },
    "NXDN": {"rates": (4800, 2400), "syncs": [_c4fm("CDF5D", 20)]},  # frame sync word (10 symbols)
    "dPMR": {
        "rates": (2400,),
        "syncs": [
            _c4fm("57FF5F75D577", 48),  # FS1
            _c4fm("FD55F5DF7FDD", 48),  # FS4
            _c4fm("5FF77D", 24),  # FS2 (12 symbols)
        ],
    },
    "YSF": {"rates": (4800,), "syncs": [_c4fm("D471C9634D", 40)]},
    "M17": {
        "rates": (4800,),
        "syncs": [
            _c4fm("55F7", 16),  # link setup
            _c4fm("FF5D", 16),  # stream
            _c4fm("75FF", 16),  # packet
            _c4fm("DF55", 16),  # BERT
        ],
    },
    # D-STAR GMSK voice/data frame sync, as symbol signs (DSDcc dsd_sync.cpp row 14).
    "D-STAR": {
        "rates": (4800,),
        "level": "GMSK",
        "syncs": [_signs("-+-+-+-+-+--+-+++--+-+++")],
    },
}

TARGET_RATE = 48000.0  # decimate a wideband recording down to about this before correlating
MAX_PERIOD_SYMBOLS = 400  # the longest frame period to look for a sync to recur over
REF_SYNC_SYMBOLS = 24.0  # a sync of this length scores at full weight; shorter ones less
MIN_SCORE = 0.33  # below this best score, no mode is called
MARGIN = 1.6  # the best must beat the next by this much to be called with confidence

# Frame length in symbols for modes whose sync is short enough to match some other
# signal by chance (M17's is only eight). Such a mode is scored on how well its sync
# recurs at ITS OWN frame, and called only when it does: a 14 ms TETRA slot, whose
# eight sync symbols happen to line up, recurs at 68 symbols, not M17's 192, so it
# is left unnamed rather than called M17. A longer, more distinctive sync (the rest)
# needs no such guard. M17's stream frame is 40 ms = 192 symbols at 4800 baud.
FRAME_SYMBOLS = {"M17": 192}
FRAME_FIT = 0.85  # a guarded mode must recur at its own frame nearly as well as at any period


def _prepare(iq: np.ndarray, rate: float) -> tuple[np.ndarray, float]:
    """Narrow to one channel, decimate to a few samples per symbol, FM-demodulate."""
    if rate > TARGET_RATE * 1.5:
        edge = 0.45 * TARGET_RATE
        iq = fft_filter(iq, rate, -edge, edge)
        step = round(rate / TARGET_RATE)
        iq, rate = iq[::step], rate / step
    f = fm_demod(iq, rate)
    return f - np.mean(f), rate


def _sliding_corr(f: np.ndarray, template: np.ndarray) -> np.ndarray:
    """Pearson correlation of the template against every window of f (both polarities folded in)."""
    t = template - template.mean()
    norm = np.linalg.norm(t)
    if norm == 0 or len(f) < len(template):
        return np.zeros(0)
    t = t / norm
    length = len(t)
    numerator = np.correlate(f, t, mode="valid")
    csum = np.concatenate(([0.0], np.cumsum(f)))
    csq = np.concatenate(([0.0], np.cumsum(f * f)))
    win_sum = csum[length:] - csum[:-length]
    win_sq = csq[length:] - csq[:-length]
    var = win_sq - win_sum * win_sum / length
    denom = np.sqrt(np.maximum(var, 1e-9))
    return np.abs(numerator / denom)


def _comb_score(corr: np.ndarray, period: int, window: int) -> float:
    """How well the match recurs along a grid of the given period.

    The grid is anchored at the strongest peak, not at sample 0, so it does not
    matter where in the frame the recording happens to begin (a real one never
    starts exactly on a sync). Each grid point takes the best match within a small
    window, so a rounded period or a slow clock drift between sender and receiver
    still lands on the sync.

    The 40th percentile of the grid, not the mean: a real sync lands on almost every
    frame, so its lower percentile stays high, while a chance match lands only at its
    one anchor peak and collapses, which keeps a short frame of random symbols from
    scoring as if it recurred.
    """
    n = len(corr)
    period = max(1, period)
    window = max(1, window)
    anchor = int(np.argmax(corr))
    positions = list(range(anchor, n, period)) + list(range(anchor - period, -1, -period))
    if len(positions) < 2:
        return 0.0
    vals = [corr[max(0, p - window) : min(n, p + window + 1)].max() for p in positions]
    return float(np.percentile(vals, 40))


def _recurrence(corr: np.ndarray, min_lag: int, max_lag: int, window: int) -> tuple[float, int]:
    """Find the period at which the match recurs, and the match along that grid.

    A real frame sync correlates strongly AND repeats every frame; a chance match
    of a short pattern correlates strongly in one place but does not repeat. The
    period is found from the autocorrelation of the match signal, so it need not be
    known in advance.
    """
    n = len(corr)
    max_lag = min(max_lag, n - 1)
    if max_lag <= min_lag:
        return 0.0, 0
    c = np.clip(corr - corr.mean(), 0, None)
    spectrum = np.fft.rfft(c, 2 * n)
    auto = np.fft.irfft(spectrum * np.conj(spectrum))[: max_lag + 1]
    period = int(np.argmax(auto[min_lag : max_lag + 1])) + min_lag
    return _comb_score(corr, period, window), period


def _score_template(
    f: np.ndarray, sync: np.ndarray, sps: float, frame_symbols: int | None = None
) -> tuple[float, int]:
    """One sync word's raw match quality (peak match, weighted by how well it recurs)
    and its frame period in symbols. The raw quality says how good the match itself is,
    regardless of the word's length.

    For a guarded mode (``frame_symbols`` given), recurrence is measured at that known
    frame, not at whatever period fits best: the mode is scored on how well its sync
    repeats at its own frame length, and ruled out (score 0) when a stronger recurrence
    sits at some other period, so another mode's frame does not borrow its name.
    """
    step = max(1, round(sps))
    wave = np.repeat(sync, step)
    corr = _sliding_corr(f, wave)
    if corr.size == 0:
        return 0.0, 0
    comb_free, period = _recurrence(corr, int(len(wave) * 1.2), int(MAX_PERIOD_SYMBOLS * sps), step)
    if frame_symbols is not None:
        comb_frame = _comb_score(corr, round(frame_symbols * sps), step)
        if comb_frame < FRAME_FIT * comb_free:
            return 0.0, frame_symbols  # recurs better at a foreign period: not this mode
        return float(corr.max()) * comb_frame, frame_symbols
    return float(corr.max()) * comb_free, round(period / sps)


def classify(iq: np.ndarray, rate: float) -> dict:
    """Name the mode on a channel from its frame sync, or say none was found.

    Each mode keeps two numbers: the raw match quality of its best sync word, and a
    ranking score that multiplies that quality by the square root of the word's length.
    The ranking score lets a long, distinctive word win a near-tie against a short one
    that matched by chance; the raw quality is what the floor and the demo report, so a
    short word (M17) is not punished when it really is the signal present.
    """
    f, used = _prepare(iq, rate)
    scores: dict[str, dict] = {}
    for mode, spec in MODES.items():
        best_rank, best_raw, period, at_rate = 0.0, 0.0, 0, None
        for symrate in spec["rates"]:
            sps = used / symrate
            if sps < 2:
                continue
            for sync in spec["syncs"]:
                raw, p = _score_template(f, sync, sps, FRAME_SYMBOLS.get(mode))
                rank = raw * np.sqrt(len(sync) / REF_SYNC_SYMBOLS)
                if rank > best_rank:
                    best_rank, best_raw, period, at_rate = rank, raw, p, symrate
        scores[mode] = {
            "score": round(best_raw, 3),
            "rank": round(best_rank, 3),
            "frame_symbols": period,
            "symbol_rate": at_rate,
        }
    ranked = sorted(scores, key=lambda m: scores[m]["rank"], reverse=True)
    best_mode = ranked[0]
    top_raw = scores[best_mode]["score"]
    top_rank = scores[best_mode]["rank"]
    second_rank = scores[ranked[1]]["rank"] if len(ranked) > 1 else 0.0
    if top_raw < MIN_SCORE or top_rank < MARGIN * max(second_rank, 1e-9):
        return {"system": None, "confidence": "none", "scores": scores}
    confidence = "high" if top_raw >= 0.5 and top_rank >= 2 * second_rank else "medium"
    return {
        "system": best_mode,
        "confidence": confidence,
        "symbol_rate": scores[best_mode]["symbol_rate"],
        "frame_symbols": scores[best_mode]["frame_symbols"],
        "scores": scores,
    }


# -- synthesis, for the demo and the tests --------------------------------------------------

_RATE = 96000.0


def simulate(
    mode: str, seed: int = 1, seconds: float = 0.4, snr_db: float = 18.0, rate=_RATE, period=None
):
    """A recording of one mode: its sync word every so often, random symbols between.

    ``period`` overrides the symbols between syncs; its default is the mode's real
    frame length where known (M17), else a plain spacing. Passing a frame length that
    is not the mode's own makes a signal that should NOT be named it — the test that a
    foreign frame (a TETRA slot under M17's sync) is left unnamed uses that.
    """
    r = rng(seed)
    spec = MODES[mode]
    symrate = spec["rates"][0]
    sps = int(rate / symrate)
    sync = spec["syncs"][0]
    if period is None:
        period = FRAME_SYMBOLS.get(mode, len(sync) + 110)  # symbols from one sync to the next
    nsym = int(seconds * symrate)
    levels = [-1.0, 1.0] if spec.get("level") == "GMSK" else [-3.0, -1.0, 1.0, 3.0]
    syms = r.choice(levels, nsym).astype(float)
    # Start the first sync at a random place in the frame: a real recording never
    # begins exactly on a sync word, so the labeller must not rely on it.
    offset = int(r.integers(0, period))
    for start in range(offset, nsym - len(sync), period):
        syms[start : start + len(sync)] = sync
    dev = np.repeat(syms, sps)
    n = len(dev)
    if spec.get("level") == "GMSK":  # gaussian-shaped two-level FM
        g = np.exp(-0.5 * (np.arange(-2 * sps, 2 * sps + 1) / (0.4 * sps)) ** 2)
        inner = np.convolve(dev * 700.0, g / g.sum(), "same")
    else:
        k = max(1, sps // 3)
        inner = np.convolve(dev * 600.0, np.ones(k) / k, "same")
    x = np.exp(2j * np.pi * np.cumsum(inner) / rate)
    power = np.mean(np.abs(x) ** 2)
    return x + cnoise(r, n, power * 10 ** (-snr_db / 10) * 0.25), rate


def demo(seed: int = 1) -> dict:
    """Make up each mode and check the sync labeller names it, with none confused."""
    out = {}
    for mode in MODES:
        iq, rate = simulate(mode, seed)
        got = classify(iq, rate)
        out[mode] = {"system": got["system"], "ok": got["system"] == mode}
    return {"signals": out, "ok": all(v["ok"] for v in out.values())}


def run(path: str, opts: dict) -> dict:
    iq, rate, freq = read_iq(path, int(float(opts.get("samples", 2e6))))
    if len(iq) < rate * 0.05:
        raise ValueError(f"only {len(iq) / rate * 1000:.1f} ms recorded: give it a second or more")
    return {"frequency_hz": freq, **classify(iq, rate)}
