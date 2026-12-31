"""How each radio did over the last days, on one time axis (docs/monitoring.md, "Radio history").

The counters of lost samples and USB errors begin at zero with each start of sdrbox, and
the health panel says what is wrong now. This keeps both over time, in `radiohistory.db`
beside the messages:

    spans    what a radio did, from when until when: ran a station, was idle, was used by a
             tool or another program, could not be used by its station, did not answer, was
             not on USB. No span at a time means that sdrbox did not run then.
    counts   per five minutes, only where there was something: overflows, USB resets,
             disconnects and other USB errors, restarts of a station

Nothing is asked of a radio for it. It reads what the health check found (every five
minutes), what metrics.py counted since, and hears of each start and stop of a station.
What the radio's clock was off by comes from the calibration log, which has it already.

Rows go after 90 days. A clock that jumps ends the open spans, and one that seems to have run
ahead stops deletion by age for a day (`clocks`).

    GET /api/radiohistory?days=1|7|30|90
"""

from __future__ import annotations

import contextlib
import logging
import math
import sqlite3
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import calibration, clockproof, clocks, faults
from .extensions import Extension

log = logging.getLogger(__name__)

NAME = "radiohistory"
SLOT_S = 300  # what happened is counted per slot
SAVE_S = 900.0  # an open span is written this often: a power cut loses no more
KEEP_DAYS = 90
MOST_SPANS = 200_000
MOST_COUNTS = 200_000
MOST_WAITING = 5_000  # rows that wait in memory while the disk is full
TIDY_S = 3600.0
STEPS = {1: 600, 7: 3600, 30: 4 * 3600, 90: 12 * 3600}  # days: seconds per column
MOST_RADIOS = 40  # in an answer
MOST_DOING = 4  # per column, besides what is wrong
MOST_EVENTS = 100
MOST_PPM = 300  # per radio
AWAY = ("missing", "silent")
WRONG = (*AWAY, "failed")
COUNTS = ("lost", "usb-reset", "usb-gone", "usb-error", "restarts")
OTHER_USB = ""  # the radio of a USB error that belongs to none


@dataclass
class Span:
    radio: str
    since: float
    until: float
    kind: str
    what: str = ""
    dirty: bool = True


