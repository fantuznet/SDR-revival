"""What the antenna misses, and why: how often aircraft are heard, by direction,
elevation and distance (reception.py).

An aircraft that cruises does not vanish. When it was heard, was silent for some
minutes and is heard again, it flew on in between; when it was heard at 10 km
height for the last time, it was still up there a minute later. Each such minute
counts as missed, each minute with a position as heard. No online service is
asked. What this cannot know are aircraft that were never heard at all: the real
share is a little lower, most of all far out (adsbonline.py asks for those).

From the two counts follows the distance at which half of the aircraft are heard,
in every direction and elevation: the antenna's cone of coverage as a surface in
space. It leans on how often something is heard and not on how loud, because
near the limit of a receiver the reported level hardly changes with distance.

Pure Python without numpy, and no I/O.
"""

from __future__ import annotations

import bisect
import copy
import itertools
import math
import re
import statistics
from collections import OrderedDict
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any

from . import coverage
from .reach3d import (
    ALT,
    AZ_STEP,
    DEG,
    KM,
    LABELS,
    LAT,
    LEVELS,
    LON,
    LOSS,
    RANGE_MIN_KM,
    RANGE_RATIO,
    TS,
    WHO,
    N,
    Place,
    Sight,
    elevation,
    reach_of,
    slant_km,
    who_count,
)  # fmt: skip

MINUTE_S = 60.0
GAP_S = 100.0  # silent for longer than this: minutes in between were missed
LOST_S = 900.0  # silent for longer: it may have landed, or turned back
AFTER = 3  # minutes an aircraft surely flew on, or came from, at cruise height
CRUISE_M = 3000.0  # above this it does not land within these minutes
LOWEST_M = 1500.0  # nor is it carried on below this
MAX_TRACKS = 5000

AZ_N = 36
AZ_DEG = 360 // AZ_N
BANDS = (-90.0, 1.0, 2.0, 4.0, 8.0, 15.0, 30.0, 60.0, 90.0)  # elevation, degrees
SPREAD_DB = 2.5  # aircraft send with 125 to 500 W and turn their antenna away
FIRST_DB = 35.0  # half heard at 56 km, before anything is known
# How much a direction leans on its neighbours and on all of them. With these the limits of
# made-up antennas came out best, and aircraft that were left out were told best.
KEEP, REST = 0.02, 0.002
OVERHEAD_DEG = 45.0
WEAK_DB = 3.0  # below what the better directions reach: something stands there
HILL_DB = 3.0  # more loss than this over an edge: the terrain is to blame
ENOUGH_MIN = 120  # minutes heard and missed, below which nothing is said
ENOUGH_AIRCRAFT = 10
HEIGHTS_M = (300, 600, 1000, 1500, 2000, 3000, 4000, 5000, 6500, 8000, 9500, 11_000, 12_500)
SHARES = {"most": 0.9, "half": 0.5}
STEPS_DB = (3, 6, 10)
MAX_ROWS = 4000
WORDS = {
    "terrain": "behind the terrain",
    "far": "too far away",
    "weak": "weak side of the antenna",
    "overhead": "overhead",
    "chance": "usually heard there",
}
REASONS = tuple(WORDS)
FAR_KM = 500.0


# ---------------------------------------------------------------- who was there


class Fix(tuple):
    """Where an aircraft was: (time, lat, lon, metres above the sea, km/h or None,
    course or None, climb in m/s), and the level in dB where it was heard there."""

    __slots__ = ()
    ts, lat, lon, alt, kmh, course, climb = (property(lambda s, i=i: s[i]) for i in range(7))
    level = property(lambda s: s[7] if len(s) > 7 else None)


