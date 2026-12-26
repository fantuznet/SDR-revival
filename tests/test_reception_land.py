"""The land of the 3D reception map: the ways a signal takes from every place."""

import base64
import json
import math

import numpy as np
import pytest

from sdrdsp import panel
from sdrdsp.propagation import dem, land, loss, sight, terrain, tiles
from sdrdsp.propagation.terrain import destination, distance_m

SITE = (46.5, 7.0)
KR = land.K * 6_371_000.0


def made_of(fn):
    """Terrain from a function of km east and km north of the antenna."""

    def height(lat, lon):
        lat, lon = np.broadcast_arrays(np.asarray(lat, float), np.asarray(lon, float))
        return fn((lon - 7.0) * 111.2 * math.cos(math.radians(46.5)), (lat - 46.5) * 111.2)

    return dem.SyntheticDEM(height)


FLAT = made_of(lambda x, y: 0 * x)
WALL = made_of(lambda x, y: np.where((x > 10) & (x < 11), 700.0, 100.0))


def cell(ways, azimuth, km):
    return azimuth, int(np.argmin(abs(ways.dist - km * 1000)))


def test_rings_are_fine_near_the_antenna_and_end_at_the_edge():
    d = land.rings(200_000)
    assert d[0] == 0 and d[-1] == pytest.approx(200_000) and len(d) == land.RINGS
    step = np.diff(d)
    assert step[0] < 110 and np.all(np.diff(step) > 0) and step[-1] < 3_000


def test_flat_ground_is_in_sight_up_to_the_radio_horizon():
    d = land.rings(100_000)
    w = land.ways(FLAT, (*SITE, 30.0), d, 10.0, azimuths=4)
    horizon = math.sqrt(2 * KR * 30)  # 22.6 km
    near = (d > 500) & (d < 0.9 * horizon)
    assert np.all(w.need[:, near] < 0.5)
    beyond = d > 1.05 * horizon
    want = (d[beyond] - horizon) ** 2 / (2 * KR)
    assert w.need[0, beyond] == pytest.approx(want, abs=1.0)
    # A mast of 10 m sees 13 km further than the ground does.
    both = horizon + math.sqrt(2 * KR * 10)
    assert np.all(w.v1[:, (d > 500) & (d < 0.95 * both)] <= 0)
    assert np.all(w.v1[:, d > 1.05 * both] > 0)
    # On a flat Earth nothing raises the antennas over the land between.
    k = cell(w, 0, 10)
    assert w.low[k] == pytest.approx(30 * 10, rel=0.1)


def test_a_wall_bends_the_same_way_for_every_band():
    d = land.rings(60_000)
    w = land.ways(WALL, (*SITE, 10.0), d, 10.0)
    k = cell(w, 90, 30)
    assert w.v1[k] > 0 and w.v1[cell(w, 270, 20)] <= 0 and w.v1[cell(w, 90, 9)] <= 0
    # In sight from above the line that touches the top of the wall.
    assert w.need[k] == pytest.approx(110 + 590 * 3 - 100, abs=60)
    la, lo = destination(*SITE, 90, d[k[1]])
    p = terrain.profile(WALL, (*SITE, 10.0), (float(la), float(lo), 10.0), step=50)
    for freq, gap in ((50e6, 3), (435e6, 3), (1296e6, 4)):
        bent, scattered = land.loss_db(
            freq, d[k[1]], w.v1[k], w.v2[k], w.v3[k], w.theta[k], w.low[k]
        )
        want = loss.ground_path(p, [freq])[0]
        assert float(bent) == pytest.approx(want["bent_db"], abs=gap)
        assert float(scattered) == pytest.approx(want["scatter_db"], abs=3)
    low, high = (
        float(land.loss_db(f, d[k[1]], w.v1[k], w.v2[k], w.v3[k], w.theta[k], 1e6)[0])
        for f in (145e6, 1296e6)
    )
    assert high > low + 5  # short waves bend less


def test_a_mountain_reflects_behind_the_wall():
    """A mountain in the south that both sides of the wall see."""

    def fn(x, y):
        wall = np.where((x > 4) & (x < 5) & (abs(y) < 6), 900.0, 100.0)
        return np.maximum(wall, 100 + 1900 * np.clip((-y - 10) / 4, 0, 1))

    here = made_of(fn)
    out = land.around(here, (*SITE, 10.0), 40_000, 10.0)
    ways = out["ways"]
    echo = read(ways["echo"], "u1").reshape(ways["azimuths"], out["rings"])
    face = read(ways["face"], "u1").reshape(echo.shape)
    d = land.rings(40_000)
    k = (90, int(np.argmin(abs(d - 9000))))
    assert read(ways["v1"], "<i2").reshape(echo.shape)[k] > 0
    assert 15 < echo[k] < 70
    mirror = out["faces"][face[k]]
    assert 130 < mirror["azimuth"] < 220 and mirror["km"] > 9 and mirror["cells"] > 0
    # Nothing stands in the north: from behind the mountain no slope sends anything.
    assert echo[180, int(np.argmin(abs(d - 30_000)))] == land.ECHO_NONE
    assert len(out["faces"]) <= land.FACES_PER_RING * (len(land.FACE_RINGS_M) - 1)


