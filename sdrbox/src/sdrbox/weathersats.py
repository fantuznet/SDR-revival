"""Weather satellites: what they send today, how to decode it, and where to aim.

The list is weathersats.yaml beside this file, with the day it was checked. It tells

  - a schedule when to record: a satellite that comes over by its orbit
    (satpass.py), one that stands still by its timetable (`broadcasts`);
  - satpictures.py which pipeline of SatDump a recording needs. One satellite may
    send several signals, so the frequency decides, and for two signals on one
    frequency the time;
  - the panel "Weather satellites" what each one takes: antenna, dish, radio.

    GET  /api/weathersats              the list, with the next passes
    POST /api/weathersats/choose       {"satellite", "start", "record": true or false}
    sdrbox weathersats                 the list
    sdrbox weathersats passes          the next passes
    sdrbox weathersats dish 80         what a dish of 80 cm does, and its feed
    sdrbox weathersats test            decode made-up signals, without a dish

docs/weather-satellites.md has it in words, with the antennas to build.
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from . import satpass
from .units import parse_freq, parse_hz

log = logging.getLogger(__name__)

FILE = Path(__file__).with_name("weathersats.yaml")
GEO_KM = 42_164.17  # from the Earth's centre
NEAR = 0.02  # a recording this far from a frequency, as a part of it, is not of that signal
EARLY = timedelta(minutes=1)  # a broadcast is recorded from here: clocks differ
LIGHT = 299_792_458.0
EFFICIENCY = 0.55  # of a dish with a helix in front of it
CACHE_S = 600.0


class WeatherError(ValueError):
    pass


@dataclass(frozen=True)
class Service:
    key: str
    name: str
    about: str
    pipeline: str
    width: float
    rate: float  # the least sample rate
    baud: float | None = None
    direct: bool = False
    dc_block: bool = True
    dish: tuple[int, int] | None = None
    frame: int = 1024


@dataclass(frozen=True)
class Downlink:
    service: Service
    freq: float
    other: tuple[float, ...] = ()
    note: str = ""
    first: int | None = None  # minutes after midnight UTC, of a timetable
    every: int = 0  # minutes
    minutes: int = 0

    def distance(self, freq: float) -> float:
        """Hz to the nearest of its frequencies."""
        return min(abs(f - freq) for f in (self.freq, *self.other))


@dataclass(frozen=True)
class Satellite:
    name: str
    norad: int
    about: str
    state: str = "on"  # on, off, out
    since: date | None = None
    also: tuple[str, ...] = ()
    lon: float | None = None  # it stands still over this longitude
    beacon: float | None = None
    note: str = ""
    source: str = ""
    downlinks: tuple[Downlink, ...] = field(default=())

    @property
    def names(self) -> tuple[str, ...]:
        return (self.name, *self.also)


# -- the list --------------------------------------------------------------------------


def _times(raw: Any) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{2}):(\d{2}) every (\d+)h", str(raw))
    if not m or not 0 < int(m[3]) <= 24:
        raise WeatherError(f"bad times {raw!r}: use e.g. 00:42 every 3h")
    return int(m[1]) * 60 + int(m[2]), int(m[3]) * 60


def _service(key: str, e: dict) -> Service:
    known = {"name", "about", "pipeline"}
    return Service(
        key,
        **{k: str(e[k]) for k in known},
        width=float(parse_hz(e["width"])),
        rate=float(parse_hz(e["rate"])),
        baud=float(parse_hz(e["baud"])) if "baud" in e else None,
        direct=bool(e.get("direct", False)),
        dc_block=bool(e.get("dc_block", True)),
        dish=(int(e["dish"][0]), int(e["dish"][1])) if "dish" in e else None,
        frame=int(e.get("frame", 1024)),
    )


def _downlink(e: dict, services: dict[str, Service]) -> Downlink:
    first, every = _times(e["times"]) if "times" in e else (None, 0)
    return Downlink(
        services[e["service"]],
        float(parse_freq(e["freq"])),
        tuple(float(parse_freq(f)) for f in e.get("other", ())),
        str(e.get("note", "")),
        first,
        every,
        int(e.get("minutes", 0)),
    )


@lru_cache(maxsize=1)
def load() -> tuple[tuple[Satellite, ...], date]:
    doc = yaml.safe_load(FILE.read_text(encoding="utf-8"))
    services = {k: _service(k, e) for k, e in doc["services"].items()}
    out = []
    for e in doc["satellites"]:
        out.append(
            Satellite(
                str(e["name"]),
                int(e["norad"]),
                str(e["about"]),
                str(e.get("state", "on")),
                e.get("since"),
                tuple(map(str, e.get("also", ()))),
                float(e["lon"]) if "lon" in e else None,
                float(parse_freq(e["beacon"])) if "beacon" in e else None,
                str(e.get("note", "")).strip(),
                str(e.get("source", "")),
                tuple(_downlink(d, services) for d in e.get("downlinks", ())),
            )
        )
    return tuple(out), doc["checked"]


def satellites() -> tuple[Satellite, ...]:
    return load()[0]


def find(name: str) -> Satellite | None:
    key = satpass._norm(str(name))
    return next((s for s in satellites() if any(satpass._norm(n) == key for n in s.names)), None)


def numbers() -> dict[str, int]:
    """Names -> catalogue number, for the orbits."""
    return {n: s.norad for s in satellites() for n in s.names}


def in_text(text: str) -> Satellite | None:
    """The satellite whose name is in a file name, as in 20260101T0000Z_..._metop-b."""
    words = re.sub(r"[^a-z0-9]+", "-", text.lower())
    for s in satellites():
        for n in s.names:
            want = r"-?".join(re.findall(r"[a-z]+|\d+", n.lower()))
            if s.state != "out" and re.search(rf"(?<![a-z0-9]){want}(?![a-z0-9])", words):
                return s
    return None


# -- which signal it is ------------------------------------------------------------------


def downlink(sat: Satellite, freq: float | None = None, at: datetime | None = None):
    """The signal of `sat` that a recording at `freq`, begun `at`, holds. Without a
    frequency the first of the list. None: nothing it sends is near."""
    links = list(sat.downlinks)
    if freq is not None:
        links = [d for d in links if d.distance(freq) <= NEAR * d.freq]
        near = min((d.distance(freq) for d in links), default=0.0)
        links = [d for d in links if d.distance(freq) <= near + 1e3]
    if len(links) > 1 and at is not None and all(d.every for d in links):
        links.sort(key=lambda d: _since(d, at + EARLY))
    return links[0] if links else None


def elsewhere(name: str, pipeline: str, freq: float) -> str:
    """What to try when a recording of `freq` held nothing: some satellites change over to
    a second frequency for weeks, and nobody tells the box."""
    sat = find(name)
    links = [d for d in sat.downlinks if d.service.pipeline == pipeline] if sat else []
    for d in links:
        if d.other and d.distance(freq) <= NEAR * d.freq:
            here = min((d.freq, *d.other), key=lambda f: abs(f - freq))
            there = " or ".join(f"{f / 1e6:g}" for f in (d.freq, *d.other) if f != here)
            return f"If the next passes are empty too: {sat.name} sends on {there} MHz at times"
    return ""


def _since(d: Downlink, at: datetime) -> float:
    """Minutes from the last time this broadcast began."""
    at = at.astimezone(UTC)
    minute = at.hour * 60 + at.minute + at.second / 60
    return (minute - (d.first or 0) + 0.5) % (d.every or 1440)


def service(pipeline: str) -> Service | None:
    """What is known about a pipeline of SatDump."""
    return next(
        (d.service for s in satellites() for d in s.downlinks if d.service.pipeline == pipeline),
        None,
    )


# -- when ------------------------------------------------------------------------------------


def broadcasts(
    sat: Satellite, start: datetime, end: datetime, services: Iterable[str] = ()
) -> Iterator[tuple[datetime, datetime, Downlink]]:
    """(start, end, signal) of what a satellite that stands still sends by timetable."""
    wanted = set(services)
    day = datetime.combine(start.astimezone(UTC).date(), datetime.min.time(), UTC)
    for d in sat.downlinks:
        if not d.every or (wanted and d.service.key not in wanted):
            continue
        t = day - timedelta(days=1) + timedelta(minutes=d.first or 0)
        while t - EARLY < end:
            stop = t + timedelta(minutes=d.minutes)
            if stop > start:
                yield t - EARLY, stop, d
            t += timedelta(minutes=d.every)


# -- where -----------------------------------------------------------------------------------


def direction(lon: float, loc: satpass.Location) -> tuple[float, float]:
    """(elevation, azimuth) in degrees of a satellite that stands still over `lon`."""
    ox, oy, oz = satpass.observer_ecef(loc)
    a = math.radians(lon)
    dx, dy, dz = GEO_KM * math.cos(a) - ox, GEO_KM * math.sin(a) - oy, -oz
    la, lo = math.radians(loc.lat), math.radians(loc.lon)
    east = -math.sin(lo) * dx + math.cos(lo) * dy
    out = math.cos(lo) * dx + math.sin(lo) * dy
    north = -math.sin(la) * out + math.cos(la) * dz
    up = math.cos(la) * out + math.sin(la) * dz
    return (
        math.degrees(math.atan2(up, math.hypot(east, north))),
        math.degrees(math.atan2(east, north)) % 360,
    )


def dish(diameter_cm: float, freq: float = 1.7e9) -> dict:
    """What a dish of this size does at `freq`, and the helix that feeds it."""
    if not 20 <= diameter_cm <= 1000:
        raise WeatherError("a dish has 20 to 1000 cm")
    if not 1e9 <= freq <= 12e9:
        raise WeatherError("a dish is of use from 1 to 12 GHz")
    wave, d = LIGHT / freq, diameter_cm / 100
    beam = 70 * wave / d
    return {
        "diameter_cm": diameter_cm,
        "freq": freq,
        "wavelength_cm": round(100 * wave, 1),
        "gain_dbi": round(10 * math.log10(EFFICIENCY * (math.pi * d / wave) ** 2), 1),
        "beam_deg": round(beam, 1),
        "off_1db_deg": round(beam * math.sqrt(1 / 12), 1),  # loss = 12 dB * (off / beam)^2
        "helix": {
            # One turn is one wavelength long: the usual size of a helix that radiates
            # along its axis (Kraus). 2.5 mm wire, wound to the left for these satellites.
            "inner_mm": round(1000 * wave / math.pi, 1),
            "spacing_mm": [round(1000 * wave * 0.14), round(1000 * wave * 0.17)],
            "turns_offset_dish": 5.5,
            "turns_round_dish": 3.5,
            "wire_cm": round(100 * wave * 1.02 * 5.5 + 3),
            "plate_mm": round(1000 * wave * 0.75),
        },
    }


class Still:
    """A satellite that stands still, with what the Point page asks an orbit for."""

    satrec = None

    def __init__(self, sat: Satellite):
        self.name, self.catnr, self.lon = sat.name, sat.norad, float(sat.lon or 0)

    def teme(self, when: datetime) -> tuple[float, float, float]:
        a = math.radians(self.lon) + satpass.gmst(when)
        return GEO_KM * math.cos(a), GEO_KM * math.sin(a), 0.0

    def elevation(self, loc: satpass.Location, when: datetime) -> float:
        return satpass.look_angles(self.teme(when), loc, when)[0]

    def age_days(self, when: datetime) -> float:
        return 0.0


def signals(name: str) -> list[dict]:
    """What a satellite sends, for the signal meter of the Point page."""
    sat = find(name)
    if sat is None or sat.state != "on":
        return []
    out = [
        {"name": d.service.name, "freq": d.freq, "width": d.service.width, "dish": d.service.dish}
        for d in sat.downlinks
    ]
    if sat.beacon:
        out.insert(0, {"name": "carrier", "freq": sat.beacon, "width": 12.5e3, "dish": (80, 100)})
    return out


# -- dashboard ---------------------------------------------------------------------------------

PASS_HOURS = 24
MIN_UP = 10.0  # degrees: a dish sees a pass lower than this for a moment only
STATES = {"on": "on the air", "off": "switched off", "out": "not for this box"}
NO_PLACE = "the position of the box is not set: Tracking page, or `location:`"


def radios_for(d: Downlink, radios: list[dict]) -> list[dict]:
    """Which radios of the box can take this signal, and why others cannot."""
    out = []
    for r in radios:
        if not any(lo <= d.freq <= hi for lo, hi in r["ranges"]):
            why = "does not reach this frequency"
        elif r["rate"] < d.service.rate:
            why = f"takes {r['rate'] / 1e6:g} MS/s at most, {d.service.rate / 1e6:g} are needed"
        else:
            why = None
        out.append({"name": r["name"], "ok": why is None, "why": why})
    return out


class Watch:
    """The weather satellites for the dashboard: orbits, next passes, choices."""

    def __init__(self, config: Any, manager: Any = None, elements: Any = None, clock=None):
        self.config, self.manager, self.elements = config, manager, elements
        self.clock = clock or (lambda: datetime.now(UTC))
        self.ask = True
        self.errors: list[str] = []
        self._orbits: dict[str, Any] = {}
        self._tried = -math.inf
        self._reading = threading.Lock()
        self._seen: tuple[Any, float, dict] = (None, -math.inf, {})

    def reload(self, config: Any) -> None:
        self.config = config
        self._seen = (None, -math.inf, {})

    def place(self) -> satpass.Location | None:
        raw = (getattr(self.config, "sections", None) or {}).get("location")
        return satpass.Location.parse(raw) if raw else None

    def read(self) -> None:
        """The orbits, from the cache or the internet. Slow: not for a request's thread."""
        with self._reading:
            if time.monotonic() - self._tried < CACHE_S:
                return
            from .scheduler import element_source

            source = self.elements or element_source(self.config)
            names = [s.name for s in satellites() if s.state == "on" and s.lon is None]
            try:
                self._orbits = {**self._orbits, **source.orbits(names)}
                self.errors = [] if self._orbits else ["no orbits yet: is the box online?"]
            except (satpass.SatError, OSError, ValueError) as exc:
                log.warning("orbits of the weather satellites: %s", exc)
                self.errors = [getattr(exc, "page", "the orbits could not be read")]
            source.errors.clear()
            self._tried = time.monotonic()

    def orbits(self) -> dict[str, Any]:
        """For the Point page."""
        due = self.ask and time.monotonic() - self._tried > CACHE_S
        if due and not self._reading.locked():
            threading.Thread(target=self.read, name="weather orbits", daemon=True).start()
        still = {s.name: Still(s) for s in satellites() if s.state == "on" and s.lon is not None}
        return {**self._orbits, **still}

    # -- what is planned -------------------------------------------------------------------
    def _schedules(self) -> list[Any]:
        sch = getattr(self.manager, "scheduler", None)
        return [s for s in (sch.schedules if sch else []) if s.enabled and not s.tune]

    def schedule_of(self, sat: Satellite) -> tuple[Any, str] | None:
        """The schedule that records a satellite, and what it is called there. Of two, the
        one for a dish that somebody turns: there the choice is needed."""
        for s in sorted(self._schedules(), key=lambda s: not s.chosen_only):
            for name in s.satellites:
                if find(name) is sat:
                    return s, name
        return None

    def _runs(self, now: datetime) -> list[Any]:
        sch = getattr(self.manager, "scheduler", None)
        if sch is None:
            return []
        runs = sch.plan(now, timedelta(hours=PASS_HOURS), wait=False)
        return [r for r in runs if r.satellite and r.worth is None]

    def passes(self, sat: Satellite, loc: satpass.Location, now: datetime) -> list[dict]:
        """The passes of the next day, or the broadcasts."""
        end = now + timedelta(hours=PASS_HOURS)
        if sat.lon is not None:
            up = round(direction(sat.lon, loc)[0], 1)
            found = [(a, b, up, d.service.key) for a, b, d in broadcasts(sat, now, end)]
        elif orbit := self._orbits.get(sat.name):
            found = [
                (p.aos, p.los, p.max_elevation, None)
                for p in satpass.passes(orbit, loc, now - timedelta(minutes=20), end, MIN_UP)
                if p.los > now
            ]
        else:
            found = []
        return [
            {"start": a, "end": b, "max_elevation": up, "service": key}
            for a, b, up, key in sorted(found, key=lambda f: f[0])
        ]

    def _all(self, loc: satpass.Location, now: datetime) -> dict[str, list[dict]]:
        key, at, seen = self._seen
        wanted = (loc, len(self._orbits), self._tried)
        if key != wanted or time.monotonic() - at > CACHE_S:
            on = [s for s in satellites() if s.state == "on"]
            seen = {s.name: self.passes(s, loc, now) for s in on}
            self._seen = wanted, time.monotonic(), seen
        return {k: [p for p in v if p["end"] > now] for k, v in seen.items()}

    def rows(self, radios: list[dict]) -> dict:
        now, loc = self.clock(), self.place()
        why = None
        try:
            coming = self._all(loc, now) if loc else {}
        except satpass.NoSgp4 as exc:
            coming, why = {}, str(exc)
        runs = self._runs(now)
        out = []
        for s in satellites():
            found = self.schedule_of(s)
            out.append(
                {
                    "name": s.name,
                    "about": s.about,
                    "state": s.state,
                    "since": s.since.isoformat() if s.since else None,
                    "note": s.note,
                    "source": s.source,
                    "beacon": s.beacon,
                    "still": _aim(s, loc),
                    "schedule": found[0].name if found else None,
                    "downlinks": [_link(d, radios) for d in s.downlinks],
                    "passes": [self._row(s, p, found, runs) for p in coming.get(s.name, [])[:12]],
                }
            )
        return {
            "now": now.isoformat(timespec="seconds"),
            "checked": load()[1].isoformat(),
            "place": loc is not None,
            "loading": self.ask and loc is not None and self._tried == -math.inf,
            "error": why or (None if loc else NO_PLACE),
            "errors": self.errors,
            "satellites": out,
        }

    def _row(self, sat: Satellite, p: dict, found: Any, runs: list[Any]) -> dict:
        run = next(
            (
                r
                for r in runs
                if found
                and r.schedule == found[0].name
                and find(r.satellite) is sat
                and r.start < p["end"] > p["start"] < r.end
            ),
            None,
        )
        choices = getattr(self.manager, "satellite_choices", None)
        chosen = choices.get(found[1], p["start"]) if found and choices else None
        return {
            **p,
            "start": p["start"].isoformat(timespec="seconds"),
            "end": p["end"].isoformat(timespec="seconds"),
            "status": run.status if run else None,
            "why": run.reason if run else "left out by hand" if chosen is False else None,
            "record": run is not None and run.status in ("planned", "retrying", "running"),
        }

    def choose(self, name: str, start: str, record: bool) -> None:
        sat = find(name)
        if sat is None:
            raise WeatherError("no such satellite")
        try:
            at = datetime.fromisoformat(start)
        except ValueError:
            raise WeatherError("start is not a time") from None
        if at.tzinfo is None or not timedelta(hours=-1) < at - self.clock() < timedelta(days=3):
            raise WeatherError("only passes of the next days can be chosen")
        found = self.schedule_of(sat)
        choices = getattr(self.manager, "satellite_choices", None)
        if found is None or choices is None:
            raise WeatherError(
                f"no schedule records {sat.name}: docs/weather-satellites.md has one to copy"
            )
        note: bool | None = record
        if record != found[0].chosen_only and choices.get(found[1], at) is not None:
            note = None  # what the schedule does by itself needs no note
        choices.set(found[1], at, note)


