"""The outline of a substation or a solar plant from OpenStreetMap.

Emission limits count from the fence, so the RF map measures the distance to the
outline and not to the middle. An outline is a list of closed or joining lines,
[[[lat, lon], ...], ...]. It keeps at most MAX_POINTS points: small bends go
first, and a plant of too many parts gets one hull around all of them.
"""

from __future__ import annotations

import math

MAX_POINTS = 64
MAX_TRACED = 5000  # points looked at one by one; a longer outline gets its hull
SMALL_M = 20.0  # across: such a kiosk is as good as a point, 15 m and more away
KEEP_M = 5.0  # bends smaller than this go. More where that leaves too many points,
MOST_M = 40.0  # up to this


def _positions(geometry) -> list[tuple[float, float]]:
    # Overpass writes null for a point outside a requested box.
    return [(float(p["lat"]), float(p["lon"])) for p in geometry or [] if p]


def _parts(el: dict) -> list[list[tuple[float, float]]]:
    if el.get("geometry"):
        ring = _positions(el["geometry"])
        return [ring if ring[:1] == ring[-1:] else ring + ring[:1]]
    ways = [m for m in el.get("members") or [] if m.get("type") == "way" and m.get("geometry")]
    # A plant mapped as a site may list its panels beside its fence.
    edge = [m for m in ways if m.get("role") in ("outer", "inner", "perimeter")]
    return [_positions(m["geometry"]) for m in edge or ways]


def _across(parts) -> float:
    lats, lons = ([p[i] for part in parts for p in part] for i in (0, 1))
    if not lats:
        return 0.0
    east = (max(lons) - min(lons)) * math.cos(math.radians(lats[0]))
    return 111_320.0 * math.hypot(max(lats) - min(lats), east)


def _off(p, a, b) -> float:
    """Distance of p from the segment a to b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = dx * dx + dy * dy
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length if length else 0.0
    t = min(1.0, max(0.0, t))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _straighten(line: list, tolerance: float) -> list:
    """Douglas and Peucker: only the points that the line needs to stay within tolerance."""
    keep = {0, len(line) - 1}
    todo = [(0, len(line) - 1)]
    while todo:
        first, last = todo.pop()
        if last - first < 2:
            continue
        far, at = max((_off(line[i], line[first], line[last]), i) for i in range(first + 1, last))
        if far > tolerance:
            keep.add(at)
            todo += [(first, at), (at, last)]
    return [line[i] for i in sorted(keep)]


def _hull(points: list) -> list:
    """The convex ring around all points."""
    points = sorted(set(points))
    ring: list = []
    for run in (points, points[::-1]):
        start = len(ring)
        for p in run:
            while len(ring) - start >= 2:
                (ax, ay), (bx, by) = ring[-2:]
                if (bx - ax) * (p[1] - ay) - (by - ay) * (p[0] - ax) > 0:
                    break
                ring.pop()
            ring.append(p)
        ring.pop()
    return ring + ring[:1]


def outline(el: dict) -> list[list[list[float]]] | None:
    """The outline of a mapped element, None for a point, a small one or an unknown one."""
    parts = [p for p in _parts(el) if len(p) > 1]
    if _across(parts) < SMALL_M:
        return None
    lat0, lon0 = parts[0][0]
    kx, ky = 111_320.0 * math.cos(math.radians(lat0)), 110_574.0
    flat = [[((lon - lon0) * kx, (lat - lat0) * ky) for lat, lon in part] for part in parts]
    size = sum(map(len, flat))
    if size > MAX_TRACED:
        flat = [_hull([p for part in flat for p in part])]
    kept, tolerance = flat, KEEP_M
    while size > MAX_POINTS // 4 and tolerance <= MOST_M:
        kept = [_straighten(part, tolerance) for part in flat]
        if sum(map(len, kept)) <= MAX_POINTS:
            break
        tolerance *= 2
    while sum(map(len, kept)) > MAX_POINTS:
        kept = [_straighten(_hull([p for part in flat for p in part]), tolerance)]
        tolerance *= 2
    return [[[lat0 + y / ky, lon0 + x / kx] for x, y in part] for part in kept]


def only_a_point(el: dict) -> bool:
    """Whether the outline exists in OpenStreetMap and is missing in this data: large
    areas mapped as relations came without one before December 2026, and files made
    elsewhere may hold the middles only."""
    if el.get("type") not in ("way", "relation") or any(len(p) > 1 for p in _parts(el)):
        return False
    b = el.get("bounds")
    corners = b and [[(b["minlat"], b["minlon"]), (b["maxlat"], b["maxlon"])]]
    return not corners or _across(corners) >= SMALL_M
