"""Band music: listen to a radio band as a melody.

Each slice of the band becomes a note of a pentatonic scale (so whatever
plays, it never sounds wrong): the busier the slice, the louder its note.
Every sweep (or a quarter second of IQ) is one beat. A steady carrier
holds a long note, WiFi bursts play staccato, a frequency hopper runs up
and down the scale and a quiet band is a rest. The result is a WAV file,
plus which slice "plays lead" and a guess of the band's genre: ambient
drone, jazz, techno or John Cage's 4'33".

Input is a hackrf_sweep CSV (HackRF, any span up to 6 GHz) or a SigMF
recording (Airspy R2 or HackRF, a 2.5 MHz slice such as the FM band or
the 2 m band). Receive only.
"""

from __future__ import annotations

import itertools
import wave
from pathlib import Path

import numpy as np

from ._common import read_iq, rng

META = {
    "name": "band-music",
    "title": "Band music: turn a band's activity into a melody (WAV)",
    "hardware": "HackRF (hackrf_sweep) or Airspy R2 / HackRF recording",
    "input": "hackrf_sweep CSV or SigMF recording; writes a WAV next to it",
    "inventiveness": 3,
    "usefulness": 1,
    "difficulty": 1,
    "summary": "Every slice of the band is a note; carriers drone, bursts play staccato, hoppers run scales",
    "references": [
        ("Sonification (Wikipedia)", "https://en.wikipedia.org/wiki/Sonification"),
        ("Pentatonic scale (Wikipedia)", "https://en.wikipedia.org/wiki/Pentatonic_scale"),
    ],
}

NOTES = ("C4", "D4", "E4", "G4", "A4", "C5", "D5", "E5", "G5", "A5", "C6", "D6")
SEMI = (0, 2, 4, 7, 9, 12, 14, 16, 19, 21, 24, 26)  # from C4
AUDIO_RATE = 22050


def note_hz(k: int) -> float:
    return 261.6256 * 2 ** (SEMI[k] / 12)


def iq_grid(iq: np.ndarray, rate: float, rows_per_s: float = 4.0, nfft: int = 1024):
    """A spectrogram in dB (rows = beats), frequencies relative to the centre."""
    n = len(iq) // nfft
    if n < 4:
        raise ValueError("recording too short for a melody")
    spec = np.abs(np.fft.fftshift(np.fft.fft(iq[: n * nfft].reshape(n, nfft), axis=1), axes=1)) ** 2
    per = max(1, int(rate / nfft / rows_per_s))
    rows = n // per
    if rows < 2:
        raise ValueError(f"recording too short: {len(iq) / rate:.2f} s makes fewer than two beats")
    grid = 10 * np.log10(spec[: rows * per].reshape(rows, per, nfft).mean(axis=1) + 1e-20)
    return np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate)), grid


def score(freqs: np.ndarray, grid: np.ndarray, keys: int = 10) -> dict:
    """Note volumes per beat (beats x keys, 0-1) from how far each slice rises above the floor."""
    grid = np.where(np.isfinite(grid), grid, np.nan)
    if grid.ndim != 2 or grid.shape[0] < 2 or grid.shape[1] < keys:
        raise ValueError("need at least two sweeps and as many bins as notes")
    # One noise floor for the band (a per-slice floor would hide steady carriers).
    floor = float(np.nanpercentile(np.nanmedian(grid, axis=0), 30))
    act = np.clip(np.nan_to_num(grid - floor, nan=0.0), 0, 30) / 30
    edges = np.linspace(0, grid.shape[1], keys + 1).astype(int)
    vol = np.stack([act[:, a:b].mean(axis=1) for a, b in itertools.pairwise(edges)], axis=1)
    vol = np.where(vol > 0.12, np.minimum(1.0, vol * 2.5), 0.0)
    span = (freqs[edges[:-1]], freqs[np.minimum(edges[1:], len(freqs)) - 1])
    return {"volumes": vol, "low_hz": span[0], "high_hz": span[1]}


def render(vol: np.ndarray, beat_s: float = 0.25, rate: int = AUDIO_RATE) -> np.ndarray:
    n = int(beat_s * rate)
    t = np.arange(n) / rate
    env = np.minimum(1, t / 0.01) * np.exp(-t / (beat_s * 0.8))
    out = np.zeros(vol.shape[0] * n)
    for b, row in enumerate(vol):
        seg = np.zeros(n)
        for k, v in enumerate(row):
            if v > 0:
                seg += v * np.sin(2 * np.pi * note_hz(k) * t)
        out[b * n : (b + 1) * n] = seg * env
    peak = np.max(np.abs(out)) or 1.0
    return out / peak * 0.8


