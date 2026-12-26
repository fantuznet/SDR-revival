"""Terrain side of the 3D reception map: sight lines, relief, path reports."""

import argparse
import itertools
import json
import math

import numpy as np
import pytest

from sdrdsp import panel
from sdrdsp.propagation import dem, sight
from sdrdsp.propagation.terrain import distance_m

SITE = (46.5, 7.0)
KR = sight.K * 6_371_000.0


def ridge(height=1500.0, lon0=7.2, lon1=7.23, floor=400.0):
    """A north-south wall to the east of the antenna."""

    def fn(lat, lon):
        lat, lon = np.broadcast_arrays(np.asarray(lat, float), np.asarray(lon, float))
        return np.where((lon > lon0) & (lon < lon1), height, floor)

    return dem.SyntheticDEM(fn)


def limit(rows, km):
    """(angle, edge km) a target at `km` has to clear."""
    seen = [r for r in rows if r[0] < km]
    return (seen[-1][1], seen[-1][0]) if seen else (-90.0, 0.0)


def test_sight_lines_find_the_ridge_and_where_it_stands():
    lines = sight.sight_lines(ridge(), (*SITE, 10.0), azimuths=36, step=200.0)
    assert len(lines) == 36
    km = 0.2 * 111.19 * math.cos(math.radians(46.5))  # longitude 7.2
    angle, edge = limit(lines[9], 100)  # azimuth 90
    want = math.degrees(math.atan((1090 - (km * 1000) ** 2 / (2 * KR)) / (km * 1000)))
    assert angle == pytest.approx(want, abs=0.08) and edge == pytest.approx(km, abs=0.4)
    # In front of the ridge nothing is in the way, and the west stays open.
    assert limit(lines[9], km - 1)[0] < 0
    assert limit(lines[27], 200)[0] < 0
    # Each row is further out and higher than the one before.
    for rows in lines:
        assert all(a[0] < b[0] and a[1] < b[1] for a, b in itertools.pairwise(rows))


def test_sight_lines_over_flat_ground_dip_to_the_optical_horizon():
    agl = 30.0
    rows = sight.sight_lines(dem.SyntheticDEM(lambda la, lo: 0 * la), (*SITE, agl), azimuths=4)[0]
    angle, edge = limit(rows, 1e9)
    assert angle == pytest.approx(-math.degrees(math.sqrt(2 * agl / KR)), abs=0.01)
    assert edge == pytest.approx(math.sqrt(2 * KR * agl) / 1000, rel=0.25)


def test_relief_and_heights_keep_gaps_as_none():
    grid = sight.relief(ridge(lon1=7.3), *SITE, 20_000, 9)
    assert grid["cells"] == 9 and len(grid["heights"]) == 81
    assert max(grid["heights"]) == 1500 and min(grid["heights"]) == 400

    class Holes:
        def height(self, lat, lon, missing=0.0):
            return np.where(np.asarray(lat) > 46.6, missing, 700.0)

    grid = sight.relief(Holes(), *SITE, 20_000, 9)
    assert grid["heights"][0] is None and grid["heights"][-1] == 700  # row 0 is north
    assert sight.heights(Holes(), [(46.7, 7.0), (46.5, 7.0)]) == [None, 700.0]
    assert sight.heights(Holes(), []) == []
    with pytest.raises(ValueError, match="at most"):
        sight.heights(Holes(), [(46.5, 7.0)] * 501)


def test_path_report_tells_direct_from_bent():
    high = sight.path_report(ridge(), (*SITE, 10.0), (46.5, 7.6), 9000.0, 1090e6)
    assert high["line_of_sight"] and high["ways"][0]["way"] == "direct"
    assert high["ways"][0]["extra_db"] == 0 and high["edges"] == []
    assert high["azimuth"] == pytest.approx(90, abs=1) and high["elevation"] > 9
    low = sight.path_report(ridge(), (*SITE, 10.0), (46.5, 7.6), 900.0, 1090e6, reflect=False)
    assert not low["line_of_sight"] and low["clearance_m"] < -300
    assert {w["way"] for w in low["ways"]} == {
        "bent over the terrain",
        "scattered in the troposphere",
    }
    assert low["edges"] and low["edges"][0]["km"] == pytest.approx(16, abs=2)
    # The thinned profile still shows the ridge, and the ends stay in place.
    assert max(low["profile"]["ground_m"]) == 1500
    assert low["profile"]["km"][0] == 0 and low["profile"]["km"][-1] == pytest.approx(
        low["km"], 1e-3
    )
    for bad in ((46.5, 7.0), (0.0, 0.0)):  # the antenna itself; half the world away
        with pytest.raises(ValueError, match="path must be"):
            sight.path_report(ridge(), (*SITE, 10.0), bad, 9000.0, 1090e6)


