"""The covered space of the 3D reception map as a file: for a 3D printer (STL), or
for Blender and other 3D programs (glTF 2.0 as one .glb file).

The body is the one that the panel draws (static/reachshape.js): for every height how
far aircraft are heard in 36 directions, smoothed between them, with the lowest line
of sight as its floor and a hole where the antenna is deaf overhead.

A printer needs more than a picture. The body is wide at the top and narrow at the
antenna, so nearly all of it would hang in the air. It is printed on its head
instead: the flat top slice lies on the bed, everything leans out by 45 degrees at
most, and above the antenna follows a neck with a round foot. Turned over, the print
stands on that foot, whose notch points north. For the flat top the curve of the
Earth is taken off: a height above the sea is the same everywhere on the print.

Neither file holds a position, a name or an address. The terrain in the .glb gives
the place away, so it is put in only when somebody asks for it.

Pure Python with struct and array.

    GET  /api/reception/solid?format=stl&shape=half&size=120&days=30&..
    GET  /api/reception/solid?format=glb&stretch=12&terrain=false&days=30&..
"""

from __future__ import annotations

import array
import base64
import contextlib
import json
import math
import struct
import sys
import time
from collections.abc import Callable, Iterable
from typing import Any

from .reach3d import KINDS, KR_KM
from .reachparts import Part

SHAPES = {
    "far": ("Furthest heard", "#2a78d6", 0.15),
    "half": ("Heard half of the time", "#2a78d6", 0.2),
    "most": ("Heard 9 times of 10", "#154a8c", 0.26),
}  # the colours of the panel in its light theme
AROUND = 144  # corners of a ring, every 2.5 degrees
STEP = 360 / AROUND
SIZES_MM = (40.0, 400.0)
MOST_STRETCH = 60.0
NO_HEIGHT = -32768  # of sdrdsp.propagation.land

# What a printer with the usual 0.4 mm nozzle can do, in mm.
PLATE = 1.2  # the rim of the top slice
EDGE = 0.8  # the thinnest edge of the body
THIN = 1.2  # and the narrowest part of its outline
DISC = 2.4  # the foot
WALL = 2.0  # between the hole overhead and the outside
HOLE = 1.5  # radius of the smallest hole that is made
LOWEST_MM = 10.0  # height of the body

Ring = list[tuple[float, float]]  # (radius, height) in every direction
Point = tuple[float, float, float]


def smooth(row: list[float], deg: float) -> float:
    """Between the middles of the directions, without corners (Catmull-Rom), as
    reachshape.js does it."""
    n = len(row)
    x = deg / 360 * n - 0.5
    i = math.floor(x)
    t = x - i
    a, b, c, d = (row[(i + k) % n] for k in (-1, 0, 1, 2))
    v = b + 0.5 * t * (c - a + t * (2 * a - 5 * b + 4 * c - d + t * (3 * (b - c) + d - a)))
    return max(0.0, min(b, c) * 0.94, min(v, max(b, c) * 1.06))


def drop(km: float) -> float:
    """How far the Earth bends away below a straight radio ray, km."""
    return km * km / (2 * KR_KM)


def at(i: int, r: float, z: float) -> Point:
    """East, north, up."""
    a = math.radians(i * STEP)
    return math.sin(a) * r, math.cos(a) * r, z


# ---------------------------------------------------------------- for the printer


def _tamed(row: list[float], give: float) -> list[float]:
    """Without spikes that only one direction has: they would be thin as a needle."""
    n = len(row)
    return [min(v, 1.3 * max(row[i - 1], row[(i + 1) % n]) + give) for i, v in enumerate(row)]


def _wide(ring: Ring, core: float) -> Ring:
    """No part of an outline is narrower than THIN: what stands out further goes down
    to the widest stretch around it that is wide enough, even near the core."""
    n = math.ceil(THIN / (core * math.radians(STEP))) + 1  # corners
    lowest = [min(ring[(i + k) % AROUND][0] for k in range(n)) for i in range(AROUND)]
    return [
        (min(r, 0.9 + max(lowest[i - k] for k in range(n))), z) for i, (r, z) in enumerate(ring)
    ]


