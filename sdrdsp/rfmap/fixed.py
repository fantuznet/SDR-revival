"""Transmitters that never move: who stands where, and how the signal gets here.

The registers of the authorities and the repeater directories the box keeps
(RF map) name the place of FM transmitters and of amateur repeaters with DMR or
TETRA. The terrain between says what of each should arrive: along the ground,
bent over the ridges, or scattered in the air above. sdrbox compares that with
what the box really heard (sdrbox/reachfixed.py).

Nothing here is measured. Between 380 and 400 MHz are the networks of the
authorities in Europe: nothing in that range is ever listed.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from pathlib import Path

from ..inventions._common import bearing_deg, haversine_m
from . import hearham, registers, repeaters, sources, store

MAST_M = {"fm": 50.0, "dmr": 15.0, "tetra": 15.0}  # above its ground, where no list says it
SILENT_HZ = (380e6, 400e6)
PER_CHANNEL = 3  # of the transmitters on one frequency, the strongest
MOST = 600
NEAR_M = 100.0  # closer: nothing stands between


def _fm(folder: Path, near) -> Iterable[dict]:
    kept = registers.emitters(folder, lambda e: bool(e.get("stations")) and near(e))
    own = store._read(folder / "transmitters.json", [])
    for r in own if isinstance(own, list) else []:
        if isinstance(r, dict) and (found := sources.fm_stations(r)) and near(r):
            kept.append({**r, "stations": found})
    for e in kept:
        credit = registers.REGISTERS.get(e.get("source"), {}).get("credit")
        for hz, name, code in e["stations"]:
            yield {"kind": "fm", "hz": round(hz), "name": name or code or "", "site": e.get("name"),
                   "code": code, "lat": e["lat"], "lon": e["lon"],
                   "power_dbm": e.get("eirp_dbm"), "credit": credit}  # fmt: skip


def _digital(folder: Path, near) -> Iterable[dict]:
    """Repeaters whose mode says DMR or TETRA; the others do not tell their name."""
    own = [r for r in store._read(folder / "repeaters.json", []) if isinstance(r, dict)]
    national = list(hearham.cached(folder, "oevsv"))
    world = repeaters.without_copies(hearham.cached(folder), national)
    for r in [*own, *national, *world]:
        mode = str(r.get("mode") or "").upper()
        if r.get("kind") == "beacon" or not near(r):
            continue
        for kind in ("dmr", "tetra"):
            if kind.upper() in mode:
                yield {"kind": kind, "hz": round(r["freq"]), "name": r["name"], "site": None,
                       "code": r.get("cc") if kind == "dmr" else None, "lat": r["lat"],
                       "lon": r["lon"], "power_dbm": None, "credit": None}  # fmt: skip


def senders(
    folder: Path, lat: float, lon: float, within_km: float, kinds: Iterable[str] = tuple(MAST_M)
) -> list[dict]:
    """The known transmitters around a place, on each frequency the strongest few.

    At most MOST, the strongest first: who wants no FM leaves it out of `kinds`, or a
    region full of FM transmitters leaves no room for a repeater.
    """

    def near(e) -> bool:
        try:
            return haversine_m(lat, lon, e["lat"], e["lon"]) <= within_km * 1000
        except (KeyError, TypeError):
            return False

    channels: dict[tuple, list[tuple[float, dict]]] = {}
    seen = set()
    found = [*(_fm(folder, near) if "fm" in kinds else ()), *_digital(folder, near)]
    for s in (s for s in found if s["kind"] in kinds):
        same = (s["kind"], s["hz"], round(s["lat"], 2), round(s["lon"], 2))
        if same in seen or SILENT_HZ[0] <= s["hz"] < SILENT_HZ[1]:
            continue
        seen.add(same)
        m = max(NEAR_M, haversine_m(lat, lon, s["lat"], s["lon"]))
        strength = (s["power_dbm"] or 0.0) - 20 * math.log10(m)
        channels.setdefault((s["kind"], s["hz"]), []).append((strength, s))
    ranked = [
        one for some in channels.values() for one in sorted(some, key=lambda v: -v[0])[:PER_CHANNEL]
    ]
    return [s for _, s in sorted(ranked, key=lambda v: -v[0])[:MOST]]


def ways(dem, site: tuple[float, float, float], points: list[tuple]) -> list[dict]:
    """What the way from each (lat, lon, Hz, metres above its ground) costs, dB.

    free: in free space. bent: over that, along the ground and over its ridges.
    scattered: over that, by the air above, None in direct sight."""
    from ..propagation import loss, terrain

    paths: dict[tuple, tuple] = {}
    out = []
    for lat, lon, hz, agl in points:
        m = haversine_m(site[0], site[1], lat, lon)
        where = {
            "km": round(m / 1000, 2),
            "az": round(bearing_deg(site[0], site[1], lat, lon), 1),
        }
        if m < NEAR_M:
            free = loss.fspl_db(max(m, 1.0), hz)
            out.append(where | {"free": float(round(float(free), 1)), "bent": 0.0,
                                "scattered": None, "direct": True, "ground_m": None})  # fmt: skip
            continue
        key = (lat, lon, agl)
        if key not in paths:
            # Masts carry several programmes: their terrain is read once, and
            # with the points of propagation.sight.path_report.
            paths[key] = (terrain.profile(dem, site, (lat, lon, agl), max(30.0, m / 4000)),)
        p = paths[key][0]
        [cost] = loss.ground_path(p, [hz])
        gap = terrain.clearance(p, hz)
        out.append(where | {
            "free": round(float(cost["free_db"]), 1),
            "bent": round(float(cost["bent_db"]), 1),
            "scattered": None if gap.line_of_sight else round(float(cost["scatter_db"]), 1),
            "direct": bool(gap.line_of_sight),
            "ground_m": round(float(p.ground[-1])),
        })  # fmt: skip
    return out


def around(dem, site: tuple[float, float, float], folder: Path | None, within_km: float,
           points: list[tuple]) -> dict:  # fmt: skip
    """The known transmitters with their ways, and the ways of `points`."""
    known = senders(folder, site[0], site[1], within_km) if folder else []
    ask = [(s["lat"], s["lon"], s["hz"], MAST_M[s["kind"]]) for s in known]
    found = ways(dem, site, [*ask, *points])
    return {
        "senders": [s | w for s, w in zip(known, found, strict=False)],
        "points": found[len(known) :],
    }