class History:
    """The rows. `path` ":memory:" keeps them until sdrbox ends."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        self._lock = threading.RLock()
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        try:
            self._setup()
        except BaseException:
            self._db.close()
            raise

    def _setup(self) -> None:
        if self.path != ":memory:":
            self._db.execute("PRAGMA busy_timeout=5000")
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS spans (
                radio TEXT NOT NULL, since REAL NOT NULL, until REAL NOT NULL,
                kind TEXT NOT NULL, what TEXT NOT NULL, PRIMARY KEY (radio, since)
            ) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS spans_until ON spans(until);
            CREATE TABLE IF NOT EXISTS counts (
                slot INTEGER NOT NULL, radio TEXT NOT NULL, kind TEXT NOT NULL,
                n INTEGER NOT NULL, PRIMARY KEY (slot, radio, kind)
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

    def add(self, spans: Iterable[Span], counts: dict[tuple[int, str, str], int]) -> None:
        with self._write() as db:
            db.executemany(
                "INSERT OR REPLACE INTO spans VALUES (?, ?, ?, ?, ?)",
                [(s.radio, s.since, s.until, s.kind, s.what) for s in spans],
            )
            db.executemany(
                "INSERT INTO counts VALUES (?, ?, ?, ?)"
                " ON CONFLICT (slot, radio, kind) DO UPDATE SET n = n + excluded.n",
                [(*key, n) for key, n in counts.items()],
            )

    def seen(self) -> float | None:
        """The time at the last clean-up."""
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key = 'seen'").fetchone()
        return row[0] if row else None

    def tidy(self, now: float, by_age: bool, spans: int = MOST_SPANS, counts: int = MOST_COUNTS):
        """Delete what is old, and the oldest of what is too much."""
        oldest = now - KEEP_DAYS * 86400 if by_age else -math.inf
        with self._write() as db:
            for table, column, scale, most in (
                ("spans", "until", 1, spans),
                ("counts", "slot", SLOT_S, counts),
            ):
                row = db.execute(
                    f"SELECT {column} FROM {table} ORDER BY {column} DESC LIMIT 1 OFFSET ?", (most,)
                ).fetchone()
                before = max(oldest / scale, -math.inf if row is None else row[0])
                if before > -math.inf:
                    db.execute(f"DELETE FROM {table} WHERE {column} <= ?", (before,))
            if by_age:
                db.execute("INSERT OR REPLACE INTO meta VALUES ('seen', ?)", (now,))

    def spans(self, since: float, until: float) -> list[tuple]:
        """(radio, since, until, kind, what), cut to the period."""
        with self._lock:
            return self._db.execute(
                "SELECT radio, max(since, ?1), min(until, ?2), kind, what FROM spans"
                " WHERE until > ?1 AND since < ?2",
                (since, until),
            ).fetchall()

    def counts(self, since: float, until: float) -> list[tuple]:
        """(start of the slot, radio, kind, n)"""
        with self._lock:
            return self._db.execute(
                "SELECT slot * ?, radio, kind, n FROM counts WHERE slot >= ? AND slot <= ?",
                (SLOT_S, int(since // SLOT_S), int(until // SLOT_S)),
            ).fetchall()

    def began(self) -> float | None:
        with self._lock:
            return self._db.execute("SELECT min(since) FROM spans").fetchone()[0]


def opened(path: str | Path) -> History:
    """The history at `path`. A damaged file is set aside, as only the past is in it."""
    try:
        return History(path)
    except sqlite3.OperationalError:  # locked, a full disk, no rights: not damaged
        raise
    except sqlite3.DatabaseError as exc:
        aside = Path(path).with_name(Path(path).name + ".damaged")
        Path(path).replace(aside)
        for end in ("-wal", "-shm"):
            Path(f"{path}{end}").unlink(missing_ok=True)
        log.warning("the radio history was damaged (%s) and is now %s", exc, aside)
        return History(path)


# -- what goes in ---------------------------------------------------------------------------


def doing(manager: Any, name: str, r: Any) -> tuple[str, str]:
    """(kind, what) of one radio now, from memory."""
    if name in manager.silent:
        return "silent", ""
    if r.device is None:
        return "missing", ""
    if jobs := manager.supervisor.active_on(r.device.key):
        return "run", jobs[0].name
    if holder := manager.leases.holder(r.device.key):
        return "tool", holder
    if r.device.get("in_use"):
        return "other", ""
    if why := manager.gave_up(name):
        return "failed", why.partition(" failed: ")[0]
    return "idle", ""


class Keeper:
    """Follows the radios and writes what changed."""

    def __init__(
        self,
        manager: Any,
        path: Callable[[], str | Path],
        clock: Callable[[], float] = time.time,
        steady: Callable[[], float] = time.monotonic,
    ):
        self.manager, self._path, self.clock, self.steady = manager, path, clock, steady
        self._lock = threading.Lock()  # the open spans and what waits
        self._disk = threading.Lock()  # one writer; never taken inside `_lock`
        self._history: History | None = None
        self._open: dict[str, Span] = {}
        self._closed: list[Span] = []
        self._counts: dict[tuple[int, str, str], int] = defaultdict(int)
        self._had: dict[tuple[str, str], int] = {}  # the counters at the last look
        self._jobs: dict[str, tuple[Any, int]] = {}
        self._shift = clocks.Shift(clock, steady)
        self._ahead = clocks.Ahead(steady)
        self._last: float | None = None  # the last look, and the last count
        self._counted: float | None = None
        self._saved = self._tidied = -math.inf

    def history(self) -> History:
        with self._disk:
            return self._get()

    def _get(self) -> History:
        if self._history is None:
            self._history = opened(self._path())
        return self._history

    # -- looking ----------------------------------------------------------------
    def look(self) -> None:
        """What every radio does now. Quick: from memory, also inside a start or a stop."""
        manager = self.manager
        found = {name: doing(manager, name, r) for name, r in dict(manager.resolved).items()}
        with self._lock:
            now = self.clock()
            if self._shift.moved():  # set, or the computer slept: nothing is known of between
                self._end(None)
                self._counted = None
            for name in [n for n in self._open if n not in found]:
                self._end(now, name)
            for name, (kind, what) in found.items():
                span = self._open.get(name)
                if span and (span.kind, span.what) == (kind, what):
                    span.until, span.dirty = max(span.until, now), True
                    continue
                if span:
                    self._end(now, name)
                self._open[name] = Span(name, now, now, kind, what)
            self._last = now

    def _end(self, now: float | None, name: str | None = None) -> None:
        """Close one span or all; now=None: when it was seen last."""
        for key in [name] if name is not None else list(self._open):
            span = self._open.pop(key)
            if now is not None:
                span.until = max(span.until, now)
            if span.until - span.since >= 1:  # one station made room for another
                self._closed.append(span)
        del self._closed[:-MOST_WAITING]

    def _count(self) -> None:
        """What the counters gained since the last time, half way between both."""
        gained: dict[tuple[str, str], int] = {}
        metrics = getattr(self.manager, "metrics", None)
        totals = metrics.by_radio() if metrics is not None else {}
        jobs = self.manager.supervisor.jobs()
        with self._lock:
            now = self.clock()
            for key, n in totals.items():
                if new := n - self._had.get(key, 0):
                    gained[key] = new
            self._had = totals
            for name, job in jobs.items():
                before, had = self._jobs.get(name, (None, 0))
                new = job.restarts - (had if before is job else 0)
                if new > 0 and (station := self.manager.station(name)):
                    key = (station.device, "restarts")
                    gained[key] = gained.get(key, 0) + new
            self._jobs = {name: (job, job.restarts) for name, job in jobs.items()}
            at = now if self._counted is None else (self._counted + now) / 2
            self._counted = now
            if len(self._counts) < MOST_WAITING:
                for (radio, kind), n in gained.items():
                    self._counts[int(at // SLOT_S), radio, kind] += n

    # -- writing ------------------------------------------------------------------
    def turn(self) -> None:
        """After each health check."""
        self.look()
        self._count()
        self.save(self.steady() - self._saved >= SAVE_S)

    def catch_up(self) -> None:
        """For somebody who looks at it: up to this moment."""
        self.look()
        self.save()

    def save(self, everything: bool = True) -> None:
        """Write what is over and what was counted, and with `everything` the open spans."""
        with self._disk:
            with self._lock:
                closed, counts = self._closed, dict(self._counts)
                still = [
                    Span(s.radio, s.since, s.until, s.kind, s.what)
                    for s in self._open.values()
                    if everything and s.dirty
                ]
                if not (closed or counts or still):
                    return
                self._closed, self._counts = [], defaultdict(int)
            try:
                history = self._get()
                history.add([*closed, *still], counts)
            except BaseException:
                with self._lock:  # a full disk: once more at the next turn
                    self._closed = [*closed, *self._closed][-MOST_WAITING:]
                    for key, n in counts.items():
                        self._counts[key] += n
                raise
            if everything:
                self._saved = self.steady()
            if self.steady() - self._tidied >= TIDY_S:
                now = self.clock()
                history.tidy(now, self._ahead.trusted(now, history.seen()))
                self._tidied = self.steady()

    def close(self) -> None:
        with contextlib.suppress(OSError, sqlite3.Error):
            self.save()
        with self._disk:
            if self._history is not None:
                self._history.close()
                self._history = None


# -- the answer -------------------------------------------------------------------------------


def clock_errors(log_file: Path, since: float, until: float) -> dict[str, list[list]]:
    """Per radio [time, ppm, how, whether an external reference failed] from the calibration
    log: `sdrbox calibrate ppm`, the Calibration panel and the GPS snapshots write there."""
    out: dict[str, list[list]] = defaultdict(list)
    entries = calibration.read(log_file, recent=True)
    for name, t, ppm, e in calibration.clock_points(entries):
        if since <= t <= until:
            how = e.get("method")
            out[name].append([round(t), round(ppm, 3), how if isinstance(how, str) else "", False])
    for e in entries:
        t, ppm, name = e.get("time"), e.get("ppm"), e.get("device")
        numbers = all(type(v) in (int, float) and math.isfinite(v) for v in (t, ppm))
        if e.get("kind") != clockproof.MISS or not numbers or not isinstance(name, str):
            continue
        if since <= t <= until and abs(ppm) <= 1000:
            out[name].append([round(t), round(ppm, 3), str(e.get("method") or "")[:20], True])
    return {name: sorted(rows)[-MOST_PPM:] for name, rows in out.items()}


def _columns(spans: list[tuple], start: float, step: int, count: int) -> list[list | None]:
    """What a radio did in each column, the longest first: [[kind, what, seconds], ...]."""
    boxes: list[dict[tuple[str, str], float]] = [{} for _ in range(count)]
    for _, since, until, kind, what in spans:
        first = max(0, int((since - start) // step))
        last = min(count - 1, int((until - start) // step))
        for i in range(first, last + 1):
            s = min(until, start + (i + 1) * step) - max(since, start + i * step)
            if s > 0:
                box = boxes[i]
                box[kind, what] = box.get((kind, what), 0.0) + s
    out: list[list | None] = []
    for box in boxes:
        rows = [[k, w, min(step, round(s))] for (k, w), s in box.items() if s >= 1]
        rows.sort(key=lambda r: -r[2])
        kept = [r for i, r in enumerate(rows) if i < MOST_DOING or r[0] in WRONG]
        out.append(kept or None)
    return out


def answer(
    history: History,
    days: int,
    now: float,
    radios: dict[str, dict],
    ppm: Callable[[float, float], dict[str, list[list]]],
) -> dict:
    """Every radio over the last days, in columns of the same length.

    `radios`: name -> what the stations file says of it; those that are only in the history
    come after them."""
    step = STEPS[days]
    count = days * 86400 // step
    start = float((int(now // step) - count + 1) * step)
    spans: dict[str, list[tuple]] = defaultdict(list)
    for row in history.spans(start, now):
        spans[row[0]].append(row)
    counts: dict[str, dict[str, dict[int, int]]] = defaultdict(lambda: defaultdict(dict))
    rows = history.counts(start, now)
    for t, radio, kind, n in rows:
        box = counts[radio][kind]
        i = min(count - 1, max(0, int((t - start) // step)))
        box[i] = box.get(i, 0) + n
    clock = ppm(start, now)
    names = [*radios, *sorted((spans.keys() | counts.keys()) - radios.keys() - {OTHER_USB})]
    out = []
    for name in names[:MOST_RADIOS]:
        mine = spans.get(name, [])
        out.append(
            {
                "name": name,
                **radios.get(name, {"gone": True}),
                "columns": _columns(mine, start, step, count),
                "known_s": round(sum(s[2] - s[1] for s in mine)),
                "away_s": round(sum(s[2] - s[1] for s in mine if s[3] in AWAY)),
                "failed_s": round(sum(s[2] - s[1] for s in mine if s[3] == "failed")),
                "counts": {k: sorted(map(list, v.items())) for k, v in counts[name].items()},
                "clock": clock.get(name, []),
            }
        )
    return {
        "days": days,
        "step_s": step,
        "start": start,
        "columns": count,
        "now": now,
        "began": history.began(),
        "radios": out,
        "more": max(0, len(names) - MOST_RADIOS),
        "other_usb": {k: sorted(map(list, v.items())) for k, v in counts[OTHER_USB].items()},
        "events": _events(spans, rows),
    }


def _events(spans: dict[str, list[tuple]], counts: list[tuple]) -> list[dict]:
    """What went wrong, newest first."""
    out = [
        {"time": since, "radio": radio, "kind": kind, "what": what, "seconds": round(until - since)}
        for mine in spans.values()
        for radio, since, until, kind, what in mine
        if kind in WRONG
    ]
    out += [{"time": t, "radio": radio, "kind": kind, "n": n} for t, radio, kind, n in counts]
    out.sort(key=lambda e: -e["time"])
    return out[:MOST_EVENTS]


# -- extension ----------------------------------------------------------------------------------


class RadioHistory(Extension):
    name = NAME
    script = "radiohistory.js"
    page = "system"

    def __init__(
        self,
        manager: Any,
        calibration_log: Path,
        clock: Callable[[], float] = time.time,
        steady: Callable[[], float] = time.monotonic,
    ):
        from .inventory import SimulatedBackend

        self.manager, self.calibration_log, self.clock = manager, calibration_log, clock
        self.demo = bool(getattr(getattr(manager, "settings", None), "demo", False))
        self.simulated = self.demo or isinstance(
            getattr(manager, "backend", None), SimulatedBackend
        )
        self.keeper = Keeper(manager, self._where, clock, steady)
        self._began = clock()
        self._made: dict[str, list[list]] | None = None  # the demo's clock errors
        self._making = threading.Lock()

    def _where(self) -> str | Path:
        """Beside the messages. Made-up radios, and a box without a store, only in memory."""
        store = getattr(self.manager, "message_store", None)
        if self.simulated or store is None or store.path == ":memory:":
            return ":memory:"
        return Path(store.path).with_name("radiohistory.db")

    def attach(self, manager: Any) -> None:
        manager.subscribe("health", lambda results: self._guarded(self.keeper.turn))
        manager.subscribe("started", lambda station, job: self._guarded(self.keeper.look))
        manager.subscribe("stopped", lambda station: self._guarded(self.keeper.look))

    def _guarded(self, work: Callable[[], None]) -> None:
        with faults.guard(self.manager, "radio history", "the history of the radios has a gap"):
            work()

    def stop(self) -> None:
        self.keeper.close()

    def _demo(self) -> None:
        with self._making:
            if self._made is None:
                from .radiohistorydemo import fill

                self._made = fill(self.keeper.history(), self.manager.config, self._began)

    def _ppm(self, since: float, until: float) -> dict[str, list[list]]:
        if self.demo:
            made = self._made or {}
            return {n: [p for p in rows if since <= p[0] <= until] for n, rows in made.items()}
        return clock_errors(self.calibration_log, since, until)

    def view(self, days: int) -> dict:
        if self.demo:
            self._demo()
        self._guarded(self.keeper.catch_up)
        radios = {
            name: {"ppm": spec.ppm, "clock_from": spec.clock, "driver": spec.match.get("driver")}
            for name, spec in self.manager.config.devices.items()
        }
        metrics = getattr(self.manager, "metrics", None)
        found = answer(self.keeper.history(), days, self.clock(), radios, self._ppm)
        return {
            **found,
            "simulated": self.simulated,
            "kept": self.simulated or self.keeper.history().path != ":memory:",
            "counts_lost": self.demo or metrics is not None,
            "counts_usb": self.demo
            or (metrics is not None and metrics.monitored_usb_errors is not None),
        }

    def routes(self, app: Any) -> None:
        from fastapi import HTTPException

        @app.get("/api/radiohistory")
        def radiohistory(days: int = 7):
            if days not in STEPS:
                raise HTTPException(400, f"days must be one of {', '.join(map(str, STEPS))}")
            try:
                return self.view(days)
            except (OSError, sqlite3.Error) as exc:
                raise HTTPException(503, f"the radio history cannot be read: {exc}") from None


def make_extension(args: Any, config: Any, manager: Any) -> RadioHistory:
    log_file = getattr(args, "calibration_log", None) or calibration.DEFAULT_LOG
    return RadioHistory(manager, Path(log_file))
