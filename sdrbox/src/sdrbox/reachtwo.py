"""Two antennas in one picture: which space does only one of them cover, and what
does a second one add (a part of the 3D reception map, reachparts.py).

An antenna here is a radio in one antenna setup. Two of them are two radios of the
same time, or one radio before and after a change of its antenna. There are two
measures:

    bodies   how far aircraft are heard at every height and in every direction,
             ever, half of the time and 9 times of 10 (reachmiss.py), of both, and
             how much of that space only one of them covers
    pairs    for two radios of the same time the fair one: every minute of an
             aircraft that was heard by both, by one of them only, or by neither.
             What one radio hears was certainly there for the other one: a better
             witness than the gaps in its own reception

A minute counts for a pair only while both radios were receiving something, so a
radio that was off or busy with another job misses nothing. What neither of them
heard, before or after, nobody here knows of.

    GET /api/reception/two?days=30&a=2.rtl&b=2.nesdr    a, b: setup.radio

Pure Python, and no question to anybody outside.
"""

from __future__ import annotations

import bisect
import itertools
import math
import random
from collections.abc import Callable, Iterable
from typing import Any

from . import coverage, reachmiss
from .reach3d import (
    FREQS,
    KM,
    LEVELS,
    N,
    Place,
    ceiling_of,
    classify,
    elevation,
    merge,
    slant_km,
)
from .reachmiss import AZ_DEG, AZ_N, ENOUGH_MIN, GAP_S, LOST_S, MINUTE_S
from .reachparts import Part, day_of
from .reachplan import FEW_MIN, RINGS_KM, ring_of

NEAR_S = 30.0  # a radio stores an aircraft once a minute: that far apart is the same minute
QUIET_S = 300.0  # nothing at all for longer than this: the radio was off
# A silence ends after LOST_S at the latest, and is carried on for three minutes. What
# happened before that is settled, and the two radios can be compared.
SETTLED_S = LOST_S + 240.0
MAX_ROWS = 200_000  # some 15 MB
MAX_RADIOS = 6  # in pairs: 15
COUNTS = ("both_a", "only_a", "both_b", "only_b", "neither")
HERE = ("both", "only_a", "only_b", "neither")
A_LITTLE, A_LOT = (
    3.0,
    10.0,
)  # % one radio adds to the other: not worth it below, well worth it above
SHAPES = {"far": None, "half": 0.5, "most": 0.9}


