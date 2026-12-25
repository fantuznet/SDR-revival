"""3D reception map: what another height or place would bring, and how the
antenna did over time (reception.py serves both).

plan() works from the terrain alone: how far an airliner, a low aircraft and
the ground are in direct sight from each height. The part of that range this
antenna really reaches is known from its receptions and is applied to both
sides, so the comparison is about the place, not about the antenna. What
stands on the roof is not in the terrain: the helper (reach3d.py) finds that.

trend() puts one number for the level and one for the covered area on every
time block the history keeps. A level that falls and stays down is water in
a connector, a failing amplifier or a cable, long before the range shows it.

Pure Python, no I/O.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable
from typing import Any

from . import coverage
from .reach3d import KM, N, Sight, level_at_1km, reach_of

HEIGHTS = (2.0, 5.0, 10.0, 15.0, 20.0, 30.0)  # compared in one go
MAX_HEIGHT_M = 200.0
AIRLINER_M = 10_700.0  # until aircraft were heard
LOW_M = 1000.0  # above the ground at the antenna: gliders, helicopters, approaches
GROUND_SEEN_M = 2.0  # a car or a hand-held
STEP = coverage.STEP_DEG

MIN_BLOCK = 200  # receptions a time block needs before it says anything
MIN_DIRECTIONS = 9  # of 36
EARLIER = 4  # blocks to compare the newest ones with
LEVEL_DROP_DB = 3.0
AREA_DROP = 0.6


# ---------------------------------------------------------------- planning


def ladder(asked: float, now: float) -> list[float]:
    """The heights to work out: the round ones, the one asked for and the one
    the antenna has now (sdrdsp takes 8 at a time)."""
    return sorted({*HEIGHTS, round(asked, 1), round(now, 1)})


def view(lines: list, cover: list | None, ground_m: float, height_m: float, high_m: float,
         low_m: float, share: float) -> dict:  # fmt: skip
    """What one height at one place sees. high_m and low_m: metres above the
    sea; share: the part of the range in sight that the antenna reaches."""
    sight = Sight(lines, height_m)
    base = ground_m + height_m
    out: dict[str, Any] = {"height_m": height_m, "ground_m": round(ground_m, 1)}
    for name, alt in (("high", high_m), ("low", low_m)):
        km = [
            share * sum(sight.reach(a, alt - base) for a in range(i, i + STEP)) / STEP
            for i in range(0, 360, STEP)
        ]
        out[f"{name}_km"] = [round(v, 1) for v in km]
        out[f"{name}_km2"] = round(sum(0.5 * v * v * math.radians(STEP) for v in km))
    known = [v for v in cover or () if v is not None]
    out["ground_pct"] = (
        round(100 * sum(v <= GROUND_SEEN_M for v in known) / len(known), 1) if known else None
    )
    return out


def percent(a: float, b: float) -> float:
    """How much more b is than a."""
    return 100 * (b - a) / a if a else 0.0


def _directions(gain: list[float]) -> list[dict]:
    """Runs of directions that change by more than 5 km and a quarter of the
    largest change, the largest first."""
    most = max((abs(g) for g in gain), default=0.0)
    out = []
    for sign in (1, -1):
        flags = [sign * g > max(5.0, 0.25 * most) for g in gain]
        if not any(flags):
            continue
        for a, b in coverage._merge_runs(flags):
            size = (b - a) % len(gain) + 1
            part = [gain[(a + k) % len(gain)] for k in range(size)]
            out.append(
                {
                    "from_deg": a * STEP,
                    "to_deg": (b + 1) * STEP,
                    "toward": coverage.compass((a + size / 2) * STEP % 360),
                    "km": round(statistics.fmean(part)),
                }
            )
    return sorted(out, key=lambda r: -abs(r["km"]) * ((r["to_deg"] - r["from_deg"]) % 360 or 360))


def _more(pct: float) -> str:
    return f"{1 + pct / 100:.0f} times as much" if pct >= 200 else f"{pct:.0f} % more"


def compare(now: dict, then: dict, moved_km: float, shadow: dict | None) -> dict:
    """The words for one comparison: {"verdict", "directions"}."""
    high = percent(now["high_km2"], then["high_km2"])
    low = percent(now["low_km2"], then["low_km2"])
    ground = (then["ground_pct"] or 0) - (now["ground_pct"] or 0)
    gain = [b - a for a, b in zip(now["high_km"], then["high_km"], strict=True)]
    runs = _directions(gain)
    where = "that place" if moved_km else f"{then['height_m']:g} m"
    if high <= -5 or low <= -5:
        verdict = f"Worse in total: from {where} the terrain hides more than it does now."
        opens = [r for r in runs if r["km"] > 0]
        if opens:
            verdict += f" Only toward {opens[0]['toward']} it opens the view."
    elif max(high, low, 5 * ground) < 5:
        verdict = f"Hardly worth it for the terrain: {where} sees about the same."
    else:
        verdict = (
            f"{where[0].upper() + where[1:]} covers {_more(high)} for airliners and "
            f"{_more(low)} for low aircraft"
            + (
                f". It sees {then['ground_pct']:.1f} % of the ground around instead of "
                f"{now['ground_pct'] or 0:.1f} %."
                if ground >= 0.5
                else "."
            )
        )
        if high < 5:
            verdict += " Airliners are high enough to be seen anyway."
    if shadow and not moved_km and then["height_m"] > now["height_m"]:
        up = then["height_m"] - now["height_m"]
        far = up / math.tan(math.radians(max(shadow["up_to_deg"], 1)))
        verdict += (
            f" Going up {up:g} m also clears what blocks {shadow['toward']}, if that stands within "
            f"{far:.0f} m of the antenna."
        )
    return {
        "verdict": verdict,
        "high_pct": round(high, 1),
        "low_pct": round(low, 1),
        "ground_points": round(ground, 1),
        "directions": runs[:4] if abs(high) >= 5 else [],
    }


# ---------------------------------------------------------------- over time


def trend(blocks: Iterable[tuple[int, float, int, dict[tuple, list]]]) -> list[dict]:
    """One row per time block: (setup, start, days, cells) of one radio and
    band -> level against the usual one and the area heard."""
    rows, base = [], []
    blocks = [b for b in blocks if sum(v[N] for v in b[3].values()) >= MIN_BLOCK]
    # One yardstick for all blocks, or a day with only near traffic would look
    # stronger than one with far traffic.
    reach = statistics.median([_reach(b[3]) for b in blocks]) if blocks else 0.0
    for setup, start, days, cells in blocks:
        groups: dict[int, list] = {}
        for k, v in cells.items():
            groups.setdefault(k[2] * 5 // STEP, []).append(v)
        far = [reach_of(g) or 0.0 for g in groups.values()]
        level = level_at_1km(cells, reach)
        if level is not None:
            base.append(level)
        rows.append(
            {
                "setup": setup,
                "start": start,
                "days": days,
                "receptions": sum(v[N] for v in cells.values()),
                "directions": sum(f > 0 for f in far),
                "level_db": level,
                "km2": round(sum(0.5 * f * f * math.radians(STEP) for f in far)),
            }
        )
    usual = statistics.median(base) if base else 0.0
    for r in rows:
        if r["level_db"] is not None:
            r["level_db"] = round(r["level_db"] - usual, 1)
    return rows


def _reach(cells: dict[tuple, list]) -> float:
    return max(v[KM] for v in cells.values())


def warning(rows: list[dict], setup: int | None) -> dict | None:
    """The antenna got worse and stayed so: the two newest finished blocks
    against the ones before, within one setup."""
    mine = [
        r for r in rows
        if r["setup"] == setup and r["directions"] >= MIN_DIRECTIONS and not r.get("open")
    ]  # fmt: skip
    if len(mine) < EARLIER + 2:
        return None
    new, old = mine[-2:], mine[:-2]
    usual = [r["level_db"] for r in old if r["level_db"] is not None]
    level = [r["level_db"] for r in new if r["level_db"] is not None]
    if len(usual) >= EARLIER and len(level) == 2:
        fell = statistics.median(usual) - max(level)
        if fell >= LEVEL_DROP_DB:
            return {
                "what": "level",
                "since": new[0]["start"],
                "db": round(fell, 1),
                "text": f"Signals arrive {fell:.0f} dB weaker than before. Look for water in a "
                "connector, a damaged cable, or an amplifier without power; a lower gain setting "
                "does the same.",
            }
    # The area grows with the traffic: only days against days, and only when
    # there was about as much to hear.
    alike = [r for r in old if r["days"] == new[0]["days"] == new[1]["days"]]
    if len(alike) < EARLIER:
        return None
    area = statistics.median(r["km2"] for r in alike)
    traffic = statistics.median(r["receptions"] for r in alike)
    if min(r["receptions"] for r in new) < 0.5 * traffic:
        return None
    share = max(r["km2"] for r in new) / area if area else 1.0
    if share < AREA_DROP:
        return {
            "what": "area",
            "since": new[0]["start"],
            "pct": round(100 * share),
            "text": f"The area heard is down to {100 * share:.0f} % of what it was, with about as "
            "much traffic. Something new may stand in the way of the antenna.",
        }
    return None
