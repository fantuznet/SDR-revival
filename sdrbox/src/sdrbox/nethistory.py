"""DMR, TETRA and TETRAPOL networks over days: which cells were there, and how full.

The message store holds every result of the radios, hundreds of thousands a week,
and drops the oldest when it is full. This keeps one row per channel and clock
hour in `networks.db` beside it: when it was heard, on which level, how long the
radios listened there and which share of its time slots was in use. A year of
sixty channels is half a million rows, about 40 MB.

A finished hour is added once, some minutes after it ended. A channel that was
silent has no row. The slices the radios listened to are kept too, so that
"silent" and "nobody listened" stay two different things.

A clock that runs ahead writes hours that have not come yet, and makes every other hour
look old. Deleting by age waits for a day then (`clocks.Ahead`), and once the clock is set
right the hours it wrote in the future count for nothing.

Load is the share of time slots with a call or data in them: of four slots on a
TETRA carrier, of two on a DMR channel. A TETRAPOL channel has one: its load is the
share of the time it was on the air, on a control channel the share of its signalling
blocks with a message in them. It is measured in looks of 2.5 seconds,
so it says more the longer a radio listened. Nothing here says who called.

    GET /api/netwatch/history?days=7
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
import time
from array import array
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from . import clocks, monitors, networks
from .fileio import read_only_uri
from .netplan import SYSTEMS

log = logging.getLogger(__name__)

HOUR_S = monitors.HOUR_S
SLOTS = {"tetra": 4, "dmr": 2, "tetrapol": 1}
MAX_DAYS = 400
MAX_ROWS = 1_000_000  # of channels; the oldest days go first
MAX_SLICES = 200  # per hour
MAX_CHANNELS = 400  # in an answer; those heard in the most hours
FAR_HOUR = 1 << 40  # later than any clock says
BACK_HOURS = monitors.MAX_HOURS  # read from the message store when the history begins
TICK_S = 300.0
STEPS_H = ((2, 1), (8, 3), (100, 24), (MAX_DAYS, 24 * 7))  # up to so many days: hours per box
NEW_H = 48  # a site is new for this long, if the box had listened there before
GONE_H = 24  # hours a radio listened in vain before a site counts as silent


class History:
    """The rows, in SQLite next to the messages."""

    def __init__(self, path: str | Path, read_only: bool = False):
        self.path = str(path)
        self._lock = threading.RLock()
        self.version = 0  # changes with every write
        if read_only:
            uri = read_only_uri(self.path)
            self._db = sqlite3.connect(uri, uri=True, check_same_thread=False)
            return
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        with self._lock:
            if self.path != ":memory:":
                self._db.execute("PRAGMA busy_timeout=5000")
                self._db.execute("PRAGMA journal_mode=WAL")
                self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS hours (hour INTEGER PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS channels (
                    hour INTEGER NOT NULL, system TEXT NOT NULL, hz INTEGER NOT NULL,
                    network TEXT NOT NULL, site TEXT NOT NULL, role TEXT NOT NULL,
                    level REAL, listened REAL NOT NULL, busy REAL NOT NULL,
                    handed_out INTEGER NOT NULL,
                    PRIMARY KEY (hour, system, hz)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS slices (
                    hour INTEGER NOT NULL, system TEXT NOT NULL,
                    low INTEGER NOT NULL, high INTEGER NOT NULL, listened REAL NOT NULL,
                    PRIMARY KEY (hour, system, low, high)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value REAL NOT NULL);
                """
            )

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextlib.contextmanager
    def _write(self):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            self.version += 1

    def last_hour(self, until: int | None = None) -> int | None:
        """The newest hour, of those before `until`."""
        before = FAR_HOUR if until is None else until
        with self._lock:
            return self._db.execute(
                "SELECT max(hour) FROM hours WHERE hour < ?", (before,)
            ).fetchone()[0]

    def first_hour(self) -> int | None:
        with self._lock:
            return self._db.execute("SELECT min(hour) FROM slices").fetchone()[0]

    def add(self, hour: int, channels: Iterable[tuple], slices: Iterable[tuple]) -> None:
        """Everything of one hour, in one step: an interrupted hour is read again."""
        with self._write() as db:
            db.execute("INSERT OR REPLACE INTO hours VALUES (?)", (hour,))
            db.executemany(
                "INSERT OR REPLACE INTO channels VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(hour, *c) for c in channels],
            )
            db.executemany(
                "INSERT OR REPLACE INTO slices VALUES (?, ?, ?, ?, ?)",
                [(hour, *s) for s in slices],
            )

    def seen(self) -> float | None:
        """The time at the last clean-up by age."""
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key = 'seen'").fetchone()
        return row[0] if row else None

    def saw(self, now: float) -> None:
        with self._write() as db:
            db.execute("INSERT OR REPLACE INTO meta VALUES ('seen', ?)", (now,))

    def prune(self, now: float | None, rows: int = MAX_ROWS) -> None:
        """Delete the oldest hours. now=None: the clock is not to be trusted, only by size."""
        oldest = 0 if now is None else int(now // HOUR_S) - MAX_DAYS * 24
        with self._lock:
            row = self._db.execute(
                "SELECT hour FROM channels ORDER BY hour DESC LIMIT 1 OFFSET ?", (rows,)
            ).fetchone()
        if row:
            oldest = max(oldest, row[0] + 1)
        first = self.first_hour()
        if first is None or first >= oldest:
            return
        with self._write() as db:
            for table in ("channels", "slices", "hours"):
                db.execute(f"DELETE FROM {table} WHERE hour < ?", (oldest,))

    def channels(self, since: int, until: int | None = None) -> Iterator[tuple]:
        """Row by row: all of them at once would take hundreds of megabytes."""
        with self._lock:
            yield from self._db.execute(
                "SELECT hour, system, hz, network, site, role, level, listened, busy"
                " FROM channels WHERE hour >= ? AND hour < ? ORDER BY system, hz, hour",
                (since, FAR_HOUR if until is None else until),
            )

    def slices(self, since: int) -> list[tuple]:
        with self._lock:
            return self._db.execute(
                "SELECT hour, system, low, high, listened FROM slices WHERE hour >= ?", (since,)
            ).fetchall()

    def lives(self, until: int) -> list[tuple]:
        """(system, hz, first hour, last hour) of every frequency heard before `until`."""
        with self._lock:
            return self._db.execute(
                "SELECT system, hz, min(hour), max(hour) FROM channels WHERE hour < ?"
                " GROUP BY system, hz ORDER BY system, hz",
                (until,),
            ).fetchall()


# -- one hour in --------------------------------------------------------------------------


def rows_of(view: dict, looks: networks.Looks) -> tuple[list[tuple], list[tuple]]:
    """(channels, slices) of the combined view of one hour, as `History.add` takes them."""
    channels = {}
    for name, ch in [
        *((n["id"], c) for n in view["networks"] for c in n["channels"]),
        *(("", c) for c in view["others"]),
    ]:
        if ch["state"] != networks.HEARD or not ch["listened_s"]:
            continue
        site = "" if ch["site"] is None else str(ch["site"])
        level = max(
            (r["level_db"] for r in ch["radios"] if r["level_db"] is not None), default=None
        )
        busy = (ch["load"] or 0.0) * ch["listened_s"]
        channels[ch["system"], ch["frequency_hz"]] = (
            ch["system"], ch["frequency_hz"], name, site, ch["role"], level,
            round(ch["listened_s"], 1), round(busy, 2), ch["handed_out"],
        )  # fmt: skip
    slices: dict[tuple, float] = defaultdict(float)
    for s in looks.view():
        slices[s["system"], round(s["low_hz"]), round(s["high_hz"])] += s["seconds"]
    most = sorted(slices.items(), key=lambda kv: -kv[1])[:MAX_SLICES]
    return list(channels.values()), [(*key, round(s, 1)) for key, s in most]


# -- the answer ---------------------------------------------------------------------------


def step_hours(days: float) -> int:
    return next(step for limit, step in STEPS_H if days <= limit)


def boxes(since: int, until: int, step: int) -> tuple[list[float], dict[int, int]]:
    """Boxes of `step` hours in the box's own time, a day at midnight, a week on Monday:
    their start times, and which one each hour belongs to."""
    starts: list[float] = []
    where: dict[int, int] = {}
    last = None
    for hour in range(since, until):
        at = datetime.fromtimestamp(hour * HOUR_S).astimezone()
        day = at.date().toordinal()
        key = ((day - 1) // 7,) if step >= 24 * 7 else (day, at.hour // step)
        if key != last:
            starts.append(hour * HOUR_S)
            last = key
        where[hour] = len(starts) - 1
    return starts, where


class _Channel:
    """One frequency over time, however exactly each hour measured it."""

    def __init__(self, system: str, hz: int):
        self.system, self.hz = system, hz
        self.network = self.site = ""
        self.role = "traffic"
        self.level: float | None = None
        self.newest = -1
        self._rows = array("d")  # hour, seconds listened, seconds busy

    def add(self, hour, network, site, role, level, listened, busy) -> None:
        if hour >= self.newest or not self.network:
            self.newest = hour
            if network:
                self.network, self.site = network, site
        if role == "control":
            self.role = role
        if level is not None:
            self.level = level if self.level is None else max(self.level, level)
        self._rows.extend((hour, listened, busy))

    def __len__(self) -> int:
        return len(self._rows) // 3

    def hours(self) -> dict[int, tuple[float, float]]:
        """Hour -> seconds listened and busy."""
        out: dict[int, tuple[float, float]] = {}
        rows = iter(self._rows)
        for hour, listened, busy in zip(rows, rows, rows, strict=True):
            had = out.get(int(hour), (0.0, 0.0))
            out[int(hour)] = (had[0] + listened, had[1] + busy)
        return out


def _joined(rows: Iterable[tuple]) -> list[_Channel]:
    """`rows` come sorted by system and frequency: near ones are one channel."""
    out: list[_Channel] = []
    for hour, system, hz, *rest in rows:
        ch = out[-1] if out else None
        if ch is None or ch.system != system or hz - ch.hz >= networks.SAME_HZ[system]:
            out.append(ch := _Channel(system, hz))
        ch.add(hour, *rest)
    return out


class _Site:
    def __init__(
        self,
        channels: list[_Channel],
        listened: Callable[[_Channel, int], float],
        where: dict[int, int],
        clock: dict[int, int],
        count: int,
    ):
        self.channels = channels
        self.hz = next((c.hz for c in channels if c.role == "control"), None)
        if not channels[0].network:
            self.hz = channels[0].hz
        self.load: list[float | None] = [None] * count
        self.heard: list[float | None] = [None] * count
        # For each hour of the day: loads added up, and of how many hours.
        self.by_hour = [[0.0, 0] for _ in range(24)]
        per_box: list[list[float]] = [[] for _ in range(count)]
        present: list[dict[int, bool]] = [{} for _ in range(count)]
        for ch in channels:
            sums: dict[int, list[float]] = {}
            hours = ch.hours()
            for hour, box in where.items():
                if had := hours.get(hour):
                    on, busy = had[0], had[1]
                elif on := listened(ch, hour):
                    busy = 0.0
                else:
                    continue
                total = sums.setdefault(box, [0.0, 0.0])
                total[0] += on
                total[1] += busy
                day = self.by_hour[clock[hour]]
                day[0] += busy / on
                day[1] += 1
                present[box][hour] = present[box].get(hour, False) or bool(had)
            for box, (on, busy) in sums.items():
                per_box[box].append(busy / on)
        for box in range(count):
            if per_box[box]:
                self.load[box] = round(sum(per_box[box]) / len(per_box[box]), 4)
                self.heard[box] = round(sum(present[box].values()) / len(present[box]), 3)

    def view(self, lives: Callable[[_Channel], tuple[int, int]], silent: Callable) -> dict:
        spans = [lives(c) for c in self.channels]
        first, last = min(a for a, _ in spans), max(b for _, b in spans)
        levels = [c.level for c in self.channels if c.level is not None]
        system, site = self.channels[0].system, self.channels[0].site
        loads = [x for x in self.load if x is not None]
        return {
            "id": (site if system == "tetrapol" else int(site)) if site else None,
            "frequency_hz": self.hz,
            "channels": len(self.channels),
            "slots": len(self.channels) * SLOTS[system],
            "first": first * HOUR_S,
            "last": (last + 1) * HOUR_S,
            "level_db": round(max(levels), 1) if levels else None,
            "load": self.load,
            "heard": self.heard,
            "mean_load": round(sum(loads) / len(loads), 4) if loads else None,
            "state": silent(self, first, last),
        }


def _busiest(sites: list[_Site]) -> list[float | None]:
    """The load of a network at each hour of the day, on average over its channels."""
    sums = [
        [sum(x) for x in zip(*at, strict=True)]
        for at in zip(*(s.by_hour for s in sites), strict=True)
    ]
    return [round(total / n, 4) if n else None for total, n in sums]


def answer(history: History, days: float, now: float) -> dict:
    """Load and presence per network and site, in boxes over the last days."""
    until = int(now // HOUR_S)
    since = until - max(1, round(days * 24))
    starts, where = boxes(since, until, step_hours(days))
    clock = {h: datetime.fromtimestamp(h * HOUR_S).astimezone().hour for h in where}
    begun = history.first_hour()
    out: dict[str, Any] = {
        "days": days,
        "step_h": step_hours(days),
        "starts": starts,
        "since": begun * HOUR_S if begun is not None else None,
        "until": until * HOUR_S,
        "networks": [],
        "capped": False,
    }
    slices: dict[tuple[str, int], list] = defaultdict(list)
    for hour, system, low, high, listened in history.slices(since):
        slices[system, hour].append((low, high, listened))

    def listened(ch: _Channel, hour: int) -> float:
        return sum(s for low, high, s in slices[ch.system, hour] if low <= ch.hz <= high)

    lives = _lives(history.lives(until))
    sites: dict[tuple, list[_Channel]] = defaultdict(list)
    found = _joined(history.channels(since, until))
    if len(found) > MAX_CHANNELS:
        out["capped"] = True
        found = sorted(found, key=len, reverse=True)[:MAX_CHANNELS]
    for ch in found:
        # A channel that names no network is a row of its own.
        sites[ch.system, ch.network, ch.site if ch.network else f"{ch.hz}"].append(ch)

    def state(site: _Site, first: int, last: int) -> str:
        """new, silent, or heard: what changed lately."""
        ch = next((c for c in site.channels if c.role == "control"), None)
        if ch is None:
            return "heard"  # a traffic channel comes and goes
        after = sum(1 for h in range(max(last + 1, since), until) if listened(ch, h))
        if after >= GONE_H:
            return "silent"
        before = any(listened(ch, h) for h in range(since, first))
        return "new" if until - first <= NEW_H and before else "heard"

    nets: dict[tuple, list[_Site]] = defaultdict(list)
    for (system, network, _), channels in sorted(sites.items()):
        nets[system, network].append(_Site(channels, listened, where, clock, len(starts)))
    for (system, network), group in sorted(
        nets.items(), key=lambda kv: (not kv[0][1], SYSTEMS.index(kv[0][0]), kv[0][1])
    ):
        views = [s.view(lives, state) for s in group]
        views.sort(key=lambda v: (v["id"] is None, v["id"]))
        out["networks"].append(
            {"system": system, "id": network, "sites": views, "by_hour": _busiest(group)}
        )
    return out


def _lives(rows: list[tuple]) -> Callable[[_Channel], tuple[int, int]]:
    """First and last hour a channel was ever heard, near frequencies taken together."""

    def find(ch: _Channel) -> tuple[int, int]:
        near = networks.SAME_HZ[ch.system]
        spans = [
            (a, b) for system, hz, a, b in rows if system == ch.system and abs(hz - ch.hz) < near
        ]
        return min(a for a, _ in spans), max(b for _, b in spans)

    return find


# -- the job --------------------------------------------------------------------------------


class Keeper:
    """Adds each finished hour to the history, and answers from it."""

    def __init__(
        self,
        path: Callable[[], Path | None],
        hour: Callable[[int], tuple[dict, networks.Looks]],
        clock: Callable[[], float] = time.time,
    ):
        self._path, self._hour, self.clock = path, hour, clock
        self._lock = threading.Lock()
        self._history: History | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._answers: dict[tuple, dict] = {}
        self.note: str | None = None
        self.ahead = clocks.Ahead()

    def history(self) -> History | None:
        with self._lock:
            if self._history is None and (path := self._path()):
                self._history = History(path)
            return self._history

    def catch_up(self) -> int:
        """Add the hours that ended since the last one. Returns how many."""
        history = self.history()
        if history is None:
            return 0
        until = int((self.clock() - monitors.SETTLE_S) // HOUR_S)
        # Not the hours of a clock that ran ahead: until they came, nothing would be added.
        last, done = history.last_hour(until), 0
        seen = history.seen()
        if seen is None and last is not None:  # a file from before this was noted
            seen = (last + 1) * HOUR_S
        first = until - BACK_HOURS if last is None else max(last + 1, until - BACK_HOURS)
        for hour in range(first, until):
            if self._stop.is_set():
                break
            began = time.monotonic()
            history.add(hour, *rows_of(*self._hour(hour)))
            done += 1
            # A week to read at the first start: leave half of the time to the decoders.
            self._stop.wait(min(time.monotonic() - began, 5.0))
        if done:
            now = self.clock()
            if self.ahead.trusted(now, seen):
                history.prune(now)
                history.saw(now)
            else:
                history.prune(None)
        return done

    def answer(self, days: float) -> dict | None:
        history = self.history()
        if history is None:
            return None
        now = self.clock()
        key = round(days, 2), int(now // HOUR_S), history.version
        if key not in self._answers:
            made = answer(history, days, now)
            self._answers = {k: v for k, v in self._answers.items() if k[1:] == key[1:]}
            if len(self._answers) < 20:
                self._answers[key] = made
            return made
        return self._answers[key]

    def _loop(self) -> None:
        wait = 20.0  # let the stations start first
        while not self._stop.wait(wait):
            wait = TICK_S
            try:
                self.catch_up()
                self.note = None
            except Exception as exc:  # a full disk must not end it
                self.note = f"The history is not being written: {exc}"
                log.warning("the network history could not be written: %s", exc)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="nethistory", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(10)
        with self._lock:
            if self._history is not None:
                self._history.close()
                self._history = None


def path_beside(messages: str | Path) -> Path:
    return Path(messages).with_name("networks.db")
