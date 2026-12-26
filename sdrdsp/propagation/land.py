"""The land around an antenna, and how a signal gets from every place on it.

around() is what the 3D reception map draws: the heights in rings that grow
with the distance (fine near the antenna, coarse at 200 km), and for a
station on the ground in every cell the ways its signal can take:

    direct      the line is clear, 60 % of the first Fresnel zone open
    bent        over up to three ridges (Deygout, ITU-R P.526)
    scattered   in the troposphere (ITU-R P.452)
    reflected   once, off a slope that both ends see

The Fresnel parameter of an edge grows with the square root of the frequency
and with nothing else, so the ridges on a path are the same for every band.
That is why the answer has no band in it: it holds v / sqrt(f) of each ridge,
the scatter angle, the ground clearance and the echo, and whoever draws it
works out the loss for a frequency with one line per cell (loss_db() here,
the same sum in sdrbox/static/landways.js).

A signal along the ground also loses to its own reflection from the ground in
front of the antennas: 40 log d instead of 20 log d (plane earth). It is
joined to the bending as Blomquist and Ladell found it in measurements: the
root of the sum of squares.

Rough where it has to be. A ridge counts with its highest point on the ray,
one ray per degree. The slopes that reflect are patches of land with one
direction each, looked at from about a hundred places. It says which way is
likely and which bands to try, not the level of a signal.
"""

from __future__ import annotations

import base64
import itertools
import math
from dataclasses import dataclass

import numpy as np

from . import loss
from .sight import STEP_M, K
from .terrain import R_EARTH, C, bearing_deg, destination, distance_m, grid_around

AZIMUTHS = 720  # of the heights
WAYS = 360  # of the ways, one ray per degree
RINGS = 256
RING_M = 8_000.0  # the rings are even up to about here, then grow
OVER = 3  # heights read per cell and direction, so no summit falls between
FINE_M = 50_000.0
FAR_STEP_M = 250.0
SKIP_M = 150.0  # the ground right at the other station does not hide it
NONE16 = -32768

FACE_REACH_M = 80_000.0  # further than this from the slope an echo is lost
FACE_RINGS_M = (500, 3_000, 8_000, 20_000, 45_000, 80_000)
FACES_PER_RING = 20
FACE_CELL_M = 400.0
FACE_PATCH = 5  # cells per side that act as one mirror
FACE_AZIMUTHS = 180
SIGMA0 = 0.05  # how rough land scatters, as in loss.reflectors()
ECHO_NONE = 255


def rings(radius: float, count: int = RINGS) -> np.ndarray:
    """Distances (m) of the rings: 0 first, `radius` last, growing outward."""
    grow = math.log1p(radius / RING_M) / (count - 1)
    return RING_M * np.expm1(grow * np.arange(count))


