"""The NCDXF/IARU HF beacons: which one is sending now, how far and in which direction.

Eighteen beacons on five continents share five frequencies. Each sends for ten
seconds on 14.100 MHz, moves up a band for the next ten seconds, and is back
three minutes later, all day, to the second. So the clock alone says who is on
the air: a signal heard at that moment means the band is open that way. Each
one sends its callsign and a dash at 100 W, then dashes at 10, 1 and 0.1 W.

    python3 -m sdrdsp beacons                     # now, from the station's position
    python3 -m sdrdsp beacons --at 2026-12-26T12:00:00Z --json
    python3 -m sdrdsp beacons --all               # the whole list, with its status

Order, places and locators: https://www.ncdxf.org/beacon/beaconlocations.html.
Times and status: https://www.ncdxf.org/beacon/beaconschedule.html. Everything
is computed here, offline. The clock must be right to a second or so.
"""

from __future__ import annotations

import json
import math
import time
from datetime import UTC, datetime

from . import site
from .aprsparse import maidenhead
from .units import distance

BANDS = (14_100_000, 18_110_000, 21_150_000, 24_930_000, 28_200_000)
SLOT_S = 10
# In the order they send: slot 0 starts each three minutes on 14.100 MHz.
BEACONS = (
    ("4U1UN", "New York, United Nations", "FN30as"),
    ("VE8AT", "Inuvik, Canada", "CP38gh"),
    ("W6WX", "Mt. Umunhum, California, USA", "CM97bd"),
    ("KH6RS", "Maui, Hawaii", "BL10ts"),
    ("ZL6B", "Masterton, New Zealand", "RE78tw"),
    ("VK6RBP", "Roleystone, Western Australia", "OF87av"),
    ("JA2IGY", "Mt. Asama, Japan", "PM84jk"),
    ("RR9O", "Novosibirsk, Russia", "NO14kx"),
    ("VR2B", "Hong Kong", "OL72bg"),
    ("4S7B", "Colombo, Sri Lanka", "MJ96wv"),
    ("ZS6DN", "Pretoria, South Africa", "KG33xi"),
    ("5Z4B", "Kimathi, Kenya", "KI88kv"),
    ("4X6TU", "Tel Aviv, Israel", "KM72jb"),
    ("OH2B", "Lohja, Finland", "KP20eh"),
    ("CS3B", "São Jorge, Madeira", "IM12jt"),
    ("LU4AA", "Buenos Aires, Argentina", "GF05tj"),
    ("OA4B", "Lima, Peru", "FH17mw"),
    ("YV5B", "Caracas, Venezuela", "FK60nd"),
)
CYCLE_S = SLOT_S * len(BEACONS)
# What NCDXF's schedule page said on STATUS_DATE. It changes, so the note is not shown
# after STATUS_DAYS.
STATUS_DATE = "2026-12-30"
STATUS_DAYS = 180
OFF_AIR = frozenset({"4U1UN", "VE8AT", "VR2B", "5Z4B", "YV5B"})


def _path(home: tuple[float, float], place: tuple[float, float]) -> tuple[float, float]:
    """Great-circle distance (km) and true bearing (degrees) from home."""
    la1, lo1, la2, lo2 = map(math.radians, (*home, *place))
    dlon = lo2 - lo1
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin(dlon / 2) ** 2
    y = math.sin(dlon) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(dlon)
    km = 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(h)))
    return km, math.degrees(math.atan2(y, x)) % 360


def sending(now: float) -> list[int]:
    """The index in BEACONS of who sends at this Unix time, one per band."""
    slot = int(now // SLOT_S)
    return [(slot - band) % len(BEACONS) for band in range(len(BANDS))]


def _noted(now: float) -> bool:
    """The note is recent enough to say something about this time."""
    at = datetime.fromisoformat(STATUS_DATE).replace(tzinfo=UTC).timestamp()
    return now - at < STATUS_DAYS * 86400


def view(home: tuple[float, float] | None, now: float) -> dict:
    """All beacons with their way from home, and who sends now on each band."""
    beacons, noted = [], _noted(now)
    for call, place, locator in BEACONS:
        at = maidenhead(locator)
        row = dict(call=call, place=place, locator=locator, off=noted and call in OFF_AIR)
        if home:
            km, bearing = _path(home, at)
            row.update(km=round(km), bearing=round(bearing) % 360)
        beacons.append(row)
    left = round(SLOT_S - now % SLOT_S, 1)
    return {
        "slot_s": SLOT_S,
        "bands": list(BANDS),
        "beacons": beacons,
        "now": [
            {"freq": freq, "call": BEACONS[i][0], "left_s": left}
            for freq, i in zip(BANDS, sending(now), strict=True)
        ],
        "status_date": STATUS_DATE if noted else None,
    }


def _way(row: dict, units: str) -> str:
    way = ""
    if "km" in row:
        far, unit = distance(row["km"], units)
        way = f"{far:6.0f} {unit} {row['bearing']:4d}°"
    return way + ("  reported off the air" if row["off"] else "")


def text_report(v: dict, now: float, everything: bool = False, units: str = "km") -> str:
    rows = {r["call"]: r for r in v["beacons"]}
    order = list(rows)
    when = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M:%S")
    status = f", status of {v['status_date']}" if v["status_date"] else ""
    lines = [f"NCDXF/IARU beacons at {when} UTC{status}"]
    for n in v["now"]:
        after = order[(order.index(n["call"]) + 1) % len(order)]
        lines.append(
            f"  {n['freq'] / 1e6:6.3f} MHz  {n['call']:6}  {rows[n['call']]['place']:30}"
            f" {_way(rows[n['call']], units)}  (next in {n['left_s']:.0f} s: {after})"
        )
    if everything:
        lines.append("")
        lines += [
            f"  {i * SLOT_S // 60}:{i * SLOT_S % 60:02d}  {r['call']:6}  {r['place']:30}"
            f" {_way(r, units)}"
            for i, r in enumerate(v["beacons"])
        ]
        lines.append("  (minute and second of each three minutes on 14.100 MHz)")
    return "\n".join(lines)


def _time(text: str) -> float:
    at = datetime.fromisoformat(text)
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).timestamp()


def add_parser(sub) -> None:
    p = sub.add_parser(
        "beacons",
        help="which NCDXF/IARU HF beacon sends now on each band, with distance and bearing",
        description=__doc__,
        formatter_class=__import__("argparse").RawDescriptionHelpFormatter,
    )
    site.add_arguments(p)
    site.add_units(p)
    p.add_argument("--at", type=_time, help="a UTC time instead of now (2026-12-26T12:00:00Z)")
    p.add_argument("--all", action="store_true", help="list all 18 beacons too")
    p.add_argument("--json", action="store_true", help="print everything as JSON")
    p.set_defaults(fn=run_cli)


def run_cli(args) -> int:
    now = time.time() if args.at is None else args.at
    try:
        home = site.resolve(args.lat, args.lon)
    except SystemExit:  # no position: the schedule is the same everywhere
        home = None
    v = view(home, now)
    if args.json:
        print(json.dumps(v, indent=2, ensure_ascii=False))
    else:
        print(text_report(v, now, args.all, args.units or site.units()))
    return 0
