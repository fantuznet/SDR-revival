"""Terrain acquisition, offline reuse and cleanup without external services."""

import io
import json
import struct
import urllib.error
from types import SimpleNamespace

import numpy as np
import pytest

from sdrdsp.propagation import dem, tiles

SITE = (85.5, 8.5, 2000)
NAME = dem.copernicus_name(85, 8)


class Reply(io.BytesIO):
    status = 200

    def __init__(self, data, length=None):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data) if length is None else length)}

    def read(self, n=-1):
        assert 0 < n <= tiles.CHUNK
        return super().read(n)


@pytest.fixture
def free_space(monkeypatch):
    monkeypatch.setattr(tiles.shutil, "disk_usage", lambda _: SimpleNamespace(free=2 << 30))


@pytest.fixture
def polar_tile(tmp_path, free_space):
    # Same number of rows and reduced high-latitude width as GLO-30.
    return dem.write_geotiff(
        tmp_path / "source.tif",
        np.full((3600, 360), 314, "f4"),
        86,
        8,
        1 / 3600,
        step_lon=1 / 360,
    ).read_bytes()


def test_status_preserves_offline_files_and_wraps_the_dateline(tmp_path, monkeypatch):
    monkeypatch.setattr(tiles, "_open", lambda _: pytest.fail("unrequested network access"))
    folder = tmp_path / "offline"
    area = (46.5, 179.9, 50_000)
    absent = tiles.prepare(folder, *area)
    assert absent["total"] == absent["missing"] == 2
    assert not folder.exists()
    assert [t["name"] for t in absent["tiles"]] == [
        dem.copernicus_name(46, lon) + ".tif" for lon in (179, -180)
    ]
    folder.mkdir()
    for lon in (179, -180):
        np.full((5, 5), 14, ">i2").tofile(folder / dem.hgt_name(46, lon))
    result = tiles.prepare(folder, *area, fetch=True)
    assert result["available"] == 2 and result["downloaded"] == result["removable"] == 0
    assert tiles.clear(folder, *area)["available"] == 2
    assert dem.DEM(folder).height(46.5, 180.1)[0] == 14


@pytest.mark.parametrize(
    "area",
    [(89.9, 0, 50_000), (88, 0, 50_000), (0, 0, 50_001), (0, 181, 2000), (np.nan, 0, 2000)],
)
def test_invalid_or_excessive_areas_do_not_start_io(tmp_path, area):
    with pytest.raises(ValueError):
        tiles.prepare(tmp_path, *area, fetch=True)
    assert not list(tmp_path.iterdir())


def test_fetch_once_read_with_dem_clear_only_selected_download(tmp_path, monkeypatch, polar_tile):
    calls = []

    def download(url):
        calls.append(url)
        return Reply(polar_tile)

    monkeypatch.setattr(tiles, "_open", download)
    cache = tmp_path / dem.MANAGED
    cache.mkdir()
    # A hard killed process may leave a staging file. Never use it as a tile.
    (cache / ".incoming").write_bytes(b"partial")
    result = tiles.prepare(tmp_path, *SITE, fetch=True)
    assert result["downloaded"] == result["removable"] == result["available"] == 1
    assert result["missing"] == 0 and not result["errors"]
    assert result["cache_bytes"] == len(polar_tile)
    json.dumps(result, allow_nan=False)
    assert not (cache / ".incoming").exists()
    assert tiles.prepare(tmp_path, *SITE, fetch=True)["downloaded"] == 0
    assert calls == [f"https://copernicus-dem-30m.s3.amazonaws.com/{NAME}/{NAME}.tif"]
    reader = dem.DEM(tmp_path)
    assert reader.height(85.5, 8.5)[0] == 314
    assert reader.available_tiles == {(85, 8)}
    # A manual file takes priority, even if it arrived after the download.
    np.full((3, 3), 410, ">i2").tofile(tmp_path / dem.hgt_name(85, 8))
    assert dem.DEM(tmp_path).height(85.5, 8.5)[0] == 410
    assert tiles.clear(tmp_path, 46.5, 7.5, 2000)["removed"] == 0
    cleared = tiles.clear(tmp_path, *SITE)
    assert cleared["removed"] == cleared["available"] == 1
    assert cleared["removable"] == cleared["cache_bytes"] == 0
    assert dem.DEM(tmp_path).height(85.5, 8.5)[0] == 410


