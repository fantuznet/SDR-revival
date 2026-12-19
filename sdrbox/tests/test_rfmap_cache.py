"""The browser can revisit a map without re-running the DSP calculation."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import rfmap


@pytest.fixture
def maps(tmp_path, monkeypatch):
    store = tmp_path / "rfmap"
    store.mkdir()
    monkeypatch.setenv("SDRDSP_DEM", str(tmp_path / "tiles"))
    calls = []

    def worker(argv, *args, **kwargs):
        calls.append(argv)
        return {"source": "store", "layers": {"measured_db": [[None]]}, "note": "1 µV"}

    monkeypatch.setattr(rfmap, "sdrdsp_json", worker)
    settings = SimpleNamespace(data_dir=tmp_path, location=(46.5, 7.0))
    ext = rfmap.make_extension(
        SimpleNamespace(rfmap_dir=str(store)), None, SimpleNamespace(settings=settings)
    )
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as client:
        yield client, ext, store, calls


def test_revisit_avoids_dsp_and_browser_storage(maps):
    client, ext, store, calls = maps
    first = client.get("/api/rfmap?freq=145M")
    assert first.headers["x-rfmap-cache"] == "miss" and first.json()["note"] == "1 µV"
    again = client.get("/api/rfmap?freq=145000000")
    assert again.headers["x-rfmap-cache"] == "hit" and again.content == first.content
    assert again.headers["cache-control"] == "no-store"
    assert len(calls) == 1

    # An import from outside the dashboard invalidates the computed map.
    (store / "areas").mkdir()
    (store / "areas" / "valley.json").write_text("{}")
    assert client.get("/api/rfmap").headers["x-rfmap-cache"] == "miss"
    assert client.get("/api/rfmap").headers["x-rfmap-cache"] == "hit"
    ext.directory.generation += 1
    assert client.get("/api/rfmap").headers["x-rfmap-cache"] == "miss"
    ext.data(["rfmap-point", "{}"])
    assert client.get("/api/rfmap").headers["x-rfmap-cache"] == "miss"


def test_same_coordinates_different_view_and_terrain_inputs(maps):
    client, _ext, store, _calls = maps
    assert not client.get("/api/rfmap").json()["spot"]
    assert client.get("/api/rfmap?lat=46.5&lon=7").json()["spot"]
    for query in ("freq=433M", "cells=101", "terrain=1", "elevation=1", "radius=5k", "count=8"):
        assert client.get("/api/rfmap?" + query).headers["x-rfmap-cache"] == "miss"
    tiles = store.parent / "tiles"
    tiles.mkdir()
    (tiles / "sample.hgt").write_bytes(b"tile")
    assert client.get("/api/rfmap?elevation=1").headers["x-rfmap-cache"] == "miss"
    assert client.get("/api/rfmap?terrain=1").headers["x-rfmap-cache"] == "miss"
    assert client.get("/api/rfmap").headers["x-rfmap-cache"] == "hit"


def test_cache_skips_uncertain_and_changing_inputs(maps, monkeypatch):
    client, _ext, _store, calls = maps
    stamps = iter([None, ("old",), ("new",), ("old",), ("old",), ("old",)])
    monkeypatch.setattr(rfmap, "input_stamp", lambda *a, **kw: next(stamps))
    actual = [client.get("/api/rfmap").headers["x-rfmap-cache"] for _ in range(4)]
    assert actual == ["miss", "miss", "miss", "hit"] and len(calls) == 3


def test_lru_capacity_expiry_and_inflight_clear(monkeypatch):
    monkeypatch.setattr(rfmap, "CACHE_MAX", 2)
    monkeypatch.setattr(rfmap, "CACHE_BYTES", 6)
    now = 0
    monkeypatch.setattr(rfmap, "time", SimpleNamespace(monotonic=lambda: now))
    cache = rfmap._MapCache()
    a, b, c = (1,), (2,), (3,)
    _, generation = cache.lookup(a)
    cache.remember(a, b"aa", generation)
    cache.remember(b, b"bb", generation)
    now = 300  # the old cache would already have expired
    assert cache.lookup(a)[0] == b"aa"
    cache.remember(c, b"cc", generation)
    assert cache.lookup(b)[0] is None and cache.lookup(a)[0] == b"aa"
    cache.remember(c, b"ccccc", generation)
    assert cache.lookup(a)[0] is None  # byte budget before the entry limit
    cache.remember(b, b"too big", generation)
    assert cache.lookup(b)[0] is None and cache.lookup(c)[0] == b"ccccc"
    now += rfmap.CACHE_S
    assert cache.lookup(c)[0] is None and cache._size == 0
    cache.clear()
    cache.remember(c, b"late", generation)
    assert cache.lookup(c)[0] is None