def heights(dem, lat: float, lon: float, dist: np.ndarray, azimuths: int = AZIMUTHS) -> np.ndarray:
    """Terrain height per (ring, azimuth), NaN where no tile is.

    Between the average of a cell and its highest point: the average alone
    would shave the summits off that hide things."""
    out = np.empty((len(dist), azimuths), np.float32)
    az = (np.arange(azimuths * OVER) - OVER // 2) * 360 / (azimuths * OVER)
    edge = np.concatenate([[0.0], (dist[1:] + dist[:-1]) / 2, dist[-1:]])
    for k in range(0, len(dist), 8):  # keeps the arrays at some megabytes
        part = range(k, min(k + 8, len(dist)))
        d = np.concatenate([np.linspace(edge[i], edge[i + 1], OVER + 2)[1:-1] for i in part])
        la, lo = destination(lat, lon, az[None, :], d[:, None])
        try:
            h = np.asarray(dem.height(la, lo, missing=np.nan), float)
        except TypeError:  # a synthetic landscape has no gaps
            h = np.asarray(dem.height(la, lo), float)
        cell = h.reshape(len(part), OVER, azimuths, OVER)
        out[part.start : part.stop] = (cell.mean(axis=(1, 3)) + cell.max(axis=(1, 3))) / 2
    out[0] = np.asarray(dem.height(lat, lon), float).reshape(-1)[0]  # one place, not a ring
    return out


@dataclass
class Ways:
    """Per (azimuth, ring): what the terrain does to a signal from there."""

    dist: np.ndarray
    v1: np.ndarray  # v / sqrt(f) of the main ridge, negative: the line is clear
    v2: np.ndarray  # of the ridge before it, seen from the antenna
    v3: np.ndarray  # and behind it
    theta: np.ndarray  # scatter angle, rad
    need: np.ndarray  # metres above the ground from where it is in direct sight
    low: np.ndarray  # product of both effective antenna heights, m2
    ground: np.ndarray


def _parameter(y, d, y0, d0, y1, d1) -> np.ndarray:
    """v / sqrt(f) of points between two ends, the Earth's curve in the heights."""
    a, b = d - d0, d1 - d
    with np.errstate(divide="ignore", invalid="ignore"):
        line = y0 + (y1 - y0) * a / (d1 - d0)
        v = (y - line) * np.sqrt(2 / C * (1 / a + 1 / b))
    return np.where((a > 0) & (b > 0), v, -np.inf)


def ways(dem, site, dist: np.ndarray, other: float, azimuths: int = WAYS, k: float = K) -> Ways:
    """The ridges between the antenna and a station `other` metres above the
    ground in every ring of every azimuth. site: (lat, lon, metres above ground)."""
    lat, lon, agl = site
    radius, kr = float(dist[-1]), k * R_EARTH
    fine = np.arange(STEP_M, min(FINE_M, radius) + 1, STEP_M)
    fine = np.concatenate([fine, np.arange(fine[-1] + FAR_STEP_M, radius + 1, FAR_STEP_M)])
    base = float(np.asarray(dem.height(lat, lon)).reshape(-1)[0])
    h0 = base + agl
    ground = np.empty((azimuths, len(fine)))
    own = np.empty((azimuths, len(dist)))
    for i in range(azimuths):
        la, lo = destination(lat, lon, i * 360 / azimuths, np.concatenate([fine, dist]))
        h = np.asarray(dem.height(la, lo), float)
        ground[i], own[i] = h[: len(fine)], h[len(fine) :]
    y = ground - fine**2 / (2 * kr)  # the Earth falls away under a straight ray
    # Bins between the rings; a bin counts with its highest point.
    first = np.searchsorted(fine, dist, side="right")  # samples up to each ring
    n = len(dist)
    shape = (azimuths, n)
    top, where = np.full(shape, -np.inf), np.ones(shape)
    for j in range(1, n):
        a, b = first[j - 1], first[j]
        if b > a:
            i = y[:, a:b].argmax(axis=1)
            top[:, j] = np.take_along_axis(y[:, a:b], i[:, None], 1)[:, 0]
            where[:, j] = fine[a + i]
    # Straight line through the ground so far (least squares), for the height
    # of both antennas above the land they stand in.
    run = np.concatenate([[STEP_M], np.diff(fine)])
    sums = [
        np.cumsum(run * w, axis=-1)
        for w in (np.ones_like(y), fine + 0 * y, fine**2 + 0 * y, y, y * fine)
    ]

    out = Ways(dist, *(np.full(shape, -np.inf) for _ in range(3)), np.zeros(shape),
               np.zeros(shape), np.full(shape, agl * other), own)  # fmt: skip
    rows = np.arange(azimuths)
    for j in range(1, n):
        d1 = float(dist[j])
        y1 = own[:, j] + other - d1**2 / (2 * kr)
        a = first[j - 1]
        b = max(a, int(np.searchsorted(fine, d1 - SKIP_M, side="right")))
        Y = np.concatenate([top[:, 1:j], y[:, a:b]], axis=1)
        D = np.concatenate([where[:, 1:j], np.broadcast_to(fine[a:b], (azimuths, b - a))], axis=1)
        if not Y.shape[1]:
            continue
        v = _parameter(Y, D, h0, 0.0, y1[:, None], d1)
        m = v.argmax(axis=1)
        out.v1[:, j] = v[rows, m]
        blocked = v[rows, m] > 0
        dm, ym = D[rows, m][:, None], Y[rows, m][:, None]
        before = np.where(dm > D, _parameter(Y, D, h0, 0.0, ym, dm), -np.inf).max(axis=1)
        behind = np.where(dm < D, _parameter(Y, D, ym, dm, y1[:, None], d1), -np.inf).max(axis=1)
        out.v2[:, j] = np.where(blocked, before, -np.inf)
        out.v3[:, j] = np.where(blocked, behind, -np.inf)
        up = ((Y - h0) / D).max(axis=1)
        back = ((Y - y1[:, None]) / (d1 - D)).max(axis=1)
        out.theta[:, j] = np.maximum(0.0, up + back)
        out.need[:, j] = np.maximum(0.0, h0 + up * d1 + d1**2 / (2 * kr) - own[:, j])
        # How high each end stands over the land between, at least its mast.
        w, sx, sxx, sy, sxy = (s[:, max(b, 1) - 1] for s in sums)
        det = w * sxx - sx**2
        flat = det <= 1e-6 * w * sxx
        slope = np.where(flat, 0.0, (w * sxy - sx * sy) / np.where(flat, 1.0, det))
        level = (sy - slope * sx) / w
        here = np.maximum(agl, h0 - level)
        there = np.maximum(other, y1 - (level + slope * d1))
        out.low[:, j] = here * there
    return out


def loss_db(freq: float, d_m, v1, v2, v3, theta, low) -> tuple[np.ndarray, np.ndarray]:
    """(bent over the terrain, scattered): loss over free space, dB."""
    root = math.sqrt(freq)
    d = np.maximum(np.asarray(d_m, float), 1.0)
    free = loss.fspl_db(d, freq)
    bend = loss.knife_edge_db(np.maximum(np.asarray(v1) * root, -5))
    for v in (v2, v3):
        bend = bend + np.where(
            np.asarray(v1) > 0, loss.knife_edge_db(np.maximum(np.asarray(v) * root, -5)), 0.0
        )
    return np.hypot(bend, loss.plane_earth_db(d, low, freq)), loss.scatter_db(d, freq, theta) - free


# ---------------------------------------------------------------- reflections


@dataclass
class Faces:
    """Patches of land in sight of the antenna that send a signal on."""

    lat: np.ndarray
    lon: np.ndarray
    height: np.ndarray
    normal: np.ndarray  # (n, 3) east, north, up
    area: np.ndarray  # m2 of land in sight


def _patches(a: np.ndarray) -> np.ndarray:
    """A square grid as (patches, cells of one patch, ...)."""
    p, n = FACE_PATCH, len(a) // FACE_PATCH
    return a.reshape(n, p, n, p, *a.shape[2:]).swapaxes(1, 2).reshape(n * n, p * p, *a.shape[2:])


def faces(dem, site, seen, radius: float = FACE_RINGS_M[-1]) -> Faces:
    """The slopes the antenna sees best, some from every distance: a near one
    is strong, a far one may be the only one that also sees behind a ridge.

    seen(bearing deg, distance m) -> bool array: in direct sight."""
    lat, lon, agl = site
    picked = []
    for inner, outer in itertools.pairwise(FACE_RINGS_M):
        if inner >= radius:
            break
        cell = min(FACE_CELL_M, outer / 40)
        side = 2 * int(outer / cell / FACE_PATCH) * FACE_PATCH
        LA, LO = grid_around(lat, lon, side * cell / 2, side)
        h = np.asarray(dem.height(LA, LO), float).reshape(LA.shape)
        cell = side * cell / (side - 1)
        dz_dn, dz_de = -np.gradient(h, axis=0) / cell, np.gradient(h, axis=1) / cell
        normal = np.stack([-dz_de, -dz_dn, np.ones_like(h)], -1)
        normal /= np.linalg.norm(normal, axis=-1, keepdims=True)
        d = distance_m(lat, lon, LA, LO)
        to = _toward(
            LA, LO, h, lat, lon, float(np.asarray(dem.height(lat, lon)).reshape(-1)[0]) + agl
        )
        facing = np.clip((normal * to).sum(-1), 0, 1)
        inside = (d >= inner) & (d < outer)
        lit = np.zeros(h.shape, bool)
        lit[inside] = seen(_bearing(lat, lon, LA[inside], LO[inside]), d[inside])
        weight = np.where(lit & (facing > 0.05), cell * cell * facing**2, 0.0)
        w = _patches(weight)
        total = w.sum(axis=1)
        best = np.argsort(-total)[:FACES_PER_RING]
        best = best[total[best] > 0]
        if not len(best):
            continue
        rows, one = np.arange(len(best)), w[best].argmax(axis=1)
        mean = (_patches(normal)[best] * w[best][..., None]).sum(axis=1)
        picked.append((
            _patches(LA)[best][rows, one], _patches(LO)[best][rows, one], _patches(h)[best][rows, one],
            mean / np.linalg.norm(mean, axis=-1, keepdims=True),
            (w[best] > 0).sum(axis=1) * cell * cell,
        ))  # fmt: skip
    if not picked:
        return Faces(*(np.empty(s) for s in (0, 0, 0, (0, 3), 0)))
    return Faces(*(np.concatenate(v) for v in zip(*picked, strict=True)))


def _east(degrees, lat: float) -> np.ndarray:
    """Metres to the east for a difference in longitude, also across 180 degrees."""
    return ((degrees + 180) % 360 - 180) * 111_200.0 * math.cos(math.radians(lat))


def _toward(la, lo, h, lat, lon, height) -> np.ndarray:
    """Unit vectors (east, north, up) from places to one place."""
    east = _east(lon - np.asarray(lo), lat)
    v = np.stack([east, (lat - np.asarray(la)) * 111_200.0, height - np.asarray(h)], -1)
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-9)


