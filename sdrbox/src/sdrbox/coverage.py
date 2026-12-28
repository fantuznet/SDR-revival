"""Antenna coverage from what the radios really heard.

Every decode that carries a position (aircraft from ADS-B, ships from AIS,
APRS stations heard directly) is a target at a known bearing and distance
from the box. Sorted into sectors around the antenna (10 degrees by
default) they show, per radio and antenna:

    range_km      the furthest target heard in each direction
    expected_km   how far the radio horizon reaches in that direction, from
                  the antenna height and the target's height (aircraft at
                  their reported altitude, ships at 10 m), shortened by the
                  terrain skyline when terrain tiles are on the box
    status        good / weak (under half this antenna's own median range:
                  something is in the way) / silent (nothing heard while
                  the neighbouring sectors hear traffic) / few / none

and from those the antenna's pattern (which way it really hears best, and
how far that is from where a directional antenna is said to point), its
gaps, how close it gets to the horizon, and plain advice. Several radios
together give a composite: the best receiver per direction, the area they
cover together, and what each one adds.

Pure Python (no numpy): sdrbox's own interpreter runs it.
"""

from __future__ import annotations

import math
import random
import statistics
from collections.abc import Iterable
from typing import Any

from .positions import aprs, heard_direct

R_EARTH_M = 6_371_000.0
K_FACTOR = 4 / 3
KR_M = K_FACTOR * R_EARTH_M
STEP_DEG = 10
FT_M = 0.3048
KINDS = ("adsb", "ais", "aprs")
MAX_KM = 800.0  # further than any line-of-sight decode here: a bad position
MIN_KM = 0.05  # the box itself (an APRS beacon of this station)
FEW = 3
WEAK = 0.5  # of the antenna's own median range
AIRCRAFT_M = 10_000.0  # cruise altitude when a sector has no altitude
SHIP_M = 10.0  # AIS antenna above the sea
APRS_M = 2.0  # APRS station above its ground

STATUS_COLOURS = {
    "good": "#1a9850",
    "weak": "#fdae61",
    "silent": "#d73027",
    "few": "#9e9e9e",
    "none": "#9e9e9e",
}
RECEIVER_COLOURS = ("#2457c5", "#d9480f", "#2b8a3e", "#ae3ec9", "#0c8599", "#e67700", "#5c7cfa")

# Antenna types the wizard offers: pattern and a typical -3 dB beamwidth.
ANTENNA_TYPES: dict[str, tuple[str, float | None, str]] = {
    "collinear": ("omni", None, "Collinear / vertical (e.g. 1090 MHz or 2 m/70 cm)"),
    "groundplane": ("omni", None, "Ground plane / quarter wave"),
    "discone": ("omni", None, "Discone (wideband)"),
    "whip": ("omni", None, "Telescopic or magnetic-base whip"),
    "dipole": ("omni", None, "Dipole (vertical: all round)"),
    "yagi": ("directional", 50.0, "Yagi"),
    "lpda": ("directional", 60.0, "Log-periodic (LPDA)"),
    "moxon": ("directional", 70.0, "Moxon / HB9CV"),
    "patch": ("directional", 70.0, "Patch / panel"),
    "helix": ("directional", 40.0, "Helix"),
    "dish": ("directional", 15.0, "Dish"),
    "other-omni": ("omni", None, "Other, all round"),
    "other-directional": ("directional", 60.0, "Other, directional"),
}
PLACES = {
    "outdoor-high": "Outdoors, above the roof line",
    "outdoor-low": "Outdoors, below the roof line (balcony, wall, garden)",
    "attic": "Attic / under the roof",
    "window": "Indoors at a window",
    "indoor": "Indoors, away from windows",
}


# ---------------------------------------------------------------- geometry


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R_EARTH_M * math.asin(min(1.0, math.sqrt(a))) / 1000


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(y, x)) % 360


def destination(lat: float, lon: float, brg: float, km: float) -> tuple[float, float]:
    d = km * 1000 / R_EARTH_M
    p1, b = math.radians(lat), math.radians(brg)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = math.radians(lon) + math.atan2(
        math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2)
    )
    return round(math.degrees(p2), 5), round((math.degrees(l2) + 540) % 360 - 180, 5)


def angle_diff(a: float, b: float) -> float:
    """a - b folded into -180..180."""
    return (a - b + 180) % 360 - 180


def horizon_km(agl_m: float, target_m: float) -> float:
    """Smooth-earth radio horizon (4/3 earth) between two heights above the surface."""
    return (math.sqrt(2 * KR_M * max(agl_m, 0.0)) + math.sqrt(2 * KR_M * max(target_m, 0.0))) / 1000


def reach_km(skyline_deg: float, rise_m: float) -> float:
    """How far a target rise_m above the antenna is seen over a skyline at
    skyline_deg elevation (4/3 earth): where the target's elevation angle,
    rise/d - d/(2kR), falls to the skyline's."""
    th = math.radians(skyline_deg)
    disc = th * th + 2 * rise_m / KR_M
    if disc <= 0:
        return 0.0
    return max(0.0, KR_M * (-th + math.sqrt(disc)) / 1000)


