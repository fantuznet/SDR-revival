"""Two more questions to the 3D reception map (reception.py): does this antenna hear
less at certain hours of the day, and what flew here at 18:42, heard or not?

By hour. A wall takes the same share of the aircraft at every hour, a lamp, a power
supply or a full sky does not. The plain share per hour would be unfair: at night
there may only be airliners far away, by day small ones close by. So every hour is
compared with what the other hours hear of aircraft at the same distance, direction
and height, behind the same hills. The minutes of one aircraft are heard or missed
together, so chance alone moves an hour further than its many minutes suggest: how much
is measured from how the days differ. An hour is only called worse when its whole range
lies under what was expected.

A day to play. Every minute of every aircraft of the last week, heard or missed,
with its place. These are flights over the antenna: they stay on the box.

    GET /api/reception/hours?days=30&device=&setup=&zone=Europe/Zurich
    GET /api/reception/day              what was recorded, by hour
    GET /api/reception/day?hour=499500  the flights of one hour (hours since 1970)

Both count what reachmiss.py says about the minutes: an aircraft that was heard
before and after was there in between. Pure Python without numpy.
"""

from __future__ import annotations

import bisect
import itertools
import math
import random
import statistics
import struct
import time
import zlib
from collections.abc import Callable, Iterable, Sequence
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from . import coverage
from .reach3d import ALT, AZ_STEP, DEG, KM, slant_km, who_bit, who_count
from .reachparts import Part

HOUR_S = 3600
KEEP_DAYS = 56  # counts per hour: long enough for a pattern, soon rid of an old one
MAX_HOURS = 6000  # rows, some 2 kB each at busy places: eight weeks of four radios
PLAY_DAYS = 7
MAX_FLOWN = 400_000  # aircraft minutes, about 40 bytes each
SILENT_MIN = 20  # nothing heard for this long: off, or an empty sky
XY_KM = 0.05  # steps of a place in the table of flights
ALT_M = 10.0
MAX_CLOCK_KM = 1600.0

# Aircraft are compared with others like them: 15 degrees of direction, these distances
# (km) and elevations (degrees), and in sight, over an edge or behind the terrain.
AZ_CELLS = 15 // AZ_STEP
RINGS_KM = (15, 30, 50, 80, 120, 170, 230)
RISES_DEG = (2.0, 6.0)
WAYS = {"direct": 0, "edge": 1}
AROUND = 9 * (len(RINGS_KM) + 1)  # strata of one direction
LEAN = 10.0  # minutes a stratum leans on the same distance in every direction
PACK = struct.Struct("<HHHHf")  # stratum, minutes there, heard, with a level, their dB

SURE = 3.0  # standard deviations: 24 hours are looked at, one must not stand out by chance
LEAST = 0.05  # a smaller difference is no reason to look for anything
MIN_MINUTES = 60
MIN_AIRCRAFT = 20  # in one hour of the day, over all days
MIN_DAYS = 3  # once is no habit
WEAKER_DB = 2.0
MIN_LEVELS = 30
MIN_FREE = 40  # hours of single days, before how much they differ is measured from them


# ---------------------------------------------------------------- counting


def stratum(cell: tuple[tuple, list]) -> int:
    """Which aircraft it is compared with, from its cell of the map."""
    (_, _, az, _, _, path), v = cell
    ring = bisect.bisect_right(RINGS_KM, v[KM])
    rise = bisect.bisect_right(RISES_DEG, v[DEG])
    return az // AZ_CELLS * AROUND + ring * 9 + rise * 3 + WAYS.get(path, 2)