def test_the_country_around_comes_in_coarse_tiles_of_its_own(tmp_path, monkeypatch, free_space):
    coarse = dem.write_geotiff(
        tmp_path / "source.tif",
        np.full((1200, 600), 512, "f4"),
        61,
        8,
        1 / 1200,
        step_lon=1 / 600,
    ).read_bytes()
    want = dem.copernicus_name(60, 8, 90)
    calls = []

    def download(url):
        calls.append(url)
        if want in url:
            return Reply(coarse)
        raise urllib.error.HTTPError(url, 404, "missing", {}, None)

    monkeypatch.setattr(tiles, "_open", download)
    area = (60.5, 8.5, tiles.WIDE_M)
    before = tiles.prepare(tmp_path, *area)
    assert not calls and before["cell_m"] == 90 and before["tile_mb"] < 10
    assert before["total"] == before["missing"] > tiles.MAX_TILES[30]
    assert not tiles.wide_ready(tmp_path, 60.5, 8.5)
    got = tiles.prepare(tmp_path, *area, fetch=True)
    assert got["downloaded"] == got["available"] == got["removable"] == 1
    assert len(calls) == before["total"]
    assert all(u.startswith("https://copernicus-dem-90m.s3.amazonaws.com/") for u in calls)
    assert (tmp_path / dem.MANAGED_WIDE / f"{want}.tif").exists()
    assert not (tmp_path / dem.MANAGED).exists()
    assert tiles.wide_ready(tmp_path, 60.5, 8.5)
    assert dem.WideDEM(tmp_path, 60.5, 8.5).height(60.5, 8.5)[0] == 512
    # The RF map reads the fine tiles only, and clearing those leaves these.
    assert dem.DEM(tmp_path).path_for(60, 8) is None
    assert tiles.clear(tmp_path, 60.5, 8.5, 2_000)["removed"] == 0
    assert tiles.clear(tmp_path, *area)["removed"] == 1
    # A tile of the other size in its place is not one.
    monkeypatch.setattr(tiles, "_open", lambda _: Reply(coarse))
    fine = tiles.prepare(tmp_path, 60.5, 8.5, 2_000, fetch=True)
    assert fine["downloaded"] == 0 and "invalid" in fine["errors"][0]


def test_partial_results_and_explicit_retry_keep_successful_tiles(
    tmp_path, monkeypatch, polar_tile
):
    def mixed(url):
        if NAME in url:
            return Reply(polar_tile)
        raise urllib.error.HTTPError(url, 404, "missing", {}, None)

    monkeypatch.setattr(tiles, "_open", mixed)
    result = tiles.prepare(tmp_path, 85.5, 9, 2000, fetch=True)
    assert result["available"] == result["missing"] == 1 and "ocean" in result["errors"][0]
    assert tiles.prepare(tmp_path, 85.5, 9, 2000, fetch=True)["downloaded"] == 0
    # A valid tile for the wrong location must not populate the cache.
    monkeypatch.setattr(tiles, "_open", lambda _: Reply(polar_tile))
    result = tiles.prepare(tmp_path, 85.5, 9, 2000, fetch=True)
    assert result["downloaded"] == 0 and result["missing"] == 1
    assert "invalid" in result["errors"][0]


@pytest.mark.parametrize(
    "data,length", [(b"", dem.MAX_TILE_BYTES + 1), (b"bad", None), (b"cut", 5)]
)
def test_failed_download_never_publishes_a_partial_tile(
    tmp_path, monkeypatch, data, length, free_space
):
    reply = Reply(data, length)
    monkeypatch.setattr(tiles, "_open", lambda _: reply)
    status = tiles.prepare(tmp_path, *SITE, fetch=True)
    assert reply.closed and status["errors"]
    assert status["available"] == status["downloaded"] == status["cache_bytes"] == 0
    assert not (tmp_path / dem.MANAGED / ".incoming").exists()


def test_fixed_origin_and_no_redirects(tmp_path, monkeypatch):
    def handler(redirect):
        assert redirect.redirect_request(None, None, 302, "", {}, "https://example.org") is None
        return SimpleNamespace(open=unavailable)

    def unavailable(url, timeout):
        assert url == f"https://copernicus-dem-30m.s3.amazonaws.com/{NAME}/{NAME}.tif"
        assert timeout == tiles.SOCKET_SECONDS
        raise OSError("private workspace path")

    monkeypatch.setattr(tiles.urllib.request, "build_opener", handler)
    result = tiles.prepare(tmp_path, *SITE, fetch=True)
    assert result["missing"] == 1 and "network" in result["errors"][0]
    assert "private" not in str(result)


