"""The browser can revisit a map without re-running the DSP calculation."""

import asyncio
import sys
import threading
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import invent, rfmap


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


def test_delayed_disconnect_cannot_stop_or_replace_another_view(monkeypatch):
    slot = invent.Slot()
    first, second = threading.Event(), threading.Event()
    child = object()
    monkeypatch.setattr(invent.subprocess, "Popen", lambda *args, **kwargs: child)
    slot.start(["second"], "new map", True, owner=second)
    first.set()
    assert not slot.cancel(first)
    with pytest.raises(invent.PanelError, match="cancelled"):
        slot.start(["first"], "old map", True, owner=first)
    assert slot.busy() and not slot.done(child)


@pytest.mark.parametrize("cancel_handler", [False, True])
def test_disconnect_reaps_map_worker_and_releases_budget(tmp_path, monkeypatch, cancel_handler):
    helper = tmp_path / "sdrdsp"
    helper.mkdir()
    (helper / "__init__.py").write_text("")
    (helper / "panel.py").write_text("import time\ntime.sleep(30)\n")
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(tmp_path))
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    budget = threading.BoundedSemaphore(1)
    monkeypatch.setattr(invent, "_panel_slots", budget)
    slot = invent.Slot()
    finished = threading.Event()

    def compute(*, owner):
        try:
            invent.sdrdsp_json(["rfmap"], slot=slot, replace=True, owner=owner)
        finally:
            finished.set()

    async def scenario():
        messages = asyncio.Queue()
        messages.put_nowait({"type": "http.request", "body": b""})
        request = SimpleNamespace(receive=messages.get)
        request_task = asyncio.create_task(rfmap._map_for_request(request, slot, compute))
        try:
            while not slot.busy():
                if request_task.done():
                    await request_task
                    pytest.fail("worker never started")
                await asyncio.sleep(0.01)
            if cancel_handler:
                request_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request_task
            else:
                messages.put_nowait({"type": "http.disconnect"})
                with pytest.raises(invent.PanelError, match="cancelled"):
                    await request_task
            assert await asyncio.to_thread(finished.wait, 5)
            assert not slot.busy() and budget.acquire(blocking=False)
            budget.release()
        finally:
            slot.cancel()

    asyncio.run(asyncio.wait_for(scenario(), 15))


def test_answer_does_not_wait_for_a_watcher_whose_cancellation_was_swallowed():
    """The dashboard's middleware can lose a cancellation that meets another event."""
    swallowed = []

    async def receive():
        while True:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                if swallowed:
                    raise
                swallowed.append(True)

    async def answer():
        async with invent.slot_owner(SimpleNamespace(receive=receive), invent.Slot()):
            await asyncio.sleep(0)  # the watcher is waiting now

    async def scenario():
        task = asyncio.create_task(answer())
        done, _ = await asyncio.wait([task], timeout=2)
        task.cancel()
        return bool(done)

    assert asyncio.run(scenario()) and swallowed