def test_reflectors_can_be_searched_around_the_receiver():
    from sdrdsp.propagation import loss

    # A wall 8 km west of the antenna, facing an aircraft 150 km to the east.
    land = ridge(height=2500.0, lon0=6.87, lon1=6.9)
    out = sight.path_report(land, (*SITE, 10.0), (46.5, 8.95), 10_000.0, 1090e6)
    assert out["km"] > sight.NEAR_M / 1000
    assert all(f["km"] <= sight.REFLECTOR_RADIUS_M / 1000 * 1.5 for f in out["faces"])
    around = loss.reflectors(
        land, (*SITE, 10.0), (46.5, 8.95, 9600.0), 1090e6, radius=15_000.0, centre=SITE
    )
    assert all(abs(r.lon - 7.0) < 0.3 for r in around)


def run(capsys, *argv):
    code = panel.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


def test_panel_commands_in_the_demo_landscape(capsys):
    here = ("--lat", "46.5", "--lon", "7.0", "--demo")
    code, out = run(capsys, "reception-site", *here, "--agl", "5,20", "--cells", "21")
    assert code == 0 and sorted(out["sight"]) == ["20", "5"]
    assert len(out["sight"]["5"]) == 360 and len(out["relief"]["heights"]) == 441
    assert out["dem_dir"] is None and out["missing_tiles"] == 0
    code, out = run(capsys, "reception-heights", *here, "--points", "46.5,7.0;46.6,7.1")
    assert code == 0 and len(out["heights"]) == 2
    code, out = run(
        capsys, "reception-path", *here, "--to-lat", "46.6", "--to-lon", "7.1",
        "--to-alt", "3000", "--freq", "1090M",
    )  # fmt: skip
    assert code == 0 and out["ways"] and out["freq"] == 1090e6


@pytest.mark.parametrize(
    ("argv", "words"),
    [
        (("reception-site", "--agl", "x"), "--agl wants"),
        (("reception-site", "--agl", "5", "--cells", "500"), "--cells"),
        (("reception-heights", "--points", "46.5"), "--points wants"),
    ],
)
def test_panel_commands_explain_bad_input(capsys, argv, words):
    code, out = run(capsys, *argv, "--lat", "46.5", "--lon", "7.0", "--demo")
    assert code != 0 and words in out["error"]


def test_panel_says_when_there_is_no_terrain(capsys, tmp_path):
    code, out = run(
        capsys, "reception-site", "--lat", "46.5", "--lon", "7.0", "--dem", str(tmp_path)
    )
    assert code != 0 and "Terrain tiles" in out["error"]
    a = argparse.Namespace(demo=True, demo_at=None, lat=60.0, lon=20.0, dem=None)
    land, folder = panel._reception_dem(a)  # the made-up hills follow the box
    assert folder is None and float(np.ravel(land.height(60.0, 20.0))[0]) > 0


def cell(rows, cells, north_km, east_km, radius_km):
    """A value of a relief grid by its place against the antenna."""
    half = (cells - 1) / 2
    r = round(half - north_km / radius_km * half)
    c = round(half + east_km / radius_km * half)
    return rows[r * cells + c]


def test_panel_says_sudo_where_only_the_service_reads_the_tiles(monkeypatch, tmp_path):
    from sdrdsp.propagation import cli

    monkeypatch.setattr(cli, "native", lambda path: tmp_path / "box")
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path / "home")
    mine = cli.own_cache()
    assert not cli.box_tiles_out_of_reach(mine)
    (tmp_path / "box" / "dem" / dem.MANAGED).mkdir(parents=True)
    assert not cli.box_tiles_out_of_reach(mine)  # this user could download there
    monkeypatch.setattr(cli.os, "access", lambda *a: False)
    assert cli.box_tiles_out_of_reach(mine)
    assert not cli.box_tiles_out_of_reach(tmp_path / "chosen")  # --dem
    with pytest.raises(panel.PanelError, match="sudo"):
        panel._reception_need_ground(dem.DEM(mine, fetch=False), mine, *SITE)


def test_cover_tells_what_the_antenna_sees_of_the_land():
    sweep = sight.Sweep(ridge(), (*SITE, 10.0), radius=40_000.0, step=100.0)
    rows = sight.cover(ridge(), sweep, 81)
    at = lambda north, east: cell(rows, 81, north, east, 40)  # noqa: E731
    assert len(rows) == 81 * 81
    # The corners are outside the circle the terrain was read in.
    assert rows[0] is None and at(0, 0) == 0
    assert at(0, 10) == 0  # flat ground before the horizon (13 km from a 10 m mast)
    assert 0 < at(0, 16) < 60  # the flat top of the wall, just behind its near edge
    # Behind it: the line from the antenna over the top of its near side.
    d, wall = 30_000.0, 0.2 * 111_190 * math.cos(math.radians(46.5))
    slope = (1090 - wall**2 / (2 * KR)) / wall
    assert at(0, 30) == pytest.approx(10 + slope * d + d**2 / (2 * KR), rel=0.02)
    # To the west only the curve of the Earth is in the way.
    horizon = math.sqrt(2 * KR * 10)
    assert at(0, -35) == pytest.approx((35_000 - horizon) ** 2 / (2 * KR), abs=8)


