"""Measure the sidereal day (and the length of the year) with a fixed dish.

Leave an antenna pointed at a fixed spot in the sky (the hydrogen-line
horn, or a satellite dish with its LNB on a spectrum logger) and log the
total power for two days or more. The Earth turns the sky through the beam:
every radio source transits once per *sidereal* day (23 h 56 min 4 s), while
the Sun transits once per *solar* day (24 h, give or take the equation of
time). So from one day to the next, star bumps arrive about 3 min 56 s
earlier and the Sun bump arrives at the same clock time.

This module finds every bump in a drift-scan log, matches them from day to
day and sorts them by their daily shift:

- shift near -236 s: a sky source; the mean shift gives the sidereal day;
- shift near 0 s: the Sun (so you know which bump is which);
- and since a year holds one more sidereal day than solar days, the shift
  gives the length of the year: N = T_sidereal / (86400 - T_sidereal).

Kepler and Copernicus with a dish on the balcony and two days of patience.
"""

from __future__ import annotations

import numpy as np

from ._common import rng

META = {
    "name": "sidereal",
    "title": "The sidereal day and the length of the year from drift scans",
    "hardware": "Any fixed dish or horn with an LNA (the hydrogen-line setup, or a satellite dish), any radio",
    "input": "CSV of unix time (s), total power (linear), two days or more",
    "inventiveness": 4,
    "usefulness": 2,
    "difficulty": 2,
    "summary": "Star bumps come 3 min 56 s earlier each day, the Sun does not: measure the Earth's spin and the year",
    "references": [
        ("Sidereal time (Wikipedia)", "https://en.wikipedia.org/wiki/Sidereal_time"),
        ("Equation of time (Wikipedia)", "https://en.wikipedia.org/wiki/Equation_of_time"),
    ],
}

DAY = 86400.0
SIDEREAL = 86164.0905  # s
SHIFT = SIDEREAL - DAY  # about -235.9 s per day


