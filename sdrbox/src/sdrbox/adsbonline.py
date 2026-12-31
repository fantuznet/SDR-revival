"""What flies near the box, from an online service, beside what its own antenna hears.

The coverage pages know where aircraft were heard. They cannot tell "nothing was there"
from "one was there and the antenna missed it". An online service gives the other half:

    share heard     of the aircraft above the horizon, each counted once a minute, by
                    direction, distance and height
    missed          who flies there now and is not heard
    advice          what that says about the antenna. Nothing here goes to the decoder:
                    what the box shows was received by its own antenna.

Nothing connects on its own: `sdrbox adsb online`, or the dashboard's button, for as long
as asked. The question names the place to a tenth of a degree and a distance, no more.

The service hears only what its own feeders hear, so low aircraft can be missing there as
well. Terms of adsb.fi: personal use, one question a second, name it with a link.
"""

from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from . import fileio, moving
from .adsbcompare import distance_bearing
from .adsbmeter import Meter, demo_doc

SERVICE = "adsb.fi"
SERVICE_URL = "https://adsb.fi/"
ASK = "https://opendata.adsb.fi/api/v3/lat/{lat:.1f}/lon/{lon:.1f}/dist/{nm:d}"
ASK_S = 15.0  # between two questions
TIMEOUT_S = 20.0
MOST_BYTES = 20_000_000
NM_KM = 1.852
REACH_NM, FAR_NM = 100, 215  # the second once it hears almost that far
FRESH_S = 30.0  # an online position older than this says nothing
THERE_S = 30.0  # an aircraft must have been there so long to count
HEARD_S = 30.0  # heard: so lately by the box itself
MINUTE_S = 60.0
ROUND_KM = 8495.0  # the Earth for radio waves, which the air bends: 4/3 of its radius
ANTENNA_M = 5.0  # over the ground, unless told
FOOT_M = 0.3048
SECTOR = 30  # degrees
DISTANCES = (0, 20, 50, 100, 200, 400)  # km
HEIGHTS = (0, 1500, 6000, 15000)  # m
FEW_MINUTES, FEW_AIRCRAFT = 20, 5  # fewer than that give no share


@dataclass(frozen=True)
class Plane:
    """One aircraft in the air, as the service knows it."""

    address: str
    at: float  # when it was there
    lat: float
    lon: float
    alt_m: float
    flight: str = ""
    sends: bool = True  # its own position; others are worked out from arrival times


@dataclass
class Case:
    """One aircraft in one minute."""

    address: str
    bearing: float
    km: float
    alt_m: float
    up: float  # degrees over the horizon
    heard: bool = False
    placed: bool = False


def _number(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        x = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


def read_answer(doc: object, asked: float) -> list[Plane]:
    """The aircraft in the air from an answer in the form that ADSBexchange began and
    adsb.fi, adsb.lol and readsb share. `asked`: when, for a clock that is off."""
    if not isinstance(doc, dict):
        raise ValueError("the service answered with something else than aircraft")
    rows = doc.get("ac", doc.get("aircraft"))
    if not isinstance(rows, list):
        raise ValueError("the service answered without a list of aircraft")
    planes = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("hex"), str):
            continue
        lat, lon, age = (_number(row.get(k)) for k in ("lat", "lon", "seen_pos"))
        feet = _number(row.get("alt_geom"))
        if feet is None:
            feet = _number(row.get("alt_baro"))  # "ground" is no number
        if None in (lat, lon, feet) or row.get("alt_baro") == "ground":
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        flight = row.get("flight")
        kind = str(row.get("type", ""))
        planes.append(
            Plane(
                row["hex"].lower().lstrip("~")[:6],
                asked - (age or 0.0),
                lat,
                lon,
                feet * FOOT_M,
                flight.strip()[:8] if isinstance(flight, str) else "",
                kind.startswith("adsb") or not kind,
            )
        )
    return planes