def read(text, kind):
    return np.frombuffer(base64.b64decode(text), kind)


def test_echoes_are_the_same_across_the_180_degree_meridian():
    def answer(lon0):
        def height(lat, lon):
            east = (np.asarray(lon, float) - lon0 + 180) % 360 - 180
            x = east * 111.2 * math.cos(math.radians(46.5))
            y = (np.asarray(lat, float) - 46.5) * 111.2
            return 100 + 0 * y + 1500 * np.exp(-(((x - 6) / 2) ** 2 + ((y - 4) / 2) ** 2))

        return land.around(dem.SyntheticDEM(height), (46.5, lon0, 10.0), 30_000, 10.0, False)

    here, there = answer(7.0), answer(179.98)
    a, b = (np.frombuffer(base64.b64decode(w["ways"]["echo"]), "u1") for w in (here, there))
    assert (a < 255).sum() > 1000
    assert np.mean(abs(a.astype(int) - b) <= 1) > 0.99


def test_the_answer_keeps_gaps_and_can_leave_the_heights_out():
    class Holes:
        def height(self, lat, lon, missing=0.0):
            lat = np.asarray(lat, float)
            return np.where(np.broadcast_to(lat, np.broadcast(lat, lon).shape) > 46.7, missing, 700)

    out = land.around(Holes(), (*SITE, 10.0), 50_000, 2.0)
    heights = read(out["heights"], "<i2").reshape(out["rings"], out["azimuths"])
    assert heights[0].tolist() == [700] * out["azimuths"]  # one place, not a ring
    assert heights[-1, 0] == land.NONE16 and heights[-1, 360] == 700
    assert out["radius_km"] == 50 and out["ways"]["other_m"] == 2.0
    for name in ("v1", "v2", "v3", "theta", "need", "low"):
        assert len(read(out["ways"][name], "<i2")) == out["rings"] * out["ways"]["azimuths"]
    json.dumps(out)
    assert land.around(FLAT, (*SITE, 10.0), 20_000, 2.0, relief=False)["heights"] is None
    for radius, other in ((300_000, 10), (50_000, 0), (50_000, 500)):
        with pytest.raises(ValueError, match="200 km"):
            land.around(FLAT, (*SITE, 10.0), radius, other)


# The browser works out the same sum (sdrbox/static/landways.js). The table is
# in sdrbox/tests_ui/test_reception_map.py too: change both.
SAME_IN_THE_BROWSER = [
    # km, v1, v2, v3 (1/20 at 1 GHz), theta (1/10 mrad), low (1/10 dB), MHz, way, dB
    ((20, -40, land.NONE16, land.NONE16, 0, 400), 145, "bent", 30.34),
    ((20, -60, land.NONE16, land.NONE16, 0, 700), 1296, "direct", 0.0),
    ((60, 55, 12, land.NONE16, 98, 520), 145, "bent", 35.67),
    ((60, 55, 12, land.NONE16, 98, 700), 1296, "bent", 34.49),
    ((180, 160, 70, 44, 310, 460), 435, "scattered", 64.46),
]


def test_the_browser_works_out_the_same():
    for (km, *v, theta, low), mhz, way, want in SAME_IN_THE_BROWSER:
        v = [-np.inf if x == land.NONE16 else x / 20 / math.sqrt(1e9) for x in v]
        got = land.loss_db(mhz * 1e6, km * 1000, *v, theta / 10_000, 10 ** (low / 200))
        assert min(map(float, got)) == pytest.approx(want, abs=0.02)
        assert (got[1] < got[0]) == (way == "scattered")


# ---------------------------------------------------- the loss along the ground


def test_the_curve_of_the_earth_counts_once_in_the_scatter_angle():
    p = terrain.profile(FLAT, (*SITE, 10.0), (46.5, 9.6, 10.0), step=500)
    theta = p.length / KR - 2 * math.sqrt(2 * 10 / KR)
    want = float(loss.scatter_db(p.length, 145e6, theta))
    assert loss.path_loss(p, 145e6).troposcatter_db == pytest.approx(want, abs=0.5)


def test_low_antennas_lose_to_the_reflection_from_the_ground():
    # 40 log d - 20 log h1 h2, against free space.
    d, f = 20_000.0, 50e6
    want = 40 * math.log10(d) - 20 * math.log10(100) - loss.fspl_db(d, f)
    assert float(loss.plane_earth_db(d, 100.0, f)) == pytest.approx(want)
    assert float(loss.plane_earth_db(d, 1e6, 1296e6)) == 0
    p = terrain.profile(WALL, (*SITE, 10.0), (46.5, 7.4, 10.0), step=50)
    six, twenty = loss.ground_path(p, [50e6, 1296e6])
    assert six["free_db"] < twenty["free_db"] and six["ground_db"] > twenty["ground_db"]
    assert six["bent_db"] >= six["ground_db"]


