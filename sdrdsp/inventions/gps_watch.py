"""GPS interference watch: aircraft overhead as a network of GPS receivers.

Every aircraft with ADS-B sends its position together with how far that
position can be trusted (NACp for accuracy, NIC for integrity). Where GPS is
jammed these numbers collapse for every aircraft that flies through, so a
receiver on a roof sees interference hundreds of kilometres away. This is the
method of the map gpsjam.org, here with one's own receiver, hour by hour, and
with one more test: an aircraft that reported good numbers before is proof,
one that never did may just be old.

Receive only: ADS-B is a public broadcast meant to be read by anyone. The
result counts aircraft and names none.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field

from ._common import aircraft_snapshots, bearing_deg, haversine_m, home_of, offset_latlon, rng

META = {
    "name": "gps-watch",
    "title": "GPS interference watch: jamming seen through the aircraft overhead",
    "hardware": "any ADS-B receiver at 1090 MHz with readsb (the sdrbox adsb station)",
    "input": "readsb aircraft.json snapshots (a JSONL file or a folder)",
    "inventiveness": 3,
    "usefulness": 4,
    "difficulty": 1,
    "summary": "Where and when aircraft lose their GPS accuracy, from your own ADS-B receiver",
    "references": [
        ("GPSJAM: how the daily map is made", "https://gpsjam.org/faq/"),
        (
            "14 CFR 91.227: the accuracy ADS-B must report",
            "https://www.law.cornell.edu/cfr/text/14/91.227",
        ),
        (
            "readsb aircraft.json fields",
            "https://github.com/wiedehopf/readsb/blob/dev/README-json.md",
        ),
        (
            "Locating GNSS interference sources using ADS-B (NAVIGATION, 2025)",
            "https://navi.ion.org/content/72/3/navi.716",
        ),
    ],
}

# What the rules for ADS-B ask of every aircraft: accuracy better than
# 0.05 nautical miles (NACp 8) and integrity better than 0.2 (NIC 7).
GOOD_NACP, GOOD_NIC = 8, 7
GONE_NACP = 4  # below: worse than a nautical mile, no working GPS
FRESH_S = 60  # an older position says nothing about now
SOME, HIGH = 2.0, 10.0  # percent, the steps of gpsjam.org
ENOUGH = 5  # aircraft in an area before a percentage means something
WITNESSES = 2  # aircraft that lose their accuracy there: not one faulty box
FASTEST_KM_S = 0.45  # nothing in the air here flies faster (870 kt)
JUMP_KM = 10.0  # and position reports are seconds apart
JUMP_S = 600  # longer apart, a jump cannot be told from a flight

MAX_AIRCRAFT = 20_000
MAX_AREAS = 24
MAX_HOURS = 24 * 8
DIRECTIONS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


@dataclass
class _Plane:
    good: bool = False  # reported full accuracy at some time
    gone: bool = False  # and no usable GPS at another
    lost: bool = False  # the decoder says its position stopped
    jumped: bool = False
    last: tuple[float, float, float] | None = None  # time, latitude, longitude
    cells: dict[tuple[int, int], int] = field(default_factory=dict)  # 0 fine, 1 low, 2 gone
    hours: dict[int, int] = field(default_factory=dict)


@dataclass
class _Report:
    lat: float
    lon: float
    state: int  # 0 fine, 1 low, 2 gone
    lost: bool = False


def _number(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
        return None
    return float(v)


def _place(lat, lon) -> tuple[float, float] | None:
    lat, lon = _number(lat), _number(lon)
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


def _report(a: dict) -> _Report | None:
    """What one aircraft says about GPS where it is; None when it says nothing."""
    if a.get("alt_baro") == "ground":
        return None  # taxiing: other codes, and buildings around the antenna
    if _number(a.get("gpsOkBefore")) is not None:
        # readsb: worked well before, now no position or worse than 4 miles. Ground
        # stations may still place it by its signal (MLAT); that is where it is.
        at = _place(a.get("lat"), a.get("lon")) or _place(a.get("gpsOkLat"), a.get("gpsOkLon"))
        return _Report(*at, 2, lost=True) if at else None
    kind = a.get("type")
    if kind is not None and not str(kind).startswith(("adsb", "adsr")):
        return None
    for source in ("mlat", "tisb"):
        derived = a.get(source)
        if isinstance(derived, list) and "lat" in derived:
            return None  # not the aircraft's own position
    version, nacp, nic = (_number(a.get(k)) for k in ("version", "nac_p", "nic"))
    at = _place(a.get("lat"), a.get("lon"))
    if at is None or nacp is None or nic is None or not version:
        return None  # version 0 sends no accuracy: the decoder fills in a guess
    if (_number(a.get("seen_pos")) or 0) > FRESH_S:
        return None
    if nacp < GONE_NACP:
        return _Report(*at, 2)
    return _Report(*at, int(nacp < GOOD_NACP or nic < GOOD_NIC))


def percent(low: int, aircraft: int) -> float:
    """gpsjam.org's measure: one bad aircraft is forgiven, it may be broken."""
    return 100.0 * max(0, low - 1) / aircraft if aircraft else 0.0