def _leaning(rings: list[Ring]) -> list[Ring]:
    """From the lowest slice up: none is smaller than the one below by more than its
    height, or on its head it would lean out by more than 45 degrees. A dent that few
    aircraft left at one height is filled that way."""
    out = [rings[0]]
    for ring in rings[1:]:
        below = out[-1]
        out.append(
            [(max(r, r0 - (z - z0)), z) for (r, z), (r0, z0) in zip(ring, below, strict=True)]
        )
    return out


def _hole(inner: list[list[float]], outer: list[Ring], s: float,
          floor: Callable[[float], float]) -> list[Ring]:  # fmt: skip
    """The hole overhead from the top slice down, as rings; none where it is too
    small to print. It narrows by 45 degrees at most, and ends in a point."""
    deep: list[Ring] = []
    for row, ring in zip(reversed(inner), reversed(outer), strict=True):
        there = [s * km for km in row if km > 0]
        if len(there) < len(row) * 2 / 3 or sum(there) / len(there) < HOLE:
            break
        deep.append([(s * smooth(row, i * STEP), z) for i, (_, z) in enumerate(ring)])
    # A wall stays around it: the outside in these and the next slices, and to both sides.
    core = min(r for ring in outer for r, _ in ring)
    side = math.ceil(WALL / (core * math.radians(STEP)))
    near = [[min(ring[(i + k) % AROUND][0] for k in range(-side, side + 1)) for i in range(AROUND)]
            for ring in outer]  # fmt: skip
    room = [[min(rows) - WALL for rows in zip(*near[max(0, j - 1) : j + 2], strict=True)]
            for j in range(len(near))]  # fmt: skip
    while deep:
        rings: list[Ring] = []
        for ring, most in zip(reversed(deep), room[len(room) - len(deep) :], strict=True):
            if rings:
                most = [
                    min(m, r + ring[0][1] - z) for m, (r, z) in zip(most, rings[-1], strict=True)
                ]
            rings.append([(max(0.3, min(r, m)), z) for (r, z), m in zip(ring, most, strict=True)])
        z, wide = rings[0][0][1], max(r for r, _ in rings[0])
        if z - wide > floor(wide):
            return rings[::-1]
        deep.pop()  # it would cut the bowl or the neck: a slice less
    return []


