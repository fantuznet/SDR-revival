"""Which country a position is in, how near the next border is, and where.

Two layers of outlines in borders.json: "fine" (about 40 m, from OpenStreetMap,
Western and Central Europe) and "coarse" (the whole world, some kilometres off
in places). Two more hold parts of a country: "areas" with a callsign prefix of
their own, and the "states" of the USA. Near a border more than one country is returned, so that a caller
which allows something can ask for all of them to allow it.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import lru_cache

from . import HERE, is_finite_position

FINE_MARGIN_KM = 0.1
COARSE_MARGIN_KM = 5.0
SEARCH_KM = 300.0
MAX_BORDERS = 8
AREA_MARGIN_KM = 5.0  # the outlines of Scotland, Wales and the American states are coarse as well
STATE_REACH_KM = 50.0  # a small island or a pier outside every outline goes with the nearest state
KM_PER_DEG = 111.195
DIVIDED = frozenset({"CA"})  # every place there lies in a part with its own prefix
DIVIDED_KM = 50.0  # and one outside all outlines belongs to the nearest, up to this far
# Out at sea, and the few pieces of land that the outlines give to no country.
NOWHERE = "at sea, or on land without a country in the box's map"
SAME = {"CQ": "GG"}  # Sark has an outline of its own, and the rules of Guernsey

Ring = tuple[tuple[float, float, float, float], tuple[tuple[float, float], ...]]


@dataclass(frozen=True)
class Border:
    code: str
    name: str
    km: float
    bearing: float  # degrees from north, towards the nearest point of the border


@dataclass(frozen=True)
class Where:
    code: str | None  # the country the position is in; None at sea and on land of no country
    name: str
    area: str | None  # a part with its own prefix: GB-SCT, FR-20R, US-HI
    also: tuple[str, ...]  # other countries too near to tell apart
    borders: tuple[Border, ...]  # other countries within SEARCH_KM, nearest first
    areas: tuple[
        str | None, ...
    ] = ()  # parts next to `area`, too near to tell apart; None: the rest

    @property
    def codes(self) -> tuple[str, ...]:
        return ((self.code,) if self.code else ()) + self.also


def _ring(flat: list[int], scale: float) -> Ring:
    x = y = 0
    pts = []
    for i in range(0, len(flat), 2):
        x += flat[i]
        y += flat[i + 1]
        pts.append((x / scale, y / scale))
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys)), tuple(pts)


@lru_cache(maxsize=1)
def _borders() -> dict:
    doc = json.loads((HERE / "borders.json").read_text(encoding="utf-8"))
    scale = float(doc["scale"])
    return {
        "names": doc["names"],
        "parts": {p["code"]: p["name"] for p in (*doc["areas"], *doc["states"])},
        **{
            layer: [
                (SAME.get(place["code"], place["code"]), [_ring(r, scale) for r in place["rings"]])
                for place in doc[layer]
            ]
            for layer in ("fine", "coarse", "areas", "states")
        },
    }


def _inside(lon: float, lat: float, ring: Ring) -> bool:
    (w, s, e, n), pts = ring
    if not (w <= lon <= e and s <= lat <= n):
        return False
    hit = False
    x1, y1 = pts[-1]
    for x2, y2 in pts:
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            hit = not hit
        x1, y1 = x2, y2
    return hit


def _area(ring: Ring) -> float:
    (w, s, e, n), _pts = ring
    return (e - w) * (n - s)


def _containing(layer: str, lon: float, lat: float) -> str | None:
    """The smallest outline around a point: an enclave wins over the country around it."""
    hits = [
        (_area(ring), code)
        for code, rings in _borders()[layer]
        for ring in rings
        if _inside(lon, lat, ring)
    ]
    return min(hits)[1] if hits else None


def _whole(code: str | None, lon: float, lat: float) -> str | None:
    """The nearest part, for a place just outside of all in a country that they divide
    completely: on a small island, on a shore or in a slit between two outlines."""
    if code not in DIVIDED:
        return None
    parts = [(c, rings) for c, rings in _borders()["areas"] if c.startswith(f"{code}-")]
    near = [(hit[0], c) for c, rings in parts if (hit := _nearest(lon, lat, rings, DIVIDED_KM))]
    return min(near)[1] if near else None


def _nearest(lon: float, lat: float, rings: list[Ring], best: float) -> tuple[float, float] | None:
    """Distance in km and bearing of the closest point of some outlines, if below `best`."""
    kx = KM_PER_DEG * math.cos(math.radians(lat))
    ky = KM_PER_DEG
    found = None
    for (w, s, e, n), pts in rings:
        dx = max(w - lon, 0.0, lon - e) * kx
        dy = max(s - lat, 0.0, lat - n) * ky
        if math.hypot(dx, dy) >= best:
            continue
        x1, y1 = (pts[-1][0] - lon) * kx, (pts[-1][1] - lat) * ky
        for px, py in pts:
            x2, y2 = (px - lon) * kx, (py - lat) * ky
            vx, vy = x2 - x1, y2 - y1
            d2 = vx * vx + vy * vy
            t = 0.0 if d2 == 0 else max(0.0, min(1.0, -(x1 * vx + y1 * vy) / d2))
            x, y = x1 + t * vx, y1 + t * vy
            d = math.hypot(x, y)
            if d < best:
                best, found = d, (d, math.degrees(math.atan2(x, y)) % 360)
            x1, y1 = x2, y2
    return found


def _states(code: str | None) -> list[tuple[str, list[Ring]]]:
    """The outlines that divide a whole country, so that no place is outside of all."""
    return [(c, rings) for c, rings in _borders()["states"] if c.startswith(f"{code}-")]


def _part(code: str | None, lon: float, lat: float) -> str | None:
    """The part of a country with its own prefix (England is one here, as GB-ENG),
    or its state."""
    if states := _states(code):
        if (state := _containing("states", lon, lat)) and state.startswith(f"{code}-"):
            return state
        near = [
            (hit[0], c) for c, rings in states if (hit := _nearest(lon, lat, rings, STATE_REACH_KM))
        ]
        return min(near)[1] if near else None
    area = _containing("areas", lon, lat)
    return area if code and area and area.startswith(f"{code}-") else _whole(code, lon, lat)


def _parts_near(code: str, own: str | None, lat: float, lon: float) -> tuple[str | None, ...]:
    """The other parts of the same country within AREA_MARGIN_KM, over land where
    only some parts have an outline."""
    if states := _states(code):
        near = (c for c, rings in states if _nearest(lon, lat, rings, AREA_MARGIN_KM))
        return tuple(c for c in near if c != own)
    outlines = [r for c, rings in _borders()["areas"] if c.startswith(f"{code}-") for r in rings]
    if not _nearest(lon, lat, outlines, AREA_MARGIN_KM * 1.5):
        return ()
    layer = "fine" if any(c == code for c, _rings in _borders()["fine"]) else "coarse"
    found = set()
    for step in range(16):
        turn = math.radians(step * 22.5)
        y = lat + AREA_MARGIN_KM * math.cos(turn) / KM_PER_DEG
        x = lon + AREA_MARGIN_KM * math.sin(turn) / (KM_PER_DEG * math.cos(math.radians(lat)))
        if _containing(layer, x, y) == code:
            found.add(_part(code, x, y))
    if own and any(found):  # the outlines leave slits between two parts, and the sea
        found.discard(None)
    return tuple(sorted(found - {own}, key=str))


def part_name(area: str | None) -> str | None:
    """California for US-CA; None for a part without an outline of its own."""
    return _borders()["parts"].get(area)


def locate(lat: float, lon: float) -> Where:
    """Where a position is. ValueError for one that is no position."""
    if not is_finite_position(lat, lon):
        raise ValueError(f"not a position: {lat!r}, {lon!r}")
    lon = (lon + 180.0) % 360.0 - 180.0
    b = _borders()
    fine = dict(b["fine"])
    code = _containing("fine", lon, lat)
    margin = FINE_MARGIN_KM
    if code is None:
        code, margin = _containing("coarse", lon, lat), COARSE_MARGIN_KM
        if code in fine:  # inside a coarse outline only: at sea, or in a gap of the fine one
            shores = [
                (hit[0], c)
                for c, rings in b["fine"]
                if (hit := _nearest(lon, lat, rings, COARSE_MARGIN_KM))
            ]
            code = min(shores)[1] if shores else None
    own_rings = fine.get(code) or dict(b["coarse"]).get(code, [])
    near: list[tuple[float, float, str]] = []
    # Neighbours: the fine outline where there is one, else the coarse one.
    for other, rings in [*b["fine"], *(p for p in b["coarse"] if p[0] not in fine)]:
        if other == code:
            continue
        # Outlines have no holes: a country around an enclave starts at the enclave's edge,
        # or at a piece of its own inside the enclave.
        apart = [r for r in rings if code is None or not _inside(lon, lat, r)]
        if hit := _nearest(
            lon, lat, rings if len(apart) == len(rings) else [*own_rings, *apart], SEARCH_KM
        ):
            near.append((*hit, other))
    near.sort()
    # Within the outline's own error of its border, the neighbours count as well. A coarse
    # neighbour that is near does not, while the fine outline of `code` says it is not at its
    # edge. A fine one does: the outline around an enclave does not show it as an edge.
    sure = margin == FINE_MARGIN_KM and not _nearest(lon, lat, own_rings, margin)
    also = tuple(
        c
        for km, _brg, c in near
        if km <= (FINE_MARGIN_KM if c in fine else 0.0 if sure else COARSE_MARGIN_KM)
    )
    if code is None and also:
        code, also = also[0], also[1:]
    names = b["names"]
    area = _part(code, lon, lat)
    return Where(
        code=code,
        name=names.get(code, code) if code else NOWHERE,
        area=area,
        also=also,
        borders=tuple(
            Border(c, names.get(c, c), round(km, 2), round(brg) % 360)
            for km, brg, c in near[:MAX_BORDERS]
            if c != code
        ),
        areas=_parts_near(code, area, lat, lon) if code else (),
    )
