"""The day that limits with a date are checked against, and how far the clock is believed.

A row of a country file can begin (`from`) and end (`until`) on a date. The
clock decides which rows hold, so a wrong clock could open what is closed: a
Raspberry Pi without a battery starts in 1970, or on the day it was last
switched off. `window()` therefore gives all days that today may be, and the
country's table (Country.table) is the narrowest of what holds on any of them:

- A clock that a time source has set: the days it is anywhere on Earth now.
  The law means its own midnight, so around a change both states count.
- Any other clock: every day since the newest of the built-in files was
  written, because the program cannot run before that.
"""

from __future__ import annotations

import ctypes
import datetime
import math
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

DAY = 86400
WEST, EAST = 12 * 3600, 14 * 3600  # the first and last time zones, seconds from UTC
FUTURE_DAYS = 15 * 366  # a clock this far past the newest file is taken as wrong
STAMP = Path("/run/systemd/timesync/synchronized")  # set once since the start, by timesyncd
TIMEX_BYTES = 1024  # struct timex is about 208 bytes; its first field, 0, means "read only"
TIME_ERROR = 5  # adjtimex(2): the clock is not synchronised
ASK_TIMEOUT_S = 3.0  # for timedatectl
ASK_AGAIN_S = 30.0  # after the answer no; a yes counts for as long as the program runs


@dataclass(frozen=True)
class Window:
    """The days that today may be, both included."""

    first: datetime.date
    last: datetime.date
    trusted: bool = True


def _kernel() -> int:
    """adjtimex(2), asked without changing anything: below TIME_ERROR the clock is
    synchronised, -1 when the question is not allowed."""
    try:
        ask = ctypes.CDLL(None, use_errno=True).adjtimex
    except (AttributeError, OSError, TypeError):
        return -1
    return ask(ctypes.create_string_buffer(TIMEX_BYTES))


def _timedated() -> bool:
    """The same answer from systemd, for a service with ProtectClock=yes, which
    may not ask the kernel (sdrbox.service is one)."""
    ask = ["timedatectl", "show", "--property=NTPSynchronized", "--value"]
    try:
        got = subprocess.run(ask, capture_output=True, timeout=ASK_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return got.returncode == 0 and got.stdout.strip() == b"yes"


class _Clock:
    """What was found out in this program. A clock that was set once stays right:
    it only runs on, also when the network is gone later."""

    was_set = False
    asked = -math.inf


def synchronised() -> bool:
    """Whether a time source has set this computer's clock since it started.

    Asked of Linux alone, for the small computers without a battery. Others
    keep their time while they are off, and count as set.
    """
    if sys.platform != "linux" or _Clock.was_set:
        return True
    if time.monotonic() - _Clock.asked < ASK_AGAIN_S:
        return False
    answer = _kernel()
    _Clock.was_set = 0 <= answer < TIME_ERROR or _stamped() or (answer < 0 and _timedated())
    _Clock.asked = time.monotonic()
    return _Clock.was_set


def _stamped() -> bool:
    try:
        return STAMP.exists()
    except OSError:
        return False


def window(floor: datetime.date) -> Window:
    """The days that today may be. floor: no day before it can be right."""
    now = time.time()
    if synchronised():
        try:
            first, last = (
                datetime.datetime.fromtimestamp(now + s, datetime.UTC).date() for s in (-WEST, EAST)
            )
        except (OverflowError, OSError, ValueError):
            first = last = datetime.date.min
        if floor <= last <= floor + datetime.timedelta(days=FUTURE_DAYS):
            return Window(max(first, floor), last)
    return Window(floor, datetime.date.max, trusted=False)