class Print:
    """The body in mm, upright, with its foot. `rings` run from the foot over the
    outside to the top, and down again into the hole when there is one."""

    def __init__(self, shape: dict, heights: list[float], base_m: float, skyline: list,
                 size: float, stretch: float = 0.0):  # fmt: skip
        self.size = size
        # Slices at whose height nothing is heard anywhere are no part of it.
        kept = [k for k, row in enumerate(shape["outer"]) if max(row) >= 1.0]
        if not kept:
            raise ValueError("nothing is heard")
        outer = [shape["outer"][k] for k in kept]
        inner = [shape["inner"][k] for k in kept]
        up = [max(0.1, (heights[k] - base_m) / 1000) for k in kept]
        slope = [math.tan(math.radians(skyline[round(i * STEP) % 360][0])) for i in range(AROUND)]
        s = size / (2 * max(map(max, outer)))
        for _ in range(4):  # what is cleaned up in mm changes the width a little
            self._make(outer, inner, up, slope, s, stretch)
            s *= size / self.width
        self.points, self.triangles = self._mesh()

    def _make(self, outer: list, inner: list, up: list[float], slope: list[float], s: float,
              stretch: float) -> None:  # fmt: skip
        size = self.size
        tall = stretch * s * up[-1] if stretch else 0.3 * size
        v = max(LOWEST_MM, min(0.6 * size, tall)) / up[-1]  # mm per km of height
        self.km_per_mm, self.m_per_mm, self.stretch = 1 / s, 1000 / v, v / s
        neck = max(4.0, 0.04 * size)
        core = neck + 1.0
        slices = [
            _wide([(max(core, s * smooth(row, i * STEP)), v * h) for i in range(AROUND)], core)
            for row, h in zip((_tamed(r, 2 / s) for r in outer), up, strict=True)
        ]
        low = v * up[0] - EDGE

        def floor(i: int, r: float) -> float:  # the lowest line of sight, over a flat Earth
            return min(low, v * (slope[i] * r / s + drop(r / s)))

        # A rim of full height at the top: it lies on the bed.
        top = v * up[-1]
        rim = top - min(PLATE, 0.5 * v * (up[-1] - up[-2]) if len(up) > 1 else PLATE)
        slices[-1:] = [[(r, rim) for r, _ in slices[-1]]]
        slices = _leaning(slices)
        slices.append([(r, top) for r, _ in slices[-1]])
        bowl = [
            [(r, floor(i, r)) for i, (r, _) in enumerate(ring)]
            for ring in (
                [(neck + (r - neck) * t, 0.0) for r, _ in slices[0]] for t in (0, 1 / 3, 2 / 3, 1)
            )
        ]
        body = [*bowl, *slices]
        # The foot: wide enough for a body that hangs to one side.
        x, y = _balance(body)
        foot = min(0.45 * size, max(0.18 * size, 1.3 * math.hypot(x, y) + 0.05 * size))
        near = min(floor(i, r) for i in range(AROUND) for r in (neck, (neck + foot) / 2, foot + 2))
        lowest = min(z for ring in bowl for _, z in ring)
        start = min(near - 1.0, lowest - 2.0 + foot - neck)
        disc = [foot - max(0.0, 0.25 * foot * (1 - min(i, AROUND - i) / 3)) for i in range(AROUND)]
        plate = start - (foot - neck)
        stand = [
            [(r, plate - DISC) for r in disc],
            [(r, plate) for r in disc],
            [(neck, start)] * AROUND,
        ]
        self.rings = [*stand, *body]

        def deep(r: float) -> float:  # as far down as a hole of that radius may go
            return WALL + max(floor(i, q) for i in range(AROUND) for q in (neck, r / 2, r + WALL))

        self.hole = _hole(inner, slices[: len(inner) - 1] + slices[-1:], s, deep)
        self.foot, self.neck = foot, neck
        flat = [at(i, r, z) for ring in slices for i, (r, z) in enumerate(ring)]
        self.width = max(max(p[k] for p in flat) - min(p[k] for p in flat) for k in (0, 1))

    def _mesh(self) -> tuple[list[Point], list[tuple[int, int, int]]]:
        """Lying on its head, as it is printed: north stays, up is down, the bed is 0."""
        rings = [*self.rings, *self.hole]
        top = self.rings[-1][0][1]
        first, last = rings[0][0][1], rings[-1][0][1]
        if self.hole:
            last -= max(r for r, _ in rings[-1])
        points = [at(i, r, z) for ring in rings for i, (r, z) in enumerate(ring)]
        points += [(0.0, 0.0, first), (0.0, 0.0, last)]
        points = [(round(-x, 4) + 0.0, round(y, 4), round(top - z, 4)) for x, y, z in points]
        return points, _closed(len(rings))


def _closed(rings: int) -> list[tuple[int, int, int]]:
    """Triangles over a pile of rings, whose two ends close in one point each (the
    last two points): seen from outside they turn to the left."""
    out = []
    first, last = rings * AROUND, rings * AROUND + 1
    for i in range(AROUND):
        k = (i + 1) % AROUND
        out.append((first, i, k))
        for j in range(rings - 1):
            a, b = j * AROUND, (j + 1) * AROUND
            out += [(a + i, b + i, b + k), (a + i, b + k, a + k)]
        out.append(((rings - 1) * AROUND + i, last, (rings - 1) * AROUND + k))
    return out


