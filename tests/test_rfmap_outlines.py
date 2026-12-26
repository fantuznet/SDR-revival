"""RF map: large substations and solar plants count from their outline."""

import json
import math

import numpy as np
import pytest

from sdrdsp import panel
from sdrdsp.rfmap import linenoise, model, outlines, sources

LAT, LON = 46.5, 7.0
KX, KY = 111_320.0 * math.cos(math.radians(LAT)), 110_574.0


def ll(x, y):
    """[lat, lon] of a spot x metres east and y metres north of the middle of the map."""
    return [LAT + y / KY, LON + x / KX]


def square(size, x=0.0, y=0.0):
    h = size / 2
    return [(x - h, y - h), (x + h, y - h), (x + h, y + h), (x - h, y + h), (x - h, y - h)]


def element(kind, ring, **tags):
    geometry = [dict(zip(("lat", "lon"), ll(*p), strict=True)) for p in ring]
    return {"type": kind, "id": 1, "tags": tags, "geometry": geometry}


def lines_of(*elements):
    return sources.parse_overpass({"elements": list(elements)})["lines"]


def test_a_plant_counts_from_its_fence():
    plant = element("way", square(400, 1000), **{"power": "plant", "plant:source": "solar"})
    (ln,) = lines_of(plant)
    assert len(ln["points"]) == 1 and len(ln["outline"][0]) == 5
    m = model.build(model.Scene(lines=[ln]), LAT, LON, 7e6, 1500, 61)  # cells of 50 m
    field = 10 ** (model.fam_db("quiet rural", 7e6) / 10) + 1

    def level(d):  # of the plant and the field around it
        return 10 * math.log10(10 ** (linenoise.estimate("solar_plant", 0, d, 7e6)[1] / 10) + field)

    row = m.spot_db[30]  # west to east through the middle of the plant
    assert row[50] == row[52] == pytest.approx(level(0), abs=0.1)  # inside: like at the fence
    assert row[42] == pytest.approx(level(200), abs=0.2)  # 600 m from the middle too
    # As a point it would be this much too low there, and most beside the fence.
    point = model.build(model.Scene(lines=[{**ln, "outline": None}]), LAT, LON, 7e6, 1500, 61)
    assert row[42] - point.spot_db[30][42] == pytest.approx(level(200) - level(400), abs=0.3)
    assert row[45] - point.spot_db[30][45] > 14
    assert (m.lines_high_db >= m.lines_db).all()


def test_an_outline_of_several_parts_with_a_hole():
    """A relation as Overpass sends it: the ring in two pieces, in any order, and a hole."""
    ring = square(400)
    half = {"type": "way", "role": "outer"}
    part = lambda pts: element("way", pts)["geometry"]  # noqa: E731
    relation = {
        "type": "relation", "id": 7,
        "tags": {"power": "substation", "voltage": "110000", "type": "multipolygon"},
        "bounds": {"minlat": ll(0, -200)[0], "maxlat": ll(0, 200)[0],
                   "minlon": ll(-200, 0)[1], "maxlon": ll(200, 0)[1]},
        "members": [
            {**half, "geometry": part(ring[2:])},
            {"type": "node", "role": "", "lat": LAT, "lon": LON},
            {**half, "geometry": part(ring[:3])},
            {"type": "way", "role": "inner", "geometry": part(square(200))},
            {"type": "way", "role": "", "geometry": part(square(4000))},
        ],
    }  # fmt: skip
    (ln,) = lines_of(relation)
    assert len(ln["outline"]) == 3 and "point_only" not in ln
    (noise,) = model.lines_over(model.Scene(lines=[ln]), LAT, LON, [7e6], 200, 5)  # cells of 100 m
    middle = 10 * np.log10(noise.middle)
    level = lambda d: float(linenoise.estimate("substation", 110, d, 7e6)[1])  # noqa: E731
    assert middle[2, 2] == pytest.approx(level(100), abs=0.1)  # in the hole, 100 m from its edge
    assert middle[2, 3] == pytest.approx(level(0), abs=0.1)
    assert middle[2, 4] == pytest.approx(level(0), abs=0.1)
    # Without its members, as the box asked until now, it is a point, and the page says so.
    (old,) = lines_of({k: v for k, v in relation.items() if k != "members"})
    assert old["point_only"] and "outline" not in old and old["points"] == [[LAT, LON]]
    query = sources.overpass_query(46.4, 6.9, 46.6, 7.1)
    assert 'relation.all["power"]->.plants;' in query and ".plants out body geom;" in query


