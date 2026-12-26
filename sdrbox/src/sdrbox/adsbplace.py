"""Roughly where the antenna is, worked out from the aircraft it hears.

For somebody who has set no position, or does not want to. An aircraft says where it is, and
its signal gets weaker with the distance: twice as far, 6 dB less. How strong each one sends
is not known, but it stays the same, so every flight that passes tells which places fit and
which do not. The place that fits all of them best is the antenna's.

    level of a message + 20 log10(distance)  =  the same for all messages of one aircraft

Walls and trees take 10 dB and more on one side, so single differences count up to a limit
only, and it takes some 25 aircraft. How sure the result is shows when parts of the aircraft
are left out: the answers move apart if a few of them decide.

Nothing is asked online, and nothing is kept on the disk.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field

KM_DEG = 111.2
FOOT_KM = 0.0003048
STEP_KM = 1.5  # between two points of one flight
POINTS = 8  # of one flight, spread over all of it
FLIGHTS = 60  # the ones with the longest ways
KEPT = 400
MOST_DB = 8.0  # a difference counts no more than this
FEW_FLIGHTS = 25
FEW_POINTS = 4
PARTS = 6  # left out one after the other
SURE_KM = 15.0  # an area larger than that is no answer
LEAST_KM = 5.0
FRESH_S = 5.0


@dataclass(frozen=True)
class Place:
    lat: float
    lon: float
    km: float  # the antenna is within about this
    aircraft: int


@dataclass
class Flight:
    points: list[tuple[float, float, float, float]] = field(default_factory=list)
    step: float = STEP_KM  # km between two points
    last: tuple[float, float] | None = None

    def add(self, x: float, y: float, z: float, level: float) -> None:
        if self.last and math.hypot(x - self.last[0], y - self.last[1]) < self.step:
            return
        self.last = x, y
        self.points.append((x, y, z, level))
        if len(self.points) > 2 * POINTS:
            self.points, self.step = self.points[::2], 2 * self.step


def _number(value) -> float | None:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return float(value) if ok else None


def _misfit(flights: list[list[tuple[float, float, float, float]]], x: float, y: float) -> float:
    total = 0.0
    for points in flights:
        sent = sorted(
            level + 10 * math.log10((a - x) ** 2 + (b - y) ** 2 + z * z + 1e-4)
            for a, b, z, level in points
        )
        middle = sent[len(sent) // 2]
        total += sum(min(abs(v - middle), MOST_DB) for v in sent)
    return total


def _best(flights: list, x: float, y: float, half: float, cells: int) -> tuple[float, float]:
    """The best place within `half` km of x, y: a grid, then a finer one round its best."""
    while half > 0.4:
        grid = [half * k / cells for k in range(-cells, cells + 1)]
        _, x, y = min(
            (_misfit(flights, x + dx, y + dy), x + dx, y + dy) for dx in grid for dy in grid
        )
        half /= 2.5
    return x, y


def _place(zero: tuple[float, float], flights: list, aircraft: int) -> Place | None:
    flights.sort(key=lambda points: math.dist(points[0][:2], points[-1][:2]), reverse=True)
    flights = [points[:: max(1, len(points) // POINTS)] for points in flights[:FLIGHTS]]
    points = [p for f in flights for p in f]
    x, y = (sum(p[k] for p in points) / len(points) for k in (0, 1))
    half = max(max(abs(p[0] - x), abs(p[1] - y)) for p in points) + 20
    x, y = _best(flights, x, y, half, 6)
    others = [
        _best([f for i, f in enumerate(flights) if i % PARTS != k], x, y, 25.0, 4)
        for k in range(PARTS)
    ]
    apart = sum((a - x) ** 2 + (b - y) ** 2 for a, b in others)
    km = max(LEAST_KM, 2 * math.sqrt((PARTS - 1) / PARTS * apart))
    if km > SURE_KM:
        return None
    lat = zero[0] + y / KM_DEG
    lon = zero[1] + x / KM_DEG / math.cos(math.radians(zero[0]))
    return Place(round(lat, 3), round((lon + 180) % 360 - 180, 3), round(km, 1), aircraft)


class Whereabouts:
    """Feed it aircraft.json files; ask it for the place."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._flights: dict[tuple[str, str], Flight] = {}
        self._zero: tuple[float, float] | None = None  # all km are from here
        self.place: Place | None = None  # None while too little was heard to say

    def add(self, docs: Iterable[tuple[str, dict | None]]) -> None:
        """The aircraft.json of each receiver, by its name."""
        with self._lock:
            for name, doc in docs:
                rows = doc.get("aircraft") if isinstance(doc, dict) else None
                for row in rows if isinstance(rows, list) else ():
                    if isinstance(row, dict) and isinstance(row.get("hex"), str):
                        self._row(name, row)
            while len(self._flights) > KEPT:
                del self._flights[next(iter(self._flights))]

    def _row(self, name: str, row: dict) -> None:
        lat, lon, age, level = (_number(row.get(k)) for k in ("lat", "lon", "seen_pos", "rssi"))
        feet = 0.0 if row.get("alt_baro") == "ground" else _number(row.get("alt_baro"))
        if None in (lat, lon, age, level, feet) or age > FRESH_S or abs(lat) > 85:
            return
        if self._zero is None:
            self._zero = lat, lon
        x = (
            ((lon - self._zero[1] + 180) % 360 - 180)
            * KM_DEG
            * math.cos(math.radians(self._zero[0]))
        )
        y = (lat - self._zero[0]) * KM_DEG
        flight = self._flights.setdefault((name, row["hex"].lower()), Flight())
        flight.add(x, y, feet * FOOT_KM, level)

    def work_out(self) -> None:
        """Takes a second, on a small computer some more."""
        with self._lock:
            flights = {key: list(f.points) for key, f in self._flights.items()}
            zero = self._zero
        flights = {key: points for key, points in flights.items() if len(points) >= FEW_POINTS}
        aircraft = len({key[1] for key in flights})
        enough = zero is not None and aircraft >= FEW_FLIGHTS
        self.place = _place(zero, list(flights.values()), aircraft) if enough else None

    def heard(self) -> int:
        """Aircraft that help so far. It takes FEW_FLIGHTS."""
        with self._lock:
            return len({key[1] for key, f in self._flights.items() if len(f.points) >= FEW_POINTS})
