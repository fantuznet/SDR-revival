"""How much room this box's own messages may take, and what happens at the limit.

messages.db is cleaned by age (`retention_days`). On a busy site that alone is no
limit: a month of AIS or ADS-B fills an SD card. So the messages also have a size
limit, `store: {max_mb: ...}`. Without one in the stations file it is DISK_SHARE of the
disk that holds the database, at most MAX_BYTES (what systemd's journal does by
default, too). The messages of paired boxes have a limit of their own (`boxes_max_mb`).

At the limit the oldest messages go, STEP_ROWS at a time. Between two steps the database
is free, so a decoder that wants to store waits for one step at most, and one turn takes
no longer than TURN_SECONDS. What is too old goes the same way.

The health check and the System page say so before the limit is reached, but only when it
will be: a log that `retention_days` keeps below the limit needs no warning. A box that is
over the default limit when it first hears of it (after an update) deletes nothing for
GRACE_DAYS, so there is time to give the log more room.
"""

from __future__ import annotations

import contextlib
import math
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import storecare

if TYPE_CHECKING:
    from .store import Store

MAX_BYTES = 4_000_000_000  # the default limit on a large disk
DISK_SHARE = 0.1  # and on a small one: this part of the disk
MIN_MB = 10  # less is a typing mistake: an empty database takes some of it already
MAX_MB = 1e6
TRIM_TO = 0.98  # of the limit: room for some hours, so that not every turn deletes
WARN_AT = 0.6  # of the limit, when the log will reach it
FULL_AT = 0.95
CHECK_EVERY = 60.0  # seconds between two looks at the size
STEP_ROWS = 500
STEP_PAUSE = 0.05  # seconds in which the decoders can store
TURN_SECONDS = 2.0
TIDY_SHARE = 0.25  # deleted messages to the ones kept, in the search index
TIDY_ROWS = 100  # and never for less
TIDY_PAGES = 200  # of the index in one step
GRACE_DAYS = 7.0
FROM = "size_limit_from"  # in the database: when the default limit begins to count there


def limit_bytes(max_mb: Any) -> int | None:
    """`max_mb` of the stations file in bytes, None for the default."""
    if max_mb is None:
        return None
    if (
        isinstance(max_mb, bool)
        or not isinstance(max_mb, int | float)
        or not MIN_MB <= max_mb <= MAX_MB
    ):
        raise ValueError(f"store: max_mb must be a number of megabytes from {MIN_MB}")
    return int(max_mb * 1e6)


def default_limit(path: str) -> int:
    """The limit for a database at `path` when the stations file names none."""
    if path != ":memory:":
        with contextlib.suppress(OSError):
            return int(min(MAX_BYTES, shutil.disk_usage(Path(path).parent).total * DISK_SHARE))
    return MAX_BYTES


def human(n: float) -> str:
    if n >= 1e9:
        return f"{n / 1e9:.1f} GB"
    return f"{n / 1e6:.0f} MB" if n >= 1e7 else f"{n / 1e6:.1f} MB"


def _days(n: float) -> str:
    if n < 2:
        hours = max(1, round(n * 24))
        return f"{hours} hour{'s' if hours > 1 else ''}"
    return f"{n:.0f} days"


