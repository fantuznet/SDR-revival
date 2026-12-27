"""Parts of the 3D reception map that live in a module of their own.

The map (reception.py) reads the message store once, keeps cells per direction
and answers what the panel draws. A part adds one more question to it, with its
own tables in the same reception.db, its own place in the message store and its
own addresses under /api/reception/. It may

    read       decodes of the kinds it names, in the order they were stored
    minute     every minute the map knows an aircraft was there, heard or not
               (reachmiss.py), with the direction, height and distance of it
    tick       every two minutes while the box runs: what is known now and never
               stored, such as which radio listens to what
    write      its rows, in one transaction with how far it has read: a crash
               never counts a decode twice
    compact    drop or merge what is old, once a day
    demo       fill itself for the made-up antenna of the demo
    routes     answer the panel

A part that fails says so in `fault` and leaves the map and the other parts
alone. Nothing here tunes a radio, and nothing asks a service on the internet.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from .reachmiss import Fix
    from .reception import History, Reception

MAX_CACHED = 6


class Decode(NamedTuple):
    """One stored decode, for `Part.read`."""

    ts: float
    station: str
    device: str  # the radio of the station
    kind: str
    ident: str
    data: dict


class Part:
    name = ""  # its facts, its addresses
    tables: tuple[str, ...] = ()  # each with a column `setup`: the antenna setup
    schema = ""  # CREATE TABLE IF NOT EXISTS ..; for each of them
    kinds: tuple[str, ...] = ()  # kinds of decodes to read; none: `read` is not called

    def __init__(self, engine: Reception):
        self.engine = engine
        self.fault: str | None = None
        self._kept: OrderedDict[tuple, Any] = OrderedDict()
        self._lock = threading.Lock()

    # -- collecting
    def read(self, decodes: list[Decode], setup_at: Callable[[float], int | None]) -> None:
        """More of the store. `setup_at(ts)` is the antenna setup of that time, None
        at an earlier place. Keep what is counted until `write`."""

    def minute(self, setup: int, device: str, ident: str, fix: Fix, heard: bool,
               cell: tuple[tuple, list]) -> None:  # fmt: skip
        """An aircraft was there at `fix.ts`; `cell` is (key, values) of reach3d."""

    def tick(self, now: float) -> None:
        """The box runs, and has read what was stored. `write` follows."""

    def write(self, db: Any) -> None:
        """Store what was counted, and start again from nothing."""

    def compact(self, db: Any, today: int) -> None:
        """Once a day; `today` counts days since 1970."""

    def reset(self) -> None:
        """Forget what was counted and not written: the store is read again."""

    def demo(self, demo: Any, setups: list[int]) -> None:
        """Count made-up receptions (receptiondemo.Demo) for these antenna setups;
        `write` follows."""

    # -- answering
    def routes(self, app: Any, ask: Callable) -> None:
        """Addresses under /api/reception/; `await ask(work, ..)` runs work beside
        the event loop and turns a ReceptionError into an answer."""

    def rows(self, hist: History, table: str, sql: str, params: tuple = ()) -> list[tuple]:
        """The rows of a question to one of its tables; none when the database is
        only read and comes from an older version."""
        return hist.rows(table, sql, params)

    def cached(self, hist: History, key: tuple, work: Callable[[], Any]) -> Any:
        """The answer to `key`, worked out again when the map has read more, when the
        terrain or a height changed, and every hour."""
        full = (hist.version, self.engine.places, int(self.engine.clock() // 3600), *key)
        with self._lock:
            if full in self._kept:
                return self._kept[full]
        out = work()
        with self._lock:
            self._kept[full] = out
            while len(self._kept) > MAX_CACHED:
                self._kept.popitem(last=False)
        return out


def parts(engine: Reception) -> list[Part]:
    """Every part, made for one reception map."""
    from .reachballoon import Balloons
    from .reachbands import Bands
    from .reachcount import MessageCount
    from .reachfixed import Fixed
    from .reachhours import Hours
    from .reachnever import Never
    from .reachsolid import Solid
    from .reachtwo import Two

    return [
        part(engine) for part in (MessageCount, Hours, Two, Balloons, Fixed, Never, Solid, Bands)
    ]


class Clockwork:
    """What the map does with its parts: never lets one of them stop the rest."""

    def __init__(self, engine: Reception, made: list[Part] | None = None):
        self.engine = engine
        self.parts = parts(engine) if made is None else made

    def __iter__(self):
        return iter(self.parts)

    def each(self, work: Callable[[Part], Any]) -> None:
        for part in self.parts:
            self.one(part, work)

    @staticmethod
    def one(part: Part, work: Callable[[Part], Any]) -> Any:
        """What `work` answers; None when it failed."""
        try:
            return work(part)
        except Exception as exc:  # a fault in one part must not end the map
            part.fault = f"{type(exc).__name__}: {exc}"[:200]
            part.reset()
            return None

    def faults(self) -> list[str]:
        return [f"{p.name}: {p.fault}" for p in self.parts if p.fault]


def day_of(ts: float) -> int:
    return int(ts // 86400)


def hour_of(ts: float) -> int:
    """The hour of the day on the clock of the box, 0 to 23."""
    return time.localtime(ts).tm_hour
