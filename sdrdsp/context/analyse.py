"""Does what the radios hear move with the environment? Tests that resist wishful thinking.

Three tools, each with a null distribution built from the data itself:

    lagged_correlation   two time series (noise floor vs Kp, decode rate vs CAPE)
                         at a range of lags; the p-value comes from circular
                         shifts, which keep each series' own autocorrelation
                         and count every lag tried (no cherry-picking)
    superposed_epoch     average a series around event times (flares, storm
                         onsets, quakes) against the same average at random times
    coincidence_after    how many of your events fall within a window after
                         context events, against the rate expected by chance

Earthquake "precursor" claims in particular should meet these before anyone
believes them; solar flares (sudden ionospheric disturbances), geomagnetic
storms and nearby thunderstorms do show up clearly.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from ..weak.detect import poisson_sf
from .sources import parse_time


def _ts(v) -> float:
    return parse_time(v).timestamp() if not isinstance(v, int | float) else float(v)


def to_grid(
    times, values, start: float, end: float, step: float = 3600.0, how: str = "mean"
) -> np.ndarray:
    """Values binned on a regular time grid (NaN where empty); how = mean, max, sum or count."""
    n = max(1, math.ceil((end - start) / step))
    t = np.array([_ts(x) for x in times], float)
    v = np.ones(len(t)) if values is None else np.asarray(values, float)
    idx = ((t - start) // step).astype(int)
    ok = (idx >= 0) & (idx < n) & np.isfinite(v)
    idx, v = idx[ok], v[ok]
    out = np.full(n, np.nan)
    if how == "count":
        out = np.bincount(idx, minlength=n).astype(float)
        return out
    if how == "sum":
        s = np.bincount(idx, weights=v, minlength=n)
        c = np.bincount(idx, minlength=n)
        out = np.where(c > 0, s, 0.0)
        return out
    if how == "max":
        for i, x in zip(idx, v, strict=True):
            out[i] = x if np.isnan(out[i]) else max(out[i], x)
        return out
    s = np.bincount(idx, weights=v, minlength=n)
    c = np.bincount(idx, minlength=n)
    return np.where(c > 0, s / np.maximum(c, 1), np.nan)


def fill(x: np.ndarray) -> np.ndarray:
    """Step-fill gaps (last value carried forward, first value back)."""
    x = np.asarray(x, float).copy()
    good = np.flatnonzero(np.isfinite(x))
    if len(good) == 0:
        return np.zeros_like(x)
    x[: good[0]] = x[good[0]]
    for i in range(good[0] + 1, len(x)):
        if not np.isfinite(x[i]):
            x[i] = x[i - 1]
    return x


def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < 3:
        return 0.0
    a, b = a[ok] - a[ok].mean(), b[ok] - b[ok].mean()
    den = math.sqrt(float(np.dot(a, a) * np.dot(b, b)))
    return float(np.dot(a, b) / den) if den > 0 else 0.0


def _lagged(a: np.ndarray, b: np.ndarray, lag: int) -> float:
    """r between a[t] and b[t - lag] (positive lag: b leads a)."""
    if lag > 0:
        return _pearson(a[lag:], b[:-lag])
    if lag < 0:
        return _pearson(a[:lag], b[-lag:])
    return _pearson(a, b)


@dataclass
class Correlation:
    best_lag: int  # in grid steps; positive means the context leads your series
    r: float
    p_value: float  # chance of |r| this large at any lag tried, from circular shifts
    by_lag: dict[int, float]
    samples: int


def lagged_correlation(a, b, max_lag: int = 24, shuffles: int = 400, seed: int = 0) -> Correlation:
    a, b = np.asarray(a, float), np.asarray(b, float)
    lags = range(-max_lag, max_lag + 1)
    by = {lag: _lagged(a, b, lag) for lag in lags}
    best = max(by, key=lambda k: abs(by[k]))
    obs = abs(by[best])
    n = len(b)
    beat = 0
    # The observed alignment is shift zero. Use every other rotation once
    # for short records, or sample distinct rotations for longer records.
    shifts = range(1, n)
    if len(shifts) > shuffles:
        shifts = np.random.default_rng(seed).choice(n - 1, size=shuffles, replace=False) + 1
    for k in shifts:
        bs = np.roll(b, k)
        if max(abs(_lagged(a, bs, lag)) for lag in lags) >= obs:
            beat += 1
    return Correlation(
        best, by[best], (beat + 1) / (len(shifts) + 1), by, int(np.isfinite(a).sum())
    )


@dataclass
class Epoch:
    offsets: list[int]  # grid steps relative to the events
    mean: list[float]
    null_low: list[float]  # 2.5 % of the same average at random times
    null_high: list[float]  # 97.5 %
    events: int
    outside: list[int]  # offsets where the mean leaves the null band


def superposed_epoch(x, event_idx, before: int = 12, after: int = 24, shuffles: int = 300,
                     seed: int = 0) -> Epoch:  # fmt: skip
    x = fill(np.asarray(x, float))
    n = len(x)
    ev = [int(i) for i in event_idx if before <= i < n - after]
    offs = list(range(-before, after + 1))
    if not ev:
        return Epoch(offs, [], [], [], 0, [])

    def avg(idx):
        return np.mean([x[i - before : i + after + 1] for i in idx], axis=0)

    m = avg(ev)
    rng = np.random.default_rng(seed)
    null = np.array([avg(rng.integers(before, n - after, len(ev))) for _ in range(shuffles)])
    lo, hi = np.percentile(null, 2.5, axis=0), np.percentile(null, 97.5, axis=0)
    outside = [o for o, v, a, b in zip(offs, m, lo, hi, strict=True) if v < a or v > b]
    return Epoch(offs, m.tolist(), lo.tolist(), hi.tolist(), len(ev), outside)


@dataclass
class After:
    hits: int
    events: int
    expected: float
    p_value: float
    coverage: float  # fraction of the time inside some window


def coincidence_after(obs_times, ctx_times, window_s: float, start: float | None = None,
                      end: float | None = None) -> After:  # fmt: skip
    """Your events falling within window_s after a context event, versus chance."""
    obs = np.sort(np.array([_ts(t) for t in obs_times], float))
    ctx = np.sort(np.array([_ts(t) for t in ctx_times], float))
    if not len(obs) or not len(ctx):
        return After(0, len(obs), 0.0, 1.0, 0.0)
    start = float(min(obs[0], ctx[0])) if start is None else start
    end = float(max(obs[-1], ctx[-1] + window_s)) if end is None else end
    # Union of the windows [c, c + w], clipped to the span.
    covered, cur_lo, cur_hi = 0.0, None, None
    for c in ctx:
        lo, hi = max(c, start), min(c + window_s, end)
        if hi <= lo:
            continue
        if cur_hi is None or lo > cur_hi:
            if cur_hi is not None:
                covered += cur_hi - cur_lo
            cur_lo, cur_hi = lo, hi
        else:
            cur_hi = max(cur_hi, hi)
    if cur_hi is not None:
        covered += cur_hi - cur_lo
    frac = covered / max(end - start, 1e-9)
    j = np.searchsorted(ctx, obs, side="right") - 1
    hits = int(np.sum((j >= 0) & (obs - ctx[np.maximum(j, 0)] <= window_s)))
    expected = frac * len(obs)
    return After(hits, len(obs), expected, poisson_sf(hits, expected), frac)


def near(
    events: list[dict], lat: float, lon: float, radius_km: float, min_mag: float = 0.0
) -> list[dict]:
    from ..propagation.terrain import distance_m

    out = []
    for e in events:
        if e.get("lat") is None:
            continue
        d = float(distance_m(lat, lon, e["lat"], e["lon"])) / 1000
        if d <= radius_km and e.get("mag", 99) >= min_mag:
            out.append({**e, "distance_km": round(d, 1)})
    return out


def read_observations(path, field: str | None = None) -> tuple[list[float], list[float] | None]:
    """Your side of the comparison, from a file.

    JSON lines need a time (t, ts or time; seconds or ISO); with `field`
    its number is the value (e.g. level_db), without it every line is an
    event, counted per time bin. CSV lines are time[,value].
    """
    import json
    from pathlib import Path

    times: list[float] = []
    values: list[float] = []
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            if line.startswith("{"):
                r = json.loads(line)
                t = r.get("t", r.get("ts", r.get("time")))
                v = r.get(field) if field else None
                if field and v is None:
                    continue
            else:
                parts = [x.strip() for x in line.split(",")]
                t, v = parts[0], (parts[1] if len(parts) > 1 and parts[1] else None)
            ts = float(t) if isinstance(t, int | float) else _ts(t)
            fv = float(v) if v is not None else None
        except (ValueError, IndexError, TypeError, AttributeError):
            continue
        times.append(ts)
        if fv is not None:
            values.append(fv)
    return times, (values if values and len(values) == len(times) else None)
