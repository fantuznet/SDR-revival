"""3D reception map: what another height or place would bring, and how the
antenna did over time (reception.py serves both).

plan() works from the terrain alone: how far an airliner, a low aircraft and
the ground are in direct sight from each height. The part of that range this
antenna really reaches is known from its receptions and is applied to both
sides, so the comparison is about the place, not about the antenna. What
stands on the roof is not in the terrain: the helper (reach3d.py) finds that.

Heard goes further once enough aircraft were watched (reachmiss.py): how many of
the aircraft that really fly here the antenna would hear from there.

trend() puts one number for the level and one for the covered area on every
time block the history keeps. A level that falls and stays down is water in
a connector, a failing amplifier or a cable, long before the range shows it.

Pure Python, no I/O.
"""

from __future__ import annotations

import bisect
import math
import statistics
from collections.abc import Iterable
from typing import Any

from . import coverage, reachmiss
from .reach3d import (
    ALT,
    FREQS,
    KM,
    LAT,
    LEVELS,
    LON,
    N,
    Place,
    Sight,
    classify,
    elevation,
    level_at_1km,
    reach_of,
    slant_km,
)

HEIGHTS = (2.0, 5.0, 10.0, 15.0, 20.0, 30.0)  # compared in one go
MAX_HEIGHT_M = 200.0
AIRLINER_M = 10_700.0  # until aircraft were heard
LOW_M = 1000.0  # above the ground at the antenna: gliders, helicopters, approaches
GROUND_SEEN_M = 2.0  # a car or a hand-held
STEP = coverage.STEP_DEG

RINGS_KM = (0, 50, 100, 150, 200, 300)  # by distance, the last one without an end
# As good as never and as good as always: what is heard around the terrain, or missed
# by chance, is not moved by a small step of such a chance.
SURE = 0.01
FEW_MIN = 20  # minutes a direction or ring needs before its share is said
AROUND_KM = 50.0  # further away other aircraft fly than the ones watched from here
ROUGH_POINTS = 10  # the sum and what was measured differ by more: only a rough number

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
    if pct >= 200:
        return f"{1 + pct / 100:.0f} times as much"
    return f"{abs(pct):.0f} % {'more' if round(pct) >= 0 else 'less'}"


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


# ---------------------------------------------------------------- how often heard


