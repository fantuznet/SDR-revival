"""Spectrum watch on hackrf_sweep: WiFi load, drone video links and hopping remotes.

`hackrf_sweep` sweeps the HackRF across GHz of spectrum several times a
second. Over a minute each frequency bin gets a duty cycle (how often it
is above the noise floor) and contiguous busy bins form emitters with a
width. Simple physics then sorts them:

- wide (>= 8 MHz) and almost always on: a continuous video downlink, as
  from a drone (OcuSync/O3, analogue 5.8 GHz FPV) or a wireless camera;
- wide but bursty: WiFi, which only talks when there is traffic;
- narrow and flickering at many frequencies: frequency hoppers (RC
  controllers, Bluetooth).

A label is a hint, not a proof: confirm a "possible drone" with Remote ID
(see `remote-id`). Receive only; the HackRF never transmits here.

    hackrf_sweep -f 2400:2500 -w 500000 -l 32 -g 20 -N 120 > sweep.csv
"""

from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

from ._common import rng

META = {
    "name": "spectrum-watch",
    "title": "Drone video link and WiFi load watch (hackrf_sweep)",
    "hardware": "HackRF One (PortaPack off, USB to the box) with a 2.4/5.8 GHz antenna",
    "input": "hackrf_sweep CSV",
    "inventiveness": 3,
    "usefulness": 4,
    "difficulty": 2,
    "summary": "Busy channels at 2.4/5.8 GHz sorted into WiFi, continuous video downlinks (drones) and hoppers",
    "references": [
        ("hackrf_sweep", "https://hackrf.readthedocs.io/en/latest/hackrf_tools.html"),
    ],
}


def parse(text: str) -> tuple[np.ndarray, np.ndarray]:
    """hackrf_sweep CSV to (frequencies in Hz, sweeps x bins in dB)."""
    sweeps: list[dict[float, float]] = []
    current: dict[float, float] = {}
    last_low = None
    for line in text.splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) < 7:
            continue
        try:
            low, width = float(p[2]), float(p[4])
            vals = [float(v) for v in p[6:]]
        except ValueError:
            continue  # a header, or a line cut while it was written
        if not (math.isfinite(low) and math.isfinite(width) and width > 0):
            continue
        if last_low is not None and low <= last_low and current:
            sweeps.append(current)
            current = {}
        last_low = low
        for i, v in enumerate(vals):
            current[low + (i + 0.5) * width] = v
    if current:
        sweeps.append(current)
    if not sweeps:
        raise ValueError(
            "no sweep lines (hackrf_sweep / rtl_power CSV: date, time, low, high, step, n, dB...)"
        )
    freqs = np.array(sorted(set().union(*sweeps)))
    grid = np.array([[s.get(f, np.nan) for f in freqs] for s in sweeps])
    return freqs, grid


def emitters(freqs: np.ndarray, grid: np.ndarray, above_db: float = 10.0) -> list[dict]:
    floor = np.nanmedian(grid)
    busy = grid > floor + above_db
    duty = np.nanmean(busy, axis=0)
    occupied = duty > 0.02  # a hopper visits each bin rarely: a few sweeps out of a hundred
    step = float(np.median(np.diff(freqs)))
    out, start = [], None
    for i in range(len(freqs) + 1):
        if i < len(freqs) and occupied[i]:
            start = i if start is None else start
        elif start is not None:
            seg = slice(start, i)
            width = (i - start) * step
            d = float(duty[seg].mean())
            # how wide the signal is in one sweep: a hopper is narrow at any instant even
            # when, over many sweeps, it paints a wide band
            per_sweep = busy[:, seg].sum(axis=1)
            inst = float(np.median(per_sweep[per_sweep > 0])) * step if per_sweep.any() else 0.0
            out.append(
                {
                    "centre_mhz": float(freqs[seg].mean() / 1e6),
                    "width_mhz": width / 1e6,
                    "burst_width_mhz": inst / 1e6,
                    "duty": d,
                    "peak_db": float(np.nanmax(grid[:, seg])),
                    "label": label(inst, d),
                }
            )
            start = None
    return merge_hoppers(out)


