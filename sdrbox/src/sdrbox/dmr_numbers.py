"""Which frequency is behind a DMR channel number.

A Tier III control channel names channels by number: "go to 206". The frequency
behind the number is in a table that is programmed into the radios. Some sites
also send it, many never do. `places` puts the numbers of each network to
frequencies, from the surest source to the least sure one:

    plan        the site sends the frequency, on its own or with a grant
    given       your own list: `netwatch: {plans: ...}` in the stations file
    neighbour   another site announces this one with the number of its control
                channel, and that control channel is heard
    own         the site announces the number of its own control channel
    timing      calls on a carrier begin when that number has just been handed out
    rule        at least three numbers lie on one grid, so the others do too

`Timing` collects what the fifth one needs. When a control channel sends radios
to a channel, a call starts there within a second. So for every carrier of a site
it counts how many calls began just after each number was handed out, against how
often that happens by chance. A number that is handed out all the time, or a
carrier that is always busy, says nothing and stays without a frequency.

It reads times and numbers only. Who is sent to a channel is never decoded.
"""

from __future__ import annotations

import bisect
import math
import re
import statistics
from collections.abc import Iterable, Mapping
from typing import Any

from .units import parse_hz

MODELS = ("tiny", "small", "large", "huge")
NUMBERS = range(1, 4095)
MAX_PLANS, MAX_NUMBERS = 50, 1000  # networks, numbers each, in the stations file
SAME_HZ = 4_500

# A call begins this long after its grant at most; two radios' clocks differ a little.
AFTER_S, SLACK_S = 1.0, 0.15
QUIET_S = 0.5  # a slot was free for this long before a call "begins"
AGAIN_S = 2.0  # the same number handed out again within this time: the same call
JOIN_S = 0.1  # blocks that follow each other this closely have no gap
EXPECTED = 0.7  # share of calls that a control channel, heard well, announces to us
MAX_SITE_NUMBERS = 200
MAX_SILENT = 64  # stretches one line may tell

MIN_CALLS = 5  # that began while the control channel was heard
MIN_EXPLAINED = 0.3  # of them, by this number: a call has several turns
MIN_FOLLOWED = 0.7  # of the times it was handed out, the carrier was in use then
SURE, AHEAD = 8.0, 5.0  # natural logarithms: 3,000 to 1 against chance, 150 to 1 before the next

STEPS_HZ = (6_250, 10_000, 12_500, 20_000, 25_000)
RULE_FROM = 3  # numbers that must lie on the grid,
RULE_SHARE = 0.75  # and of all that are known
RULE_HZ = 1_500
RULE_REACH_HZ = 15e6  # no guesses further than this from a known channel

Site = tuple[str, int, int]  # model, network, site
Net = tuple[str, int]


class NumbersError(ValueError):
    pass


def parse_net(text: Any) -> Net:
    """A network as the panel shows it, '31 (small)'."""
    m = re.fullmatch(r"\s*(\d{1,3})\s*\(\s*(\w+)\s*\)\s*", str(text))
    if not m or m[2] not in MODELS:
        raise NumbersError(
            f"bad network {str(text)[:40]!r}: write it as the panel does, 31 (small)"
        )
    return m[2], int(m[1])


