"""What to do when somebody sets the computer's clock.

Stations wait, repeat and delete by the time of day, and that can jump: a Raspberry Pi has
no clock of its own and is hours behind until it reaches a time server, a battery on a
mainboard is empty, somebody types a wrong year. `Shift` moves waiting times along, so that
"in five minutes" stays five minutes. `Ahead` stops deletion by age for a day when time
seems to have passed that nobody lived through.
"""

from __future__ import annotations

import time
from collections.abc import Callable

JUMP_S = 30.0  # smaller steps are a clock being kept right
AHEAD_S = 2 * 86400.0
HOLD_S = 86400.0  # a day in which a person or a time server can set the clock right


class Shift:
    """How far the clock was set since the last look.

    With a clock of the caller's own (a test's) and no `steady`, never."""

    def __init__(
        self, clock: Callable[[], float] = time.time, steady: Callable[[], float] | None = None
    ):
        self.clock = clock
        self.steady = steady or (time.monotonic if clock is time.time else clock)
        self._apart = self.clock() - self.steady()

    def moved(self) -> float:
        """Seconds, below 0 when it was set back; 0 when it was not set."""
        apart = self.clock() - self.steady()
        by, self._apart = apart - self._apart, apart
        return by if abs(by) >= JUMP_S else 0.0


class Ahead:
    """Whether the time can be trusted for deleting what is old.

    `seen` is when this was asked last, kept with the data. If far more time has passed, the
    box was off for long or the clock runs ahead, and nothing here can tell which. Deleting
    waits for HOLD_S then: a box that was off loses nothing by that, and a clock that is set
    right in the meantime has done no harm."""

    def __init__(self, steady: Callable[[], float] = time.monotonic):
        self.steady = steady
        self._since: float | None = None
        self.by = 0.0  # seconds it is ahead while this waits, else 0

    def trusted(self, now: float, seen: float | None) -> bool:
        if seen is None or now - seen < AHEAD_S:
            self._since, self.by = None, 0.0
            return True
        if self._since is None:
            self._since = self.steady()
        if self.steady() - self._since >= HOLD_S:
            self._since, self.by = None, 0.0
            return True
        self.by = now - seen
        return False