def test_limits_reserve_before_read_and_count_failed_downloads(tmp_path, monkeypatch, free_space):
    class NoBody(Reply):
        def read(self, n=-1):
            pytest.fail("read an over-budget body")

    monkeypatch.setattr(tiles, "_open", lambda _: NoBody(b"", 100))
    monkeypatch.setitem(tiles.CACHE_LIMIT, 30, 99)
    assert "cache full" in tiles.prepare(tmp_path, *SITE, fetch=True)["errors"][0]
    monkeypatch.setitem(tiles.CACHE_LIMIT, 30, 101)
    monkeypatch.setattr(tiles.shutil, "disk_usage", lambda _: SimpleNamespace(free=tiles.MIN_FREE))
    assert "disk space" in tiles.prepare(tmp_path, *SITE, fetch=True)["errors"][0]
    monkeypatch.setattr(tiles, "MIN_FREE", 0)
    monkeypatch.setattr(tiles.shutil, "disk_usage", lambda _: SimpleNamespace(free=4096))
    monkeypatch.setattr(tiles, "MAX_BATCH_BYTES", 99)
    assert "limit reached" in tiles.prepare(tmp_path, *SITE, fetch=True)["errors"][0]
    monkeypatch.setattr(tiles, "_open", lambda _: Reply(b"bad", 99))
    partial = tiles.prepare(tmp_path, 46.5, 7, 2000, fetch=True)
    assert len(partial["errors"]) == 2 and "limit reached" in partial["errors"][1]
    monkeypatch.setattr(tiles, "MAX_ENTRIES", 0)
    with pytest.raises(ValueError, match="Too many files"):
        tiles.prepare(tmp_path, *SITE)


def test_writer_releases_capacity_after_cancel_and_timeout(tmp_path, monkeypatch, free_space):
    cache = tmp_path / dem.MANAGED
    with pytest.raises(KeyboardInterrupt), tiles._writer(cache) as stage:
        stage.write_bytes(b"partial")
        with pytest.raises(ValueError, match="in progress"):
            tiles.clear(tmp_path, *SITE)
        raise KeyboardInterrupt
    assert not stage.exists()
    ticks = iter((0, 0, tiles.BATCH_SECONDS + 1))
    monkeypatch.setattr(tiles, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(tiles, "_open", lambda _: Reply(b"a"))
    result = tiles.prepare(tmp_path, *SITE, fetch=True)
    assert result["errors"] and not result["available"] and not stage.exists()
    assert tiles.clear(tmp_path, *SITE)["removed"] == 0


def test_refuse_cache_symlinks(tmp_path):
    outside = tmp_path / "manual"
    outside.mkdir()
    manual = outside / f"{NAME}.tif"
    manual.write_bytes(b"keep")
    cache = tmp_path / dem.MANAGED
    cache.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="cache directory"):
        tiles.clear(tmp_path, *SITE)
    cache.unlink()
    cache.mkdir()
    (cache / manual.name).symlink_to(manual)
    assert tiles.clear(tmp_path, *SITE)["removed"] == 0
    assert dem.DEM(tmp_path).path_for(85, 8) is None
    assert manual.read_bytes() == b"keep"


def test_height_gaps_stay_distinct_from_sea_level(tmp_path):
    grid = np.zeros((3, 3), dtype=">i2")
    grid[0, 0] = -32768
    grid.tofile(tmp_path / dem.hgt_name(-1, -1))
    reader = dem.DEM(tmp_path, cache=1)
    assert np.isnan(reader.height(-0.1, -0.9, missing=np.nan)).all()
    assert np.isnan(reader.height(-0.1, 0.1, missing=np.nan)).all()
    heights = reader.height(-0.9, [-0.1, 0.1], missing=np.nan)
    assert heights[0] == 0 and np.isnan(heights[1])
    assert reader.height(-0.9, [-0.1, 0.1]).tolist() == [0.0, 0.0]
    assert reader.available_tiles == {(-1, -1)} and reader.missing_tiles == {(-1, 0)}


def test_decoder_bounds_precede_allocation_and_limit_inflation(tmp_path, monkeypatch):
    path = dem.write_geotiff(tmp_path / "x.tif", np.zeros((3, 4)), 47, 7, 0.1)
    data = bytearray(path.read_bytes())
    # The generated IFD starts at byte 8. Limit dimensions, then ask for
    # fewer pixels than the actual compressed block would expand to.
    for width, message in [(dem.MAX_GRID_SIDE + 1, "dimensions"), (2, "oversized")]:
        struct.pack_into("<I", data, 18, width)
        path.write_bytes(data)
        with pytest.raises(ValueError, match=message):
            dem.read_geotiff(path)
    struct.pack_into("<I", data, 14, 1 << 30)
    path.write_bytes(data)
    with pytest.raises(ValueError, match="metadata"):
        dem.read_geotiff(path)
    monkeypatch.setattr(dem, "MAX_TILE_BYTES", 100)
    with pytest.raises(ValueError, match="tile size"):
        dem.read_geotiff(path)
