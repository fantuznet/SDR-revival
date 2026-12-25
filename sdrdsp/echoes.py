"""Signals that took a longer way to one of several receivers.

A level cannot tell whether an aircraft behind a mountain was heard by
reflection, by bending or because it is strong. The arrival time can: a
reflected signal comes later than the straight line allows, and never earlier.

Receivers have no common clock, so one alone sees nothing. With two, the other
aircraft in the air at the same moment show how the two clocks stand to each
other. An aircraft that several messages in a row disagree with that by more
than the timing noise, and by more than a wrong position report could cause,
reached one receiver by a longer way: the later one.

    sdrdsp adsb-sync record nodes.toml frames.jsonl --seconds 600
    sdrdsp adsb-sync echoes nodes.toml frames.jsonl --markdown

What stays open: when both receivers got an echo, only the difference shows, so
the extra way is a lower limit. And a time says how much longer the way was,
not where it went. `sdrdsp prop reflectors` lists slopes with their extra delay.
"""

from __future__ import annotations

import datetime
import math
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from . import geo, tdoa
from .mlat import Heard, Sighting, sightings

C = geo.C
WINDOW_S = 15.0  # other aircraft this near in time show how the clocks stand
STEP_S = 5.0  # looked at again this often
OTHERS, MESSAGES = 2, 10  # so many other aircraft and messages must be there
SIGMAS = 3.0  # of the timing noise, for each message
TICK_M = 60.0  # and at least 2.5 ticks of the 12 MHz counter
# What aircraft report is not exactly where they are: up to half a second old,
# and a pressure altitude instead of a height.
POSITION_M, ALTITUDE_M = 100.0, 500.0
RUN_GAP_S, RUN_MESSAGES, RUN_S, RUN_SHARE = 10.0, 5, 3.0, 0.7


@dataclass
class Echo:
    node: str  # who heard it by the longer way
    address: str
    start: float  # host clock of the first message (s)
    seconds: float
    messages: int
    extra_m: float  # longer than the straight line by this much, or more
    limit_m: float  # what noise and position errors could explain
    lat: float
    lon: float
    alt_m: float
    distance_km: float
    bearing_deg: float

    def to_dict(self) -> dict:
        out = {k: v for k, v in self.__dict__.items() if k != "start"}
        when = datetime.datetime.fromtimestamp(self.start, datetime.UTC)
        out["start"] = when.isoformat(timespec="seconds")
        # A detour over a point d away from the antenna adds 2 d at most.
        out["reflector_min_km"] = round(self.extra_m / 2000, 2)
        return out


