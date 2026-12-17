"""Invent and RF map panels: the API around `python3 -m sdrdsp.panel`."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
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


def test_catalogue_demo_and_cache(tmp_path):
    _ext, c = _app(invent, tmp_path)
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
    m = r.json()
    assert m["source"] == "demo" and "No open data" in m["note"]
    assert m["cells"] == 41 and len(m["layers"]["score"]) == 41
    assert set(m["layers"]) >= {"score", "noise_db", "inband_dbm", "overload_dbm", "category"}
    assert len(m["sites"]) == 5 and m["has_location"]
    assert [b["band"] for b in m["strip"]][:2] == ["80 m", "40 m"]
    # Cached: same answer, same time.
    assert (
        c.get("/api/rfmap", params={"freq": "145M", "radius": "10k", "cells": 41}).json()["time"]
        == m["time"]
    )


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
    assert m["source"] == "demo" and m["needs_data"]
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
    assert r.status_code == 502 and "online" in r.json()["detail"]
