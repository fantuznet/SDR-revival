"""Fixed digital stations (DMR and TETRA repeaters and cells) for the traffic map.

A layer on the existing /map page: the fixed stations a public register or repeater
list places, each drawn where the register puts it, with how well the box hears it
now — heard and at what level, listened for but silent, or not listened to at all. A
heard channel that no register names is listed as "place unknown", never drawn at a
guessed spot.

Receive only: it reads the running network view (sdrbox/netwatch.py) and the public
registers (sdrdsp.rfmap.fixed), never voice, messages or radio numbers. The 380-400
MHz band (the authorities' networks) is never placed or listed, here as everywhere;
only registers naming DMR or TETRA give a place, because the others do not say.

    GET /api/map/digital        placed stations and the unplaced heard channels
"""

from __future__ import annotations

import time
from typing import Any

from . import networks
from .extensions import Extension
from .hamlocal import rfmap_folder

SYSTEMS = ("dmr", "tetra")  # the modes a register names; the rest do not tell their name
WITHIN_KM = 200.0  # how far around the box to take register stations
SILENT_HZ = (380e6, 400e6)  # the authorities' band: never placed, never listed
LOW_HZ, HIGH_HZ = 30e6, 1e9  # these networks live here
MAX_PLACED = 400  # stations drawn in one answer (the counts are always of all)
MAX_UNPLACED = 120  # unplaced channels listed in one answer
REGISTER_TTL_S = 300.0  # registers change rarely; do not re-read them on every poll


def _silent(hz: float | None) -> bool:
    """Outside 30 MHz-1 GHz, or inside the 380-400 MHz band that never gets a place."""
    return hz is None or SILENT_HZ[0] <= hz < SILENT_HZ[1] or not (LOW_HZ <= hz <= HIGH_HZ)


def _reception(ch: dict) -> dict:
    """How well a heard channel comes in: level, read share, load, when last heard."""
    levels = [r["level_db"] for r in ch.get("radios", []) if r.get("level_db") is not None]
    return {
        "state": "heard",
        "level_db": round(max(levels), 1) if levels else None,
        "read_share": ch.get("read_share"),
        "load": ch.get("load"),
        "last": ch.get("last"),
        "radios": len(ch.get("radios", [])),
    }


def _not_heard(looked: bool) -> dict:
    return {
        "state": "not heard" if looked else "not listened",
        "level_db": None,
        "read_share": None,
        "load": None,
        "last": None,
        "radios": 0,
    }


def _heard_channels(view: dict) -> list[dict]:
    """Every DMR/TETRA channel the view reports heard now, inside the bands we place."""
    chans = [
        *(c for n in view.get("networks", []) for c in n.get("channels", [])),
        *view.get("others", []),
    ]
    return [
        c
        for c in chans
        if c.get("system") in SYSTEMS
        and c.get("state") == networks.HEARD
        and not _silent(c.get("frequency_hz"))
    ]


