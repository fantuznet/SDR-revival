"""Keeps the message log working when its file does not.

A power cut can damage a database, a card can turn read-only or full, somebody can delete
the file under a running program. None of that may keep the radios off the air, and as few
messages as possible may be lost:

- A damaged database is set aside as `messages.db.damaged-<time>` (the last KEEP of them
  stay) and an empty one takes its place. Decodes wait in memory for that moment.
- A database that cannot be opened at all is replaced by one in memory, of MEMORY_BYTES at
  most, until the file can be opened: then its messages move there.
- A file that was deleted or replaced is opened again.

The health check says so each time, so it reaches the alerts.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import sqlite3
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .store import Store

log = logging.getLogger(__name__)

MEMORY = ":memory:"
MEMORY_BYTES = 32_000_000
KEEP = 2  # damaged databases
RETRY_S = 60.0  # between two tries to open the file
TOLD_DAYS = 7  # the health check names a damaged database for so long
MOST_A_DAY = 3  # a card that damages the third one in a day gets no fourth

_DAMAGED = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
# The file or the disk is at fault, not the message: it can be stored later.
_LATER = (
    *_DAMAGED,
    sqlite3.SQLITE_BUSY,
    sqlite3.SQLITE_LOCKED,
    sqlite3.SQLITE_FULL,
    sqlite3.SQLITE_IOERR,
    sqlite3.SQLITE_READONLY,
    sqlite3.SQLITE_CANTOPEN,
)


def _code(exc: BaseException) -> int | None:
    code = getattr(exc, "sqlite_errorcode", None)
    return None if code is None or not isinstance(exc, sqlite3.DatabaseError) else code & 0xFF


def is_damaged(exc: BaseException) -> bool:
    """Whether SQLite says that the file is not a sound database."""
    return _code(exc) in _DAMAGED


def can_wait(exc: BaseException) -> bool:
    """Whether the same write may work later: the database was busy, damaged or full."""
    return _code(exc) in _LATER


def file_id(path: str) -> tuple[int, int] | None:
    try:
        found = os.stat(path)
    except OSError:
        return None
    return found.st_dev, found.st_ino


def damaged_files(path: str | Path) -> list[Path]:
    """The databases set aside beside `path`, the newest first."""
    path = Path(path)
    name = re.compile(re.escape(path.name) + r"\.damaged-\d{8}-\d{6}")
    with contextlib.suppress(OSError):
        return sorted((p for p in path.parent.iterdir() if name.fullmatch(p.name)), reverse=True)
    return []


def set_aside(path: str | Path) -> Path:
    """Move a damaged database out of the way, with what belongs to it."""
    path = Path(path)
    aside = path.with_name(f"{path.name}.damaged-{datetime.now():%Y%m%d-%H%M%S}")
    os.replace(path, aside)
    for end in ("-wal", "-shm"):
        with contextlib.suppress(FileNotFoundError):
            os.replace(f"{path}{end}", f"{aside}{end}")
    for old in damaged_files(path)[KEEP:]:
        for end in ("-wal", "-shm", ""):
            with contextlib.suppress(OSError):
                os.unlink(f"{old}{end}")
    return aside


class Care:
    """Looks after one store. `turn` belongs to the thread that writes (StoreExtension)."""

    def __init__(self, path: str | Path, tick: Callable[[], float] = time.monotonic):
        self.path = str(path)
        self.tick = tick
        self.why = ""  # the file cannot be used: messages are in memory
        self.instead_of = ""  # the place that was asked for, when it is not this one
        self._next = 0.0
        self._replaced: deque[float] = deque(maxlen=MOST_A_DAY)
        self._file: tuple[int, int] | None = None

    def open(self, make: Callable[[str], Store]) -> Store:
        """The store at `path`, or one in memory."""
        try:
            store = self._sound(lambda: make(self.path))
        except (sqlite3.Error, OSError) as exc:
            store = make(MEMORY)
            self._in_memory(exc)
        else:
            self._file = file_id(self.path)
        return store

    def _sound(self, work: Callable):
        """`work`, and once more with an empty database when the present one is damaged."""
        try:
            return work()
        except sqlite3.DatabaseError as exc:
            if not is_damaged(exc):
                raise
            self._replace(exc)
        return work()

    def _replace(self, exc: BaseException | str) -> None:
        now = self.tick()
        if len(self._replaced) == MOST_A_DAY and now - self._replaced[0] < 86400:
            raise OSError(
                f"it was damaged {MOST_A_DAY + 1} times in a day, the disk may be failing"
            )
        aside = set_aside(self.path)
        self._replaced.append(now)
        log.warning("%s is damaged (%s). It is kept as %s", self.path, exc, aside.name)

    def _in_memory(self, exc: BaseException) -> None:
        self.why = str(exc) or type(exc).__name__
        self._next = self.tick() + RETRY_S
        log.warning("messages are kept in memory: %s: %s", self.path, self.why)

    # -- while it runs ------------------------------------------------------
    def turn(self, store: Store) -> bool:
        """Repair what is wrong now. True when the store has another database than before,
        in which the numbers of the runs begin anew."""
        if self.path == MEMORY:
            return False
        if store.path == MEMORY:
            if self.tick() < self._next:
                return False
            return self._change(store, None)
        if store.damage:
            return self._change(store, store.damage)
        if self._file is None:  # opened by somebody else
            self._file = file_id(self.path)
        elif file_id(self.path) != self._file:
            log.warning("%s was deleted or replaced: opening it again", self.path)
            return self._change(store, None)
        return False

    def _change(self, store: Store, damage: str | None) -> bool:
        """Go on with the file, or with memory when it cannot be opened."""
        was = store.path
        try:
            if damage:
                store.shut()  # Windows moves no file that is open
                self._replace(damage)
            self._sound(lambda: store.open_file(self.path))
        except (sqlite3.Error, OSError) as exc:
            if was != MEMORY:
                store.open_file(MEMORY)
            self._in_memory(exc)
            return was != MEMORY
        self._file = file_id(self.path)
        self.why = ""
        return True

    # -- what the health check says -----------------------------------------
    def health(self) -> list:
        from .health import Result

        said = []
        if self.why:
            said.append(
                Result(
                    "sdrbox",
                    "message log",
                    "FAIL",
                    f"messages are only in memory, the newest {MEMORY_BYTES // 1_000_000} MB, and"
                    f" lost at the next restart. {self.path}: {self.why}",
                )
            )
        if self.instead_of:
            said.append(
                Result(
                    "sdrbox",
                    "message log",
                    "WARN",
                    f"{self.instead_of} is not writable, messages go to {self.path}",
                )
            )
        for aside in damaged_files(self.path)[:1]:
            when = datetime.strptime(aside.name[-15:], "%Y%m%d-%H%M%S")
            if 0 <= (datetime.now() - when).total_seconds() < TOLD_DAYS * 86400:
                said.append(
                    Result(
                        "sdrbox",
                        "message log",
                        "WARN",
                        f"the message log was damaged on {when:%Y-%m-%d at %H:%M} and began anew."
                        f" The old one is {aside} (docs/troubleshooting.md, A damaged message log)",
                    )
                )
        return said