class Two(Part):
    name = "two"
    tables = ("two_pairs",)
    schema = """
        CREATE TABLE IF NOT EXISTS two_pairs (
            setup INTEGER NOT NULL, day INTEGER NOT NULL, a TEXT NOT NULL, b TEXT NOT NULL,
            az INTEGER NOT NULL, ring INTEGER NOT NULL,
            both_a INTEGER NOT NULL, only_a INTEGER NOT NULL,
            both_b INTEGER NOT NULL, only_b INTEGER NOT NULL,
            neither INTEGER NOT NULL,
            PRIMARY KEY (setup, day, a, b, az, ring)
        ) WITHOUT ROWID
    """

    def __init__(self, engine: Any):
        super().__init__(engine)
        # The demo's second radio: {(setup, radio): {table: {day: cells}}}.
        self.made: dict[tuple[int, str], dict[str, dict[int, dict]]] = {}
        self.reset()

    def reset(self) -> None:
        # aircraft -> [(time, radio, heard, setup, direction, ring)]
        self._seen: dict[str, list[tuple]] = {}
        self._lost: dict[tuple[str, str, str], float] = {}  # aircraft and pair -> last by neither
        self._on: dict[str, set[int]] = {}  # radio -> steps of 10 s in which it heard anything
        self._newest = self._done = -math.inf
        self._found: dict[tuple, list[int]] = {}

    # -- collecting ---------------------------------------------------------------
    def minute(self, setup: int, device: str, ident: str, fix: Any, heard: bool,
               cell: tuple[tuple, list]) -> None:  # fmt: skip
        key, v = cell
        self._seen.setdefault(ident, []).append(
            (fix.ts, device, heard, setup, key[2] * 5 // AZ_DEG, ring_of(v[KM]))
        )
        if heard:
            self._on.setdefault(device, set()).add(int(fix.ts // 10))
            self._newest = max(self._newest, fix.ts)

    def write(self, db: Any) -> None:
        self.settle(self._newest - SETTLED_S)
        db.executemany(
            "INSERT INTO two_pairs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT DO UPDATE SET " + ", ".join(f"{c} = {c} + excluded.{c}" for c in COUNTS),
            [(*key, *n) for key, n in self._found.items()],
        )
        self._found = {}

    def settle(self, upto: float) -> None:
        """Compare the radios in every minute before `upto` that was not compared yet."""
        if upto <= self._done:
            return
        radios = sorted(self._on, key=lambda d: -len(self._on[d]))[:MAX_RADIOS]
        on = {d: _Running(self._on[d]) for d in radios}
        pairs = list(itertools.combinations(sorted(radios), 2))
        for ident in list(self._seen):
            events = sorted(self._seen[ident])
            if pairs:
                now = [e for e in events if self._done <= e[0] < upto]
                self._compare(ident, now, events, pairs, on)
            # The next minutes look back at the ones just before them.
            left = [e for e in events if e[0] >= upto - GAP_S]
            if left:
                self._seen[ident] = left
            else:
                del self._seen[ident]
        for device, steps in list(self._on.items()):
            self._on[device] = {s for s in steps if s * 10 >= upto - 2 * QUIET_S}
            if not self._on[device]:
                del self._on[device]
        self._lost = {k: ts for k, ts in self._lost.items() if ts >= upto - MINUTE_S}
        self._done = upto

    def _compare(self, ident: str, now: list[tuple], events: list[tuple],
                 pairs: list[tuple[str, str]], on: dict[str, _Running]) -> None:  # fmt: skip
        """One aircraft: `now` are the minutes to count, `events` those around them too."""
        times: dict[str, list[float]] = {}
        for ts, device, heard, *_ in events:
            if heard:
                times.setdefault(device, []).append(ts)
        for a, b in pairs:
            silent = self._lost.get((ident, a, b), -math.inf)
            for ts, device, heard, setup, az, ring in now:
                if not (on[a].at(ts) and on[b].at(ts)):
                    continue
                by_a, by_b = _hears(times.get(a), ts), _hears(times.get(b), ts)
                if heard and device in (a, b):
                    what = "both" if by_a and by_b else "only"
                    what += "_a" if device == a else "_b"
                elif by_a or by_b or ts - silent < 0.75 * MINUTE_S:
                    continue
                else:  # known from a gap, or from a third radio
                    what, silent = "neither", ts
                    self._lost[ident, a, b] = ts
                row = self._found.setdefault((setup, day_of(ts), a, b, az, ring), [0] * len(COUNTS))
                row[COUNTS.index(what)] += 1

    def compact(self, db: Any, today: int) -> None:
        from .reception import block

        for (day,) in db.execute("SELECT DISTINCT day FROM two_pairs").fetchall():
            if (target := block(day, today)) != day:
                db.execute(
                    "INSERT INTO two_pairs SELECT setup, ?, a, b, az, ring, "
                    + ", ".join(COUNTS)
                    + " FROM two_pairs WHERE day = ? ON CONFLICT DO UPDATE SET "
                    + ", ".join(f"{c} = {c} + excluded.{c}" for c in COUNTS),
                    (target, day),
                )
                db.execute("DELETE FROM two_pairs WHERE day = ?", (day,))
        while db.execute("SELECT count(*) FROM two_pairs").fetchone()[0] > MAX_ROWS:
            db.execute("DELETE FROM two_pairs WHERE day = (SELECT min(day) FROM two_pairs)")

    # -- the demo -----------------------------------------------------------------
    def demo(self, demo: Any, setups: list[int]) -> None:
        """The second radio of the demo hears aircraft too, for some days and in here
        only: its antenna stands on the other side of the roof."""
        self.made = {}
        setup, (first, second) = setups[-1], demo.devices
        since, rng = demo.now - SECOND_DAYS * 86400, random.Random(7)
        cells = self.made[setup, second] = {"cells": {}, "watched": {}}
        for (which, ident), minutes in demo.minutes.items():
            if which != 1 or minutes[0][0] < since:
                continue
            got = [second_hears(demo, second, r, rng) for _, r, _ in minutes]
            for device, heard in ((first, [m[2] for m in minutes]), (second, got)):
                there = [i for i, h in enumerate(heard) if h]
                if not there:
                    continue
                span = range(max(0, there[0] - reachmiss.AFTER), there[-1] + reachmiss.AFTER + 1)
                for i in span[: len(minutes) - span.start]:
                    ts, r, _ = minutes[i]
                    cell = demo.place.cell(r, "adsb", device, ident, ts, None)
                    if not cell:
                        continue
                    cell[1][LEVELS] = int(bool(heard[i]))
                    fix = reachmiss.Fix((ts, r["lat"], r["lon"], r["alt_m"], 800.0, None, 0.0))
                    self.minute(setup, device, ident, fix, bool(heard[i]), cell)
                    if device == second:
                        for table in ("watched", "cells")[: 1 + bool(heard[i])]:
                            merge(cells[table].setdefault(day_of(ts), {}), *cell)
        self.settle(math.inf)

    # -- answering ------------------------------------------------------------------
    def choices(self, hist: Any, home: tuple[float, float]) -> list[dict]:
        """Every antenna there is to choose: the setups at this place, the newest first,
        with the radios that heard aircraft in them."""
        from .reception import MOVED_KM

        rows = self.rows(
            hist, "cells", "SELECT setup, device, sum(n) FROM cells WHERE kind = 'adsb' GROUP BY 1, 2"
        )  # fmt: skip
        rows += [
            (*key, sum(v[N] for day in got["cells"].values() for v in day.values()))
            for key, got in self.made.items()
        ]
        setups = hist.setups()
        out = []
        for s in reversed(setups):
            if coverage.distance_km(*home, s["lat"], s["lon"]) > MOVED_KM:
                continue
            mine = sorted(((n, d) for sid, d, n in rows if sid == s["id"]), reverse=True)
            out += [
                {"id": f"{s['id']}.{d}", "setup": s["id"], "device": d, "label": s["label"],
                 "started": s["started"], "until": s["until"], "receptions": n}
                for n, d in mine
            ]  # fmt: skip
        return out

    def answer(self, days: int = 30, a: str | None = None, b: str | None = None) -> dict:
        from .reception import ReceptionError

        home, hist = self.engine._ready()
        every = self.choices(hist, home)
        named = {c["id"]: c for c in every}
        if any(x is not None and x not in named for x in (a, b)):
            raise ReceptionError("no such antenna")
        one, two = _first_choice(every)
        one, two = named.get(a, one), named.get(b, two)
        if one and two and one["id"] == two["id"]:  # the other one of the pair it starts with
            other = next((c for c in every if c["id"] != one["id"]), None)
            one, two = (one, other) if b is None or a is not None else (other, two)
        if one is None or two is None:
            return {"choices": every, "a": None, "b": None, "why": TWO_NEEDED}
        return self.cached(
            hist,
            (days, one["id"], two["id"]),
            lambda: self._answer(hist, home, days, one, two) | {"choices": every},
        )

    def _cells(self, hist: Any, c: dict, since: int | None, table: str) -> dict[tuple, list]:
        made = self.made.get((c["setup"], c["device"]))
        if made is None:
            return hist.cells(c["setup"], since, "adsb", c["device"], table=table)
        out: dict[tuple, list] = {}
        for day, cells in made[table].items():
            if since is None or day >= since:
                for key, v in cells.items():
                    merge(out, key, v)
        return out

    def _answer(self, hist: Any, home: tuple[float, float], days: int, one: dict,
                two: dict) -> dict:  # fmt: skip
        setups = hist.setups()
        sides = []
        for c in (one, two):
            _, place, since = self.engine._period(home, setups, c["setup"], days)
            sides.append(_Side(place, c, self._cells(hist, c, since, "cells"),
                               self._cells(hist, c, since, "watched")))  # fmt: skip
        out = {
            "a": one["id"],
            "b": two["id"],
            "days": days,
            "demo": bool(self.made),
            "sides": [s.facts() for s in sides],
            **bodies(*sides),
            "pair": None,
        }
        if one["setup"] == two["setup"]:
            _, _, since = self.engine._period(home, setups, one["setup"], days)
            out["pair"] = self._pair(hist, one["setup"], since, one["device"], two["device"])
        return out

    def _pair(self, hist: Any, setup: int, since: int | None, a: str, b: str) -> dict:
        turned = a > b  # kept in the order of their names
        rows = self.rows(
            hist, "two_pairs",
            f"SELECT az, ring, {', '.join(f'sum({c})' for c in COUNTS)} FROM two_pairs"
            " WHERE setup = ? AND a = ? AND b = ? AND day >= ? GROUP BY az, ring",
            (setup, min(a, b), max(a, b), -(10**9) if since is None else since),
        )  # fmt: skip
        grid = [[[0.0] * len(HERE) for _ in RINGS_KM] for _ in range(AZ_N)]
        for az, ring, both_a, only_a, both_b, only_b, neither in rows:
            if turned:
                only_a, only_b = only_b, only_a
            # Each radio has a time of its own for the same minute: the middle of the two.
            grid[az][ring] = [(both_a + both_b) / 2, only_a, only_b, neither]
        return pair(grid)

    def routes(self, app: Any, ask: Callable) -> None:
        from fastapi import Query

        from .reception import MAX_DAYS

        @app.get("/api/reception/two")
        async def two(
            days: int = Query(30, ge=0, le=MAX_DAYS),
            a: str | None = Query(None, max_length=100),
            b: str | None = Query(None, max_length=100),
        ):
            return await ask(self.answer, days, a or None, b or None)


TWO_NEEDED = (
    "There is only one antenna to look at so far. It takes a second radio that hears aircraft with "
    "an antenna of its own, or the same radio before and after a change: note that change under "
    "I moved or changed the antenna when you make it."
)


class _Running:
    """When a radio was receiving: between two aircraft at most QUIET_S apart."""

    def __init__(self, steps: Iterable[int]):
        self._steps = sorted(steps)

    def at(self, ts: float) -> bool:
        i = bisect.bisect_right(self._steps, ts // 10)
        if i and self._steps[i - 1] == ts // 10:
            return True
        return 0 < i < len(self._steps) and (10 * (self._steps[i] - self._steps[i - 1]) <= QUIET_S)


def _hears(times: list[float] | None, ts: float) -> bool:
    """Whether a radio that stored an aircraft at these times (sorted, one a minute while
    it hears it) heard it at `ts` too."""
    if not times:
        return False
    i = bisect.bisect_left(times, ts)
    before = ts - times[i - 1] if i else math.inf
    after = times[i] - ts if i < len(times) else math.inf
    return after < NEAR_S or before <= NEAR_S or before + after <= GAP_S


def _first_choice(every: list[dict]) -> tuple[dict | None, dict | None]:
    """The two to start with: two radios of today, or one before and after its change."""
    if not every:
        return None, None
    now = [c for c in every if c["setup"] == every[0]["setup"]]
    if len(now) > 1:
        return now[0], now[1]
    before = next((c for c in every[1:] if c["device"] == now[0]["device"]), None)
    return (before or next(iter(every[1:]), None)), now[0]


# ---------------------------------------------------------------- the space


class _Side:
    """One of the two: its receptions and the minutes aircraft were there."""

    def __init__(self, place: Place, c: dict, cells: dict[tuple, list],
                 watched: dict[tuple, list]):  # fmt: skip
        self.c, self.cells, self.watched = c, cells, watched
        self.sight, self.agl = place.sight(c["device"])
        self.ground_m, self.base_m = place.ground_m, place.ground_m + self.agl
        self.top = ceiling_of(cells, "adsb", self.sight, place.ground_m) if cells else None
        self.limits = reachmiss.Limits(watched, place) if reachmiss.enough(watched) else None

    def facts(self) -> dict:
        there = sum(v[N] for v in self.watched.values())
        heard = sum(v[LEVELS] for v in self.watched.values())
        return {k: self.c[k] for k in ("id", "device", "label", "started", "until")} | {
            "antenna_m": self.agl,
            "receptions": sum(v[N] for v in self.cells.values()),
            "minutes": there,
            "heard_pct": round(100 * heard / there) if self.limits else None,
        }


def bodies(a: _Side, b: _Side) -> dict:
    """The space each of them covers, at the same heights, and what only one of them does."""
    if a.top is None or b.top is None:
        names = " and ".join(n for n, s in (("A", a), ("B", b)) if s.top is None)
        return {"heights": [], "shapes": {}, "unsure": f"{names} heard no aircraft in this period."}
    heights = reachmiss.heights_for(a.ground_m, max(a.top, b.top))
    # Nobody flew further out than either of them knows of.
    ends = [max(p) for p in zip(reachmiss.flown(a.watched or a.cells),
                                reachmiss.flown(b.watched or b.cells), strict=True)]  # fmt: skip
    shapes = {}
    for name, part in SHAPES.items():
        if part is None:
            two = [reachmiss.furthest(s.cells, s.sight, s.base_m, heights) for s in (a, b)]
        elif a.limits and b.limits:
            two = [reachmiss.body(s.limits, part, s.sight, s.base_m, heights) for s in (a, b)]
            for s in two:
                s["outer"] = [[min(k, e) for k, e in zip(row, ends, strict=True)]
                              for row in s["outer"]]  # fmt: skip
        else:
            continue
        got = shapes[name] = _compared(*two, heights)
        got |= {"words": _body_words(got, name), "verdict": _body_verdict(got["pct"])}
    few = [n for n, s in (("A", a), ("B", b)) if not s.limits]
    unsure = None
    if few:
        unsure = (
            f"{' and '.join(few)} watched too few aircraft in this period to say how often they are "
            f"heard: it takes {ENOUGH_MIN} minutes from {reachmiss.ENOUGH_AIRCRAFT} aircraft. So this "
            "shows the furthest ones only."
        )
    return {"heights": heights, "shapes": shapes, "unsure": unsure}


def _compared(a: dict, b: dict, heights: list[int]) -> dict:
    """Both bodies, and the parts (%) of the air that both and only one of them cover."""
    thick = [
        (heights[min(j + 1, len(heights) - 1)] - heights[max(j - 1, 0)]) / 2 or 1.0
        for j in range(len(heights))
    ]
    sums, only_a, only_b = [0.0, 0.0, 0.0], [0.0] * AZ_N, [0.0] * AZ_N
    for j, t in enumerate(thick):
        for i in range(AZ_N):
            (p, q), (r, s) = ((x["inner"][j][i], x["outer"][j][i]) for x in (a, b))
            mine, other = max(0.0, q * q - p * p), max(0.0, s * s - r * r)
            shared = max(0.0, min(q, s) ** 2 - max(p, r) ** 2)
            sums[0] += t * shared
            only_a[i] += t * (mine - shared)
            only_b[i] += t * (other - shared)
    sums[1:] = sum(only_a), sum(only_b)
    total = sum(sums) or 1.0
    return {
        **{
            k: {"outer": x["outer"], "inner": x["inner"] if any(map(any, x["inner"])) else None}
            for k, x in (("a", a), ("b", b))
        },
        "pct": dict(zip(("both", "a", "b"), (round(100 * v / total, 1) for v in sums), strict=True)),
        "km": [round(sorted(x["outer"][-1])[AZ_N // 2]) for x in (a, b)],
        "where": [where(only_a), where(only_b)],
    }  # fmt: skip


def where(land: list[float], it: str = "it") -> str:
    """Toward which side most of something lies: "nearly all of it between S and W"."""
    total = sum(land)
    if not total:
        return ""
    n = len(land)
    for part, most, words in ((0.9, 12, "nearly all"), (0.75, 15, "most")):
        for size in range(1, most + 1):
            best = max(range(n), key=lambda i: sum(land[(i + k) % n] for k in range(size)))
            if sum(land[(best + k) % n] for k in range(size)) < part * total:
                continue
            step = 360 / n
            ends = [coverage.compass((best + k) * step % 360) for k in (0.5, size - 0.5)]
            if ends[0] == ends[1]:
                return f"{words} of {it} toward {ends[0]}"
            return f"{words} of {it} between {ends[0]} and {ends[1]}"
    return "spread over many directions"


def _body_words(s: dict, name: str) -> str:
    how = {"far": "the furthest airliners were heard", "half": "half of the airliners are heard",
           "most": "9 of 10 airliners are heard"}[name]  # fmt: skip
    (km_a, km_b), pct = s["km"], s["pct"]
    text = f"In half of the directions {how} at {km_a} km or more with A, and at {km_b} km or more with B."
    air = {"far": "ever heard an aircraft", "half": "hears half of the aircraft",
           "most": "hears 9 of 10 aircraft"}[name]  # fmt: skip
    parts = [
        f"{k.upper()} alone covers {_pct(pct[k])}"
        + (f", {s['where'][i]}" if pct[k] >= A_LITTLE else "")
        for i, k in ((1, "b"), (0, "a"))
    ]
    return f"{text} Of the air where at least one of them {air}, {parts[0]}. {parts[1]}."


def _body_verdict(pct: dict[str, float]) -> str:
    if max(pct["a"], pct["b"]) < 5:
        return "Both cover nearly the same air."
    if abs(pct["b"] - pct["a"]) < 5:
        return "Both cover about as much air, but each of them some that the other one does not."
    more, less = ("B", "A") if pct["b"] > pct["a"] else ("A", "B")
    return f"{more} covers more air than {less}."


def _pct(v: float) -> str:
    return "less than 1 %" if 0 < v < 1 else f"{v:.0f} %"


# ---------------------------------------------------------------- the same minutes


def pair(grid: list[list[list[float]]]) -> dict:
    """The minutes of two radios of the same time: [direction][ring] -> HERE."""

    def total(cells: Iterable[list[float]]) -> list[int]:
        return [round(v) for v in map(sum, zip(*cells, strict=True))]

    both, only_a, only_b, neither = total(c for row in grid for c in row)
    there = both + only_a + only_b + neither
    out: dict[str, Any] = {"minutes": there, "enough": ENOUGH_MIN, "sums": None}
    if there < ENOUGH_MIN:
        out["words"] = (
            f"The two radios watched {there} minutes of aircraft while both were receiving. It takes "
            f"{ENOUGH_MIN} to say what one adds to the other."
        )
        return out
    adds = [100 * x / max(1, both + y) for x, y in ((only_a, only_b), (only_b, only_a))]
    rings = [total(row[r] for row in grid) for r in range(len(RINGS_KM))]
    while len(rings) > 1 and not sum(rings[-1]):
        rings.pop()
    return out | {
        "sums": [both, only_a, only_b, neither],
        "fields": HERE,
        "adds_pct": [round(v, 1) for v in adds],
        "ring_km": RINGS_KM[: len(rings)],
        "rings": rings,
        "directions": [total(row) for row in grid],
        "few": FEW_MIN,
        "words": _pair_words(grid, adds),
        "verdict": _verdict(*adds),
    }


def _pair_words(grid: list[list[list[float]]], adds: list[float]) -> str:
    out = []
    for name, other, k in (("B", "A", 2), ("A", "B", 1)):
        more = adds[k - 1]
        text = f"{name} adds {_pct(more)} to the aircraft minutes that {other} hears"
        if more >= A_LITTLE:
            side = where([sum(c[k] for c in row) for row in grid], "them")
            text += f", {side}{_ring_words([sum(row[r][k] for row in grid) for r in range(len(RINGS_KM))])}"
        out.append(text + ".")
    return " ".join(out)


def _ring_words(rings: list[float]) -> str:
    """At what distance four of five of them are."""
    total = sum(rings)
    beyond = [km for i, km in enumerate(RINGS_KM) if km >= 100 and sum(rings[i:]) >= 0.8 * total]
    within = [km for i, km in enumerate(RINGS_KM) if i and sum(rings[:i]) >= 0.8 * total]
    if beyond:
        return f" and beyond {beyond[-1]} km"
    return f" and within {within[0]} km" if within and within[0] <= 150 else ""


def _verdict(a_adds: float, b_adds: float) -> str:
    """Whether both are worth it."""
    low, high = sorted((a_adds, b_adds))
    if high < A_LITTLE:
        return "Both hear nearly the same aircraft. One of them is enough."
    if low < A_LITTLE:
        better, other = ("A", "B") if a_adds > b_adds else ("B", "A")
        return f"{better} alone hears nearly everything that {other} hears, so {other} is hardly worth keeping."
    if high >= A_LOT or low >= A_LOT / 2:
        return "Each of them hears aircraft that the other one misses. Keeping both is worth it."
    return (
        "Each of them hears a few aircraft that the other one misses. Keeping both brings a little."
    )


# ---------------------------------------------------------------- the demo

SECOND_DAYS = 3.0


def second_hears(demo: Any, device: str, r: dict, rng: random.Random) -> bool:
    """The demo's receiver on another made-up antenna: a little weaker, free toward the
    metal roof that stands in the way of the first one, but with a chimney toward NW."""
    km = coverage.distance_km(*demo.home, r["lat"], r["lon"])
    az = coverage.bearing_deg(*demo.home, r["lat"], r["lon"])
    sight, agl = demo.place.sight(device)
    rise = r["alt_m"] - demo.place.ground_m - agl
    deg = elevation(km, rise)
    level = demo.AT_1KM - 1.5 - 20 * math.log10(slant_km(km, rise)) + rng.gauss(0, 1.6)
    level -= classify(sight, az, km, deg, FREQS["adsb"])[1] + 11 * max(0.0, deg / 90) ** 0.8
    off = abs(coverage.angle_diff(az, 305))
    if off < 30 and deg < 12:
        level -= 13 * min(1.0, (30 - off) / 8)
    return level >= demo.LIMIT_DB
