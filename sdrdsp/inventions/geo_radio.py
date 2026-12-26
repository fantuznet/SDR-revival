"""Radio geography: Maidenhead locators, great-circle distance, the Sun's elevation."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime

from ._common import bearing_deg, haversine_m

_LOCATOR = re.compile(r"[A-R]{2}[0-9]{2}([A-X]{2}([0-9]{2})?)?", re.I)


def locator_to_latlon(loc: str) -> tuple[float, float]:
    """Centre of a 4-, 6- or 8-character Maidenhead locator (e.g. JN18, JN18du)."""
    loc = loc.strip()
    if not _LOCATOR.fullmatch(loc):
        raise ValueError(f"bad locator {loc!r}")
    u = loc.upper()
    lon = (ord(u[0]) - 65) * 20 - 180
    lat = (ord(u[1]) - 65) * 10 - 90
    lon += int(u[2]) * 2
    lat += int(u[3])
    dlon, dlat = 2.0, 1.0
    if len(loc) >= 6:
        dlon, dlat = 2 / 24, 1 / 24
        lon += (ord(u[4]) - 65) * dlon
        lat += (ord(u[5]) - 65) * dlat
    if len(loc) >= 8:
        dlon, dlat = dlon / 10, dlat / 10
        lon += int(u[6]) * dlon
        lat += int(u[7]) * dlat
    return lat + dlat / 2, lon + dlon / 2


def latlon_to_locator(lat: float, lon: float, chars: int = 6) -> str:
    """Maidenhead locator; 4 characters (about 100 km) is the usual shared precision."""
    lon, lat = (lon + 180) % 360, min(lat + 90, 180 - 1e-9)  # the North Pole too
    out = chr(65 + int(lon // 20)) + chr(65 + int(lat // 10))
    out += str(int(lon % 20 // 2)) + str(int(lat % 10))
    if chars >= 6:
        out += chr(97 + int(lon % 2 * 12)) + chr(97 + int(lat % 1 * 24))
    if chars >= 8:
        out += str(int(lon % (2 / 24) * 120)) + str(int(lat % (1 / 24) * 240))
    return out


def path(loc_a: str, loc_b: str) -> tuple[float, float]:
    """Distance (km) and bearing (deg) between two locators."""
    a, b = locator_to_latlon(loc_a), locator_to_latlon(loc_b)
    return haversine_m(*a, *b) / 1e3, bearing_deg(*a, *b)


def midpoint(lat1, lon1, lat2, lon2) -> tuple[float, float]:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    l1, dl = math.radians(lon1), math.radians(lon2 - lon1)
    bx, by = math.cos(p2) * math.cos(dl), math.cos(p2) * math.sin(dl)
    lat = math.atan2(math.sin(p1) + math.sin(p2), math.hypot(math.cos(p1) + bx, by))
    lon = l1 + math.atan2(by, math.cos(p1) + bx)
    return math.degrees(lat), (math.degrees(lon) + 540) % 360 - 180


def sun_elevation(lat: float, lon: float, when: float) -> float:
    """Sun elevation (deg) at a place and Unix time; NOAA's simple formula, +-0.5 deg."""
    t = datetime.fromtimestamp(when, UTC)
    day = t.timetuple().tm_yday
    hour = t.hour + t.minute / 60 + t.second / 3600
    g = 2 * math.pi / 365 * (day - 1 + (hour - 12) / 24)
    decl = (
        0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
        + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g)
    )  # fmt: skip
    eqt = 229.18 * (
        0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
        - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g)
    )  # fmt: skip
    solar_min = hour * 60 + eqt + 4 * lon
    ha = math.radians(solar_min / 4 - 180)
    la = math.radians(lat)
    cos_z = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    return 90 - math.degrees(math.acos(max(-1.0, min(1.0, cos_z))))