class Heard:
    """How many of the aircraft that fly here another height or place would hear.

    The watched minutes (reachmiss.py) say where aircraft were, and how many of them
    this antenna heard. Seen from another place each of them has another way over the
    terrain. The loss of that way and the limits of this antenna give the chance to
    hear it there, and the same sum gives the chance where the antenna stands. The
    minutes really heard move by the difference of the two. So the present place
    gives what was measured, and an error of the model that is the same on both
    sides cancels out.

    `same`: with the weak sides of this antenna, as if walls and mast moved along.
    `free`: with its good directions all round; not for an antenna that is meant to
    hear one way only (`beam`)."""

    def __init__(self, cells: dict[tuple, list], place: Place, device: str, beam: bool = False):
        limits = reachmiss.Limits(cells, place)
        self.ends = reachmiss.flown(cells)
        self.rows = [(v[LAT], v[LON], v[ALT], v[N], v[LEVELS]) for v in cells.values()]
        self.at = [(ring_of(v[KM]), k[2] * 5 // STEP) for k, v in cells.items()]
        self.there = sum(v[N] for v in cells.values())
        self.now_pct = 100 * sum(v[LEVELS] for v in cells.values()) / self.there
        sight, agl = place.sight(device)
        self.here = place.home, place.ground_m + agl, sight
        self.views = {"same": limits} | ({} if beam else {"free": limits.free()})
        self.was = self._chances(*self.here)["same"]
        self.check_pct = 100 * self._mean(self.was)

    def _mean(self, chances: list[float]) -> float:
        return sum(p * r[3] for p, r in zip(chances, self.rows, strict=True)) / self.there

    def _chances(self, home: tuple[float, float], base_m: float,
                 sight: Sight) -> dict[str, list[float]]:  # fmt: skip
        """The chance to hear each aircraft from an antenna at `home`, base_m above the sea."""
        out: dict[str, list[float]] = {name: [] for name in self.views}
        for lat, lon, alt, *_ in self.rows:
            km = coverage.distance_km(*home, lat, lon)
            az = coverage.bearing_deg(*home, lat, lon)
            deg = elevation(km, alt - base_m)
            lost = classify(sight, az, km, deg, FREQS["adsb"])[1]
            through = slant_km(km, alt - base_m)
            for name, limits in self.views.items():
                out[name].append(reachmiss.share(limits.at(az, deg) - lost, through))
        return out

    def _then(self, chances: list[float]) -> list[float]:
        """Minutes heard of every row, when the chance to hear it becomes that."""
        out = []
        for (*_, n, heard), was, will in zip(self.rows, self.was, chances, strict=True):
            if will >= was:
                out.append(heard + (n - heard) * (will - was) / (1 - was + SURE))
            else:
                out.append(heard * (will + SURE) / (was + SURE))
        return out

    def share(self, home: tuple[float, float], base_m: float, sight: Sight) -> dict:
        """Percent of the aircraft minutes heard from there, for each view."""
        got = self._chances(home, base_m, sight)
        return {f"{k}_pct": round(100 * sum(self._then(p)) / self.there, 1) for k, p in got.items()}

    def report(self, home: tuple[float, float], base_m: float, sight: Sight, high_m: float) -> dict:
        """The same with distances and directions, all seen from the antenna as it
        stands, and how far half of the airliners would be heard from there."""
        got = {k: self._then(p) for k, p in self._chances(home, base_m, sight).items()}
        ways = 360 // STEP
        rings = [self._part([a == i for a, _ in self.at], got) for i in range(len(RINGS_KM))]
        while rings[-1]["there"] == 0:
            rings.pop()
        out = {
            "minutes": self.there,
            "same_place": home == self.here[0],
            "now_pct": round(self.now_pct, 1),
            "check_pct": round(self.check_pct, 1),
            **{f"{k}_pct": round(100 * sum(v) / self.there, 1) for k, v in got.items()},
            "ring_km": RINGS_KM[: len(rings)],
            "rings": rings,
            "directions": [self._part([a == i for _, a in self.at], got) for i in range(ways)],
            "half_km": self.half(home, base_m, sight, high_m),
            "half_free_km": self.half(home, base_m, sight, high_m, "free"),
            "half_now_km": self.half(*self.here, high_m),
            "now_free_pct": self.share(*self.here).get("free_pct"),
        }
        there = "" if out["same_place"] else " at that place"
        return out | {"words": heard_words(out, f"{sight.agl:g} m{there}")}

    def _part(self, mine: list[bool], got: dict[str, list[float]]) -> dict:
        """There (minutes) and heard (%) of some of the rows."""
        there = sum(r[3] for r, m in zip(self.rows, mine, strict=True) if m)
        few = there < FEW_MIN

        def pct(heard: list[float]) -> int | None:
            some = sum(h for h, m in zip(heard, mine, strict=True) if m)
            return None if few else round(100 * some / there)

        return {"there": there, "now": pct([r[4] for r in self.rows])} | {
            k: pct(v) for k, v in got.items()
        }

    def half(self, home: tuple[float, float], base_m: float, sight: Sight, high_m: float,
             view: str = "same") -> list[float] | None:  # fmt: skip
        """How far half of the aircraft at high_m would be heard in every direction,
        as far out as aircraft were seen to fly at all."""
        if view not in self.views:
            return None
        body = reachmiss.body(self.views[view], 0.5, sight, base_m, [round(high_m)])
        out = []
        for i, km in enumerate(body["outer"][0]):
            way = (i + 0.5) * STEP
            while km > 1 and not self._flown(coverage.destination(*home, way, km)):
                km *= 0.96
            out.append(round(km, 1))
        return out

    def _flown(self, at: tuple[float, float]) -> bool:
        way = int(coverage.bearing_deg(*self.here[0], *at) // STEP) % len(self.ends)
        return coverage.distance_km(*self.here[0], *at) <= self.ends[way]


def ring_of(km: float) -> int:
    return bisect.bisect_right(RINGS_KM, km) - 1


def heard_words(h: dict, where: str) -> str:
    """How often aircraft would be heard from there, in one sentence."""
    now, same, free = round(h["now_pct"]), round(h["same_pct"]), h.get("free_pct")
    text = f"From {where}: {same} % of the aircraft minutes heard" + (
        f" instead of {now} %" if same != now else ", as many as now"
    )
    if free is not None and round(free) > same:
        text += f", and {round(free)} % if nothing stands beside the antenna there"
    if abs(h["check_pct"] - h["now_pct"]) > ROUGH_POINTS:
        text += " (a rough number: for the antenna as it stands the same sum is "
        text += f"{abs(h['check_pct'] - h['now_pct']):.0f} points off)"
    return text + "."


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
