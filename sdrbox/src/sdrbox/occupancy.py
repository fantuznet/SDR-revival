"""Band occupancy: which channels of a band are in use, at which hours, over days.

A station with `command: occupancy` (sdrdsp/occupancy.py) looks at each channel of a band
again and again and prints one line a minute: how many looks a channel got, in how many
of them it was in use, and how strong it was at most. This adds the lines up by the clock
hour in `occupancy.db` beside the message store. The lines themselves are not kept, and
they do not go into the message log: they are measurements, not decodes.

One row is one radio, band and hour, with the numbers of all channels packed in it. A week
on 2 m is a few hundred kilobytes. An hour without a row, and a channel without a look,
mean that nobody listened: that is not the same as a channel that was silent.

A clock that runs ahead makes every other hour look old: deleting by age waits for a day
then (`clocks.Ahead`), as for the network history.

    GET  /api/occupancy?days=7&band=rtl:144000000:12500:161
    POST /api/occupancy/start     {"radio": "rtl", "low": 144e6, "high": 146e6}

It says when a channel is in use, never what is said on it. Receive only.
"""

from __future__ import annotations

import base64
import contextlib
import logging
import math
import sqlite3
import sys
import threading
import time
import zlib
from array import array
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

from . import capabilities, clocks, faults, nethistory
from .config import Station
from .extensions import Extension
from .leases import DeviceBusy
from .units import parse_hz

log = logging.getLogger(__name__)

NAME = "occupancy"
HOUR_S = 3600
MAX_DAYS = 400
MAX_ROWS = 20_000  # of one radio, band and hour: two radios for 400 days, 100 MB at most
MAX_CHANNELS = 800  # as sdrdsp/occupancy.py; a test keeps them equal
MAX_WAITING = 64  # radio, band and hour in memory
MAX_BANDS = 100  # in an answer, the newest
FLUSH_S = 300.0  # an SD card is not written every minute
STEPS_H = ((8, 1), (31, 3), (100, 24), (MAX_DAYS, 24 * 7))  # up to so many days: hours per row
BUSIEST = 15
NOBODY = 255  # in the packed shares: nobody listened
FULL = 200  # and always in use: steps of half a per cent
TOP_DB = 120
FEATURE = capabilities.Feature(
    NAME, "Band occupancy", "Listen", "sdrdsp", fields={"command": NAME}, sdrdsp=True
)


class OccupancyError(ValueError):
    pass


class Band(NamedTuple):
    """What one radio measures: its channels stand on first, first + step, ..."""

    radio: str
    first: int
    step: int
    count: int

    @property
    def id(self) -> str:
        return ":".join(map(str, self))

    @classmethod
    def parse(cls, text: str) -> Band:
        try:
            radio, *numbers = text.rsplit(":", 3)
            return cls(radio, *map(int, numbers))
        except (TypeError, ValueError):
            raise OccupancyError(f"unknown band {text[:80]!r}") from None


class Sums:
    """The looks of one band in one hour, or in several of them."""

    def __init__(self, count: int):
        self.looked = [0] * count
        self.on = [0] * count
        self.level = [0] * count
        self.seconds = self.noise = 0.0  # noise: dBFS/Hz times seconds
        self.gain: float | None = None
        self.threshold = 0.0

    def add(self, other: Sums) -> None:
        self.looked = [a + b for a, b in zip(self.looked, other.looked, strict=True)]
        self.on = [a + b for a, b in zip(self.on, other.on, strict=True)]
        self.level = list(map(max, self.level, other.level))
        self.seconds += other.seconds
        self.noise += other.noise
        self.gain, self.threshold = other.gain, other.threshold

    def packed(self) -> bytes:
        words = array("I", self.looked + self.on)
        if sys.byteorder == "big":
            words.byteswap()
        return zlib.compress(words.tobytes() + bytes(self.level), 6)

    def unpack(self, blob: bytes) -> Sums:
        n = len(self.looked)
        raw = zlib.decompressobj().decompress(blob, 9 * n + 1)
        if len(raw) != 9 * n:
            raise zlib.error("not as long as it should be")
        words = array("I", raw[: 8 * n])
        if sys.byteorder == "big":
            words.byteswap()
        self.looked, self.on = words[:n].tolist(), words[n:].tolist()
        self.level = list(raw[8 * n :])
        return self