def _balance(rings: list[Ring]) -> tuple[float, float]:
    """East and north of its centre of mass, by the volume under every facet."""
    points = [at(i, r, z) for ring in rings for i, (r, z) in enumerate(ring)]
    points += [(0.0, 0.0, rings[0][0][1]), (0.0, 0.0, rings[-1][0][1])]
    volume = x = y = 0.0
    for a, b, c in _closed(len(rings)):
        p, q, r = points[a], points[b], points[c]
        one = _dot(p, _cross(q, r))
        volume += one
        x += one * (p[0] + q[0] + r[0]) / 4
        y += one * (p[1] + q[1] + r[1]) / 4
    return x / volume, y / volume


def _cross(a: Point, b: Point) -> Point:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a: Point, b: Point) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def stl(points: list[Point], triangles: Iterable[tuple[int, int, int]], header: str) -> bytes:
    """Binary STL. Its first word must not be "solid": that marks a text file."""
    out = [header.encode("ascii", "replace")[:80].ljust(80)]
    facets = []
    for tri in triangles:
        p, q, r = (points[k] for k in tri)
        m = _cross(tuple(b - a for a, b in zip(p, q, strict=True)),
                   tuple(b - a for a, b in zip(p, r, strict=True)))  # fmt: skip
        size = math.sqrt(_dot(m, m)) or 1.0
        facets.append(struct.pack("<12fH", *(v / size for v in m), *p, *q, *r, 0))
    out.append(struct.pack("<I", len(facets)))
    return b"".join(out + facets)


# ---------------------------------------------------------------- for Blender


class Glb:
    """One binary glTF 2.0 file: meshes with one material each."""

    def __init__(self) -> None:
        self.data = bytearray()
        self.doc: dict[str, Any] = {
            "asset": {"version": "2.0", "generator": "sdrbox"},
            "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [], "meshes": [], "materials": [],
            "accessors": [], "bufferViews": [], "buffers": [],
        }  # fmt: skip

    def _view(self, values: array.array, target: int) -> int:
        if sys.byteorder == "big":
            values = array.array(values.typecode, values)
            values.byteswap()
        view = {"buffer": 0, "byteOffset": len(self.data), "byteLength": len(values) * values.itemsize,
                "target": target}  # fmt: skip
        self.data += values.tobytes()
        self.data += bytes(-len(self.data) % 4)
        self.doc["bufferViews"].append(view)
        return len(self.doc["bufferViews"]) - 1

    def mesh(self, name: str, points: list[Point], triangles: list[tuple[int, int, int]],
             colour: str, alpha: float = 1.0) -> int:  # fmt: skip
        """`points` are east, north, up; glTF wants up in y, and north is -z then.
        Returns the number of its node."""
        used = sorted({k for tri in triangles for k in tri})
        where = {k: i for i, k in enumerate(used)}
        flat = array.array("f", [v for k in used for v in _gl(points[k])])
        corners = array.array(
            "H" if len(used) < 65535 else "I", [where[k] for t in triangles for k in t]
        )
        doc = self.doc
        doc["accessors"] += [
            {"bufferView": self._view(flat, 34962), "componentType": 5126, "count": len(used),
             "type": "VEC3", "min": [min(flat[k::3]) for k in range(3)],
             "max": [max(flat[k::3]) for k in range(3)]},
            {"bufferView": self._view(corners, 34963), "count": len(corners), "type": "SCALAR",
             "componentType": 5123 if corners.typecode == "H" else 5125},
        ]  # fmt: skip
        material = {
            "name": name,
            "pbrMetallicRoughness": {"baseColorFactor": [*_linear(colour), alpha],
                                     "metallicFactor": 0.0, "roughnessFactor": 0.9},
            "doubleSided": True,
        }  # fmt: skip
        if alpha < 1:
            material["alphaMode"] = "BLEND"
        doc["materials"].append(material)
        n = len(doc["accessors"])
        doc["meshes"].append({"name": name, "primitives": [
            {"attributes": {"POSITION": n - 2}, "indices": n - 1, "material": len(doc["materials"]) - 1}
        ]})  # fmt: skip
        doc["nodes"].append({"name": name, "mesh": len(doc["meshes"]) - 1})
        return len(doc["nodes"]) - 1

    def file(self) -> bytes:
        self.doc["buffers"] = [{"byteLength": len(self.data)}]
        text = json.dumps(self.doc, separators=(",", ":"), ensure_ascii=True).encode()
        text += b" " * (-len(text) % 4)
        return b"".join(
            (
                struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(text) + 8 + len(self.data)),
                struct.pack("<I4s", len(text), b"JSON"),
                text,
                struct.pack("<I4s", len(self.data), b"BIN\0"),
                bytes(self.data),
            )
        )


