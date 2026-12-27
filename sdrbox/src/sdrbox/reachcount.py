"""How many of the messages arrive: counted, not guessed (reception.py).

Aircraft and ships send at known rates, so what arrives over what was sent is the
probability of reception itself.

Aircraft (DO-260B table 2-79, ICAO Annex 10 volume IV 3.1.2.8.6.4): in the air a
position every 0.4 to 0.6 s and a velocity every 0.4 to 0.6 s, two a second of
each. The box's own decoder (sdrdsp/adsb.py) tells with every aircraft how many of
each it has read, in `es`. Two stored rows of one aircraft on one radio, about a
minute apart, give what arrived in between. readsb tells the sum of all messages
only, with the answers to radars in it: then there is nothing to count here.
Aircraft on the ground are left out. They send two positions a second while they
roll and one in five seconds while they stand, and a row a minute does not say
which of it they did.

Ships (ITU-R M.1371, tables 1 and 2) say where they are every 2 s to 3 min, by
class, speed and whether they turn. Every AIS message is stored, so from one to the
next of a ship the number sent is the time over that interval.

What is lost has two reasons, and `split` tells them apart by the level. Even the
strongest aircraft lose a part of their messages. That part has nothing to do with
the level: two messages at once, interference, a computer that is too slow. What
the others lose beyond it grows as the level falls: their signal is too weak.

What this cannot know are aircraft and ships that were never heard, and what an
aircraft sent before its first message here and after its last. Far out the true
share is lower. reachmiss.py asks the other question: was it heard at all?

Pure Python without numpy, and no I/O.
"""

from __future__ import annotations

import bisect
import math
import random
from collections import OrderedDict
from collections.abc import Callable, Iterable
from typing import Any, NamedTuple

from . import coverage
from .positions import heard_direct
from .reach3d import FREQS, classify, elevation, received, slant_km, who_bit, who_count
from .reachparts import Decode, Part, day_of

A_SECOND = 2.0  # positions, and as many velocities
MIN_S = 30.0  # shorter stretches wait for the next row: times are told to 0.1 s
LOST_S = 900.0  # without a new position for longer: nobody knows where it was
PIECE_S = 60.0  # a longer stretch is spread evenly over its way
ALWAYS = 20  # so many positions without one velocity: it sends none
WITHIN_S = 10  # the chance of at least one position in so many seconds
MAX_TRACKS = 5000

WAYS = 16  # directions, from north
RINGS = {
    "adsb": (0, 10, 25, 50, 75, 100, 150, 200, 250, 300, 400),
    "ais": (0, 5, 10, 20, 30, 40, 60, 80, 120, 200),
}
LEVEL_DB = 3
LOWEST = -20  # steps of LEVEL_DB under full scale
NO_LEVEL = 99
MAX_ROWS = 100_000  # some 8 MB

# Below these nothing is said: minutes of aircraft or reports of ships, and senders.
ENOUGH = {"adsb": (120, 10), "ais": (100, 5)}
ENOUGH_RING = {"adsb": (20, 5), "ais": (30, 3)}
ENOUGH_WAY = {"adsb": (30, 5), "ais": (30, 3)}
ENOUGH_PATCH = 4
STEP_AIRCRAFT, STEP_MIN = 4, 8  # of one step of the level
STRONG_AIRCRAFT, STRONG_MIN = 10, 20  # of the strongest ones together
FLAT = 0.97  # so near to its top, the share no longer grows with the level
MISFIT = 0.02  # what a step may be off the curve anyway
OVER = 0.05  # the strongest ones lose this much more than others: overdriven

ANCHORED = (1, 5)  # navigational status: at anchor, moored
CLASS_A, CLASS_B = (1, 2, 3), (18,)
NEAR_KN = 0.5  # knots
ANCHOR_S = 180.0
QUICK = 0.75  # a report after less than this of its interval: the ship sends faster now
QUICK_S = 30.0
TURN_DEG = 5.0  # in 30 s: a ship that changes its course sends faster