@dataclass
class Found:
    reference: str
    echoes: list[Echo] = field(default_factory=list)
    compared: int = 0  # messages with enough other aircraft beside them
    noise_ns: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "event": "adsb_echoes",
            "reference": self.reference,
            "compared": self.compared,
            "noise_ns": {n: round(v, 1) for n, v in self.noise_ns.items()},
            "echoes": [e.to_dict() for e in self.echoes],
        }

    def markdown(self) -> str:
        noise = ", ".join(f"{n} {v:.0f} ns" for n, v in self.noise_ns.items())
        lines = [f"### Longer ways ({self.compared} messages compared; timing noise {noise})", ""]
        if not self.echoes:
            lines.append("No longer way: every signal fits the straight line within the limits.")
            return "\n".join(lines) + "\n"
        lines += [
            "| Late at | Aircraft | From (UTC) | Lasted | Extra way | Limit | Aircraft was |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for e in self.echoes:
            lines.append(
                f"| {e.node} | {e.address} | {e.to_dict()['start'][11:19]} | {e.seconds:.0f} s, "
                f"{e.messages} messages | {e.extra_m:.0f} m | {e.limit_m:.0f} m | "
                f"{e.distance_km:.0f} km at {e.bearing_deg:.0f}°, {e.alt_m:.0f} m high |"
            )
        lines += [
            "",
            "The extra way is a lower limit, and the reflector is at least half of it away from",
            "the antenna. `sdrdsp prop reflectors` lists slopes with their extra delay.",
        ]
        return "\n".join(lines) + "\n"


def position_limit_m(aircraft: np.ndarray, a: np.ndarray, b: np.ndarray) -> float:
    """How much a wrong position report can change the path difference between a and b."""
    ua, ub = aircraft - a, aircraft - b
    du = ua / np.linalg.norm(ua) - ub / np.linalg.norm(ub)
    return float(POSITION_M * np.hypot(du[0], du[1]) + ALTITUDE_M * abs(du[2]))


def _line(x: np.ndarray, y: np.ndarray) -> tuple[float, float, float]:
    """(value at 0, slope, sigma) of a line that a minority of late points does not move."""
    order = np.argsort(x)
    first, last = np.array_split(order, 2)
    dx = float(np.median(x[last]) - np.median(x[first]))
    b = float(np.median(y[last]) - np.median(y[first])) / dx if dx > 0 else 0.0
    a = float(np.median(y - b * x))
    sigma = 0.0
    for _ in range(6):
        res = y - a - b * x
        mid = float(np.median(res))
        sigma = max(1.4826 * float(np.median(np.abs(res - mid))), 1e-9)
        keep = np.abs(res - mid) <= SIGMAS * sigma
        if np.ptp(x[keep]) <= 0:
            break
        b, a = (float(v) for v in np.polyfit(x[keep], y[keep], 1))
    return a, b, sigma


def _late(
    sights: list[Sighting], reference: str, node: str, nodes: dict[str, np.ndarray]
) -> dict[int, tuple[float, float]]:
    """Sighting index: (seconds later at `node` than at `reference`, noise), measured
    against the other aircraft of the same moment."""
    both = [i for i, s in enumerate(sights) if reference in s.times and node in s.times]
    if not both:
        return {}
    pos = np.array([sights[i].position for i in both])
    t = np.array([[sights[i].times[n] for n in (reference, node)] for i in both])
    way = np.stack([np.linalg.norm(pos - nodes[n], axis=1) / C for n in (reference, node)], 1)
    sent = t - way  # when it was sent, by each receiver's clock
    x, y = sent[:, 0], sent[:, 1] - sent[:, 0]
    who = np.array([sights[i].address for i in both])
    out: dict[int, tuple[float, float]] = {}
    for address in np.unique(who):
        mine = np.flatnonzero(who == address)
        others = np.flatnonzero(who != address)
        step = np.round(x[mine] / STEP_S) * STEP_S
        for now in np.unique(step):
            near = others[np.abs(x[others] - now) <= WINDOW_S]
            if len(near) < MESSAGES or len(np.unique(who[near])) < OTHERS:
                continue
            base = float(np.median(y[near]))  # keeps the numbers of the fit small
            a, b, sigma = _line(x[near] - now, y[near] - base)
            for k in mine[step == now]:
                out[both[k]] = (float(y[k] - base - a - b * (x[k] - now)), sigma)
    return out


def _runs(
    late: list[tuple[int, float, float]], sights: list[Sighting]
) -> list[list[tuple[int, float, float]]]:
    """Messages of one aircraft that are late one after the other: (index, extra, limit)."""
    runs: list[list[tuple[int, float, float]]] = []
    seen = 0  # messages since the run began, late or not
    counts: list[int] = []
    for item in late:
        i, extra, limit = item
        seen += 1
        if extra <= limit:
            continue
        if runs and sights[i].host - sights[runs[-1][-1][0]].host <= RUN_GAP_S:
            runs[-1].append(item)
        else:
            runs.append([item])
            counts.append(0)
            seen = 1
        counts[-1] = seen
    return [
        r
        for r, n in zip(runs, counts, strict=True)
        if len(r) >= max(RUN_MESSAGES, RUN_SHARE * n)
        and sights[r[-1][0]].host - sights[r[0][0]].host >= RUN_S
    ]


def find(heard: list[Heard], setup: tdoa.Setup, reference: str | None = None) -> Found:
    frame = setup.frame()
    nodes = {n.name: frame.enu(n.lat, n.lon, n.alt) for n in setup.nodes}
    reference = reference or setup.nodes[0].name
    if reference not in nodes:
        raise ValueError(f"no node named {reference!r}")
    sights = sightings(heard, frame)
    if not sights:
        raise ValueError("no position frame was heard by two nodes or more")
    pairs = {n: _late(sights, reference, n, nodes) for n in nodes if n != reference}
    found = Found(reference, compared=len(set().union(*pairs.values())))
    if not found.compared:
        raise ValueError(
            "nothing to compare with: it needs at least two other aircraft, heard by both "
            "receivers at the same time"
        )
    noise = {n: [sigma for _, sigma in got.values()] for n, got in pairs.items()}
    found.noise_ns = {n: float(np.median(v)) * 1e9 for n, v in noise.items() if v}

    late: dict[tuple[str, str], list[tuple[int, float, float]]] = defaultdict(list)
    for i, s in enumerate(sights):
        times = {n: got[i] for n, got in pairs.items() if i in got}
        if not times:
            continue
        times[reference] = (0.0, 0.0)
        # No way is shorter than the straight one: the earliest came by that.
        first = min(times, key=lambda n: times[n][0])
        for n, (t, sigma) in times.items():
            if n == first:
                late[n, s.address].append((i, 0.0, math.inf))
                continue
            own = SIGMAS * math.hypot(sigma, times[first][1]) * C
            limit = max(own, TICK_M) + position_limit_m(s.position, nodes[n], nodes[first])
            late[n, s.address].append((i, (t - times[first][0]) * C, limit))
    for (node, address), items in late.items():
        for run in _runs(items, sights):
            found.echoes.append(_echo(node, address, run, sights, nodes, frame))
    found.echoes.sort(key=lambda e: e.start)
    return found


def _echo(node, address, run, sights, nodes, frame) -> Echo:
    ids = [i for i, _, _ in run]
    middle = sights[ids[len(ids) // 2]].position
    lat, lon, alt = frame.geodetic(middle)
    east, north, up = middle - nodes[node]
    start, end = sights[ids[0]].host, sights[ids[-1]].host
    return Echo(
        node=node,
        address=address,
        start=start,
        seconds=round(end - start, 1),
        messages=len(run),
        extra_m=round(float(np.median([e for _, e, _ in run])), 1),
        limit_m=round(float(np.median([x for _, _, x in run])), 1),
        lat=round(lat, 5),
        lon=round(lon, 5),
        alt_m=round(alt),
        distance_km=round(math.hypot(east, north, up) / 1000, 1),
        bearing_deg=round(math.degrees(math.atan2(east, north)) % 360, 1),
    )