def genre(vol: np.ndarray) -> str:
    on = vol > 0
    if on.mean() < 0.01:
        return "4'33\" (a quiet band)"
    changes = np.abs(np.diff(on.astype(int), axis=0)).mean()
    moves = np.mean(
        [
            np.argmax(r) != np.argmax(s)
            for r, s in zip(vol[1:], vol[:-1], strict=True)
            if r.any() and s.any()
        ]
        or [0]
    )
    if moves > 0.5:
        return "techno (something is hopping)"
    if changes > 0.15:
        return "jazz (bursty, never the same twice)"
    return "ambient drone (steady carriers)"


def summarise(sc: dict, beat_s: float) -> dict:
    vol = sc["volumes"]
    plays = (vol > 0).sum(axis=0)
    lead = int(np.argmax(plays))
    return {
        "beats": int(vol.shape[0]),
        "seconds": vol.shape[0] * beat_s,
        "notes": [
            {
                "note": NOTES[k],
                "from_mhz": float(sc["low_hz"][k]) / 1e6,
                "to_mhz": float(sc["high_hz"][k]) / 1e6,
                "beats_played": int(plays[k]),
            }
            for k in range(vol.shape[1])
        ],
        "lead": {
            "note": NOTES[lead],
            "from_mhz": float(sc["low_hz"][lead]) / 1e6,
            "to_mhz": float(sc["high_hz"][lead]) / 1e6,
        },
        "genre": genre(vol),
    }


def write_wav(path: Path, audio: np.ndarray, rate: int = AUDIO_RATE) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())


def simulate(seed=1, sweeps=64, bin_hz=100e3):
    """A sweep of 2 m: a steady beacon (note 2), a bursty repeater (note 7), noise elsewhere."""
    from .spectrum_watch import sweep_csv

    r = rng(seed)
    freqs = np.arange(144e6, 146e6, bin_hz) + bin_hz / 2
    out = []
    for _ in range(sweeps):
        p = r.normal(-80, 1.0, len(freqs))
        p[(freqs > 144.4e6) & (freqs < 144.6e6)] += 25  # beacon: key 2 of 10 (144.4-144.6)
        if r.random() < 0.35:
            p[(freqs > 145.4e6) & (freqs < 145.6e6)] += 25  # repeater: key 7 (145.4-145.6)
        out.append(p)
    return sweep_csv(freqs, out, bin_hz)


def demo(seed: int = 1) -> dict:
    from .spectrum_watch import parse

    freqs, grid = parse(simulate(seed))
    sc = score(freqs, grid)
    audio = render(sc["volumes"])
    res = summarise(sc, 0.25)
    plays = [n["beats_played"] for n in res["notes"]]
    others = [p for k, p in enumerate(plays) if k not in (2, 7)]
    res["ok"] = bool(
        res["lead"]["note"] == NOTES[2]
        and plays[2] >= 60
        and 10 <= plays[7] <= 40
        and max(others) <= 2
        and len(audio) == int(0.25 * AUDIO_RATE) * res["beats"]
    )
    return res


def run(path: str, opts: dict) -> dict:
    beat = float(opts.get("beat", 0.25))
    seconds = float(opts.get("seconds", 60))
    if not 0.02 <= beat <= 10 or not 0 < seconds <= 3600:
        raise ValueError("beat must be 0.02-10 s and seconds 0-3600")
    keys = max(2, min(len(NOTES), int(opts.get("notes", 10))))
    p = Path(path)
    if p.name.endswith(".sigmf-meta"):
        iq, rate, centre = read_iq(path, int(seconds * 2.5e7))
        freqs, grid = iq_grid(iq, rate, 1 / beat)
        freqs = freqs + centre
    else:
        from .spectrum_watch import parse

        freqs, grid = parse(p.read_text(errors="replace"))
    sc = score(freqs, grid, keys)
    res = summarise(sc, beat)
    out = Path(opts.get("out") or p.with_name(p.name.split(".")[0] + "-music.wav"))
    write_wav(out, render(sc["volumes"], beat))
    res["wav"] = str(out)
    return res
