"""Path profiles over terrain: line of sight, Fresnel clearance, horizon, viewshed.

Heights come from any object with height(lat, lon) -> metres (dem.DEM or
dem.SyntheticDEM). The Earth's curvature is folded into the profile with an
effective radius k x 6371 km: k = 4/3 in a standard atmosphere, larger when
the air bends radio waves more (super-refraction, see tropo.py).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

R_EARTH = 6_371_000.0
C = 299_792_458.0
MAX_GRID_SIDE = 1024
# Bound the number of points in each DEM interpolation, including the DEM's
# own temporary arrays. One float64 array at this size takes 512 KiB.
VISIBILITY_BATCH = 65_536
VISIBILITY_STEP = 60.0
MAX_PROFILE_SAMPLES = 8192  # ~490 km at the default 60 m spacing


class VisibilityLimit(ValueError):
    """A valid terrain request exceeds a path, work or storage limit."""


@dataclass
class VisibilityBudget:
    """Cumulative work for a map, including the dashboard's band comparison."""

    remaining: int = 256_000_000

    def reserve(self, samples: int) -> None:
        if samples > self.remaining:
            raise VisibilityLimit(
                "Terrain shading needs too many samples. Choose a smaller area, "
                "reduce the grid detail or turn off terrain."
            )
        self.remaining -= samples


