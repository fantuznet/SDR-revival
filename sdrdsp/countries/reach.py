"""How far a country is at least, and which country a place belongs to.

For the FM station finder and the RF map: a code or a mast says "Spain", and
Spain is also the Canary Islands. Distances go to the nearest point of any part
of the country, from the coarse outlines of the whole world (borders.json).
Advice only: the transmit check asks sdrdsp.countries.where itself.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

from .where import _borders, _containing, _inside, locate

EARTH_KM = 6371.0
STEP_DEG = 0.1  # longest piece of an outline between two points that are measured
# The outlines are some kilometres off in places and leave out small islands off the coast,
# and half a step lies between two points.
MARGIN_KM = 20.0
SQUARE_KM = 15.0  # more than from the middle of a square of 0.1 degrees to its corner

# Places with an ISO code of their own whose radio is part of another country's.
_PARTS = {
    "AU": "CC CX NF", "DK": "FO GL", "ES": "EA IC", "FI": "AX",
    "FR": "BL CP GF GP MF MQ NC PF PM RE TF WF YT", "GB": "GG IM JE", "NO": "BV SJ",
    "US": "AS GU MP PR UM VI",
}  # fmt: skip
PART_OF = {part: whole for whole, parts in _PARTS.items() for part in parts.split()}


def whole(iso: str | None) -> str | None:
    """The country that a place with a code of its own belongs to: ES for IC."""
    return PART_OF.get(iso or "", iso)


@lru_cache(maxsize=4096)
def _in_square(lat: float, lon: float) -> tuple[str, ...]:
    here = locate(lat, lon)
    near = (b.code for b in here.borders if b.km <= SQUARE_KM)
    return tuple(dict.fromkeys((*here.codes, *near)))


def in_square(lat: float, lon: float) -> tuple[str, ...]:
    """The countries that a place can be in, judged from the square of a tenth of a
    degree around it: quick for the thousands of masts of a list. Empty: at sea."""
    return _in_square(round(lat, 1), round(lon, 1))


@lru_cache(maxsize=4096)
def _country_at(lat: float, lon: float) -> str | None:
    here = locate(lat, lon)
    if here.code:
        return here.code
    # Where the fine outlines have the mainland only, the coarse ones know the islands.
    if island := _containing("coarse", (lon + 180.0) % 360.0 - 180.0, lat):
        return island
    return here.borders[0].code if here.borders else None


def country_at(lat: float, lon: float) -> str | None:
    """The country of a place, or the nearest one at sea (up to 300 km away), else None."""
    around = in_square(lat, lon)
    return around[0] if len(around) == 1 else _country_at(round(lat, 2), round(lon, 2))


def _unit(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    lat, lon = np.radians(lat), np.radians(lon)
    return np.stack([np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)], axis=-1)


@lru_cache(maxsize=256)
def _outline(country: str) -> tuple[list, np.ndarray]:
    """Its outlines with those of its parts, and points along them as unit vectors."""
    rings = [
        ring
        for code, found in _borders()["coarse"]
        if country in (code, PART_OF.get(code))
        for ring in found
    ]
    pieces = []
    for _box, points in rings:
        a = np.array(points)
        b = np.roll(a, -1, axis=0)
        for (x1, y1), (x2, y2) in zip(a, b, strict=True):
            n = max(1, int(np.ceil(max(abs(x2 - x1), abs(y2 - y1)) / STEP_DEG)))
            pieces.append(np.linspace((y1, x1), (y2, x2), n, endpoint=False))
    if not pieces:
        return rings, np.zeros((0, 3))
    places = np.concatenate(pieces)
    return rings, _unit(places[:, 0], places[:, 1])


def at_least_km(home: tuple[float, float], country: str) -> float | None:
    """How far the nearest point of a country is at least. 0: it can be next door.
    None: no outline of it is known."""
    rings, points = _outline(country)
    if not len(points):
        return None
    lat, lon = home[0], (home[1] + 180.0) % 360.0 - 180.0
    if any(_inside(lon, lat, ring) for ring in rings):
        return 0.0
    chord = np.linalg.norm(points - _unit(np.array(lat), np.array(lon)), axis=1).min()
    return max(0.0, float(2 * EARTH_KM * np.arcsin(chord / 2)) - MARGIN_KM)