class Hour:
    """What one radio heard and missed in one hour."""

    __slots__ = ("heard", "on", "strata", "there", "who")

    def __init__(self, there: int = 0, heard: int = 0, who: int = 0, on: int = 0, packed=b""):
        self.there, self.heard, self.who, self.on = there, heard, who, on  # on: a bit per minute
        self.strata = {s: list(v) for s, *v in PACK.iter_unpack(packed)}

    def add(self, ident: str, minute: int, where: int, heard: bool, level: float | None) -> None:
        self.there += 1
        self.heard += heard
        self.who |= who_bit(ident)
        self.on |= 1 << minute
        v = self.strata.setdefault(where, [0, 0, 0, 0.0])
        v[0] += 1
        if heard:
            v[1] += 1
            if level is not None:
                v[2] += 1
                v[3] += level

    def merge(self, other: Hour) -> Hour:
        self.there += other.there
        self.heard += other.heard
        self.who |= other.who
        self.on |= other.on
        _add(self.strata, other.strata)
        return self

    def packed(self) -> bytes:
        top = 0xFFFF
        return b"".join(
            PACK.pack(s, *(min(top, x) for x in v[:3]), v[3])
            for s, v in sorted(self.strata.items())
        )


def number_of(ident: str) -> int:
    """An aircraft as a number for the table: its ICAO address, marked when the
    decoder says it is none (~), or a hash of anything else."""
    text = ident.removeprefix("~")
    if len(text) <= 6:
        try:
            return int(text, 16) | (1 << 24 if ident[0] == "~" else 0)
        except (ValueError, IndexError):
            pass
    return 1 << 25 | zlib.crc32(ident.encode("utf-8", "replace")) & 0xFFFFFF


def name_of(number: int) -> str:
    """The address again, or ? and the hash."""
    if number >> 25:
        return f"?{number & 0xFFFFFF:06x}"
    return f"{'~' if number >> 24 else ''}{number & 0xFFFFFF:06x}"


# ---------------------------------------------------------------- by hour of the day


def _add(into: dict[int, list], more: dict[int, list]) -> None:
    for s, (n, heard, levels, level) in more.items():
        old = into.get(s)
        if old is None:
            into[s] = [n, heard, levels, level]
        else:
            old[0] += n
            old[1] += heard
            old[2] += levels
            old[3] += level


class Seen(NamedTuple):
    """One hour of one day, for `compare`."""

    hour: int  # hours since 1970
    count: Hour


