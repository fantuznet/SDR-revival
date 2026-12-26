"""RF terrain work stays bounded and reusable across dashboard bands."""

import json

import numpy as np
import pytest

from sdrdsp import panel
from sdrdsp.propagation import dem, terrain
from sdrdsp.rfmap import model


class CountingDEM:
    def __init__(self, source=None):
        self.source = source
        self.sizes = []

    def height(self, lat, lon):
        self.sizes.append(np.size(lat))
        assert np.size(lat) <= 65_536
        return self.source.height(lat, lon) if self.source else np.zeros_like(lat)


def test_batches_preserve_full_grid_sampling():
    # Use the same profile spacing for all cells, including the final short batch.
    ground = dem.demo_landscape()
    source = CountingDEM(ground)
    lat, lon = terrain.grid_around(46.5, 7.0, 12_000, 21)
    actual = terrain.visible_from(source, (46.5, 7.0, 10), lat, lon)
    dist = terrain.distance_m(46.5, 7.0, lat, lon)
    f = np.linspace(0, 1, int(dist.max() / 60))[1:-1]
    h0 = ground.height(46.5, 7.0) + 10
    h1 = ground.height(lat, lon) + 2
    profiles = ground.height(46.5 + (lat[..., None] - 46.5) * f, 7 + (lon[..., None] - 7) * f)
    dx = dist[..., None] * f
    earth = dx * (dist[..., None] - dx) / (2 * (4 / 3) * terrain.R_EARTH)
    expected = np.all(h0 + (h1[..., None] - h0) * f > profiles + earth, axis=-1)
    assert expected.any() and not expected.all()
    np.testing.assert_array_equal(actual, expected)
    assert max(source.sizes) <= terrain.VISIBILITY_BATCH


def test_largest_dashboard_grid_and_distant_source():
    source = CountingDEM()
    lat, lon = terrain.grid_around(46.5, 7.0, 40_000, 101)
    vis = terrain.visible_from(source, (46.5, 7.0, 30), lat, lon)
    assert vis[50, 50] and not vis[0, 0]
    assert sum(source.sizes) > 9_000_000
    assert max(source.sizes) <= terrain.VISIBILITY_BATCH
    source.sizes.clear()
    with pytest.raises(ValueError, match="too many samples"):
        terrain.visible_from(source, (-44, 8), lat[:1, :1], lon[:1, :1])
    assert not source.sizes


def test_dateline_uses_short_path_for_power_and_terrain():
    # A hill on the other side of the world must not block two nearby sites.
    hill = dem.SyntheticDEM(lambda lat, lon: np.where(np.abs(lon) < 90, 1000, 0))
    lat, lon = terrain.grid_around(0, -179.99, 500, 3)
    assert terrain.visible_from(hill, (0, 179.99), lat, lon).all()
    xy = model._local(0, -179.99)
    assert xy(0, 179.99)[0] == pytest.approx(-2226.4)


def transmitter(lon=7.0):
    return {"lat": 46.5, "lon": lon, "bands": [[100e6, 200e6]], "kind": "comms"}


def test_only_relevant_profiles_are_reused_by_geometry_across_bands():
    source = CountingDEM()
    cache = model.VisibilityCache(source)
    scene = model.Scene(emitters=[transmitter(), transmitter(), dict(transmitter(7.5), bands=[])])

    def build(freq, radius=2000, cells=21, rx=5):
        return model.build(scene, 46.5, 7, freq, radius, cells, source, rx_agl=rx, visibility=cache)

    one = build(145e6)
    reads = len(source.sizes)
    assert reads > 0
    another = build(98e6)
    assert len(source.sizes) == reads
    assert one.inband_dbm.max() > -200 and another.inband_dbm.max() == -200
    np.testing.assert_allclose(one.overload_dbm, another.overload_dbm)
    build(145e6, cells=31)
    build(145e6, radius=5000)
    build(145e6, rx=1)
    assert len(source.sizes) >= reads * 4
    with pytest.raises(ValueError, match="different terrain"):
        model.build(scene, 46.5, 7, 145e6, dem=CountingDEM(), visibility=cache)


def test_aggregate_budget_is_reserved_before_sampling_and_reused_on_cache_hit():
    source = CountingDEM()
    cache = model.VisibilityCache(source)
    scene = model.Scene(emitters=[transmitter()])
    cache.budget.remaining = 21 * 21 * 47
    for _ in range(2):
        model.build(scene, 46.5, 7, 145e6, 2000, 21, source, visibility=cache)
    reads = len(source.sizes)
    scene.emitters.append(transmitter(7.01))
    with pytest.raises(ValueError, match="smaller area"):
        model.build(scene, 46.5, 7, 145e6, 2000, 21, source, visibility=cache)
    assert len(source.sizes) == reads


def test_request_cache_has_a_hard_mask_limit(monkeypatch):
    monkeypatch.setattr(model, "MAX_VISIBILITY_MASKS", 1)
    scene = model.Scene(emitters=[transmitter()])
    source = CountingDEM()
    cache = model.VisibilityCache(source)
    model.build(scene, 46.5, 7, 145e6, 2000, 21, source, visibility=cache)
    reads = len(source.sizes)
    scene.emitters.append(transmitter(7.01))
    with pytest.raises(ValueError, match="Too many terrain paths"):
        model.build(scene, 46.5, 7, 145e6, 2000, 21, source, visibility=cache)
    assert len(source.sizes) == reads
    # A subsequent independent request has its own budget.
    scene.emitters.pop(0)
    model.build(scene, 46.5, 7, 145e6, 2000, 21, source)
    assert len(source.sizes) > reads