class Count(list):
    """What was counted in a cell; adds up."""

    __slots__ = ()
    FIELDS = ("n", "who", "s", "sent", "got", "square", "soon", "a", "b")
    N, WHO, S, SENT, GOT, SQUARE, SOON, A, B = range(9)

    def add(self, v: Iterable) -> None:
        for i, x in enumerate(v):
            if i == self.WHO:
                self[i] |= x
            else:
                self[i] += x

    @property
    def share(self) -> float:
        return min(1.0, self[self.GOT] / self[self.SENT]) if self[self.SENT] else 0.0

    @property
    def senders(self) -> int:
        return who_count(self[self.WHO])

    @property
    def error(self) -> float:
        """Of the share, by how much the stretches differ. Those of one aircraft are
        much alike, so the aircraft count and not the messages."""
        mean = self[self.GOT] / self[self.SENT]
        spread = max(0.0, self[self.SQUARE] / self[self.SENT] - mean * mean)
        return math.sqrt(spread / max(1, min(self[self.N], self.senders)))

    def enough(self, limit: tuple[int, int]) -> bool:
        return self[self.N] >= limit[0] and self.senders >= limit[1]


def nothing() -> Count:
    return Count([0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0])


def total(counts: Iterable[Count]) -> Count:
    out = nothing()
    for c in counts:
        out.add(c)
    return out


class Row(NamedTuple):
    """The last stored row of an aircraft that can start a stretch."""

    ts: float
    es: tuple[int, ...]  # positions in the air, on the ground, velocities, identities, mark
    lat: float
    lon: float
    level: float | None
    setup: int | None


class Ship(NamedTuple):
    ts: float
    every: float  # seconds between its reports, by its speed
    course: float | None
    lat: float
    lon: float
    setup: int | None
    quick: float  # until then it sends faster than that


def counts_of(data: dict) -> tuple[int, ...] | None:
    """What the box's own decoder counted; None from any other one."""
    es = data.get("es")
    if not isinstance(es, list) or len(es) != 5:
        return None
    if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in es):
        return None
    return tuple(es)


def interval(data: dict) -> float | None:
    """Seconds between two position reports of a ship that keeps its course. None: it
    does not say how fast it is, or it is so near a limit of the table that the
    transponder may already go by the other line."""
    knots = coverage._num(data.get("speed"))
    if knots is None or not 0 <= knots < 102.3:
        return None
    if data.get("type") in CLASS_A:
        status = coverage._num(data.get("status"))
        steps = [(14, 10.0), (23, 6.0), (999, 2.0)]
        if status in ANCHORED:
            steps.insert(0, (3, ANCHOR_S))
        elif status is None and knots < 4:
            return None
    else:
        steps = [(2, ANCHOR_S), (999, 30.0)]
        if data.get("cs") is False:  # the faster ones of class B, "SO"
            steps[1:] = [(14, 30.0), (23, 15.0), (999, 5.0)]
        elif data.get("cs") is None and knots > 13:
            return None  # which of the two it is was not said
    if any(abs(knots - limit) < NEAR_KN for limit, _ in steps):
        return None
    return next(every for limit, every in steps if knots < limit)


def course_of(data: dict) -> float | None:
    for key, top in (("heading", 360), ("course", 360)):
        v = coverage._num(data.get(key))
        if v is not None and 0 <= v < top:
            return v
    return None


def level_step(level: float | None) -> int:
    if level is None:
        return NO_LEVEL
    return max(LOWEST, min(-1, math.floor(level / LEVEL_DB)))


def soon(share: float) -> float:
    """The chance of at least one position within WITHIN_S."""
    return 1 - (1 - min(1.0, share)) ** round(A_SECOND * WITHIN_S)


# ---------------------------------------------------------------- why it is lost


def curve(steps: list[tuple[float, float, float]]) -> tuple[float, float, float]:
    """(top, middle, width) of the share against the level, top / (1 + exp((middle -
    level) / width)), nearest to [(level in dB, share, error)]: tried out, since there
    are few steps."""
    best = (math.inf, 0.0, 0.0, 1.0)
    low, high = min(x for x, *_ in steps), max(x for x, *_ in steps)
    weighed = [(x, y, 1 / (e * e + MISFIT * MISFIT)) for x, y, e in steps]
    for width in (0.7, 1.0, 1.5, 2.0, 2.7, 3.5, 4.5, 6.0):
        middle = low - 8 * width
        while middle <= high + 6:
            above = below = 0.0
            shape = []
            for x, y, w in weighed:
                g = 1 / (1 + math.exp(max(-40.0, min(40.0, (middle - x) / width))))
                shape.append(g)
                above += w * g * y
                below += w * g * g
            top = min(1.0, above / below) if below > 0 else 0.0
            off = sum(w * (y - top * g) ** 2
                      for (x, y, w), g in zip(weighed, shape, strict=True))  # fmt: skip
            if off < best[0] - 1e-9:
                best = (off, top, middle, width)
            middle += 0.5
    return best[1:]