def fix_of(ts: float, r: dict, data: dict) -> Fix:
    """From a reception (reach3d.received) and the decode it came from."""
    speed, course = coverage._num(data.get("gs")), coverage._num(data.get("track"))
    climb = coverage._num(data.get("baro_rate")) or coverage._num(data.get("geom_rate")) or 0.0
    return Fix((ts, r["lat"], r["lon"], r["alt_m"], None if speed is None else speed * 1.852,
                course, climb * 0.00508, r.get("level")))  # fmt: skip


def _moved(f: Fix, seconds: float) -> Fix | None:
    """The same aircraft `seconds` later (or earlier), flying straight on."""
    if f.kmh is None or f.course is None or f.kmh < 150:
        return None
    alt = f.alt + max(-15.0, min(15.0, f.climb)) * seconds
    if f.alt < CRUISE_M or alt < LOWEST_M:
        return None
    lat, lon = coverage.destination(f.lat, f.lon, f.course, f.kmh / 3600 * seconds)
    return Fix((f.ts + seconds, lat, lon, alt, f.kmh, f.course, f.climb))


def between(a: Fix, b: Fix) -> list[Fix]:
    """The minutes missed between two receptions, when it flew straight."""
    gap = b.ts - a.ts
    if not GAP_S < gap <= LOST_S:
        return []
    km = coverage.distance_km(a.lat, a.lon, b.lat, b.lon)
    speeds = [s for s in (a.kmh, b.kmh) if s]
    if not speeds:
        return []
    flown = sum(speeds) / len(speeds) * gap / 3600
    if abs(km - flown) > 0.15 * flown + 1:
        return []  # it turned: nobody knows where it was
    n = round(gap / MINUTE_S) - 1
    out = []
    for k in range(1, n + 1):
        t = k / (n + 1)
        out.append(Fix((a.ts + gap * t, a.lat + (b.lat - a.lat) * t, a.lon + (b.lon - a.lon) * t,
                        a.alt + (b.alt - a.alt) * t, a.kmh, a.course, 0.0)))  # fmt: skip
    return out


