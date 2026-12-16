"""How much the air bends radio waves: the k-factor from ADS-B range.

Radio waves at VHF and above travel in straight lines only in a vacuum. In
the atmosphere the refractive index falls with height, so rays bend down
and the radio horizon lies beyond the optical one. Engineers fold this into
an "effective Earth radius" k x 6371 km: k = 4/3 for the standard
atmosphere, larger during temperature inversions (cold air under warm, on
clear nights and over lakes), and when k goes past about 4 the waves duct
along the surface for hundreds of kilometres.

Every aircraft heard on 1090 MHz is a free probe: from a height h_tx an
aircraft is heard to at most

    d = sqrt(2 k R h_tx) + sqrt(2 k R h_rx)

so the furthest aircraft heard in each altitude band trace the horizon, and
a least-squares fit of that envelope gives k. Split by hour, the same log
shows the night-time inversion lifting k, and warns of ducting, the days
when far-away stations (and interference) come in.

Input: tar1090 / readsb aircraft.json snapshots (the same as aircraft-weather),
with the receiver position and height given locally (never committed).
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from ._common import EARTH_R, haversine_m, offset_latlon, rng

META = {
    "name": "refraction",
    "title": "Atmospheric refraction: the k-factor from ADS-B range",
    "hardware": "An RTL-SDR on the ADS-B antenna running readsb (already part of the box)",
    "input": "aircraft.json snapshots (folder or JSONL) plus home=lat:lon and the antenna height",
    "inventiveness": 4,
    "usefulness": 3,
    "difficulty": 2,
    "summary": "Fit the effective Earth radius from the furthest aircraft per altitude: inversions and ducting",
    "references": [
        ("ITU-R P.453: radio refractive index", "https://www.itu.int/rec/R-REC-P.453/en"),
        ("Radio horizon (Wikipedia)", "https://en.wikipedia.org/wiki/Radio_horizon"),
    ],
}

FT = 0.3048


def horizon_km(h_tx_m: float, h_rx_m: float, k: float = 4 / 3) -> float:
    """Radio horizon distance (km) between two heights above the receiver's ground."""
    return (
        math.sqrt(2 * k * EARTH_R * max(h_tx_m, 0)) + math.sqrt(2 * k * EARTH_R * max(h_rx_m, 0))
    ) / 1e3


def fit_k(points: list[tuple[float, float]], h_rx_m: float, band_ft: int = 2000) -> dict:
    """k from (altitude above receiver in ft, distance in km): fit the upper envelope."""
    if not points:
        return {"k": None, "bands": 0}
    arr = np.array(points)
    env = []
    for lo in range(0, int(arr[:, 0].max()) + band_ft, band_ft):
        sel = (arr[:, 0] >= lo) & (arr[:, 0] < lo + band_ft)
        if sel.sum() >= 5:
            far = arr[sel][int(np.argmax(arr[sel, 1]))]  # the furthest aircraft, at its own height
            env.append((math.sqrt(far[0] * FT) + math.sqrt(max(h_rx_m, 0.0)), float(far[1])))
    if len(env) < 2:
        return {"k": None, "bands": len(env)}
    s = np.array([e[0] for e in env])
    d = np.array([e[1] for e in env]) * 1e3
    coef = float(np.dot(s, d) / np.dot(s, s))  # d = sqrt(2kR) * s
    k = coef**2 / (2 * EARTH_R)
    resid = float(np.sqrt(np.mean((d - coef * s) ** 2)) / 1e3)
    return {
        "k": round(k, 3),
        "effective_radius_km": round(k * EARTH_R / 1e3),
        "bands": len(env),
        "residual_km": round(resid, 1),
        "condition": condition(k),
    }


def condition(k: float) -> str:
    if k < 1.1:
        return "sub-refraction (fog, warm moist layer above dry air)"
    if k < 1.6:
        return "standard atmosphere (k about 4/3)"
    if k < 4:
        return "super-refraction (inversion): longer range than usual"
    return "ducting: very long range, expect distant stations and interference"