def split(levels: dict[int, Count]) -> dict:
    """What even the strongest aircraft lose, from the counts per step of the level.

    `state`: "ok"; "few" when too few strong ones were heard; "rising" when the
    strongest still lose less than the next ones, so nobody can tell yet. The share
    of the strong ones is `top`, from `from_db` on. `over`: from there up an aircraft
    is so strong that the radio is overdriven and loses more again."""
    few = {"state": "few", "top": None, "error": None, "from_db": None, "over_db": None}
    known = sorted((k, c) for k, c in levels.items()
                   if k != NO_LEVEL and c.enough((STEP_MIN, STEP_AIRCRAFT)))  # fmt: skip
    if len(known) < 2:
        return few
    over = None
    peak = max(range(len(known)), key=lambda i: known[i][1].share)
    if peak + 1 < len(known):
        more = total(c for _, c in known[peak + 1 :])
        best = known[peak][1]
        doubt = 2.5 * math.hypot(best.error, more.error)
        if more.senders >= STEP_AIRCRAFT and best.share - more.share > max(OVER, doubt):
            over = known[peak + 1][0]
            known = known[: peak + 1]
    if len(known) < 2:
        return few
    _, middle, width = curve([((k + 0.5) * LEVEL_DB, c.share, c.error) for k, c in known])

    def flat(k: int) -> bool:
        return 1 / (1 + math.exp(min(40.0, (middle - (k + 0.5) * LEVEL_DB) / width))) >= FLAT

    strong = [(k, c) for k, c in known if flat(k)]
    first = strong[0][0] if strong else None
    everything = total(c for _, c in strong)
    if not strong or not everything.enough((STRONG_MIN, STRONG_AIRCRAFT)):
        end = total(c for _, c in known[-2:])
        rising = not strong and end.enough((STRONG_MIN, STRONG_AIRCRAFT))
        return few | {"state": "rising", "top": round(end.share, 3)} if rising else few
    return {
        "state": "ok",
        "top": round(everything.share, 3),
        "error": round(max(0.01, 2 * everything.error), 3),
        "from_db": first * LEVEL_DB,
        "over_db": None if over is None else over * LEVEL_DB,
        "aircraft": everything.senders,
        "minutes": everything[Count.N],
    }


def reasons(levels: dict[int, Count], why: dict) -> dict | None:
    """Of all messages that were sent, the parts that arrived and that were lost: as the
    strongest ones lose them (`always`), because the signal is weak, and because it is so
    strong that the radio is overdriven. They add up to 1."""
    everything = total(levels.values())
    if why["state"] != "ok" or not everything[Count.SENT]:
        return None
    sent, got, top = everything[Count.SENT], everything[Count.GOT], why["top"]
    over = 0.0
    if why["over_db"] is not None:
        loud = total(c for k, c in levels.items() if NO_LEVEL > k >= why["over_db"] / LEVEL_DB)
        over = max(0.0, top * loud[Count.SENT] - loud[Count.GOT]) / sent
    got = min(1.0, got / sent)
    always = min(1 - got, 1 - top)
    over = min(over, 1 - got - always)
    return {"got": round(got, 4), "always": round(always, 4), "over": round(over, 4),
            "weak": round(max(0.0, 1 - got - always - over), 4)}  # fmt: skip


# ---------------------------------------------------------------- the part


