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

Narrow the channel and decimate it to a few samples per symbol. On recordings
with long quiet gaps, score up to four active intervals independently. If
strong matches disagree, leave the recording unnamed. For each interval,
FM-demodulate and slide each mode's known sync pattern over the resulting stream
and measure the normalised correlation (both polarities, since FM can invert).
A strong peak that recurs is the frame sync; the mode with the best, most
repeated match wins. Each mode is looked for at the distances its specification puts
between two sync words, from 144 symbols (DMR data) to 2016 (D-STAR). A sync short enough
to line up by chance counts only there, so another system's frame (a TETRA time slot,
say) is left unnamed.

The sync words are public constants from the mode specifications, cross-checked
against op25 (frame_sync_magics.h) and DSDcc (dsd_sync.cpp); only the values are
used, as facts, not any code.
"""

from __future__ import annotations

import numpy as np

from ._common import cnoise, fft_filter, read_iq, rng
from .trunk_id import _segments, fm_demod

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
CHANNEL_HZ = 10e3  # kept on each side: noise beside the channel drowns a weak sync
MAX_PERIOD_SYMBOLS = 400  # up to here a sync may also recur at a distance not in FRAMES
REF_SYNC_SYMBOLS = 24.0  # a sync of this length scores at full weight; shorter ones less
MIN_SCORE = 0.33  # below this best score, no mode is called
MARGIN = 1.6  # the best must beat the next by this much to be called with confidence

# Symbols from one sync word to the next in each mode, the usual distance first.
FRAMES: dict[str, tuple[int, ...]] = {
    "P25 Phase 1": (864, 360),  # voice, 180 ms; control channel with three blocks, 75 ms
    "DMR": (1728, 288, 144),  # voice of one slot, 360 ms; data in one slot or in both
    "NXDN": (192,),  # 40 ms at 4800 symbols/s, 80 ms at 2400
    "dPMR": (384,),  # FS2 stands in every other frame of 80 ms
    "YSF": (480,),  # 100 ms
    "M17": (192,),  # 40 ms
    "D-STAR": (2016,),  # every 21st frame of 20 ms
}
SHORT_SYNC = 12  # a sync of up to this many symbols counts at the distances of FRAMES only
FRAME_FIT = 0.85  # and there it must recur nearly as well as at any other distance
MIN_FRAMES = 3  # so many sync words must fit into the recording
MIN_RECUR = 0.5  # a sync that recurs worse than this is chance, and no rival for the best one
SHORT_RECUR = 0.7  # the same for a short sync, which random symbols resemble more often
ANCHORS = 6  # the strongest matches tried as the start of the grid

MAX_SAMPLES = 4_000_000
MAX_WINDOWS = 4
WINDOW_SECONDS = 3.0
BLOCK_SECONDS = 0.02


def _prepare(iq: np.ndarray, rate: float) -> tuple[np.ndarray, float]:
    """Narrow to one channel and keep the envelope until pauses have been found."""
    if rate > 2 * CHANNEL_HZ:
        iq = fft_filter(iq, rate, -CHANNEL_HZ, CHANNEL_HZ)
    step = max(1, round(rate / TARGET_RATE))
    return iq[::step], rate / step


def _active_windows(iq: np.ndarray, rate: float) -> list[tuple[int, int]]:
    """Contiguous periods of activity. Never join frame grids across quiet gaps."""
    block = max(1, round(rate * BLOCK_SECONDS))
    n = len(iq) // block
    if n < 50:
        return []
    power = (np.abs(iq[: n * block]).reshape(n, block) ** 2).mean(axis=1)
    floor, busy = np.percentile(power, [10, 98])
    if busy <= 4 * floor:
        return []
    active = power > max(4 * floor, 0.01 * busy)
    # Bridge pauses between time slots, but require a genuine long break
    # before switching away from the normal whole-recording classifier.
    gaps = _segments(~active, 1)
    if not any(end - start >= 20 for start, end in gaps):
        return []
    for start, end in gaps:
        if end - start <= 4 and start and end < n:
            active[start:end] = True
    runs = sorted(_segments(active, 25), key=lambda pair: pair[0] - pair[1])
    limit = round(rate * WINDOW_SECONDS)
    return [(int(a * block), int(min(b * block, a * block + limit))) for a, b in runs[:MAX_WINDOWS]]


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


def _anchors(corr: np.ndarray, apart: int) -> list[int]:
    """Where the strongest matches are, at least `apart` samples from each other."""
    left = corr.copy()
    found = []
    for _ in range(ANCHORS):
        at = int(np.argmax(left))
        if left[at] <= 0:
            break
        found.append(at)
        left[max(0, at - apart) : at + apart + 1] = 0
    return found


def _comb_score(corr: np.ndarray, period: float, window: int) -> float:
    """How well the match recurs every `period` samples.

    The grid starts at a strong peak, not at sample 0, so it does not matter where in
    the frame the recording begins. Several peaks are tried, because the strongest may
    stand beside the grid: a DMR call has its header and its end between the syncs of
    the voice.
    """
    return max((_walk(corr, at, period, window) for at in _anchors(corr, 8 * window)), default=0.0)


def _walk(corr: np.ndarray, anchor: int, period: float, window: int) -> float:
    """How well the match recurs every `period` samples from `anchor` on, both ways.

    Each step takes the best match within a small window and goes on from there, so a
    rounded period or a clock that runs a little fast or slow never leads away from the
    sync.

    The 40th percentile of the matches, not the mean: a real sync lands on almost every
    frame, so its lower percentile stays high, while a chance match lands only at its
    one anchor peak and collapses, which keeps a short frame of random symbols from
    scoring as if it recurred.
    """
    n = len(corr)
    period = max(1.0, period)
    window = max(1, window)
    vals = [corr[anchor]]
    for step in (period, -period):
        at = anchor + step
        while 0 <= round(at) < n:
            low = max(0, round(at) - window)
            near = corr[low : round(at) + window + 1]
            best = int(np.argmax(near))
            vals.append(near[best])
            at = low + best + step
    return float(np.percentile(vals, 40)) if len(vals) >= MIN_FRAMES else 0.0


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
    c = corr - corr.mean()
    # A power of two is several times faster, and max_lag zeros keep the end off the start.
    spectrum = np.fft.rfft(c, 1 << (n + max_lag).bit_length())
    auto = np.fft.irfft(spectrum * np.conj(spectrum))[: max_lag + 1]
    period = int(np.argmax(auto[min_lag : max_lag + 1])) + min_lag
    return _comb_score(corr, period, window), period


def _score_template(
    f: np.ndarray, sync: np.ndarray, sps: float, frames: tuple[int, ...]
) -> tuple[float, int]:
    """One sync word's raw match quality (peak match, weighted by how well it recurs)
    and its frame period in symbols. The raw quality says how good the match itself is,
    regardless of the word's length.

    How well it recurs is measured at the distances in `frames`. A long word may recur at
    any other distance too, as the parts of a data call do. A short one may not: where it
    recurs better at a foreign distance, another system's frame would borrow the name.
    """
    step = max(1, round(sps))
    # Not np.repeat: with 7.5 samples to a symbol the pattern would end 1.6 symbols too late.
    wave = sync[(np.arange(round(len(sync) * sps)) / sps).astype(int)]
    corr = _sliding_corr(f, wave)
    if corr.size == 0:
        return 0.0, 0
    comb, period = max((_comb_score(corr, p * sps, step), p) for p in frames)
    free, lag = _recurrence(corr, int(len(wave) * 1.2), int(MAX_PERIOD_SYMBOLS * sps), step)
    if len(sync) <= SHORT_SYNC:
        if comb < max(SHORT_RECUR, FRAME_FIT * free):
            return 0.0, period
    elif free > comb:
        comb, period = free, round(lag / sps)
    return (float(corr.max()) * comb if comb >= MIN_RECUR else 0.0), period


def _classify_window(iq: np.ndarray, used: float) -> dict:
    """Name the mode in one uninterrupted interval, or say none was found.

    Each mode keeps two numbers: the raw match quality of its best sync word, and a
    ranking score that multiplies that quality by the square root of the word's length.
    The ranking score lets a long, distinctive word win a near-tie against a short one
    that matched by chance; the raw quality is what the floor and the demo report, so a
    short word (M17) is not punished when it really is the signal present.
    """
    f = fm_demod(iq, used)
    f -= np.mean(f)
    scores: dict[str, dict] = {}
    for mode, spec in MODES.items():
        best_rank, best_raw, period, at_rate = 0.0, 0.0, 0, None
        for symrate in spec["rates"]:
            sps = used / symrate
            if sps < 2:
                continue
            for sync in spec["syncs"]:
                raw, p = _score_template(f, sync, sps, FRAMES[mode])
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
    # A short word cannot lead by much in rank even where it fits perfectly, and parts of its
    # frames line up at the longer distance of another mode (nine M17 frames are one of DMR).
    # So it is enough to lead clearly in rank or in the quality of the match.
    lead = max(
        scores[best_mode][key] / max(1e-9, *(scores[m][key] for m in ranked[1:]))
        for key in ("rank", "score")
    )
    if top_raw < MIN_SCORE or lead < MARGIN:
        return {"system": None, "confidence": "none", "scores": scores}
    confidence = "high" if top_raw >= 0.5 and lead >= 2 else "medium"
    return {
        "system": best_mode,
        "confidence": confidence,
        "symbol_rate": scores[best_mode]["symbol_rate"],
        "frame_symbols": scores[best_mode]["frame_symbols"],
        "scores": scores,
    }


def classify(iq: np.ndarray, rate: float) -> dict:
    """Name one mode, leaving conflicting or weak intermittent traffic unnamed."""
    if len(iq) > MAX_SAMPLES:
        raise ValueError(f"sync-id takes up to {MAX_SAMPLES} samples")
    channel, used = _prepare(iq, rate)
    windows = _active_windows(channel, used)
    if not windows:
        return _classify_window(channel, used)
    # Trying several intervals gives chance matches more opportunities. Require
    # high confidence and a published frame period for an intermittent signal.
    results = [_classify_window(channel[a:b], used) for a, b in windows]
    matches = [
        row
        for row in results
        if row["confidence"] == "high" and row["frame_symbols"] in FRAMES[row["system"]]
    ]
    if len({row["system"] for row in matches}) != 1:
        reason = "conflicting modes" if matches else "no clear recurring sync"
        return {
            "system": None,
            "confidence": "none",
            "scores": results[0]["scores"],
            "active_windows": len(windows),
            "reason": reason,
        }
    winner = max(matches, key=lambda row: row["scores"][row["system"]]["rank"])
    return {**winner, "active_windows": len(windows), "matching_windows": len(matches)}


# -- synthesis, for the demo and the tests --------------------------------------------------

_RATE = 96000.0


def simulate(
    mode: str, seed: int = 1, seconds: float = 2.0, snr_db: float = 18.0, rate=_RATE, period=None
):
    """A recording of one mode: its sync word every so often, random symbols between.

    ``period`` is the distance between two sync words in symbols. Without it the mode's own
    from FRAMES is taken; another one makes a signal that a short sync must not be named by.
    """
    r = rng(seed)
    spec = MODES[mode]
    symrate = spec["rates"][0]
    sps = int(rate / symrate)
    sync = spec["syncs"][0]
    if period is None:
        period = FRAMES[mode][0]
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
    count = float(opts.get("samples", 2e6))
    if not 1 <= count <= MAX_SAMPLES:
        raise ValueError(f"sync-id takes 1 to {MAX_SAMPLES} samples")
    iq, rate, freq = read_iq(path, int(count))
    if len(iq) < rate * 0.05:
        raise ValueError(f"only {len(iq) / rate * 1000:.1f} ms recorded: give it a second or more")
    return {"frequency_hz": freq, **classify(iq, rate)}
