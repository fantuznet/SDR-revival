"""Human presence from RF: people moving (and breathing) disturb a steady carrier.

A body is mostly salt water: when someone walks between a transmitter and
the receiver, multipath changes and the received level of a steady carrier
flickers by a few dB at 0.2 to 3 Hz. A person sitting still still breathes:
the chest moves about 5 mm, which at 2.4 GHz or 868 MHz gives a tiny
periodic change at 0.15 to 0.5 Hz (9 to 30 breaths per minute).

Illuminator: anything steady that is already on the air (a DAB+ carrier, a
FM station's pilot, an unmodulated beacon from your own licensed
transmitter, or the 10 MHz reference's harmonic). No WiFi decoding, no
cameras: only the power of one carrier, ten times a second.
"""

from __future__ import annotations

import numpy as np

from ._common import fft_filter, read_csv2, rng

META = {
    "name": "presence",
    "title": "Human presence and breathing detector",
    "hardware": "Any receiver (RTL stick fine) parked on a steady carrier that crosses the room; a second stick for a second room",
    "input": "SigMF recording of the carrier, or a CSV of level samples (t, dB)",
    "inventiveness": 4,
    "usefulness": 4,
    "difficulty": 3,
    "summary": "Empty, someone moving, or someone still and breathing, from one carrier's level",
    "references": [
        (
            "Vital-Radio (MIT): breathing from radio reflections",
            "http://witrack.csail.mit.edu/vitalradio/",
        ),
    ],
}

ENV_RATE = 10.0  # level samples per second


def envelope_db(iq: np.ndarray, rate: float, offset: float, bw: float = 2e3) -> np.ndarray:
    """Level (dB) of the carrier at `offset` Hz, ENV_RATE times per second."""
    x = fft_filter(iq, rate, offset - bw / 2, offset + bw / 2)
    step = int(rate / ENV_RATE)
    n = len(x) // step * step
    p = (np.abs(x[:n]) ** 2).reshape(-1, step).mean(axis=1)
    return 10 * np.log10(p + 1e-20)


def classify(level_db: np.ndarray, window_s: float = 30.0, calib_s: float = 60.0) -> dict:
    """Label each window empty / motion / still (breathing) against an empty-room start."""
    fs = ENV_RATE
    motion = fft_filter(level_db - level_db.mean(), fs, 0.6, 3.0)
    w = int(window_s * fs)
    nwin = len(level_db) // w
    calib = max(1, int(calib_s * fs) // w)
    scores = [float(np.std(motion[i * w : (i + 1) * w])) for i in range(nwin)]
    base = float(np.median(scores[:calib])) or 1e-6
    out = []
    for i, sc in enumerate(scores):
        seg = level_db[i * w : (i + 1) * w]
        bpm, ratio = breathing(seg, fs)
        if sc > 4 * base:
            label = "motion"
        elif ratio > 25:
            label = "still"
        else:
            label = "empty"
        out.append(
            {
                "t0_s": i * window_s,
                "label": label,
                "motion_score": sc / base,
                "breaths_per_min": bpm if label == "still" else None,
            }
        )
    return {"window_s": window_s, "baseline_db": base, "windows": out}


def breathing(seg: np.ndarray, fs: float) -> tuple[float, float]:
    """Breathing rate (per minute) and its peak-to-median ratio in 0.15-0.5 Hz."""
    x = seg - seg.mean()
    n = 4 * len(x)
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x)), n)) ** 2
    f = np.fft.rfftfreq(n, 1 / fs)
    band = (f >= 0.15) & (f <= 0.5)
    ref = (f > 0.5) & (f < 3)
    k = int(np.argmax(np.where(band, spec, 0)))
    ratio = spec[k] / (np.median(spec[ref]) + 1e-30)
    return float(f[k] * 60), float(ratio)


def simulate(seed=1, seconds=600) -> np.ndarray:
    """0-200 s empty, 200-400 s someone walking, 400-600 s someone seated, breathing."""
    r = rng(seed)
    n = int(seconds * ENV_RATE)
    t = np.arange(n) / ENV_RATE
    level = -60 + r.normal(0, 0.05, n)
    walk = (t >= 200) & (t < 400)
    fading = fft_filter(r.normal(0, 1, n), ENV_RATE, 0.2, 2.0)
    level += walk * 2.0 * fading / fading.std()
    still = t >= 400
    level += still * (0.3 * np.sin(2 * np.pi * 0.25 * t) - 0.8)
    return level


def demo(seed: int = 1) -> dict:
    res = classify(simulate(seed))
    labels = [w["label"] for w in res["windows"]]
    want = ["empty"] * 6 + ["motion"] * 7 + ["still"] * 7
    # windows on a boundary (200 s, 400 s) may go either way
    agree = sum(a == b for a, b in zip(labels, want, strict=True)) / len(want)
    bpm = [w["breaths_per_min"] for w in res["windows"] if w["breaths_per_min"]]
    return {
        "truth": {"empty": "0-200 s", "motion": "200-400 s", "still": "400-600 s, 15/min"},
        "labels": labels,
        "breaths_per_min": float(np.median(bpm)) if bpm else None,
        "ok": bool(agree >= 0.85 and bpm and abs(np.median(bpm) - 15) < 1.5),
    }


def run(path: str, opts: dict) -> dict:
    if str(path).endswith(".csv"):
        _, level = read_csv2(path)
    else:
        from ._common import read_iq

        iq, rate, _ = read_iq(path)
        level = envelope_db(iq, rate, float(opts.get("offset", 0)))
    window, calib = float(opts.get("window", 30)), float(opts.get("calib", 60))
    if not (1 <= window <= 3600 and 0 <= calib <= 86400):
        raise ValueError("window is 1-3600 s and calib (the empty-room start) 0-86400 s")
    return classify(level, window, calib)
