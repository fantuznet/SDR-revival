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
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from . import __version__
from .adsbcompare import distance_bearing

SERVICE = "adsb.fi"
SERVICE_URL = "https://adsb.fi/"
ASK = "https://opendata.adsb.fi/api/v3/lat/{lat:.1f}/lon/{lon:.1f}/dist/{nm:d}"
ASK_S = 15.0  # between two questions
TIMEOUT_S = 20.0
MOST_BYTES = 20_000_000
NM_KM = 1.852
REACH_NM = 100
FRESH_S = 30.0  # an online position older than this says nothing
THERE_S = 30.0  # an aircraft must have been there so long to count as missed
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
    try:
        x = float(value)
    except (TypeError, ValueError):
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
    agent = f"sdrbox/{__version__} (+https://github.com/fantuznet/sdr-revival)"
    request = urllib.request.Request(url, headers={"User-Agent": agent})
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

    def own(self, docs: Iterable[dict | None], now: float) -> None:
        """What the box's receivers hear, from the aircraft.json of each."""
        for doc in docs:
            rows = doc.get("aircraft") if isinstance(doc, dict) else None
            base = _number(doc.get("now")) if rows else None
            for row in rows if isinstance(rows, list) else ():
                if not isinstance(row, dict) or not isinstance(row.get("hex"), str):
                    continue
                address = row["hex"].lower().lstrip("~")
                for key, seen in ((self.heard, "seen"), (self.placed, "seen_pos")):
                    age = _number(row.get(seen))
                    if age is not None:
                        at = min(now, base or now) - age
                        key[address] = max(key.get(address, 0.0), at)

    def online(self, planes: Iterable[Plane], now: float) -> None:
        self.answers += 1
        self.now = []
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
            heard = now - self.heard.get(plane.address, 0.0) <= HEARD_S
            if not heard and now - first < THERE_S:
                continue
            key = plane.address, int(now // MINUTE_S)
            case = self.cases.setdefault(key, Case(plane.address, bearing, km, plane.alt_m, up))
            case.heard |= heard
            case.placed |= now - self.placed.get(plane.address, 0.0) <= HEARD_S
            self.now.append((plane, case))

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
        report = {
            "service": {"name": SERVICE, "url": SERVICE_URL},
            "answers": self.answers,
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
    lines += ["", *report["advice"], f"Online data: {SERVICE}, {SERVICE_URL}"]
    return "\n".join(lines) + "\n"


def watch(
    comparison: Comparison,
    docs: Callable[[], Iterable[dict | None]],
    seconds: float,
    tell: Callable[[str], None],
    question: Callable[[tuple[float, float]], dict] | None = None,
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
            planes = read_answer(question(comparison.place), clock())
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