class Watch:
    """Follows every aircraft from one stored row to the next and tells the
    minutes in which it was there and not heard.

    A minute only counts while the same radio heard another aircraft: when
    nothing at all arrives, the radio may be off or busy with something else."""

    def __init__(self) -> None:
        # Last heard, the last position, and when a minute was last counted.
        self.tracks: OrderedDict[tuple[str, str], tuple[float, Fix | None, float]] = OrderedDict()
        self.minutes: dict[str, OrderedDict[int, set[str]]] = {}
        self.newest = -math.inf

    def _on(self, device: str, ident: str, ts: float) -> bool:
        heard = self.minutes.get(device) or {}
        at = int(ts // MINUTE_S)
        return any(heard.get(m, ()) and heard[m] - {ident} for m in (at - 1, at, at + 1))

    def add(self, ts: float, device: str, ident: str, fix: Fix | None) -> list[tuple[Fix, bool]]:
        """One stored row, with its position when it has one. Rows come in about
        the order of their time. Returns the minutes it was there: heard or not."""
        self.newest = max(self.newest, ts)
        heard = self.minutes.setdefault(device, OrderedDict())
        heard.setdefault(int(ts // MINUTE_S), set()).add(ident)
        while len(heard) > 60:
            heard.popitem(last=False)
        key = (device, ident)
        last, old, counted = self.tracks.pop(key, (None, None, -math.inf))
        missed: list[Fix] = []
        if last is not None and ts - last > LOST_S:
            missed += self._ahead(old, last)
            last = old = None
        if fix is not None:
            if old is not None:  # heard without a position in between: not missed there
                missed += [m for m in between(old, fix) if m.ts > last + MINUTE_S / 2]
            elif last is None:
                missed += [m for k in range(1, AFTER + 1) if (m := _moved(fix, -MINUTE_S * k))]
        # Heard without a position is heard: the next silence starts there.
        out = [(m, False) for m in missed if self._on(device, ident, m.ts)]
        # Without a speed nobody would know what is missed of it, so it does not count as heard
        # either. And once a minute: a new squawk is stored at once.
        if fix is not None and fix.kmh is not None and ts - counted >= 0.75 * MINUTE_S:
            out.append((fix, True))
            counted = ts
        self.tracks[key] = (ts, fix if fix is not None else old, counted)
        if len(self.tracks) > MAX_TRACKS:
            self.tracks.popitem(last=False)
        return out

    @staticmethod
    def _ahead(fix: Fix | None, last: float) -> list[Fix]:
        if fix is None or last - fix.ts > MINUTE_S:
            return []
        out = [_moved(fix, last - fix.ts + MINUTE_S * k) for k in range(1, AFTER + 1)]
        return [m for m in out if m is not None]

    def ended(self) -> Iterable[tuple[str, str, list[Fix]]]:
        """Aircraft that were not heard again: (radio, aircraft, minutes missed)."""
        gone = [k for k, (last, *_) in self.tracks.items() if self.newest - last > LOST_S]
        for key in gone:
            last, fix, _ = self.tracks.pop(key)
            missed = [m for m in self._ahead(fix, last) if self._on(*key, m.ts)]
            if missed:
                yield (*key, missed)


# ---------------------------------------------------------------- how often


def share(limit_db: float, km: float) -> float:
    """The part of the aircraft at that distance that is heard, where half of
    them are at `limit_db` (20 log10 of km)."""
    x = (limit_db - 20 * math.log10(max(km, 0.05))) / SPREAD_DB
    return 1 / (1 + math.exp(-max(-40.0, min(40.0, x))))


def _band(deg: float) -> int:
    return max(0, min(len(BANDS) - 2, bisect.bisect_right(BANDS, deg) - 1))


class Limits:
    """20 log10 of the distance (km) at which half of the aircraft are heard, per
    10 degrees of azimuth and band of elevation. A direction with little traffic
    takes the value of its neighbours; `sure` holds the minutes each one has."""

    def __init__(self, cells: dict[tuple, list], place: Place):
        rows: dict[tuple[int, int], list[tuple[int, int, float]]] = {}
        self.sure = [[0] * (len(BANDS) - 1) for _ in range(AZ_N)]
        for (_, device, az, _, _, path), v in cells.items():
            if path != "direct":
                continue  # what a hill hides says nothing about the antenna
            _, agl = place.sight(device)
            at = (az * AZ_STEP // AZ_DEG, _band(v[DEG]))
            km = slant_km(v[KM], v[ALT] - place.ground_m - agl)
            rows.setdefault(at, []).append((v[LEVELS], v[N], 20 * math.log10(max(km, 0.05))))
            self.sure[at[0]][at[1]] += v[N]
        self.db = _fit(rows)

    def at(self, azimuth: float, deg: float) -> float:
        """Between the directions, without steps."""
        a = azimuth / AZ_DEG - 0.5
        i = math.floor(a)
        t = a - i
        mids = _MIDS
        k = max(0, min(len(mids) - 2, bisect.bisect_right(mids, deg) - 1))
        u = max(0.0, min(1.0, (deg - mids[k]) / (mids[k + 1] - mids[k])))
        one, two = self.db[i % AZ_N], self.db[(i + 1) % AZ_N]
        return (one[k] * (1 - t) + two[k] * t) * (1 - u) + (
            one[k + 1] * (1 - t) + two[k + 1] * t
        ) * u

    def usual(self) -> float:
        """What the better directions of this antenna reach."""
        got = []
        for a in range(AZ_N):
            n = sum(self.sure[a])
            if n >= 10:
                got.append(sum(g * s for g, s in zip(self.db[a], self.sure[a], strict=True)) / n)
        got.sort()
        return got[int(0.75 * (len(got) - 1) + 0.5)] if got else FIRST_DB

    def free(self) -> Limits:
        """The same antenna with nothing beside it: a direction that is clearly weaker
        than the better ones at that elevation becomes as good as they usually are."""
        out = copy.copy(self)
        out.db = [[*row] for row in self.db]
        for e in range(len(BANDS) - 1):
            sure = [self.db[a][e] for a in range(AZ_N) if self.sure[a][e] >= 8]
            line = sorted(sure or [row[e] for row in self.db])
            best = line[int(0.75 * (len(line) - 1) + 0.5)]
            usual = statistics.median(g for g in line if g >= best - WEAK_DB)
            for row in out.db:
                if row[e] < usual - WEAK_DB:
                    row[e] = usual
        return out


_MIDS = (0.3, 1.5, 3.0, 6.0, 11.0, 21.0, 42.0, 75.0)


def _fit(rows: dict[tuple[int, int], list[tuple[int, int, float]]]) -> list[list[float]]:
    """The most likely limits: Newton's method, one direction after the other,
    each held by its neighbours (a penalised logistic regression)."""
    bands = len(BANDS) - 1

    def push(g: float, here: list[tuple[int, int, float]]) -> tuple[float, float]:
        up = bend = 0.0
        for heard, n, x in here:
            p = 1 / (1 + math.exp(-max(-40.0, min(40.0, (g - x) / SPREAD_DB))))
            up += (heard - n * p) / SPREAD_DB
            bend += n * p * (1 - p) / SPREAD_DB**2
        return up, bend

    everything = [r for here in rows.values() for r in here]
    start = FIRST_DB
    for _ in range(12 if everything else 0):  # one limit for all, to start from
        up, bend = push(start, everything)
        start += max(-6.0, min(6.0, up / (bend + 1e-3)))
    db = [[start] * bands for _ in range(AZ_N)]
    for _ in range(40):
        most = 0.0
        for a in range(AZ_N):
            left, right = db[(a - 1) % AZ_N], db[(a + 1) % AZ_N]
            for e in range(bands):
                near = [left[e], right[e]]
                if e:
                    near.append(db[a][e - 1])
                if e < bands - 1:
                    near.append(db[a][e + 1])
                g = db[a][e]
                up, bend = push(g, rows.get((a, e), ()))
                up += KEEP * sum(v - g for v in near) + REST * (start - g)
                step = max(-5.0, min(5.0, up / (bend + KEEP * len(near) + REST)))
                db[a][e] = g + step
                most = max(most, abs(step))
        if most < 0.05:
            break
    return db


# ---------------------------------------------------------------- the shape


def heights_for(ground_m: float, ceiling_m: float) -> list[int]:
    """Heights above the sea at which the covered space is cut."""
    top = 100 * round(max(ground_m + 500.0, ceiling_m) / 100)
    return [*(h for h in HEIGHTS_M if ground_m + 250 <= h < top - 250), top]


def body(limits: Limits, part: float, sight: Sight, base_m: float, heights: list[int],
         more_db: float = 0.0) -> dict[str, list[list[float]]]:  # fmt: skip
    """Where at least `part` of the aircraft are heard: per height the furthest
    and the nearest distance (km) in each direction. The nearest is more than 0
    where the antenna is deaf overhead."""
    need = SPREAD_DB * math.log(part / (1 - part)) - more_db
    far = [1.0 * 1.04**k for k in range(int(math.log(FAR_KM) / math.log(1.04)) + 1)]
    outer: list[list[float]] = [[] for _ in heights]
    inner: list[list[float]] = [[] for _ in heights]

    def heard(az: float, km: float, hill: float, rise: float) -> bool:
        deg = elevation(km, rise)
        return deg >= hill and limits.at(az, deg) - 20 * math.log10(slant_km(km, rise)) >= need

    for a in range(AZ_N):
        az = (a + 0.5) * AZ_DEG
        hills = [sight.limit(az, km)[0] for km in far]
        for k, h in enumerate(heights):
            each = list(zip(far, hills, strict=True))
            last = next((km for km, hill in reversed(each) if heard(az, km, hill, h - base_m)), 0.0)
            first = next((km for km, hill in each if heard(az, km, hill, h - base_m)), 0.0)
            outer[k].append(round(last, 1))
            inner[k].append(0.0 if first == far[0] else round(first, 1))
    return {"outer": outer, "inner": inner}


def furthest(cells: dict[tuple, list], sight: Sight, base_m: float, heights: list[int]) -> dict:
    """The furthest reception by at least two aircraft, per height and direction,
    with the heights nobody flew at filled in from those above and below. What
    came around the terrain (reflected, scattered) is no part of the space covered."""
    slices: list[list[list[list]]] = [[[] for _ in range(AZ_N)] for _ in heights]
    edges = [(a + b) / 2 for a, b in itertools.pairwise(heights)]
    for (_, _, az, _, _, path), v in cells.items():
        if path == "beyond":
            continue
        slices[bisect.bisect_right(edges, v[ALT])][az * AZ_STEP // AZ_DEG].append(v)
    outer: list[list[float]] = [[0.0] * AZ_N for _ in heights]
    known: list[list[bool]] = [[False] * AZ_N for _ in heights]
    for a in range(AZ_N):
        got = [reach_of(slices[k][a]) for k in range(len(heights))]
        seen = [k for k, g in enumerate(got) if g]
        for k, h in enumerate(heights):
            if got[k]:
                outer[k][a], known[k][a] = round(got[k], 1), True
                continue
            low = max((j for j in seen if j < k), default=None)
            high = min((j for j in seen if j > k), default=None)
            if low is None and high is None:
                continue
            if low is None:
                guess = got[high]
            elif high is None:
                guess = got[low]
            else:
                t = (h - heights[low]) / (heights[high] - heights[low])
                guess = got[low] * (1 - t) + got[high] * t
            outer[k][a] = round(min(guess, sight.reach((a + 0.5) * AZ_DEG, h - base_m)), 1)
    return {"outer": outer, "inner": [[0.0] * AZ_N for _ in heights], "known": known}


# ---------------------------------------------------------------- why


def reason(km: float, deg: float, lost_db: float, here: float, usual: float) -> str:
    """Why an aircraft was most likely not heard: `km` away through the air, where
    half are heard at `here` (dB) that way and at `usual` the better ways."""
    if lost_db >= HILL_DB:
        return "terrain"
    x = 20 * math.log10(max(km, 0.05))
    if x <= here:
        return "chance"
    if deg >= OVERHEAD_DEG:
        return "overhead"
    return "far" if x > usual else "weak"


def _gain(rows: list[tuple[int, int, float, float]], step: float) -> float:
    """Minutes of aircraft that `step` dB more would add."""
    more = 0.0
    for heard, n, limit, km in rows:
        was = share(limit, km)
        more += (n - heard) * (share(limit + step, km) - was) / max(1e-6, 1 - was)
    return more


def flown(cells: dict[tuple, list]) -> list[float]:
    """How far out (km) aircraft were at all, in each direction or beside it: nobody
    flew further, so there is nothing to say about it."""
    ends = [0.0] * AZ_N
    for (_, _, az, *_), v in cells.items():
        a = az * AZ_STEP // AZ_DEG
        ends[a] = max(ends[a], v[KM])
    return [max(ends[a - 1], ends[a], ends[(a + 1) % AZ_N]) for a in range(AZ_N)]


def enough(cells: dict[tuple, list]) -> bool:
    """Whether enough aircraft were there to say how often they are heard."""
    who = 0
    for v in cells.values():
        who |= v[WHO]
    return sum(v[N] for v in cells.values()) >= ENOUGH_MIN and who_count(who) >= ENOUGH_AIRCRAFT


def judge(cells: dict[tuple, list], place: Place, device: str, ceiling_m: float) -> dict | None:
    """What was missed, why, and what more signal would bring; None while
    too little was watched. `cells`: minutes there (N) and heard (LEVELS)."""
    there = sum(v[N] for v in cells.values())
    who = 0
    for v in cells.values():
        who |= v[WHO]
    if not enough(cells):
        return None
    limits = Limits(cells, place)
    usual = limits.usual()
    ends = flown(cells)
    sight, agl = place.sight(device)
    base = place.ground_m + agl
    reasons = dict.fromkeys(REASONS, 0)
    by_way = [dict.fromkeys(("heard", *REASONS), 0) for _ in range(AZ_N)]
    furthest_km = max(v[KM] for v in cells.values())
    ring = 50.0 if furthest_km > 300 else 25.0
    rings = [dict.fromkeys(("heard", *REASONS), 0) for _ in range(int(furthest_km // ring) + 1)]
    points, rows = [], []
    for (_, _, az, _, _, path), v in cells.items():
        azimuth = coverage.bearing_deg(*place.home, v[LAT], v[LON])
        km, lost = slant_km(v[KM], v[ALT] - base), 0.0 if path == "direct" else v[LOSS] / v[N]
        here = limits.at(azimuth, v[DEG])
        missed = v[N] - v[LEVELS]
        why = reason(km, v[DEG], lost, here, usual) if missed else ""
        for box in (by_way[az * AZ_STEP // AZ_DEG], rings[int(v[KM] // ring)]):
            box["heard"] += v[LEVELS]
            if missed:
                box[why] += missed
        rows.append((v[LEVELS], v[N], here - lost, km))
        if missed:
            reasons[why] += missed
            points.append([round(v[LAT], 5), round(v[LON], 5), round(v[ALT]), round(v[KM], 2),
                           round(azimuth, 1), round(v[DEG], 2), missed, v[LEVELS],
                           REASONS.index(why), round(v[TS])])  # fmt: skip
    points.sort(key=lambda p: -p[6])
    heard = sum(v[LEVELS] for v in cells.values())
    heights = heights_for(place.ground_m, ceiling_m)
    shapes = {name: body(limits, part, sight, base, heights) for name, part in SHARES.items()}
    half = shapes["half"]["outer"][-1]  # at the height of the airliners
    sights = [sight.reach((a + 0.5) * AZ_DEG, heights[-1] - base) for a in range(AZ_N)]
    more = []
    for step in STEPS_DB:
        then = body(limits, 0.5, sight, base, [heights[-1]], step)["outer"][0]
        # Directions in which the terrain ends the reach, and no longer the signal.
        ends_there = sum(km >= 0.93 * most for km, most in zip(then, sights, strict=True))
        more.append({"db": step, "minutes": round(_gain(rows, step)), "half": _outline(then),
                     "stopped": ends_there})  # fmt: skip
    for s in shapes.values():
        s["outer"] = [[min(k, e) for k, e in zip(row, ends, strict=True)] for row in s["outer"]]
    return {
        "there": there,
        "heard": heard,
        "aircraft": who_count(who),
        "from": min(v[TS] for v in cells.values()),
        "reasons": reasons,
        "ring_km": ring,
        "rings": rings,
        "directions": by_way,
        "usual_km": round(10 ** (usual / 20), 1),
        "half": _outline(half),
        "more": more,
        "heights": heights,
        "shapes": shapes,
        # The antenna's pattern in dB, from how often it hears instead of how loud.
        "pattern": [[round(g - usual, 1) if n >= 8 else None for g, n in zip(line, sure, strict=True)]
                    for line, sure in zip(limits.db, limits.sure, strict=True)],
        "bands": BANDS,
        "fields": ["lat", "lon", "alt_m", "km", "azimuth", "elevation", "missed", "heard", "why",
                   "ts"],
        "why": list(REASONS),
        "points": points[:MAX_ROWS],
    }  # fmt: skip


def _outline(km: list[float]) -> dict:
    """How far, and over how much land, by the distance in every direction."""
    ordered = sorted(km)
    area = sum(0.5 * k * k * math.radians(AZ_DEG) for k in km)
    return {"km": round(ordered[len(ordered) // 2], 1), "km2": round(area)}


# ---------------------------------------------------------------- the other bands


def lowest(cells: Iterable[tuple[tuple, list]]) -> dict:
    """How low aircraft were heard over every place: [azimuth step, ring, m]."""
    low: dict[tuple[int, int], tuple[float, int]] = {}
    for (_, _, az, _, ring, _), v in cells:
        old, who = low.get((az, ring), (math.inf, 0))
        low[(az, ring)] = min(old, v[ALT]), who | v[WHO]
    return {"az_step": AZ_STEP, "first_km": RANGE_MIN_KM, "ratio": RANGE_RATIO,
            "cells": [[a, r, round(m)] for (a, r), (m, _) in sorted(low.items())]}  # fmt: skip


def outlines(sources: dict[tuple[str, str], dict[tuple, list]],
             height_of: Callable[[tuple[str, str]], float]) -> list[dict]:  # fmt: skip
    """The reach of every band on every radio, to lay over each other."""
    out = []
    for (kind, device), cells in sources.items():
        ways: list[list[list]] = [[] for _ in range(AZ_N)]
        for key, v in cells.items():
            ways[key[2] * AZ_STEP // AZ_DEG].append(v)
        reach = [round(reach_of(w) or 0.0, 1) for w in ways]
        if any(reach):
            out.append({"kind": kind, "device": device, "label": LABELS[kind], "reach_km": reach,
                        "alt_m": round(height_of((kind, device)))})  # fmt: skip
    return sorted(out, key=lambda s: -max(s["reach_km"]))


# ---------------------------------------------------------------- satellites

SAT_HOLD_S = 20.0  # a satellite that was heard is still heard this long after
RADIO = re.compile(r"(?:^|/)\d{8}T\d{6}Z_([^_/]+)_[^/]*$")  # in the name of a recording


def passes_seen(notes: Iterable[dict], doppler: Callable[[str], dict], since: float) -> list[dict]:
    """[azimuth, elevation, heard, dB over the noise or None] every 10 s of each recorded
    pass whose satellite was recognised by its Doppler curve. Most send in bursts: between
    two of them it counts as heard, with the level of the nearer one. Direction and time of
    a real pass stay on the box: they give its place away."""
    out = []
    for note in notes:
        began = _time(note.get("time"))
        if began is None or began < since or not note.get("doppler"):
            continue
        try:
            doc = doppler(str(note.get("id")))
        except ValueError:
            continue
        own = next(
            (t for t in doc.get("tracks") or [] if t.get("expected") and t.get("sure")), None
        )
        if own is None or not doc.get("sky"):
            continue
        seen = sorted((p[0], p[3] if len(p) > 3 else None) for p in own.get("looks") or [])
        looks = [t for t, _ in seen]
        hold = min(90.0, max(SAT_HOLD_S, 1.2 * (own.get("every_s") or 0.0)))
        dots = []
        for t, az, el, _ in doc["sky"]:
            if el < 0 or t > doc.get("seconds", t):
                continue
            i = bisect.bisect_left(looks, t)
            near = min(((abs(looks[j] - t), j) for j in (i - 1, i) if 0 <= j < len(looks)),
                       default=(1e9, -1))  # fmt: skip
            heard = near[0] <= hold
            dots.append(
                [round(az, 1), round(el, 1), int(heard), seen[near[1]][1] if heard else None]
            )
        radio = RADIO.search(str(note.get("recording") or ""))
        if dots:
            out.append({"satellite": own["satellite"], "freq": own["freq"], "time": began,
                        "device": radio[1] if radio else None, "dots": dots})  # fmt: skip
    return out


def _time(text: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(text)).timestamp()
    except ValueError:
        return None
