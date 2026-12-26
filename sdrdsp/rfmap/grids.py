"""British and Irish National Grid to WGS84 degrees, good to a few metres.

Ofcom gives the sites of TV transmitters in metres on these grids. The formulas
are the ones of the Ordnance Survey's guide to coordinate systems in Great Britain
(annexes B and C). The shifts to WGS84 are the seven published numbers per country.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

WGS84 = (6378137.0, 6356752.3142)


@dataclass(frozen=True)
class Grid:
    axes: tuple[float, float]  # of the ellipsoid, metres
    scale: float  # on the central meridian
    origin: tuple[float, float]  # true origin, degrees
    offset: tuple[float, float]  # its easting and northing
    move: tuple[float, float, float]  # to WGS84: metres
    turn: tuple[float, float, float]  # arc seconds
    grow: float  # parts per million


BRITISH = Grid(
    (6377563.396, 6356256.909), 0.9996012717, (49.0, -2.0), (400_000, -100_000),
    (446.448, -125.157, 542.060), (0.1502, 0.2470, 0.8421), -20.4894,
)  # fmt: skip
IRISH = Grid(
    (6377340.189, 6356034.448), 1.000035, (53.5, -8.0), (200_000, 250_000),
    (482.530, -130.596, 564.557), (-1.042, -0.214, -0.631), 8.150,
)  # fmt: skip


def _on_ellipsoid(grid: Grid, east: float, north: float) -> tuple[float, float]:
    """Latitude and longitude in radians, still on the grid's own ellipsoid."""
    a, b = (axis * grid.scale for axis in grid.axes)
    e2 = 1 - (b / a) ** 2
    n = (a - b) / (a + b)
    lat0, lon0 = map(math.radians, grid.origin)

    def arc(lat: float) -> float:
        """Metres along the meridian from the origin."""
        d, s = lat - lat0, lat + lat0
        return b * (
            (1 + n + 5 / 4 * (n**2 + n**3)) * d
            - (3 * (n + n**2) + 21 / 8 * n**3) * math.sin(d) * math.cos(s)
            + 15 / 8 * (n**2 + n**3) * math.sin(2 * d) * math.cos(2 * s)
            - 35 / 24 * n**3 * math.sin(3 * d) * math.cos(3 * s)
        )

    up = north - grid.offset[1]
    lat = lat0 + up / a
    for _ in range(10):
        lat += (up - arc(lat)) / a
    nu = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    rho = nu * (1 - e2) / (1 - e2 * math.sin(lat) ** 2)
    eta2 = nu / rho - 1
    t, x = math.tan(lat), (east - grid.offset[0]) / nu
    drop = (
        x**2 / 2
        - x**4 / 24 * (5 + 3 * t**2 + eta2 - 9 * t**2 * eta2)
        + x**6 / 720 * (61 + 90 * t**2 + 45 * t**4)
    )
    aside = (
        x
        - x**3 / 6 * (nu / rho + 2 * t**2)
        + x**5 / 120 * (5 + 28 * t**2 + 24 * t**4)
        - x**7 / 5040 * (61 + 662 * t**2 + 1320 * t**4 + 720 * t**6)
    )
    return lat - t * nu / rho * drop, lon0 + aside / math.cos(lat)


def degrees(grid: Grid, east: float, north: float) -> tuple[float, float]:
    """WGS84 latitude and longitude of a place on the grid."""
    lat, lon = _on_ellipsoid(grid, east, north)
    a, b = grid.axes
    e2 = 1 - (b / a) ** 2
    nu = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    x = nu * math.cos(lat) * math.cos(lon)
    y = nu * math.cos(lat) * math.sin(lon)
    z = nu * (1 - e2) * math.sin(lat)
    rx, ry, rz = (math.radians(t / 3600) for t in grid.turn)
    k = 1 + grid.grow / 1e6
    x, y, z = (
        grid.move[0] + k * x - rz * y + ry * z,
        grid.move[1] + rz * x + k * y - rx * z,
        grid.move[2] - ry * x + rx * y + k * z,
    )
    a, b = WGS84
    e2 = 1 - (b / a) ** 2
    flat = math.hypot(x, y)
    lat = math.atan2(z, flat * (1 - e2))
    for _ in range(5):
        nu = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
        lat = math.atan2(z + e2 * nu * math.sin(lat), flat)
    return math.degrees(lat), math.degrees(math.atan2(y, x))
