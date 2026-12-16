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


def test_one_experiment_at_a_time(tmp_path):
    ext, c = _app(invent, tmp_path)
    c.get("/api/invent")
    assert ext._busy.acquire(blocking=False)
    try:
        r = c.post("/api/invent/meteors/demo", json={"seed": 9})
        assert r.status_code == 409 and "still running" in r.json()["detail"]
    finally:
        ext._busy.release()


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
    assert m["source"] == "store" and m["note"] == ""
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
