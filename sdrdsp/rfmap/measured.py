"""Measured noise points on the RF map: a real survey on top of the open data.

A point is one noise-floor reading taken with a radio at a place:

    {"lat", "lon", "freq": Hz, "floor_db": dBFS per FFT bin (sdrdsp noisemap),
     "time", "device", "driver", "gain", "peak_db"?, "signals"?, "clip_pct"?,
     "source": "device" | "gps" | "picked" | "box" | "import", "acc_m"?}

dBFS depends on the radio and its gain, so readings are compared only within
a *group* (same radio, same gain and stages, same band): the group's median is its own
reference. What a group says is relative: here it is 6 dB noisier than
where else I measured. That is exactly what the open-data estimate cannot
know (a plasma TV next door, a quiet valley the land use calls built-up),
so the map takes the estimate's shape and bends it towards the readings:

    residual_i   = floor_i - estimate at point i
    correction_i = residual_i - median(residuals of its group)
    correction   = sum(w_i c_i) / (sum(w_i) + PRIOR)    w_i = exp(-(d_i / L)^2)

L is a few cells (at least 700 m): near readings the map follows them, far
from any it is the estimate. PRIOR keeps a single far reading from
repainting a whole area. A group with one reading only adds its point.
"""

from __future__ import annotations

import csv
import io
import math
import re
import statistics
import time

import numpy as np

# Readings this close in frequency belong to the same map (and group band).
BAND_SPAN = 0.12
MIN_LENGTH_M = 700.0
PRIOR = 0.5
SHOW_WEIGHT = 0.25  # the measured layer shows only cells this close to readings
MAX_POINTS = 20_000
MAX_PROFILE_ROWS = 64
FIELDS = ("lat", "lon", "freq", "floor_db")
STAGES = re.compile(r"[A-Za-z0-9]{1,16}=-?\d{1,3}(?:\.\d{1,2})?")


def clean(p: dict, now: float | None = None) -> dict:
    """One point checked and trimmed to the known fields; ValueError if unusable."""
    try:
        out = {k: float(p[k]) for k in FIELDS}
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"a measured point needs {', '.join(FIELDS)}") from None
    if not (-90 <= out["lat"] <= 90 and -180 <= out["lon"] <= 180):
        raise ValueError("lat -90..90, lon -180..180")
    if not (9e3 <= out["freq"] <= 6e9):
        raise ValueError("frequency must be between 9 kHz and 6 GHz")
    if not (-250 <= out["floor_db"] <= 50) or not math.isfinite(out["floor_db"]):
        raise ValueError("floor_db must be dBFS (about -150 to 0)")
    out["time"] = float(p.get("time") or (now if now is not None else time.time()))
    if not math.isfinite(out["time"]):
        raise ValueError("invalid measurement time")
    for k in ("device", "driver", "source", "antenna"):
        if p.get(k) not in (None, ""):
            out[k] = str(p[k])[:60]
    for k in ("gain", "peak_db", "signals", "clip_pct", "acc_m"):
        v = p.get(k)
        if v not in (None, ""):
            try:
                f = float(v)
            except (TypeError, ValueError):
                continue
            if math.isfinite(f):
                out[k] = f
    # An Airspy reading without its stages is from before a gain was a step of
    # its preset (docs/gain.md): it is no match for a newer one at the same number.
    stages = p.get("gain_stages")
    known = isinstance(stages, str) and len(stages) <= 120
    if known and all(map(STAGES.fullmatch, stages.split(","))):
        out["gain_stages"] = stages
    for key in ("simulated", "bias_tee"):
        if p.get(key) in ("", None):
            continue
        state = str(p[key]).lower()
        if state not in ("true", "false", "0", "1"):
            raise ValueError(f"invalid {key} flag")
        enabled = state in ("true", "1")
        if enabled or key == "bias_tee":
            out[key] = enabled
    return out


def parse_csv(text: str) -> list[dict]:
    """lat,lon,freq_mhz,floor_db[,time,device,gain,source] (floor_db may be
    called noise_dbfs or noise_db): another tool's readings, or this box's
    export."""
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
        floor = row.get("floor_db") or row.get("noise_dbfs") or row.get("noise_db")
        try:
            freq = float(row.get("freq_mhz") or "nan") * 1e6
            if not math.isfinite(freq):
                freq = float(row.get("freq") or "nan")
            p = clean(
                {**row, "freq": freq, "floor_db": floor, "source": row.get("source") or "import"}
            )
        except ValueError:
            continue
        out.append(p)
    return out


def to_csv(points: list[dict]) -> str:
    cols = ("time", "lat", "lon", "freq_mhz", "floor_db", "device", "driver", "gain", "gain_stages", "source",
            "acc_m", "peak_db", "signals", "clip_pct", "antenna", "bias_tee", "simulated")  # fmt: skip
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(cols)
    for p in points:
        row = {**p, "freq_mhz": p["freq"] / 1e6}
        # Labels can come from imports. Keep them text in spreadsheet applications.
        for key in ("antenna", "source", "device", "driver"):
            label = str(row.get(key) or "").replace("\r", " ").replace("\n", " ")
            row[key] = "'" + label if label.lstrip().startswith(("=", "+", "-", "@")) else label
        writer.writerow(row.get(c) for c in cols)
    return stream.getvalue()


