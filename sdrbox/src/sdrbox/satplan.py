"""Which satellite passes are worth recording: tonight's list, with reasons.

Some thirty amateur satellites that send something (satcatalog.py) come over a
hundred times a day. A pass is rated by

  - what is sent: a picture counts more than a packet, a packet more than Morse;
  - the chance to hear it: reports of radio amateurs at AMSAT in the last three
    days, else how often the SatNOGS stations heard it, and what this box got out
    of its own recordings of that satellite;
  - how high it climbs, since a low pass is far away and behind the houses;
  - an event with a date, such as a week of pictures from the ISS.

A schedule with `satellites: amateur` records the best ones by itself
(scheduler.py). On the dashboard one can ask for any other pass, or leave one out;
that is kept in /var/lib/sdrbox/satplan.json until the pass is over.

    satellites:
      amsat_reports: false     # do not ask status.amsat.org

    GET  /api/satplan          the passes of the next 24 hours
    GET  /api/satplan/pass     one of them, second by second: ?satellite=ISS&start=...
    POST /api/satplan/choose   {"satellite", "start", "record": true, false or null}
    sdrbox satplan
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import re
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import faults, fileio, satcatalog, satpass, satpictures
from .paths import native

log = logging.getLogger(__name__)

STATE = "/var/lib/sdrbox/satplan.json"
# How much each kind is worth to have, from 0 to 1.
VALUE = {"sstv": 1.0, "afsk": 0.7, "fsk": 0.6, "gr": 0.5, "cw": 0.45}
EVENT = 1.4  # a dated event, compared with the same signal on any day
EVENT_CHANCE = 0.7  # reports of the days before say nothing about it
UNKNOWN = 0.5  # chance of a satellite nobody reported on
GOOD, FAIR = 0.6, 0.35  # stars: three from GOOD on, two from FAIR on
OWN_WEIGHT = 2.0  # the reports count like this many recordings of this box
OWN_DAYS = 21
TRACK_POINTS = 13  # of a pass, for the drawing
MAX_STEPS = 180  # of a pass that is shown by itself, 5 s or more each
DARK = -6.0  # the sun is so far down when satellites can be seen by eye
SAME = timedelta(minutes=10)  # fresh elements move a pass by seconds, not by this
MAX_CHOICES = 200
MIN_ELEVATION = 15.0  # of the list when no schedule says otherwise

# https://status.amsat.org/api: at most one query in five minutes, all satellites at once.
AMSAT_URL = "https://status.amsat.org/api/v1/summary.php?hours=72"
AMSAT_CREDIT = "Satellite status data: AMSAT, https://status.amsat.org (CC BY 4.0)"
AMSAT_EVERY = 45 * 60
AMSAT_RETRY = 3 * 3600
AMSAT_OLD = 24 * 3600  # older reports are not used any more
AMSAT_MAX = 2 * 1024 * 1024
MIN_REPORTS = 3


class PlanError(ValueError):
    def __init__(self, text: str):
        super().__init__(text)
        self.page = text  # as in satpass.SatError


NO_PLACE = "the position of the box is not set: Tracking page, or `location:`"
NO_LIST = "they could not be worked out, the log of the dashboard says why"


class NoPlace(PlanError):
    """Nobody has said where the box stands."""


# -- reports of radio amateurs ----------------------------------------------------


def parse_reports(text: str) -> dict[str, tuple[int, int]]:
    """AMSAT's summary: {satellite: (reports that heard it, all reports)}."""
    rows = json.loads(text)["data"]
    out: dict[str, tuple[int, int]] = {}
    for row in rows if isinstance(rows, list) else []:
        with contextlib.suppress(KeyError, TypeError, ValueError):
            name = satpass._norm(str(row["name"]).split("_[")[0])
            count, what = int(row["report_count"]), str(row["report"]).strip().lower()
            if not name or not 0 < count < 100_000:
                continue
            heard, total = out.get(name, (0, 0))
            out[name] = (heard + (0 if what == "not heard" else count), total + count)
    return out


