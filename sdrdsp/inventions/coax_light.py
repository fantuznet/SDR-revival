"""Measure the speed of light (and your coax's velocity factor) with a T-piece.

Put a T connector on the receiver input, a broadband noise source (or just
the antenna) on one side and an open-ended piece of cable of length L on
the other. The wave reflected from the open end comes back in antiphase
whenever the stub is an odd number of quarter wavelengths long, and the
spectrum shows deep notches at

    f_n = (2n - 1) * v / (4 L),   v = VF * c

`hackrf_sweep` from 1 MHz to 1 GHz shows a dozen notches. Their spacing
gives v: with a known VF (0.66 for solid PE coax like RG-58, 0.83 for foam)
you measure c; with c known you measure the cable's VF, which is exactly
what you need to cut a phasing line or a stub filter for the ADS-B
antenna. Air-spaced ladder line gives c itself to about 1 %.
"""

from __future__ import annotations

import numpy as np

from ._common import C, rng

META = {
    "name": "coax-light",
    "title": "Speed of light and coax velocity factor from stub notches",
    "hardware": "HackRF (hackrf_sweep) or any wideband sweep, a T connector, a cable stub, a noise source (or the antenna)",
    "input": "hackrf_sweep CSV, with the stub length (m) as an option",
    "inventiveness": 4,
    "usefulness": 4,
    "difficulty": 1,
    "summary": "The speed of light, or the exact velocity factor of your coax, from notches in a sweep",
    "references": [
        ("Quarter-wave stub (Wikipedia)", "https://en.wikipedia.org/wiki/Stub_(electronics)"),
        ("Velocity factor (Wikipedia)", "https://en.wikipedia.org/wiki/Velocity_factor"),
    ],
}


def notches(freqs: np.ndarray, level_db: np.ndarray, depth_db: float = 6.0) -> np.ndarray:
    """Frequencies of local minima at least depth_db below their surroundings."""
    n = len(level_db)
    w = max(3, n // 200)
    out = []
    for i in range(w, n - w):
        seg = level_db[i - w : i + w + 1]
        if (
            level_db[i] == seg.min()
            and np.median(level_db[max(0, i - 8 * w) : i + 8 * w]) - level_db[i] > depth_db
        ):
            out.append(freqs[i])
    merged: list[float] = []
    for f in out:  # a flat-bottomed notch gives neighbours: keep one
        if merged and f - merged[-1] < 3 * (freqs[1] - freqs[0]):
            continue
        merged.append(float(f))
    return np.array(merged)


def fit(notch_hz: np.ndarray, length_m: float, vf: float | None = None) -> dict:
    """Fit f_n = (2n-1) v / 4L: odd harmonic numbers from the spacing, then least squares."""
    if len(notch_hz) < 2:
        raise ValueError("need at least two notches")
    spacing = float(np.median(np.diff(notch_hz)))  # = v / 2L
    k = np.round(notch_hz / (spacing / 2))  # odd numbers 1, 3, 5 ...
    k = np.where(k % 2 == 0, k + 1, k)
    v = float(np.sum(k * notch_hz) / np.sum(k * k)) * 4 * length_m
    out = {
        "notches_mhz": [round(float(f) / 1e6, 3) for f in notch_hz],
        "harmonics": [int(x) for x in k],
        "wave_speed_ms": v,
        "velocity_factor": v / C,
    }
    if vf:
        out["speed_of_light_ms"] = v / vf
        out["error_percent"] = 100 * (v / vf / C - 1)
    return out


def simulate(seed=1, length_m=1.0, vf=0.66, low=1e6, high=1000e6, bin_hz=1e6) -> str:
    """hackrf_sweep CSV of noise through a T with an open stub."""
    r = rng(seed)
    f = np.arange(low, high, bin_hz) + bin_hz / 2
    beta = 2 * np.pi * f / (vf * C)
    loss = 0.02 * np.sqrt(f / 1e8)  # cable loss keeps the notches finite
    gamma = np.exp(-2 * (loss + 1j * beta) * length_m)  # open end: reflection +1
    level = 20 * np.log10(np.abs(1 + gamma) / 2 + 1e-3) - 60 + r.normal(0, 0.3, len(f))
    from .spectrum_watch import sweep_csv

    return sweep_csv(f, [level], bin_hz)


def demo(seed: int = 1) -> dict:
    from .spectrum_watch import parse

    freqs, grid = parse(simulate(seed))
    res = fit(notches(freqs, np.nanmean(grid, axis=0)), 1.0, vf=0.66)
    res["truth"] = {"velocity_factor": 0.66, "first_notch_mhz": 0.66 * C / 4 / 1e6}
    res["ok"] = bool(abs(res["velocity_factor"] - 0.66) < 0.01 and abs(res["error_percent"]) < 1.5)
    return res


def run(path: str, opts: dict) -> dict:
    from pathlib import Path

    from .spectrum_watch import parse

    freqs, grid = parse(Path(path).read_text())
    vf = float(opts["vf"]) if opts.get("vf") else None
    return fit(
        notches(freqs, np.nanmean(grid, axis=0), float(opts.get("depth", 6))),
        float(opts.get("length", 1.0)),
        vf,
    )