def distance_m(lat1, lon1, lat2, lon2) -> np.ndarray:
    """Great-circle distance (haversine), vectorised."""
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp, dl = p2 - p1, np.radians(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * R_EARTH * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def bearing_deg(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(y, x)) % 360


def destination(lat, lon, bearing, dist_m):
    """Point reached from (lat, lon) going dist_m along the initial bearing (vectorised)."""
    p1, l1 = np.radians(lat), np.radians(lon)
    b = np.radians(bearing)
    d = np.asarray(dist_m, float) / R_EARTH
    p2 = np.arcsin(np.sin(p1) * np.cos(d) + np.cos(p1) * np.sin(d) * np.cos(b))
    l2 = l1 + np.arctan2(np.sin(b) * np.sin(d) * np.cos(p1), np.cos(d) - np.sin(p1) * np.sin(p2))
    return np.degrees(p2), (np.degrees(l2) + 540) % 360 - 180


def gc_points(a, b, n: int) -> tuple[np.ndarray, np.ndarray]:
    """n points from a to b (inclusive) along the great circle."""
    lat1, lon1 = map(math.radians, a[:2])
    lat2, lon2 = map(math.radians, b[:2])
    d = 2 * math.asin(
        math.sqrt(
            math.sin((lat2 - lat1) / 2) ** 2
            + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
        )
    )
    f = np.linspace(0, 1, n)
    if d < 1e-12:
        return np.full(n, a[0], float), np.full(n, a[1], float)
    A = np.sin((1 - f) * d) / math.sin(d)
    B = np.sin(f * d) / math.sin(d)
    x = A * math.cos(lat1) * math.cos(lon1) + B * math.cos(lat2) * math.cos(lon2)
    y = A * math.cos(lat1) * math.sin(lon1) + B * math.cos(lat2) * math.sin(lon2)
    z = A * math.sin(lat1) + B * math.sin(lat2)
    return np.degrees(np.arctan2(z, np.hypot(x, y))), np.degrees(np.arctan2(y, x))


@dataclass
class Profile:
    d: np.ndarray  # distance from A (m)
    ground: np.ndarray  # terrain height above sea level (m)
    lat: np.ndarray
    lon: np.ndarray
    ha: float  # antenna A above sea level (m)
    hb: float  # antenna B above sea level (m)

    @property
    def length(self) -> float:
        return float(self.d[-1])

    def bulge(self, k: float = 4 / 3) -> np.ndarray:
        """Earth bulge at each point for effective radius k R (m)."""
        return self.d * (self.length - self.d) / (2 * k * R_EARTH)

    def obstacles(self, k: float = 4 / 3) -> np.ndarray:
        """Terrain plus bulge: what the straight ray has to clear."""
        return self.ground + self.bulge(k)

    def ray(self) -> np.ndarray:
        """Height of the straight line from antenna A to antenna B."""
        return self.ha + (self.hb - self.ha) * self.d / max(self.length, 1e-9)


def profile(dem, a, b, step: float = 30.0) -> Profile:
    """Terrain between a and b, each (lat, lon, metres above ground)."""
    length = float(distance_m(a[0], a[1], b[0], b[1]))
    n = max(3, int(length / step) + 1)
    lat, lon = gc_points(a, b, n)
    g = np.asarray(dem.height(lat, lon), float).reshape(-1)
    agl_a = a[2] if len(a) > 2 else 10.0
    agl_b = b[2] if len(b) > 2 else 10.0
    return Profile(np.linspace(0, length, n), g, lat, lon, g[0] + agl_a, g[-1] + agl_b)


def fresnel_radius(d1, d2, freq: float, zone: int = 1) -> np.ndarray:
    lam = C / freq
    d1, d2 = np.asarray(d1, float), np.asarray(d2, float)
    return np.sqrt(zone * lam * d1 * d2 / np.maximum(d1 + d2, 1e-9))


@dataclass
class Clearance:
    line_of_sight: bool
    worst_m: float  # smallest gap between ray and obstacle (negative = blocked)
    worst_at_m: float  # where along the path
    fresnel_ratio: float  # worst gap / first Fresnel radius (>= 0.6 is "clear")


def clearance(p: Profile, freq: float, k: float = 4 / 3) -> Clearance:
    gap = p.ray() - p.obstacles(k)
    inner = slice(1, -1)
    g = gap[inner] if len(gap) > 2 else gap
    d = p.d[inner] if len(gap) > 2 else p.d
    i = int(np.argmin(g))
    f1 = fresnel_radius(p.d[inner], p.length - p.d[inner], freq)
    ratio = float(np.min(g / np.maximum(f1, 1e-9))) if len(g) else 1.0
    return Clearance(bool(g[i] > 0), float(g[i]), float(d[i]), ratio)


def horizon(
    dem, site, azimuths=None, radius: float = 50_000.0, step: float = 90.0, k: float = 4 / 3
):
    """Elevation angle of the skyline (degrees) for each azimuth around site."""
    az = np.arange(0, 360, 5.0) if azimuths is None else np.asarray(azimuths, float)
    dist = np.arange(step, radius + step, step)
    h0 = float(np.asarray(dem.height(site[0], site[1])).reshape(-1)[0]) + (
        site[2] if len(site) > 2 else 10.0
    )
    out = np.empty(len(az))
    for i, a in enumerate(az):
        lat, lon = destination(site[0], site[1], a, dist)
        g = np.asarray(dem.height(lat, lon), float) - dist**2 / (2 * k * R_EARTH)
        out[i] = np.degrees(np.max(np.arctan2(g - h0, dist)))
    return az, out


def visibility_samples(dist: np.ndarray, step: float = VISIBILITY_STEP) -> int:
    """Same profile length for every cell, both in preflight and when sampling."""
    samples = float(np.max(dist)) / step
    if not math.isfinite(samples):
        raise ValueError("Invalid terrain path distance")
    if samples > MAX_PROFILE_SAMPLES:
        raise VisibilityLimit(
            "Terrain path needs too many samples. Check the transmitter coordinates or increase the step."
        )
    return max(8, int(samples))


def visible_from(
    dem,
    site,
    LA: np.ndarray,
    LO: np.ndarray,
    target_agl: float = 2.0,
    step: float = VISIBILITY_STEP,
    k: float = 4 / 3,
    *,
    budget: VisibilityBudget | None = None,
) -> np.ndarray:
    """Boolean grid: which (LA, LO) points, target_agl above ground, see the site.

    One profile per point, vectorised along each profile. Straight lines in
    lat/lon stand in for great circles, which is exact enough within ~50 km.
    """
    if LA.shape != LO.shape or not 0 < LA.size <= MAX_GRID_SIDE**2:
        raise ValueError("Invalid terrain visibility grid")
    if not math.isfinite(step) or step <= 0 or not math.isfinite(k) or k <= 0:
        raise ValueError("Terrain spacing and radius factor must be finite and positive")
    lat0, lon0 = site[0], site[1]
    agl = site[2] if len(site) > 2 else 10.0
    lat, lon = LA.ravel(), LO.ravel()
    dist = distance_m(lat0, lon0, lat, lon)
    n = visibility_samples(dist, step)
    (budget or VisibilityBudget()).reserve(n * lat.size)
    h_site = float(np.asarray(dem.height(lat0, lon0)).reshape(-1)[0]) + agl
    # Keep the original sampling positions for every ray. Sizing the profile
    # separately for each batch would change the result at narrow ridges.
    f = np.linspace(0, 1, n)[1:-1]
    visible = np.empty(lat.size, dtype=bool)
    batch = VISIBILITY_BATCH // len(f)
    for start in range(0, lat.size, batch):
        part = slice(start, start + batch)
        h_cell = np.asarray(dem.height(lat[part], lon[part]), float).reshape(-1) + target_agl
        pl = lat0 + (lat[part, None] - lat0) * f
        # Interpolate across the dateline by the short path. DEM.height
        # normalises the resulting continuous longitudes at the tile boundary.
        dl = lon[part, None] - lon0
        dl = np.where(np.abs(dl) > 180, (dl + 180) % 360 - 180, dl)
        po = lon0 + dl * f
        g = np.asarray(dem.height(pl, po), float).reshape(pl.shape)
        dd = dist[part, None] * f
        g = g + dd * (dist[part, None] - dd) / (2 * k * R_EARTH)
        ray = h_site + (h_cell[:, None] - h_site) * f
        visible[part] = np.all(ray > g, axis=-1)
    visible[dist < 1] = True
    return visible.reshape(LA.shape)


def grid_around(
    lat0: float, lon0: float, radius: float, cells: int
) -> tuple[np.ndarray, np.ndarray]:
    if not 2 <= cells <= MAX_GRID_SIDE:
        raise ValueError(f"Terrain grid needs 2 to {MAX_GRID_SIDE} cells per side")
    dlat = radius / 111_200.0
    if not math.isfinite(lon0) or not 0 <= dlat < 90 - abs(lat0):
        raise ValueError("Use a finite centre and radius with a grid that stays clear of the poles")
    dlon = radius / (111_200.0 * math.cos(math.radians(lat0)))
    lats = np.linspace(lat0 + dlat, lat0 - dlat, cells)
    lons = np.linspace(lon0 - dlon, lon0 + dlon, cells)
    return np.meshgrid(lats, lons, indexing="ij")


def viewshed(dem, site, target_agl: float = 2.0, radius: float = 20_000.0, cells: int = 81,
             step: float = 60.0, k: float = 4 / 3) -> tuple[np.ndarray, np.ndarray, np.ndarray]:  # fmt: skip
    """Which points of a cells x cells grid around site see it; returns lat, lon, visible."""
    LA, LO = grid_around(site[0], site[1], radius, cells)
    vis = visible_from(dem, site, LA, LO, target_agl, step, k)
    vis &= distance_m(site[0], site[1], LA, LO) <= radius * 1.0001
    return LA, LO, vis