def parse_plans(raw: Any) -> dict[Net, dict[int, int]]:
    """`plans:` of the stations file: {'31 (small)': {206: 438.2125M}}."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping) or len(raw) > MAX_PLANS:
        raise NumbersError(f"plans is a mapping of at most {MAX_PLANS} networks")
    out: dict[Net, dict[int, int]] = {}
    for name, channels in raw.items():
        net = parse_net(name)
        if not isinstance(channels, Mapping) or len(channels) > MAX_NUMBERS:
            raise NumbersError(f"plans: {name} needs channel numbers, e.g. {{206: 438.2125M}}")
        out[net] = {}
        for number, freq in channels.items():
            if isinstance(number, bool) or not isinstance(number, int) or number not in NUMBERS:
                raise NumbersError(f"plans: {name}: a channel number is 1 to 4094")
            try:
                hz = float(parse_hz(freq))
            except (TypeError, ValueError):
                raise NumbersError(f"plans: {name}: bad frequency for channel {number}") from None
            if not 30e6 <= hz <= 1e9:
                raise NumbersError(f"plans: {name}: channel {number} is not in 30 MHz to 1 GHz")
            out[net][number] = round(hz)
    return out


def site_of(code: Mapping[str, Any]) -> Site:
    return code["model"], code["net"], code["site"]


# -- calls that begin when a number is handed out ---------------------------------------


class Spans:
    """Stretches of time, joined where the gap is small."""

    def __init__(self, spans: Iterable[tuple[float, float]], join: float = 0.0):
        self.spans: list[tuple[float, float]] = []
        for a, b in sorted(spans):
            if self.spans and a - self.spans[-1][1] <= join:
                self.spans[-1] = (self.spans[-1][0], max(self.spans[-1][1], b))
            else:
                self.spans.append((a, b))
        self.starts = [a for a, _ in self.spans]

    def length(self) -> float:
        return sum(b - a for a, b in self.spans)

    def holds(self, a: float, b: float) -> bool:
        """Whether one stretch covers all of a to b."""
        k = bisect.bisect_right(self.starts, a) - 1
        return k >= 0 and self.spans[k][1] >= b

    def touches(self, a: float, b: float) -> bool:
        k = bisect.bisect_right(self.starts, b) - 1
        return k >= 0 and self.spans[k][1] >= a


class Timing:
    """Grants and calls of one period; `finish` turns them into counts per carrier."""

    def __init__(self) -> None:
        self.blocks: list[tuple] = []  # (station, start, end, low, high, {Hz: {slot: spans}})
        self.heard: dict[Site, list[tuple[float, float]]] = {}  # control channel read
        self.grants: dict[Site, dict[tuple[int, int], list[float]]] = {}

    def note(self, event: dict, result: dict, station: str, when: float) -> None:
        end = event.get("t")
        end = float(end) if isinstance(end, int | float) and abs(end - when) < 600 else when
        start = end - float(event.get("seconds", 2.5))
        # `sdrdsp netwatch` tells later when it listened and nothing happened.
        silent = [
            (end + float(a), end + float(b))
            for a, b in (event.get("watch") or {}).get("silent", ())[:MAX_SILENT]
        ]
        used: dict[int, dict] = {}
        for ch in result["channels"]:
            if not ch["system"]:
                continue
            site = site_of(ch["system"])
            if ch["control_channel"]:
                self.heard.setdefault(site, []).extend((*silent, (start, end)))
                numbers = self.grants.setdefault(site, {})
                for t, number, slot in ch.get("grant_times") or ():
                    key = int(number), int(slot)
                    if key in numbers or len(numbers) < MAX_SITE_NUMBERS:
                        numbers.setdefault(key, []).append(start + t)
            used[ch["frequency_hz"]] = {
                int(s["slot"]): [(start + a, start + b) for a, b in s.get("in_use") or ()]
                for s in ch["slots"]
                if s["slot"] in ("1", "2")
            }
        half = event["rate"] / 2 * 0.95
        low, high = event["freq"] - half, event["freq"] + half
        self.blocks += [(station, a, b, low, high, {}) for a, b in silent]
        self.blocks.append((station, start, end, low, high, used))

    def _carrier(self, hz: float) -> dict[str, tuple[Spans, dict[int, Spans]]]:
        """Per station: when it listened to a carrier, and when its slots were in use."""
        out: dict[str, tuple[list, dict[int, list]]] = {}
        for station, start, end, low, high, used in self.blocks:
            if low <= hz <= high:
                listened, use = out.setdefault(station, ([], {1: [], 2: []}))
                listened.append((start, end))
                near = min(used, key=lambda f: abs(f - hz), default=None)
                if near is not None and abs(near - hz) < SAME_HZ:
                    for slot, spans in used[near].items():
                        use[slot] += spans
        return {
            station: (Spans(listened, JOIN_S), {s: Spans(x, QUIET_S / 2) for s, x in use.items()})
            for station, (listened, use) in out.items()
        }

    def finish(self, rows: Iterable[dict]) -> None:
        """Give each carrier of a site its `matches`: {number: [explained, score, grants,
        followed]}, and the calls that began there as {0: [calls]}."""
        for row in rows:
            code = row["system"]
            grants = self.grants.get(site_of(code)) if code else None
            if grants:
                control = Spans(self.heard[site_of(code)], JOIN_S)
                if found := self._compare(self._carrier(row["frequency_hz"]), grants, control):
                    row["matches"] = found

    @staticmethod
    def _begins(carrier: dict, slot: int, control: Spans) -> list[float]:
        """When calls began, where the slot was free before and the control channel heard."""
        times: list[float] = []
        for listened, use in carrier.values():
            for a, _ in use[slot].spans:
                if listened.holds(a - QUIET_S, a) and control.holds(a - AFTER_S, a + SLACK_S):
                    times.append(a)
        times.sort()  # two radios hear the same call at nearly the same time
        return [t for k, t in enumerate(times) if not k or t - times[k - 1] > QUIET_S]

    def _compare(self, carrier: dict, grants: dict, control: Spans) -> dict[int, list]:
        begins = {slot: self._begins(carrier, slot, control) for slot in (1, 2)}
        total = sum(map(len, begins.values()))
        out: dict[int, list] = {0: [total]} if total else {}
        for (number, slot), times in grants.items():
            just_after = Spans((t - SLACK_S, t + AFTER_S) for t in times)
            chance = min(max(just_after.length() / max(control.length(), 1e-9), 0.01), 0.99)
            expected = max(EXPECTED, chance)
            hits = sum(just_after.touches(t, t) for t in begins[slot])
            misses = len(begins[slot]) - hits
            score = hits * math.log(expected / chance)
            score += misses * math.log((1 - expected) / (1 - chance))
            asked = followed = 0
            last = -math.inf
            for t in sorted(times):
                first, last = t - last > AGAIN_S, t
                looked = [use for on, use in carrier.values() if on.holds(t, t + AFTER_S)]
                if first and looked:
                    asked += 1
                    followed += any(use[slot].touches(t, t + AFTER_S) for use in looked)
            had = out.setdefault(number, [0, 0.0, 0, 0])
            out[number] = [a + b for a, b in zip(had, (hits, score, asked, followed), strict=True)]
        return out


def merge_matches(a: dict[int, list], b: dict[int, list]) -> dict[int, list]:
    out = dict(a)
    for number, counts in b.items():
        had = out.get(number)
        out[number] = [x + y for x, y in zip(had, counts, strict=True)] if had else counts
    return out


def by_timing(matches: dict[int, list]) -> tuple[int, int, int] | None:
    """(number, calls it explains, calls) if one number stands out for a carrier."""
    calls = matches.get(0, [0])[0]
    ranked = sorted(((m[1], n, m) for n, m in matches.items() if n), reverse=True)
    if calls < MIN_CALLS or not ranked:
        return None
    score, number, (explained, _, asked, followed) = ranked[0]
    ahead = score - max(ranked[1][0], 0.0) if len(ranked) > 1 else score
    if score < SURE or ahead < AHEAD or explained < MIN_EXPLAINED * calls:
        return None
    return (number, explained, calls) if followed >= MIN_FOLLOWED * asked else None


# -- all sources together ------------------------------------------------------------------


def _rule(known: dict[int, int]) -> dict | None:
    """The grid that at least RULE_FROM numbers lie on: {base_hz, step_hz, fits, of}."""
    best: tuple[int, int, float] | None = None
    points = sorted(known.items())
    for i, (n, hz) in enumerate(points):
        for step in STEPS_HZ:
            base = hz - n * step
            fits = [h - m * step for m, h in points[i:] if abs(h - m * step - base) < RULE_HZ]
            if best is None or len(fits) > best[0]:
                best = len(fits), step, statistics.median(fits)
    if best is None or best[0] < RULE_FROM or best[0] < RULE_SHARE * len(points):
        return None
    fits, step, base = best
    grid = round(base / 6250) * 6250
    base = grid if abs(base - grid) < RULE_HZ else round(base)
    return {"base_hz": base, "step_hz": step, "fits": fits, "of": len(points)}


class _Net:
    """What is known about the numbers of one network."""

    def __init__(self) -> None:
        self.places: dict[int, dict] = {}
        self.disputed: dict[int, list[int]] = {}
        self.rule: dict | None = None
        self.asked: set[int] = set()  # every number that somebody named

    def claim(self, by: str, claims: Iterable[tuple[int, int, dict]]) -> None:
        """Numbers and frequencies of one source. Surer ones came before."""
        said: dict[int, list[tuple[int, dict]]] = {}
        for number, hz, more in claims:
            said.setdefault(number, []).append((hz, more))
        for number, places in said.items():
            hz, more = places[0]
            if any(abs(other - hz) >= SAME_HZ for other, _ in places):
                self.disputed.setdefault(number, sorted({h for h, _ in places}))
                continue
            if had := self.places.get(number):
                if abs(had["frequency_hz"] - hz) >= SAME_HZ:
                    self.disputed.setdefault(number, sorted({had["frequency_hz"], hz}))
                elif by not in had["by"]:
                    had["by"].append(by)
                continue
            # A number stands for one carrier: one that has a number already is not this one.
            taken = by == "timing" and any(
                abs(p["frequency_hz"] - hz) < SAME_HZ for p in self.places.values()
            )
            if not taken:
                self.places[number] = {"frequency_hz": hz, "by": [by], **more}

    def extend(self) -> None:
        self.rule = _rule({n: p["frequency_hz"] for n, p in self.places.items()})
        if self.rule is None:
            return
        known = [p["frequency_hz"] for p in self.places.values()]
        for number in self.asked - self.places.keys():
            hz = self.rule["base_hz"] + number * self.rule["step_hz"]
            if number not in self.disputed and min(abs(hz - k) for k in known) < RULE_REACH_HZ:
                self.places[number] = {"frequency_hz": hz, "by": ["rule"]}

    def hz(self, number: int | None) -> int | None:
        place = self.places.get(number) if number else None
        return place["frequency_hz"] if place else None

    def view(self) -> dict:
        """For the panel: how many numbers have a frequency, and from where."""
        return {
            "named": len(self.asked | self.places.keys()),
            "placed": len(self.places),
            "rule": self.rule,
            "disputed": [{"channel": n, "hz": hz} for n, hz in sorted(self.disputed.items())],
        }


def places(
    rows: list[dict], given: Mapping[Net, Mapping[int, int]] | None = None
) -> dict[Net, _Net]:
    """The numbers of every Tier III network in the merged rows of dmr_heard."""
    rows = [r for r in rows if r["system"]]
    controls: dict[Site, list[dict]] = {}
    for r in rows:
        if r["control_channel"]:
            controls.setdefault(site_of(r["system"]), []).append(r)
    by_net: dict[Net, list[dict]] = {}
    for r in rows:
        by_net.setdefault(site_of(r["system"])[:2], []).append(r)
    out = {}
    for net, mine in by_net.items():
        found = out[net] = _Net()
        found.asked = {n for r in mine for n in (*r["granted"], *r["own"])}
        found.asked |= {
            x["channel"] for r in mine for x in r["neighbours"].values() if x["channel"]
        }
        # The newest word last, so that a changed plan wins.
        plan = {n: hz for r in sorted(mine, key=lambda r: r["last"]) for n, hz in r["plan"].items()}
        found.claim("plan", ((n, hz, {}) for n, hz in plan.items()))
        found.claim("given", ((n, hz, {}) for n, hz in (given or {}).get(net, {}).items()))
        near = []
        for r in mine:
            for site, x in r["neighbours"].items():
                heard = controls.get(site, [])
                if x["channel"] and len(heard) == 1:
                    near.append((x["channel"], heard[0]["frequency_hz"], {}))
        found.claim("neighbour", near)
        found.claim("own", _own(mine, controls))
        timed = [(r, t) for r in mine if (t := by_timing(r["matches"]))]
        found.claim(
            "timing",
            ((n, r["frequency_hz"], {"calls": [k, of]}) for r, (n, k, of) in timed),
        )
        found.extend()
    return out


def _own(rows: list[dict], controls: Mapping[Site, list[dict]]) -> Iterable[tuple[int, int, dict]]:
    """A site's own control channel, where only one number can be the one that is heard."""
    for r in rows:
        if not r["control_channel"] or len(controls[site_of(r["system"])]) != 1:
            continue
        active = [n for n, c in r["own"].items() if c["active"]]
        if len(active) == 1 and r["own"][active[0]]["colour_code"] in (0, r["colour_code"]):
            yield active[0], r["frequency_hz"], {}