def test_small_things_stay_points():
    kiosk = element("way", square(6), power="substation", voltage="20000")
    node = {"type": "node", "id": 2, "lat": LAT, "lon": LON, "tags": kiosk["tags"]}
    tower = element("way", square(30), **{"power": "generator", "generator:source": "wind"})
    # A file made elsewhere with the middles only: no size, but a street kiosk is small.
    centre = {"type": "way", "id": 3, "center": {"lat": LAT, "lon": LON}}
    street = {**centre, "tags": {"power": "substation", "substation": "minor_distribution"}}
    big = {**centre, "tags": {"power": "substation", "voltage": "110000"}}
    got = lines_of(kiosk, node, tower, street, big)
    assert len(got) == 5 and not any(ln.get("outline") for ln in got)
    assert [bool(ln.get("point_only")) for ln in got] == [False, False, False, False, True]
    m = model.build(model.Scene(lines=got), LAT, LON, 7e6, 2000, 21)
    assert np.isfinite(m.lines_db).all()


def test_outlines_have_a_limited_number_of_points():
    around = np.linspace(0, 2 * math.pi, 1500)
    wavy = [
        (float(x), float(y))
        for x, y in zip(
            (500 + 20 * np.sin(40 * around)) * np.cos(around),
            (500 + 20 * np.sin(40 * around)) * np.sin(around),
            strict=True,
        )
    ]
    (ring,) = outlines.outline(element("way", wavy))
    assert 8 <= len(ring) <= outlines.MAX_POINTS and ring[0] == pytest.approx(ring[-1])
    off = [abs(math.hypot((lon - LON) * KX, (lat - LAT) * KY) - 500) for lat, lon in ring]
    assert max(off) < 25
    # Straight sides with points on them come down to their corners.
    sides = [(x, 0) for x in range(0, 301, 5)] + [(300, y) for y in range(5, 301, 5)] + [(0, 0)]
    assert len(outlines.outline(element("way", sides))[0]) == 4
    # A hundred fields: one ring around them all.
    fields = [square(20, 60 * (i % 10), 60 * (i // 10)) for i in range(100)]
    members = [{"type": "way", "geometry": element("way", f)["geometry"]} for f in fields]
    (hull,) = outlines.outline({"type": "relation", "members": members})
    assert len(hull) == 5
    assert outlines.outline({"type": "relation", "members": members * 11})  # over MAX_TRACED
    # Nulls stand for points outside a requested box.
    holes = element("way", square(100))
    holes["geometry"].insert(2, None)
    assert len(outlines.outline(holes)[0]) == 5


def test_the_panel_says_when_a_new_download_would_help(tmp_path):
    b = {"minlat": LAT, "maxlat": LAT + 0.004, "minlon": LON, "maxlon": LON + 0.004}
    tags = {"power": "plant", "plant:source": "solar"}
    old = {"type": "relation", "id": 1, "bounds": b, "tags": tags}
    town = element("way", square(500), landuse="residential") | {"id": 2}
    folder = tmp_path / "areas"
    folder.mkdir()
    (folder / "a.json").write_text(json.dumps({"elements": [old, town]}))
    box = {"south": LAT - 1, "north": LAT + 1, "west": LON - 1, "east": LON + 1}
    (folder / "a.meta.json").write_text(json.dumps({"id": "a", "fetched": 4e9, **box}))

    def note():
        return panel.rfmap(7e6, LAT, LON, 5000, 21, 3, 2000, tmp_path, False)["note"]

    assert note().startswith("1 large substation or solar plant on this map")
    assert "Refresh the open data" in note()
    new = old | {"members": [{"type": "way", "role": "outer",
                              "geometry": element("way", square(400))["geometry"]}]}  # fmt: skip
    (folder / "a.json").write_text(json.dumps({"elements": [new, town]}))
    assert note() == ""