def points(aircraft: list[dict], home: tuple[float, float], rx_alt_m: float, max_ft: int):
    """(altitude above the receiver in ft, distance km, hour UTC) for each position."""
    out = []
    for a in aircraft:
        alt, lat, lon = a.get("alt_baro"), a.get("lat"), a.get("lon")
        if not all(isinstance(v, int | float) and not isinstance(v, bool) for v in (alt, lat, lon)):
            continue
        if not (math.isfinite(alt) and abs(lat) <= 90 and abs(lon) <= 360):
            continue
        above = alt - rx_alt_m / FT
        if 0 < above <= max_ft:
            d = haversine_m(*home, a["lat"], a["lon"]) / 1e3
            try:
                hour = datetime.fromtimestamp(float(a.get("now", 0)), UTC).hour
            except (OverflowError, OSError, ValueError, TypeError):
                continue  # a damaged timestamp
            out.append((above, d, hour))
    return out


def analyse(aircraft, home, rx_alt_m=400.0, mast_m=10.0, max_ft=20000, by_hours=6) -> dict:
    pts = points(aircraft, home, rx_alt_m, max_ft)
    res = {"positions": len(pts), "all": fit_k([(a, d) for a, d, _ in pts], mast_m)}
    per = {}
    for start in range(0, 24, by_hours):
        sub = [(a, d) for a, d, h in pts if start <= h < start + by_hours]
        if len(sub) >= 50:
            per[f"{start:02d}-{start + by_hours:02d}Z"] = fit_k(sub, mast_m)
    res["by_hours"] = per
    return res


def load(path: str | Path) -> list[dict]:
    """Aircraft from aircraft.json snapshots, each tagged with the snapshot time `now`."""
    p = Path(path)
    files = sorted(p.glob("*.json")) if p.is_dir() else [p]
    out: list[dict] = []
    for f in files:
        text = f.read_text(errors="replace")
        for line in text.splitlines() if f.suffix == ".jsonl" else [text]:
            if not line.strip():
                continue
            try:
                snap = json.loads(line)
            except ValueError:
                continue  # a snapshot cut while it was written
            ac = snap.get("aircraft") if isinstance(snap, dict) else None
            if isinstance(ac, list):
                out.extend({**a, "now": snap.get("now", 0)} for a in ac if isinstance(a, dict))
    return out


def simulate(seed=1, per_hour=400, t0=1_765_670_400.0, k_day=4 / 3, k_night=2.0):
    """24 h of positions: standard air by day, an inversion at night (00-06Z);
    two sectors blocked by hills; detection fades near the horizon."""
    r = rng(seed)
    home, rx_alt, mast = (46.5, 7.0), 400.0, 10.0
    out = []
    for hour in range(24):
        k = k_night if hour < 6 else k_day
        for _ in range(per_hour):
            alt_ft = float(r.uniform(1500, 24000))
            dist = 450 * math.sqrt(float(r.uniform(0, 1)))  # uniform over the area
            brg = float(r.uniform(0, 360))
            hor = horizon_km((alt_ft - rx_alt / FT) * FT, mast, k)
            if 90 < brg < 140:
                hor *= 0.6  # hills
            if dist > hor or dist > 420 or r.uniform() > 0.9:
                continue
            lat, lon = offset_latlon(
                *home,
                dist * 1e3 * math.sin(math.radians(brg)),
                dist * 1e3 * math.cos(math.radians(brg)),
            )
            now = t0 + hour * 3600 + float(r.uniform(0, 3600))
            out.append(
                {
                    "hex": f"4b{int(r.integers(0, 0xFFFF)):04x}",
                    "alt_baro": int(alt_ft),
                    "lat": lat,
                    "lon": lon,
                    "now": now,
                }
            )
    return out, home, rx_alt, mast


def demo(seed: int = 1) -> dict:
    ac, home, rx_alt, mast = simulate(seed)
    res = analyse(ac, home, rx_alt, mast)
    night = res["by_hours"].get("00-06Z", {}).get("k")
    day = [v["k"] for key, v in res["by_hours"].items() if key != "00-06Z" and v.get("k")]
    res["truth"] = {"k_day": round(4 / 3, 3), "k_night": 2.0}
    res["ok"] = bool(
        night is not None
        and day
        and abs(night - 2.0) < 0.2
        and all(abs(k - 4 / 3) < 0.15 for k in day)
    )
    return res


def run(path: str, opts: dict) -> dict:
    if not opts.get("home"):
        raise SystemExit("refraction needs home=lat:lon (and alt=m above sea level, mast=m)")
    lat, lon = (float(x) for x in str(opts["home"]).split(":"))
    return analyse(
        load(path),
        (lat, lon),
        float(opts.get("alt", 400.0)),
        float(opts.get("mast", 10.0)),
        int(opts.get("max_ft", 20000)),
        int(opts.get("hours", 6)),
    )