def _gl(p: Point) -> Point:
    return p[0], p[2], -p[1]


def _linear(colour: str) -> list[float]:
    """#rrggbb as glTF wants it: light, not the numbers of a screen."""
    parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    return [round(v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4, 4) for v in parts]


def shell(shape: dict, heights: list[float], base_m: float, skyline: list) -> tuple:
    """(points in km, triangles) of one body as the panel draws it, with the Earth
    bent away under it, so that a radio ray is a straight line."""

    def ring(row: list[float], h: float) -> list[Point]:
        out = []
        for i in range(AROUND):
            km = smooth(row, i * STEP)
            z = (h - base_m) / 1000 - drop(km)
            out.append(at(i, km, z) if km >= 0.5 else (0.0, 0.0, 0.0))
        return out

    slices = [ring(row, h) for row, h in zip(shape["outer"], heights, strict=True)]
    foot = []
    for i, p in enumerate(slices[0]):
        km = math.hypot(p[0], p[1])
        slope = math.tan(math.radians(skyline[round(i * STEP) % 360][0]))
        foot.append((p[0], p[1], min(p[2], slope * km)))
    rings = [[(0.0, 0.0, 0.0)] * AROUND, foot, *slices]
    rows, last = (shape["outer"][-1], shape["inner"][-1]), heights[-1]
    if max(rows[0]) >= 0.5:
        for m in range(1, 6):  # the lid bends down with the Earth
            lid = []
            for i in range(AROUND):
                a, b = (smooth(row, i * STEP) for row in rows)
                km = a + (b - a) * m / 5
                there = a >= 0.5
                lid.append(
                    at(i, km, (last - base_m) / 1000 - drop(km)) if there else (0.0, 0.0, 0.0)
                )
            rings.append(lid)
        if any(v > 0 for row in shape["inner"] for v in row):  # the hole overhead
            for row, h in zip(reversed(shape["inner"][:-1]), reversed(heights[:-1]), strict=True):
                rings.append(ring(row, h))
    points: list[Point] = []
    known: dict[Point, int] = {}
    place = []
    for p in (p for r in rings for p in r):  # equal corners once, or flat ones stay
        p = tuple(round(v, 4) + 0.0 for v in p)
        if p not in known:
            known[p] = len(points)
            points.append(p)
        place.append(known[p])
    triangles = []
    for j in range(len(rings) - 1):
        for i in range(AROUND):
            k = (i + 1) % AROUND
            a, b = j * AROUND, (j + 1) * AROUND
            for tri in ((a + i, b + i, b + k), (a + i, b + k, a + k)):
                t = tuple(place[c] for c in tri)
                if len(set(t)) == 3:
                    triangles.append(t)
    return points, triangles


def _sheet(points: list[Point], known: list[bool], cols: int, round_: bool) -> list[tuple]:
    """Triangles over rows of points, seen from above; none where a height is missing."""
    out = []
    for a in range(len(points) - cols):
        k = a + 1 if (a + 1) % cols else a + 1 - cols
        if k < a and not round_:
            continue
        if known[a] and known[k] and known[a + cols] and known[k + cols]:
            out += [(a, a + cols, k + cols), (a, k + cols, k)]
    return out