def ask(place: tuple[float, float], nm: int = REACH_NM, opener=urllib.request.urlopen) -> dict:
    """One question to the service. ValueError with a sentence for the user if it fails."""
    url = ASK.format(lat=place[0], lon=place[1], nm=max(1, min(250, int(nm))))
    request = urllib.request.Request(url, headers={"User-Agent": "sdrbox"})
    try:
        with opener(request, timeout=TIMEOUT_S) as answer:
            data = answer.read(MOST_BYTES + 1)
        if len(data) > MOST_BYTES:
            raise ValueError(f"{SERVICE} sent far more than expected")
        return json.loads(data)
    except urllib.error.HTTPError as exc:
        why = "too many questions, wait a minute" if exc.code == 429 else f"error {exc.code}"
        raise ValueError(f"{SERVICE} refused: {why}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"no answer from {SERVICE}: {exc}") from exc


def elevation(km: float, alt_m: float, antenna_m: float) -> float:
    """Degrees over the horizon of flat ground."""
    drop = km * km / (2 * ROUND_KM)
    return math.degrees(math.atan2((alt_m - antenna_m) / 1000 - drop, max(km, 0.01)))


def _band(value: float, edges: tuple[int, ...]) -> int | None:
    for k in range(len(edges) - 1):
        if edges[k] <= value < edges[k + 1]:
            return k
    return None


@dataclass
class Sum:
    heard: int = 0
    placed: int = 0
    all: int = 0
    aircraft: set[str] = field(default_factory=set)

    def add(self, case: Case) -> None:
        self.all += 1
        self.heard += case.heard
        self.placed += case.placed
        self.aircraft.add(case.address)

    def row(self) -> dict:
        enough = self.all >= FEW_MINUTES and len(self.aircraft) >= FEW_AIRCRAFT
        return {
            "heard": self.heard,
            "placed": self.placed,
            "all": self.all,
            "aircraft": len(self.aircraft),
            "share": round(self.heard / self.all, 3) if enough else None,
        }


class Comparison:
    """Feed it the box's own aircraft.json files and the service's answers."""

    def __init__(self, place: tuple[float, float], antenna_m: float = ANTENNA_M):
        self.place, self.antenna_m = place, antenna_m
        self.cases: dict[tuple[str, int], Case] = {}
        self.since: dict[str, tuple[float, float]] = {}  # there from, and last
        self.heard: dict[str, float] = {}
        self.placed: dict[str, float] = {}
        self.now: list[tuple[Plane, Case]] = []
        self.answers = 0
        self._local_at = -math.inf
        self._untimed = False
        self.skipped_local = 0
        self.untimed_local = 0
        # Per receiver, when they have names: the last position of each aircraft, and
        # when it heard anything. `heed` is told after every answer (reachnever.py).
        self.by: dict[str, dict[str, float]] = {}
        self.on: dict[str, float] = {}
        # Only usable feeds from the latest read. Historical sightings above
        # remain valid even when a receiver disappears from the next snapshot.
        self.feeds: dict[str, float] = {}
        self.heed: Callable[[Comparison, float], None] | None = None

    def own(self, docs: Iterable[dict | None] | Mapping[str, dict | None], now: float) -> None:
        """What the box's receivers hear, from the aircraft.json of each."""
        named = docs.items() if isinstance(docs, Mapping) else ((None, doc) for doc in docs)
        latest, untimed = -math.inf, False
        feeds = {}
        for name, doc in named:
            rows = doc.get("aircraft") if isinstance(doc, dict) else None
            if not isinstance(rows, list):
                continue
            # An empty, current list reports silence. A missing or frozen
            # file says nothing. Older feeds omit "now" and use read time.
            base = _number(doc.get("now", now))
            if base is None or abs(now - base) > HEARD_S:
                continue
            by = self.by.setdefault(name, {}) if name is not None else {}
            usable = not rows
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("hex"), str):
                    continue
                address = row["hex"].lower().lstrip("~")
                for key, seen in (
                    (self.heard, "seen"),
                    (self.placed, "seen_pos"),
                    (by, "seen_pos"),
                ):
                    age = _number(row.get(seen))
                    if age is not None and age >= 0:
                        usable = True
                        at = min(now, base) - age
                        key[address] = max(key.get(address, -math.inf), at)
                        if name is not None and seen == "seen":
                            self.on[name] = max(self.on.get(name, -math.inf), at)
            if usable:
                if name is not None:
                    feeds[name] = min(now, base)
                latest = max(latest, min(now, base))
                untimed |= "now" not in doc
        self._local_at, self._untimed = latest, untimed
        self.feeds = feeds

    def online(self, planes: Iterable[Plane], now: float) -> None:
        self.answers += 1
        self.now = []
        if now - self._local_at > HEARD_S:
            self.skipped_local += 1
            self.since.clear()  # qualify again after a receiver outage
            return
        self.untimed_local += self._untimed
        for plane in planes:
            if now - plane.at > FRESH_S:
                continue
            km, bearing = distance_bearing(self.place, (plane.lat, plane.lon))
            up = elevation(km, plane.alt_m, self.antenna_m)
            if up < 0 or km > DISTANCES[-1]:
                continue
            first, last = self.since.get(plane.address, (now, now))
            if now - last > 2 * THERE_S:
                first = now
            self.since[plane.address] = first, now
            if now - first < THERE_S:  # heard or not, or the first ones would all be heard
                continue
            heard = now - self.heard.get(plane.address, -math.inf) <= HEARD_S
            key = plane.address, int(now // MINUTE_S)
            case = self.cases.setdefault(key, Case(plane.address, bearing, km, plane.alt_m, up))
            case.heard |= heard
            case.placed |= now - self.placed.get(plane.address, -math.inf) <= HEARD_S
            self.now.append((plane, case))
        if self.heed:
            self.heed(self, now)

    def reach_nm(self) -> int:
        """How far around to ask: no further than makes sense for this antenna."""
        furthest = max((c.km for c in self.cases.values() if c.heard), default=0.0)
        return FAR_NM if furthest > 0.75 * REACH_NM * NM_KM else REACH_NM

    def report(self) -> dict:
        """All that was compared so far. Shares are None where too little flew."""
        total = Sum()
        sectors = [Sum() for _ in range(360 // SECTOR)]
        distances = [Sum() for _ in DISTANCES[1:]]
        heights = [Sum() for _ in HEIGHTS[1:]]
        cells: dict[tuple[int, int], Sum] = {}
        furthest = 0.0
        for case in self.cases.values():
            total.add(case)
            way = int(case.bearing // SECTOR) % len(sectors)
            sectors[way].add(case)
            if (k := _band(case.km, DISTANCES)) is not None:
                distances[k].add(case)
                cells.setdefault((way, k), Sum()).add(case)
            if (k := _band(max(case.alt_m, 0.0), HEIGHTS)) is not None:
                heights[k].add(case)
            if case.heard:
                furthest = max(furthest, case.km)
        heard = {c.address for c in self.cases.values() if c.heard}
        notes = []
        if self.skipped_local:
            notes.append(
                f"Skipped {self.skipped_local} of {self.answers} online answers without a "
                "current local aircraft.json. Check the decoder and receiver clock."
            )
        if self.untimed_local:
            notes.append("A local feed has no timestamp. Its freshness cannot be verified.")
        report = {
            "service": {"name": SERVICE, "url": SERVICE_URL},
            "answers": self.answers,
            "skipped_local": self.skipped_local,
            "untimed_local": self.untimed_local,
            "local_notes": notes,
            "aircraft": {"heard": len(heard), "all": len(total.aircraft)},
            "total": total.row(),
            "furthest_km": round(furthest, 1) if furthest else None,
            "sectors": [
                {"from": k * SECTOR, "to": (k + 1) * SECTOR, **s.row()}
                for k, s in enumerate(sectors)
            ],
            "distances": [
                {"from": DISTANCES[k], "to": DISTANCES[k + 1], **s.row()}
                for k, s in enumerate(distances)
            ],
            "heights": [
                {"from": HEIGHTS[k], "to": HEIGHTS[k + 1], **s.row()} for k, s in enumerate(heights)
            ],
            "cells": [
                {
                    "bearing": [way * SECTOR, (way + 1) * SECTOR],
                    "km": [DISTANCES[k], DISTANCES[k + 1]],
                    **s.row(),
                }
                for (way, k), s in sorted(cells.items())
            ],
            "now": [
                {
                    "hex": plane.address,
                    "flight": plane.flight,
                    "lat": round(plane.lat, 5),
                    "lon": round(plane.lon, 5),
                    "alt_m": round(plane.alt_m),
                    "km": round(case.km, 1),
                    "bearing": round(case.bearing),
                    "up": round(case.up, 1),
                    "heard": case.heard,
                }
                for plane, case in self.now
            ],
        }
        report["advice"] = advice(report)
        return report


def _ways(sectors: list[dict]) -> list[str]:
    """Neighbouring directions as one: ["030 to 120"]."""
    starts = [s["from"] for s in sectors]
    if len(starts) == 360 // SECTOR:
        return ["all around"]
    out = []
    for start in starts:
        if (start - SECTOR) % 360 in starts:
            continue
        end = start
        while end % 360 in starts:
            end += SECTOR
        out.append(f"{start:03d} to {(end - 1) % 360 + 1:03d}")
    return out


def advice(report: dict) -> list[str]:
    """What the shares say about the antenna, in sentences. Only where enough flew."""
    out = []
    total = report["total"]
    if report.get("skipped_local") and report["skipped_local"] == report["answers"]:
        return ["There is no local evidence to judge antenna coverage."]
    if total["share"] is None:
        return ["Too few aircraft so far to say anything. Let it run on."]
    known = [s for s in report["sectors"] if s["share"] is not None]
    best = max((s["share"] for s in known), default=0.0)
    weak = [s for s in known if best >= 0.2 and s["share"] < best / 3]
    if weak:
        out.append(
            f"Little is heard from {', '.join(_ways(weak))} degrees, where aircraft are. "
            "Something stands in the way there, or the antenna is weak on that side: try "
            "another place, a higher one first."
        )
    elif len(known) >= 4 and best < 0.5:
        out.append(
            "It misses much in every direction, so no single wall is the reason. Look at "
            "the cable, the plugs and the gain, then at the height of the antenna."
        )
    near, far = report["distances"][0:2], report["distances"][2:]
    close = [d["share"] for d in near if d["share"] is not None]
    wide = [d["share"] for d in far if d["share"] is not None]
    if close and wide and min(close) >= 0.6 and max(wide) < 0.2:
        out.append(
            "Near aircraft are heard, far ones are not. They stand low over the horizon: "
            "height helps most, then an amplifier at the antenna."
        )
    if total["share"] >= 0.8 and not weak:
        out.append("It hears nearly all that flies in sight. There is little left to gain.")
    return out or ["No direction stands out."]


def table(report: dict) -> str:
    """The report for a terminal."""
    total, planes = report["total"], report["aircraft"]

    def share(row: dict) -> str:
        return "too few" if row["share"] is None else f"{100 * row['share']:.0f} %"

    lines = [
        f"Heard {planes['heard']} of {planes['all']} aircraft in sight "
        f"({total['heard']} of {total['all']} aircraft minutes)",
        "",
        f"{'':<18}{'heard':>7}{'of':>7}{'share':>10}",
    ]
    for title, rows, unit in (
        ("Direction", report["sectors"], "deg"),
        ("Distance", report["distances"], "km"),
        ("Height", report["heights"], "m"),
    ):
        lines.append(title)
        for row in rows:
            if row["all"]:
                name = f"{row['from']}-{row['to']} {unit}"
                lines.append(f"  {name:<16}{row['heard']:>7}{row['all']:>7}{share(row):>10}")
    lines += [
        "",
        *report.get("local_notes", []),
        *report["advice"],
        f"Online data: {SERVICE}, {SERVICE_URL}",
    ]
    return "\n".join(lines) + "\n"


def watch(
    comparison: Comparison,
    docs: Callable[[], Iterable[dict | None] | Mapping[str, dict | None]],
    seconds: float,
    tell: Callable[[str], None],
    question: Callable[[tuple[float, float], int], dict] | None = None,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Compare for some time. Ends early with ValueError if the first question fails;
    later ones may fail now and then."""
    end, question = clock() + seconds, question or ask
    while True:
        began = clock()
        comparison.own(docs(), began)
        try:
            planes = read_answer(question(comparison.place, comparison.reach_nm()), clock())
        except ValueError as exc:
            if not comparison.answers:
                raise
            tell(str(exc))
        else:
            now = clock()
            comparison.own(docs(), now)
            comparison.online(planes, now)
        if clock() >= end:
            return
        # Its own receivers are read more often: a message counts for some seconds.
        while (left := min(began + ASK_S, end) - clock()) > 0:
            sleep(min(left, 5.0))
            comparison.own(docs(), clock())


# -- the dashboard ---------------------------------------------------------------------

LONGEST_MIN = 24 * 60
KEEP_RUNS = 20


class _Stopped(Exception):
    pass


def demo_answer(sky, now: float) -> dict:
    """The made-up sky of a simulated box, as the service would tell it."""
    rows = [{**row, "type": "adsb_icao", "seen_pos": 0.5} for row in sky.all()]
    return {"now": now * 1000, "ac": rows}


def never_heard(manager: Any) -> Any:
    """The part of the 3D reception map that counts along (reachnever.py)."""
    parts = getattr(getattr(manager, "reception", None), "parts", ())
    return next((part for part in parts if part.name == "never"), None)


def summary(report: dict) -> dict:
    """What is kept of a comparison, to set another one beside it."""
    kept = ("aircraft", "total", "furthest_km", "sectors", "distances")
    return {key: report[key] for key in kept}


def make_extension(args, config, manager):
    import threading

    from .adsb import DEMO_CENTRE, DemoSky, read_json
    from .commands import location_of
    from .extensions import Extension
    from .trafficmap import adsb_paths

    class AdsbOnline(Extension):
        """Compares while somebody asked for it, and never starts by itself."""

        name = "adsbonline"

        def __init__(self):
            self.manager = manager
            self._lock = threading.Lock()
            self._stop = threading.Event()
            self._thread: threading.Thread | None = None
            self.comparison: Comparison | None = None
            self.started = self.until = 0.0
            self.problem: str | None = None
            self.runs: list[dict] = self._load()
            self.meter = Meter()

        @property
        def simulated(self) -> bool:
            from .inventory import SimulatedBackend

            return bool(manager.settings.demo) or isinstance(manager.backend, SimulatedBackend)

        def _file(self):
            return manager.settings.data_dir / "adsb-online.json"

        def _load(self) -> list[dict]:
            try:
                return self._runs(fileio.read_json(self._file()))
            except (OSError, ValueError):
                return []

        @staticmethod
        def _runs(runs: Any) -> list[dict]:
            return [r for r in runs if isinstance(r, dict)] if isinstance(runs, list) else []

        def place(self) -> tuple[float, float] | None:
            here = location_of(manager.config.sections)
            return here or (DEMO_CENTRE if self.simulated else None)

        @property
        def running(self) -> bool:
            return self._thread is not None and self._thread.is_alive()

        def begin(self, minutes: float) -> None:
            place = self.place()
            if place is None:
                raise ValueError("Set the antenna's position first, on the RF map.")
            if why := moving.under_way(manager):
                raise ValueError(why)
            if not 1 <= minutes <= LONGEST_MIN:
                raise ValueError(f"Between 1 and {LONGEST_MIN} minutes.")
            with self._lock:
                if self.running:
                    raise ValueError("A comparison runs already.")
                self._stop = threading.Event()
                self.comparison, self.problem = Comparison(place), None
                self.started = time.time()
                self.until = self.started + 60 * minutes
                self._thread = threading.Thread(
                    target=self._run, args=(self.comparison, self._stop), daemon=True
                )
                self._thread.start()

        def _run(self, comparison: Comparison, stop: threading.Event) -> None:
            if self.simulated:
                sky = DemoSky(comparison.place)
                docs = lambda: sky.docs(["roof"], time.time())  # noqa: E731
                question = lambda place, nm: demo_answer(sky, time.time())  # noqa: E731
            else:
                docs = lambda: {n: read_json(p) for n, p in adsb_paths(manager).items()}  # noqa: E731
                question = None

            def sleep(seconds: float) -> None:
                if stop.wait(seconds):
                    raise _Stopped
                if why := moving.under_way(manager):
                    self.problem = why
                    raise _Stopped

            def tell(text: str) -> None:
                self.problem = text

            # The 3D reception map keeps the sums, to say how many are never heard.
            beside = None if self.simulated else never_heard(manager)
            if beside is not None:
                beside.begin(comparison)
            try:
                watch(comparison, docs, self.until - time.time(), tell, question, sleep=sleep)
            except _Stopped:
                pass
            except ValueError as exc:
                self.problem = str(exc)
                return
            finally:
                if beside is not None:
                    beside.end()
            self._keep(comparison)

        def _keep(self, comparison: Comparison) -> None:
            report = comparison.report()
            if not report["total"]["all"]:
                return
            run = {"from": round(self.started), "to": round(time.time()), **summary(report)}
            self.runs = [*self.runs, run][-KEEP_RUNS:]
            try:
                self.runs = [*self._runs(fileio.json_to_change(self._file())), run][-KEEP_RUNS:]
                part = self._file().with_suffix(".tmp")
                part.parent.mkdir(parents=True, exist_ok=True)
                part.write_text(json.dumps(self.runs), encoding="utf-8")
                fileio.replace(part, self._file())
            except OSError as exc:
                self.problem = f"could not keep the result: {exc}"

        def halt(self) -> None:
            self._stop.set()
            if self._thread is not None:
                self._thread.join(timeout=5)

        def stop(self) -> None:
            self.halt()

        def payload(self) -> dict:
            comparison = self.comparison
            running = self.running
            return {
                "running": running,
                "from": self.started or None,
                "until": self.until if running else None,
                "problem": self.problem,
                "place": self.place() is not None,
                "service": {"name": SERVICE, "url": SERVICE_URL},
                "report": comparison.report() if comparison is not None else None,
                "earlier": self.runs[-KEEP_RUNS:],
            }

        def read_meter(self) -> dict:
            """Looks while somebody asks, and is idle otherwise."""
            now = time.time()
            if self.meter.due(now):
                if self.simulated:
                    docs = {"demo": demo_doc(now)}
                else:
                    docs = {name: read_json(p) for name, p in adsb_paths(manager).items()}
                self.meter.add(docs.items(), now)
            return self.meter.read(now)

        def routes(self, app) -> None:
            from fastapi import Body, HTTPException

            @app.get("/api/adsb/meter")
            def meter():
                return self.read_meter()

            @app.post("/api/adsb/meter/zero")
            def zero():
                self.read_meter()
                if not self.meter.set_zero(time.time()):
                    raise HTTPException(409, "No steady sender is heard yet.")
                return self.read_meter()

            @app.get("/api/adsb/online")
            def online():
                return self.payload()

            @app.post("/api/adsb/online")
            def begin(minutes: float = Body(10, embed=True)):
                try:
                    self.begin(minutes)
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
                return self.payload()

            @app.post("/api/adsb/online/stop")
            def end():
                self.halt()
                return self.payload()

    return AdsbOnline()
