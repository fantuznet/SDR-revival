"""GPS interference watch: stored aircraft in, areas with poor GPS out."""

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.store import Store

from sdrbox import gpswatch

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def box(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(ROOT))

    config = SimpleNamespace(sections={"location": {"lat": 46.5, "lon": 7.0}})
    manager = SimpleNamespace(message_store=None)
    manager.message_store = Store(tmp_path / "messages.db")
    ext = gpswatch.make_extension(None, config, manager)
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as c:
        c.store, c.ext, c.manager = manager.message_store, ext, manager
        yield c


def _fill(store, minutes=30, planes=8, jam=True):
    """Aircraft flying east, losing GPS half way."""
    now = time.time()
    for m in range(minutes):
        poor = jam and m >= minutes // 2
        rows = [
            ("adsb", {"hex": f"4b{n:04x}", "type": "adsb_icao", "version": 2, "alt_baro": 30000,
                      "nac_p": 0 if poor else 9, "nic": 0 if poor else 8,
                      "lat": 46.6, "lon": 6.0 + 0.1 * m},
             now - 60 * (minutes - m), "readsb")
            for n in range(planes)
        ]  # fmt: skip
        store.add_many(rows)


def test_interference_in_the_stored_aircraft(box):
    _fill(box.store)
    res = box.get("/api/gpswatch?hours=1").json()
    assert res["state"] == "interference" and res["aircraft"] == 8
    assert res["areas"][0]["direction"] == "E" and res["hours_back"] == 1
    assert "4b0001" not in str(res)


def test_a_quiet_sky(box):
    _fill(box.store, jam=False)
    assert box.get("/api/gpswatch?hours=1").json()["state"] == "fine"


def test_no_aircraft_yet(box):
    res = box.get("/api/gpswatch").json()
    assert (res["state"], res["aircraft"], res["areas"]) == ("unknown", 0, [])


def test_without_a_store(box):
    box.manager.message_store = None
    res = box.get("/api/gpswatch").json()
    assert res["store"] is False and res["state"] == "unknown"


@pytest.mark.parametrize("asked, used", [("0", 1), ("inf", 48), ("nan", 1), ("2.4", 2)])
def test_any_period_becomes_one_the_check_can_do(box, asked, used):
    res = box.get("/api/gpswatch?hours=" + asked)
    assert res.status_code == 200 and res.json()["hours_back"] == used


def test_an_answer_is_kept_for_a_while(box, monkeypatch):
    _fill(box.store)
    calls = []
    real = gpswatch.sdrdsp_json
    monkeypatch.setattr(gpswatch, "sdrdsp_json", lambda *a, **k: calls.append(a) or real(*a, **k))
    first = box.get("/api/gpswatch?hours=1").json()
    assert box.get("/api/gpswatch?hours=1").json() == first and len(calls) == 1
    box.get("/api/gpswatch?hours=6")
    assert len(calls) == 2


def test_newest_aircraft_win_when_there_are_too_many(box, monkeypatch):
    monkeypatch.setattr(gpswatch, "MAX_ROWS", 40)
    _fill(box.store)
    res = box.get("/api/gpswatch?hours=1").json()
    assert res["capped"] and res["to"] - res["from"] < 600


def test_one_check_at_a_time(box, monkeypatch):
    _fill(box.store)
    started, go = threading.Event(), threading.Event()

    def slow(*a, **k):
        started.set()
        go.wait(10)
        return {"result": {"state": "fine", "aircraft": 1}}

    monkeypatch.setattr(gpswatch, "sdrdsp_json", slow)
    first = threading.Thread(target=box.get, args=("/api/gpswatch?hours=1",))
    first.start()
    assert started.wait(10)
    assert box.get("/api/gpswatch?hours=6").status_code == 429
    go.set()
    first.join(10)


def test_a_failed_check_is_reported(box, monkeypatch):
    def broken(*a, **k):
        raise gpswatch.PanelError("python3 not found")

    _fill(box.store)
    monkeypatch.setattr(gpswatch, "sdrdsp_json", broken)
    r = box.get("/api/gpswatch")
    assert r.status_code == 503 and "python3" in r.json()["detail"]