def merge_hoppers(found: list[dict], gap_mhz: float = 5.0) -> list[dict]:
    """A hopper lights up many narrow pieces at low duty: join neighbours into one band."""
    out: list[dict] = []
    for e in found:
        prev = out[-1] if out else None
        hop = e["label"].startswith("narrow, intermittent")
        if (
            prev
            and hop
            and prev["label"].startswith("narrow, intermittent")
            and e["centre_mhz"] - e["width_mhz"] / 2 - (prev["centre_mhz"] + prev["width_mhz"] / 2)
            < gap_mhz
        ):
            lo = prev["centre_mhz"] - prev["width_mhz"] / 2
            hi = e["centre_mhz"] + e["width_mhz"] / 2
            prev.update(
                centre_mhz=(lo + hi) / 2,
                width_mhz=hi - lo,
                peak_db=max(prev["peak_db"], e["peak_db"]),
                pieces=prev.get("pieces", 1) + 1,
            )
            continue
        out.append(dict(e))
    return out


def label(width_hz: float, duty: float) -> str:
    if width_hz >= 8e6 and duty > 0.85:
        return "continuous wideband: possible drone/camera video downlink"
    if width_hz >= 8e6:
        return "bursty wideband: likely WiFi"
    if duty < 0.3:
        return "narrow, intermittent: hopper or remote (RC, Bluetooth, sensors)"
    return "narrow, steady: carrier or narrowband link"


def summary(found: list[dict]) -> dict:
    kinds: dict[str, int] = defaultdict(int)
    for e in found:
        kinds[e["label"].split(":")[0]] += 1
    return {"emitters": found, "by_kind": dict(kinds)}


def sweep_csv(freqs: np.ndarray, sweeps, bin_hz: float) -> str:
    """Write sweeps (dB arrays over `freqs`) as hackrf_sweep prints them: 5 MHz pieces."""
    lines = []
    per = max(1, round(5e6 / bin_hz))
    for s, p in enumerate(sweeps):
        for k in range(0, len(freqs), per):
            lo = freqs[k] - bin_hz / 2
            vals = ", ".join(f"{v:.2f}" for v in p[k : k + per])
            lines.append(
                f"2026-12-14, 01:00:{s % 60:02d}.0, {lo:.0f}, {lo + per * bin_hz:.0f}, {bin_hz:.2f}, 20, {vals}"
            )
    return "\n".join(lines)


def simulate(seed=1, sweeps=120, low=2400e6, high=2500e6, bin_hz=500e3) -> str:
    """WiFi channel 1 (bursty), a 10 MHz continuous downlink at 2460, a 1 MHz hopper."""
    r = rng(seed)
    freqs = np.arange(low, high, bin_hz) + bin_hz / 2
    out = []
    for _ in range(sweeps):
        p = r.normal(-75, 1.5, len(freqs))
        if r.random() < 0.4:
            p[np.abs(freqs - 2412e6) < 9e6] += 30
        p[np.abs(freqs - 2460e6) < 5e6] += 25
        hop = r.uniform(2475e6, 2495e6)
        p[np.abs(freqs - hop) < 0.6e6] += 25
        out.append(p)
    return sweep_csv(freqs, out, bin_hz)


def demo(seed: int = 1) -> dict:
    found = emitters(*parse(simulate(seed)))
    labels = {round(e["centre_mhz"]): e["label"] for e in found if e["width_mhz"] >= 8}
    res = summary(found)
    res["ok"] = bool(
        "drone" in labels.get(2460, "")
        and "WiFi" in labels.get(2412, "")
        and res["by_kind"].get("narrow, intermittent", 0) == 1
        and any(e["label"].startswith("narrow") and e["width_mhz"] >= 12 for e in found)
    )
    return res


def run(path: str, opts: dict) -> dict:
    from pathlib import Path

    return summary(emitters(*parse(Path(path).read_text()), float(opts.get("above", 10))))