def test_cover_shrinks_as_the_antenna_goes_up_and_keeps_gaps():
    land = ridge(height=430.0)
    low, high = (
        sight.cover(land, sight.Sweep(land, (*SITE, agl), radius=40_000.0, step=200.0), 41)
        for agl in (5.0, 60.0)
    )
    both = [(a, b) for a, b in zip(low, high, strict=True) if a is not None]
    assert all(b <= a + 1 for a, b in both) and sum(b == 0 for _, b in both) > sum(
        a == 0 for a, _ in both
    )

    class Holes:
        def height(self, lat, lon, missing=0.0):
            return np.where(np.asarray(lat) > 46.6, missing, 700.0)

    rows = sight.cover(Holes(), sight.Sweep(Holes(), (*SITE, 10.0), radius=40_000.0), 41)
    assert cell(rows, 41, 20, 0, 40) is None and cell(rows, 41, -4, 0, 40) == 0


def test_one_sweep_gives_the_same_sight_lines():
    site = (*SITE, 10.0)
    sweep = sight.Sweep(ridge(), site, azimuths=24)
    assert sight.sight_lines(ridge(), site, sweep=sweep) == sight.sight_lines(
        ridge(), site, azimuths=24
    )
    with pytest.raises(ValueError, match="invalid sight line grid"):
        sight.Sweep(ridge(), site, step=0)


def test_the_demo_landscape_stays_where_it_is_when_another_place_is_tried(capsys):
    args = ("reception-heights", "--demo", "--points", "46.6,7.2")
    _, here = run(capsys, *args, "--lat", "46.5", "--lon", "7.0")
    _, there = run(capsys, *args, "--lat", "46.7", "--lon", "7.3", "--demo-at", "46.5,7.0")
    _, moved = run(capsys, *args, "--lat", "46.7", "--lon", "7.3")
    assert here["heights"] == there["heights"] != moved["heights"]
    code, out = run(capsys, *args, "--lat", "46.7", "--lon", "7.3", "--demo-at", "here")
    assert code != 0 and "--demo-at wants" in out["error"]


def test_places_south_of_the_equator(capsys):
    code, out = run(
        capsys, "reception-heights", "--lat=-33.9", "--lon=18.4", "--demo",
        "--points=-33.9,18.4;-33.8,18.5",
    )  # fmt: skip
    assert code == 0 and len(out["heights"]) == 2
    code, out = run(
        capsys, "reception-site", "--lat=-33.9", "--lon=18.4", "--demo", "--cells", "21",
        "--agl", "10",
    )  # fmt: skip
    assert code == 0 and len(out["cover"]["10"]) == 441 and 0 in out["cover"]["10"]


def test_the_widest_views_nearby_are_on_the_hills(capsys):
    peaks = [(46.53, 7.02, 900.0), (46.48, 6.97, 700.0)]

    def fn(lat, lon):
        lat, lon = np.broadcast_arrays(np.asarray(lat, float), np.asarray(lon, float))
        out = np.full(lat.shape, 400.0)
        for la, lo, high in peaks:
            out = np.maximum(out, high - 0.4 * distance_m(la, lo, lat, lon))
        return out

    land = dem.SyntheticDEM(fn)
    found = sight.spots(land, *SITE, 6000, 10.0, 1400.0, count=4)
    away = lambda s, p: float(distance_m(s["lat"], s["lon"], p[0], p[1]))  # noqa: E731
    assert len(found) == 4 and away(found[0], peaks[0]) < 250
    assert any(away(s, peaks[1]) < 250 for s in found)
    for a, b in itertools.combinations(found, 2):
        assert away(a, (b["lat"], b["lon"])) >= 1000
    assert all(away(s, SITE) <= 6000 for s in found)
    assert found[0]["sweep"].h0 == pytest.approx(910, abs=60)
    for within, count in ((100, 4), (50_000, 4), (5000, 0), (math.nan, 4)):
        with pytest.raises(ValueError, match="search within"):
            sight.spots(land, *SITE, within, 10.0, 1400.0, count=count)

    args = ("reception-spots", "--lat", "46.5", "--lon", "7.0", "--demo", "--alt", "1500")
    code, out = run(capsys, *args, "--within", "2", "--agl", "9", "--count", "2")
    assert code == 0 and len(out["spots"]) == 2 and out["missing_tiles"] == 0
    s = out["spots"][0]
    assert len(s["sight"]) == 360 and len(s["cover"]) == 81 * 81 and 0 < s["ground_m"] < 5000
    code, out = run(capsys, *args, "--within", "900")
    assert code != 0 and "0.5 to 20 km" in out["error"]
