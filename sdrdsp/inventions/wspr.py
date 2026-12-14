"""WSPR panel: who hears you, whom you hear, and what the ionosphere did.

WSPR ("whisper") stations send their callsign, 4-character locator and
power in a 2-minute, 6 Hz wide beacon that decodes 28 dB below the noise.
Thousands of receivers report spots to WSPRnet, so a cheap receiver on
the box becomes a 24-hour propagation lab: which bands are open to which
continents, at what time, how far per watt, and how the greyline (dawn
and dusk) stretches paths.

This module reads the spots the box decodes (wsprd's or WSJT-X's
ALL_WSPR.TXT) and spots fetched from the public archive (wspr.live,
`sdrdsp hub fetch wspr`), and summarises per band: spots, stations,
farthest path, best km per watt, the hours a band was open, and how many
paths were in daylight, darkness or on the greyline. Receiving and
reporting WSPR is the whole point of the mode; uploading your own spots
is opt-in (see docs/data-sharing.md).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from ._common import rng
from .geo_radio import latlon_to_locator, locator_to_latlon, midpoint, path, sun_elevation

META = {
    "name": "wspr",
    "title": "WSPR propagation panel",
    "hardware": "Airspy R2 + SpyVerter or bladeRF + XB-200 on an HF wire; wsprd or WSJT-X; GPSDO keeps it on frequency",
    "input": "ALL_WSPR.TXT (wsprd/WSJT-X) or wspr.live rows (CSV or JSON lines)",
    "inventiveness": 3,
    "usefulness": 5,
    "difficulty": 2,
    "summary": "Bands, distances, km per watt and greyline paths from your own and archived WSPR spots",
    "references": [
        ("WSPR protocol (K1JT)", "https://wsjt.sourceforge.io/wsjtx.html"),
        ("wspr.live archive", "https://wspr.live/"),
        ("WSPRnet", "https://www.wsprnet.org/"),
    ],
}

BANDS = {
    "LF": (0.13, 0.14), "MF": (0.47, 0.48), "160m": (1.8, 2.0), "80m": (3.5, 4.0),
    "60m": (5.25, 5.45), "40m": (7.0, 7.3), "30m": (10.1, 10.15), "20m": (14.0, 14.35),
    "17m": (18.068, 18.168), "15m": (21.0, 21.45), "12m": (24.89, 24.99),
    "10m": (28.0, 29.7), "6m": (50.0, 54.0), "2m": (144.0, 148.0),
}  # fmt: skip

CALL = re.compile(r"^(?=.*\d)[A-Z0-9/]{3,12}$")
GRID = re.compile(r"^[A-R]{2}\d{2}([A-Xa-x]{2})?$")


def band(mhz: float) -> str:
    return next((b for b, (lo, hi) in BANDS.items() if lo <= mhz <= hi), "other")


def parse_all_wspr(line: str, rx_call: str = "", rx_loc: str = "") -> dict | None:
    """One decode line from wsprd or WSJT-X (tolerant of their column variants)."""
    tok = line.split()
    if len(tok) < 7 or not (re.fullmatch(r"\d{6}", tok[0]) and re.fullmatch(r"\d{4}", tok[1])):
        return None
    when = datetime.strptime(tok[0] + tok[1], "%y%m%d%H%M").replace(tzinfo=UTC).timestamp()
    snr = freq = None
    for i, t in enumerate(tok[2:], 2):
        if freq is None and re.fullmatch(r"\d{1,3}\.\d{4,7}", t) and float(t) > 0.1:
            freq = float(t)
            cands = tok[i + 1 :]
            break
        if snr is None and re.fullmatch(r"[+-]?\d{1,2}", t) and -40 <= int(t) <= 30:
            snr = int(t)
    else:
        return None
    for j in range(len(cands) - 2):
        if (
            CALL.match(cands[j])
            and GRID.match(cands[j + 1])
            and re.fullmatch(r"\d{1,2}", cands[j + 2])
        ):
            return {
                "time": when,
                "snr": snr,
                "mhz": freq,
                "tx_call": cands[j],
                "tx_loc": cands[j + 1],
                "dbm": int(cands[j + 2]),
                "rx_call": rx_call,
                "rx_loc": rx_loc,
            }
    return None


def parse_archive_row(row: dict) -> dict | None:
    """A wspr.live row (JSONEachRow or CSV with a header)."""
    try:
        f = float(row.get("frequency") or row.get("freq") or 0)
        t = row.get("time")
        when = (
            float(t)
            if isinstance(t, int | float) or str(t).replace(".", "").isdigit()
            else datetime.fromisoformat(str(t).replace("Z", "+00:00"))
            .replace(tzinfo=UTC)
            .timestamp()
        )
        return {
            "time": when,
            "snr": int(row["snr"]),
            "mhz": f / 1e6 if f > 1e5 else f,
            "tx_call": row["tx_sign"],
            "tx_loc": row["tx_loc"],
            "dbm": int(row["power"]),
            "rx_call": row.get("rx_sign", ""),
            "rx_loc": row.get("rx_loc", ""),
        }
    except (KeyError, ValueError, TypeError):
        return None


def load(path_: str | Path, rx_call: str = "", rx_loc: str = "") -> list[dict]:
    text = Path(path_).read_text()
    out: list[dict] = []
    lines = text.splitlines()
    head = lines[0] if lines else ""
    if head.startswith("time,") or ("tx_sign" in head and "," in head and not head.startswith("{")):
        import csv

        rows = csv.DictReader(lines)
        out = [s for s in map(parse_archive_row, rows) if s]
        return out
    for line in lines:
        s = None
        if line.startswith("{"):
            try:
                s = parse_archive_row(json.loads(line))
            except json.JSONDecodeError:
                s = None
        else:
            s = parse_all_wspr(line, rx_call, rx_loc)
        if s:
            out.append(s)
    return out


def light(s: dict) -> str:
    """Daylight, darkness or greyline along the path (Sun at both ends and the middle)."""
    a, b = locator_to_latlon(s["tx_loc"]), locator_to_latlon(s["rx_loc"])
    m = midpoint(*a, *b)
    el = [sun_elevation(*p, s["time"]) for p in (a, m, b)]
    if any(-12 <= e <= 6 for e in (el[0], el[2])):
        return "greyline"
    if el[1] > 0:
        return "day"
    return "night"


def summary(spots: list[dict]) -> dict:
    per: dict[str, dict] = defaultdict(lambda: {"spots": 0, "stations": set(), "hours": defaultdict(int), "light": defaultdict(int), "snr": []})  # fmt: skip
    best: dict[str, dict] = {}
    for s in spots:
        if not s.get("rx_loc"):
            continue
        b = band(s["mhz"])
        km, brg = path(s["tx_loc"], s["rx_loc"])
        s["km"], s["bearing"] = km, brg
        watts = 10 ** ((s["dbm"] - 30) / 10)
        s["km_per_w"] = km / watts
        p = per[b]
        p["spots"] += 1
        p["stations"].add(s["tx_call"])
        p["hours"][datetime.fromtimestamp(s["time"], UTC).strftime("%H")] += 1
        p["light"][light(s)] += 1
        p["snr"].append(s["snr"] if s["snr"] is not None else np.nan)
        if b not in best or km > best[b]["km"]:
            best[b] = s
        if s["km_per_w"] > best.get(b + ":kmw", {"km_per_w": -1})["km_per_w"]:
            best[b + ":kmw"] = s
    out = {}
    for b, p in sorted(
        per.items(), key=lambda kv: list(BANDS).index(kv[0]) if kv[0] in BANDS else 99
    ):
        far, kmw = best[b], best[b + ":kmw"]
        out[b] = {
            "spots": p["spots"],
            "stations": len(p["stations"]),
            "median_snr_db": float(np.nanmedian(p["snr"])) if p["snr"] else None,
            "farthest": {k: far[k] for k in ("tx_call", "tx_loc", "rx_call", "km", "dbm")},
            "best_km_per_w": {k: kmw[k] for k in ("tx_call", "km", "dbm", "km_per_w")},
            "open_hours_utc": sorted(p["hours"]),
            "light": dict(p["light"]),
        }
    return {"spots": len(spots), "bands": out}


# ------------------------------------------------------------------- simulation


def simulate(seed=1, hours=24, rx_loc="JN18", t0=1_765_670_400.0):
    """A day of spots heard at rx_loc: 20 m on daylight paths, 40 m on dark ones."""
    r = rng(seed)
    rx = locator_to_latlon(rx_loc)
    lines, truth = [], {"20m": 0, "40m": 0}
    stations = []
    for k in range(60):
        lat, lon = float(r.uniform(-50, 65)), float(r.uniform(-130, 150))
        stations.append(
            (
                f"K{k}AB" if lon < -30 else f"DL{k}XY",
                latlon_to_locator(lat, lon, 4),
                int(r.choice([23, 30, 37])),
            )
        )
    for slot in range(0, hours * 60, 2):
        t = t0 + slot * 60
        for call, loc, dbm in stations:
            a = locator_to_latlon(loc)
            day = sun_elevation(*midpoint(*a, *rx), t) > 0
            b, mhz = ("20m", 14.0971) if day else ("40m", 7.0401)
            if r.random() < 0.02:
                stamp = datetime.fromtimestamp(t, UTC).strftime("%y%m%d %H%M")
                snr = int(r.integers(-28, 0))
                f = mhz + r.uniform(0, 0.0002)
                lines.append(
                    f"{stamp} {snr:4d} {r.uniform(-1, 1):5.1f} {f:11.6f} 0  {call} {loc} {dbm}"
                )
                truth[b] += 1
    return lines, truth


def demo(seed: int = 1) -> dict:
    lines, truth = simulate(seed)
    spots = [s for s in (parse_all_wspr(ln, "N0CALL", "JN18") for ln in lines) if s]
    res = summary(spots)
    b = res["bands"]
    l20, l40 = b["20m"]["light"], b["40m"]["light"]
    res["truth"] = truth
    # the scene puts 20 m on sunlit paths and 40 m on dark ones; greyline paths can be either
    res["ok"] = bool(
        b["20m"]["spots"] == truth["20m"]
        and b["40m"]["spots"] == truth["40m"]
        and l20.get("night", 0) == 0
        and l40.get("day", 0) == 0
        and l20.get("day", 0) > 0
        and l40.get("night", 0) > 0
    )
    return res


def run(path_: str, opts: dict) -> dict:
    spots = load(path_, str(opts.get("rx_call", "")), str(opts.get("rx_loc", "")))
    return summary(spots)
