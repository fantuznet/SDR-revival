"""What an antenna can see over the terrain, and what happens beyond that.

sight_lines() turns the terrain around an antenna into one table: for every
azimuth, how the skyline rises with distance. With it, telling whether an
aircraft, a ship or a car is in direct line of sight costs one lookup, so
sdrbox can classify every decode it has ever stored (sdrbox/reception.py)
without a terrain profile per message.

path_report() is the slow, thorough answer for one received point: the real
terrain profile, the direct ray and its Fresnel zone, the loss of bending
over the ridges, troposcatter, and the mountain faces that both ends see and
that can reflect the signal. It says which of them loses least.

cover() turns the same table round: how high above each place something has to
be to be in direct sight. 0 is the ground the antenna sees.

spots() looks for hills nearby with a wider view: a rough look round from the
highest point of every patch of land, then the full sweep for the best ones.

Geometry as in terrain.py: the Earth's curve is folded into the heights with
an effective radius k x 6371 km, so a radio ray is a straight line.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence

import numpy as np

from . import loss
from .terrain import R_EARTH, C, bearing_deg, clearance, destination, distance_m, gc_points
from .terrain import Profile as _Profile

K = 4 / 3
RADIUS_M = 50_000.0
STEP_M = 90.0
FAR_STEP_M = 250.0  # past RADIUS_M, where the terrain is read in 90 m cells
AZIMUTHS = 360
RISE_DEG = 0.02  # a skyline step smaller than this is not worth a table row
RISE_SHARE = 0.05  # ... nor one under this share of the angle itself
MAX_HEIGHTS = 500  # places per request
MAX_PATH_M = 800_000.0
PATH_SAMPLES = 4000
DRAWN_SAMPLES = 320
GROUND_AGL = 2.0  # antenna of a car or a hand-held, when the height is unknown
REFLECTOR_RADIUS_M = 15_000.0
REFLECTORS_DRAWN = 5
NEAR_M = 60_000.0  # beyond this only faces near the receiver are searched
SPOT_PATCHES = 25  # per side of the square searched
SPOT_INSIDE = 9  # heights per side of a patch, to find its top
SPOT_AZIMUTHS = 72
SPOT_STEPS = 160  # of growing length, on each of them
MAX_SPOTS_M = 20_000.0


class Rays:
    """Terrain heights along every azimuth around a place, read once for any
    number of antenna heights: every `step` to `radius`, then coarser to `far`."""

    def __init__(self, dem, lat: float, lon: float, radius: float = RADIUS_M, step: float = STEP_M,
                 azimuths: int = AZIMUTHS, far: float = 0.0, far_step: float = FAR_STEP_M):  # fmt: skip
        if not 2 <= azimuths <= 3600 or step <= 0 or radius < step:
            raise ValueError("invalid sight line grid")
        self.radius, self.step, self.azimuths = radius, step, azimuths
        near = np.arange(step, radius + step / 2, step)
        self.dist = np.concatenate([near, np.arange(near[-1] + far_step, far + 1, far_step)])
        self.base = float(np.asarray(dem.height(lat, lon)).reshape(-1)[0])
        self.heights = np.empty((azimuths, len(self.dist)), np.float32)
        for i in range(azimuths):
            la, lo = destination(lat, lon, i * 360 / azimuths, self.dist)
            self.heights[i] = np.asarray(dem.height(la, lo), float)


class Sweep:
    """The terrain once around an antenna: for every azimuth the highest angle
    seen up to each distance. sight_lines() and cover() read it."""

    def __init__(self, dem, site, radius: float = RADIUS_M, step: float = STEP_M,
                 azimuths: int = AZIMUTHS, k: float = K, rays: Rays | None = None):  # fmt: skip
        rays = rays or Rays(dem, site[0], site[1], radius, step, azimuths)
        self.site, self.radius, self.kr = site, rays.radius, k * R_EARTH
        kr = self.kr
        self.h0 = h0 = rays.base + site[2]
        dist = rays.dist
        radius = max(rays.radius, float(dist[-1]))
        # The sea-level sphere past the terrain: its highest angle is at the
        # optical horizon, so nothing further out can matter.
        sea = np.arange(
            radius + 1000, max(radius + 1000, math.sqrt(2 * kr * max(h0, 0))) + 1000, 1000
        )
        sea_angle = np.degrees(np.arctan2(-h0 - sea**2 / (2 * kr), sea))
        self.dist = np.concatenate([dist, sea])
        self.top = np.empty((rays.azimuths, len(self.dist)))
        for i, heights in enumerate(rays.heights):
            ground = heights - dist**2 / (2 * kr)
            angle = np.concatenate([np.degrees(np.arctan2(ground - h0, dist)), sea_angle])
            self.top[i] = np.maximum.accumulate(angle)


def sight_lines(
    dem, site, radius: float = RADIUS_M, step: float = STEP_M, azimuths: int = AZIMUTHS,
    k: float = K, rise: float = RISE_DEG, sweep: Sweep | None = None,
) -> list[list[list[float]]]:  # fmt: skip
    """For each azimuth [[distance km, elevation deg], ...]: the highest
    terrain angle seen up to that distance, one row per rise.

    A target at elevation e and distance d is in direct sight when e is above
    the last row with a distance under d; that row also says where the edge
    is. Past the terrain that was read the Earth is a sphere at sea level.
    site: (lat, lon, antenna height above ground in m)."""
    sweep = sweep or Sweep(dem, site, radius, step, azimuths, k)
    out = []
    for top in sweep.top:
        rises = np.flatnonzero(np.diff(top, prepend=-90.0) > 0)
        rows: list[list[float]] = []
        for j in rises:
            small = max(rise, RISE_SHARE * abs(top[j]))
            if rows and top[j] - rows[-1][1] < small and j != rises[-1]:
                continue
            rows.append([round(float(sweep.dist[j]) / 1000, 3), round(float(top[j]), 3)])
        out.append(rows)
    return out


def cover(dem, sweep: Sweep, cells: int) -> list[int | None]:
    """What the antenna sees of the land: for every cell of relief()'s grid the
    height above the ground from which something there is in direct sight.

    0: the ground itself is seen. None: no terrain is known there, or the cell
    is outside the circle of the sweep."""
    from .terrain import grid_around

    lat0, lon0 = sweep.site[:2]
    LA, LO = grid_around(lat0, lon0, sweep.radius, cells)
    try:
        ground = np.asarray(dem.height(LA, LO, missing=np.nan), float).reshape(LA.shape)
    except TypeError:  # a synthetic landscape has no gaps
        ground = np.asarray(dem.height(LA, LO), float).reshape(LA.shape)
    d = np.maximum(distance_m(lat0, lon0, LA, LO), 1.0)
    n = len(sweep.top)
    p1, p2, dl = math.radians(lat0), np.radians(LA), np.radians(LO - lon0)
    bearing = np.degrees(np.arctan2(
        np.sin(dl) * np.cos(p2),
        math.cos(p1) * np.sin(p2) - math.sin(p1) * np.cos(p2) * np.cos(dl),
    ))  # fmt: skip
    az = np.rint(bearing * n / 360).astype(int) % n
    # The terrain before the cell: its own ground must not hide it.
    before = np.searchsorted(sweep.dist, d, side="right") - 2
    angle = np.where(before < 0, -90.0, sweep.top[az, np.maximum(before, 0)])
    line = sweep.h0 + d * np.tan(np.radians(angle)) + d**2 / (2 * sweep.kr)
    need = np.maximum(0.0, np.where(before < 0, 0.0, line - ground))
    need[(d > sweep.radius) | ~np.isfinite(ground)] = np.nan
    return [round(v) if math.isfinite(v) else None for v in need.ravel().tolist()]


def spots(dem, lat: float, lon: float, within: float, agl: float, alt_m: float,
          count: int = 8, k: float = K) -> list[dict]:  # fmt: skip
    """The places within `within` metres that see an aircraft at alt_m (above
    the sea) over the largest area, best first: [{"lat", "lon", "sweep"}, ...].

    Rough: one place per patch of land (its highest point), 72 directions,
    steps that grow with the distance. The sweep of each is exact."""
    from .terrain import grid_around

    if not 500 <= within <= MAX_SPOTS_M or not 1 <= count <= 20:
        raise ValueError(f"search within 0.5 to {MAX_SPOTS_M / 1000:.0f} km")
    side, sub = SPOT_PATCHES, SPOT_INSIDE
    LA, LO = grid_around(lat, lon, within, side * sub)
    ground = np.asarray(dem.height(LA, LO), float).reshape(LA.shape)
    ground = np.where(distance_m(lat, lon, LA, LO) <= within, ground, -np.inf)
    patch = lambda a: a.reshape(side, sub, side, sub).swapaxes(1, 2).reshape(side * side, -1)  # noqa: E731
    top = patch(ground).argmax(axis=1)
    pick = lambda a: patch(a)[np.arange(side * side), top]  # noqa: E731
    la, lo, h0 = pick(LA), pick(LO), pick(ground) + agl
    inside = np.isfinite(h0)
    la, lo, h0 = la[inside], lo[inside], h0[inside]

    kr = k * R_EARTH
    dist = np.geomspace(STEP_M, RADIUS_M, SPOT_STEPS)
    az = np.arange(SPOT_AZIMUTHS) * 360 / SPOT_AZIMUTHS
    area = np.empty(len(la))
    for i in range(0, len(la), 32):  # keeps the arrays at some megabytes
        s = slice(i, i + 32)
        y, x = destination(la[s, None, None], lo[s, None, None], az[None, :, None], dist)
        rise = np.asarray(dem.height(y.reshape(-1), x.reshape(-1)), float).reshape(y.shape)
        slope = ((rise - h0[s, None, None]) / dist - dist / (2 * kr)).max(axis=2)
        # Past the terrain the sea: its highest angle is at the optical horizon.
        far = np.maximum(np.sqrt(2 * kr * np.maximum(h0[s], 0)), RADIUS_M)
        slope = np.maximum(slope, (-h0[s] / far - far / (2 * kr))[:, None])
        root = slope**2 + 2 * (alt_m - h0[s, None]) / kr  # below 0: never in sight
        reach = np.maximum(kr * (np.sqrt(np.maximum(root, 0)) - slope), 0)
        area[s] = (np.where(root > 0, reach, 0) ** 2).sum(axis=1)
    out: list[dict] = []
    for j in np.argsort(-area):  # neighbours on one hilltop count once
        place = float(la[j]), float(lo[j])
        if all(distance_m(*place, s["lat"], s["lon"]) >= max(250, within / 6) for s in out):
            out.append({"lat": place[0], "lon": place[1], "sweep": Sweep(dem, (*place, agl), k=k)})
            if len(out) == count:
                break
    return out


def relief(dem, lat: float, lon: float, radius: float, cells: int) -> dict:
    """Terrain heights on a cells x cells grid (row 0 north), None where unknown."""
    from .terrain import grid_around

    LA, LO = grid_around(lat, lon, radius, cells)
    try:
        h = np.asarray(dem.height(LA, LO, missing=np.nan), float)
    except TypeError:  # a synthetic landscape has no gaps
        h = np.asarray(dem.height(LA, LO), float)
    h = h.reshape(LA.shape)
    return {
        "cells": cells,
        "radius_km": radius / 1000,
        "heights": [None if not math.isfinite(v) else round(v) for v in h.ravel().tolist()],
    }


def heights(dem, points: list[tuple[float, float]]) -> list[float | None]:
    """Ground height at each place, None where no terrain tile covers it."""
    if not points:
        return []
    if len(points) > MAX_HEIGHTS:
        raise ValueError(f"at most {MAX_HEIGHTS} places per request")
    la, lo = np.array(points, float).T
    try:
        h = dem.height(la, lo, missing=np.nan)
    except TypeError:
        h = dem.height(la, lo)
    return [round(float(v), 1) if math.isfinite(v) else None for v in np.asarray(h).reshape(-1)]


def _drawn(p: _Profile, most: int = DRAWN_SAMPLES) -> tuple[list[float], list[float]]:
    """The profile thinned for a picture; every bin keeps its highest point,
    so a ridge that blocks the ray is still there."""
    n = len(p.d)
    if n <= most:
        keep = np.arange(n)
    else:
        edges = np.linspace(0, n, most + 1).astype(int)
        keep = np.array([a + int(np.argmax(p.ground[a:b])) for a, b in itertools.pairwise(edges)])
        keep = np.unique(np.concatenate([[0], keep, [n - 1]]))
    return (
        [round(float(v) / 1000, 3) for v in p.d[keep]],
        [round(float(v), 1) for v in p.ground[keep]],
    )


def path_report(
    dem, site, target, alt: float | None, freq: float, k: float = K, reflect: bool = True,
    agl: float = GROUND_AGL, bands: Sequence[float] = (),
) -> dict:  # fmt: skip
    """How the signal of one received point can have arrived.

    site: (lat, lon, antenna metres above ground); target: (lat, lon); alt:
    its height above sea level, None for something on the ground, with an
    antenna `agl` metres up. bands: frequencies to work out the way along the
    ground and through the troposphere for."""
    if not 1e6 <= freq <= 1e11:
        raise ValueError("frequency out of range")
    length = float(distance_m(site[0], site[1], target[0], target[1]))
    if not 20.0 <= length <= MAX_PATH_M:
        raise ValueError(f"the path must be 20 m to {MAX_PATH_M / 1000:.0f} km long")
    n = int(np.clip(length / 30.0, 50, PATH_SAMPLES)) + 1
    lat, lon = gc_points(site, target, n)
    ground = np.asarray(dem.height(lat, lon), float).reshape(-1)
    ha = float(ground[0]) + site[2]
    hb = float(ground[-1]) + agl if alt is None else max(float(alt), float(ground[-1]) + 0.5)
    p = _Profile(np.linspace(0, length, n), ground, lat, lon, ha, hb)
    res = loss.path_loss(p, freq, k)
    clear = clearance(p, freq, k)
    free = res.free_space_db
    d_km, g = _drawn(p)
    # What each way of getting here costs on top of free space.
    ways = [
        {"way": "direct" if res.line_of_sight else "bent over the terrain",
         "extra_db": round(res.diffraction_db, 1)},
        {"way": "scattered in the troposphere", "extra_db": round(res.troposcatter_db - free, 1)},
    ]  # fmt: skip
    faces: list[dict] = []
    if reflect:
        near = length <= NEAR_M
        found = loss.reflectors(
            dem, site, (target[0], target[1], hb - float(ground[-1])), freq,
            radius=min(REFLECTOR_RADIUS_M, length / 2 + 5000) if near else REFLECTOR_RADIUS_M,
            top=60, centre=None if near else (site[0], site[1]),
        )  # fmt: skip
        if found:
            total = 10 * math.log10(sum(10 ** (r.relative_db / 10) for r in found))
            ways.append({"way": "reflected off the terrain", "extra_db": round(-total, 1)})
        for r in found[:REFLECTORS_DRAWN]:
            faces.append(
                {
                    "lat": round(r.lat, 5),
                    "lon": round(r.lon, 5),
                    "height_m": round(r.height_m),
                    "km": round(float(distance_m(site[0], site[1], r.lat, r.lon)) / 1000, 2),
                    "azimuth": round(bearing_deg(site[0], site[1], r.lat, r.lon), 1),
                    "longer_km": round(r.excess_delay_us * 1e-6 * C / 1000, 2),
                    "extra_db": round(-r.relative_db, 1),
                }
            )
    ways.sort(key=lambda w: w["extra_db"])
    rise = (hb - ha) / length - length / (2 * k * R_EARTH)
    return {
        "km": round(length / 1000, 2),
        "azimuth": round(bearing_deg(site[0], site[1], target[0], target[1]), 1),
        "elevation": round(math.degrees(math.atan(rise)), 3),
        "antenna_m": round(ha, 1),
        "target_m": round(hb, 1),
        "freq": freq,
        "k": round(k, 3),
        "line_of_sight": res.line_of_sight,
        "clearance_m": round(clear.worst_m, 1),
        "worst_km": round(clear.worst_at_m / 1000, 2),
        "fresnel": round(clear.fresnel_ratio, 2),
        "free_space_db": round(free, 1),
        "edges": [{"km": round(e.at_m / 1000, 2), "db": round(e.loss_db, 1)} for e in res.edges],
        "ways": ways,
        "bands": [
            {key: v if key == "freq" else round(v, 1) for key, v in row.items()}
            for row in loss.ground_path(p, bands, k)
        ],
        "faces": faces,
        "profile": {"km": d_km, "ground_m": g},
    }
