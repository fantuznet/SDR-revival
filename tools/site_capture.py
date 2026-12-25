#!/usr/bin/env python3
"""Real aircraft receptions of a box, made fit for the public website.

The website (tools/make_site.py) shows where one real antenna heard aircraft.
Its owner's address must not come with it. Run this on the box, look at the
file it writes, then commit it:

    python3 tools/site_capture.py --messages /var/lib/sdrbox/messages.db \\
        --stations /etc/sdrbox/stations.yaml --out site/captures/coverage.json
    python3 tools/site_capture.py --reception /var/lib/sdrbox/reception.db --out …
    python3 tools/site_capture.py --check site/captures/coverage.json

Both databases are opened read-only and no radio is used. What leaves the box:

- squares of about 11 by 11 km on a fixed grid, 1 km high, and in each one a
  rough number of receptions (a power of the square root of ten)
- only squares where at least three aircraft were heard, at least 3 km up and
  25 km or more from the drawn antenna: what flies low and near tells most
  about where an antenna stands
- a random spot in a public district (SPOTS) as the place of the antenna,
  drawn again when it is close to the real one
- the month, the number of days and a rounded total

Not in the file: the position of the antenna, its distance to anything, signal
levels, terrain, times, addresses, callsigns, serial numbers. `check` refuses
any key or value it does not know; the build and the tests run it too.

The aircraft stay where they flew. So the map is true to within a square, and
the mark in its middle is not the antenna. The region does show: nobody can
take that out of a coverage map.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sqlite3
import sys
import time
from collections.abc import Iterable, Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sdrbox" / "src"))

FORMAT = 1
GRID_LAT, GRID_LON, GRID_M = 0.1, 0.15, 1000  # degrees, degrees, metres
MIN_AIRCRAFT = 3
MIN_LAYER, MAX_LAYER = 3, 14  # times GRID_M: from 3 km to under 15 km
NEAR_KM, FAR_KM = 25.0, 500.0
MAX_STEP = 12  # 10 ** (12 / 2) receptions in one square
MIN_SQUARES = 50
SPOT_STEP = 0.002  # degrees: the spot is a district, not a house
AWAY_KM = 1.5  # the spot keeps this far from the antenna
REGION_KM = 25.0  # and the antenna must be in that region, or the map makes no sense
RADIOS = ("RTL-SDR", "Airspy R2", "HackRF One", "bladeRF x115")
# Where the drawn antenna may stand: an outline (lat, lon) of districts.
SPOTS = {
    "Geneva, right bank": (
        (46.2105, 6.1445),
        (46.2195, 6.1480),
        (46.2390, 6.1420),
        (46.2340, 6.1180),
        (46.2300, 6.0860),
        (46.2165, 6.0900),
        (46.2095, 6.1200),
    ),
}
KEYS = {"format", "place", "spot", "grid", "month", "days", "receptions", "radio", "squares"}


class CaptureError(ValueError):
    pass


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    from sdrbox.coverage import distance_km as km

    return km(*a, *b)


# --------------------------------------------------------------------- reading


def _open(path: str | Path) -> sqlite3.Connection:
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


Heard = tuple[float, float, float, int, int, int]  # lat, lon, metres, count, senders, day


def from_messages(path: str | Path) -> Iterator[Heard]:
    """Every stored aircraft position this box received itself."""
    from sdrbox.reach3d import received, who_bit

    db = _open(path)
    try:
        for ts, ident, data in db.execute("SELECT ts, ident, data FROM messages WHERE kind='adsb'"):
            try:
                got = received("adsb", json.loads(data))
            except ValueError:
                continue
            if got is not None:
                yield (
                    got["lat"],
                    got["lon"],
                    got["alt_m"],
                    1,
                    who_bit(ident or ""),
                    int(ts // 86400),
                )
    finally:
        db.close()


def from_reception(path: str | Path) -> tuple[list[Heard], tuple[float, float]]:
    """The 3D reception map's summary at the antenna's present place."""
    db = _open(path)
    try:
        setups = db.execute("SELECT id, lat, lon FROM setups ORDER BY id").fetchall()
        if not setups:
            raise CaptureError("no antenna setup in the summary yet")
        home = setups[-1][1], setups[-1][2]
        here = [s for s, lat, lon in setups if distance_km(home, (lat, lon)) <= 0.1]
        rows = db.execute(
            "SELECT lat, lon, alt, n, who, day FROM cells WHERE kind='adsb'"
            f" AND setup IN ({','.join('?' * len(here))})",
            here,
        ).fetchall()
    finally:
        db.close()
    return rows, home


def home_of(stations: str | Path) -> tuple[float, float]:
    from sdrbox.config import load

    here = load(stations).sections.get("location")  # with what the dashboard saved
    if not isinstance(here, dict) or here.get("lat") is None or here.get("lon") is None:
        raise CaptureError("the stations file has no location")
    return float(here["lat"]), float(here["lon"])


# --------------------------------------------------------------- the spot


def inside(point: tuple[float, float], outline: Iterable[tuple[float, float]]) -> bool:
    ring = list(outline)
    lat, lon = point
    odd = False
    for (la1, lo1), (la2, lo2) in zip(ring, ring[1:] + ring[:1], strict=True):
        if (la1 > lat) != (la2 > lat) and lon < (lo2 - lo1) * (lat - la1) / (la2 - la1) + lo1:
            odd = not odd
    return odd


def draw_spot(place: str, home: tuple[float, float], rng: random.Random) -> list[float]:
    ring = SPOTS[place]
    lats, lons = [p[0] for p in ring], [p[1] for p in ring]
    middle = sum(lats) / len(lats), sum(lons) / len(lons)
    if distance_km(home, middle) > REGION_KM:
        raise CaptureError(f"the antenna is not in the region of: {place}")
    while True:
        spot = tuple(
            round(round(rng.uniform(min(v), max(v)) / SPOT_STEP) * SPOT_STEP, 3)
            for v in (lats, lons)
        )
        if inside(spot, ring) and distance_km(home, spot) >= AWAY_KM:
            return list(spot)


# ------------------------------------------------------------------- the file


def middle_of(square: list[int]) -> tuple[float, float]:
    return (square[0] + 0.5) * GRID_LAT, (square[1] + 0.5) * GRID_LON


def make(
    heard: Iterable[Heard],
    home: tuple[float, float],
    place: str,
    radio: str,
    rng: random.Random | None = None,
) -> dict:
    spot = draw_spot(place, home, rng or random.SystemRandom())
    squares: dict[tuple[int, int, int], list[int]] = {}
    days: set[int] = set()
    for lat, lon, alt, n, who, day in heard:
        key = math.floor(lat / GRID_LAT), math.floor(lon / GRID_LON), math.floor(alt / GRID_M)
        got = squares.setdefault(key, [0, 0])
        got[0] += n
        got[1] |= who
        days.add(day)
    from sdrbox.reach3d import who_count

    kept, total = [], 0
    for key, (n, who) in sorted(squares.items()):
        far = distance_km(tuple(spot), middle_of(list(key)))
        if (
            who_count(who) >= MIN_AIRCRAFT
            and MIN_LAYER <= key[2] <= MAX_LAYER
            and NEAR_KM <= far <= FAR_KM
        ):
            kept.append([*key, min(MAX_STEP, int(2 * math.log10(n)))])
            total += n
    if len(kept) < MIN_SQUARES:
        raise CaptureError(f"too little was heard for a map: {len(kept)} squares")
    digits = 10 ** max(0, len(str(total)) - 2)
    doc = {
        "format": FORMAT,
        "place": place,
        "spot": spot,
        "grid": [GRID_LAT, GRID_LON, GRID_M],
        "month": time.strftime("%Y-%m", time.gmtime(max(days) * 86400)),
        "days": len(days),
        "receptions": total // digits * digits,
        "radio": radio,
        "squares": kept,
    }
    check(doc)
    return doc


def check(doc: dict) -> dict:
    """Refuse a file that holds anything but what `make` puts in."""

    def need(ok: bool, what: str) -> None:
        if not ok:
            raise CaptureError(f"not fit to publish: {what}")

    def whole(v, low: int, high: int) -> bool:
        return type(v) is int and low <= v <= high

    need(isinstance(doc, dict) and set(doc) == KEYS, "unknown or missing entries")
    need(doc["format"] == FORMAT, "format")
    need(doc["place"] in SPOTS, "place")
    spot = doc["spot"]
    need(isinstance(spot, list) and len(spot) == 2, "spot")
    for v in spot:
        need(type(v) is float and abs(v / SPOT_STEP - round(v / SPOT_STEP)) < 1e-6, "spot")
    need(inside(tuple(spot), SPOTS[doc["place"]]), "the spot is outside its district")
    need(doc["grid"] == [GRID_LAT, GRID_LON, GRID_M], "grid")
    need(doc["radio"] in RADIOS, "radio")
    need(isinstance(doc["month"], str) and len(doc["month"]) == 7, "month")
    time.strptime(doc["month"], "%Y-%m")
    need(whole(doc["days"], 1, 3650), "days")
    need(whole(doc["receptions"], 1, 10**10), "receptions")
    need(len(str(doc["receptions"]).rstrip("0")) <= 2, "receptions are not rounded")
    squares = doc["squares"]
    need(isinstance(squares, list) and len(squares) >= MIN_SQUARES, "squares")
    for s in squares:
        need(isinstance(s, list) and len(s) == 4 and all(type(v) is int for v in s), "a square")
        need(MIN_LAYER <= s[2] <= MAX_LAYER and 0 <= s[3] <= MAX_STEP, "a square's height or count")
        need(NEAR_KM <= distance_km(tuple(spot), middle_of(s)) <= FAR_KM, "a square's distance")
    need(squares == sorted(squares), "the order of the squares")
    return doc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--messages", help="the message store (messages.db), with --stations")
    src.add_argument("--reception", help="the 3D reception map's summary (reception.db)")
    src.add_argument("--check", metavar="FILE", help="only check a file made before")
    ap.add_argument("--stations", help="the stations file: to keep away from its location")
    ap.add_argument("--place", choices=list(SPOTS), default=next(iter(SPOTS)))
    ap.add_argument("--radio", choices=RADIOS, help="what heard the aircraft")
    ap.add_argument("--out", help="the file to write")
    args = ap.parse_args(argv)
    try:
        if args.check:
            doc = check(json.loads(Path(args.check).read_text()))
        else:
            if not args.radio or not args.out:
                ap.error("--radio and --out are needed")
            if args.messages:
                if not args.stations:
                    ap.error("--messages needs --stations")
                heard, home = from_messages(args.messages), home_of(args.stations)
            else:
                heard, home = from_reception(args.reception)
            doc = make(heard, home, args.place, args.radio)
            Path(args.out).write_text(json.dumps(doc, separators=(",", ":")) + "\n")
    except (CaptureError, OSError, sqlite3.Error) as exc:
        print(f"site_capture: {exc}", file=sys.stderr)
        return 1
    print(
        f"{len(doc['squares'])} squares, about {doc['receptions']} receptions, {doc['days']} days"
        f" up to {doc['month']}, {doc['radio']}; antenna drawn at {doc['spot']} ({doc['place']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