def setup(p: dict) -> tuple:
    return (
        p.get("device") or p.get("driver") or "?",
        p.get("gain"),
        p.get("gain_stages"),
        p.get("antenna", ""),
        p.get("bias_tee"),
        bool(p.get("simulated")),
    )


def profile(points: list[dict]) -> dict:
    """Noise at each sampled centre frequency in this window, newest groups first."""
    groups: dict[tuple, list[float]] = {}
    latest = {}
    for point in points:
        key = (point["freq"], *setup(point))
        groups.setdefault(key, []).append(point["floor_db"])
        if key not in latest or latest[key]["time"] <= point["time"]:
            latest[key] = point
    rows = []
    for key in sorted(groups, key=lambda k: -latest[k]["time"])[:MAX_PROFILE_ROWS]:
        freq, device, gain, stages, antenna, bias, simulated = key
        levels = groups[key]
        rows.append(
            {
                "freq": freq,
                "device": device,
                "gain": gain,
                "gain_stages": stages,
                "antenna": antenna,
                "bias_tee": bias,
                "simulated": simulated,
                "count": len(levels),
                "median_db": round(statistics.median(levels), 1),
                "latest_db": latest[key]["floor_db"],
                "time": latest[key]["time"],
                "clip_pct": latest[key].get("clip_pct"),
            }
        )
    return {"total": len(groups), "rows": rows}


def same_band(f: float, freq: float) -> bool:
    return abs(f - freq) <= max(BAND_SPAN * freq, 2e6)


def group_key(p: dict) -> tuple:
    # Bands about an octave-twelfth wide: readings at 144 and 146 MHz go together.
    return (
        *setup(p),
        round(math.log(p["freq"]) / 0.11),
    )


def relative(points: list[dict]) -> list[float]:
    """Each reading against its group's median, in dB (0 for a lone reading)."""
    groups: dict[tuple, list[int]] = {}
    for i, p in enumerate(points):
        groups.setdefault(group_key(p), []).append(i)
    rel = [0.0] * len(points)
    for idx in groups.values():
        med = statistics.median(points[i]["floor_db"] for i in idx)
        for i in idx:
            rel[i] = points[i]["floor_db"] - med if len(idx) > 1 else 0.0
    return rel


def _sample(grid: np.ndarray, m, lat: float, lon: float) -> float:
    n = grid.shape[0]
    north, south = float(m.lat[0, 0]), float(m.lat[-1, 0])
    west, east = float(m.lon[0, 0]), float(m.lon[0, -1])
    i = round((north - lat) / (north - south) * (n - 1)) if north != south else 0
    j = round((lon - west) / (east - west) * (n - 1)) if east != west else 0
    return float(grid[min(max(i, 0), n - 1), min(max(j, 0), n - 1)])


def fuse(m, points: list[dict]) -> dict:
    """Bend the estimate towards the readings (in place: noise_db, spot_db and score)
    and return the measured layer and the points as drawn."""
    from . import model

    empty = {"layer": np.full(m.lat.shape, np.nan), "points": [], "groups": 0, "used": 0}
    if not points:
        return empty
    kx = 111_320.0 * math.cos(math.radians(m.centre[0]))
    ky = 110_574.0
    length = max(MIN_LENGTH_M, 2.5 * m.cell_m)
    rel = relative(points)
    residual = [p["floor_db"] - _sample(m.noise_db, m, p["lat"], p["lon"]) for p in points]
    groups: dict[tuple, list[int]] = {}
    for i, p in enumerate(points):
        groups.setdefault(group_key(p), []).append(i)
    corr = [0.0] * len(points)
    for idx in groups.values():
        if len(idx) < 2:
            continue
        med = statistics.median(residual[i] for i in idx)
        for i in idx:
            corr[i] = residual[i] - med
    wsum = np.zeros(m.lat.shape)
    csum = np.zeros(m.lat.shape)
    rsum = np.zeros(m.lat.shape)
    for p, c, r in zip(points, corr, rel, strict=True):
        dx = (m.lon - p["lon"]) * kx
        dy = (m.lat - p["lat"]) * ky
        w = np.exp(-(dx * dx + dy * dy) / (length * length))
        wsum += w
        csum += w * c
        rsum += w * r
    correction = csum / (wsum + PRIOR)
    m.noise_db = m.noise_db + correction
    m.spot_db = m.spot_db + correction
    m.score = model.score_of(m.noise_db, m.overload_dbm, m.inband_dbm, m.freq)
    layer = np.where(wsum >= SHOW_WEIGHT, rsum / np.maximum(wsum, 1e-9), np.nan)
    drawn = [
        {
            "lat": round(p["lat"], 6),
            "lon": round(p["lon"], 6),
            "freq": p["freq"],
            "floor_db": round(p["floor_db"], 1),
            "rel_db": round(r, 1),
            "time": p.get("time"),
            "device": p.get("device", ""),
            "gain": p.get("gain"),
            "source": p.get("source", ""),
            **({"simulated": True} if p.get("simulated") else {}),
        }
        for p, r in zip(points, rel, strict=True)
    ]
    used = sum(len(g) for g in groups.values() if len(g) > 1)
    return {"layer": layer, "points": drawn, "groups": len(groups), "used": used}
