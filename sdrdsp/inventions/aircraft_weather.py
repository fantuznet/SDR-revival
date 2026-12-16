"""Airliners as weather balloons: winds and temperature aloft from Mode S.

Every aircraft landing at or overflying a nearby airport answers the radar with
Enhanced Surveillance (Mode S EHS) registers that readsb decodes: ground
speed and track (where it goes over the ground), true airspeed, Mach and
heading (where it points through the air). The difference of the two
vectors is the wind at that altitude; Mach and true airspeed together give
the speed of sound, so the air temperature: a = TAS / M, T = a^2 / (1.4 R).

Dozens of aircraft an hour give a live vertical profile of wind and
temperature overhead, like a radiosonde every few minutes, with no
balloon. The same snapshots give the receiver's coverage: the furthest
aircraft heard in each direction draws the antenna's horizon.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np

from ._common import bearing_deg, haversine_m, offset_latlon, rng

META = {
    "name": "aircraft-weather",
    "title": "Winds and temperature aloft from airliners (Mode S EHS)",
    "hardware": "The ADS-B antenna + RTL stick already running readsb",
    "input": "readsb aircraft.json snapshots (a folder, or JSON lines of snapshots)",
    "inventiveness": 5,
    "usefulness": 4,
    "difficulty": 2,
    "summary": "Live wind and temperature profile overhead from aircraft data, plus a range-by-bearing coverage plot",
    "references": [
        ("The 1090 MHz Riddle (Mode S decoding, Junzi Sun)", "https://mode-s.org/decode/"),
        ("readsb", "https://github.com/wiedehopf/readsb"),
    ],
}

KT = 0.514444  # m/s per knot
R_AIR = 287.05
GAMMA = 1.4
DECLINATION = (
    3.0  # degrees east, about right for western Switzerland in 2026 (check NOAA's calculator)
)


def wind(gs_kt, track_deg, tas_kt, heading_deg) -> tuple[float, float]:
    """Wind speed (kt) and the direction it blows FROM (deg), from the wind triangle."""
    ge, gn = gs_kt * math.sin(math.radians(track_deg)), gs_kt * math.cos(math.radians(track_deg))
    ae, an = (
        tas_kt * math.sin(math.radians(heading_deg)),
        tas_kt * math.cos(math.radians(heading_deg)),
    )
    we, wn = ge - ae, gn - an
    return math.hypot(we, wn), (math.degrees(math.atan2(we, wn)) + 180) % 360


def temperature_c(tas_kt: float, mach: float) -> float:
    a = tas_kt * KT / mach
    return a * a / (GAMMA * R_AIR) - 273.15


def isa_c(alt_ft: float) -> float:
    return max(15 - 1.98 * alt_ft / 1000, -56.5)


def _numbers(a: dict) -> dict:
    """The aircraft with only real numbers kept (a damaged snapshot has strings, lists, NaN)."""
    out = {}
    for k, v in a.items():
        if isinstance(v, bool) or not isinstance(v, int | float):
            continue
        if math.isfinite(v):
            out[k] = v
    return out


def profile(aircraft: list[dict], layer_ft: int = 4000, declination: float = DECLINATION):
    """Average wind (as a vector) and temperature per altitude layer."""
    layers: dict[int, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for a in aircraft:
        if not isinstance(a, dict):
            continue
        a = _numbers(a)
        alt = a.get("alt_baro")
        if not isinstance(alt, int | float) or alt < 2000:
            continue
        hdg = a.get("true_heading")
        if hdg is None and a.get("mag_heading") is not None:
            hdg = a["mag_heading"] + declination
        L = layers[int(alt // layer_ft) * layer_ft]
        if None not in (a.get("gs"), a.get("track"), a.get("tas"), hdg):
            spd, frm = wind(a["gs"], a["track"], a["tas"], hdg)
            L["we"].append(-spd * math.sin(math.radians(frm)))
            L["wn"].append(-spd * math.cos(math.radians(frm)))
        if a.get("tas") and a.get("mach") and a["mach"] > 0.2:
            L["t"].append(temperature_c(a["tas"], a["mach"]))
    out = []
    for base in sorted(layers):
        L = layers[base]
        row: dict = {"layer_ft": f"{base}-{base + layer_ft}", "samples": len(L["we"])}
        if L["we"]:
            we, wn = float(np.mean(L["we"])), float(np.mean(L["wn"]))
            row["wind_kt"] = math.hypot(we, wn)
            row["wind_from_deg"] = (math.degrees(math.atan2(we, wn)) + 180) % 360
        if L["t"]:
            row["temp_c"] = float(np.median(L["t"]))
            row["isa_dev_c"] = row["temp_c"] - isa_c(base + layer_ft / 2)
        out.append(row)
    return out


def coverage(aircraft: list[dict], home: tuple[float, float], sector_deg: int = 15) -> dict:
    """Furthest aircraft heard per bearing sector (km): the antenna's horizon."""
    best: dict[int, float] = {}
    for a in aircraft:
        a = _numbers(a) if isinstance(a, dict) else {}
        if a.get("lat") is None or a.get("lon") is None or abs(a["lat"]) > 90:
            continue
        d = haversine_m(*home, a["lat"], a["lon"]) / 1e3
        s = int(bearing_deg(*home, a["lat"], a["lon"]) // sector_deg) * sector_deg
        best[s] = max(best.get(s, 0.0), d)
    return {f"{k:03d}": round(v, 1) for k, v in sorted(best.items())}


def load(path: str | Path) -> list[dict]:
    """All aircraft from a folder of aircraft.json files or a JSONL of snapshots."""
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
                out.extend(a for a in ac if isinstance(a, dict))
    if not out:
        raise ValueError(f"no aircraft in {p.name}: is it readsb's aircraft.json?")
    return out


def true_wind(alt_ft):
    """Simulation truth: veering and strengthening with height."""
    return 10 + 70 * alt_ft / 36000, 230 + 40 * alt_ft / 36000


def simulate(seed=1, count=300, isa_dev=5.0):
    r = rng(seed)
    home = (46.5, 7.0)
    out = []
    for _ in range(count):
        alt = float(r.uniform(3000, 38000))
        spd, frm = true_wind(alt)
        hdg = float(r.uniform(0, 360))
        mach = float(np.clip(0.3 + alt / 50000, 0.3, 0.82))
        t_k = isa_c(alt) + isa_dev + 273.15
        tas = mach * math.sqrt(GAMMA * R_AIR * t_k) / KT
        ae, an = tas * math.sin(math.radians(hdg)), tas * math.cos(math.radians(hdg))
        we, wn = -spd * math.sin(math.radians(frm)), -spd * math.cos(math.radians(frm))
        gs, trk = math.hypot(ae + we, an + wn), math.degrees(math.atan2(ae + we, an + wn)) % 360
        dist, brg = float(r.uniform(5, 250)), float(r.uniform(0, 360))
        lat, lon = offset_latlon(
            *home,
            dist * 1e3 * math.sin(math.radians(brg)),
            dist * 1e3 * math.cos(math.radians(brg)),
        )
        out.append(
            {
                "hex": f"4b{r.integers(0, 0xFFFF):04x}",
                "alt_baro": int(round(alt / 25) * 25),
                "gs": round(gs, 1),
                "track": round(trk, 2),
                "tas": int(round(tas / 2) * 2),  # BDS 5,0 resolution: 2 kt
                "mach": round(mach / 0.004) * 0.004,  # BDS 6,0 resolution
                "mag_heading": round((hdg - DECLINATION) % 360, 1),
                "lat": lat,
                "lon": lon,
            }
        )
    return out, home


def demo(seed: int = 1) -> dict:
    ac, home = simulate(seed)
    prof = profile(ac)
    errs = []
    for row in prof:
        lo, hi = (int(x) for x in row["layer_ft"].split("-"))
        spd, _ = true_wind((lo + hi) / 2)
        errs.append(abs(row["wind_kt"] - spd))
    temp = [row["isa_dev_c"] for row in prof if "isa_dev_c" in row]
    return {
        "profile": prof,
        "coverage_km": coverage(ac, home),
        "truth": {"isa_dev_c": 5.0, "wind": "10 kt from 230 at 0 ft to 80 kt from 270 at FL360"},
        "ok": bool(max(errs) < 6 and abs(np.median(temp) - 5) < 3),
    }


def run(path: str, opts: dict) -> dict:
    ac = load(path)
    layer = int(float(opts.get("layer", 4000)))
    if layer < 100:
        raise ValueError(f"layer={layer}: give the layer thickness in feet (e.g. 4000)")
    res: dict = {"aircraft": len(ac), "profile": profile(ac, layer)}
    if opts.get("home"):
        lat, lon = str(opts["home"]).split(":")
        res["coverage_km"] = coverage(ac, (float(lat), float(lon)))
    return res