def sector_of(brg: float, step: int = STEP_DEG) -> int:
    return int(brg // step) % (360 // step)


def compass(deg: float) -> str:
    names = (
        "N",
        "NNE",
        "NE",
        "ENE",
        "E",
        "ESE",
        "SE",
        "SSE",
        "S",
        "SSW",
        "SW",
        "WSW",
        "W",
        "WNW",
        "NW",
        "NNW",
    )
    return names[int((deg % 360) / 22.5 + 0.5) % 16]


# ---------------------------------------------------------------- antennas


PATH_FIELDS = ("input", "feed", "filter", "gain_db", "calibration")
MAX_PATHS = 64


def receive_path(raw: Any) -> dict:
    """Operator notes about one receive path. Never interpreted as device settings."""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > len(PATH_FIELDS) or set(raw) - set(PATH_FIELDS):
        raise ValueError("receive_path accepts input, feed, filter, gain_db and calibration")
    path = {}
    for key in PATH_FIELDS:
        value = raw.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, str) and (len(value) > 64 or not value.isprintable()):
            raise ValueError(f"receive path {key} must be up to 64 printable characters")
        if key == "gain_db":
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                raise ValueError("receive path gain must be a number")
            try:
                gain = float(value)
            except (ValueError, OverflowError):
                raise ValueError("receive path gain must be a number") from None
            if not -120 <= gain <= 120:
                raise ValueError("receive path gain must be between -120 and 120 dB")
            path[key] = gain
        else:
            if not isinstance(value, str):
                raise ValueError(f"receive path {key} must be text")
            if value.strip():
                path[key] = value.strip()
    return path


def path_changes(a: dict, b: dict) -> list[str]:
    return [k for k in PATH_FIELDS if a.get(k) != b.get(k)]


def antenna(raw: Any) -> dict:
    """A wizard answer about one antenna, checked and completed; ValueError if wrong."""
    raw = raw if isinstance(raw, dict) else {}
    kind = str(raw.get("type") or "other-omni")
    if kind not in ANTENNA_TYPES:
        raise ValueError(f"antenna type must be one of {', '.join(ANTENNA_TYPES)}")
    pattern, beam, _ = ANTENNA_TYPES[kind]

    def num(key, lo, hi, default):
        v = raw.get(key)
        if v in (None, ""):
            return default
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be a number") from None
        if not lo <= f <= hi:
            raise ValueError(f"{key} must be between {lo:g} and {hi:g}")
        return f

    height = num("height_m", 0, 500, 5.0)
    heading = num("heading", 0, 360, None)
    if pattern == "directional" and heading is None:
        raise ValueError(f"a {kind} points somewhere: give its heading (degrees from north)")
    place = str(raw.get("place") or "outdoor-high")
    if place not in PLACES:
        raise ValueError(f"place must be one of {', '.join(PLACES)}")
    return {
        "type": kind,
        "pattern": pattern,
        "heading": None if pattern == "omni" else heading % 360,
        "beamwidth": num("beamwidth", 5, 180, beam) if pattern == "directional" else None,
        "height_m": height,
        "place": place,
        "label": str(raw.get("label") or ANTENNA_TYPES[kind][2])[:80],
        **({"receive_path": path} if (path := receive_path(raw.get("receive_path"))) else {}),
    }


