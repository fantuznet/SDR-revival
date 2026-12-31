"""Invent and RF map panels: the API around `python3 -m sdrdsp.panel`."""

import asyncio
import json
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from sdrbox import invent, rfmap

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def sdrdsp_here(monkeypatch):
    # sdrdsp from this checkout, run with this interpreter (it has numpy).
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(ROOT))


def _app(module, tmp_path, location=None, **args):
    settings = SimpleNamespace(data_dir=tmp_path / "data", location=location)
    manager = SimpleNamespace(settings=settings)
    ext = module.make_extension(SimpleNamespace(**args), None, manager)
    app = FastAPI()
    ext.routes(app)
    return ext, TestClient(app)


def _recording(folder: Path, name="rec"):
    import numpy as np

    folder.mkdir(parents=True, exist_ok=True)
    meta = {
        "global": {"core:datatype": "ci16_le", "core:sample_rate": 8000.0, "core:version": "1.0.0"},
        "captures": [{"core:sample_start": 0, "core:frequency": 143.049e6}],
    }
    (folder / f"{name}.sigmf-meta").write_text(json.dumps(meta))
    noise = np.random.default_rng(2).normal(0, 300, 2 * 8000 * 3).astype("<i2")
    (folder / f"{name}.sigmf-data").write_bytes(noise.tobytes())


def test_catalogue_follows_the_country(tmp_path):
    settings = SimpleNamespace(data_dir=tmp_path / "data", location=None, country=None)
    ext = invent.make_extension(SimpleNamespace(), None, SimpleNamespace(settings=settings))

    def live(name):
        return next(i["live"] for i in ext.catalogue()["inventions"] if i["name"] == name)

    assert live("aprs")["freq"] == 144.8e6 and not live("pmr446")["absent"]
    settings.country = "US"  # `regions:` changed and was read again
    assert live("aprs")["freq"] == 144.39e6 and "FRS and GMRS" in live("pmr446")["absent"]


