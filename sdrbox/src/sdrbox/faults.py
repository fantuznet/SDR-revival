"""One part of sdrbox that fails must not take the others with it, nor fail in silence.

`manager.faults` knows which parts have failed, the health panel and the alerts say so, and
the log has the whole story once. `guard` goes around one turn of a background loop: the loop
lives on, and a turn that works again ends the fault.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

log = logging.getLogger(__name__)
MOST_SAID = 300  # characters of an error


def describe(exc: BaseException) -> str:
    text = " ".join(str(exc).split())
    named = text if isinstance(exc, ValueError) and text else f"{type(exc).__name__}: {text}"
    return named.rstrip(": ")[:MOST_SAID]


@dataclass
class Fault:
    status: str  # FAIL WARN
    detail: str
    since: datetime
    times: int = 1


class Faults:
    def __init__(self) -> None:
        self._now: dict[str, Fault] = {}
        self._lock = threading.Lock()

    def add(self, part: str, what: str, exc: BaseException, status: str = "WARN") -> None:
        """`part` failed. `what` says what that means for the box."""
        detail = f"{what}: {describe(exc)}"
        with self._lock:
            known = self._now.get(part)
            if known is not None and known.detail == detail:
                known.times += 1
                return
            since = known.since if known is not None else datetime.now()
            times = known.times + 1 if known is not None else 1
            self._now[part] = Fault(status, detail, since, times)
        log.error("%s: %s", part, detail, exc_info=exc)

    def over(self, part: str) -> None:
        if part in self._now:
            with self._lock:
                self._now.pop(part, None)
            log.warning("%s: works again", part)

    def __contains__(self, part: str) -> bool:
        return part in self._now

    def health(self) -> list:
        from .health import Result

        with self._lock:
            now = list(self._now.items())
        return [
            Result(
                "sdrbox",
                part,
                f.status,
                f"{f.detail} (since {f.since:%Y-%m-%d %H:%M}"
                + (f", {f.times} times)" if f.times > 1 else ")"),
            )
            for part, f in now
        ]


@contextlib.contextmanager
def guard(
    manager: Any, part: str, what: str = "its work in the background failed"
) -> Iterator[None]:
    """Around one turn of a loop. A program without a manager's `faults` only logs."""
    faults = getattr(manager, "faults", None)
    try:
        yield
    except Exception as exc:
        if isinstance(faults, Faults):
            faults.add(part, what, exc)
        else:
            log.warning("%s: %s: %s", part, what, describe(exc))
    else:
        if isinstance(faults, Faults):
            faults.over(part)