def _level(low: int, aircraft: int) -> str:
    if aircraft < ENOUGH:
        return "too few aircraft"
    share = percent(low, aircraft)
    return "high" if share > HIGH else "some" if share >= SOME else "none"


def _cell(lat: float, lon: float, step: float) -> tuple[int, int]:
    row = math.floor((lat + 90) / step)
    return row, math.floor((lon + 180) / _width(row, step))


def _middle(row: int, step: float) -> float:
    return min(90.0, -90 + (row + 0.5) * step)


def _width(row: int, step: float) -> float:
    """Degrees of longitude that are as wide as `step` degrees of latitude there."""
    return step / max(0.05, math.cos(math.radians(_middle(row, step))))


def _follow(plane: _Plane, now: float, lat: float, lon: float) -> None:
    if plane.last is not None:
        then, lat0, lon0 = plane.last
        if now <= then:
            return
        if now - then <= JUMP_S:
            km = haversine_m(lat0, lon0, lat, lon) / 1e3
            plane.jumped |= km > JUMP_KM + FASTEST_KM_S * (now - then)
    plane.last = (now, lat, lon)


def survey(
    snapshots: Iterable[dict], home: tuple[float, float] | None = None, cell_km: float = 50.0
) -> dict:
    """GPS accuracy per area and hour from what the ADS-B decoder wrote over time."""
    step = cell_km / 111.2
    planes: dict[str, _Plane] = {}
    lowest: dict[tuple[int, int], float] = {}
    first = last = None
    capped = False
    for snap in snapshots:
        now = _number(snap.get("now"))
        if now is None or now < 0 or now > 1e11:
            continue
        for a in snap.get("aircraft") or ():
            if not isinstance(a, dict) or not isinstance(a.get("hex"), str):
                continue
            seen = _report(a)
            if seen is None:
                continue
            plane = planes.get(a["hex"])
            if plane is None:
                if len(planes) >= MAX_AIRCRAFT:
                    capped = True
                    continue
                plane = planes[a["hex"]] = _Plane()
            first = now if first is None else min(first, now)
            last = now if last is None else max(last, now)
            plane.good |= seen.state == 0 or seen.lost
            plane.gone |= seen.state == 2
            plane.lost |= seen.lost
            cell = _cell(seen.lat, seen.lon, step)
            # A lost aircraft stays in the area until the decoder forgets it.
            state = 3 if seen.lost else seen.state
            plane.cells[cell] = max(plane.cells.get(cell, 0), state)
            hour = int(now // 3600)
            plane.hours[hour] = max(plane.hours.get(hour, 0), seen.state)
            if seen.state and (alt := _number(a.get("alt_baro"))) is not None:
                lowest[cell] = min(lowest.get(cell, alt), alt)
            if not seen.lost:
                _follow(plane, now, seen.lat, seen.lon)
    everyone = list(planes.values())
    areas = _areas(everyone, lowest, step, home)
    capped |= len(areas) > MAX_AREAS
    low = sum(1 for p in everyone if any(p.cells.values()))
    out = {
        "aircraft": len(everyone),
        "low": low,
        "changed": sum(1 for p in everyone if p.good and p.gone),
        "lost": sum(1 for p in everyone if p.lost),
        "jumped": sum(1 for p in everyone if p.jumped),
        "percent": round(percent(low, len(everyone)), 1),
        "cell_km": cell_km,
        "from": first,
        "to": last,
        "areas": areas[:MAX_AREAS],
        "hours": _hours(everyone),
        "capped": capped,
    }
    state, verdict = _verdict(out, areas)
    return {"state": state, "verdict": verdict, **out}


def _areas(planes: list[_Plane], lowest: dict, step: float, home) -> list[dict]:
    table: dict[tuple[int, int], dict] = {}
    for p in planes:
        for cell, state in p.cells.items():
            row = table.setdefault(cell, {"aircraft": 0, "low": 0, "changed": 0, "lost": 0})
            row["aircraft"] += 1
            row["low"] += state > 0
            row["changed"] += state >= 2 and p.good
            row["lost"] += state == 3
    out = []
    for cell, row in table.items():
        lat = _middle(cell[0], step)
        lon = min(180.0, -180 + (cell[1] + 0.5) * _width(cell[0], step))
        enough = row["aircraft"] >= ENOUGH
        area = {
            "lat": round(lat, 3),
            "lon": round(lon, 3),
            **row,
            "percent": round(percent(row["low"], row["aircraft"]), 1),
            "level": _level(row["low"], row["aircraft"]),
            # Several aircraft lost it here, or hardly any has it: not old equipment.
            "likely": row["changed"] >= WITNESSES or (enough and 2 * row["low"] > row["aircraft"]),
        }
        if cell in lowest:
            area["lowest_ft"] = round(lowest[cell])
        if home is not None:
            area["km"] = round(haversine_m(*home, lat, lon) / 1e3)
            area["direction"] = DIRECTIONS[round(bearing_deg(*home, lat, lon) / 45) % 8]
        out.append(area)
    order = {"high": 0, "some": 1, "none": 2, "too few aircraft": 3}
    out.sort(key=lambda a: (not a["likely"], order[a["level"]], -a["percent"], -a["aircraft"]))
    return out


def _hours(planes: list[_Plane]) -> list[dict]:
    table: dict[int, list[int]] = {}
    for p in planes:
        for hour, state in p.hours.items():
            row = table.setdefault(hour, [0, 0])
            row[0] += 1
            row[1] += state > 0
    return [
        {"from": h * 3600, "aircraft": n, "low": k, "percent": round(percent(k, n), 1)}
        for h, (n, k) in sorted(table.items())[-MAX_HOURS:]
    ]


def _verdict(res: dict, areas: list[dict]) -> tuple[str, str]:
    likely = [a for a in areas if a["likely"]]
    if likely:
        worst = likely[0]
        where = f", worst {worst['km']} km to the {worst['direction']}" if "km" in worst else ""
        areas_ = "1 area" if len(likely) == 1 else f"{len(likely)} areas"
        said = f"GPS interference is likely in {areas_}{where}."
        if res["changed"]:
            said += f" {res['changed']} aircraft lost an accuracy they had at another time."
        return "interference", said
    if res["aircraft"] < ENOUGH:
        return "unknown", "Too few aircraft reported their GPS accuracy so far."
    if any(a["level"] in ("some", "high") for a in areas):
        return "watch", (
            f"{res['low']} of {res['aircraft']} aircraft report a poor GPS accuracy, but not "
            "after a better one. Old equipment on board is the usual reason."
        )
    said = f"GPS works well for the {res['aircraft']} aircraft heard."
    if res["changed"]:
        said += " One lost its accuracy alone, so its own equipment is the likely reason."
    return "fine", said


def load(path: str) -> list[dict]:
    snaps = aircraft_snapshots(path)
    if not snaps:
        raise ValueError("no aircraft snapshots there: is it readsb's aircraft.json?")
    return snaps


def simulate(seed: int = 1, planes: int = 60, jammer=(120e3, 20e3), radius_m: float = 70e3):
    """Traffic crossing a sky with one jammer: (snapshots, home, jammer position)."""
    r = rng(seed)
    home = (46.5, 7.0)
    routes = []
    for n in range(planes):
        north, west = float(r.uniform(-180e3, 180e3)), float(r.uniform(-280e3, -150e3))
        old = n % 20 == 7  # one in twenty never reports good numbers
        routes.append((n, west, north, float(r.uniform(0.19, 0.25)), old))
    snaps = []
    for t in range(0, 2400, 30):
        aircraft = []
        for n, west, north, speed, old in routes:
            east = west + speed * 1e3 * t
            lat, lon = offset_latlon(*home, east, north)
            jammed = math.hypot(east - jammer[0], north - jammer[1]) < radius_m
            aircraft.append(
                {
                    "hex": f"4b{n:04x}",
                    "type": "adsb_icao",
                    "version": 2,
                    "nac_p": 0 if jammed else 6 if old else 10,
                    "nic": 0 if jammed else 6 if old else 8,
                    "alt_baro": 24000 + 200 * n,
                    "seen_pos": round(float(r.uniform(0, 5)), 1),
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                }
            )
        snaps.append({"now": 1_766_620_800 + t, "aircraft": aircraft})
    return snaps, home, offset_latlon(*home, *jammer)


def demo(seed: int = 1) -> dict:
    snaps, home, jammer = simulate(seed)
    res = survey(snaps, home)
    likely = [a for a in res["areas"] if a["likely"]]
    km = [haversine_m(*jammer, a["lat"], a["lon"]) / 1e3 for a in likely]
    clean = survey(simulate(seed, radius_m=0.0)[0], home)
    checks = {
        "interference_found": res["state"] == "interference",
        "only_near_the_jammer": bool(km) and max(km) < 70 + res["cell_km"],
        "quiet_without_it": clean["state"] in ("fine", "watch") and clean["changed"] == 0,
    }
    truth = {"jammer": {"lat": round(jammer[0], 3), "lon": round(jammer[1], 3)}, "radius_km": 70}
    return {"ok": all(checks.values()), "checks": checks, "truth": truth, **res}


def run(path: str, opts: dict) -> dict:
    cell = _number(float(opts.get("cell", 50)))
    if cell is None or not 10 <= cell <= 500:
        raise ValueError("cell: give the size of an area in km, 10 to 500")
    return survey(load(path), home_of(opts), cell)