def land(relief: dict, eye_m: float) -> tuple:
    """(points in km, triangles) of the terrain within 50 km, as reception-site has it."""
    n, radius, heights = relief["cells"], relief["radius_km"], relief["heights"]
    points = []
    for k, h in enumerate(heights):
        x, y = (2 * (k % n) / (n - 1) - 1) * radius, (1 - 2 * (k // n) / (n - 1)) * radius
        points.append((x, y, ((h or 0.0) - eye_m) / 1000 - drop(math.hypot(x, y))))
    return points, _sheet(points, [h is not None for h in heights], n, False)


def wide_land(got: dict, eye_m: float) -> tuple:
    """The same out to 200 km, from the rings of sdrdsp.propagation.land: every second
    ring and every second degree, which keeps the file under 1 MB."""
    heights = array.array("h", base64.b64decode(got["heights"]))
    if sys.byteorder == "big":
        heights.byteswap()
    turns, ring_km = got["azimuths"], got["ring_m"] / 1000
    grow = math.log1p(got["radius_km"] / ring_km) / (got["rings"] - 1)
    every, cols = turns // 180, 180
    points, known = [], []
    for ring in range(got["rings"] - 1, -1, -2):  # from the rim to the antenna
        km = ring_km * math.expm1(grow * ring)
        for i in range(cols):
            h, a = heights[ring * turns + i * every], math.radians(i * 360 / cols)
            known.append(h != NO_HEIGHT)
            points.append((math.sin(a) * km, math.cos(a) * km, (h - eye_m) / 1000 - drop(km)))
    return points, _sheet(points, known, cols, True)


def north(km: float) -> tuple:
    """An arrow on the ground, with the letter N behind its tip."""
    w = 0.012 * km
    flat = [
        (-w, 0),
        (w, 0),
        (w, 0.9 * km),
        (-w, 0.9 * km),
        (-3 * w, 0.9 * km),
        (3 * w, 0.9 * km),
        (0, km),
    ]
    triangles = [(0, 1, 2), (0, 2, 3), (4, 5, 6)]
    a, b, y0, y1 = -2.5 * w, 2.5 * w, 1.03 * km, 1.11 * km
    for bar in (
        [(a - w, y0), (a, y0), (a, y1), (a - w, y1)],
        [(b, y0), (b + w, y0), (b + w, y1), (b, y1)],
        [(b - w / 2, y0), (b + w / 2, y0), (a + w / 2, y1), (a - w / 2, y1)],
    ):
        k = len(flat)
        flat += bar
        triangles += [(k, k + 1, k + 2), (k, k + 2, k + 3)]
    return [(x, y, 0.0) for x, y in flat], triangles


# ---------------------------------------------------------------- the part


class Solid(Part):
    name = "solid"

    def _body(self, days: int, kind: str | None, device: str | None, setup: int | None) -> tuple:
        from .reception import ReceptionError

        got = self.engine.answer(days, kind, device, setup)
        space = self.engine.space(days, kind, device, setup)
        if not space["far"] or not any(map(max, space["far"]["outer"])):
            raise ReceptionError("There is no covered space yet: too few aircraft were heard.")
        shapes = {"far": space["far"], **((space["missed"] or {}).get("shapes") or {})}
        return got, {k: shapes[k] for k in SHAPES if k in shapes}, space["heights"]

    def printed(self, shape: str = "half", size: float = 120.0, stretch: float = 0.0,
                days: int = 30, kind: str | None = None, device: str | None = None,
                setup: int | None = None) -> tuple[bytes, str]:  # fmt: skip
        """(file, name) for a 3D printer. stretch=0: as tall as looks good."""
        from .reception import ReceptionError

        got, shapes, heights = self._body(days, kind, device, setup)
        if shape not in shapes:
            raise ReceptionError(
                "Too few aircraft so far to say how often they are heard. The furthest reach works."
            )
        # In steps of 100 m: the height of the antenna above the sea is nobody's business.
        base = 100.0 * round((got["ground_m"] + got["antenna_m"]) / 100)
        try:
            body = Print(shapes[shape], heights, base, got["skyline"], size, stretch)
        except ValueError:
            raise ReceptionError("Nothing is heard that often anywhere.") from None
        about = (f"sdrbox: 1 mm = {body.km_per_mm:.2f} km, up {body.m_per_mm:.0f} m "
                 f"(x{body.stretch:.1f}), on its head")  # fmt: skip
        return stl(body.points, body.triangles, about), f"{shape}-{size:g}mm"

    def scene(self, stretch: float = 0.0, terrain: bool = False, days: int = 30,
              kind: str | None = None, device: str | None = None,
              setup: int | None = None) -> tuple[bytes, str]:  # fmt: skip
        """(file, name) for Blender: the bodies inside each other, and north."""

        got, shapes, heights = self._body(days, kind, device, setup)
        eye = got["ground_m"] + got["antenna_m"]
        ground = self._land(got, eye) if terrain else None
        base = eye if terrain else 100.0 * round(eye / 100)
        out = Glb()
        reach = max(map(max, shapes["far"]["outer"]))
        by = round(stretch or max(1.0, min(30.0, 330 * reach / max(100.0, heights[-1] - base))), 1)
        out.doc["nodes"].append(
            {"name": f"1 m is 100 km, heights x{by:g}", "scale": [0.01, round(0.01 * by, 4), 0.01],
             "children": []}
        )  # fmt: skip
        children = out.doc["nodes"][0]["children"]
        for name, shape in shapes.items():
            points, triangles = shell(shape, heights, base, got["skyline"])
            if triangles:
                children.append(out.mesh(SHAPES[name][0], points, triangles, *SHAPES[name][1:]))
        children.append(out.mesh("North", *north(1.08 * reach), "#1d2330"))
        if ground:
            children.append(out.mesh("Terrain", *ground, "#cfc9b6"))
            out.doc["asset"]["copyright"] = (
                "Terrain: made up" if got["demo"] else
                "Terrain (c) DLR e.V. 2010-2014 and (c) Airbus Defence and Space GmbH 2014-2018, "
                "provided under COPERNICUS by the European Union and ESA; all rights reserved"
            )  # fmt: skip
        return out.file(), "with-terrain" if ground else "space"

    def _land(self, got: dict, eye: float) -> tuple:
        """The terrain as the panel draws it, 200 km or 50 km around."""
        from .invent import PanelError
        from .reception import ReceptionError

        site = self.engine.site()
        if not site["relief"] or site["home"] != got["home"]:
            raise ReceptionError(site["note"] or "No terrain tiles for this place.")
        with contextlib.suppress(ReceptionError, PanelError, KeyError, ValueError):
            wide = self.engine.land(got["antenna_m"], 10.0)
            if wide["heights"]:
                ground = wide_land(wide, eye)
                if ground[1]:
                    return ground
        return land(site["relief"], eye)

    def routes(self, app: Any, ask: Callable) -> None:
        from fastapi import HTTPException, Query, Response

        @app.get("/api/reception/solid")
        async def solid(
            format: str = "stl",
            shape: str = "half",
            size: float = Query(120.0, ge=SIZES_MM[0], le=SIZES_MM[1]),
            stretch: float = Query(0.0, ge=0.0, le=MOST_STRETCH),
            terrain: bool = False,
            days: int = Query(30, ge=0, le=3650),
            kind: str | None = None,
            device: str | None = Query(None, max_length=80),
            setup: int | None = None,
        ):
            if format not in ("stl", "glb") or shape not in SHAPES:
                raise HTTPException(400, f"format: stl or glb; shape: {', '.join(SHAPES)}")
            if kind and kind not in KINDS:
                raise HTTPException(400, f"kind must be one of {', '.join(KINDS)}")
            asked = (days, kind or None, device or None, setup)
            if format == "stl":
                data, name = await ask(self.printed, shape, size, stretch, *asked)
            else:
                data, name = await ask(self.scene, stretch, terrain, *asked)
            day = time.strftime("%Y-%m-%d")
            return Response(
                data,
                media_type="model/stl" if format == "stl" else "model/gltf-binary",
                headers={
                    "Content-Disposition": f'attachment; filename="reception-3d-{name}-{day}.{format}"',
                    "Cache-Control": "no-store",
                },
            )