class LogRoom:
    """Keeps the own messages of one store within its limit. One thread takes the
    turns (StoreExtension); `view` and `health` may be asked by any."""

    def __init__(
        self,
        store: Store,
        limit: int | None = None,
        retention_days: float | None = None,
        wait: Callable[[float], Any] = time.sleep,
        tick: Callable[[], float] = time.monotonic,
    ):
        self.store = store
        self._asked = limit
        self.follow()
        self.days = float(retention_days or 0)
        self.wait = wait
        self.tick = tick
        self._next = -math.inf
        self._tidy = 0  # steps left in clearing the search index

    def follow(self) -> None:
        """Set the limit for the place where the store keeps its messages now."""
        limit = self._asked
        if self.store.path == storecare.MEMORY:
            limit = min(limit or math.inf, storecare.MEMORY_BYTES)
        self.chosen = limit is not None
        self.limit = default_limit(self.store.path) if limit is None else limit

    def _drop(self, rows: float, before: float | None = None) -> tuple[int, bool]:
        """Delete the `rows` oldest messages, or as many as one turn has time for.
        (how many, whether that was all)"""
        dropped, end = 0, self.tick() + TURN_SECONDS
        while dropped < rows:
            step = int(min(STEP_ROWS, rows - dropped))
            n = self.store.drop_oldest(step, before)
            dropped += n
            if n < step or dropped >= rows:
                break
            if self.tick() >= end:
                return dropped, False
            self.wait(STEP_PAUSE)
        return dropped, True

    def clear(self, before: float) -> tuple[int, bool]:
        """Delete what was received before `before`: (how many, whether that was all)."""
        return self._drop(math.inf, before)

    def turn(self, now: float) -> int:
        """Delete the oldest messages if they take more than the limit."""
        if self._tidy:
            self._go_on_tidying()
            return 0
        if self.tick() < self._next:
            return 0
        room = self.store.own_room()
        if room["dead"] > max(TIDY_ROWS, room["count"] * TIDY_SHARE):
            # First of all: it may give back all the room that is missing.
            self._tidy = room["bytes"] // (TIDY_PAGES * 4096) + 10
            self._go_on_tidying(begin=True)
            return 0
        over = room["bytes"] > self.limit
        begins = self._begins(now)
        if begins >= now + GRACE_DAYS * 86400 and now >= (room["first"] or 0):
            self.store.set_meta(FROM, str(begins if over else 0))
        if not over or now < begins:
            self._next = self.tick() + CHECK_EVERY
            return 0
        # In proportion, not until the file has shrunk enough: it is measured again in
        # the next turn, so a wrong guess costs a few messages and never the whole log.
        share = 1 - self.limit * TRIM_TO / room["bytes"]
        gone, _ = self._drop(math.ceil(room["count"] * share))
        if not gone:
            self._next = self.tick() + CHECK_EVERY
        return gone

    def _go_on_tidying(self, begin: bool = False) -> None:
        end = self.tick() + TURN_SECONDS
        while self._tidy:
            self._tidy -= 1
            if not self.store.tidy_search(TIDY_PAGES, begin):
                self._tidy = 0
            begin = False
            if self.tick() >= end:
                break
            if self._tidy:
                self.wait(STEP_PAUSE)

    def _begins(self, now: float) -> float:
        """From when on the limit counts: at once, unless it is the default one and the
        database was over it before anybody could know. The latest time possible while
        that is not written down, or when a clock that ran ahead wrote it."""
        if self.chosen:
            return 0.0
        latest = now + GRACE_DAYS * 86400
        try:
            return min(latest, float(self.store.meta(FROM) or latest))
        except ValueError:
            return latest

    def view(self, now: float | None = None) -> dict[str, Any]:
        """For the System page: `state` is ok, filling, full or grace, and `advice` says
        what the last three mean."""
        now = time.time() if now is None else now
        room = self.store.own_room()
        taken, first = room["bytes"], room["first"]
        span = max(now - first, 3600.0) / 86400 if first is not None else 0.0
        # What it will take once it goes back as far as it may.
        whole = taken * max(1.0, self.days / span) if self.days and span else math.inf
        state = "ok"
        if taken > self.limit and now < self._begins(now):
            state = "grace"
        elif whole > self.limit and taken >= self.limit * WARN_AT:
            state = "full" if taken >= self.limit * FULL_AT else "filling"
        return {
            **room,
            "limit": self.limit,
            "default": not self.chosen,
            "days": round(span, 2),
            "retention_days": self.days or None,
            "state": state,
            "advice": self._advice(state, taken, span, now),
        }

    def _advice(self, state: str, taken: int, span: float, now: float) -> str:
        if state == "ok":
            return ""
        takes = f"this box's own messages take {human(taken)} of {human(self.limit)}"
        early = f", before {self.days:g} days (`retention_days`) are over" if self.days else ""
        if state == "grace":
            day = time.strftime("%Y-%m-%d", time.localtime(self._begins(now)))
            what = f"{takes}, the default limit. From {day} on the oldest are deleted"
        elif state == "full":
            what = f"{takes}. The oldest are deleted{early}: the log goes back {_days(span)}"
        else:
            left = _days((self.limit - taken) * span / taken)
            what = f"{takes} and reach that in about {left}. Then the oldest are deleted{early}"
        fewer = ", or keep them for fewer days with `retention_days`" if self.days else ""
        return f"{what}. Give them more room with `store: {{max_mb: ...}}`{fewer}."

    def health(self) -> list:
        from .health import Result

        view = self.view()
        if view["state"] == "ok":
            return []
        return [Result("sdrbox", "message log size", "WARN", view["advice"])]
