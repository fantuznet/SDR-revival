"""The browser can revisit a map without re-running the DSP calculation."""

import asyncio
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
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


@pytest.fixture
def slow_maps(maps, monkeypatch):
    """Maps that take until `ready` is set. `calls` holds each frequency asked for."""
    client, _ext, _store, _ = maps
    ready, calls = threading.Event(), []

    def worker(argv, *args, **kwargs):
        calls.append(argv[argv.index("--freq") + 1])
        assert ready.wait(10)
        return {"source": "store", "layers": {"measured_db": [[None]]}, "note": calls[-1]}

    monkeypatch.setattr(rfmap, "sdrdsp_json", worker)
    with ThreadPoolExecutor(8) as pages:

        def ask(freq):
            before = len(calls)
            page = pages.submit(client.get, f"/api/rfmap?freq={freq}")
            time.sleep(0.2)  # long enough to reach the queue
            return page, len(calls) - before

        yield ask, ready, calls
        ready.set()


def test_two_pages_share_one_calculation_of_the_same_map(slow_maps):
    ask, ready, calls = slow_maps
    first, _ = ask("145M")
    second, started = ask("145M")
    assert not started
    ready.set()
    one, two = first.result(5), second.result(5)
    assert one.status_code == two.status_code == 200 and one.content == two.content
    assert calls == ["145000000"]


def test_another_map_waits_for_its_turn(slow_maps):
    ask, ready, calls = slow_maps
    first, _ = ask("145M")
    second, started = ask("433M")
    third, _ = ask("433M")
    assert not started and not first.done()
    ready.set()
    assert first.result(5).json()["note"] == "145000000"
    assert second.result(5).json()["note"] == third.result(5).json()["note"] == "433000000"
    assert calls == ["145000000", "433000000"]


def test_waiting_for_a_turn_is_bounded(slow_maps, monkeypatch):
    ask, ready, calls = slow_maps
    monkeypatch.setattr(rfmap, "WAIT_S", 0.5)
    monkeypatch.setattr(rfmap, "MAX_WAITING", 1)
    first, _ = ask("145M")
    second, _ = ask("433M")
    refused = ask("7M")[0].result(5)  # one page waits already
    late = second.result(5)
    for answer in (refused, late):
        assert answer.status_code == 409 and "another page" in answer.json()["detail"]
    ready.set()
    assert first.result(5).status_code == 200 and calls == ["145000000"]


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

    def compute(owner):
        try:
            invent.sdrdsp_json(["rfmap"], slot=slot, owner=owner)
        finally:
            finished.set()

    async def scenario():
        messages = asyncio.Queue()
        messages.put_nowait({"type": "http.request", "body": b""})
        request = SimpleNamespace(receive=messages.get)
        runs = rfmap._Runs(slot)
        request_task = asyncio.create_task(runs.get(request, "map", compute))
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


def test_a_shared_calculation_stops_with_the_last_page_that_wants_it():
    """Closing one page must not take the map away from another."""
    stopped = threading.Event()

    class FakeSlot:
        def cancel(self, owner=None):
            stopped.set()

    def compute(owner):
        assert stopped.wait(10)
        raise invent.PanelError("cancelled")

    async def scenario():
        runs = rfmap._Runs(FakeSlot())
        lines = [asyncio.Queue() for _ in range(3)]
        pages = [
            asyncio.create_task(runs.get(SimpleNamespace(receive=line.get), key, compute))
            for line, key in zip(lines, ("map", "map", "other map"), strict=True)
        ]
        await asyncio.sleep(0.1)
        for line in (lines[2], lines[0]):  # a waiting page goes, then the one that began
            line.put_nowait({"type": "http.disconnect"})
            await asyncio.sleep(0.1)
        assert not stopped.is_set() and not pages[1].done()
        with pytest.raises(invent.PanelError, match="cancelled"):
            await asyncio.wait_for(pages[2], 3)
        lines[1].put_nowait({"type": "http.disconnect"})
        for page in pages[:2]:
            with pytest.raises(invent.PanelError, match="cancelled"):
                await asyncio.wait_for(page, 3)
        assert stopped.is_set()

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
