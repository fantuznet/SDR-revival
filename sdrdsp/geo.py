"""WGS84 positions to a flat local frame (east, north, up in metres) and back.

TDOA and multilateration work in metres around a centre point. Within a few
tens of kilometres the local east/north/up (ENU) frame is exact enough: the
conversion goes through Earth-centred coordinates (ECEF), so there is no flat
Earth approximation, only rounding.
"""

from __future__ import annotations

import math

import numpy as np

A = 6378137.0  # WGS84 semi-major axis (m)
F = 1 / 298.257223563
E2 = F * (2 - F)  # first eccentricity squared
C = 299_792_458.0  # speed of light (m/s)


def to_ecef(lat: float, lon: float, alt: float = 0.0) -> np.ndarray:
    """Latitude and longitude in degrees, altitude in metres above the ellipsoid."""
    la, lo = math.radians(lat), math.radians(lon)
    n = A / math.sqrt(1 - E2 * math.sin(la) ** 2)
    return np.array(
        [
            (n + alt) * math.cos(la) * math.cos(lo),
            (n + alt) * math.cos(la) * math.sin(lo),
            (n * (1 - E2) + alt) * math.sin(la),
        ]
    )


def from_ecef(xyz) -> tuple[float, float, float]:
    """ECEF metres to (lat, lon, alt); Bowring's method, sub-millimetre on Earth."""
    x, y, z = (float(v) for v in xyz)
    b = A * (1 - F)
    ep2 = (A * A - b * b) / (b * b)
    p = math.hypot(x, y)
    th = math.atan2(z * A, p * b)
    lat = math.atan2(z + ep2 * b * math.sin(th) ** 3, p - E2 * A * math.cos(th) ** 3)
    lon = math.atan2(y, x)
    n = A / math.sqrt(1 - E2 * math.sin(lat) ** 2)
    alt = (
        p / math.cos(lat) - n
        if abs(lat) < math.radians(89)
        else z / math.sin(lat) - n * (1 - E2)  # z and lat share their sign at both poles
    )
    return math.degrees(lat), math.degrees(lon), alt


class Frame:
    """A local east/north/up frame with its origin at (lat, lon, alt)."""

    def __init__(self, lat: float, lon: float, alt: float = 0.0):
        self.origin = (lat, lon, alt)
        self._o = to_ecef(lat, lon, alt)
        la, lo = math.radians(lat), math.radians(lon)
        sl, cl, so, co = math.sin(la), math.cos(la), math.sin(lo), math.cos(lo)
        # Rows: east, north, up unit vectors in ECEF.
        self._r = np.array([[-so, co, 0.0], [-sl * co, -sl * so, cl], [cl * co, cl * so, sl]])

    def enu(self, lat: float, lon: float, alt: float = 0.0) -> np.ndarray:
        return self._r @ (to_ecef(lat, lon, alt) - self._o)

    def geodetic(self, enu) -> tuple[float, float, float]:
        return from_ecef(self._r.T @ np.asarray(enu, float) + self._o)


def centre(points) -> tuple[float, float, float]:
    """Mean of (lat, lon, alt) points: a good origin for a frame around them."""
    pts = [tuple(p) + (0.0,) * (3 - len(p)) for p in points]
    n = len(pts)
    return (sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n, sum(p[2] for p in pts) / n)
