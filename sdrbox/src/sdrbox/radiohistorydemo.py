"""A made-up past for the "Radio history" panel under --simulate demo.

One quarter of a year with what such a box can meet: a radio that loses samples on busy
evenings, one that falls off the USB together with resets, a station that gives up, a night
without power, and clocks that follow the temperature of the room.
"""

from __future__ import annotations

import math
import random
from typing import Any

from .radiohistory import KEEP_DAYS, SLOT_S, Span

DAY = 86400.0


def fill(history: Any, config: Any, now: float) -> dict[str, list[list]]:
    """Writes the rows, and returns the clock errors per radio."""
    rng = random.Random(230)
    began = now - KEEP_DAYS * DAY + 3600
    off = (now - 4.2 * DAY, now - 3.95 * DAY)  # nobody was there
    spans: list[Span] = []
    counts: dict[tuple[int, str, str], int] = {}
    clock: dict[str, list[list]] = {}

    def happened(t: float, radio: str, kind: str, n: int) -> None:
        if began < t < now and not off[0] <= t <= off[1]:
            key = int(t // SLOT_S), radio, kind
            counts[key] = counts.get(key, 0) + n

    for k, (name, spec) in enumerate(config.devices.items()):
        stations = [s.name for s in config.stations_for(name)] or [""]
        cuts: list[tuple[float, float, str, str]] = []  # what breaks into the usual day
        if k == 1:
            for ago in (1.6, 1.52, 12.3, 41.0):
                t = now - ago * DAY
                cuts.append((t, t + rng.uniform(900, 5400), "missing", ""))
                happened(t - 200, name, "lost", rng.randint(20, 60))
                happened(t, name, "usb-reset", rng.randint(1, 3))
                happened(t, name, "usb-gone", 1)
        if k == 2:
            t = now - 5.4 * DAY
            cuts.append((t, t + 0.35 * DAY, "failed", stations[0]))
            happened(t - 400, name, "restarts", 5)
        t = began
        while t < now:
            station = stations[0] if rng.random() < 0.8 else rng.choice(stations)
            usual = [
                (rng.uniform(14, 20) * 3600, "run", station),
                (rng.uniform(3, 8) * 3600, "idle", ""),
            ]
            for length, kind, what in usual:
                kind, what = (kind, what) if what or kind == "idle" else ("idle", "")
                if t < now:
                    spans += _without(
                        Span(name, t, min(now, t + length), kind, what), [*cuts, (*off, "", "")]
                    )
                t += length
        spans += [Span(name, a, min(b, now), kind, what) for a, b, kind, what in cuts if a > began]
        if k == 0:  # the evenings, when the computer has the most to do
            for ago in range(KEEP_DAYS):
                if rng.random() < 0.3:
                    for _ in range(rng.randint(1, 6)):
                        happened(
                            now - (ago + rng.uniform(0.05, 0.25)) * DAY,
                            name,
                            "lost",
                            rng.randint(1, 14),
                        )
        outside = spec.clock == "external"
        base = 0.0 if outside else spec.ppm or rng.uniform(-1.5, 1.5)
        rows = []
        for i in range(KEEP_DAYS * 2 if k % 3 == 0 else 12 if k % 3 == 1 else 0):
            t = now - (i * (0.5 if k % 3 == 0 else 6.5) + rng.uniform(0.02, 0.2)) * DAY
            if t > began and not off[0] <= t <= off[1]:
                warm = (
                    0.0 if outside else 0.35 * math.sin(t / DAY * 0.45) + rng.uniform(-0.06, 0.06)
                )
                rows.append(
                    [round(t), round(base + warm + rng.uniform(-0.01, 0.01), 3), "gps", False]
                )
        clock[name] = sorted(rows)
    happened(now - 2.3 * DAY, "", "usb-error", 2)
    history.add(spans, counts)
    return clock


def _without(span: Span, cuts: list[tuple]) -> list[Span]:
    """The span without the times in `cuts`."""
    out = [span]
    for a, b, *_ in cuts:
        rest = []
        for s in out:
            if b <= s.since or a >= s.until:
                rest.append(s)
                continue
            if a > s.since:
                rest.append(Span(s.radio, s.since, a, s.kind, s.what))
            if b < s.until:
                rest.append(Span(s.radio, b, s.until, s.kind, s.what))
        out = rest
    return out