def _aim(sat: Satellite, loc: satpass.Location | None) -> dict | None:
    if sat.lon is None or loc is None:
        return None
    up, az = direction(sat.lon, loc)
    return {"elevation": round(up, 1), "azimuth": round(az, 1), "lon": sat.lon}


def _link(d: Downlink, radios: list[dict]) -> dict:
    times = None
    if d.every:
        times = [f"{(d.first + k * d.every) // 60:02d}:{(d.first + k * d.every) % 60:02d}"
                 for k in range(1440 // d.every)]  # fmt: skip
    return {
        "service": d.service.key,
        "name": d.service.name,
        "about": d.service.about,
        "freq": d.freq,
        "other": list(d.other),
        "width": d.service.width,
        "rate": d.service.rate,
        "dish": list(d.service.dish) if d.service.dish else None,
        "note": d.note,
        "times": times,
        "radios": radios_for(d, radios),
    }


def make_extension(args, config, manager):
    from .extensions import Extension

    class WeatherSatellites(Extension):
        name = "weathersats"
        script = "weathersats.js"
        page = "decode"

        def __init__(self):
            from .scheduler import element_source

            tle = getattr(args, "tle_file", None)
            source = element_source(config, tle) if tle else None
            self.watch = Watch(config, manager, source)
            # A demo asks nobody: it has the satellites that stand still.
            self.watch.ask = not getattr(getattr(manager, "settings", None), "demo", False)

        def attach(self, m):
            m.subscribe("reloaded", self.watch.reload)
            m.subscribe("moved", self.watch.reload)
            m.weather_orbits = self.watch.orbits

        def radios(self) -> list[dict]:
            from .capabilities import CAPS, ranges

            out = []
            for name, r in (getattr(manager, "resolved", None) or {}).items():
                driver = r.spec.match.get("driver") or (r.device.driver if r.device else "")
                caps = CAPS.get(driver)
                if caps is None:
                    continue
                options = dict(getattr(r.spec, "options", {}) or {})
                up = int(getattr(r.spec, "upconverter", 0) or 0)
                reach = ranges(driver, options, up, r.device)
                out.append({"name": name, "ranges": reach, "rate": max(caps.rates)})
            return out

        def routes(self, app):
            from fastapi import Body, HTTPException

            @app.get("/api/weathersats")
            def overview():
                self.watch.orbits()  # reads them in the background when it is time
                got = self.watch.rows(self.radios())
                pages = {getattr(r, "path", "") for r in app.routes}
                return {**got, "pointing": "/point" in pages}

            @app.post("/api/weathersats/choose")
            def choose(
                satellite: str = Body(max_length=60),
                start: str = Body(max_length=40),
                record: bool = Body(),
            ):
                from .satplan import PlanError

                try:
                    self.watch.choose(satellite, start, record)
                except (WeatherError, PlanError) as exc:
                    raise HTTPException(409, str(exc)) from None
                except OSError as exc:
                    raise HTTPException(500, f"could not save: {exc}") from None
                return {"ok": True}

    return WeatherSatellites()


# -- command line --------------------------------------------------------------------------------


def add_commands(sub) -> None:
    p = sub.add_parser("weathersats", help="weather satellites: what they send, dish, self-test")
    p.set_defaults(func=cmd_list)
    ssub = p.add_subparsers(dest="weathersats_command")
    ls = ssub.add_parser("list", help="what each satellite sends, and what it takes")
    ls.set_defaults(func=cmd_list)
    n = ssub.add_parser("passes", help="the passes and broadcasts of the next hours")
    n.add_argument("--hours", type=float, default=PASS_HOURS)
    n.add_argument("--utc", action="store_true", help="show times in UTC")
    n.add_argument("--tle-file", help="orbital elements instead of CelesTrak")
    n.set_defaults(func=cmd_passes)
    d = ssub.add_parser("dish", help="gain and beam of a dish, and the helix that feeds it")
    d.add_argument("diameter", type=float, help="in centimetres")
    d.add_argument("--freq", default="1700M", help="default 1700M")
    d.set_defaults(func=cmd_dish)
    t = ssub.add_parser("test", help="decode made-up signals, to see that this computer can")
    t.add_argument("kind", nargs="*", help=f"some of {', '.join(TESTS)} (default: all)")
    t.set_defaults(func=cmd_test)


def cmd_list(args, out) -> int:
    from .cli import _table

    rows = [["SATELLITE", "SIGNAL", "MHZ", "ANTENNA", "SAMPLE RATE", ""]]
    for s in satellites():
        if s.state != "on":
            continue
        for d in s.downlinks:
            size = d.service.dish
            antenna = f"dish {size[0]} to {size[1]} cm" if size else "V-dipole or QFH"
            when = (
                f"{d.first // 60:02d}:{d.first % 60:02d} UTC, every {d.every // 60} h"
                if d.every
                else ""
            )
            rows.append([s.name, d.service.name, f"{d.freq / 1e6:g}", antenna,
                         f"{d.service.rate / 1e6:g} MS/s", d.note or when])  # fmt: skip
    _table(rows, out)
    for s in satellites():
        if s.state != "on":
            since = f" since {s.since}" if s.since else ""
            out.write(f"{s.name}: {STATES[s.state]}{since}. {s.note}\n")
    out.write(f"Checked on {load()[1]}. Antennas to build: docs/weather-satellites.md\n")
    return 0


def cmd_passes(args, out) -> int:
    from . import config as cfg
    from .cli import _table
    from .scheduler import ScheduleError, element_source

    try:
        conf = cfg.load(args.config)
        watch = Watch(conf, elements=element_source(conf, args.tle_file))
        loc = watch.place()
        if loc is None:
            raise WeatherError(NO_PLACE)
        watch.read()
        now = watch.clock()
        found = [(p, s) for s in satellites() if s.state == "on" for p in watch.passes(s, loc, now)]
    except (cfg.ConfigError, ScheduleError, WeatherError, satpass.SatError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    end = now + timedelta(hours=min(args.hours, PASS_HOURS))
    rows = [["START", "END", "SATELLITE", "MAX", "SIGNAL"]]
    for p, s in sorted(found, key=lambda f: f[0]["start"]):
        if p["start"] >= end:
            continue
        a, b = (t.astimezone(UTC) if args.utc else t.astimezone() for t in (p["start"], p["end"]))
        what = [d.service.name for d in s.downlinks if p["service"] in (None, d.service.key)]
        up = f"{p['max_elevation']:.0f}°"
        rows.append([f"{a:%a %H:%M:%S}", f"{b:%H:%M:%S}", s.name, up, ", ".join(what)])
    _table(rows, out)
    for text in watch.errors:
        out.write(f"{text}\n")
    return 0


def cmd_dish(args, out) -> int:
    try:
        got = dish(args.diameter, float(parse_freq(args.freq)))
    except ValueError as exc:
        out.write(f"error: {exc}\n")
        return 2
    h = got["helix"]
    out.write(
        f"A dish of {got['diameter_cm']:g} cm at {got['freq'] / 1e6:g} MHz: about "
        f"{got['gain_dbi']:g} dBi, a beam of {got['beam_deg']:g}°.\n"
        f"Aim within {got['off_1db_deg']:g}° and you lose less than 1 dB.\n"
        f"Helix in front of it, wound to the left: {h['inner_mm']:g} mm inside, "
        f"{h['spacing_mm'][0]} to {h['spacing_mm'][1]} mm from turn to turn,\n"
        f"{h['turns_offset_dish']:g} turns for a TV dish (offset), {h['turns_round_dish']:g} for "
        f"a round one, some {h['wire_cm']} cm of 2.5 mm copper wire,\n"
        f"on a metal plate of {h['plate_mm']} mm or more.\n"
    )
    for s in satellites():
        for d in s.downlinks if s.state == "on" else ():
            if d.service.dish:
                least, good = d.service.dish
                word = (
                    "good"
                    if args.diameter >= good
                    else "small"
                    if args.diameter >= least
                    else "too small"
                )
                out.write(f"  {s.name:<12} {d.service.name:<16} {word}\n")
    return 0


# Made-up signals (sdrdsp weathersignal): the satellite and how many seconds are enough.
TESTS = {
    "metop": ("METOP-B", 3), "aws": ("AWS", 3), "hrpt": ("METEOR-M2-4", 4),
    "lrit": ("ELEKTRO-L3", 3), "hrit": ("ELEKTRO-L3", 3), "apt": ("NOAA-19", 60),
}  # fmt: skip


def cmd_test(args, out) -> int:
    """Frames of a made-up signal: SatDump, its pipelines and this program work together."""
    import subprocess
    import tempfile

    from .satpictures import DONE, INSTALL, Decoder, describe, parse, satdump

    kinds = args.kind or list(TESTS)
    if unknown := [k for k in kinds if k not in TESTS]:
        out.write(f"error: unknown {', '.join(unknown)} (use {', '.join(TESTS)})\n")
        return 2
    if satdump() is None:
        out.write(f"error: {INSTALL}\n")
        return 2
    bad = 0
    out.write("Made-up signals, without a radio. Each takes some seconds.\n")
    with tempfile.TemporaryDirectory(prefix="sdrbox-weather-") as tmp:
        decoder = Decoder(Path(tmp))
        decoder.root.mkdir(parents=True)
        for kind in kinds:
            name, seconds = TESTS[kind]
            base = Path(tmp) / kind
            argv = [decoder.python, "-m", "sdrdsp", "weathersignal", kind, str(base)]
            argv += ["--seconds", str(seconds), *([] if kind == "apt" else ["--snr", "12"])]
            made = subprocess.run(
                argv, cwd=decoder.sdrdsp_dir, capture_output=True, text=True, timeout=300
            )
            if made.returncode:
                out.write(f"{kind:<6} could not be made: {made.stderr.strip()[-200:]}\n")
                bad += 1
                continue
            meta = Path(made.stdout.strip().splitlines()[-1])
            centre, _, began = describe(meta)
            pipeline = {"hrit": "elektro_hrit", "lrit": "elektro_lrit"}.get(kind)
            how = parse({"pipeline": pipeline} if pipeline else True, name, centre or None, began)
            note = decoder.decode(decoder.add(meta, how, name, at=began))
            for old in (meta, meta.with_suffix(".sigmf-data")):
                old.unlink(missing_ok=True)
            count = note.get("frames") or 0
            good = count > 0 or (kind == "apt" and note["state"] == DONE)
            bad += not good
            got = f"{len(note['pictures'])} pictures" if kind == "apt" else f"{count} frames"
            word = "works" if good else "FAILED"
            why = "" if good else f": {note.get('error') or note['state']}"
            out.write(f"{kind:<6} {name:<12} {how.pipeline:<18} {got:<14} {word}{why}\n")
    return 1 if bad else 0
