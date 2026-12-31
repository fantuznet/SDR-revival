"""Made-up band occupancy for --simulate demo: no radio, no signal processing.

`run` stands in for `sdrdsp occupancy` and prints lines as the real job does, `fill_history`
makes up the days before. The panel says that it is made up.
"""

from __future__ import annotations

import json
import math
import random
import time
from typing import Any

from .units import parse_hz

DAYS = 45
AIR_DAYS = 12
EVERY_S = 5.0  # a line comes this often, and stands for a minute
# 2 m: Hz, most of the time in use, level, when: (hour, width) or None for always the same
TWO_METRES = (
    (144_174_000, 0.45, 14, (20, 5)),
    (144_300_000, 0.08, 18, (20, 2)),
    (144_800_000, 0.22, 31, (15, 6)),
    (145_225_000, 0.10, 24, (18, 2)),
    (145_500_000, 0.16, 22, (18, 3)),
    (145_600_000, 0.30, 34, (18, 3)),
    (145_650_000, 0.12, 19, (12, 3)),
    (145_725_000, 0.35, 27, (8, 2)),
    (145_800_000, 0.05, 12, None),
    (145_900_000, 0.99, 9, None),
)
AIRBAND = (
    (127_200_000, 0.98, 25, None),
    *(
        (118_000_000 + 25_000 * k, share, level, (14, 6))
        for k, share, level in (
            (11, 0.5, 30), (29, 0.35, 26), (75, 0.6, 33), (140, 0.2, 15), (203, 0.4, 21),
            (301, 0.15, 12), (377, 0.55, 28), (420, 0.1, 17), (515, 0.3, 24), (640, 0.2, 14),
        )
    ),
)  # fmt: skip


def _share(now: float, most: float, when: tuple[int, int] | None, factor: float) -> float:
    if when is None:
        return most
    hour, width = when
    at = time.localtime(now)
    off = abs((at.tm_hour + at.tm_min / 60 - hour + 12) % 24 - 12)
    return min(1.0, most * factor * (0.04 + 0.96 * math.exp(-((off / width) ** 2))))


def line(now: float, first: int, step: int, count: int, looks: int, rng: random.Random) -> dict:
    """What the job says about its last `looks` looks at each channel."""
    on, level = [0] * count, [2] * count
    for hz, most, db, when in (*TWO_METRES, *AIRBAND):
        i = round((hz - first) / step)
        if not 0 <= i < count:
            continue
        share = _share(now, most, when, rng.uniform(0.5, 1.5))
        on[i] = max(on[i], min(looks, round(looks * share)))
        if on[i]:
            level[i] = max(level[i], db + rng.randint(-3, 3))
    return {
        "event": "occupancy", "first": first, "step": step, "threshold": 6.0, "look_s": 0.1,
        "gain": 30.0, "t": round(now, 1), "seconds": looks / 10, "looked": [looks] * count,
        "on": on, "level": level, "noise_dbfs_hz": round(-128 + rng.uniform(-1, 1), 1),
    }  # fmt: skip


def run(device: str, given: dict[str, Any]) -> None:
    low, _, high = str(given["span"]).partition(":")
    lo, hi = parse_hz(low), parse_hz(high)
    step = parse_hz(given.get("channel") or 12_500)
    while not given.get("channel") and (hi - lo) / step + 1 > 800:
        step *= 2
    count = min(800, (hi - lo) // step + 1)
    rng = random.Random(device)
    while True:
        print(json.dumps(line(time.time(), lo, step, count, 600, rng)), flush=True)
        time.sleep(EVERY_S)


def fill_history(history: Any, radios: list[str], now: float) -> None:
    """A month and a half of 2 m, with a day and some nights without a radio, and some days
    of the airband."""
    from .occupancy import HOUR_S, Band, read_line

    if not radios:
        return
    rng = random.Random(144)
    until, rows = int(now // HOUR_S), []
    idle = time.localtime(now - 3 * 86400)[:3]
    plans = ((Band(radios[-1], 118_000_000, 25_000, 761), AIR_DAYS, 1),
             (Band(radios[0], 144_000_000, 12_500, 161), DAYS, 0))  # fmt: skip
    for band, days, ends in plans:
        for hour in range(until - 24 * days, until - ends):
            at = time.localtime(hour * HOUR_S)
            if at[:3] == idle or (band.step > 12_500 and at.tm_hour < 6):
                continue
            made = line(hour * HOUR_S + 1800, *band[1:], 36_000, rng)
            made["seconds"] = 3600
            rows.append((band, hour, read_line(made)[1]))
    history.add(rows)