def _bearing(lat, lon, la, lo) -> np.ndarray:
    p1, p2, dl = math.radians(lat), np.radians(la), np.radians(np.asarray(lo) - lon)
    return np.degrees(np.arctan2(
        np.sin(dl) * np.cos(p2), math.cos(p1) * np.sin(p2) - math.sin(p1) * np.cos(p2) * np.cos(dl)
    )) % 360  # fmt: skip


def echoes(dem, site, f: Faces, dist: np.ndarray, ground: np.ndarray, other: float,
           k: float = K) -> tuple[np.ndarray, np.ndarray]:  # fmt: skip
    """For every (azimuth, ring): the loss of all echoes together over free
    space on the direct way, and which slope sends the strongest (-1: none)."""
    lat, lon, agl = site
    azimuths = len(ground)
    az = np.arange(azimuths) * 360 / azimuths
    LA, LO = destination(lat, lon, az[:, None], dist[None, :])
    total = np.zeros(ground.shape)
    best, which = np.zeros(ground.shape), np.full(ground.shape, -1, np.int16)
    kr = k * R_EARTH
    h0 = float(np.asarray(dem.height(lat, lon)).reshape(-1)[0]) + agl
    steps = np.concatenate(
        [np.arange(200.0, 12_000, 200), np.arange(12_000.0, FACE_REACH_M + 1, 500)]
    )
    turn = np.arange(FACE_AZIMUTHS) * 360 / FACE_AZIMUTHS
    direct = np.maximum(dist, 1.0)[None, :]
    for i in range(len(f.lat)):
        la, lo, z = float(f.lat[i]), float(f.lon[i]), float(f.height[i])
        r2 = distance_m(la, lo, LA, LO)
        near = (r2 < FACE_REACH_M) & (r2 > 300)
        if not near.any():
            continue
        y, x = destination(la, lo, turn[:, None], steps[None, :])
        rise = np.asarray(dem.height(y, x), float).reshape(y.shape) - steps**2 / (2 * kr)
        slope = np.maximum.accumulate((rise - z - 2.0) / steps, axis=1)
        a = (
            np.rint(_bearing(la, lo, LA[near], LO[near]) * FACE_AZIMUTHS / 360).astype(int)
            % FACE_AZIMUTHS
        )
        before = np.searchsorted(steps, r2[near] - SKIP_M, side="right") - 1
        limit = np.where(before < 0, -9.0, slope[a, np.maximum(before, 0)])
        own = (ground[near] + other - r2[near] ** 2 / (2 * kr) - z - 2.0) / r2[near]
        r1 = float(distance_m(lat, lon, la, lo))
        back = _toward(la, lo, z, lat, lon, h0)
        east = _east(LO[near] - lo, la)
        out = np.stack([east, (LA[near] - la) * 111_200.0, ground[near] + other - z], -1)
        out /= np.maximum(np.linalg.norm(out, axis=-1, keepdims=True), 1e-9)
        half = back + out
        half /= np.maximum(np.linalg.norm(half, axis=-1, keepdims=True), 1e-9)
        facing = np.clip(half @ f.normal[i], 0, 1) ** 2
        # It has to leave the slope on the side that is lit.
        facing = np.where(out @ f.normal[i] > 0, facing, 0.0)
        gain = np.zeros(ground.shape)
        gain[near] = np.where(own >= limit, f.area[i] * SIGMA0 * facing, 0.0)
        gain = gain * direct**2 / (4 * math.pi * r1**2 * np.maximum(r2, 1.0) ** 2)
        gain[r1 + r2 - direct < 300] = 0.0  # the ground on the direct way
        total += gain
        better = gain > best
        best[better], which[better] = gain[better], i
    with np.errstate(divide="ignore"):
        return -10 * np.log10(total), which