def test_a_path_report_lists_the_bands():
    out = sight.path_report(
        WALL, (*SITE, 10.0), (46.5, 7.4), None, 145e6, agl=10.0, bands=[145e6, 1296e6]
    )
    assert [b["freq"] for b in out["bands"]] == [145e6, 1296e6]
    assert out["target_m"] == pytest.approx(110, abs=1)
    assert out["bands"][1]["bent_db"] > out["bands"][0]["bent_db"] + 4


# -------------------------------------------------------- terrain near and far


def test_hills_past_50_km_count_for_the_sight_lines():
    land_far = made_of(lambda x, y: np.where((x > 90) & (x < 95), 3500.0, 300.0))
    near = sight.Sweep(land_far, (*SITE, 10.0))
    far = sight.Sweep(land_far, (*SITE, 10.0), rays=sight.Rays(land_far, *SITE, far=200_000.0))
    assert near.top[90].max() < 0 < far.top[90].max()
    want = math.degrees(math.atan((3190 - 90_000**2 / (2 * KR)) / 90_000))
    assert far.top[90].max() == pytest.approx(want, abs=0.05)
    np.testing.assert_allclose(far.top[270].max(), near.top[270].max(), atol=0.02)


class Part:
    """One resolution of tiles: heights west of `edge`, holes east of it."""

    def __init__(self, metres, edge):
        self.metres, self.edge, self.asked = metres, edge, 0
        self.available_tiles = {(46, 6)}

    def height(self, lat, lon, missing=0.0):
        self.asked += np.size(lat)
        return np.where(np.asarray(lon) < self.edge, self.metres, missing)

    def path_for(self, lat, lon):
        return "tile" if lon < self.edge else None


def test_fine_tiles_near_the_antenna_and_coarse_ones_beyond(tmp_path):
    wide = dem.WideDEM(tmp_path, *SITE, near_m=50_000)
    wide.fine, wide.coarse = Part(30.0, 7.3), Part(90.0, 9.0)
    lon = np.array([7.0, 7.5, 8.5, 9.5, 5.5])
    assert wide.height(46.5, lon).tolist() == [30, 90, 90, 0, 90]
    assert wide.far_missing == {(46, 9)} and not wide.missing_tiles
    assert wide.fine.asked == 3  # far away it only fills what no coarse tile has
    assert math.isnan(wide.height(46.5, 9.5, missing=np.nan)[0])
    wide.coarse.edge = 7.4  # now a gap near the antenna too
    assert wide.height(46.5, 7.5)[0] == 0 and wide.has_voids is True
    assert wide.path_for(46, 6) and wide.path_for(46, 9) is None


def run(capsys, *argv):
    code = panel.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


def test_panel_gives_the_land_of_the_demo(capsys):
    here = ("--lat", "46.5", "--lon", "7.0", "--demo")
    code, out = run(capsys, "reception-land", *here, "--agl", "9", "--no-heights")
    assert code == 0 and out["radius_km"] == 200 and out["heights"] is None
    assert out["far_missing"] == 0 and out["faces"]
    code, out = run(capsys, "reception-land", *here, "--agl", "9", "--other", "900")
    assert code != 0 and "the other antenna" in out["error"]
    path = ("reception-path", *here, "--to-lat", "46.6", "--to-lon", "7.1", "--freq", "145M")
    code, out = run(capsys, *path, "--to-agl", "10", "--bands", "50.3M,435M")
    assert code == 0 and [b["freq"] for b in out["bands"]] == [50.3e6, 435e6]


def test_without_coarse_tiles_the_land_ends_at_50_km(tmp_path):
    assert panel._reception_radius(tmp_path, *SITE) == sight.RADIUS_M
    assert panel._reception_radius(None, *SITE) == tiles.WIDE_M
    folder = tmp_path / dem.MANAGED_WIDE
    folder.mkdir()
    (folder / (dem.copernicus_name(46, 7, 90) + ".tif")).write_bytes(b"x")
    assert panel._reception_radius(tmp_path, *SITE) == tiles.WIDE_M
    assert not tiles.wide_ready(tmp_path, 89.9, 0.0)


def test_most_of_the_country_in_other_files_is_enough(tmp_path):
    lats, lons = range(44, 49), range(4, 10)
    for la in lats:
        for lo in lons:
            (tmp_path / f"N{la:02d}E{lo:03d}.hgt").write_bytes(b"x")
    assert tiles.wide_ready(tmp_path, *SITE)
    for lo in lons:
        for la in (45, 46, 47):
            (tmp_path / f"N{la:02d}E{lo:03d}.hgt").unlink()
    assert not tiles.wide_ready(tmp_path, *SITE)
    assert float(distance_m(*SITE, 46.5, 7.0)) == 0
