"""Roughly where the antenna is, worked out from the aircraft it hears.

For somebody who has set no position, or does not want to. An aircraft says where it is, and
its signal gets weaker with the distance. How strong each one sends is not known, but it
stays the same, so every flight that passes tells which places fit and which do not. The
place that explains the ups and downs of all flights best is the antenna's.

In theory twice the distance takes 6 dB. In an hour from a real antenna it took 1 dB: most
messages were just above the noise, and the weaker ones that would have shown the loss were
never read. With 6 dB taken for granted, the best place was 189 km away. So how much the
distance takes is worked out along with the place, the same for all flights.

It takes some 25 aircraft. How sure the result is shows when parts of them are left out: the
answers move apart if a few decide. A wall is not seen that way, because it shifts them all,
so the area also grows with the directions from which nothing is heard.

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
FEW_FLIGHTS = 25
FEW_POINTS = 4
PARTS = 6  # left out one after the other
SURE_KM = 20.0  # an area larger than that is no answer
LEAST_KM = 5.0
DEAF_KM = 20.0  # more, if nearly all directions were silent
WAYS = 12  # directions
FEW_SHARE = 0.02  # of all points: a direction with less is silent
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


def _explained(flights: list[list[tuple[float, float, float, float]]], x: float, y: float) -> float:
    """How much of the changes within the flights the distance from this place explains."""
    far = both = 0.0
    for points in flights:
        away = [math.log10((a - x) ** 2 + (b - y) ** 2 + z * z + 1e-4) for a, b, z, _ in points]
        middle = sum(away) / len(away)
        for d, point in zip(away, points, strict=True):
            far += (d - middle) ** 2
            both += (d - middle) * point[3]
    return min(both, 0.0) ** 2 / far if far else 0.0  # further away must be weaker


def _deaf(flights: list[list[tuple[float, float, float, float]]], x: float, y: float) -> float:
    """The share of the directions from which hardly anything was heard."""
    ways = [0] * WAYS
    for points in flights:
        for a, b, _, _ in points:
            ways[int((math.atan2(a - x, b - y) / (2 * math.pi) % 1) * WAYS) % WAYS] += 1
    return sum(n < FEW_SHARE * sum(ways) for n in ways) / WAYS


def _best(flights: list, x: float, y: float, half: float, cells: int) -> tuple[float, float]:
    """The best place within `half` km of x, y: a grid, then a finer one round its best."""
    while half > 0.4:
        grid = [half * k / cells for k in range(-cells, cells + 1)]
        _, x, y = max(
            (_explained(flights, x + dx, y + dy), x + dx, y + dy) for dx in grid for dy in grid
        )
        half /= 2.5
    return x, y


def _place(zero: tuple[float, float], flights: list, aircraft: int) -> Place | None:
    flights.sort(key=lambda points: math.dist(points[0][:2], points[-1][:2]), reverse=True)
    flights = [points[:: max(1, len(points) // POINTS)] for points in flights[:FLIGHTS]]
    points = [p for f in flights for p in f]
    x, y = (sum(p[k] for p in points) / len(points) for k in (0, 1))
    half = max(max(abs(p[0] - x), abs(p[1] - y)) for p in points) + 20
    x, y = _best(flights, x, y, half, 8)
    others = [
        _best([f for i, f in enumerate(flights) if i % PARTS != k], x, y, 25.0, 4)
        for k in range(PARTS)
    ]
    apart = sum((a - x) ** 2 + (b - y) ** 2 for a, b in others)
    km = max(LEAST_KM, 2 * math.sqrt((PARTS - 1) / PARTS * apart))
    km += DEAF_KM * _deaf(flights, x, y)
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
