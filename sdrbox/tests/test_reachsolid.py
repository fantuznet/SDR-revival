"""The covered space as a file for a 3D printer and for Blender (reachsolid.py)."""

import json
import math
import random
import struct

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.reachsolid import AROUND, DISC, EDGE, PLATE, Print, Solid, shell, smooth
from sdrbox.store import Store
from test_reception import Terrain, box

from sdrbox import coverage, reception

HEIGHTS = [1000, 1500, 2000, 3000, 4000, 5000, 6500, 8000, 9500, 11_000, 12_000]
FLAT = [[-0.05, 9.0]] * 360


def reach(km, deaf=0.0, heights=HEIGHTS):
    """A body of an antenna 500 m above the sea; `km(direction, height)`."""
    return {
        "outer": [[km(10 * a + 5, h) for a in range(36)] for h in heights],
        "inner": [[deaf * (h - 500) / 1000] * 36 for h in heights],
    }


def bowl(deg, h):
    """As far as an even antenna sees over flat ground, less far to the south."""
    return min(330, coverage.horizon_km(10, h - 500)) * (0.45 if 150 < deg < 230 else 1.0)


def wild(seed):
    """Nothing smooth: spikes, dents, directions and heights without anything."""
    rng = random.Random(seed)
    top = rng.choice((60, 200, 400))
    shape = reach(lambda deg, h: rng.choice((0, 0.2, 0.5, 1, 1)) * rng.uniform(5, top))
    shape["inner"] = [[rng.choice((0, 0.5, 1)) * rng.uniform(0, 0.4 * top)] * 36 for _ in HEIGHTS]
    line = [[rng.uniform(-1.5, 9), 20.0] for _ in range(36)]
    return shape, [line[a // 10] for a in range(360)]


def read_stl(data):
    count = struct.unpack_from("<I", data, 80)[0]
    assert len(data) == 84 + 50 * count and not data.startswith(b"solid")
    rows = [struct.unpack_from("<12fH", data, 84 + 50 * k) for k in range(count)]
    return [(r[:3], (r[3:6], r[6:9], r[9:12])) for r in rows]


def volume(tris):
    out = 0.0
    for p, q, r in tris:
        out += (p[0] * (q[1] * r[2] - q[2] * r[1]) - p[1] * (q[0] * r[2] - q[2] * r[0])
                + p[2] * (q[0] * r[1] - q[1] * r[0])) / 6  # fmt: skip
    return out


def through(tris, x, y):
    """Where a vertical line enters and leaves the solid: [(z, +1 or -1)]."""
    out = []
    for p, q, r in tris:
        d = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        if abs(d) < 1e-9:
            continue
        a = ((x - p[0]) * (r[1] - p[1]) - (y - p[1]) * (r[0] - p[0])) / d
        b = ((q[0] - p[0]) * (y - p[1]) - (q[1] - p[1]) * (x - p[0])) / d
        if a >= 0 and b >= 0 and a + b <= 1:
            out.append((p[2] + a * (q[2] - p[2]) + b * (r[2] - p[2]), 1 if d < 0 else -1))
    return sorted(out)


def printable(solid):
    """What every file for a printer must be. Returns its triangles."""
    from sdrbox.reachsolid import stl

    facets = read_stl(stl(solid.points, solid.triangles, "sdrbox"))
    tris = [t for _, t in facets]
    edges = {}
    for a, b, c in tris:
        assert len({a, b, c}) == 3
        for edge in ((a, b), (b, c), (c, a)):
            edges[edge] = edges.get(edge, 0) + 1
    # Watertight: every edge once in each direction, by the numbers in the file.
    assert set(edges.values()) == {1} and all((b, a) in edges for a, b in edges)
    assert volume(tris) > 0  # turned to the outside
    low = min(p[2] for t in tris for p in t)
    assert low == 0
    for n, t in facets:
        assert math.hypot(*n) == pytest.approx(1, abs=1e-5)
        if any(p[2] > 0 for p in t):  # not on the bed: leans out by 45 degrees at most
            assert n[2] > -0.7072 - 2e-3
        else:
            assert n[2] == -1
    # The top slice lies on the bed, the whole outline of it for the height of the rim.
    x, y, z = ([p[k] for t in tris for p in t] for k in range(3))
    assert max(max(x) - min(x), max(y) - min(y)) == pytest.approx(solid.size, rel=0.01)
    assert max(z) < 1.05 * solid.size
    # It stands on its foot when it is turned over.
    mass = [0.0, 0.0]
    for t in tris:
        one = volume([t])
        for k in (0, 1):
            mass[k] += one * sum(p[k] for p in t) / 4
    assert math.hypot(*mass) / volume(tris) < 0.9 * solid.foot or solid.foot > 0.44 * solid.size
    return tris


def slender(solid):
    """The thinnest spike: the width of every slice 1.5 mm below its peaks."""
    thin = math.inf
    for ring in solid.rings[7:]:  # after the foot and the bowl
        for i, (r, _) in enumerate(ring):
            left = next((k for k in range(1, 73) if ring[i - k][0] < r - 1.5), 72)
            right = next((k for k in range(1, 73) if ring[(i + k) % AROUND][0] < r - 1.5), 72)
            thin = min(thin, (left + right) * math.radians(360 / AROUND) * (r - 1.5))
    return thin


@pytest.mark.parametrize("size", [60.0, 120.0, 250.0])
def test_a_print_is_watertight_and_stands(size):
    solid = Print(reach(bowl), HEIGHTS, 500.0, FLAT, size)
    tris = printable(solid)
    assert slender(solid) > 1.2 and 2 * solid.neck >= 8
    # Turned over, east is right, north is ahead and the antenna is below: no mirror image.
    up = [[(-p[0], p[1], -p[2]) for p in t] for t in tris]
    assert volume(up) == pytest.approx(volume(tris))
    top = [p for t in up for p in t if p[2] == 0]
    ahead, behind = (max(k * p[1] for p in top if abs(p[0]) < 1e-3) for k in (1, -1))
    assert behind == pytest.approx(0.45 * ahead, rel=0.01)  # less far to the south
    # The scale it tells is the scale it has.
    assert (max(p[0] for p in top) - min(p[0] for p in top)) * solid.km_per_mm == pytest.approx(
        660, rel=0.02
    )
    assert solid.stretch == pytest.approx(solid.km_per_mm * 1000 / solid.m_per_mm)
    # The notch in the foot points north.
    floor = min(p[2] for t in up for p in t)
    foot = [p for t in up for p in t if p[2] == floor and math.hypot(*p[:2]) > 1]
    notch = min(foot, key=lambda p: math.hypot(p[0], p[1]))
    assert notch[0] == 0 and 0 < notch[1] < 0.8 * solid.foot
    assert max(math.hypot(p[0], p[1]) for p in foot) == pytest.approx(solid.foot, abs=0.01)


@pytest.mark.parametrize("seed", range(12))
def test_any_body_can_be_printed(seed):
    shape, line = wild(seed)
    solid = Print(shape, HEIGHTS, 500.0, line, 120.0, stretch=(0, 3, 40)[seed % 3])
    tris = printable(solid)
    assert slender(solid) > 1.2
    # No part goes through another: a line enters and leaves in turn. What it passes is
    # thick enough, or it is an edge that gets thicker toward the axis.
    rng = random.Random(seed)
    for _ in range(25):
        x, y = rng.uniform(-50, 50), rng.uniform(-50, 50)
        hits = through(tris, x, y)
        assert [s for _, s in hits] == [1, -1] * (len(hits) // 2)
        for (a, _), (b, _) in zip(hits[::2], hits[1::2], strict=True):
            if b - a < 0.95 * min(EDGE, PLATE, DISC):
                k = 1 - 1.5 / math.hypot(x, y)
                more = [z for z, _ in through(tris, k * x, k * y)]
                assert any(
                    c - 1.5 <= (a + b) / 2 <= d + 1.5 and d - c > b - a
                    for c, d in zip(more[::2], more[1::2], strict=True)
                )


def test_a_hole_overhead_is_open_on_top_and_closed_below():
    whole = Print(reach(bowl), HEIGHTS, 500.0, FLAT, 120.0)
    solid = Print(reach(bowl, deaf=4.0), HEIGHTS, 500.0, FLAT, 120.0)
    tris = printable(solid)
    assert len(solid.hole) >= 5 and not whole.hole
    [(z0, _), (z1, _)] = through(tris, 0.013, 0.017)
    assert z0 > 15 and z1 > z0 + 10  # the bed is open there, the rest is massive
    radius = 4.0 * 11.5 / solid.km_per_mm
    assert solid.hole[0][0][0] == pytest.approx(radius, rel=0.02)
    # As small as a grain: it is left out.
    assert not Print(reach(bowl, deaf=0.5), HEIGHTS, 500.0, FLAT, 120.0).hole


def test_a_needle_and_a_dent_are_cleaned_up():
    needle = Print(reach(lambda deg, h: 300 if deg == 95 else 60), HEIGHTS, 500.0, FLAT, 100.0)
    assert slender(needle) > 1.2
    r = max(r for r, _ in needle.rings[-1])
    assert r * needle.km_per_mm < 100  # one direction alone is no reach
    # Nothing came from there at 9500 m, a lot above and below: filled for the print.
    dent = Print(reach(lambda deg, h: 5 if h == 9500 else 200), HEIGHTS, 500.0, FLAT, 100.0)
    printable(dent)
    # Heights at which nothing is heard at all are left out, and no body is no file.
    low = Print(reach(lambda deg, h: 100 if h < 5000 else 0), HEIGHTS, 500.0, FLAT, 100.0)
    assert len(low.rings) == len(whole_rings()) - 6
    with pytest.raises(ValueError, match="nothing"):
        Print(reach(lambda deg, h: 0), HEIGHTS, 500.0, FLAT, 100.0)


def whole_rings():
    return Print(reach(bowl), HEIGHTS, 500.0, FLAT, 100.0).rings


def test_smooth_is_what_the_panel_draws():
    row = [10.0] * 36
    row[9] = 100.0
    assert smooth(row, 95) == 100 and smooth(row, 5) == 10
    assert 10 <= smooth(row, 90) <= 106 and smooth([0.0] * 36, 12) == 0


# ---------------------------------------------------------------- glTF


def read_glb(data):
    """The file taken apart, with every rule of the specification it could break."""
    magic, version, length = struct.unpack_from("<4sII", data)
    assert (magic, version, length) == (b"glTF", 2, len(data)) and length % 4 == 0
    size, kind = struct.unpack_from("<I4s", data, 12)
    assert kind == b"JSON" and size % 4 == 0
    doc = json.loads(data[20 : 20 + size])
    more, kind = struct.unpack_from("<I4s", data, 20 + size)
    blob = data[28 + size :]
    assert kind == b"BIN\0" and more == len(blob) and more % 4 == 0
    assert doc["asset"]["version"] == "2.0"
    assert 0 <= more - doc["buffers"][0]["byteLength"] <= 3 and "uri" not in doc["buffers"][0]
    sizes = {5123: ("H", 2), 5125: ("I", 4), 5126: ("f", 4)}
    values = []
    for a in doc["accessors"]:
        view = doc["bufferViews"][a["bufferView"]]
        code, wide = sizes[a["componentType"]]
        n = a["count"] * {"SCALAR": 1, "VEC3": 3}[a["type"]]
        assert a["count"] > 0 and view["byteOffset"] % 4 == 0 and view["byteLength"] == n * wide
        assert view["byteOffset"] + view["byteLength"] <= len(blob)
        got = struct.unpack_from(f"<{n}{code}", blob, view["byteOffset"])
        assert all(map(math.isfinite, got))
        if a["type"] == "VEC3":
            assert view["target"] == 34962
            assert a["min"] == [min(got[k::3]) for k in range(3)]
            assert a["max"] == [max(got[k::3]) for k in range(3)]
            got = [got[k : k + 3] for k in range(0, n, 3)]
        else:
            assert view["target"] == 34963 and n % 3 == 0
        values.append(got)
    meshes = {}
    for node in doc["nodes"][1:]:
        [part] = doc["meshes"][node["mesh"]]["primitives"]
        points, corners = values[part["attributes"]["POSITION"]], values[part["indices"]]
        assert max(corners) == len(points) - 1 < 65535
        material = doc["materials"][part["material"]]
        assert all(0 <= v <= 1 for v in material["pbrMetallicRoughness"]["baseColorFactor"])
        tris = [tuple(points[c] for c in corners[k : k + 3]) for k in range(0, len(corners), 3)]
        assert all(len(set(t)) == 3 for t in tris)
        meshes[node["name"]] = (tris, material)
    top = doc["nodes"][0]
    assert doc["scenes"] == [{"nodes": [0]}] and doc["scene"] == 0
    assert sorted(top["children"]) == list(range(1, len(doc["nodes"])))  # a tree
    return doc, meshes


@pytest.fixture
def web(monkeypatch):
    engine = reception.Reception(box(demo=True), panel=Terrain(), clock=lambda: 1_798_200_000.0)
    solid = next(p for p in engine.parts if isinstance(p, Solid))
    app = FastAPI()

    async def ask(work, *a):
        from fastapi import HTTPException

        try:
            return work(*a)
        except reception.ReceptionError as exc:
            raise HTTPException(409, str(exc)) from None

    solid.routes(app, ask)
    client = TestClient(app)
    client.solid, client.engine = solid, engine
    return client


def test_the_file_for_blender(web):
    got = web.get("/api/reception/solid?format=glb&stretch=12&days=30")
    assert got.status_code == 200 and got.headers["content-type"] == "model/gltf-binary"
    assert "reception-3d-space-" in got.headers["content-disposition"]
    assert len(got.content) < 500_000
    doc, meshes = read_glb(got.content)
    names = ["Furthest heard", "Heard half of the time", "Heard 9 times of 10"]
    assert list(meshes) == [*names, "North"]
    assert doc["nodes"][0]["name"] == "1 m is 100 km, heights x12"
    assert doc["nodes"][0]["scale"] == [0.01, 0.12, 0.01]
    for name in names:
        tris, material = meshes[name]
        assert material["alphaMode"] == "BLEND" and material["doubleSided"]
        assert 0 < material["pbrMetallicRoughness"]["baseColorFactor"][3] < 0.5
        assert volume(tris) > 0
    # Up is y, north is -z: the antenna is the lowest point in the middle.
    space = web.engine.space(30)
    far = [p for t in meshes[names[0]][0] for p in t]
    assert (0, 0, 0) in far and max(p[1] for p in far) == pytest.approx(
        (space["heights"][-1] - 500) / 1000, abs=0.2
    )
    row = space["far"]["outer"][-1]
    assert max(-p[2] for p in far) == pytest.approx(
        max(smooth(r, i * 2.5) * math.cos(math.radians(i * 2.5))
            for r in space["far"]["outer"] for i in range(AROUND)), rel=0.01)  # fmt: skip
    assert max(row) > 100 and max(-p[2] for t in meshes["North"][0] for p in t) > max(row)
    assert "copyright" not in doc["asset"]


def test_no_file_tells_where_the_antenna_stands(web, monkeypatch):
    engine, solid = web.engine, web.solid
    ask = {"stl": lambda: solid.printed("half")[0], "glb": lambda: solid.scene(12.0)[0]}
    first = {k: f() for k, f in ask.items()}
    real = engine.answer

    def elsewhere(*a, **k):
        got = real(*a, **k)
        return got | {
            "home": {"lat": -33.123456, "lon": 151.654321},
            "ground_m": got["ground_m"] + 7.0,  # nor how high exactly
            "setups": [s | {"label": "Roof of Anybody, Station Road 1"} for s in got["setups"]],
        }

    monkeypatch.setattr(engine, "answer", elsewhere)
    assert {k: f() for k, f in ask.items()} == first  # to the last byte
    doc, _ = read_glb(first["glb"])
    text = json.dumps(doc) + first["stl"][:80].decode()
    for word in ("46.5", "7.0,", "rtl", "Chimney", "roof", "509", "lat", "2026"):
        assert word.lower() not in text.lower()


def test_the_terrain_only_when_somebody_asks(web):
    got = web.get("/api/reception/solid?format=glb&terrain=true")
    assert "with-terrain" in got.headers["content-disposition"]
    doc, meshes = read_glb(got.content)
    tris, material = meshes["Terrain"]
    assert "alphaMode" not in material and doc["asset"]["copyright"] == "Terrain: made up"
    # Seen from above, 50 km to every side, at the height of the ground (500 m) below
    # an antenna 9 m up.
    assert max(p[0] for t in tris for p in t) == 50 and len(tris) == 8
    near = min((p for t in tris for p in t), key=lambda p: math.hypot(p[0], p[2]))
    assert near == pytest.approx((0, -0.009, 0), abs=1e-3)
    for a, b, c in tris:
        assert (b[2] - a[2]) * (c[0] - a[0]) - (b[0] - a[0]) * (c[2] - a[2]) > 0


def test_the_wide_terrain_is_thinned_out():
    from array import array
    from base64 import b64encode

    from sdrbox.reachsolid import NO_HEIGHT, wide_land

    rings, turns = 256, 720
    heights = array("h", [1000] * (rings * turns))
    heights[255 * turns + 4] = NO_HEIGHT  # a tile that is missing at the rim
    got = {"heights": b64encode(heights.tobytes()).decode(), "rings": rings, "azimuths": turns,
           "radius_km": 200.0, "ring_m": 8000.0}  # fmt: skip
    points, tris = wide_land(got, 500.0)
    assert len(points) == 128 * 180 and len(tris) == 2 * 127 * 180 - 4
    assert math.hypot(*points[0][:2]) == pytest.approx(200, abs=0.01)
    assert points[0][2] == pytest.approx(0.5 - 200**2 / (2 * coverage.KR_M / 1000), abs=1e-3)
    assert points[45][0] > 199 and abs(points[45][1]) < 1e-9  # the 45th is east
    p, q, r = (points[k] for k in tris[0])
    assert (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]) > 0  # seen from above


def test_a_file_for_the_printer_and_what_cannot_be_made(web):
    got = web.get("/api/reception/solid?format=stl&shape=half&size=160&days=30")
    assert got.status_code == 200 and got.headers["content-type"] == "model/stl"
    assert "reception-3d-half-160mm-" in got.headers["content-disposition"]
    assert got.headers["cache-control"] == "no-store" and len(got.content) < 500_000
    facets = read_stl(got.content)
    x = [p[0] for _, t in facets for p in t]
    y = [p[1] for _, t in facets for p in t]
    assert max(max(x) - min(x), max(y) - min(y)) == pytest.approx(160, rel=0.01)
    assert b"1 mm = " in got.content[:80] and b"on its head" in got.content[:80]
    for wrong, code in (("format=obj", 400), ("shape=cube", 400), ("size=5000", 422),
                        ("size=nan", 422), ("stretch=-1", 422), ("kind=x", 400),
                        ("kind=aprs", 409)):  # fmt: skip
        assert web.get(f"/api/reception/solid?{wrong}").status_code == code
    empty = reception.Reception(box(Store(":memory:")), panel=Terrain())
    part = next(p for p in empty.parts if isinstance(p, Solid))
    with pytest.raises(reception.ReceptionError, match="too few"):
        part.printed()


def test_only_the_furthest_reach_while_too_little_was_watched(web, monkeypatch):
    real = web.engine.space
    monkeypatch.setattr(web.engine, "space", lambda *a: real(*a) | {"missed": None})
    assert web.get("/api/reception/solid?format=stl&shape=far").status_code == 200
    refused = web.get("/api/reception/solid?format=stl&shape=half")
    assert refused.status_code == 409 and "Too few aircraft" in refused.json()["detail"]
    _, meshes = read_glb(web.get("/api/reception/solid?format=glb").content)
    assert list(meshes) == ["Furthest heard", "North"]


def test_a_shell_where_little_is_heard_has_no_flat_triangles():
    shape = reach(lambda deg, h: 0 if h > 5000 or deg > 180 else 50, deaf=1.0)
    points, tris = shell(shape, HEIGHTS, 500.0, FLAT)
    assert tris and all(len({points[k] for k in t}) == 3 for t in tris)