def _number(value: Any, least: float, most: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not least <= value <= most:
        raise OccupancyError(f"{str(value)[:40]!r} is not between {least:g} and {most:g}")
    return float(value)


def read_line(msg: dict) -> tuple[tuple[int, int, int], Sums]:
    """(first, step, count) and the looks of a line of `sdrdsp occupancy`, checked."""
    lists = [msg.get(k) for k in ("looked", "on", "level")]
    if not all(isinstance(x, list) and 0 < len(x) <= MAX_CHANNELS for x in lists):
        raise OccupancyError("a line without channels")
    looked, on, level = lists
    if not len(looked) == len(on) == len(level):
        raise OccupancyError("a line with lists of different lengths")
    if not all(type(v) is int and v >= 0 for x in lists for v in x) or max(looked) > 100_000:
        raise OccupancyError("a line with impossible numbers")
    if any(b > a for a, b in zip(looked, on, strict=True)):
        raise OccupancyError("a channel in use more often than it was looked at")
    out = Sums(len(looked))
    out.looked, out.on, out.level = looked, on, [min(v, TOP_DB) for v in level]
    out.seconds = _number(msg.get("seconds"), 0, 3600)
    out.noise = _number(msg.get("noise_dbfs_hz"), -400, 100) * out.seconds
    out.threshold = _number(msg.get("threshold"), 0, 100)
    if msg.get("gain") is not None:
        out.gain = _number(msg["gain"], -200, 200)
    first = round(_number(msg.get("first"), 0, 1e11))
    step = round(_number(msg.get("step"), 1, 1e9))
    return (first, step, len(looked)), out


class History:
    """The rows, in SQLite next to the messages."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        self._lock = threading.RLock()
        self.version = 0  # changes with every write
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        if self.path != ":memory:":
            self._db.execute("PRAGMA busy_timeout=5000")
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS hours (
                radio TEXT NOT NULL, first INTEGER NOT NULL, step INTEGER NOT NULL,
                count INTEGER NOT NULL, hour INTEGER NOT NULL,
                seconds REAL NOT NULL, noise REAL NOT NULL, gain REAL, threshold REAL NOT NULL,
                looks BLOB NOT NULL,
                PRIMARY KEY (radio, first, step, count, hour)
            ) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS hours_hour ON hours(hour);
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

    @staticmethod
    def _sums(count: int, row: tuple) -> Sums | None:
        """The numbers of a row; None for a damaged one, which counts as not measured."""
        try:
            out = Sums(count).unpack(row[4])
        except (zlib.error, TypeError) as exc:
            log.warning("a row of occupancy.db cannot be read: %s", exc)
            return None
        out.seconds, out.noise, out.gain, out.threshold = row[:4]
        return out

    def add(self, rows: Iterable[tuple[Band, int, Sums]]) -> None:
        """Add looks to their hours, all of them or none."""
        with self._write() as db:
            for band, hour, sums in rows:
                had = db.execute(
                    "SELECT seconds, noise, gain, threshold, looks FROM hours"
                    " WHERE radio = ? AND first = ? AND step = ? AND count = ? AND hour = ?",
                    (*band, hour),
                ).fetchone()
                if had and (total := self._sums(band.count, had)):
                    total.add(sums)
                else:
                    total = sums
                db.execute(
                    "INSERT OR REPLACE INTO hours VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*band, hour, round(total.seconds, 1), round(total.noise, 1), total.gain,
                     total.threshold, total.packed()),
                )  # fmt: skip

    def bands(self, until: int) -> list[tuple[Band, int, int]]:
        """Every band measured before `until`, with its first and last hour; newest first."""
        with self._lock:
            rows = self._db.execute(
                "SELECT radio, first, step, count, min(hour), max(hour) FROM hours"
                " WHERE hour < ? GROUP BY radio, first, step, count"
                " ORDER BY max(hour) DESC, count(*) DESC, radio, first LIMIT ?",
                (until, MAX_BANDS),
            ).fetchall()
        return [(Band(*r[:4]), r[4], r[5]) for r in rows]

    def hours(self, band: Band, since: int, until: int) -> list[tuple[int, Sums]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT hour, seconds, noise, gain, threshold, looks FROM hours WHERE radio = ?"
                " AND first = ? AND step = ? AND count = ? AND hour >= ? AND hour < ?"
                " ORDER BY hour",
                (*band, since, until),
            ).fetchall()
        return [(r[0], s) for r in rows if (s := self._sums(band.count, r[1:])) is not None]

    def prune(self, now: float, ahead: clocks.Ahead, rows: int = MAX_ROWS) -> None:
        """Delete the oldest hours: by number, and by age when the clock can be trusted."""
        with self._lock:
            seen = self._db.execute("SELECT value FROM meta WHERE key = 'seen'").fetchone()
            last = self._db.execute(
                "SELECT hour FROM hours ORDER BY hour DESC LIMIT 1 OFFSET ?", (rows,)
            ).fetchone()
        trusted = ahead.trusted(now, seen[0] if seen else None)
        oldest = int(now // HOUR_S) - MAX_DAYS * 24 if trusted else 0
        if last:
            oldest = max(oldest, last[0] + 1)
        with self._write() as db:
            db.execute("DELETE FROM hours WHERE hour < ?", (oldest,))
            if trusted:
                db.execute("INSERT OR REPLACE INTO meta VALUES ('seen', ?)", (now,))


# -- the answer ---------------------------------------------------------------------------


def share(on: int, looked: int) -> int:
    """How much of the looks, in steps of half a per cent. A little is never nothing."""
    if not looked:
        return NOBODY
    return max(1, round(FULL * on / looked)) if on else 0


def _pack(sums: Sums | None, count: int) -> str:
    row = map(share, sums.on, sums.looked) if sums else [NOBODY] * count
    return base64.b64encode(bytes(row)).decode()


def _view(rows: list[Sums | None], count: int) -> dict:
    return {
        "rows": [_pack(s, count) for s in rows],
        "listened_s": [round(s.seconds) if s else 0 for s in rows],
        "noise_dbfs_hz": [round(s.noise / s.seconds, 1) if s and s.seconds else None for s in rows],
    }


def busiest(band: Band, total: Sums, by_clock: list[Sums | None], last: list[int]) -> list[dict]:
    """The channels in use most of the time. One wide signal fills several channels: of
    neighbours only the busiest counts."""
    order = sorted(
        (i for i in range(band.count) if total.on[i]),
        key=lambda i: (-total.on[i] / total.looked[i], -total.level[i], i),
    )
    out: list[dict] = []
    near: set[int] = set()
    for i in order:
        if i in near:
            near |= {i - 1, i + 1}
            continue
        near |= {i - 1, i + 1}
        at = [s.on[i] / s.looked[i] if s and s.looked[i] else -1.0 for s in by_clock]
        out.append(
            {
                "hz": band.first + i * band.step,
                "share": round(total.on[i] / total.looked[i], 4),
                "level_db": total.level[i],
                "hour": at.index(max(at)),
                "hour_share": round(max(at), 4),
                "last": last[i] * HOUR_S,
            }
        )
        if len(out) == BUSIEST:
            break
    return out


def answer(history: History, band: Band, days: float, now: float) -> dict:
    """Days of one band: a row per stretch of time, and one per hour of the day."""
    until = int(now // HOUR_S) + 1  # the hour that has begun counts too
    since = until - max(1, round(days * 24))
    step = next(s for limit, s in STEPS_H if days <= limit)
    starts, where = nethistory.boxes(since, until, step)
    rows: list[Sums | None] = [None] * len(starts)
    by_clock: list[Sums | None] = [None] * 24
    total, last = Sums(band.count), [0] * band.count
    gains, thresholds = set(), set()

    def into(sums: list[Sums | None], at: int, more: Sums) -> None:
        if (here := sums[at]) is None:
            here = sums[at] = Sums(band.count)
        here.add(more)

    for hour, sums in history.hours(band, since, until):
        into(rows, where[hour], sums)
        into(by_clock, datetime.fromtimestamp(hour * HOUR_S).astimezone().hour, sums)
        total.add(sums)
        last = [hour if on else had for on, had in zip(sums.on, last, strict=True)]
        gains.add(sums.gain)
        thresholds.add(sums.threshold)
    return {
        "days": days,
        "step_h": step,
        "starts": starts,
        "until": until * HOUR_S,
        "over_days": _view(rows, band.count),
        "by_hour": _view(by_clock, band.count),
        "busiest": busiest(band, total, by_clock, last),
        "gains": sorted(gains, key=lambda g: (g is not None, g or 0)),
        "thresholds": sorted(thresholds),
    }


# -- the feature ----------------------------------------------------------------------------


class Occupancy(Extension):
    name = NAME
    script = "occupancy.js"
    page = "spectrum"

    def __init__(self, manager: Any, clock: Callable[[], float] = time.time):
        self.manager, self.clock = manager, clock
        self.demo = bool(getattr(getattr(manager, "settings", None), "demo", False))
        self._lock = threading.RLock()
        self._history: History | None = None
        self._waiting: dict[tuple[Band, int], Sums] = {}
        self._answers: dict[tuple, dict] = {}
        self._ahead = clocks.Ahead()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.refused: str | None = None  # why the last line of a job was not taken

    def attach(self, manager: Any) -> None:
        manager.takers[NAME] = self.take

    # -- lines in ------------------------------------------------------------------------

    def _radio(self, station: str) -> str:
        st = self.manager.config.stations.get(station) or self.manager.quick.get(station)
        return st.device if st else station.rpartition("@")[2]

    def take(self, station: str, msg: dict) -> None:
        """A line of a job, kept in memory until the next write."""
        try:
            numbers, sums = read_line(msg)
        except OccupancyError as exc:
            self.refused = f"{station}: {exc}"
            return
        self.refused = None
        middle = self.clock() - sums.seconds / 2
        key = Band(self._radio(station), *numbers), int(middle // HOUR_S)
        with self._lock:
            if (had := self._waiting.get(key)) is not None:
                had.add(sums)
            elif len(self._waiting) < MAX_WAITING:  # full: the disk has not taken any for hours
                self._waiting[key] = sums

    def history(self) -> History | None:
        """Beside the messages; None without a store. The demo makes its days up in memory."""
        with self._lock:
            if self._history is None:
                store = getattr(self.manager, "message_store", None)
                if self.demo:
                    from .occupancydemo import fill_history

                    self._history = History(":memory:")
                    fill_history(self._history, list(self.manager.config.devices), self.clock())
                elif store is not None:
                    memory = store.path == ":memory:"
                    self._history = History(":memory:" if memory else path_beside(store.path))
            return self._history

    def flush(self) -> None:
        """Write what waits. On a full disk it goes on waiting."""
        with self._lock:
            history = self.history()
            if history is None or not self._waiting:
                return
            history.add((band, hour, sums) for (band, hour), sums in self._waiting.items())
            self._waiting.clear()

    def start(self) -> None:
        def loop() -> None:
            while not self._stop.wait(FLUSH_S):
                with faults.guard(self.manager, "band occupancy", "it could not be written down"):
                    if self._waiting:
                        self.flush()
                        if not self.demo and (history := self.history()):
                            history.prune(self.clock(), self._ahead)

        self._thread = threading.Thread(target=loop, name=NAME, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(10)
        with self._lock:
            try:
                self.flush()
            except sqlite3.Error as exc:
                log.warning("the last minutes of band occupancy were not written: %s", exc)
            if self._history is not None:
                self._history.close()
                self._history = None

    # -- what the panel asks ---------------------------------------------------------------

    def running(self) -> list[dict]:
        """The stations that measure now."""
        stations = {**self.manager.config.stations, **self.manager.quick}
        out = []
        for name, job in self.manager.supervisor.jobs().items():
            st = stations.get(name)
            if st is None or st.run != "sdrdsp" or st.extra.get("command") != NAME:
                continue
            if job.state in ("starting", "running", "restarting"):
                row = {"station": name, "radio": st.device, "span": str(st.extra.get("span"))}
                out.append({**row, "state": job.state})
        return out

    def _reach(self, radio: str, converter: bool = True) -> list[tuple[float, float]]:
        r = self.manager.resolved[radio]
        driver = r.spec.match.get("driver") or (r.device.driver if r.device else "")
        up = r.spec.upconverter if converter else 0
        return capabilities.ranges(driver, dict(r.spec.options), up, r.device or r.spec.match)

    def radios(self) -> list[dict]:
        out = []
        for name in self.manager.config.devices:
            why = capabilities.why_not(self.manager, name, FEATURE)
            r = self.manager.resolved[name]
            jobs = self.manager.supervisor.active_on(r.device.key) if r.device else []
            now = jobs[0].name if jobs else None
            out.append({"name": name, "why": why, "now": now, "ranges": self._reach(name)})
        return out

    def station(self, body: dict) -> Station:
        """The quick station for a request; OccupancyError with the reason when it cannot be."""
        radio = body.get("radio")
        if not isinstance(radio, str) or radio not in self.manager.config.devices:
            raise OccupancyError(f"unknown radio {str(radio)[:60]!r}")
        if why := capabilities.why_not(self.manager, radio, FEATURE):
            raise OccupancyError(f"{radio}: {why}")
        try:
            low, high = parse_hz(body.get("low")), parse_hz(body.get("high"))
            extra: dict[str, Any] = {"command": NAME, "span": f"{low}:{high}"}
            for key in ("channel", "threshold", "every"):
                if body.get(key) not in (None, ""):
                    extra[key] = body[key]
            from .sdrdsp_jobs import occupancy_options

            occupancy_options(extra)
        except (TypeError, ValueError, OverflowError) as exc:
            raise OccupancyError(str(exc)) from None

        def within(ranges: list[tuple[float, float]]) -> bool:
            return any(a <= low and high <= b for a, b in ranges)

        if not within(reach := self._reach(radio)):
            words = ", ".join(f"{a / 1e6:g}-{b / 1e6:g} MHz" for a, b in reach)
            raise OccupancyError(
                f"{radio} receives {words}: not all of {low / 1e6:g}-{high / 1e6:g} MHz"
            )
        # The converter in front of the radio is for what the radio does not reach by itself.
        direct = within(self._reach(radio, converter=False))
        up = 0 if direct else int(self.manager.resolved[radio].spec.upconverter)
        name = f"{NAME}@{radio}"
        return Station(
            name=name, device=radio, run="sdrdsp", autostart=False, extra=extra, offset=up
        )

    def view(self, days: float, band: str | None = None) -> dict:
        history = self.history()
        now = self.clock()
        out: dict[str, Any] = {
            "store": history is not None,
            "made_up": self.demo,
            "note": self.refused,
            "running": self.running(),
            "radios": self.radios(),
            "choices": self._choices(),
            "bands": [],
            "band": None,
        }
        if history is None:
            return out
        with contextlib.suppress(sqlite3.Error):  # a full disk: the loop reports it
            self.flush()
        known = history.bands(int(now // HOUR_S) + 1)
        out["bands"] = [
            {"id": b.id, "radio": b.radio, "first_hz": b.first, "step_hz": b.step,
             "channels": b.count, "since": a * HOUR_S, "until": (z + 1) * HOUR_S}
            for b, a, z in known
        ]  # fmt: skip
        if band:
            wanted = Band.parse(band)
            if wanted not in [b for b, _, _ in known]:
                raise OccupancyError(f"nothing was measured for {band[:80]!r}")
        elif known:
            wanted = known[0][0]
        else:
            return out
        key = wanted, round(days, 2), int(now // HOUR_S), history.version
        with self._lock:
            found = self._answers.get(key)
        if found is None:
            found = answer(history, wanted, days, now)
            with self._lock:
                keep = [k for k in self._answers if k[2:] == key[2:]][-7:]
                self._answers = {**{k: self._answers[k] for k in keep}, key: found}
        return {**out, "band": wanted.id, **found}

    def _choices(self) -> list[dict]:
        from . import spectrum

        return spectrum.bands(self.manager.config)

    def routes(self, app: Any) -> None:
        from fastapi import Body, HTTPException

        from .manager import StationError

        @app.get("/api/occupancy")
        def state(days: float = 7.0, band: str | None = None):
            if not math.isfinite(days):
                raise HTTPException(422, "days is a number")
            try:
                return self.view(max(1.0, min(days, float(MAX_DAYS))), band)
            except OccupancyError as exc:
                raise HTTPException(404, str(exc)) from None

        @app.post("/api/occupancy/start")
        def begin(body: dict = Body(default={})):  # noqa: B008
            try:
                st = self.station(body)
            except OccupancyError as exc:
                raise HTTPException(422, str(exc)) from None
            try:
                return self.manager.start_quick(st).summary()
            except (StationError, DeviceBusy) as exc:
                raise HTTPException(409, str(exc)) from None


def path_beside(messages: str | Path) -> Path:
    return Path(messages).with_name("occupancy.db")


def make_extension(args, config, manager) -> Occupancy:
    return Occupancy(manager)
