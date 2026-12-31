"""Which satellites a look at Orbcomm, Iridium or Inmarsat heard, and which it missed.

The experiment known-senders (sdrdsp/known/sky.py) tells what it heard and when: the
frequency of each carrier or burst. A satellite is told by its Doppler shift, which its
orbit gives. What the radio itself is off is the same for all of them, so it is found
together with them: the error with which most of what was heard fits a satellite.

    Orbcomm    two frequencies for each satellite, always on
    Iridium    one frequency for all, the ring alert: a burst every few seconds from each
    Inmarsat   satellites that stand still, one frequency for each ocean region

The orbits are those of the pass planner (satpass.py), from CelesTrak or a file. They are
asked for only after somebody has looked for such a satellite. When what was heard fits no
satellite, or several equally well, nothing is judged. Nothing is transmitted, and nothing
the signals carry is read.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any, NamedTuple

from . import satpass

GROUP = {"orbcomm": "orbcomm", "iridium": "iridium-NEXT"}  # lists of CelesTrak
MAX_AGE_S = 5 * 86400.0  # of a look: today's orbits say little about an older one
# Catalogue number: its two frequencies in Hz, for those that still send
# (github.com/fbieberly/ORBCOMM-receiver, sat_db.py).
ORBCOMM = {
    40086: (137_250_000, 137_312_500), 40087: (137_250_000, 137_312_500),
    40091: (137_250_000, 137_312_500), 41179: (137_287_500, 137_737_500),
    41182: (137_287_500, 137_737_500), 41183: (137_287_500, 137_737_500),
    41184: (137_662_500, 137_800_000), 41185: (137_662_500, 137_800_000),
    41189: (137_662_500, 137_800_000), 41187: (137_460_000, 137_712_500),
    41188: (137_460_000, 137_712_500),
}  # fmt: skip
RING_HZ = 1_626_270_833
IRIDIUM_KM = 740.0  # those in use fly at 780 km, the spare ones lower
# (ocean region, Hz, longitude of its satellite), as in sdrdsp/known/sky.py.
INMARSAT = (
    ("Atlantic Ocean West", 1_537_700_000, -98.0),
    ("Atlantic Ocean East", 1_541_450_000, -54.0),
    ("Indian Ocean", 1_537_100_000, 25.0),
    ("Pacific Ocean", 1_541_450_000, 143.0),
)
STILL_KM = 42_164.0  # from the middle of the Earth
OFF_PPM = {"orbcomm": 30.0, "iridium": 5.0}  # what the radio may be off
NEAR_HZ = {"orbcomm": 250.0, "iridium": 400.0}
BURSTS = 2  # of one satellite, to have heard it
FITS = 0.6  # of what was heard


class Point(NamedTuple):
    """One satellite above the horizon during one look."""

    name: str
    az: float
    el: float
    heard: bool
    level: float | None


class _Up(NamedTuple):
    orbit: Any
    az: float
    el: float
    shift: Callable[[float], float]  # at a Unix time, as a part of the frequency


def _when(t: float) -> datetime:
    return datetime.fromtimestamp(t, UTC)


def _above(orbits: Iterable[Any], here: Any, start: float, seconds: float) -> list[_Up]:
    """Those above the horizon in the middle of a look."""
    out = []
    middle = _when(start + seconds / 2)
    for o in orbits:
        try:
            el, az = satpass.look_angles(o.teme(middle), here, middle)
            if el < 0:
                continue
            ends = [o.doppler(here, _when(start + part * seconds)) for part in (0, 0.5, 1)]
        except (satpass.SatError, ValueError, OverflowError):
            continue

        def shift(t: float, ends: list[float] = ends) -> float:
            # A parabola through three points: a look is short.
            x = 2 * (t - start) / seconds - 1 if seconds else 0.0
            a, b, c = ends
            return b + x * (c - a) / 2 + x * x * ((a + c) / 2 - b)

        out.append(_Up(o, az, el, shift))
    return out


def _error(offs: list[list[float]], reach: float, near: float) -> tuple[float | None, int]:
    """(the radio's error that explains most signals, how many). offs: for each signal what
    the radio would be off if it came from one satellite or the other."""
    best: tuple[float | None, int] = (None, 0)
    for e in sorted((o for some in offs for o in some if abs(o) <= reach), key=abs):
        close = [min((o for o in some), key=lambda o: abs(o - e), default=math.inf)
                 for some in offs]  # fmt: skip
        n = sum(abs(o - e) <= near for o in close)
        if n > best[1]:
            best = (statistics.median(o for o in close if abs(o - e) <= near), n)
    return best


def orbcomm(result: dict, orbits: Iterable[Any], here: Any, start: float,
            seconds: float) -> list[Point] | None:  # fmt: skip
    """The satellites above the horizon; None when what was heard cannot be told apart."""
    up = _above((o for o in orbits if o.catnr in ORBCOMM), here, start, seconds)
    signals = []
    for s in _dicts(result.get("senders")):
        track = [(float(t), float(hz)) for t, hz in _pairs(s.get("track"))]
        if len(track) >= 2:
            signals.append((track, s.get("level_db")))
    pairs: list[list[tuple[float, _Up]]] = []
    for track, _ in signals:
        some = []
        for u in up:
            for hz in ORBCOMM[u.orbit.catnr]:
                rest = [f - hz * (1 + u.shift(start + t)) for t, f in track]
                middle = statistics.median(rest)
                if max(abs(r - middle) for r in rest) <= 2 * NEAR_HZ["orbcomm"]:
                    some.append((middle, u))
        pairs.append(some)
    near = NEAR_HZ["orbcomm"]
    error, fit = _error([[m for m, _ in some] for some in pairs],
                        OFF_PPM["orbcomm"] * 137.5, near)  # fmt: skip
    if signals and (error is None or fit < FITS * len(signals)):
        return None
    heard: dict[int, list[float]] = {}
    for (_, level), some in zip(signals, pairs, strict=True):
        mine = [u for m, u in some if abs(m - (error or 0.0)) <= near]
        if len({u.orbit.catnr for u in mine}) > 1:
            return None  # two of them side by side on one frequency
        for u in mine:
            heard.setdefault(u.orbit.catnr, []).extend([level] if _number(level) else [])
    if fit == 1 and len(up) > 1 and _others(pairs, OFF_PPM["orbcomm"] * 137.5):
        return None  # a single carrier fits this one, or another one with another error
    return [Point(u.orbit.name, u.az, u.el, u.orbit.catnr in heard,
                  max(heard.get(u.orbit.catnr) or [None], key=lambda v: v or 0.0))
            for u in up]  # fmt: skip


def _others(pairs: list[list[tuple[float, _Up]]], reach: float) -> bool:
    """Could the one signal have come from more than one satellite?"""
    return any(len({u.orbit.catnr for m, u in some if abs(m) <= reach}) > 1 for some in pairs)


def iridium(result: dict, orbits: Iterable[Any], here: Any, start: float,
            seconds: float) -> list[Point] | None:  # fmt: skip
    """As orbcomm(): all send on one frequency, each with its own shift."""
    up = _above(orbits, here, start, seconds)
    middle = _when(start + seconds / 2)
    up = [u for u in up if u.orbit.height(middle) >= IRIDIUM_KM]
    bursts = [
        (float(s["time"]), float(s["frequency_hz"]), s.get("level_db"))
        for s in _dicts(result.get("senders"))
        if _number(s.get("time")) and _number(s.get("frequency_hz"))
    ]
    offs = [[f - RING_HZ * (1 + u.shift(start + t)) for u in up] for t, f, _ in bursts]
    near = NEAR_HZ["iridium"]
    error, fit = _error(offs, OFF_PPM["iridium"] * RING_HZ / 1e6, near)
    if bursts and (error is None or fit < max(3, FITS * len(bursts))):
        return None
    heard: dict[int, list] = {}
    for (_, _, level), some in zip(bursts, offs, strict=True):
        k = min(range(len(some)), key=lambda i: abs(some[i] - error))
        if abs(some[k] - error) <= near:
            heard.setdefault(k, []).append(level)
    out = []
    for k, u in enumerate(up):
        levels = [v for v in heard.get(k, ()) if _number(v)]
        got = len(heard.get(k, ())) >= BURSTS
        level = statistics.median(levels) if got and levels else None
        out.append(Point(u.orbit.name, u.az, u.el, got, level))
    return out


def still(lon: float, here: Any) -> tuple[float, float]:
    """(azimuth, elevation) of a satellite that stands still above the equator."""
    lat, d = math.radians(here.lat), math.radians(lon - here.lon)
    x = math.cos(lat) * math.cos(d)  # cosine of the angle between both, seen from the middle
    el = math.degrees(math.atan2(x - 6378.137 / STILL_KM, math.sqrt(max(1e-12, 1 - x * x))))
    az = math.degrees(math.atan2(math.sin(d), -math.sin(lat) * math.cos(d)))
    return az % 360, el


def inmarsat(result: dict, here: Any, centre: float, rate: float) -> list[Point]:
    """The satellites whose frequency was in the look."""
    heard = {s.get("frequency_hz"): s.get("level_db") for s in _dicts(result.get("senders"))}
    best: dict[int, Point] = {}
    for name, hz, lon in INMARSAT:
        az, el = still(lon, here)
        if el <= 0 or abs(hz - centre) > 0.3 * rate or (hz in best and best[hz].el >= el):
            continue
        level = heard.get(hz)
        best[hz] = Point(name, az, el, hz in heard, level if _number(level) else None)
    return list(best.values())


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _dicts(v: Any) -> list[dict]:
    return [s for s in v if isinstance(s, dict)] if isinstance(v, list) else []


def _pairs(v: Any) -> list[list]:
    return [p for p in v if isinstance(p, list) and len(p) == 2 and all(map(_number, p))
            ] if isinstance(v, list) else []  # fmt: skip