# ---------------------------------------------------------------- observations


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def position(kind: str, data: dict) -> dict | None:
    """lat, lon, alt_m (None when unknown), rssi and direct from one stored decode."""
    if kind == "aprs" and (read := aprs(data)):
        # Packets from before the Mic-E fix are stored with a wrong place: read them again.
        data = {**data, "lat": read["lat"], "lon": read["lon"]}
    lat, lon = _num(data.get("lat")), _num(data.get("lon"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None  # AIS sends 91/181 for "not available"
    if lat == 0 and lon == 0:
        return None
    out: dict[str, Any] = {"lat": lat, "lon": lon, "alt_m": None, "rssi": None, "direct": True}
    if kind == "adsb":
        alt = data.get("alt_geom", data.get("alt_baro"))
        out["alt_m"] = 0.0 if alt == "ground" else (_num(alt) or 0.0) * FT_M or None
        out["rssi"] = _num(data.get("rssi"))
    # A relayed position (digipeater, AIS repeater, TIS-B, MLAT) may be far
    # beyond this antenna's reach.
    out["direct"] = heard_direct(kind, data)
    return out


def observations(items: Iterable[dict], kinds: Iterable[str] = KINDS) -> list[dict]:
    """Positioned targets from message-store items (Store.search()["items"])."""
    want = set(kinds)
    out = []
    for m in items:
        kind = m.get("kind")
        if kind not in want:
            continue
        pos = position(kind, m.get("data") or {})
        if pos is None:
            continue
        pos.update(
            station=m.get("station"),
            kind=kind,
            ident=str(m.get("ident") or m.get("label") or ""),
            ts=m.get("time"),
        )
        out.append(pos)
    return out


# ---------------------------------------------------------------- analysis


def _expected(
    kind: str,
    alts: list[float],
    ant: dict,
    ground_m: float,
    skyline_deg: float | None,
) -> float | None:
    """Line-of-sight reach for this sector's targets, km (None for APRS)."""
    if kind == "aprs":
        return None
    if kind == "adsb":
        alts = sorted(a for a in alts if a is not None and a > 0)
        # The high ones set the reach: the 90th percentile, not one odd report.
        target = alts[int(0.9 * (len(alts) - 1))] if alts else AIRCRAFT_M
    else:
        target = SHIP_M
    agl = ant["height_m"]
    if skyline_deg is None:
        rise = target - ground_m if kind == "adsb" else target
        return round(horizon_km(agl, rise), 1)
    # Absolute heights: aircraft altitudes are above sea level, ships at sea.
    return round(reach_km(skyline_deg, target - (ground_m + agl)), 1)


def _merge_runs(flags: list[bool]) -> list[tuple[int, int]]:
    """(first, last) index of each run of True, wrapping round north."""
    n = len(flags)
    if all(flags):
        return [(0, n - 1)]
    start = next(i for i in range(n) if not flags[i])
    runs, cur = [], None
    for k in range(1, n + 1):
        i = (start + k) % n
        if flags[i]:
            cur = (i, i) if cur is None else (cur[0], i)
        elif cur is not None:
            runs.append(cur)
            cur = None
    return runs


def _sector_range(first: int, last: int, step: int) -> str:
    return f"{first * step}-{(last + 1) * step}°"


def analyse_receiver(
    device: str,
    obs: list[dict],
    home: tuple[float, float],
    ant: dict,
    step: int = STEP_DEG,
    ground_m: float = 0.0,
    skyline: list[float] | None = None,
) -> dict:
    """Sectors, pattern, gaps and advice for one radio + antenna.

    skyline: terrain horizon elevation (degrees) per sector, or None."""
    n = 360 // step
    sec = [
        {
            "n": 0,
            "idents": set(),
            "range_km": None,
            "far": None,
            "rssi": [],
            "alts": [],
            "kinds": {},
        }
        for _ in range(n)
    ]
    kinds: dict[str, int] = {}
    relayed = 0
    for o in obs:
        if not o.get("direct", True):
            relayed += 1
            continue
        d = distance_km(home[0], home[1], o["lat"], o["lon"])
        if not MIN_KM <= d <= MAX_KM:
            continue
        s = sec[sector_of(bearing_deg(home[0], home[1], o["lat"], o["lon"]), step)]
        s["n"] += 1
        s["idents"].add((o["kind"], o.get("ident")))
        s["kinds"][o["kind"]] = s["kinds"].get(o["kind"], 0) + 1
        kinds[o["kind"]] = kinds.get(o["kind"], 0) + 1
        if s["range_km"] is None or d > s["range_km"]:
            s["range_km"] = d
            s["far"] = {
                "lat": o["lat"],
                "lon": o["lon"],
                "kind": o["kind"],
                "ident": o.get("ident"),
            }
        if o.get("rssi") is not None:
            s["rssi"].append(o["rssi"])
        if o["kind"] == "adsb":
            s["alts"].append(o.get("alt_m"))
    main_kind = max(kinds, key=kinds.get) if kinds else None
    # A single aircraft can report many times while crossing one sector.
    # Keep its range, but do not mistake repetitions for independent targets.
    populated = [s["range_km"] for s in sec if len(s["idents"]) >= FEW]
    median = statistics.median(populated) if populated else None
    uniform = main_kind == "adsb"  # aircraft are everywhere; ships and APRS are not
    sectors = []
    for i, s in enumerate(sec):
        kind = max(s["kinds"], key=s["kinds"].get) if s["kinds"] else main_kind
        sky = skyline[i] if skyline else None
        expected = _expected(kind, s["alts"], ant, ground_m, sky) if kind else None
        near = [len(sec[(i + k) % n]["idents"]) >= FEW for k in (-2, -1, 1, 2)]
        if s["n"] == 0:
            status = "silent" if uniform and sum(near) >= 3 else "none"
        elif len(s["idents"]) < FEW:
            status = "few"
        elif median and s["range_km"] < WEAK * median:
            status = "weak"
        else:
            status = "good"
        rng = None if s["range_km"] is None else round(s["range_km"], 1)
        sectors.append(
            {
                "from_deg": i * step,
                "to_deg": (i + 1) * step,
                "n": s["n"],
                "targets": len(s["idents"]),
                "range_km": rng,
                "expected_km": expected,
                "horizon_pct": round(100 * rng / expected) if rng and expected else None,
                "rssi_median": round(statistics.median(s["rssi"]), 1) if s["rssi"] else None,
                "skyline_deg": None if sky is None else round(sky, 2),
                "status": status,
                "far": s["far"],
            }
        )
    area = sum(0.5 * (s["range_km"] or 0) ** 2 * math.radians(step) for s in sectors)
    out = {
        "device": device,
        "antenna": ant,
        "kinds": kinds,
        "targets": len({t for s in sec for t in s["idents"]}),
        "decodes": sum(kinds.values()),
        "relayed_skipped": relayed,
        "furthest_km": max((s["range_km"] or 0 for s in sectors), default=0) or None,
        "median_km": None if median is None else round(median, 1),
        "area_km2": round(area),
        "sectors": sectors,
        "gaps": [],
        "pattern": None,
        "advice": [],
        "verdict": "no data",
    }
    if not kinds:
        out["advice"].append(
            "Nothing with a position was decoded on this radio: check that its decoder ran "
            "(Stations), the antenna is connected, and there was traffic to hear."
        )
        return out
    if not populated:
        out["advice"].append(
            f"Too few distinct targets for an antenna verdict. Listen longer until at least "
            f"{FEW} targets have been heard in a sector."
        )
        if relayed:
            out["advice"].append(
                f"Skipped {relayed} relayed positions (digipeater, repeater, TIS-B or MLAT)."
            )
        return out
    out["pattern"] = _pattern(sectors, ant, step)
    gaps = _gaps(sectors, step)
    if ant["pattern"] == "directional":
        # Behind and beside a beam antenna short range is the point, not a gap.
        half = ant["beamwidth"] or 60

        def in_beam(g):
            mid = g["from_deg"] + ((g["to_deg"] - g["from_deg"]) % 360) / 2
            return abs(angle_diff(mid, ant["heading"])) <= half

        gaps = [g for g in gaps if in_beam(g)]
    out["gaps"] = gaps
    out["verdict"], out["advice"] = _advice(out, ant, main_kind, ground_m, skyline is not None)
    return out


def _pattern(sectors: list[dict], ant: dict, step: int) -> dict:
    """Which way the antenna hears best, measured from the ranges."""
    x = y = total = 0.0
    for s in sectors:
        r = s["range_km"] or 0.0
        a = math.radians(s["from_deg"] + step / 2)
        x += r * math.sin(a)
        y += r * math.cos(a)
        total += r
    heading = math.degrees(math.atan2(x, y)) % 360 if total else None
    lean = math.hypot(x, y) / total if total else 0.0

    def mean_within(centre: float) -> float:
        vals = [
            s["range_km"] or 0.0
            for s in sectors
            if abs(angle_diff(s["from_deg"] + step / 2, centre)) <= 45
        ]
        return sum(vals) / len(vals) if vals else 0.0

    front = mean_within(heading) if heading is not None else 0.0
    back = mean_within((heading + 180) % 360) if heading is not None else 0.0
    out = {
        "heading_deg": None if heading is None else round(heading),
        "lean": round(lean, 2),  # 0 = the same all round, 1 = one direction only
        "front_back": None if not back else round(front / back, 1),
        "declared_heading": ant.get("heading"),
        "offset_deg": None,
    }
    if ant["pattern"] == "directional" and heading is not None and ant.get("heading") is not None:
        out["offset_deg"] = round(angle_diff(heading, ant["heading"]))
    return out


def _gaps(sectors: list[dict], step: int) -> list[dict]:
    runs = _merge_runs([s["status"] in ("weak", "silent") for s in sectors])
    out = []
    for a, b in runs:
        idx = [i % len(sectors) for i in range(a, b + 1 if b >= a else b + 1 + len(sectors))]
        part = [sectors[i] for i in idx]
        sky = [s["skyline_deg"] for s in part if s["skyline_deg"] is not None]
        out.append(
            {
                "from_deg": sectors[a]["from_deg"],
                "to_deg": sectors[b]["to_deg"],
                "label": _sector_range(a, b, step),
                "status": "silent" if all(s["status"] == "silent" for s in part) else "weak",
                "toward": compass(sectors[a]["from_deg"] + len(part) * step / 2),
                "skyline_deg": max(sky) if sky else None,
            }
        )
    return out


def _advice(r: dict, ant: dict, kind: str, ground_m: float, terrain: bool) -> tuple[str, list[str]]:
    tips: list[str] = []
    sectors = r["sectors"]
    pat = r["pattern"] or {}
    uniform = kind == "adsb"  # aircraft are all round; ships and APRS stations are not
    if ant["pattern"] == "directional" and pat.get("heading_deg") is not None:
        aim = pat["heading_deg"]
        half = (ant["beamwidth"] or 60) / 2
        look = [s for s in sectors if abs(angle_diff(s["from_deg"] + 5, aim)) <= half]
    else:
        look = [s for s in sectors if s["status"] == "good"]
    pct = [s["horizon_pct"] for s in look if s["horizon_pct"]]
    reach = statistics.median(pct) if pct else None
    if (
        uniform
        and pat.get("offset_deg") is not None
        and abs(pat["offset_deg"]) > max(15, (ant["beamwidth"] or 60) / 3)
    ):
        side = "right (clockwise)" if pat["offset_deg"] > 0 else "left (anticlockwise)"
        tips.append(
            f"The antenna hears best toward {pat['heading_deg']}° ({compass(pat['heading_deg'])}), "
            f"{abs(pat['offset_deg'])}° {side} of the {ant['heading']:g}° you gave: the compass "
            "reading is off, the antenna has turned, or a reflection dominates."
        )
    if (
        uniform
        and ant["pattern"] == "omni"
        and pat.get("lean", 0) > 0.35
        and pat.get("heading_deg") is not None
    ):
        fb = f"about {pat['front_back']:g}x" if pat.get("front_back") else "much"
        tips.append(
            f"This all-round antenna behaves like a directional one: it hears best toward "
            f"{compass(pat['heading_deg'])} ({pat['heading_deg']}°), {fb} further than the "
            "opposite side. Something next to it (mast, wall, roof, a metal gutter) shadows "
            "the other side."
        )
    if (
        uniform
        and ant["pattern"] == "directional"
        and pat.get("front_back")
        and pat["front_back"] < 1.5
    ):
        tips.append(
            "Front and back reach about the same distance: for a directional antenna that "
            "points to strong reflections or to a wrong heading in the answers."
        )
    for g in r["gaps"]:
        what = "nothing heard" if g["status"] == "silent" else "much shorter than elsewhere"
        if terrain and g["skyline_deg"] is not None and g["skyline_deg"] > 0.5:
            cause = (
                f"the terrain rises to {g['skyline_deg']:.1f}° there: hills, which a higher "
                "antenna only partly clears"
            )
        elif ant["pattern"] == "directional":
            cause = "outside the beam, as expected for a directional antenna"
        else:
            cause = "probably a building, the roof, a mast or a tree close to the antenna"
        tips.append(f"{g['label']} ({g['toward']}): {what}; {cause}.")
    if kind == "adsb" and reach is not None:
        if reach < 40:
            tips.append(
                f"Aircraft are heard to only {reach:.0f} % of the radio horizon even in the good "
                "directions: the whole chain is short, not one direction. Check the cable (loss "
                "at 1090 MHz), the gain (Gain panel), an LNA with a 1090 MHz filter, and that the "
                "antenna is made for 1090 MHz."
            )
        elif reach >= 75:
            tips.append(
                f"In the good directions aircraft are heard to {reach:.0f} % of the radio "
                "horizon: geometry, not the radio, limits the range there."
            )
    if ant["place"] in ("indoor", "window", "attic") and (r["gaps"] or (reach or 100) < 60):
        tips.append(
            f"The antenna is {PLACES[ant['place']].lower()}: walls, roof tiles and coated "
            "windows cost several dB. Outdoors above the roof line usually opens the gaps."
        )
    if r["gaps"] and ant["height_m"] < 8 and kind == "adsb":
        tips.append(
            f"For aircraft the horizon hardly depends on the antenna height ("
            f"{horizon_km(ant['height_m'], AIRCRAFT_M - ground_m):.0f} km at "
            f"{ant['height_m']:g} m), but a gap next to the antenna closes once it is above the "
            "obstacle: a few metres higher, clear of the roof, is the usual fix."
        )
    if kind == "ais":
        tall = ant["height_m"] + 5
        tips.append(
            f"Ships (antenna ~{SHIP_M:g} m) are over the horizon beyond "
            f"{horizon_km(ant['height_m'], SHIP_M):.0f} km with the antenna at "
            f"{ant['height_m']:g} m; at {tall:g} m it is {horizon_km(tall, SHIP_M):.0f} km. "
            "For AIS, height is range. Directions without water have no ships: not a gap."
        )
    if r["relayed_skipped"]:
        tips.append(
            f"{r['relayed_skipped']} positions were relayed (APRS digipeater or gateway, AIS "
            "repeater, TIS-B, MLAT) and left out: they say where the sender is, not how far "
            "this antenna reaches."
        )
    width = sectors[0]["to_deg"] - sectors[0]["from_deg"]
    bad = sum(((g["to_deg"] - g["from_deg"]) % 360 or 360) // width for g in r["gaps"])
    known = sum(1 for s in sectors if s["status"] not in ("none", "few"))
    if not known:
        verdict = "no data"
    elif bad == 0 and (reach is None or reach >= 40):
        verdict = "good"
    elif bad <= known // 4:
        verdict = "fair"
    else:
        verdict = "poor"
    return verdict, tips


def polygon(home: tuple[float, float], ranges: list[float | None], step: int) -> list[list[float]]:
    """A ring through the furthest target of each sector (the box where none)."""
    ring = []
    for i, r in enumerate(ranges):
        for frac in (0.25, 0.75):  # two points per sector keep the outline round
            lat, lon = destination(home[0], home[1], (i + frac) * step, r or 0.0)
            ring.append([lat, lon])
    ring.append(ring[0])
    return ring


def composite(receivers: list[dict], home: tuple[float, float], step: int = STEP_DEG) -> dict:
    """Best receiver per direction, the area together, what each one adds."""
    n = 360 // step
    order = ("good", "weak", "few", "silent", "none")
    sectors, wins = [], {r["device"]: 0 for r in receivers}
    for i in range(n):
        best, rng, status = None, None, "none"
        for r in receivers:
            s = r["sectors"][i]
            if order.index(s["status"]) < order.index(status):
                status = s["status"]
            if s["range_km"] and (rng is None or s["range_km"] > rng):
                best, rng = r["device"], s["range_km"]
        if best:
            wins[best] += 1
        sectors.append(
            {
                "from_deg": i * step,
                "to_deg": (i + 1) * step,
                "best": best,
                "range_km": rng,
                "status": status,
            }
        )
    area = round(sum(0.5 * (s["range_km"] or 0) ** 2 * math.radians(step) for s in sectors))
    tips = []
    single = max(receivers, key=lambda r: r["area_km2"], default=None)
    if single and len(receivers) > 1 and single["area_km2"]:
        gain = 100 * (area - single["area_km2"]) / single["area_km2"]
        tips.append(
            f"Together the radios cover {area:,} km²; the best one alone ({single['device']}) "
            f"{single['area_km2']:,} km² (+{gain:.0f} % from the others)."
        )
        for r in receivers:
            if r is single:
                continue
            mine = [s for s in sectors if s["best"] == r["device"]]
            if not mine:
                tips.append(
                    f"{r['device']} is never the furthest in any direction: as a second antenna "
                    "for the same traffic it adds little where it is now."
                )
                continue
            runs = _merge_runs([s["best"] == r["device"] for s in sectors])
            where = ", ".join(_sector_range(a, b, step) for a, b in runs[:4])
            tips.append(f"{r['device']} reaches furthest toward {where}.")
    return {
        "sectors": sectors,
        "area_km2": area,
        "wins": wins,
        "polygon": polygon(home, [s["range_km"] for s in sectors], step),
        "advice": tips,
    }


def compare(now: dict, before: dict) -> dict:
    """Per radio: how coverage changed since an earlier survey."""
    old = {r["device"]: r for r in before.get("receivers", [])}
    rows = []
    for r in now.get("receivers", []):
        o = old.get(r["device"])
        # Never rate the same radio's AIS range against e.g. its ADS-B range.
        if not o or not o.get("area_km2") or o["kinds"].keys() != r["kinds"].keys():
            continue
        better = worse = 0
        for s, t in zip(r["sectors"], o["sectors"], strict=False):
            a, b = s["range_km"] or 0, t["range_km"] or 0
            if a > 1.2 * b + 1:
                better += 1
            elif b > 1.2 * a + 1:
                worse += 1
        keys = ("type", "heading", "beamwidth", "height_m", "place", "label")
        changed = [
            k for k in keys if (r.get("antenna") or {}).get(k) != (o.get("antenna") or {}).get(k)
        ]
        rows.append(
            {
                "device": r["device"],
                "area_before": o["area_km2"],
                "area_after": r["area_km2"],
                "change_pct": round(100 * (r["area_km2"] - o["area_km2"]) / o["area_km2"]),
                "sectors_better": better,
                "sectors_worse": worse,
                "antenna_changed": changed,
                "path_changed": path_changes(
                    (o.get("antenna") or {}).get("receive_path", {}),
                    (r.get("antenna") or {}).get("receive_path", {}),
                ),
                "ranges_before": [t["range_km"] for t in o["sectors"]],
            }
        )
    return {
        "with": before.get("id"),
        "name": before.get("name"),
        "finished": before.get("finished"),
        "receivers": rows,
    }


def noise_advice(noise: dict[str, list[dict]], paths: dict | None = None) -> list[str]:
    """Plain words about the band noise checks: overload, and the same band on two antennas."""
    tips = []
    by_band: dict[tuple, list] = {}
    for device, rows in noise.items():
        path = (paths or {}).get(device, {})
        chain = tuple(path.get(k) for k in PATH_FIELDS)
        for row in rows:
            if row.get("error"):
                continue
            band = tuple(row["band"])
            if row.get("clip_pct", 0) >= 0.01:
                tips.append(
                    f"{device}: samples clip in {band[0] / 1e6:g}-{band[1] / 1e6:g} MHz at gain "
                    f"{row['gain']:g}: a strong nearby signal overloads it. Lower the gain or add a band filter."
                )
                continue
            if row.get("adc_limited"):
                tips.append(
                    f"{device}: the noise floor in {band[0] / 1e6:g}-{band[1] / 1e6:g} MHz at gain "
                    f"{row['gain']:g} is the radio itself (its 8-bit steps), not the antenna. "
                    "Signals above it still count. Only a higher gain can show the antenna's noise."
                )
                continue
            # Distribution of gain between stages and bandwidth per FFT bin
            # can shift the floor even at the same overall gain and sample rate.
            key = (
                band,
                row.get("driver"),
                row.get("gain"),
                row.get("gain_stages"),
                row.get("rate"),
                row.get("bins"),
                row.get("bias_tee"),
                chain,
            )
            by_band.setdefault(key, []).append((device, row))
    for (band, *_), rows in by_band.items():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda x: x[1]["floor_db"])
        (qd, q), (nd, nz) = rows[0], rows[-1]
        if nz["floor_db"] - q["floor_db"] >= 6:
            tips.append(
                f"{band[0] / 1e6:g}-{band[1] / 1e6:g} MHz: {nd}'s antenna brings "
                f"{nz['floor_db'] - q['floor_db']:.0f} dB more noise than {qd}'s on the same kind of "
                "radio: a local noise source near it, or more antenna gain toward one."
            )
    return tips


def analyse(
    obs: list[dict],
    home: tuple[float, float],
    receivers: dict[str, dict],
    station_device: dict[str, str],
    step: int = STEP_DEG,
    ground_m: float = 0.0,
    skylines: dict[float, list[float]] | None = None,
    skies: dict[str, tuple[dict, list[dict]]] | None = None,
) -> dict:
    """The whole survey: one entry per receiver plus the composite.

    receivers: device -> antenna (as antenna() returns); station_device: which
    radio each station ran on; skylines: antenna height -> skyline per sector;
    skies: device -> (antenna, GPS snapshots) for the sky view."""
    by_dev: dict[str, list[dict]] = {d: [] for d in receivers}
    for o in obs:
        dev = station_device.get(o.get("station") or "")
        if dev in by_dev:
            by_dev[dev].append(o)
    out = []
    for k, (dev, ant) in enumerate(receivers.items()):
        sky = (skylines or {}).get(float(ant["height_m"]))
        r = analyse_receiver(dev, by_dev[dev], home, ant, step, ground_m, sky)
        r["colour"] = RECEIVER_COLOURS[k % len(RECEIVER_COLOURS)]
        r["polygon"] = polygon(home, [s["range_km"] for s in r["sectors"]], step)
        out.append(r)
    with_data = [r for r in out if r["decodes"]]
    sky = []
    for k, (dev, (ant, snaps)) in enumerate((skies or {}).items(), start=len(out)):
        v = sky_view(dev, snaps, ant)
        v["colour"] = RECEIVER_COLOURS[k % len(RECEIVER_COLOURS)]
        sky.append(v)
    return {
        "home": {"lat": home[0], "lon": home[1]},
        "step_deg": step,
        "ground_m": ground_m,
        "terrain": bool(skylines),
        "receivers": out,
        "composite": composite(with_data or out, home, step) if out else None,
        "sky": sky,
    }


def layer(result: dict) -> dict:
    """The small form other maps draw (GET /api/survey/layer)."""
    return {
        "id": result.get("id"),
        "name": result.get("name"),
        "finished": result.get("finished"),
        "home": result["home"],
        "step_deg": result["step_deg"],
        "receivers": [
            {
                "device": r["device"],
                "antenna": r["antenna"]["label"],
                "colour": r["colour"],
                "ranges_km": [s["range_km"] for s in r["sectors"]],
                "polygon": r["polygon"],
            }
            for r in result["receivers"]
        ],
        "composite": {
            "polygon": (result.get("composite") or {}).get("polygon", []),
            "sectors": [
                {k: s[k] for k in ("from_deg", "to_deg", "status", "best", "range_km")}
                for s in (result.get("composite") or {}).get("sectors", [])
            ],
        },
        "status_colours": STATUS_COLOURS,
    }


# ---------------------------------------------------------------- GPS sky view

SKY_STEP = 30  # satellites are few: 12 sectors of the sky, not 36
SKY_MIN_EL = 5.0
SKY_LOW_EL = 30.0  # "low in the sky": where buildings and roofs hide satellites
SKY_HEIGHTS = (10.0, 15.0, 30.0, 45.0)  # satellites between two of these compare
SKY_TOGETHER = 3.0  # snapshots of one satellite are heard or missed together
SURE = 2.0  # standard deviations below what is expected, to call a direction weak


def fair_shares(grid: list[list[list[int]]], enough: int,
                together: float = 1.0) -> dict[int, tuple[float, float]]:  # fmt: skip
    """{direction: (share heard as if everywhere the same had flown, how far below the
    expected one it is in standard deviations)}, from [heard, due] by direction and height.

    Every antenna hears low satellites worse, and at 46 degrees north there are only low ones
    in the north. So each direction is measured by what the others hear at the same height.
    One that has nothing to be compared with is left out."""
    all_due = sum(d for row in grid for _, d in row)
    if not all_due:
        return {}
    overall = sum(h for row in grid for h, _ in row) / all_due
    whole = [[sum(row[b][k] for row in grid) for k in (0, 1)] for b in range(len(grid[0]))]
    out = {}
    for i, row in enumerate(grid):
        got = due = 0
        expected = spread = 0.0
        for (heard, here), (h, d) in zip(row, whole, strict=True):
            others = d - here
            if not here or others < enough:
                continue
            p = (h - heard) / others
            got, due, expected = got + heard, due + here, expected + here * p
            spread += here * p * (1 - p) * (1 + here / others)
        if due >= enough and expected > 0:
            below = (expected - got) / math.sqrt(max(spread * together, 1e-9))
            out[i] = (overall * got / expected, below)
    return out


def sky_view(device: str, snapshots: list[dict], ant: dict, step: int = SKY_STEP) -> dict:
    """Which part of the sky an antenna sees, from GPS snapshots.

    Each snapshot (sdrbox gps results) lists the satellites above the
    horizon from the ephemeris with azimuth, elevation and whether this
    radio heard them. A direction where satellites low in the sky keep
    going unheard is a blocked view (building, roof, window frame)."""
    n = 360 // step
    sec = [{"up": 0, "heard": 0, "low_up": 0, "low_heard": 0, "lowest": None} for _ in range(n)]
    grid = [[[0, 0] for _ in range(len(SKY_HEIGHTS) + 1)] for _ in range(n)]
    points, used = [], 0
    for snap in snapshots:
        sky = snap.get("sky") or []
        if not sky:
            continue
        used += 1
        for sat in sky:
            el, az = _num(sat.get("elevation")), _num(sat.get("azimuth"))
            if el is None or az is None or el < SKY_MIN_EL:
                continue
            heard = bool(sat.get("heard"))
            s = sec[sector_of(az, step)]
            s["up"] += 1
            s["heard"] += heard
            g = grid[sector_of(az, step)][sum(el >= top for top in SKY_HEIGHTS)]
            g[0] += heard
            g[1] += 1
            if el < SKY_LOW_EL:
                s["low_up"] += 1
                s["low_heard"] += heard
            if heard and (s["lowest"] is None or el < s["lowest"]):
                s["lowest"] = round(el, 1)
            if len(points) < 600:
                points.append({"az": round(az, 1) % 360, "el": round(el, 1), "heard": heard})
    # In Europe the satellites in the north all stand low, where every antenna hears worse. A
    # direction that does as well as the others at the same height is not blocked.
    alike = fair_shares(grid, FEW, SKY_TOGETHER)
    good = sum(s["heard"] for s in sec) >= 0.6 * sum(s["up"] for s in sec)
    sectors = []
    for i, s in enumerate(sec):
        share = s["heard"] / s["up"] if s["up"] else None
        if s["up"] == 0:
            status = "none"
        elif s["up"] < FEW:
            status = "few"
        elif share >= 0.6:
            status = "good"
        elif good and i in alike and alike[i][1] < SURE:
            status = "few"  # it says nothing about that side
        elif share >= 0.25:
            status = "weak"
        else:
            status = "silent"
        sectors.append(
            {
                "from_deg": i * step,
                "to_deg": (i + 1) * step,
                "up": s["up"],
                "heard": s["heard"],
                "heard_pct": None if share is None else round(100 * share),
                "low_heard_pct": round(100 * s["low_heard"] / s["low_up"]) if s["low_up"] else None,
                "lowest_heard_el": s["lowest"],
                "status": status,
            }
        )
    up = sum(s["up"] for s in sec)
    heard = sum(s["heard"] for s in sec)
    out = {
        "device": device,
        "probe": "gps",
        "antenna": ant,
        "snapshots": used,
        "sightings": up,
        "heard": heard,
        "heard_pct": round(100 * heard / up) if up else None,
        "sky_step_deg": step,
        "sky_sectors": sectors,
        "sky": points,
        "gaps": [],
        "advice": [],
        "verdict": "no data",
        # The same keys as a range receiver, so lists and summaries read both.
        "kinds": {"gps": heard} if up else {},
        "decodes": heard,
        "targets": up,
        "area_km2": 0,
        "furthest_km": None,
        "median_km": None,
        "polygon": [],
        "pattern": None,
    }
    tips = out["advice"]
    if not used:
        tips.append(
            "No GPS snapshot with a sky came back: the sky needs the satellites' orbits "
            "(ephemeris), which the first position fix brings. In the GPS panel press "
            "'Fix' once (needs GNSS-SDR), then survey again. An active GPS antenna also "
            "needs its bias tee (gps: bias_tee: in the stations file)."
        )
        return out
    if not heard:
        tips.append(
            "Satellites were up but none was heard: no GPS signal reaches the radio. Check the "
            "antenna is made for 1575 MHz, the bias tee for an active antenna, and the cable."
        )
        out["verdict"] = "poor"
        return out
    for a, b in _merge_runs([s["status"] in ("weak", "silent") for s in sectors]):
        part = [sectors[i % n] for i in range(a, b + 1 if b >= a else b + 1 + n)]
        mid = sectors[a]["from_deg"] + len(part) * step / 2
        lows = [s["lowest_heard_el"] for s in part if s["lowest_heard_el"] is not None]
        gap = {
            "from_deg": sectors[a]["from_deg"],
            "to_deg": sectors[b]["to_deg"],
            "label": _sector_range(a, b, step),
            "status": "silent" if all(s["status"] == "silent" for s in part) else "weak",
            "toward": compass(mid),
            "lowest_heard_el": min(lows) if lows else None,
        }
        out["gaps"].append(gap)
        above = f" (only above {gap['lowest_heard_el']:g}°)" if gap["lowest_heard_el"] else ""
        tips.append(
            f"Sky {gap['label']} ({gap['toward']}): satellites there are mostly not heard{above}. "
            "The view is blocked that way: a wall, the roof, a window frame or a hill."
        )
    low = [s["low_heard_pct"] for s in sectors if s["low_heard_pct"] is not None]
    high_up = sum(1 for p in points if p["el"] >= SKY_LOW_EL)
    high_heard = sum(1 for p in points if p["el"] >= SKY_LOW_EL and p["heard"])
    if low and high_up and statistics.mean(low) < 40 and high_heard / high_up >= 0.6:
        tips.append(
            "High satellites are heard but low ones mostly not, all round: the antenna sees "
            "a narrow patch of sky. Higher, or away from walls, it would see more of it."
        )
    if ant["place"] in ("indoor", "window", "attic") and out["heard_pct"] < 60:
        tips.append(
            f"The antenna is {PLACES[ant['place']].lower()}: GPS at 1575 MHz goes poorly through "
            "roofs and coated glass. Outdoors with an open sky it hears far more satellites."
        )
    bad = sum(
        len(
            range(
                g["from_deg"],
                g["to_deg"] if g["to_deg"] > g["from_deg"] else g["to_deg"] + 360,
                step,
            )
        )
        for g in out["gaps"]
    )
    known = sum(1 for s in sectors if s["status"] not in ("none", "few"))
    if out["heard_pct"] >= 70 and not bad:
        out["verdict"] = "good"
    elif bad <= max(1, known // 4) and out["heard_pct"] >= 40:
        out["verdict"] = "fair"
    else:
        out["verdict"] = "poor"
    if out["verdict"] == "good":
        tips.append(
            f"Open sky: {out['heard_pct']} % of the satellites above {SKY_MIN_EL:g}° were heard."
        )
    return out


def demo_sky(ant: dict, start: float, seconds: float, seed: int = 11) -> list[dict]:
    """Made-up GPS snapshots: a wall to the north hides the low satellites there."""
    rng = random.Random(seed)
    out = []
    count = max(4, int(max(seconds, 600) / 90))
    # Spread round the sky and over every height, so each side has low ones too.
    sats = [
        ((i * 33 + rng.uniform(-8, 8)) % 360, 8 + (i * 29) % 75, rng.uniform(-0.3, 0.3))
        for i in range(11)
    ]
    for k in range(count):
        sky, levels = [], []
        for prn, (az, el, drift) in enumerate(sats, start=1):
            az2, el2 = (az + drift * k * 3) % 360, max(1.0, min(89.0, el + drift * k * 2))
            blocked = (az2 >= 300 or az2 < 60) and el2 < 40
            heard = (not blocked and rng.random() < 0.92) or (blocked and rng.random() < 0.1)
            if ant["place"] in ("indoor", "window"):
                heard = heard and rng.random() < 0.6
            sky.append(
                {"prn": prn, "azimuth": round(az2, 1), "elevation": round(el2, 1), "heard": heard}
            )
            if heard:
                cn0 = 34 + 0.16 * min(el2, 60) - (7 if blocked else 0) + 4 * drift
                levels.append({"prn": prn, "cn0_dbhz": round(cn0, 1)})
        out.append({"time": start + k * 90, "device": "demo", "sky": sky, "satellites": levels})
    return out


# ---------------------------------------------------------------- demo


def demo_observations(
    home: tuple[float, float],
    receivers: dict[str, dict],
    kinds: dict[str, str],
    start: float,
    seconds: float,
    seed: int = 7,
) -> list[dict]:
    """Made-up traffic for --simulate demo: an omni antenna with a house in
    the way to the south-east, a directional one that points 25° off what
    the answers say, ships only over a 'lake' to the west.

    kinds: device -> what it decodes (adsb, ais, aprs)."""
    rng = random.Random(seed)
    out = []
    # A short demo survey still shows a full picture: at least 5 minutes' worth.
    scale = max(seconds, 300) / 900
    for k, (dev, ant) in enumerate(receivers.items()):
        kind = kinds.get(dev, "adsb")
        count = int({"adsb": 1500, "ais": 150, "aprs": 60}[kind] * scale)
        for i in range(count):
            brg = rng.uniform(0, 360)
            if kind == "ais" and not 220 <= brg <= 310:
                continue
            if ant["pattern"] == "directional":
                aim = (ant["heading"] or 0) + 25
                off = abs(angle_diff(brg, aim))
                gain = 0.12 + 0.88 * max(0.0, math.cos(math.radians(min(off, 90)))) ** 2
            else:
                gain = 0.25 if 120 <= brg <= 170 and k == 0 else 1.0
            if kind == "adsb":
                alt = rng.choice((3000, 6000, 9000, 11000, 11500)) * rng.uniform(0.85, 1.05)
                reach = horizon_km(ant["height_m"], alt) * 0.75
                alt_ft = alt / FT_M
            elif kind == "ais":
                reach, alt_ft = horizon_km(ant["height_m"], SHIP_M) * 0.9, None
            else:
                reach, alt_ft = 60.0, None
            d = reach * gain * math.sqrt(rng.random())
            lat, lon = destination(home[0], home[1], brg, max(d, 0.2))
            data: dict[str, Any] = {"lat": lat, "lon": lon}
            ident = f"{kind}{k}{i:04d}"
            if kind == "adsb":
                data.update(
                    alt_baro=round(alt_ft), rssi=round(-30 - 0.06 * d + rng.uniform(-2, 2), 1)
                )
            elif kind == "aprs":
                data["path"] = ["WIDE1*"] if rng.random() < 0.2 else ["WIDE1-1"]
            out.append(
                {
                    **position(kind, data),
                    "station": f"{kind}@{dev}",
                    "kind": kind,
                    "ident": ident,
                    "ts": start + rng.uniform(0, seconds),
                }
            )
    return out