class MessageCount(Part):
    name, kinds, tables = "count", ("adsb", "ais"), ("arrived",)
    # n: stretches between two rows of an aircraft (about a minute), or reports of a
    # ship. who: the senders, as in reach3d. s: seconds. square: sent times the square
    # of the share. soon: seconds times the chance of a position in 10 s. a, b: reports
    # of ships that came in on each of the two channels.
    schema = """
        CREATE TABLE IF NOT EXISTS arrived (
            setup INTEGER NOT NULL, day INTEGER NOT NULL, kind TEXT NOT NULL,
            device TEXT NOT NULL, way INTEGER NOT NULL, ring INTEGER NOT NULL,
            level INTEGER NOT NULL,
            n INTEGER NOT NULL, who INTEGER NOT NULL, s REAL NOT NULL, sent REAL NOT NULL,
            got REAL NOT NULL, square REAL NOT NULL, soon REAL NOT NULL,
            a INTEGER NOT NULL, b INTEGER NOT NULL,
            PRIMARY KEY (setup, day, kind, device, way, ring, level)
        ) WITHOUT ROWID;
    """
    INSERT = (
        "INSERT INTO arrived VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT DO UPDATE SET who = who | excluded.who,"
        + ", ".join(f" {c} = {c} + excluded.{c}" for c in Count.FIELDS if c != "who")
    )

    def __init__(self, engine: Any):
        super().__init__(engine)
        self.reset()

    def reset(self) -> None:
        self.found: dict[tuple, Count] = {}  # (setup, day, kind, device, way, ring, level)
        self.flying: OrderedDict[tuple[str, str], Row] = OrderedDict()
        self.ships: OrderedDict[tuple[str, str], Ship] = OrderedDict()

    # -- collecting
    def read(self, decodes: list[Decode], setup_at: Callable[[float], int | None]) -> None:
        home = self.engine.home()
        if home is None:
            return
        for d in decodes:
            (self._aircraft if d.kind == "adsb" else self._ship)(d, setup_at, home)
        for tracks in (self.flying, self.ships):
            while len(tracks) > MAX_TRACKS:
                tracks.popitem(last=False)

    def _aircraft(self, d: Decode, setup_at: Callable, home: tuple[float, float]) -> None:
        es = counts_of(d.data)
        # Heard without a place: the stretch goes on until the next one.
        r = received("adsb", d.data) if es else None
        if r is None:
            return
        key = (d.device, d.ident)
        old = self.flying.pop(key, None)
        now = Row(d.ts, es, r["lat"], r["lon"], r["level"], setup_at(d.ts))
        self.flying[key] = now
        if old is None or old.setup != now.setup or now.setup is None:
            return
        took = now.ts - old.ts
        place, ground, speed = (now.es[k] - old.es[k] for k in range(3))
        # Followed anew since then (the decoder restarted, or it was away for minutes), on
        # the ground in between, or nobody knows where.
        if now.es[4] != old.es[4] or min(place, speed) < 0 or ground or took > LOST_S:
            return
        if took < MIN_S or not place:  # without a new position the place is the old one
            self.flying[key] = old
            return
        sends = A_SECOND * took
        sent = sends if place >= ALWAYS and not speed else 2 * sends
        got = place + speed
        if got > 1.15 * sent + 10:  # a clock that jumped
            return
        level = None if None in (old.level, now.level) else (old.level + now.level) / 2
        parts = max(1, round(took / PIECE_S))
        for k in range(parts):
            t = (k + 0.5) / parts
            lat, lon = old.lat + (now.lat - old.lat) * t, old.lon + (now.lon - old.lon) * t
            self._add(now.setup, old.ts + took * t, "adsb", d, (lat, lon), home, level_step(level),
                      (took / parts, sent / parts, got / parts, soon(place / sends)))  # fmt: skip

    def _ship(self, d: Decode, setup_at: Callable, home: tuple[float, float]) -> None:
        if d.data.get("type") not in (*CLASS_A, *CLASS_B) or not heard_direct("ais", d.data):
            return  # names and voyages, buoys, what a repeater sends
        key = (d.device, d.ident)
        every, r = interval(d.data), received("ais", d.data)
        if every is None or r is None:
            self.ships.pop(key, None)  # it was heard, so nothing was missed up to here
            return
        old = self.ships.pop(key, None)
        now = Ship(d.ts, every, course_of(d.data), r["lat"], r["lon"], setup_at(d.ts), -math.inf)
        if old is None or old.setup != now.setup or now.setup is None:
            self.ships[key] = now
            return
        took, slow = now.ts - old.ts, max(every, old.every)
        if took < 1:  # the same report twice
            self.ships[key] = old
            return
        turned = 0.0
        if every < ANCHOR_S and None not in (old.course, now.course):
            turned = abs(coverage.angle_diff(now.course, old.course)) * 30 / max(30.0, took)
        if took < QUICK * slow or turned > TURN_DEG:
            now = now._replace(quick=now.ts + QUICK_S)
        else:
            now = now._replace(quick=old.quick)
        self.ships[key] = now
        if now.ts <= now.quick or took > max(600.0, 10 * slow):
            return
        middle = (old.lat + now.lat) / 2, (old.lon + now.lon) / 2
        sent = max(1.0, round(took / slow))
        self._add(now.setup, now.ts, "ais", d, middle, home, NO_LEVEL, (took, sent, 1.0, 0.0))

    def _add(self, setup: int, ts: float, kind: str, d: Decode, place: tuple[float, float],
             home: tuple[float, float], level: int, v: tuple[float, ...]) -> None:  # fmt: skip
        km = coverage.distance_km(*home, *place)
        ring = bisect.bisect_right(RINGS[kind], km) - 1
        if ring > len(RINGS[kind]) - 2:
            return
        turn = 360 / WAYS
        way = int((coverage.bearing_deg(*home, *place) + turn / 2) // turn) % WAYS
        seconds, sent, got, quickly = v
        channel = str(d.data.get("channel") or "") if kind == "ais" else ""
        key = (setup, day_of(ts), kind, d.device, way, ring, level)
        self.found.setdefault(key, nothing()).add(
            [1, who_bit(d.ident), seconds, sent, got, got * got / sent, quickly * seconds,
             int(channel in ("A", "1")), int(channel in ("B", "2"))])  # fmt: skip

    def write(self, db: Any) -> None:
        db.executemany(self.INSERT, [(*k, *v) for k, v in self.found.items()])
        self.found = {}

    def compact(self, db: Any, today: int) -> None:
        from .reception import block

        for (day,) in db.execute("SELECT DISTINCT day FROM arrived").fetchall():
            target = block(day, today)
            if target != day:
                rows = db.execute("SELECT * FROM arrived WHERE day = ?", (day,)).fetchall()
                db.execute("DELETE FROM arrived WHERE day = ?", (day,))
                db.executemany(self.INSERT, [(r[0], target, *r[2:]) for r in rows])
        while db.execute("SELECT count(*) FROM arrived").fetchone()[0] > MAX_ROWS:
            db.execute("DELETE FROM arrived WHERE day = (SELECT min(day) FROM arrived)")

    # -- answering
    def routes(self, app: Any, ask: Callable) -> None:
        from fastapi import HTTPException, Query

        from .reach3d import KINDS
        from .reception import MAX_DAYS

        @app.get("/api/reception/count")
        async def count(
            days: int = Query(30, ge=0, le=MAX_DAYS),
            kind: str | None = None,
            device: str | None = Query(None, max_length=80),
            setup: int | None = None,
        ):
            if kind and kind not in KINDS:
                raise HTTPException(400, f"kind must be one of {', '.join(KINDS)}")
            return await ask(self.told, days, kind or None, device or None, setup)

    def told(self, days: int = 30, kind: str | None = None, device: str | None = None,
             setup: int | None = None) -> dict:  # fmt: skip
        """Share of the messages of aircraft and ships that arrived."""
        home, hist = self.engine._ready()
        setups = hist.setups()
        index, _, since = self.engine._period(home, setups, setup, days)
        if index < 0:
            return {"days": days, "aircraft": None, "ships": None}
        here = setups[index]["id"]

        def work() -> dict:
            cells: dict[tuple[str, str], dict[tuple[int, int, int], Count]] = {}
            for r in self.rows(
                hist,
                "arrived",
                "SELECT kind, device, way, ring, level, n, who, s, sent, got, square, soon, a, b"
                " FROM arrived WHERE setup = ? AND day >= ?",
                (here, since or 0),
            ):
                if (kind and r[0] != kind) or (device and r[1] != device):
                    continue
                cells.setdefault(r[:2], {}).setdefault(r[2:5], nothing()).add(r[5:])
            return {"days": days, "aircraft": judge(cells, "adsb"), "ships": judge(cells, "ais")}

        return self.cached(hist, (days, kind, device, here, since), work)

    # -- the demo
    def demo(self, demo: Any, setups: list[int]) -> None:
        moved = demo.now - demo.MOVED_DAYS_AGO * 86400
        first = demo.now - demo.DAYS * 86400

        def setup_at(ts: float) -> int | None:
            return None if ts < first else setups[int(ts >= moved)]

        self.read([*_demo_aircraft(demo), *_demo_ships(demo)], setup_at)
        self.flying.clear()
        self.ships.clear()


# ---------------------------------------------------------------- the answer


def judge(cells: dict[tuple[str, str], dict], kind: str) -> dict | None:
    """One kind of sender on the radio that heard most of it; None: nothing counted."""
    radios = {device: total(c.values()) for (k, device), c in cells.items() if k == kind}
    if not radios:
        return None
    device = max(radios, key=lambda d: radios[d][Count.N])
    mine, all_ = cells[kind, device], radios[device]
    out: dict[str, Any] = {
        "device": device,
        "radios": [
            {"device": d, "share": round(c.share, 3) if c.enough(ENOUGH[kind]) else None,
             "n": c[Count.N], "senders": c.senders}
            for d, c in sorted(radios.items(), key=lambda kv: -kv[1][Count.N])
        ],
        "n": all_[Count.N],
        "minutes": round(all_[Count.S] / 60),
        "senders": all_.senders,
        "needs": ENOUGH[kind],
        "enough": all_.enough(ENOUGH[kind]),
    }  # fmt: skip
    if not out["enough"]:
        return out
    out |= {"share": round(all_.share, 3), "sent": round(all_[Count.SENT]),
            "got": round(all_[Count.GOT])}  # fmt: skip
    by: list[dict[int, Count]] = [{}, {}]
    rings: dict[int, dict[int, Count]] = {}
    patches: dict[tuple[int, int], Count] = {}
    for (way, ring, level), c in mine.items():
        for group, k in zip(by, (ring, level), strict=True):
            group.setdefault(k, nothing()).add(c)
        rings.setdefault(ring, {}).setdefault(level, nothing()).add(c)
        patches.setdefault((way, ring), nothing()).add(c)
    whole, levels = by
    edges = RINGS[kind]
    why = split(levels) if kind == "adsb" else None
    if why:
        out |= {"why": why, "parts": reasons(levels, why)}
        out["levels"] = [
            {"from_db": k * LEVEL_DB, "to_db": (k + 1) * LEVEL_DB, "share": round(c.share, 3),
             "error": round(2 * c.error, 3), "minutes": c[Count.N], "aircraft": c.senders}
            for k, c in sorted(levels.items())
            if k != NO_LEVEL and c.enough((STEP_MIN, STEP_AIRCRAFT))
        ]  # fmt: skip
    out["rings"] = []
    for k, c in sorted(whole.items()):
        row = {"from_km": edges[k], "to_km": edges[k + 1], "n": c[Count.N], "senders": c.senders,
               "enough": c.enough(ENOUGH_RING[kind])}  # fmt: skip
        if row["enough"]:
            row["share"] = round(c.share, 3)
            if why:
                row["soon"] = round(c[Count.SOON] / c[Count.S], 3)
                row["parts"] = reasons(rings[k], why)
            else:
                row["every_s"] = round(c[Count.S] / c[Count.GOT])
                row["sends_s"] = round(c[Count.S] / c[Count.SENT])
        out["rings"].append(row)
    out["ways"] = ways_of(patches, whole, ENOUGH_WAY[kind])
    out["edges_km"] = edges
    out["patches"] = [[w, r, round(100 * c.share), c[Count.N]]
                      for (w, r), c in sorted(patches.items()) if c[Count.N] >= ENOUGH_PATCH]  # fmt: skip
    if kind == "ais":
        a, b = all_[Count.A], all_[Count.B]
        out["channels"] = {"a": a, "b": b, "one": a + b >= 100 and min(a, b) < 0.03 * (a + b)}
    return out


def ways_of(patches: dict[tuple[int, int], Count], whole: dict[int, Count],
            limit: tuple[int, int]) -> list[dict | None]:  # fmt: skip
    """Per direction the share, and what all directions together have at the distances of
    the traffic there: a direction with airliners far away is not a weak one."""
    out: list[dict | None] = []
    for way in range(WAYS):
        mine = {r: c for (w, r), c in patches.items() if w == way}
        c = total(mine.values())
        if not c.enough(limit):
            out.append(None)
            continue
        usual = sum(v[Count.SENT] * whole[r].share for r, v in mine.items()) / c[Count.SENT]
        out.append({"share": round(c.share, 3), "usual": round(usual, 3), "n": c[Count.N],
                    "senders": c.senders})  # fmt: skip
    return out


# ---------------------------------------------------------------- made up for the demo

DEMO_CLEAR = 0.88  # the rest came at the same time as another one
DEMO_FADES = 2.5  # dB from one message to the next
DEMO_EVERY = 5  # of the demo's aircraft: enough, and it starts sooner


def _demo_aircraft(demo: Any) -> Iterable[Decode]:
    """What the demo's antenna would have counted of its own made-up aircraft: every
    message has the level of its minute and a little more or less, is lost under the
    decoder's limit, and now and then to another one at the same time."""
    # Its own dice: what the other parts make up must not depend on this one.
    rng, device = random.Random(465), demo.devices[0]
    sight, agl = demo.place.sight(device)
    base = demo.place.ground_m
    for i, ((setup, ident), minutes) in enumerate(demo.minutes.items()):
        if i % DEMO_EVERY:
            continue
        es, before, silent = [0, 0, 0, 0, i % 1000], None, 0.0
        for ts, r, _ in minutes:
            km = coverage.distance_km(*demo.home, r["lat"], r["lon"])
            az = coverage.bearing_deg(*demo.home, r["lat"], r["lon"])
            deg = elevation(km, r["alt_m"] - base - agl)
            _, lost = classify(sight, az, km, deg, FREQS["adsb"])
            level = demo.AT_1KM - 20 * math.log10(slant_km(km, r["alt_m"] - base)) - lost
            level += demo.pattern(setup, az, deg)
            over = (level - demo.LIMIT_DB) / DEMO_FADES
            p = DEMO_CLEAR * 0.5 * math.erfc(-over / math.sqrt(2))
            took = 0.0 if before is None else min(120.0, ts - before)
            before = ts
            for k in (0, 2):
                n = A_SECOND * took
                es[k] += max(0, min(round(n), round(rng.gauss(n * p, math.sqrt(n * p * (1 - p))))))
            silent = 0.0 if p > 0.01 else silent + took
            if p <= 0.01 or not es[0]:
                if silent > 300:  # the decoder has forgotten it
                    es = [0, 0, 0, 0, (es[4] + 1) % 1000]
                continue
            # The level it reports is that of the messages it could read.
            shown = max(level, demo.LIMIT_DB + 1.0) if over > 0 else demo.LIMIT_DB + 1.5
            yield Decode(ts, "demo", device, "adsb", ident,
                         {"lat": r["lat"], "lon": r["lon"], "alt_baro": r["alt_m"] / 0.3048,
                          "rssi": min(-1.5, shown), "es": list(es)})  # fmt: skip


def _demo_ships(demo: Any) -> Iterable[Decode]:
    """Made-up boats of class B on the second radio, up and down a lake that is not
    there."""
    rng, device = random.Random(162), demo.devices[1]
    trips = 3
    for k in range(26):
        anchored = k % 6 == 5
        side, speed = rng.uniform(4, 26), 0.1 if anchored else rng.uniform(5, 12)
        course, every = rng.choice((62.0, 242.0)), ANCHOR_S if anchored else 30.0
        for trip in range(trips):
            t = demo.now + (trip + rng.random() - trips) * demo.DAYS * 86400 / trips
            along, end = rng.uniform(-45, -20), t + 3 * 3600
            while t < min(end, demo.now):
                t += every
                along += speed * 1.852 / 3600 * every
                km = math.hypot(side, along)
                az = (242 + math.degrees(math.atan2(side, along))) % 360
                p = 0.93 / (1 + math.exp((km - 27 - 6 * math.cos(math.radians(az - 250))) / 5))
                if rng.random() > p:
                    continue
                lat, lon = coverage.destination(*demo.home, az, km)
                yield Decode(t, "demo", device, "ais", f"99900{k:04d}",
                             {"type": 18, "cs": True, "speed": speed, "course": course,
                              "lat": lat, "lon": lon, "channel": rng.choice("AB")})  # fmt: skip