def _fetch_reports() -> str:  # pragma: no cover - network
    from . import __version__, online

    online.need()

    req = urllib.request.Request(AMSAT_URL, headers={"User-Agent": f"sdrbox/{__version__}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read(AMSAT_MAX + 1)
    if len(data) > AMSAT_MAX:
        raise ValueError("the answer is too large")
    return data.decode("utf-8")


class Reports:
    """AMSAT's reports of the last three days, asked for in the background."""

    def __init__(
        self,
        enabled: bool = True,
        fetch: Callable[[], str] = _fetch_reports,
        clock: Callable[[], float] = time.time,
    ):
        self.enabled = enabled
        self.heard: dict[str, tuple[int, int]] = {}
        self.at: float | None = None
        self.error: str | None = None
        self._fetch = fetch
        self._clock = clock
        self._next = 0.0
        self._lock = threading.Lock()

    def due(self) -> bool:
        return self.enabled and self._clock() >= self._next

    def refresh(self) -> None:
        """One query if it is time for one. Slow: not for a request's thread."""
        if not self.due() or not self._lock.acquire(blocking=False):
            return
        try:
            self._next = self._clock() + AMSAT_EVERY
            self.heard = parse_reports(self._fetch())
            self.at, self.error = self._clock(), None
        except Exception as exc:
            self._next = self._clock() + AMSAT_RETRY
            self.error = str(exc) or type(exc).__name__
            log.info("no reports from AMSAT: %s", exc)
        finally:
            self._lock.release()

    def of(self, sat: satcatalog.Satellite) -> tuple[int, int] | None:
        if self.at is None or self._clock() - self.at > AMSAT_OLD:
            return None
        for name in (sat.amsat, *sat.names):
            if name and (got := self.heard.get(satpass._norm(name))):
                return got
        return None


# -- how promising a pass is ---------------------------------------------------------


@dataclass(frozen=True)
class Rating:
    worth: float  # 0 to 1
    chance: float
    reasons: tuple[str, ...]

    @property
    def stars(self) -> int:
        return 3 if self.worth >= GOOD else 2 if self.worth >= FAIR else 1


def climb(elevation: float) -> float:
    """What the height of a pass is worth: little at 10 degrees, all from 55 on."""
    return max(0.0, min(1.0, (elevation - 5) / 50)) ** 0.6


def rate(
    sat: satcatalog.Satellite,
    links: tuple[satcatalog.Downlink, ...],
    elevation: float,
    reports: tuple[int, int] | None = None,
    own: tuple[int, int] | None = None,
    checked: Any = None,
) -> Rating:
    """`reports` and `own` are (times heard, times tried)."""
    reasons = []
    best = max(links, key=lambda d: max(VALUE[m] for m in d.modes) * (EVENT if d.event else 1))
    value = max(VALUE[m] for m in best.modes) * (EVENT if best.event else 1)
    if best.event:
        reasons.append(f"event until {best.ends:%d %B}: {best.note}" if best.ends else best.note)
    if reports and reports[1] >= MIN_REPORTS:
        chance = (reports[0] + 1) / (reports[1] + 2)
        reasons.append(f"heard in {reports[0]} of {reports[1]} reports to AMSAT in 3 days")
    elif sat.heard:
        chance = (sat.heard[0] + 1) / (sat.heard[1] + 2)
        when = f" ({checked:%B %Y})" if checked else ""
        reasons.append(f"SatNOGS stations heard it {sat.heard[0]} of {sat.heard[1]} times{when}")
    else:
        chance = UNKNOWN
    if best.event:
        chance = max(chance, EVENT_CHANCE)
    if own and own[1]:
        chance = (own[0] + OWN_WEIGHT * chance) / (own[1] + OWN_WEIGHT)
        reasons.append(f"this box read it in {own[0]} of {own[1]} recorded passes")
    worth = min(1.0, value * chance * climb(elevation))
    return Rating(round(worth, 3), round(chance, 2), tuple(r for r in reasons if r))


def own_results(notes: list[dict], now: datetime) -> dict[str, tuple[int, int]]:
    """{satellite: (passes that gave something, passes decoded)} of this box."""
    out: dict[str, tuple[int, int]] = {}
    for note in notes:
        if note.get("kind") != "signals" or note.get("state") not in ("done", "empty"):
            continue
        try:
            old = now - datetime.fromisoformat(note["time"])
        except (KeyError, TypeError, ValueError):
            continue
        if old > timedelta(days=OWN_DAYS):
            continue
        name = satpass._norm(str(note.get("satellite")))
        good, all_ = out.get(name, (0, 0))
        out[name] = (good + (note["state"] == "done"), all_ + 1)
    return out


# -- what people chose ----------------------------------------------------------------


class Choices:
    """Passes to record, or to leave out, whatever their rating."""

    def __init__(self, path: Path | None, clock: Callable[[], datetime]):
        self.path = path
        self._clock = clock
        self._lock = threading.Lock()
        self.items: list[dict] = []
        if path:
            with contextlib.suppress(OSError, ValueError):
                self.items = self._chosen(fileio.read_json(path))

    def _chosen(self, doc: Any) -> list[dict]:
        rows = doc.get("choices") if isinstance(doc, dict) else None
        rows = rows if isinstance(rows, list) else []
        return [c for c in rows if self._valid(c)][:MAX_CHOICES]

    @staticmethod
    def _valid(c: Any) -> bool:
        try:
            datetime.fromisoformat(c["start"]).astimezone(UTC)
            return isinstance(c["satellite"], str) and isinstance(c["record"], bool)
        except (KeyError, TypeError, ValueError):
            return False

    def _find(self, satellite: str, start: datetime) -> dict | None:
        return next(
            (
                c
                for c in self.items
                if c["satellite"] == satellite
                and abs(datetime.fromisoformat(c["start"]) - start) < SAME
            ),
            None,
        )

    def get(self, satellite: str, start: datetime) -> bool | None:
        got = self._find(satellite, start)
        return got["record"] if got else None

    def set(self, satellite: str, start: datetime, record: bool | None) -> None:
        with self._lock:
            if self.path:
                self.items = self._chosen(fileio.json_to_change(self.path))
            old = self._find(satellite, start)
            keep = self._clock() - timedelta(days=1)
            items = [
                c
                for c in self.items
                if c is not old and datetime.fromisoformat(c["start"]) > keep
            ]  # fmt: skip
            if record is not None:
                if len(items) >= MAX_CHOICES:
                    raise PlanError("too many passes chosen")
                at = start.astimezone(UTC).isoformat(timespec="seconds")
                items.append({"satellite": satellite, "start": at, "record": record})
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_name(self.path.name + ".tmp")
                tmp.write_text(json.dumps({"choices": items}, indent=1) + "\n", encoding="utf-8")
                fileio.replace(tmp, self.path)
            self.items = items


# -- the plan ----------------------------------------------------------------------------


class Planner:
    """Rates passes for the scheduler, and lists them for people.

    With a schedule that tunes for each pass, the list is that schedule's. Without
    one it is what such a schedule would do, so that one sees what there is."""

    def __init__(
        self,
        config: Any,
        scheduler: Any = None,
        reports: Reports | None = None,
        state: Path | None = None,
        notes: Callable[[], list[dict]] = list,
        elements: satpass.ElementSource | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        self.config = config
        self.real = scheduler
        self.elements = elements
        self.clock = clock or (lambda: datetime.now(UTC))
        settings = (getattr(config, "sections", None) or {}).get("satellites") or {}
        enabled = bool(settings.get("amsat_reports", True)) if isinstance(settings, dict) else True
        self.reports = reports or Reports(enabled)
        self.choices = Choices(state, self.clock)
        self._notes = notes
        self._own: tuple[float, dict] = (0.0, {})
        self._made: Any = None
        self._lock = threading.Lock()
        self.reload(config)

    def reload(self, config: Any) -> None:
        self.config = config
        self.catalog = satcatalog.load(config)
        self._made = None
        if self.real is not None:
            self._tell(self.real)

    def _tell(self, sch: Any) -> None:
        sch.rate = lambda s, p: self.rating(p, s.span).worth
        sch.chosen = lambda s, p: self.choices.get(p.satellite, p.aos)

    def scheduled(self) -> list[Any]:
        found = getattr(self.real, "schedules", None) or []
        return [s for s in found if s.tune and s.enabled]

    def scheduler(self) -> Any:
        """The one that records, else a stand-in that only plans."""
        if self.scheduled():
            return self.real
        with self._lock:
            if self._made is None:
                self._made = self._stand_in()
            return self._made

    def _stand_in(self) -> Any:
        from . import scheduler

        place = (getattr(self.config, "sections", None) or {}).get("location")
        if place is None:
            raise NoPlace(NO_PLACE)
        schedule = scheduler.Schedule(
            name="",
            station="",
            device="",
            satellites=satcatalog.names([satcatalog.GROUP], self.catalog),
            min_elevation=MIN_ELEVATION,
            horizon=scheduler.TUNED_HORIZON,
            location=satpass.Location.parse(place),
            tune=True,
            per_day=scheduler.PER_DAY,
        )
        made = scheduler.Scheduler(
            self.config, schedules=[schedule], elements=self.elements, clock=self.clock
        )
        self._tell(made)
        return made

    def own(self) -> dict[str, tuple[int, int]]:
        at, found = self._own
        if time.monotonic() - at > 60 or not at:
            found = own_results(self._notes(), self.clock())
            self._own = (time.monotonic(), found)
        return found

    def links(self, p: satpass.Pass, span=None) -> tuple[Any, tuple]:
        sat = self.catalog.find(p.satellite)
        tuned = satcatalog.tuning(sat, p.aos, span) if sat else None
        return sat, tuned.downlinks if tuned else ()

    def rating(self, p: satpass.Pass, span=None) -> Rating:
        sat, links = self.links(p, span)
        if not links:
            return Rating(0.0, 0.0, ("sends nothing now",))
        if all(d.modes == ("gr",) for d in links) and not satpictures.gr_satellites():
            return Rating(0.0, 0.0, ("only gr-satellites reads it, which is not installed",))
        return rate(
            sat,
            links,
            p.max_elevation,
            self.reports.of(sat),
            self.own().get(satpass._norm(sat.name)),
            self.catalog.checked,
        )

    def orbits(self) -> dict[str, satpass.Orbit]:
        """Of every satellite in the list, for the pointing page. {} until loaded."""
        with contextlib.suppress(PlanError, ValueError):
            sch = self.scheduler()
            if sch._orbits is None:
                sch._load_orbits_in_background()
            return dict(sch._orbits or {})
        return {}

    def rows(self, hours: float = 24, wait: bool = False) -> dict:
        """The passes of the next hours, first to last, and what is planned with them."""
        satpass._sgp4_api()
        sch = self.scheduler()
        now = self.clock()
        window = timedelta(hours=hours)
        if wait:
            sch.orbits()
        tuned = {s.name: s for s in sch.schedules if s.tune}
        # The lock is held for the first search, a second or so for the whole list.
        runs = [
            r
            for r in sch.plan(now, window, wait=wait, everything=True)
            if r.worth is not None and r.schedule in tuned
        ]
        with sch._lock:
            runs += [
                r
                for r in sch.finished.values()
                if r.worth is not None and r.end > now - timedelta(hours=12)
            ]
        orbits = sch._orbits or {}
        rows = []
        for r in sorted(runs, key=lambda r: r.start):
            s = tuned.get(r.schedule)
            p = satpass.Pass(
                r.satellite, r.start, r.end, r.max_elevation or 0.0, r.start, bool(r.northbound)
            )
            sat, links = self.links(p, s.span if s else None)
            rating = self.rating(p, s.span if s else None)
            rows.append(
                {
                    "satellite": r.satellite,
                    "about": sat.about if sat else "",
                    "start": r.start.isoformat(timespec="seconds"),
                    "end": r.end.isoformat(timespec="seconds"),
                    "max_elevation": r.max_elevation,
                    "worth": max(0.0, rating.worth),
                    "stars": rating.stars,
                    "reasons": list(rating.reasons),
                    "downlinks": [
                        {
                            "freq": d.freq,
                            "modes": list(d.modes),
                            "what": ", ".join(satcatalog.MODES[m] for m in d.modes),
                            "note": d.note,
                        }
                        for d in links
                    ],
                    # planned, retrying, running, done, failed, skipped or left
                    "status": r.status if s and (s.station or r.status == "left") else "best",
                    "why": r.reason,
                    "picked": r.picked,
                    "track": _track(orbits.get(r.satellite), s, r),
                }
            )
        names = list(tuned)
        return {
            "now": now.isoformat(timespec="seconds"),
            "hours": hours,
            "schedules": [n for n in names if n],
            "loading": sch._orbits is None,
            "satellites": len(self.catalog.satellites),
            "checked": self.catalog.checked.isoformat() if self.catalog.checked else None,
            "passes": rows,
            "errors": list(dict.fromkeys(sch.errors))[:5],
            "reports": {
                "on": self.reports.enabled,
                "at": self.reports.at,
                "error": self.reports.error,
                "credit": AMSAT_CREDIT,
            },
        }

    def one(self, satellite: str, start: str) -> dict:
        """Everything about one pass of the list: where the satellite is every few
        seconds, what its Doppler shift does, and whether it is in the sun."""
        try:
            at = datetime.fromisoformat(start)
        except ValueError:
            raise PlanError("start is not a time") from None
        if at.tzinfo is None or abs(at - self.clock()) > timedelta(days=3):
            raise PlanError("only passes of these days can be shown")
        sat = self.catalog.find(satellite)
        sch = self.scheduler()
        orbit = (sch._orbits or {}).get(sat.name) if sat else None
        place = next((s.location for s in sch.schedules if s.tune and s.location), None)
        if sat is None or orbit is None or place is None:
            raise PlanError("the orbit of this satellite is not known")
        near = satpass.passes(
            orbit, place, at - timedelta(minutes=2), at + timedelta(minutes=20), 0
        )
        if not near:
            raise PlanError("no such pass")
        p = min(near, key=lambda p: abs(p.aos - at))
        # The orbit may use a different name (ISS (ZARYA) for ISS). Keep the
        # catalogue entry already matched to these elements by NORAD number.
        tuned = satcatalog.tuning(sat, p.aos)
        links = tuned.downlinks if tuned else ()
        length = (p.los - p.aos).total_seconds()
        step = max(5.0, math.ceil(length / MAX_STEPS))
        rows, seen = [], []
        for k in range(int(length / step) + 1):
            when = p.aos + timedelta(seconds=k * step)
            up, az = satpass.look_angles(orbit.teme(when), place, when)
            lit = orbit.sunlit(when)
            rows.append(
                [
                    round(k * step, 1),
                    round(az, 1),
                    round(up, 1),
                    round(orbit.distance(place, when)),
                    round(orbit.height(when)),
                    round(orbit.doppler(place, when), 9),
                    int(lit),
                ]
            )
            if lit and up > 10 and _sun_height(place, when) < DARK:
                seen.append(k * step)
        speed = 2 * math.pi * (6371 + rows[len(rows) // 2][4]) / (orbit.period_min * 60)
        return {
            "satellite": sat.name,
            "start": p.aos.isoformat(timespec="seconds"),
            "end": p.los.isoformat(timespec="seconds"),
            "columns": ["s", "azimuth", "elevation", "km", "height_km", "share", "sunlit"],
            "rows": rows,
            "downlinks": [
                {"freq": d.freq, "what": ", ".join(satcatalog.MODES[m] for m in d.modes)}
                for d in links
            ],
            "period_min": round(orbit.period_min, 1),
            "inclination": round(orbit.inclination, 1),
            "speed_kms": round(speed, 2),
            "age_days": round(abs(orbit.age_days(p.aos)), 1),
            # Seconds in which the sky is dark and the satellite is not.
            "visible": [seen[0], seen[-1]] if len(seen) > 1 else None,
        }

    def choose(self, satellite: str, start: str, record: bool | None) -> None:
        if self.catalog.find(satellite) is None:
            raise PlanError("no such satellite")
        try:
            at = datetime.fromisoformat(start)
        except ValueError:
            raise PlanError("start is not a time") from None
        if at.tzinfo is None:
            raise PlanError("start needs its time zone")
        if abs(at - self.clock()) > timedelta(days=3):
            raise PlanError("only passes of the next days can be chosen")
        if record and not self.scheduled():
            raise PlanError("no schedule records satellites: see docs/amateur-satellites.md")
        self.choices.set(satellite, at, record)


def _sun_height(place: satpass.Location, when: datetime) -> float:
    far = tuple(150e6 * v for v in satpass.sun_direction(when))
    return satpass.look_angles(far, place, when)[0]


def _track(orbit: satpass.Orbit | None, schedule: Any, run: Any) -> list[list[float]]:
    """[[seconds since the start, azimuth, elevation]] through a pass."""
    if orbit is None or schedule is None:
        return []
    length = (run.end - run.start).total_seconds()
    out = []
    with contextlib.suppress(satpass.SatError):
        for k in range(TRACK_POINTS):
            at = run.start + timedelta(seconds=length * k / (TRACK_POINTS - 1))
            el, az = satpass.look_angles(orbit.teme(at), schedule.location, at)
            out.append([round(length * k / (TRACK_POINTS - 1)), round(az, 1), round(el, 1)])
    return out


# -- dashboard and command line --------------------------------------------------------------


def make_extension(args, config, manager):
    from .extensions import Extension

    class SatellitePlan(Extension):
        name = "satplan"
        script = "satplan.js"
        page = "decode"

        def __init__(self):
            from .scheduler import ScheduleError, element_source

            settings = getattr(manager, "settings", None)
            self.demo = bool(getattr(settings, "demo", False))
            data = Path(settings.data_dir) if settings else None
            state = None if self.demo else native(getattr(args, "satplan_file", None) or STATE)
            try:
                self.planner = Planner(
                    config,
                    getattr(manager, "scheduler", None),
                    state=state,
                    notes=lambda: _notes(data),
                    elements=element_source(config, getattr(args, "tle_file", None)),
                )
            except (satcatalog.CatalogError, ScheduleError) as exc:
                raise SystemExit(f"error: {exc}") from None
            if self.demo:
                self.planner.reports.enabled = False
            self._stop = threading.Event()
            self._asked = threading.Event()  # somebody looks at the list
            self._thread: threading.Thread | None = None

        def attach(self, m):
            m.subscribe("reloaded", self.planner.reload)
            m.subscribe("moved", self.planner.reload)
            m.satellite_orbits = self.planner.orbits
            m.satellite_choices = self.planner.choices  # weathersats.py keeps its own there too

        def start(self):
            def loop():
                while not self._stop.is_set():
                    # Reports are asked for only where they are used.
                    with faults.guard(manager, "satplan", "satellite reports are not renewed"):
                        if self.planner.scheduled() or self._asked.is_set():
                            self._asked.clear()
                            self.planner.reports.refresh()
                    self._asked.wait(60)

            self._thread = threading.Thread(target=loop, name="satellite reports", daemon=True)
            self._thread.start()

        def stop(self):
            self._stop.set()
            self._asked.set()

        def routes(self, app):
            from fastapi import Body, HTTPException

            def said(exc: PlanError | satpass.SatError) -> str:
                """What the page may show of an error; the rest stays in the log."""
                if exc.page != str(exc):
                    log.warning("satellite passes: %s", exc)
                return exc.page

            @app.get("/api/satplan")
            def plan(hours: float = 24):
                self._asked.set()
                try:
                    got = self.planner.rows(min(max(hours, 1), 48))
                except NoPlace:
                    return {"error": NO_PLACE, "passes": []}
                except satpass.NoSgp4:
                    return {"error": satpass.NEEDS_SGP4, "passes": []}
                except (satpass.SatError, ValueError):  # PlanError too
                    # It may name files and settings of the box: not for the page.
                    log.exception("the list of satellite passes")
                    return {"error": NO_LIST, "passes": []}
                pages = {getattr(r, "path", "") for r in app.routes}
                return {**got, "pointing": "/point" in pages}

            @app.get("/api/satplan/pass")
            def one(satellite: str, start: str):
                try:
                    return self.planner.one(satellite, start)
                except (PlanError, satpass.SatError) as exc:
                    raise HTTPException(404, said(exc)) from None

            @app.post("/api/satplan/choose")
            def choose(
                satellite: str = Body(max_length=60),
                start: str = Body(max_length=40),
                record: bool | None = Body(default=None),
            ):
                try:
                    self.planner.choose(satellite, start, record)
                except PlanError as exc:
                    raise HTTPException(409, said(exc)) from None
                except OSError as exc:
                    raise HTTPException(500, f"could not save: {exc}") from None
                return {"ok": True}

    return SatellitePlan()


def _notes(data: Path | None) -> list[dict]:
    return satpictures.Decoder(data).passes(300) if data else []


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--satplan-file", help=f"where chosen satellite passes are kept (default {STATE})"
    )


def add_commands(sub) -> None:
    p = sub.add_parser("satplan", help="amateur satellite passes worth recording")
    p.add_argument("--hours", type=float, default=24)
    p.add_argument("--all", action="store_true", help="every pass, not only the best ones")
    p.add_argument("--utc", action="store_true", help="show times in UTC")
    p.add_argument("--tle-file", help="orbital elements (TLE or OMM JSON) instead of CelesTrak")
    p.set_defaults(func=cmd_satplan)


def for_command(conf: Any, scheduler: Any, elements: satpass.ElementSource) -> Planner:
    """The plan as the service makes it: AMSAT's reports, this box's own results, and what
    people chose. Without it a command rates passes by their height alone."""
    from .boxconf import data_dir

    planner = Planner(
        conf, scheduler, state=native(STATE), notes=lambda: _notes(data_dir()), elements=elements
    )
    planner.reports.refresh()
    return planner


def cmd_satplan(args, out) -> int:
    from . import config as cfg
    from .cli import _table
    from .scheduler import ScheduleError, Scheduler, element_source, parse_schedules

    try:
        conf = cfg.load(args.config)
        source = element_source(conf, args.tle_file)
        schedules = parse_schedules(conf)
        real = Scheduler(conf, schedules=schedules, elements=source) if schedules else None
        planner = for_command(conf, real, source)
        got = planner.rows(args.hours, wait=True)
    except (cfg.ConfigError, ScheduleError, satcatalog.CatalogError, PlanError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    except satpass.SatError as exc:
        out.write(f"error: {exc}\n")
        return 1

    def show(iso: str, fmt: str) -> str:
        t = datetime.fromisoformat(iso)
        return (t.astimezone(UTC) if args.utc else t.astimezone()).strftime(fmt)

    rows = [["START", "END", "SATELLITE", "MAX", "WORTH", "MHZ", "WHAT", "PLAN"]]
    for p in got["passes"]:
        if p["status"] == "left" and not args.all:
            continue
        first = p["downlinks"][0] if p["downlinks"] else None
        rows.append(
            [
                show(p["start"], "%a %H:%M"),
                show(p["end"], "%H:%M"),
                p["satellite"],
                f"{p['max_elevation']:.0f}°",
                "*" * p["stars"],
                re.sub(r"0+$", "", f"{first['freq'] / 1e6:.4f}") if first else "",
                first["what"] if first else "",
                ""
                if p["status"] == "best"
                else p["status"] + (f": {p['why']}" if p["why"] else ""),
            ]
        )
    _table(rows, out)
    if not got["schedules"]:
        out.write("No schedule records them yet: see docs/amateur-satellites.md\n")
    for e in got["errors"]:
        out.write(f"warning: {e}\n")
    if planner.reports.at:
        out.write(AMSAT_CREDIT + "\n")
    return 0
