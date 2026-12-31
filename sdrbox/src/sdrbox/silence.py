"""A station that runs, but has fallen silent at an hour at which it never was.

A decoder that ends is started again. One that hangs, or whose antenna came off, keeps
"running" and says nothing, and nothing is also what a quiet band sounds like. The message
log knows the difference for busy stations: if something came every ten minutes at this time
of day on most of the last days, and nothing for an hour now, somebody should look.

Decoders with a sign of life of their own are restarted by `stall_timeout` instead
(flowhealth.py). This only warns: whether it is the radio, the cable or the band, the
box cannot know.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

HOUR = 3600.0
STEPS = 6  # an hour is steady when each of its six parts brought something
DAYS = 7
STEADY_DAYS = 3  # at least so many of them
MAX_STATIONS = 64

Heard = Callable[[str, float, float], bool]  # a message of the station from t0 until t1?


def usual(heard: Heard, station: str, now: float) -> int:
    """On how many of the last days this hour was steady. 0 when it was silent on one of
    them although the station had decoded something shortly before or after."""
    steady = 0
    for day in range(1, DAYS + 1):
        end = now - day * 86400
        start = end - HOUR
        if not heard(station, start, end):
            if heard(station, start - 3 * HOUR, end + 3 * HOUR):
                return 0  # it is quiet here now and then
            continue  # it did not run that day
        step = HOUR / STEPS
        steady += all(
            heard(station, start + i * step, start + (i + 1) * step) for i in range(STEPS)
        )
    return steady


def check(jobs: dict[str, Any], heard: Heard, now: float | None = None) -> list:
    from .health import Result

    now = time.time() if now is None else now
    out = []
    for name, job in list(jobs.items())[:MAX_STATIONS]:
        if job.state != "running" or now - job.started_at < HOUR or heard(name, now - HOUR, now):
            continue
        days = usual(heard, name, now)
        if days < STEADY_DAYS:
            continue
        out.append(
            Result(
                name,
                "silent",
                "WARN",
                f"it runs, but nothing was decoded for an hour. On {days} of the last {DAYS} days"
                " something came all the time at this hour. Look at its log and the antenna, or"
                " start it again (docs/station-health.md)",
            )
        )
    return out