def test_catalogue_demo_and_cache(tmp_path):
    ext, c = _app(invent, tmp_path)
    cat = c.get("/api/invent").json()
    assert cat["available"]
    names = {i["name"]: i for i in cat["inventions"]}
    assert len(names) >= 24 and "meteors" in names
    m = names["meteors"]
    assert {"inventiveness", "usefulness", "difficulty", "score", "doc", "references"} <= set(m)
    assert m["doc"].startswith("Meteor scatter")
    r = c.post("/api/invent/meteors/demo", json={"seed": 2}, headers={"X-Sdrbox": "1"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["ok"] and res["how"] == "demo" and res["result"]["found"]
    # Deterministic per seed: the second answer comes from the cache.
    assert c.post("/api/invent/meteors/demo", json={"seed": 2}).json()["time"] == res["time"]
    assert c.post("/api/invent/nope/demo", json={}).status_code == 404
    assert c.post("/api/invent/meteors/demo", json={"seed": "x"}).status_code == 422
    assert c.post("/api/invent/meteors/demo", json={"seed": 2**40}).status_code == 422
    # The deterministic demo cache has an explicit LRU bound.
    for seed in range(invent.DEMO_CACHE_ENTRIES + 5):
        ext.cache_demo(("meteors", seed), {"time": 1_800_000_000.0, "seed": seed})
    assert len(ext._demos) == invent.DEMO_CACHE_ENTRIES
    assert ("meteors", 0) not in ext._demos
    assert ext._demo_bytes == sum(size for _, size in ext._demos.values())
    old = ("meteors", -1)
    ext.cache_demo(old, {"time": invent.time.time() - invent.DEMO_CACHE_TTL_S - 1})
    assert ext.demo_cached(old) is None
    assert ext._demo_bytes == sum(size for _, size in ext._demos.values())


def test_demo_computation_budget_releases_after_error(tmp_path, monkeypatch):
    ext, c = _app(invent, tmp_path)
    assert ext._demo_slots.acquire(blocking=False)
    try:
        r = c.post("/api/invent/meteors/demo", json={"seed": 88})
        assert r.status_code == 429
    finally:
        ext._demo_slots.release()

    def fail(_args):
        raise invent.PanelError("demo failed")

    monkeypatch.setattr(ext, "analyse", fail)
    assert c.post("/api/invent/meteors/demo", json={"seed": 89}).status_code == 422
    assert ext._demo_slots.acquire(blocking=False)
    ext._demo_slots.release()


def test_cancelled_demo_request_keeps_slot_until_worker_finishes(tmp_path, monkeypatch):
    import asyncio
    import contextlib
    import threading

    ext, c = _app(invent, tmp_path)
    c.get("/api/invent")  # cache catalogue before replacing the analyser
    endpoint = next(
        route.endpoint for route in c.app.routes if route.path == "/api/invent/{name}/demo"
    )
    started, finish = threading.Event(), threading.Event()

    def slow(_args):
        started.set()
        finish.wait(10)
        return {"ok": True}

    monkeypatch.setattr(ext, "analyse", slow)

    async def scenario():
        task = asyncio.create_task(endpoint("meteors", {"seed": 91}))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        assert not ext._demo_slots.acquire(blocking=False)
        finish.set()
        for _ in range(100):
            if ext._demo_slots.acquire(blocking=False):
                ext._demo_slots.release()
                return
            await asyncio.sleep(0.01)
        pytest.fail("demo worker did not release its computation slot")

    asyncio.run(scenario())


def test_run_only_reads_the_data_folder(tmp_path):
    _recording(tmp_path / "data" / "recordings" / "a")
    (tmp_path / "data" / "notes.md").write_text("not an input")
    (tmp_path / "secret.csv").write_text("1,2\n")
    _ext, c = _app(invent, tmp_path)
    files = c.get("/api/invent/files").json()["files"]
    assert [f["path"] for f in files] == ["recordings/a/rec.sigmf-meta"]
    r = c.post(
        "/api/invent/meteors/run",
        json={"path": "recordings/a/rec.sigmf-meta", "set": {"snr": 20}},
    )
    assert r.status_code == 200, r.text
    assert r.json()["input"] == "recordings/a/rec.sigmf-meta"
    assert r.json()["result"]["count"] == 0
    for bad in ("../secret.csv", "/etc/passwd", "recordings", ""):
        assert c.post("/api/invent/meteors/run", json={"path": bad}).status_code == 422, bad
    r = c.post(
        "/api/invent/meteors/run",
        json={"path": "recordings/a/rec.sigmf-meta", "set": {"a=b": 1}},
    )
    assert r.status_code == 422
    # A broken input is an answer, not a crash.
    r = c.post(
        "/api/invent/hydrogen/run", json={"path": "recordings/a/rec.sigmf-meta", "set": {"x": "y"}}
    )
    assert r.status_code in (200, 422)


def test_input_catalogue_has_incremental_limits_and_reports_partial(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(invent, "MAX_FILES", 3)
    monkeypatch.setattr(invent, "MAX_SCAN_ENTRIES", 10)
    monkeypatch.setattr(invent, "MAX_SCAN_DIRS", 4)
    monkeypatch.setattr(invent, "MAX_DEPTH", 1)
    for i in range(20):
        (data / f"input-{i}.json").write_text("{}")
    listing = invent.input_listing(data)
    assert listing["partial"] and len(listing["files"]) == 3
    assert listing["scanned_entries"] <= invent.MAX_SCAN_ENTRIES
    assert "limit" in listing["reason"]

    deep = data / "a" / "b"
    deep.mkdir(parents=True)
    (deep / "hidden.json").write_text("{}")
    monkeypatch.setattr(invent, "MAX_SCAN_ENTRIES", 100)
    listing = invent.input_listing(data)
    assert listing["partial"] and "depth limit" in listing["reason"]
    assert all(item["path"] != "a/b/hidden.json" for item in listing["files"])


def test_one_experiment_at_a_time_and_cancel(tmp_path):
    import threading

    ext, c = _app(invent, tmp_path)
    c.get("/api/invent")
    # Something slow in the slot: the status shows it, a second run is refused.
    slow = ext.slot.start([sys.executable, "-c", "import time; time.sleep(30)"], "demo slow", False)
    try:
        assert ext.status()["running"]["what"] == "demo slow"
        r = c.post("/api/invent/meteors/demo", json={"seed": 9})
        assert r.status_code == 409 and "still running" in r.json()["detail"]
        assert c.post("/api/invent/cancel").json() == {"cancelled": True}
        assert slow.wait(5) is not None and ext.status() is None
        assert ext.slot.done(slow)  # it was cancelled, not finished
    finally:
        slow.kill()
    # A run cancelled from the page answers 499 at once.
    out = {}

    def run():
        out["r"] = invent.sdrdsp_json(["catalogue"], slot=ext.slot)

    ext.slot.start([sys.executable, "-c", "import time; time.sleep(30)"], "x", False)
    ext.slot.cancel()
    t = threading.Thread(target=run)
    t.start()
    t.join(30)
    assert out["r"]["inventions"]  # the slot is free again after a cancel


def test_sdrdsp_json_cancel_and_timeout(tmp_path, monkeypatch):
    import threading
    import time

    script = tmp_path / "sdrdsp" / "panel.py"
    script.parent.mkdir()
    (script.parent / "__init__.py").write_text("")
    script.write_text("import time\ntime.sleep(30)\n")
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(tmp_path))
    slot = invent.Slot()
    err = {}

    def run():
        try:
            invent.sdrdsp_json(["x"], slot=slot)
        except invent.PanelError as exc:
            err["e"] = str(exc)

    t = threading.Thread(target=run)
    t.start()
    for _ in range(100):
        if slot.busy():
            break
        time.sleep(0.05)
    t0 = time.monotonic()
    assert slot.cancel()
    t.join(10)
    assert err["e"] == "cancelled" and time.monotonic() - t0 < 5
    with pytest.raises(invent.PanelError, match="longer than"):
        invent.sdrdsp_json(["x"], timeout=0.5)
    # A newer run replaces the older one instead of waiting for it.
    t = threading.Thread(target=run)
    t.start()
    for _ in range(100):
        if slot.busy():
            break
        time.sleep(0.05)
    with pytest.raises(invent.PanelError, match="longer than"):
        invent.sdrdsp_json(["x"], timeout=0.5, slot=slot, replace=True)
    t.join(10)
    assert err["e"] == "cancelled"


def test_sdrdsp_json_kills_bounded_output_overflow(tmp_path, monkeypatch):
    script = tmp_path / "sdrdsp" / "panel.py"
    script.parent.mkdir()
    (script.parent / "__init__.py").write_text("")
    script.write_text(
        "import sys,time\n"
        "stream = sys.stdout.buffer if sys.argv[1] == 'stdout' else sys.stderr.buffer\n"
        "stream.write(b'x' * 4096); stream.flush(); time.sleep(5)\n"
    )
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(tmp_path))
    monkeypatch.setattr(invent, "PANEL_STDOUT_MAX", 1024)
    monkeypatch.setattr(invent, "PANEL_STDERR_MAX", 1024)
    started, start = [], invent.Slot.start

    def kept(self, *args, **kwargs):
        started.append(start(self, *args, **kwargs))
        return started[-1]

    monkeypatch.setattr(invent.Slot, "start", kept)
    with pytest.raises(invent.PanelError, match="panel child stdout exceeded 1024 bytes"):
        invent.sdrdsp_json(["stdout"], timeout=10)
    with pytest.raises(invent.PanelError, match="panel child stderr exceeded 1024 bytes"):
        invent.sdrdsp_json(["stderr"], timeout=10)
    # Of these two alone: an app of an earlier test may still ask something in the background.
    mine = tuple(f"-{proc.pid}" for proc in started)
    assert len(mine) == 2 and all(proc.poll() is not None for proc in started)
    assert not [t for t in threading.enumerate() if t.name.endswith(mine)]


def test_panel_budget_released_after_busy_slot_and_spawn_failure(tmp_path, monkeypatch):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(invent, "_panel_slots", slots)
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", str(tmp_path / "missing"))
    with slots, pytest.raises(invent.PanelError, match="still running"):
        invent.sdrdsp_json(["x"])
    with pytest.raises(invent.PanelError, match="not found"):
        invent.sdrdsp_json(["x"])
    assert slots.acquire(blocking=False)


def test_without_sdrdsp_the_panel_says_why(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", str(tmp_path / "no-python"))
    _ext, c = _app(invent, tmp_path)
    res = c.get("/api/invent").json()
    assert not res["available"] and "not found" in res["why"]
    assert c.post("/api/invent/meteors/demo", json={}).status_code == 503


def test_rfmap_demo_without_data(tmp_path):
    _ext, c = _app(rfmap, tmp_path, location=(46.5, 7.0), rfmap_dir=str(tmp_path / "empty"))
    r = c.get("/api/rfmap", params={"freq": "145M", "radius": "10k", "cells": 41})
    assert r.status_code == 200, r.text
    none = r.json()
    assert none["source"] == "none" and "Nothing known" in none["note"] and none["sites"] == []
    # The made-up town only when asked for.
    m = c.get("/api/rfmap", params={"freq": "145M", "radius": "10k", "cells": 41, "demo": 1}).json()
    assert m["source"] == "demo"
    assert m["cells"] == 41 and len(m["layers"]["score"]) == 41
    assert set(m["layers"]) >= {"score", "noise_db", "inband_dbm", "overload_dbm", "category"}
    assert len(m["sites"]) == 5 and m["has_location"]
    assert [b["band"] for b in m["strip"]][:2] == ["80 m", "40 m"]
    # Cached: same answer, same time.
    assert (
        c.get(
            "/api/rfmap", params={"freq": "145M", "radius": "10k", "cells": 41, "demo": 1}
        ).json()["time"]
        == m["time"]
    )


def test_rfmap_rejects_implicit_demo_and_old_helper(tmp_path, monkeypatch):
    _ext, c = _app(rfmap, tmp_path, location=(46.5, 7.5))
    for response in (
        {"source": "demo", "layers": {"measured_db": [[None]]}},
        {"source": "store", "layers": {"score": [[1]]}},
    ):
        monkeypatch.setattr(rfmap, "sdrdsp_json", lambda *a, result=response, **kw: result)
        reply = c.get("/api/rfmap")
        assert reply.status_code == 422
        assert "sdrbox and sdrdsp" in reply.json()["detail"]


def test_terrain_status_area_input_and_offline_reuse(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRDSP_DEM", str(tmp_path / "dem"))
    ext, c = _app(rfmap, tmp_path, location=None, rfmap_dir=str(tmp_path / "rf"))
    url = "/api/rfmap/terrain"
    args = {"lat": "46.5", "lon": "7.5", "radius": "2k"}
    for params in ({}, {**args, "lat": "nan"}, {**args, "lon": "181"}, {**args, "radius": "90k"}):
        assert c.post(url, params=params, headers=CSRF).status_code == 422
    assert c.get(url, params=args).json()["missing"] == 1
    assert not (tmp_path / "dem").exists()
    assert c.get(url, params={**args, "lat": "-0.000001"}).status_code == 200
    # Seed an operator's existing local tile. No fetch is needed.
    (tmp_path / "dem").mkdir()
    path = tmp_path / "dem/N46E007.hgt"
    path.write_bytes(b"\x01\x9a" * 25)
    reply = c.post(url, params=args, headers=CSRF)
    assert reply.json()["available"] == 1 and reply.json()["downloaded"] == 0
    assert c.get(url, params={**args, "radius": "50k"}).json()["total"] > 1
    assert c.delete(url, params=args, headers=CSRF).json()["removed"] == 0
    assert path.exists()
    result = c.get("/api/rfmap", params={**args, "elevation": 1}).json()
    assert result["layers"]["elevation_m"][0][0] == 410.0
    assert c.post(url + "/cancel", headers=CSRF).json() == {"cancelled": False}
    assert not ext.terrain_slot.busy()


def test_terrain_exclusive_reservation_and_generation_after_failure(tmp_path, monkeypatch):
    ext, c = _app(rfmap, tmp_path)
    url = "/api/rfmap/terrain?lat=46.5&lon=7.5&radius=15k"
    started, release = threading.Event(), threading.Event()

    def download(args, timeout, slot):
        assert args[:2] == ["rfmap-terrain", "fetch"]
        assert timeout == rfmap.FETCH_TIMEOUT_S and slot is ext.terrain_slot
        started.set()
        assert release.wait(5)
        raise invent.PanelError("cancelled")

    monkeypatch.setattr(rfmap, "sdrdsp_json", download)
    replies = []
    worker = threading.Thread(target=lambda: replies.append(c.post(url, headers=CSRF)))
    worker.start()
    try:
        assert started.wait(3)
        assert c.delete(url, headers=CSRF).status_code == 409
        assert c.get(url).status_code == 409
    finally:
        release.set()
        worker.join(5)
    assert replies[0].json()["detail"] == "cancelled"
    assert ext._terrain_generation == 1
    assert ext._terrain_gate.acquire(blocking=False)
    ext._terrain_gate.release()


def test_rfmap_uses_the_store_and_location(tmp_path):
    store = tmp_path / "rfmap"
    store.mkdir()
    (store / "transmitters.json").write_text(
        json.dumps(
            [{"kind": "fm", "lat": 46.52, "lon": 7.02, "name": "t", "eirp_dbm": 70.0,
              "bands": [[87.5e6, 108e6]], "source": "test"}]
        )
    )  # fmt: skip
    _ext, c = _app(rfmap, tmp_path, location=(46.5, 7.0), rfmap_dir=str(store))
    m = c.get("/api/rfmap", params={"freq": "98M", "radius": "5k", "cells": 21}).json()
    assert m["source"] == "store" and "Only imported lists" in m["note"]
    assert m["centre"] == [46.5, 7.0] and m["scene"]["emitters"] == 1
    assert m["emitters"][0]["inband"] is True
    demo = c.get(
        "/api/rfmap", params={"freq": "98M", "radius": "5k", "cells": 21, "demo": 1}
    ).json()
    assert demo["source"] == "demo"


def test_rfmap_refuses_bad_input(tmp_path):
    _ext, c = _app(rfmap, tmp_path, location=None, rfmap_dir=None)
    assert c.get("/api/rfmap", params={"freq": "99G"}).status_code == 422
    assert c.get("/api/rfmap", params={"freq": "abc"}).status_code == 422
    assert c.get("/api/rfmap", params={"radius": "3k"}).status_code == 422


FIX = ROOT / "tests" / "fixtures" / "rfmap"
CSRF = {"X-Sdrbox": "1"}


def test_rfmap_data_import_forget_and_spot(tmp_path):
    store = tmp_path / "rfmap"
    _ext, c = _app(rfmap, tmp_path, location=(46.51, 7.0), rfmap_dir=str(store))
    q = {"freq": "145M", "radius": "10k", "cells": 21}
    m = c.get("/api/rfmap", params=q).json()
    assert m["source"] == "none" and m["needs_data"]
    d = c.get("/api/rfmap/data", params={"radius": "10k"}).json()
    assert d["areas"] == [] and d["coverage"]["fraction"] == 0.0 and d["folder"] == str(store)
    # An Overpass answer got on another computer: the map is real at once.
    r = c.post(
        "/api/rfmap/import",
        params={"kind": "overpass"},
        content=(FIX / "overpass.json").read_bytes(),
        headers=CSRF,
    )
    assert r.status_code == 200, r.text
    assert r.json()["added"] > 0 and len(r.json()["areas"]) == 1
    m = c.get("/api/rfmap", params=q).json()
    assert m["source"] == "store" and m["data"]["fraction"] == 1.0 and m["note"] == ""
    r = c.post(
        "/api/rfmap/import",
        params={"kind": "transmitters"},
        content=(FIX / "transmitters.csv").read_bytes(),
        headers=CSRF,
    )
    assert r.json()["imports"] == {"transmitters": 3}
    assert (
        c.post("/api/rfmap/import", params={"kind": "nope"}, content=b"x", headers=CSRF).status_code
        == 422
    )
    assert (
        c.post("/api/rfmap/import", params={"kind": "wigle"}, content=b"", headers=CSRF).status_code
        == 400
    )
    bad = c.post("/api/rfmap/import", params={"kind": "overpass"}, content=b"<html>", headers=CSRF)
    assert bad.status_code == 422 and "JSON" in bad.json()["detail"]
    # Another spot than the box: no data there yet, the box stays where it is.
    far = c.get("/api/rfmap", params={**q, "lat": 48.5, "lon": 9.0}).json()
    assert far["spot"] and far["needs_data"] and far["has_location"]
    assert c.get("/api/rfmap", params={**q, "lat": 95, "lon": 8}).status_code == 422
    assert c.get("/api/rfmap", params={**q, "lat": 47}).status_code == 422
    text = c.get("/api/rfmap/query", params={"lat": 47.0, "lon": 8.0, "radius": "5k"})
    assert text.status_code == 200 and "[out:json]" in text.text
    assert "attachment" in text.headers["content-disposition"]
    area = r.json()["areas"][0]["id"]
    gone = c.delete(f"/api/rfmap/data/{area}").json()
    assert gone["removed"] and gone["areas"] == []
    assert c.delete("/api/rfmap/data/..%2Fx").status_code in (404, 422)
    assert c.get("/api/rfmap", params=q).json()["source"] == "store"  # transmitters still there


def test_rfmap_import_reserves_before_reading_and_bounds_temp(tmp_path, monkeypatch):
    ext, c = _app(rfmap, tmp_path, location=(46.51, 7.0), rfmap_dir=str(tmp_path / "rfmap"))
    endpoint = next(route.endpoint for route in c.app.routes if route.path == "/api/rfmap/import")

    class Upload:
        def __init__(self, chunks):
            self.chunks = chunks
            self.read = False

        async def stream(self):
            self.read = True
            for chunk in self.chunks:
                yield chunk

    async def scenario():
        busy_upload = Upload([b"must not be read"])
        assert ext._data_gate.acquire(blocking=False)
        try:
            with pytest.raises(HTTPException) as busy:
                await endpoint(busy_upload, "wigle", False)
            assert busy.value.status_code == 409 and not busy_upload.read
        finally:
            ext._data_gate.release()

        monkeypatch.setattr(rfmap, "MAX_IMPORT_BYTES", 8)
        real_mkstemp = tempfile.mkstemp

        def local_temp(**kwargs):
            return real_mkstemp(dir=tmp_path, **kwargs)

        monkeypatch.setattr(rfmap.tempfile, "mkstemp", local_temp)
        with pytest.raises(HTTPException) as large:
            await endpoint(Upload([b"12345", b"6789"]), "wigle", False)
        assert large.value.status_code == 413
        assert list(tmp_path.glob("sdrbox-rfmap-*.import")) == []
        assert ext._data_gate.acquire(blocking=False)
        ext._data_gate.release()

    asyncio.run(scenario())


def test_cancelled_rfmap_import_worker_keeps_and_releases_ownership(tmp_path, monkeypatch):
    ext, c = _app(rfmap, tmp_path, location=(46.51, 7.0), rfmap_dir=str(tmp_path / "rfmap"))
    endpoint = next(route.endpoint for route in c.app.routes if route.path == "/api/rfmap/import")
    real_mkstemp = tempfile.mkstemp
    monkeypatch.setattr(
        rfmap.tempfile,
        "mkstemp",
        lambda **kwargs: real_mkstemp(dir=tmp_path, **kwargs),
    )
    started, finish = threading.Event(), threading.Event()
    upload_path = []

    def slow_import(argv, _timeout, slot):
        assert slot is ext.data_slot
        upload_path.append(Path(argv[2]))
        started.set()
        assert finish.wait(5)
        return {"ok": True}

    monkeypatch.setattr(rfmap, "sdrdsp_json", slow_import)

    class Upload:
        async def stream(self):
            yield b"small import"

    async def scenario():
        task = asyncio.create_task(endpoint(Upload(), "wigle", False))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert upload_path[0].exists()
        assert not ext._data_gate.acquire(blocking=False)
        finish.set()
        for _ in range(200):
            if ext._data_gate.acquire(blocking=False):
                ext._data_gate.release()
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("cancelled import worker did not release its ingestion slot")
        assert not upload_path[0].exists()

    asyncio.run(scenario())


def test_rfmap_fetch_needs_a_place_and_reports_offline(tmp_path, monkeypatch):
    _ext, c = _app(rfmap, tmp_path, location=None, rfmap_dir=str(tmp_path / "rfmap"))
    r = c.post("/api/rfmap/fetch", json={"radius": "10k"}, headers=CSRF)
    assert r.status_code == 422 and "position" in r.json()["detail"]
    assert (
        c.post(
            "/api/rfmap/fetch", json={"radius": "3k", "lat": 1, "lon": 1}, headers=CSRF
        ).status_code
        == 422
    )
    # Nowhere to fetch from: the sandbox and CI have no Overpass.
    monkeypatch.setenv("SDRDSP_OVERPASS", "http://127.0.0.1:9/api/interpreter")
    r = c.post("/api/rfmap/fetch", json={"lat": 46.5, "lon": 7.0, "radius": "2k"}, headers=CSRF)
    assert r.status_code == 502 and "offline?" in r.json()["detail"]
    assert "urlopen" not in r.json()["detail"] and "127.0.0.1" not in r.json()["detail"]


def _radio_manager(demo=False, location=(46.51, 7.0), busy=False, gps=None):
    from sdrbox.config import DeviceSpec
    from sdrbox.inventory import Device
    from sdrbox.leases import LeaseManager

    def radio(driver, serial, remote=False, plugged=True):
        spec = DeviceSpec(driver, {"driver": driver})
        extra = (("remote", "tcp://pi:55132"),) if remote else ()
        dev = Device(driver, serial, extra=extra) if plugged else None
        return SimpleNamespace(spec=spec, device=dev, problem=None if plugged else "not found")

    resolved = {
        "rtl": radio("rtlsdr", "0001"),
        "hackrf": radio("hackrf", "abcd"),
        "pi": radio("rtlsdr", "0002", remote=True),
        "gone": radio("airspy", "x", plugged=False),
    }
    jobs = {"hackrf": [SimpleNamespace(name="adsb")]} if busy else {}
    log = []

    def stop(name):
        log.append(("stop", name))
        jobs.pop("hackrf", None)

    def start(name):
        log.append(("start", name))
        jobs["hackrf"] = [SimpleNamespace(name=name)]

    return SimpleNamespace(
        log=log,
        stop_station=stop,
        start_station=start,
        kept=lambda device: None,  # nothing is planned
        put_back=lambda name, by: start(name),
        settings=SimpleNamespace(demo=demo, location=location, data_dir=None),
        resolved=resolved,
        device_key=lambda name: name,
        supervisor=SimpleNamespace(active_on=lambda key: jobs.get(key, [])),
        leases=LeaseManager(),
        gps=gps,
    )


def test_measurer_radios_position_and_one_reading():
    from sdrbox import rfmeasure

    calls = []

    def runner(argv, timeout):
        calls.append(argv)
        row = {"event": "noisemap", "band": [1, 2], "gain": 30, "floor_db": -77.4, "peak_db": -40.0,
               "signals": 2, "clip_pct": 0.0}  # fmt: skip
        return 0, "noise\n" + json.dumps(row) + "\n"

    man = _radio_manager(busy=True)
    m = rfmeasure.Measurer(man, runner=runner, clock=lambda: 1000.0)
    radios = {r["device"]: r for r in m.radios(145e6)}
    assert radios["rtl"]["ok"] and radios["rtl"]["gain"] == 30.0
    assert not radios["hackrf"]["ok"] and "adsb" in radios["hackrf"]["why"]
    assert radios["hackrf"]["take_over"] and not radios["rtl"]["take_over"]
    assert "edge node" in radios["pi"]["why"] and "not found" in radios["gone"]["why"]
    assert "does not reach" in {r["device"]: r for r in m.radios(3e9)}["rtl"]["why"]
    p = m.measure("rtl", 145e6, {"lat": 46.6, "lon": 7.1, "source": "device", "acc_m": 8})
    assert p["floor_db"] == -77.4 and p["source"] == "device" and p["acc_m"] == 8.0
    assert p["time"] == 1000.0 and p["device"] == "rtl" and "simulated" not in p
    argv = calls[0]
    assert "noisemap" in argv and "rtlsdr:serial=0001" in argv
    assert argv[argv.index("--bands") + 1] == "144500000:145500000"
    assert man.leases.holder("rtl") is None  # given back
    # No position given: a fresh GPS fix, else the box.
    assert m.position({})["source"] == "box"
    man.gps = SimpleNamespace(last_fix={"lat": 47.0, "lon": 8.0, "time": 900.0})
    assert m.position({}) == {"lat": 47.0, "lon": 8.0, "source": "gps"}
    man.gps.last_fix["time"] = 0.0  # stale
    assert m.position({})["source"] == "box"
    man.settings.location = None
    with pytest.raises(rfmeasure.MeasureError, match="no position"):
        m.position({})
    with pytest.raises(rfmeasure.MeasureError) as busy:
        m.measure("hackrf", 145e6, {"lat": 1, "lon": 1})
    assert busy.value.status == 409 and "pause its station" in str(busy.value)
    # Taken over: the station pauses for the reading and starts again.
    took = m.measure("hackrf", 145e6, {"lat": 1, "lon": 1, "take_over": True})
    assert took["paused"] == ["adsb"] and man.log == [("stop", "adsb"), ("start", "adsb")]
    assert "hackrf:serial=abcd" in calls[-1] and man.leases.holder("hackrf") is None
    with pytest.raises(rfmeasure.MeasureError):
        m.measure("nope", 145e6, {"lat": 1, "lon": 1})
    with pytest.raises(rfmeasure.MeasureError, match="failed"):
        rfmeasure.Measurer(man, runner=lambda a, t: (1, "usb error")).measure(
            "rtl", 145e6, {"lat": 1, "lon": 1}
        )


def test_rfmap_measure_route_in_demo_mode(tmp_path):
    store = tmp_path / "rfmap"
    manager = _radio_manager(demo=True)
    ext = rfmap.make_extension(SimpleNamespace(rfmap_dir=str(store)), None, manager)
    app = FastAPI()
    ext.routes(app)
    c = TestClient(app)
    radios = c.get("/api/rfmap/radios", params={"freq": "145M"}).json()["radios"]
    assert {r["device"] for r in radios if r["ok"]} >= {"rtl", "hackrf"}
    for k, (la, lo) in enumerate([(46.53, 6.97), (46.49, 7.03), (46.5, 7.0)]):
        r = c.post(
            "/api/rfmap/measure",
            json={"device": "rtl", "freq": "145M", "lat": la, "lon": lo, "source": "picked"},
            headers=CSRF,
        )
        assert r.status_code == 200, r.text
        assert r.json()["point"]["simulated"] and r.json()["total"] == k + 1
    town = c.post("/api/rfmap/measure", json={"device": "rtl", "freq": "145M"}, headers=CSRF).json()
    assert town["point"]["source"] == "box"
    m = c.get("/api/rfmap", params={"freq": "145M", "radius": "5k", "cells": 21}).json()
    assert m["source"] == "measured" and len(m["measured"]["points"]) == 4
    noisy = max(m["measured"]["points"], key=lambda p: p["floor_db"])
    assert (noisy["lat"], noisy["lon"]) == (46.53, 6.97)  # the demo field's noisy patch
    csv = c.get("/api/rfmap/measurements.csv")
    assert (
        csv.status_code == 200
        and csv.text.count("\n") == 5
        and "attachment" in csv.headers["content-disposition"]
    )
    bad = c.post("/api/rfmap/measure", json={"device": "rtl", "freq": "99G"}, headers=CSRF)
    assert bad.status_code == 422
    assert c.post("/api/rfmap/measure", json={"freq": "145M"}, headers=CSRF).status_code == 400
    assert (
        c.post(
            "/api/rfmap/measure", json={"device": "pi", "freq": "145M"}, headers=CSRF
        ).status_code
        == 422
    )
    imp = c.post(
        "/api/rfmap/import",
        params={"kind": "measurements"},
        content=csv.content,
        headers=CSRF,
    )
    assert imp.status_code == 200 and imp.json()["total"] == 4  # the same readings: kept once
    assert c.delete("/api/rfmap/data/measurements").json()["removed"]


def test_survey_reports_only_available_position_sources():
    gps = SimpleNamespace(last_fix={"time": 998, "lat": 52, "lon": 6})
    manager = _radio_manager(gps=gps)
    ext = rfmap.make_extension(SimpleNamespace(), None, manager)
    ext.measurer.clock = lambda: 1000
    app = FastAPI()
    ext.routes(app)
    client = TestClient(app)
    url = "/api/rfmap/radios"
    response = client.get(url).json()
    assert response["position_source"] == "gps"
    assert "lat" not in response and "lon" not in response
    assert ext.measurer.position({})["source"] == "gps"
    for bad in (
        {"lat": 91},
        {"lon": "nan"},
        {"time": 400},
        {"time": 1001},
        {"time": None},
        {"time": "broken"},
        {"lat": True},
        {"simulated": True},
    ):
        gps.last_fix = {"time": 998, "lat": 52, "lon": 6, **bad}
        assert client.get(url).json()["position_source"] == "box"
        assert ext.measurer.position({})["source"] == "box"
    manager.settings.location = (51, 181)
    assert client.get(url).json()["position_source"] is None
    manager.settings.location = None
    assert client.get(url).json()["position_source"] is None
    for invalid in ("0", "7G", "nan", "3" * 49):
        assert client.get(url, params={"freq": invalid}).status_code == 422


def test_survey_uses_resolved_hardware_and_explicit_bias_defaults():
    from dataclasses import replace

    from sdrbox.inventory import Device

    from sdrbox import rfmeasure

    calls = []

    def runner(argv, timeout):
        calls.append(argv)
        return 0, 'log\n{"event":"noisemap","floor_db":-72.5}'

    man = _radio_manager()
    air = man.resolved["gone"]
    air.device = Device("airspy", "123")
    air.spec = replace(air.spec, match={"serial": "123"}, bias_tee=True)
    m = rfmeasure.Measurer(man, runner=runner)
    radios = {r["device"]: r for r in m.radios(145e6)}
    assert radios["gone"]["bias_control"] and radios["gone"]["bias"]
    assert radios["gone"]["driver"] == "airspy" and radios["gone"]["gain"] == 15
    assert not radios["rtl"]["bias_control"] and not radios["pi"]["bias_control"]
    confirmed = {"confirm_dc": True, "receiver_id": radios["gone"]["receiver_id"]}
    assert m.measure("gone", 145e6, confirmed)["bias_tee"] is True
    assert "biastee=true" in calls[-1]
    point = m.measure("gone", 145e6, {"antenna": "  rooftop  ", "bias_tee": False})
    assert point["antenna"] == "rooftop" and point["bias_tee"] is False
    assert "biastee=false" in calls[-1] and "biastee=true" not in calls[-1]
    assert air.spec.bias_tee is True
    assert m.measure("hackrf", 145e6, {})["bias_tee"] is False
    assert "bias_tx=false" in calls[-1]
    assert "bias_tee" not in m.measure("rtl", 145e6, {})
    assert "--setting" not in calls[-1]
    man.resolved["hackrf"].device = Device("hackrf", "1", extra=(("in_use", "1"),))
    man.resolved["rtl"].device = Device("rtlsdr", "a,other")
    radios = {r["device"]: r for r in m.radios(24e6)}
    assert not radios["gone"]["ok"]  # the lower edge of the sweep is below 24 MHz
    assert not radios["rtl"]["ok"] and not radios["hackrf"]["take_over"]
    with pytest.raises(rfmeasure.MeasureError, match="busy"):
        m.measure("hackrf", 145e6, {"take_over": True})
    air.device = Device.from_kwargs({"driver": "airspy", "label": "123"})
    with pytest.raises(rfmeasure.MeasureError, match="serial"):
        m.measure("gone", 145e6, confirmed)
    assert len(calls) == 4


def test_survey_rejects_unsafe_options_before_pausing():
    manager = _radio_manager(busy=True)
    ext = rfmap.make_extension(SimpleNamespace(), None, manager)
    app = FastAPI()
    ext.routes(app)
    client = TestClient(app)
    url = "/api/rfmap/measure"
    for bad in (
        {"bias_tee": True},
        {"bias_tee": "false"},
        {"bias_tee": 0},
        {"device": "rtl", "bias_tee": False},
        {"take_over": "true"},
        {"take_over": 1},
        {"lat": 1, "lon": 2, "acc_m": "NaN"},
        {"lat": True, "lon": 2},
        {"antenna": "a" * 49},
        {"antenna": "a\nb"},
        {"antenna": 8},
    ):
        body = {"device": "hackrf", "freq": "145M", "take_over": True, **bad}
        assert client.post(url, json=body).status_code == 422
    assert not manager.log and not ext._measuring.locked()
    assert ext._data_gate.acquire(blocking=False)
    try:
        assert (
            client.post(
                url, json={"device": "hackrf", "freq": "145M", "take_over": True}
            ).status_code
            == 409
        )
        assert not manager.log and not ext._measuring.locked()
    finally:
        ext._data_gate.release()


@pytest.mark.parametrize(
    ("code", "output"),
    [
        (1, '{"event": "noisemap", "floor_db": -80}\nUSB failure'),
        (0, '{"event": "noisemap"}'),
        (0, '{"event":"noisemap","floor_db":NaN}'),
        (0, '{"event":"noisemap","floor_db":true}'),
        (0, '{"event":"noisemap","floor_db":-80,"signals":-1}'),
        (0, '{"event":"noisemap","floor_db":-80,"clip_pct":101}'),
        (0, '{"event":"noisemap","floor_db":-80,"peak_db":"NaN"}'),
        (0, '{"event":"noisemap","floor_db":-80}\n' * 2),
        (0, '{"event": "noisemap", "floor_db":'),
    ],
)
def test_survey_rejects_failed_rows_and_resumes_station(code, output):
    from sdrbox import rfmeasure

    manager = _radio_manager(busy=True)
    m = rfmeasure.Measurer(manager, runner=lambda argv, timeout: (code, output))
    with pytest.raises(rfmeasure.MeasureError) as err:
        m.measure("hackrf", 145e6, {"take_over": True})
    assert err.value.status == 502
    assert manager.log == [("stop", "adsb"), ("start", "adsb")]
    assert manager.leases.holder("hackrf") is None


def test_cancelled_survey_holds_radio_and_writer_until_finished(monkeypatch):
    manager = _radio_manager(busy=True)
    ext = rfmap.make_extension(SimpleNamespace(), None, manager)
    app = FastAPI()
    ext.routes(app)
    endpoint = next(r.endpoint for r in app.routes if r.path == "/api/rfmap/measure")
    started, finish = threading.Event(), threading.Event()
    saved = []

    def runner(argv, timeout):
        started.set()
        assert finish.wait(5)
        return 0, '{"event":"noisemap","floor_db":-80}'

    def save(argv, timeout, slot):
        assert slot is ext.data_slot
        assert ext._measuring.locked() and not ext._data_gate.acquire(blocking=False)
        saved.append(json.loads(argv[1]))
        return {"total": 1}

    ext.measurer.runner = runner
    monkeypatch.setattr(rfmap, "sdrdsp_json", save)

    class Request:
        async def json(self):
            return {"device": "hackrf", "freq": "145M", "take_over": True, "antenna": "roof"}

    async def scenario():
        job = asyncio.create_task(endpoint(Request()))
        assert await asyncio.to_thread(started.wait, 5)
        try:
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job
            assert manager.leases.holder("hackrf")
            assert not ext._data_gate.acquire(blocking=False)
            with pytest.raises(HTTPException) as exc:
                await endpoint(Request())
            assert exc.value.status_code == 409
        finally:
            finish.set()
        for _ in range(200):
            if not ext._measuring.locked():
                break
            await asyncio.sleep(0.01)
        assert not ext._measuring.locked() and ext._data_gate.acquire(blocking=False)
        ext._data_gate.release()
        assert manager.leases.holder("hackrf") is None
        assert manager.log == [("stop", "adsb"), ("start", "adsb")]
        assert len(saved) == 1 and saved[0]["antenna"] == "roof"

    asyncio.run(scenario())


def test_survey_bias_confirmation_cannot_transfer_to_another_receiver():
    from dataclasses import replace

    from sdrbox.inventory import Device

    manager = _radio_manager(busy=True)
    radio = manager.resolved["hackrf"]
    radio.spec = replace(radio.spec, bias_tee=True)
    ext = rfmap.make_extension(SimpleNamespace(), None, manager)
    app = FastAPI()
    ext.routes(app)
    client = TestClient(app)
    options = client.get("/api/rfmap/radios").json()["radios"]
    receiver_id = next(row["receiver_id"] for row in options if row["device"] == "hackrf")
    body = {"device": "hackrf", "freq": "145M", "take_over": True}
    url = "/api/rfmap/measure"
    assert client.post(url, json={**body, "confirm_dc": True}).status_code == 409
    body["receiver_id"] = receiver_id
    for value in (False, 1, "true", None):
        assert client.post(url, json={**body, "confirm_dc": value}).status_code == 422
    body["confirm_dc"] = True
    radio.device = Device("hackrf", "replacement")
    assert client.post(url, json=body).status_code == 409
    radio.device = Device("hackrf", "abcd")
    radio.spec = replace(radio.spec, upconverter=120_000_000)
    assert client.post(url, json=body).status_code == 409
    assert not manager.log and not ext._measuring.locked()


def test_survey_pause_consent_expires_when_another_station_takes_over():
    from sdrbox import rfmeasure

    manager = _radio_manager(busy=True)
    survey = rfmeasure.Measurer(manager)
    enabled = next(row for row in survey.radios(145e6) if row["device"] == "hackrf")
    manager.supervisor.active_on("hackrf")[0].name = "new-station"
    with pytest.raises(rfmeasure.MeasureError, match="station changed") as err:
        survey.measure("hackrf", 145e6, {"take_over": True, "receiver_id": enabled["receiver_id"]})
    assert err.value.status == 409
    assert not manager.log and not manager.leases.all()


def test_run_options_bounded_before_starting_any_worker(tmp_path, monkeypatch):
    ext, c = _app(invent, tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "test.csv").write_text("1,2")
    calls = []
    monkeypatch.setattr(ext, "analyse", lambda argv: calls.append(argv) or {"ok": True})
    monkeypatch.setattr(
        ext, "catalogue", lambda: {"available": True, "inventions": [{"name": "test"}]}
    )
    monkeypatch.setattr(invent, "MAX_OPTIONS", 2)
    monkeypatch.setattr(invent, "MAX_OPTION_BYTES", 6)
    monkeypatch.setattr(invent, "MAX_OPTIONS_BYTES", 9)

    def submit(opts):
        return c.post("/api/invent/test/run", json={"path": "test.csv", "set": opts})

    for opts in (
        [],
        {"a": 1, "b": 2, "c": 3},
        {"a": "ééé"},
        {"a": "éé", "b": 12},
        {"k": ["v"]},
        {"-k": 1},
        {"a": "x\x00y"},
        {" k": 0, "k": 1},
    ):
        assert submit(opts).status_code == 422
    assert not calls
    assert submit({"a": "éé", "b": 1}).status_code == 200
    assert calls[0][-4:] == ["--set", "a=éé", "--set", "b=1"]