def test_panel_reuses_one_terrain_mask_for_the_whole_strip(tmp_path, monkeypatch):
    (tmp_path / "transmitters.json").write_text(json.dumps([transmitter(7.5)]))
    np.full((10, 10), 500, dtype=">i2").tofile(tmp_path / "N46E007.hgt")
    grids = []

    def counted(source, site, lat, lon, *args, **kwargs):
        grids.append(lat.shape)
        return terrain.visible_from(source, site, lat, lon, *args, **kwargs)

    monkeypatch.setattr(model, "visible_from", counted)
    result = panel.rfmap(145e6, 46.5, 7.5, 2000, 31, 3, 250, tmp_path, False, True, str(tmp_path))
    assert result["terrain"]["available_tiles"] == 1
    assert not result["terrain_warning"]
    assert len(result["strip"]) == len(panel.STRIP)
    assert grids == [(31, 31), (21, 21)]


def test_dense_city_returns_unshaded_map_and_strip_without_sampling_paths(tmp_path, monkeypatch):
    # At 25 km the 61x61 main grid alone fits. The shared 21x21 band strip
    # takes the whole request over 256 million samples.
    sites = [transmitter(7.5 + i / 20000) for i in range(200)]
    (tmp_path / "transmitters.json").write_text(json.dumps(sites))
    np.full((10, 10), 500, dtype=">i2").tofile(tmp_path / "N46E007.hgt")
    model.check_visibility(model.Scene(emitters=sites), 46.5, 7.5, 25000, [(61, (125e6,))])

    def no_paths(*args, **kwargs):
        pytest.fail("An over-budget map should skip shadow calculations before DEM sampling")

    monkeypatch.setattr(model, "visible_from", no_paths)
    args = (125e6, 46.5, 7.5, 25000, 61, 3, 250, tmp_path, False)
    actual = panel.rfmap(*args, terrain=True, dem_dir=str(tmp_path))
    expected = panel.rfmap(*args, elevation=True, dem_dir=str(tmp_path))
    assert "too many samples" in actual.pop("terrain_warning")
    assert not expected.pop("terrain_warning")
    assert actual == expected
    assert len(actual["emitters"]) == len(sites)
    assert actual["layers"]["elevation_m"][30][30] == 500
    assert len(actual["strip"]) == len(panel.STRIP)


def test_panel_mask_limit_counts_only_distinct_relevant_geometry(tmp_path, monkeypatch):
    monkeypatch.setattr(model, "MAX_VISIBILITY_MASKS", 1)
    sites = [transmitter(7.5), transmitter(7.5), dict(transmitter(7.51), bands=[])]
    (tmp_path / "transmitters.json").write_text(json.dumps(sites))

    def request(cells):
        return panel.rfmap(
            125e6, 46.5, 7.5, 2000, cells, 3, 250, tmp_path, False, True, str(tmp_path)
        )

    assert not request(21)["terrain_warning"]
    assert "Too many terrain paths" in request(31)["terrain_warning"]
    # A transmitter relevant only to one strip band needs a separate mask.
    sites.append(dict(transmitter(7.52), bands=[[2.4e9, 2.5e9]]))
    (tmp_path / "transmitters.json").write_text(json.dumps(sites))
    assert "Too many terrain paths" in request(21)["terrain_warning"]


def test_panel_does_not_hide_unrelated_geometry_errors(tmp_path):
    with pytest.raises(ValueError, match="pole"):
        panel.rfmap(125e6, 89.99, 7.5, 25000, 61, 3, 250, tmp_path, False, True, str(tmp_path))


def test_failed_profile_is_never_returned_as_a_cached_map():
    class FailingDEM(CountingDEM):
        failed = False

        def height(self, lat, lon):
            if np.ndim(lat) > 1 and not self.failed:
                self.failed = True
                raise OSError("terrain read interrupted")
            return super().height(lat, lon)

    source = FailingDEM()
    cache = model.VisibilityCache(source)
    scene = model.Scene(emitters=[transmitter()])

    def build():
        return model.build(scene, 46.5, 7, 145e6, 2000, 21, source, visibility=cache)

    with pytest.raises(OSError, match="interrupted"):
        build()
    reads = len(source.sizes)
    assert build().inband_dbm.max() > -200
    assert len(source.sizes) > reads


def test_segment_minima_and_oversized_blur_are_exact(monkeypatch):
    line = {"kind": "power_line", "points": [(46.55, 7), (46.5, 7), (46.5, 7.05)]}
    scene = model.Scene(lines=[line])
    result = model.build(scene, 46.5, 7, 7e6, 2000, 21)
    # An L-shaped line runs north and east from the middle of the map.
    assert result.lines_db[0, 10] == pytest.approx(result.lines_db[10, -1])
    assert result.lines_db[0, 10] > result.lines_db[-1, 0]
    sample = np.arange(35).reshape((7, 5))
    pad = np.pad

    def bounded_pad(array, width):
        if isinstance(width, int):
            assert width < max(sample.shape)
        return pad(array, width)

    monkeypatch.setattr(np, "pad", bounded_pad)
    np.testing.assert_allclose(model._blur(sample, 100), sample.mean())


def test_grid_limits_apply_before_allocation():
    with pytest.raises(ValueError, match="grid"):
        terrain.grid_around(46.5, 7, 15_000, 2048)
    with pytest.raises(ValueError, match="pole"):
        terrain.grid_around(89.99, 7, 15_000, 21)


@pytest.mark.parametrize("step", [0, -1, float("nan"), float("inf")])
def test_invalid_spacing_refused_before_sampling(step):
    source = CountingDEM()
    lat, lon = terrain.grid_around(46.5, 7, 15_000, 21)
    with pytest.raises(ValueError, match="spacing"):
        terrain.visible_from(source, (46.5, 7), lat, lon, step=step)
    assert not source.sizes
