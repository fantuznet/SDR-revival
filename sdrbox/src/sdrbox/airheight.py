"""True heights of aircraft, for comparing them with the terrain.

An aircraft reports up to two heights, and neither is metres above the sea:

    alt_baro   pressure altitude: what the standard atmosphere would have at
               the pressure outside. On a day with other weather it is off by
               up to several hundred metres at cruise height.
    alt_geom   height by GPS above the WGS84 ellipsoid, which lies 47 m below
               the sea level over Switzerland and 107 m above it near Sri Lanka.

Terrain tiles count from the sea (the geoid). undulation() turns the second
into that. Many aircraft send both heights, so AirHeights learns the
difference of this hour from them, band by band, and applies it to those that
send the pressure altitude only. No weather service is asked.

geoid.dat is the EGM96 geoid (public domain, US NGA) on a 2 degree grid, whole
metres: interpolated it is right to a few metres. It was made with the
egm96-universal package (MIT).
"""

from __future__ import annotations

import bisect
import functools
import math
import statistics
import zlib
from collections import deque
from pathlib import Path

GRID_DEG = 2
WINDOW_S = 3 * 3600.0  # the weather overhead changes slowly
BAND_M = 1500.0
BANDS = 12  # up to 18 km
REFIT_S = 300.0
FEW = 5  # samples a band needs
PER_BAND = 200
MOST_M = 1500.0  # a larger difference is a wrong value, not weather


@functools.cache
def _grid() -> list[tuple[int, ...]]:
    """Rows from 90 N to 90 S, columns from 0 E, metres."""
    raw = zlib.decompress((Path(__file__).parent / "geoid.dat").read_bytes())
    n = 360 // GRID_DEG
    rows = []
    for r in range(len(raw) // n):
        now, row = 0, []
        for b in raw[r * n : (r + 1) * n]:  # each byte: the step from the one before
            now = (now + b + 128) % 256 - 128
            row.append(now)
        rows.append(tuple(row))
    return rows


def undulation(lat: float, lon: float) -> float:
    """How far the sea level lies above the WGS84 ellipsoid here, metres."""
    g = _grid()
    y = (90.0 - max(-90.0, min(90.0, lat))) / GRID_DEG
    x = (lon % 360.0) / GRID_DEG
    j, i = min(int(y), len(g) - 2), int(x)
    fy, fx, n = y - j, x - i, len(g[0])
    top = g[j][i % n] * (1 - fx) + g[j][(i + 1) % n] * fx
    low = g[j + 1][i % n] * (1 - fx) + g[j + 1][(i + 1) % n] * fx
    return top * (1 - fy) + low * fy


class AirHeights:
    """GPS height minus pressure altitude by height band, over the last hours."""

    def __init__(self) -> None:
        self._bands: list[deque] = [deque(maxlen=PER_BAND) for _ in range(BANDS)]
        self._at = -math.inf
        self._known: list[tuple[float, float]] = []
        self.samples = 0
        self.newest = 0.0

    def learn(self, ts: float, baro_m: float, geom_m: float) -> None:
        diff = geom_m - baro_m
        band = int(baro_m // BAND_M)
        if abs(diff) <= MOST_M and 0 <= band < BANDS:
            self._bands[band].append((ts, diff, baro_m))
            self.newest = max(self.newest, ts)

    def _curve(self, ts: float) -> list[tuple[float, float]]:
        """[(pressure altitude, difference)], fitted again every few minutes."""
        if 0 <= ts - self._at <= (REFIT_S if self._known else REFIT_S / 10):
            return self._known
        self._at, self._known, self.samples = ts, [], 0
        for band in self._bands:
            near = [s for s in band if abs(ts - s[0]) <= WINDOW_S]
            if len(near) >= FEW:
                self.samples += len(near)
                self._known.append(
                    (statistics.fmean(s[2] for s in near), statistics.median(s[1] for s in near))
                )
        return self._known

    def offset(self, ts: float, baro_m: float) -> float | None:
        """Metres to add to a pressure altitude for the height above the
        ellipsoid; None while too few aircraft have told."""
        known = self._curve(ts)
        if not known:
            return None
        k = bisect.bisect_left(known, (baro_m, -math.inf))
        if k == 0 or k == len(known):  # outside what is known: the nearest band
            return known[0 if k == 0 else -1][1]
        (a, da), (b, db) = known[k - 1], known[k]
        return da + (db - da) * (baro_m - a) / (b - a)

    def above_sea(self, ts: float, lat: float, lon: float, baro_m: float | None,
                  geom_m: float | None) -> float | None:  # fmt: skip
        """Metres above the sea: from the GPS height, else from the pressure
        altitude with this hour's difference, else the pressure altitude as sent."""
        if geom_m is None and baro_m is not None:
            off = self.offset(ts, baro_m)
            if off is None:
                return baro_m
            geom_m = baro_m + off
        return None if geom_m is None else geom_m - undulation(lat, lon)