def _shares(all_of: dict[int, list], less: Iterable[dict[int, list]]):
    """What share is heard in each stratum, without some of the hours; one with few
    aircraft leans on the same distance and height in every direction, that one on
    the distance, and this one on all of them."""
    fine = {s: v[:2] for s, v in all_of.items()}
    for gone in less:
        for s, v in gone.items():
            fine[s] = [fine[s][0] - v[0], fine[s][1] - v[1]]
    rough: dict[int, list] = {}
    far: dict[int, list] = {}
    n = heard = 0
    for s, (a, b) in fine.items():
        for table, key in ((rough, s % AROUND), (far, (s % AROUND) // 9 * 3 + s % 3)):
            v = table.setdefault(key, [0, 0])
            v[0] += a
            v[1] += b
        n += a
        heard += b
    if not n:
        return None
    every = heard / n
    far_of = {k: (b + LEAN * every) / (a + LEAN) for k, (a, b) in far.items()}
    rough_of = {
        k: (b + LEAN * far_of[k // 9 * 3 + k % 3]) / (a + LEAN) for k, (a, b) in rough.items()
    }
    return {s: (b + LEAN * rough_of[s % AROUND]) / (a + LEAN) for s, (a, b) in fine.items()}


def _levels(all_of: dict[int, list], less: Iterable[dict[int, list]]) -> dict[int, float]:
    """The usual level (dB, as if from 1 km) in each stratum, without some hours."""
    left = {s: v[2:4] for s, v in all_of.items()}
    for gone in less:
        for s, v in gone.items():
            left[s] = [left[s][0] - v[2], left[s][1] - v[3]]
    return {s: total / n for s, (n, total) in left.items() if n >= 3}


class _Sum:
    """Several hours together: heard, expected, and how sure that is."""

    def __init__(self) -> None:
        self.n = self.heard = self.aircraft = self.minutes = 0
        self.expected = self.noise = self.most = 0.0
        # By the first hour of the stretch: heard less expected, minutes, and what chance
        # alone would do.
        self.days: dict[int, list[float]] = {}
        self.levels, self.level = 0, 0.0

    def add(self, seen: Seen, share: dict[int, float], usual: dict[int, float], day: int) -> None:
        c = seen.count
        k = max(1, who_count(c.who))
        expected = noise = 0.0
        for s, (n, _, levels, total) in c.strata.items():
            p = share[s]
            expected += n * p
            noise += n * p * (1 - p)
            if levels and s in usual:
                self.levels += levels
                self.level += total - levels * usual[s]
        self.n += c.there
        self.heard += c.heard
        self.aircraft += k
        self.minutes += c.on.bit_count()
        self.expected += expected
        self.noise += noise
        self.most += noise * max(1.0, c.there / k)  # an aircraft counts once, whatever its minutes
        old = self.days.setdefault(day, [0.0, 0.0])
        old[0] += c.heard - expected
        old[1] += c.there

    def between(self) -> float:
        """How far the days are apart from each other, against their mean."""
        d = len(self.days)
        if d < 2:
            return 0.0
        mean = sum(r for r, _ in self.days.values()) / self.n
        return sum((r - mean * n) ** 2 for r, n in self.days.values()) * d / (d - 1)

    def told(self, others: int, clump: float | None) -> dict:
        """The shares, and the range the true one lies in almost surely. `clump`: how much
        more than chance the days differ, over all hours."""
        got, want = self.heard / self.n, self.expected / self.n
        d = len(self.days)
        spread = self.most if clump is None else self.noise * clump
        if d >= MIN_DAYS:  # this hour may differ more from day to day than the others
            spread = max(spread, self.between())
        half = SURE * math.sqrt(spread * (1 + self.n / max(1, others))) / self.n
        level = self.level / self.levels if self.levels >= MIN_LEVELS else None
        return {
            "minutes": self.n,
            "aircraft": self.aircraft,
            "days": d,
            "share": round(got, 4),
            "expected": round(want, 4),
            "low": round(max(0.0, got - half), 4),
            "high": round(min(1.0, got + half), 4),
            "level_db": None if level is None else round(level, 1),
            "at_once": round(self.n / max(1, self.minutes), 1),
        }

    def enough(self) -> bool:
        return self.n >= MIN_MINUTES and self.aircraft >= MIN_AIRCRAFT


def _clump(hours: list[_Sum]) -> float | None:
    """The minutes of one aircraft are heard or missed together, and days differ. How
    much wider that makes the spread than for minutes on their own, measured between the
    days of every hour; None while there are too few of them."""
    free = sum(len(s.days) - 1 for s in hours)
    chance = sum(s.noise for s in hours if len(s.days) > 1)
    if free < MIN_FREE or not chance:
        return None
    return max(1.0, sum(s.between() for s in hours) / chance)


def _worse(t: dict) -> bool:
    return (
        t["days"] >= MIN_DAYS and t["high"] < t["expected"] and t["expected"] - t["share"] >= LEAST
    )


def compare(rows: Sequence[Seen], hour_of: Callable[[int], int]) -> dict:
    """Every hour of the day against the others: 24 rows, and the stretches that are
    clearly worse. `hour_of` turns hours since 1970 into the hour on somebody's clock,
    so a change to summer time moves nothing."""
    groups: list[list[Seen]] = [[] for _ in range(24)]
    sums: list[dict[int, list]] = [{} for _ in range(24)]
    total: dict[int, list] = {}
    for seen in rows:
        h = hour_of(seen.hour)
        groups[h].append(seen)
        _add(sums[h], seen.count.strata)
    for each in sums:
        _add(total, each)
    every = sum(s.count.there for s in rows)

    def summed(hours: Iterable[int], start: int, less: set[int]) -> _Sum | None:
        """These hours against all but those left out."""
        hours = list(hours)
        gone = [sums[h] for h in less | set(hours)]
        share = _shares(total, gone)
        if share is None:
            return None
        usual, out = _levels(total, gone), _Sum()
        for h in hours:
            for seen in groups[h]:
                out.add(seen, share, usual, seen.hour - (h - start) % 24)
        return out if out.n else None

    clump: float | None = None

    def look(less: set[int]) -> list[dict]:
        nonlocal clump
        each = [summed([h], h, less) for h in range(24)]
        clump, out = _clump([s for s in each if s]), []
        for h, s in enumerate(each):
            if s is None or not s.enough():
                out.append(
                    {"hour": h, "state": "little", "minutes": sum(q.count.there for q in groups[h])}
                )
            else:
                t = s.told(every - s.n, clump)
                out.append({"hour": h, "state": "worse" if _worse(t) else "usual"} | t)
        return out

    hours, found = look(set()), set()
    for _ in range(3):  # what is expected must not come from hours that are worse themselves
        now = {t["hour"] for t in hours if t["state"] == "worse"}
        if now == found or len(now) > 8:
            break
        found = now
        hours = look(found)
    worse = []
    for start, n in _stretches({t["hour"] for t in hours if t["state"] == "worse"}):
        inside = [(start + k) % 24 for k in range(n)]
        s = summed(inside, start, found)
        t = s.told(every - s.n, clump)
        gap = t["expected"] - t["share"]
        fine = [q["at_once"] for q in hours if q["state"] == "usual"]
        worse.append(
            {"from": start, "to": (start + n) % 24, **t,
             "last": max(s.days) * HOUR_S,
             "days_worse": sum(r / m <= -gap / 2 for r, m in s.days.values() if m),
             # No other hour has as many aircraft and is fine: they may drown each other.
             "busiest": max(fine, default=0.0) < 0.9 * t["at_once"]}
        )  # fmt: skip
    worse.sort(key=lambda t: t["share"] - t["expected"])
    ranges = [t["high"] - t["share"] for t in hours if t["state"] != "little"]
    return {
        "hours": hours,
        "worse": worse,
        "minutes": every,
        "heard": sum(s.count.heard for s in rows),
        "days": len({s.hour // 24 for s in rows}),
        # A drop smaller than this would not show yet.
        "shows_from": round(max(LEAST, statistics.median(ranges)), 3) if ranges else None,
    }


def _stretches(hours: set[int]) -> list[tuple[int, int]]:
    """(first hour, how many) of neighbours, over midnight too."""
    if len(hours) == 24:
        return [(0, 24)]
    out = []
    for h in sorted(hours):
        if (h - 1) % 24 not in hours:
            n = 1
            while (h + n) % 24 in hours:
                n += 1
            out.append((h, n))
    return out


def verdict(got: dict, past: int = 0) -> list[str]:
    """What the comparison says, in words. `past`: minutes past the full hour at which
    an hour begins on this clock (India: 30)."""
    if not got["minutes"]:
        return ["No aircraft was followed in this period yet."]
    known = [t for t in got["hours"] if t["state"] != "little"]
    if not any(t["days"] >= MIN_DAYS for t in known):
        return [
            f"Too little to say anything about hours yet: {got['minutes']:,} minutes of aircraft on"
            f" {got['days']} day{'s' if got['days'] != 1 else ''}. An hour counts from"
            f" {MIN_AIRCRAFT} aircraft on {MIN_DAYS} days on."
        ]
    if not got["worse"]:
        return [
            f"No hour stands out: in each of the {len(known)} hours of the day with enough"
            " aircraft, this antenna hears about as many of them as their places let one expect."
            f" A drop of less than {100 * got['shows_from']:.0f} percentage points would not show"
            " yet."
        ]
    out = []
    for k, t in enumerate(got["worse"][:3]):
        clock = f"{t['from']:02d}:{past:02d} and {t['to']:02d}:{past:02d}"
        out.append(
            f"Between {clock} this antenna hears {100 * t['share']:.0f} % of the aircraft, where"
            f" {100 * t['expected']:.0f} % would be expected from where they fly. It was like that"
            f" on {t['days_worse']} of {t['days']} days." + ("" if k else " " + why(t))
        )
    return out


def why(t: dict) -> str:
    """What was measured about the reason, and no more."""
    level = t["level_db"]
    if level is not None and level <= -WEAKER_DB:
        return (
            f"Those it does hear arrive {-level:.0f} dB weaker than at other hours from the same"
            " places. So less signal gets through, rather than more noise: look at what changes on"
            " the way to the radio, such as the power of an amplifier or another radio on the"
            " same antenna."
        )
    if t["busiest"]:
        return (
            f"At no other hour are so many aircraft in the air ({t['at_once']:.0f} at once): their"
            " messages can drown each other, and that alone may explain it."
        )
    same = "" if level is None else "the signals it hears are as strong as usual and "
    return (
        f"Then {same}the box sees no more aircraft than at hours without a loss. That fits something nearby"
        " that is switched on at this time and makes noise: a power supply, a lamp, a screen, a"
        " solar inverter, another transmitter. What it is was not measured. Switch things off one"
        " by one to find it."
    )


# ---------------------------------------------------------------- a day to play


def silences(hours: Iterable[tuple[int, int]], first: float, last: float) -> list[list[int]]:
    """[from, to] in seconds of every stretch without an aircraft, from (hour, bits of
    its minutes): the box or the radio was off, or nobody came by."""
    on = sorted((h, bits) for h, bits in hours if bits)
    out, before = [], int(first // 60)
    for h, bits in on:
        if bits.bit_count() == 60 and before == h * 60:
            before += 60
            continue
        for m in range(60):
            if bits >> m & 1:
                at = h * 60 + m
                if at - before >= SILENT_MIN:
                    out.append([before * 60, at * 60])
                before = max(before, at + 1)
    if last // 60 - before >= SILENT_MIN:
        out.append([before * 60, int(last // 60) * 60])
    return out


def tracks(rows: Iterable[tuple[int, int, int, int, int, int]]) -> list[list]:
    """One row per aircraft from (second, aircraft, x, y, height, heard) in the order of
    time: its name, then seconds, x, y and height, each first in full and then the
    step from the one before, and 1 for heard, 0 for missed."""
    ways: dict[int, list[list[int]]] = {}
    for t, who, *v in rows:
        ways.setdefault(who, []).append([t, *v])
    out = []
    for who, points in ways.items():
        steps = [points[0][:4]] + [
            [b - a for a, b in zip(p[:4], q[:4], strict=True)]
            for p, q in itertools.pairwise(points)
        ]
        out.append([name_of(who), *(list(c) for c in zip(*steps, strict=True)),
                    "".join(str(p[4]) for p in points)])  # fmt: skip
    return out


def start_hour(hours: list[list[int]], until: float) -> int | None:
    """Where to begin: the morning of the last whole day, when half of its aircraft are up."""
    day = [h for h in hours if h[0] >= until // HOUR_S - 24 and (h[0] + 1) * HOUR_S <= until]
    most = max((h[1] for h in day), default=0)
    busy = [h[0] for h in day if 2 * h[1] >= most]
    quiet = [h for h in busy if h - 1 not in busy]
    return (quiet or busy or [None])[0] if day else hours[0][0] if hours else None


# ---------------------------------------------------------------- the part


class Hours(Part):
    name = "hours"
    tables = ("hourly", "flown")
    schema = """
        CREATE TABLE IF NOT EXISTS hourly (
            setup INTEGER NOT NULL, device TEXT NOT NULL, hour INTEGER NOT NULL,
            there INTEGER NOT NULL, heard INTEGER NOT NULL, who INTEGER NOT NULL,
            live INTEGER NOT NULL, strata BLOB NOT NULL,
            PRIMARY KEY (setup, device, hour)
        );
        CREATE TABLE IF NOT EXISTS flown (
            t INTEGER NOT NULL, who INTEGER NOT NULL, device TEXT NOT NULL,
            setup INTEGER NOT NULL, x INTEGER NOT NULL, y INTEGER NOT NULL,
            alt INTEGER NOT NULL, heard INTEGER NOT NULL,
            PRIMARY KEY (t, who, device)
        ) WITHOUT ROWID;
    """

    def __init__(self, engine: Any):
        super().__init__(engine)
        self._size: int | None = None  # rows of `flown`, once they were counted
        self.reset()

    # -- collecting
    def reset(self) -> None:
        self._hours: dict[tuple[int, str, int], Hour] = {}
        self._flown: list[tuple] = []

    def minute(self, setup: int, device: str, ident: str, fix: Any, heard: bool,
               cell: tuple[tuple, list]) -> None:  # fmt: skip
        now = self.engine.clock()
        if fix.ts < now - KEEP_DAYS * 86400:
            return
        v = cell[1]
        level = fix.level if heard else None
        if level is not None:  # as if it were 1 km away
            level += 20 * math.log10(max(slant_km(v[KM], v[ALT]), 0.05))
        hour, second = divmod(int(fix.ts), HOUR_S)
        self._hours.setdefault((setup, device, hour), Hour()).add(
            ident, second // 60, stratum(cell), heard, level
        )
        if fix.ts >= now - PLAY_DAYS * 86400:
            way = math.radians(coverage.bearing_deg(*self.engine.home(), fix.lat, fix.lon))
            self._flown.append((int(fix.ts), number_of(ident), device, setup,
                                round(v[KM] * math.sin(way) / XY_KM),
                                round(v[KM] * math.cos(way) / XY_KM),
                                round(v[ALT] / ALT_M), int(heard)))  # fmt: skip

    def write(self, db: Any) -> None:
        for key, count in self._hours.items():
            old = db.execute(
                "SELECT there, heard, who, live, strata FROM hourly"
                " WHERE setup = ? AND device = ? AND hour = ?", key
            ).fetchone()  # fmt: skip
            h = Hour(*old).merge(count) if old else count
            db.execute("INSERT OR REPLACE INTO hourly VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (*key, h.there, h.heard, h.who, h.on, h.packed()))  # fmt: skip
        if self._flown:
            if self._size is None:
                self._size = db.execute("SELECT count(*) FROM flown").fetchone()[0]
            db.executemany(
                "INSERT OR REPLACE INTO flown VALUES (?, ?, ?, ?, ?, ?, ?, ?)", self._flown
            )
            self._size += len(self._flown)
            if self._size > MAX_FLOWN:
                self._thin(db)
        self.reset()

    def _thin(self, db: Any) -> None:
        """Over the limit the oldest flights go, a tenth at once."""
        cut = db.execute(
            "SELECT t FROM flown ORDER BY t DESC LIMIT 1 OFFSET ?", (int(0.9 * MAX_FLOWN),)
        ).fetchone()
        if cut:
            db.execute("DELETE FROM flown WHERE t <= ?", cut)
        self._size = db.execute("SELECT count(*) FROM flown").fetchone()[0]

    def compact(self, db: Any, today: int) -> None:
        db.execute("DELETE FROM hourly WHERE hour < ?", ((today - KEEP_DAYS) * 24,))
        db.execute(
            "DELETE FROM hourly WHERE hour <= (SELECT hour FROM hourly ORDER BY hour DESC"
            " LIMIT 1 OFFSET ?)", (MAX_HOURS,),
        )  # fmt: skip
        db.execute("DELETE FROM flown WHERE t < ?", ((today - PLAY_DAYS) * 86400,))
        self._size = db.execute("SELECT count(*) FROM flown").fetchone()[0]

    def demo(self, demo: Any, setups: list[int]) -> None:
        for device, ident, fix, heard, cell in made_up(demo):
            self.minute(setups[-1], device, ident, fix, heard, cell)

    # -- answering
    def by_hour(self, days: int = 30, device: str | None = None, setup: int | None = None,
                zone: str | None = None) -> dict:  # fmt: skip
        """Every hour of the day against the others, on the clock of that time zone or
        of the box."""
        home, hist = self.engine._ready()
        setups = hist.setups()
        index, _, since = self.engine._period(home, setups, setup, days)
        sid = setups[index]["id"] if index >= 0 else -1
        first = 0 if since is None else since * 24
        most = self.rows(
            hist, "hourly",
            "SELECT device, sum(there) FROM hourly WHERE setup = ? AND hour >= ? GROUP BY device"
            " ORDER BY 2 DESC", (sid, first),
        )  # fmt: skip
        devices = [d for d, _ in most]
        chosen = device or (devices[0] if devices else None)
        clock, name = clock_of(zone)

        def work() -> dict:
            rows = [
                Seen(hour, Hour(*more))
                for hour, *more in self.rows(
                    hist, "hourly",
                    "SELECT hour, there, heard, who, live, strata FROM hourly"
                    " WHERE setup = ? AND device = ? AND hour >= ? ORDER BY hour",
                    (sid, chosen, first),
                )
            ]  # fmt: skip
            got = compare(rows, lambda h: clock(h * HOUR_S).tm_hour)
            past = clock(rows[-1].hour * HOUR_S).tm_min if rows else 0
            return got | {
                "device": chosen,
                "devices": devices,
                "from": rows[0].hour * HOUR_S if rows else None,
                "until": (rows[-1].hour + 1) * HOUR_S if rows else None,
                "past": past,
                "zone": name,
                "kept_days": KEEP_DAYS,
                "need": {"aircraft": MIN_AIRCRAFT, "days": MIN_DAYS},
                "verdict": verdict(got, past),
            }

        return self.cached(hist, ("hours", sid, chosen, first, name), work)

    def _here(self) -> tuple[Any, list[int]]:
        """The setups at the place where the antenna is now."""
        from .reception import MOVED_KM

        home, hist = self.engine._ready()
        return hist, [
            s["id"] for s in hist.setups()
            if coverage.distance_km(*home, s["lat"], s["lon"]) <= MOVED_KM
        ]  # fmt: skip

    def recorded(self) -> dict:
        """What there is to play: for every radio the hours with aircraft in them, how
        many minutes of them, and where nothing was recorded."""
        hist, setups = self._here()
        marks = ",".join("?" * len(setups))

        def work() -> dict:
            now = self.engine.clock()
            oldest = self.rows(hist, "flown", "SELECT min(t), max(t) FROM flown")
            first, last = oldest[0] if oldest else (None, None)
            out = {"now": round(now), "days": PLAY_DAYS, "from": first, "until": last, "radios": []}
            if first is None:
                return out
            rows = self.rows(
                hist, "hourly",
                f"SELECT device, hour, there, heard, live FROM hourly WHERE setup IN ({marks})"
                " AND hour >= ? ORDER BY device, hour", (*setups, first // HOUR_S),
            )  # fmt: skip
            radios: dict[str, dict[int, list[int]]] = {}
            for device, hour, *v in rows:  # an antenna changed within the hour: two rows
                old = radios.setdefault(device, {}).setdefault(hour, [0, 0, 0])
                old[0] += v[0]
                old[1] += v[1]
                old[2] |= v[2]
            for device, hours in radios.items():
                listed = [[h, a, b, on.bit_count()] for h, (a, b, on) in hours.items()]
                quiet = silences(((h, v[2]) for h, v in hours.items()), first, last)
                out["radios"].append({"device": device, "hours": listed, "quiet": quiet,
                                      "start": start_hour(listed, last)})  # fmt: skip
            out["radios"].sort(key=lambda r: -sum(h[1] for h in r["hours"]))
            return out

        return self.cached(hist, ("recorded", *setups), work)

    def flights(self, hour: int, device: str | None = None) -> dict:
        """Who was there in one hour, minute by minute."""
        hist, setups = self._here()
        marks = ",".join("?" * len(setups))
        if not device:
            radios = self.recorded()["radios"]
            device = radios[0]["device"] if radios else ""
        rows = self.rows(
            hist, "flown",
            "SELECT t, who, x, y, alt, heard FROM flown WHERE t >= ? AND t < ? AND device = ?"
            f" AND setup IN ({marks}) ORDER BY t",
            (hour * HOUR_S, (hour + 1) * HOUR_S, device, *setups),
        )  # fmt: skip
        return {"hour": hour, "device": device, "xy_km": XY_KM, "alt_m": ALT_M,
                "fields": ["name", "t", "x", "y", "alt", "heard"], "tracks": tracks(rows)}  # fmt: skip

    def routes(self, app: Any, ask: Callable) -> None:
        from fastapi import Query

        from .reception import MAX_DAYS

        @app.get("/api/reception/hours")
        async def hours(
            days: int = Query(30, ge=0, le=MAX_DAYS),
            device: str | None = Query(None, max_length=80),
            setup: int | None = None,
            zone: str | None = Query(None, max_length=64, pattern=r"^[A-Za-z0-9_+\-/]*$"),
        ):
            return await ask(self.by_hour, days, device or None, setup, zone or None)

        @app.get("/api/reception/day")
        async def day(
            hour: int | None = Query(None, ge=0, le=10_000_000),
            device: str | None = Query(None, max_length=80),
        ):
            if hour is None:
                return await ask(self.recorded)
            return await ask(self.flights, hour, device or None)


# ---------------------------------------------------------------- the demo

# Aircraft at once by the hour on the clock of the box, and how much noise something near
# the made-up antenna adds (dB).
AT_ONCE = (1, 1, 1, 1, 2, 5, 9, 13, 15, 13, 11, 11, 12, 13, 13, 14, 16, 16, 14, 13, 10, 7, 4, 2)
NOISE_DB = {18: 6.0, 19: 6.0}
OFF = (3, 1, 4)  # that many days ago the box was off, from this hour to that one


def made_up(demo: Any) -> Iterable[tuple]:
    """Flights over the demo's antenna since it was moved, with day and night, two noisy
    hours in the evening and a night in which the box was off: (radio, aircraft, fix,
    heard, cell) for every minute, as a real box would know them."""
    from .reachmiss import AFTER, Fix

    rng, device = random.Random(11), demo.devices[0]
    began, t, k = demo.now - demo.MOVED_DAYS_AGO * 86400, 0.0, 0
    midnight = time.mktime((*time.localtime(demo.now - OFF[0] * 86400)[:3], 0, 0, 0, 0, 0, -1))
    off = midnight + OFF[1] * HOUR_S, midnight + OFF[2] * HOUR_S
    clock = {}
    for h in range(int(began // HOUR_S), int(demo.now // HOUR_S) + 2):
        clock[h] = time.localtime(h * HOUR_S).tm_hour
    t = began - 2400.0
    while t < demo.now:
        hour = clock.get(int(t // HOUR_S), 0)
        t += rng.expovariate(AT_ONCE[hour] / 2700.0)
        k += 1
        near = 6 <= hour < 21 and rng.random() < 0.3  # small ones, close by, in the day
        track = rng.uniform(0, 360) if near else rng.choice((35, 62, 118, 215, 298, 305, 340))
        track += rng.uniform(-9, 9)
        side = rng.uniform(-60, 60) if near else rng.uniform(-240, 240)
        alt = rng.uniform(3200, 5500) if near else rng.uniform(8800, 11_900)
        kmh, weak = (rng.uniform(330, 480) if near else rng.uniform(780, 880)), rng.gauss(0, 1.5)
        ts, along, way = t, -(150.0 if near else 330.0), []
        while along < 330 and ts < demo.now:
            step = 60.0 + rng.uniform(-4, 4)
            ts, along = ts + step, along + kmh * step / HOUR_S
            km = max(2.0, math.hypot(side, along))
            az = (track + math.degrees(math.atan2(side, along))) % 360
            got = demo.aircraft(1, device, az, km, alt, rng)
            need = demo.LIMIT_DB + weak + NOISE_DB.get(clock.get(int(ts // HOUR_S), 0), 0.0)
            way.append((ts, az, km, got["level"] if got and got["level"] >= need
                        and rng.random() > 0.03 else None))  # fmt: skip
            if near and along > 150:
                break
        heard = [i for i, w in enumerate(way) if w[3] is not None]
        for ts, az, km, level in (
            way[max(0, heard[0] - AFTER) : heard[-1] + AFTER + 1] if heard else ()
        ):
            if not began <= ts <= demo.now or off[0] <= ts < off[1]:
                continue
            lat, lon = coverage.destination(*demo.home, az, km)
            r = {"lat": lat, "lon": lon, "alt_m": alt, "level": None, "freq": None}
            cell = demo.place.cell(r, "adsb", device, "", ts, None)
            if cell:
                fix = Fix((ts, lat, lon, alt, kmh, track % 360, 0.0, level))
                yield device, f"4b2{k & 0xFFF:03x}", fix, level is not None, cell


def clock_of(zone: str | None) -> tuple[Callable[[float], time.struct_time], str | None]:
    """The clock of a time zone by its name, or the box's own (None as its name)."""
    if not zone:
        return time.localtime, None
    from datetime import datetime

    try:
        there = ZoneInfo(zone)
    except (KeyError, ValueError, OSError):  # an old table of zones: the box's own clock
        return time.localtime, None
    return lambda ts: datetime.fromtimestamp(ts, there).timetuple(), zone