def _smooth(x: np.ndarray, n: int) -> np.ndarray:
    n = max(1, n | 1)
    return np.convolve(np.pad(x, n // 2, mode="edge"), np.ones(n) / n, mode="valid")


def bumps(t: np.ndarray, p: np.ndarray, min_sigma: float = 6.0) -> list[dict]:
    """Transits in a power log: centroid time and height over a running baseline."""
    dt = float(np.median(np.diff(t)))
    base = _smooth(p, int(4 * 3600 / dt))  # 4 h running mean follows gain drift
    base = np.minimum(base, _smooth(np.minimum(p, base), int(4 * 3600 / dt)))
    x = _smooth(p - base, int(120 / dt))
    noise = 1.4826 * float(np.median(np.abs(x - np.median(x))))
    out = []
    i = 0
    above = x > min_sigma * noise
    while i < len(x):
        if not above[i]:
            i += 1
            continue
        j = i
        while j < len(x) and above[j]:
            j += 1
        k = i + int(np.argmax(x[i:j]))
        half = x[k] / 2
        a, b = k, k
        while a > 0 and x[a] > half:
            a -= 1
        while b < len(x) - 1 and x[b] > half:
            b += 1
        if j - i > 3 and a > 0 and b < len(x) - 1:
            w = x[a : b + 1] - half
            out.append(
                {
                    "t": float(np.sum(t[a : b + 1] * w) / np.sum(w)),
                    "height": float(x[k]),
                    "fwhm_s": float(t[b] - t[a]),
                }
            )
        i = j
    return out


def refine(t: np.ndarray, p: np.ndarray, a: dict, guess: float) -> float:
    """Daily shift of one bump to a fraction of a sample: cross-correlate its shape with the
    same bump a day later (both detrended), then fit a parabola to the correlation peak."""
    dt = float(np.median(np.diff(t)))
    half = 1.5 * a["fwhm_s"]
    sel = np.abs(t - a["t"]) < half
    if sel.sum() < 8:
        return guess
    x = p[sel] - np.polyval(np.polyfit(t[sel], p[sel], 1), t[sel])
    lags = np.arange(-300, 301) * dt + guess
    cc = []
    for lag in lags:
        tt = t[sel] + DAY + lag
        if tt[0] < t[0] or tt[-1] > t[-1]:
            return guess
        y = np.interp(tt, t, p)
        y = y - np.polyval(np.polyfit(tt, y, 1), tt)
        cc.append(float(np.dot(x, y)))
    k = int(np.argmax(cc))
    if 0 < k < len(cc) - 1:
        c0, c1, c2 = cc[k - 1], cc[k], cc[k + 1]
        den = c0 - 2 * c1 + c2
        frac = 0.5 * (c0 - c2) / den if den else 0.0
        return float(lags[k] + frac * dt)
    return float(lags[k])


def match(found: list[dict], window: float = 900.0, t=None, p=None) -> dict:
    """Pair each bump with the one about a day later and sort them by daily shift."""
    sky, sun, pairs = [], [], []
    for a in found:
        best = None
        for b in found:
            d = b["t"] - a["t"] - DAY
            if abs(d) < window and (best is None or abs(d) < abs(best)):
                best = d
        if best is None:
            continue
        if t is not None:
            best = refine(t, p, a, best)
        kind = "sky" if abs(best - SHIFT) < 90 else "sun" if abs(best) < 90 else "unknown"
        (sky if kind == "sky" else sun if kind == "sun" else []).append(best)
        pairs.append({"t": round(a["t"], 1), "shift_s": round(best, 1), "kind": kind})
    res: dict = {"pairs": pairs, "sky_sources": len(sky), "sun_like": len(sun)}
    if sky:
        shift = float(np.mean(sky))
        sid = DAY + shift
        res["daily_shift_s"] = round(shift, 2)
        res["sidereal_day_s"] = round(sid, 2)
        res["sidereal_day"] = f"{int(sid // 3600)}h {int(sid % 3600 // 60):02d}m {sid % 60:04.1f}s"
        res["year_days"] = round(sid / -shift, 1)
        res["error_s"] = round(sid - SIDEREAL, 2)
    return res


def analyse(t: np.ndarray, p: np.ndarray) -> dict:
    found = bumps(t, p)
    return {"bumps": len(found), **match(found, t=t, p=p)}


def simulate(seed=1, days=4, step=10.0, t0=1_765_670_400.0):
    """Two sky sources, the Sun (transit drifting +25 s/day, as in December) and gain drift."""
    r = rng(seed)
    t = t0 + np.arange(0, days * DAY, step)
    tod = t - t0
    p = 1.0 + 0.05 * np.sin(2 * np.pi * tod / (DAY * 1.7)) + r.normal(0, 0.002, len(t))
    for d in range(-1, days + 1):
        for when, height, fwhm in ((21000.0, 0.25, 1700.0), (62000.0, 0.6, 3600.0)):
            c = when + d * SIDEREAL
            p += height * np.exp(-4 * np.log(2) * ((tod - c) / fwhm) ** 2)
        c = 45000.0 + d * (DAY + 25.0)
        p += 0.4 * np.exp(-4 * np.log(2) * ((tod - c) / 2400.0) ** 2)
    return t, p


def demo(seed: int = 1) -> dict:
    t, p = simulate(seed)
    res = analyse(t, p)
    res["truth"] = {"sidereal_day_s": SIDEREAL, "year_days": 365.25, "sun_shift_s": 25.0}
    res["ok"] = bool(
        res.get("sidereal_day_s") is not None
        and abs(res["error_s"]) < 5
        and res["sun_like"] >= 1
        and abs(res["year_days"] - 365.25) < 10
    )
    return res


def run(path: str, opts: dict) -> dict:
    from ._common import read_csv2

    t, p = read_csv2(path)
    order = np.argsort(t, kind="stable")
    t, p = t[order], p[order]
    keep = np.concatenate([[True], np.diff(t) > 0])[: len(t)]  # a repeated timestamp counts once
    t, p = t[keep], p[keep]
    if len(t) < 100:
        raise ValueError(f"only {len(t)} power readings: a drift scan needs days of them")
    return analyse(t, p)
