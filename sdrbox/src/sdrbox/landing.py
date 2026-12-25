"""Where a weather balloon will come down.

A balloon drifts with the air, so its track on the way up is a measurement of
the wind at every height. On the way down it falls through the same layers.
This adds up the drift through them: from where it is when it falls, or from
the height where such balloons usually burst when it still climbs.

A parachute falls faster in thin air, with the square root of the density. The
speed near the ground is measured once the balloon falls, and assumed before.

The answer is a circle. Its radius comes from doing the same with an early and
a late burst and a slow and a fast parachute, and from how much the wind may
have changed since it was measured. The model is the one of CUSF's predictor
(https://github.com/jonsowman/cusf-standalone-predictor), with measured winds
in place of a forecast. Hills are not looked at: the ground is taken where the
balloon started, or at sea level.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from itertools import pairwise
from statistics import median

BURST_M, BURST_SPREAD_M = 30_000.0, 4_000.0
FALL_MS, FALL_SPREAD_MS = 5.0, 1.5  # at the ground, before it is measured
MEASURED_SPREAD = 0.1  # of a measured speed
WIND_ERROR_MS = 1.0  # mean of all layers, two hours after the measurement
LAYER_M = 500.0
PAIR_S = 20.0  # shortest time a wind is measured over
RECENT_S = 60.0  # the last climb or fall is measured over
MIN_RISE_M = 1_000.0  # of the track, before there is anything to say
LOW_M = 1_500.0  # a track that begins below this began at the launch
MAX_WIND_MS = 150.0
MAX_CLIMB_MS = 100.0
MAX_PATH = 40

Point = Sequence[float]  # time, lat, lon, height (m)


def density(alt: float) -> float:
    """Air density at a height, as a share of that at sea level (standard atmosphere)."""
    if alt < 11_000:
        return (1 - 2.25577e-5 * alt) ** 4.2559
    return 0.29708 * math.exp(-(alt - 11_000) / 6_341.6)


def _clean(points: Iterable[Point]) -> list[Point]:
    """Points in order, without those no balloon could have reached."""
    out: list[Point] = []
    for p in points:
        if p[3] is None or not all(math.isfinite(v) for v in p):
            continue
        if not out:
            out.append(p)
            continue
        dt = p[0] - out[-1][0]
        if dt <= 0:
            continue
        east, north = _metres(out[-1], p)
        if (
            math.hypot(east, north) / dt < MAX_WIND_MS
            and abs(p[3] - out[-1][3]) / dt < MAX_CLIMB_MS
        ):
            out.append(p)
    return out


def _metres(a: Point, b: Point) -> tuple[float, float]:
    """East and north from one point to the next."""
    turn = (b[2] - a[2] + 540) % 360 - 180
    return turn * 111_320 * math.cos(math.radians(a[1])), (b[1] - a[1]) * 111_132


def _winds(points: list[Point]) -> dict[int, tuple[float, float]]:
    """{layer: (east, north) m/s}, a mean of all that was measured in it."""
    sums: dict[int, list[float]] = {}
    last = points[0]
    for p in points[1:]:
        dt = p[0] - last[0]
        if dt < PAIR_S:
            continue
        east, north = _metres(last, p)
        layers = sorted((int(last[3] // LAYER_M), int(p[3] // LAYER_M)))
        if layers[1] - layers[0] <= 4:  # further apart: a gap in the reception
            for layer in range(layers[0], layers[1] + 1):
                s = sums.setdefault(layer, [0.0, 0.0, 0.0])
                s[0] += east
                s[1] += north
                s[2] += dt
        last = p
    return {layer: (e / t, n / t) for layer, (e, n, t) in sums.items()}


def _wind(winds: dict[int, tuple[float, float]], layer: int) -> tuple[float, float]:
    """The wind of a layer, or of the nearest one that was measured."""
    return winds.get(layer) or winds[min(winds, key=lambda k: abs(k - layer))]


def _drift(
    start: Point, top: float, ground: float, climb: float, fall: float, winds: dict
) -> list[tuple[float, float, float]]:
    """[(seconds, east m, north m)] from the last point to the ground."""
    t = east = north = 0.0
    out = [(t, east, north)]

    def layers(high: float, low: float) -> list[tuple[float, float]]:
        edges = [k * LAYER_M for k in range(int(low // LAYER_M) + 1, math.ceil(high / LAYER_M))]
        return list(pairwise([low, *edges, high]))

    legs = [(low, high, climb) for low, high in layers(top, start[3])] if top > start[3] else []
    for low, high in reversed(layers(max(top, start[3]), ground)):
        legs.append((low, high, fall / math.sqrt(density((low + high) / 2))))
    for low, high, speed in legs:
        dt = (high - low) / speed
        u, v = _wind(winds, int((low + high) / 2 // LAYER_M))
        t, east, north = t + dt, east + u * dt, north + v * dt
        out.append((t, east, north))
    return out


def predict(points: Iterable[Point]) -> dict | None:
    """The landing of a balloon with this track, or None when there is too little to go by."""
    track = _clean(points)
    if len(track) < 3 or max(p[3] for p in track) - min(p[3] for p in track) < MIN_RISE_M:
        return None
    last = track[-1]
    recent = [p for p in track if p[0] >= last[0] - RECENT_S]
    if len(recent) < 2:
        recent = track[-2:]
    vertical = (last[3] - recent[0][3]) / (last[0] - recent[0][0])
    ground = track[0][3] if track[0][3] < LOW_M else 0.0
    ground = min(ground, last[3])
    winds = _winds(track)
    if not winds or abs(vertical) < 0.7:
        return None  # it stands or floats
    if vertical > 0:
        phase = "climbing"
        tops = [max(BURST_M + d, last[3] + 500) for d in (0, -BURST_SPREAD_M, BURST_SPREAD_M)]
        falls = [FALL_MS, FALL_MS - FALL_SPREAD_MS, FALL_MS + FALL_SPREAD_MS]
    else:
        phase = "falling"
        tops = [last[3]]
        speeds = [
            (a[3] - b[3]) / (b[0] - a[0]) * math.sqrt(density((a[3] + b[3]) / 2))
            for a, b in pairwise(recent)
        ]
        fall = max(1.0, median(speeds))
        falls = [fall, fall * (1 - MEASURED_SPREAD), fall * (1 + MEASURED_SPREAD)]
    climb = max(vertical, 1.0)
    drifts = [_drift(last, top, ground, climb, fall, winds) for top in tops for fall in falls]
    way = drifts[0]
    seconds, east, north = way[-1]
    spread = max(math.hypot(d[-1][1] - east, d[-1][2] - north) for d in drifts)
    radius = math.hypot(spread, WIND_ERROR_MS * seconds) + 200

    def place(east: float, north: float) -> list[float]:
        lat = last[1] + north / 111_132
        lon = last[2] + east / (111_320 * max(0.05, math.cos(math.radians(last[1]))))
        return [round(lat, 4), round((lon + 540) % 360 - 180, 4)]

    step = max(1, math.ceil(len(way) / (MAX_PATH - 1)))
    path = [place(e, n) for _, e, n in way[:-1:step]]
    lat, lon = place(east, north)
    return {
        "lat": lat,
        "lon": lon,
        "radius_km": round(radius / 1000, 1),
        "time": round(last[0] + seconds),
        "phase": phase,
        "path": [*path, [lat, lon]],
        **({"burst_m": round(tops[0])} if phase == "climbing" else {}),
    }