# ---------------------------------------------------------------- the answer


def _pack(a: np.ndarray, kind: str) -> str:
    return base64.b64encode(np.ascontiguousarray(a).astype(kind).tobytes()).decode()


def _short(v: np.ndarray, scale: float) -> str:
    """int16, the largest negative one for nothing."""
    with np.errstate(invalid="ignore"):
        n = np.clip(np.round(v * scale), -32767, 32767)
    return _pack(np.where(np.isfinite(v), n, NONE16), "<i2")


def around(dem, site, radius: float, other: float, relief: bool = True) -> dict:
    """The land within `radius` for the 3D map; little-endian int16 and uint8
    arrays in base64, one row per ring for the heights, per azimuth for the ways.

    relief=False leaves the heights out: they are the same for every height of
    the other station."""
    if not 5_000 <= radius <= 200_000 or not 0.5 <= other <= 200:
        raise ValueError("land within 5 to 200 km, the other antenna 0.5 to 200 m up")
    lat, lon, agl = site
    dist = rings(radius)
    land = heights(dem, lat, lon, dist) if relief else None
    w = ways(dem, site, dist, other)

    def seen(bearing, d):
        i = np.rint(bearing * len(w.need) / 360).astype(int) % len(w.need)
        return w.v1[i, np.searchsorted(dist, d).clip(0, len(dist) - 1)] <= 0

    f = faces(dem, site, seen)
    echo, which = echoes(dem, site, f, dist, w.ground, other)
    served = np.bincount(which[which >= 0], minlength=len(f.lat)) if len(f.lat) else []
    return {
        "radius_km": radius / 1000,
        "ring_m": RING_M,
        "rings": len(dist),
        "azimuths": AZIMUTHS,
        "heights": None if land is None else _short(land, 1),
        "ways": {
            "azimuths": len(w.need),
            "other_m": other,
            "agl_m": agl,
            # v of each ridge at 1 GHz in 1/20, the scatter angle in 1/10
            # mrad, metres, and 20 log10 of the antenna heights in 1/10 dB.
            **{
                name: _short(v * math.sqrt(1e9), 20)
                for name, v in (("v1", w.v1), ("v2", w.v2), ("v3", w.v3))
            },
            "theta": _short(w.theta * 1000, 10),
            "need": _short(w.need, 1),
            "low": _short(20 * np.log10(np.maximum(w.low, 0.25)), 10),
            "echo": _pack(
                np.where(np.isfinite(echo), np.clip(np.round(echo), 0, 254), ECHO_NONE), "u1"
            ),
            "face": _pack(np.where(which < 0, 255, which), "u1"),
        },
        "faces": [
            {
                "km": round(float(distance_m(lat, lon, f.lat[i], f.lon[i])) / 1000, 2),
                "azimuth": round(bearing_deg(lat, lon, f.lat[i], f.lon[i]), 1),
                "height_m": round(float(f.height[i])),
                "cells": int(served[i]),
            }
            for i in range(len(f.lat))
        ],
    }