def _colour(value: Any) -> int | None:
    """A DMR colour code as the register or the radio gives it: a number, a text or nothing."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _may_be(station: dict, ch: dict) -> bool:
    """Whether what is heard can be this station: system, frequency and colour code fit."""
    system = station["kind"]
    if ch["system"] != system or abs(ch["frequency_hz"] - station["hz"]) > networks.SAME_HZ[system]:
        return False
    told, read = _colour(station.get("code")), _colour(ch.get("colour_code"))
    return system != "dmr" or told is None or read is None or told == read


def _order(s: dict) -> tuple:
    rank = {"heard": 0, "not heard": 1, "not listened": 2}.get(s["reception"]["state"], 3)
    level = s["reception"]["level_db"]
    return (rank, -(level if level is not None else -200.0), s["system"], s["hz"])


def digital_stations(view: dict, looks: Any, register: list[dict]) -> dict:
    """Join the register's DMR/TETRA stations to the live network view.

    placed: known stations with a place from the register, each with how well it is
    received now. unplaced: channels heard now that no register names, listed plainly
    rather than guessed onto the map. 380-400 MHz is left out of both. Several stations
    on one frequency may all be the one that is heard: `one_of` says how many.
    """
    heard = _heard_channels(view)
    known = [s for s in register if s.get("kind") in SYSTEMS and s.get("hz")]
    placed: list[dict] = []
    matched: dict[tuple, int] = {}  # a channel heard: how many stations it may be
    keys: list[tuple | None] = []  # the channel each placed station is heard on
    for s in register:
        system, hz = s.get("kind"), s.get("hz")
        if system not in SYSTEMS or _silent(hz) or "lat" not in s or "lon" not in s:
            continue
        near = [c for c in heard if _may_be(s, c)]
        key = None
        if near:
            ch = min(near, key=lambda c: abs(c["frequency_hz"] - hz))
            key = (ch["system"], ch["frequency_hz"])
            matched[key] = matched.get(key, 0) + 1
            reception = _reception(ch)
        else:
            reception = _not_heard(bool(looks.at(system, hz)) if looks is not None else False)
        keys.append(key)
        placed.append(
            {
                "system": system,
                "hz": hz,
                "name": s.get("name"),
                "site": s.get("site"),
                "code": s.get("code"),
                "credit": s.get("credit"),
                "lat": round(s["lat"], 5),
                "lon": round(s["lon"], 5),
                "reception": reception,
            }
        )
    for s, key in zip(placed, keys, strict=True):
        s["reception"]["one_of"] = matched[key] if key else None
    unplaced = [
        {
            "system": c["system"],
            "hz": c["frequency_hz"],
            "site": c.get("site"),
            "reception": _reception(c),
            "reason": "another colour code"
            if any(_may_be({**s, "code": None}, c) for s in known)
            else "no register entry",
        }
        for c in heard
        if (c["system"], c["frequency_hz"]) not in matched
    ]
    placed.sort(key=_order)
    unplaced.sort(key=lambda u: (u["system"], u["hz"]))
    return {
        "placed": placed[:MAX_PLACED],
        "unplaced": unplaced[:MAX_UNPLACED],
        "counts": {"placed": len(placed), "unplaced": len(unplaced)},
        "within_km": WITHIN_KM,
    }


class DigitalStations(Extension):
    """Serves the digital-stations layer; reads netwatch and the registers on request."""

    name = "digistations"

    def __init__(self, args: Any, manager: Any):
        self.args, self.manager = args, manager
        self._cache: tuple[float, tuple, list[dict]] | None = None

    def _netwatch(self) -> Any:
        ext = getattr(self.manager, "extensions", {}).get("netwatch")
        return getattr(ext, "watch", None) if ext is not None else None

    def _home(self) -> tuple[float, float] | None:
        return getattr(getattr(self.manager, "settings", None), "location", None)

    def _register(self, home: tuple[float, float]) -> list[dict]:
        key = (round(home[0], 3), round(home[1], 3))
        now = time.time()
        if self._cache and self._cache[1] == key and now - self._cache[0] < REGISTER_TTL_S:
            return self._cache[2]
        from sdrdsp.rfmap import fixed

        try:
            folder = rfmap_folder(self.args)
            found = fixed.senders(folder, home[0], home[1], WITHIN_KM, SYSTEMS)
        except Exception:
            found = []  # no register store or home yet: the layer is simply empty
        self._cache = (now, key, found)
        return found

    def layer(self, hours: float) -> dict:
        nw, home = self._netwatch(), self._home()
        if nw is None or home is None:
            return {
                "placed": [],
                "unplaced": [],
                "counts": {"placed": 0, "unplaced": 0},
                "within_km": WITHIN_KM,
                "netwatch": nw is not None,
                "home": {"lat": home[0], "lon": home[1]} if home else None,
            }
        view, looks, _ = nw.heard(hours)
        out = digital_stations(view, looks, self._register(home))
        return {**out, "netwatch": True, "home": {"lat": home[0], "lon": home[1]}}

    def routes(self, app: Any) -> None:
        from . import monitors

        @app.get("/api/map/digital")
        def digital(hours: float = 24.0):
            return self.layer(max(0.1, min(hours, monitors.MAX_HOURS)))


def make_extension(args: Any, config: Any, manager: Any) -> DigitalStations:
    return DigitalStations(args, manager)
