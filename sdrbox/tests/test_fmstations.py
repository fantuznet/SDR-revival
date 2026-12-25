"""FM stations heard live: starting the finder on a radio, and the list it fills."""

import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.store import Store
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import fmstations

ROOT = Path(__file__).resolve().parents[2]
NAME = "invent-fm-stations@hackrf"


@pytest.fixture
def box(example_config_path, tmp_path):
    settings = Settings(
        demo=True, data_dir=tmp_path / "data", sdrdsp_dir=str(ROOT), sdrdsp_python=sys.executable
    )
    m = Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        settings,
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    ext = fmstations.make_extension(None, m.config, m)
    app = FastAPI()
    ext.routes(app)
    m.message_store = Store(tmp_path / "messages.db")
    with TestClient(app) as c:
        c.manager, c.ext = m, ext
        yield c
        m.shutdown()


def _station(hz=97_700_000, name="SWISS A", pi="4001", **more):
    return {
        "frequency_hz": hz, "level_db": 30.0, "stereo": True, "pi": pi, "name": name,
        "type": "Pop music", "blocks_good": 1.0, "countries": ["CH"] if pi else [],
        "transmitter": None, "km": None, "bearing_deg": None, "at_least": False,
        "distant": False, **more,
    }  # fmt: skip


def _store(box, *stations, at=0.0, **more):
    box.manager.message_store.add(
        NAME,
        {"event": "invent", "name": "fm-stations", "freq": 98e6, "rate": 2.4e6,
         "result": {"stations": list(stations)}, **more},
        time.time() - at,
    )  # fmt: skip


def test_heard_stations_become_one_row_each(box):
    _store(box, _station(level_db=20.0), _station(98_300_000, "RNE 1", "E201"), at=30)
    _store(box, _station(name=None, level_db=31.0), at=20)
    res = box.get("/api/fm").json()
    assert res["scans"] == 2 and res["store"] and not res["capped"]
    a, b = res["stations"]
    assert (a["name"], a["heard"], a["level_db"]) == ("SWISS A", 2, 31.0)
    assert a["last"] - a["first"] == pytest.approx(10, abs=1)
    assert (b["name"], b["frequency_hz"]) == ("RNE 1", 98_300_000)
    assert res["latest"][NAME]["low_hz"] == pytest.approx(96.8e6)


def test_two_stations_can_share_a_frequency_at_different_times(box):
    far = {"countries": ["ES"], "km": 1100, "at_least": True, "distant": True}
    _store(box, _station(pi=None, name=None), at=50)  # same place, no name yet
    _store(box, _station(), at=40)
    _store(box, _station(name="RNE 1", pi="E201", **far), at=30)
    rows = box.get("/api/fm").json()["stations"]
    # The distant one first: it is the one that will be gone in an hour.
    assert [r["name"] for r in rows] == ["RNE 1", "SWISS A"]
    assert rows[0]["km"] == 1100 and rows[0]["distant"]


def test_a_station_without_a_name_is_kept_until_it_has_one(box):
    _store(box, _station(pi=None, name=None), at=50)
    rows = box.get("/api/fm").json()["stations"]
    assert [(r["name"], r["pi"], r["heard"]) for r in rows] == [(None, None, 1)]


def test_the_list_has_a_limit(box, monkeypatch):
    monkeypatch.setattr(fmstations, "MAX_STATIONS", 2)
    _store(box, *(_station(90_000_000 + 200_000 * n, pi=f"40{n:02X}") for n in range(4)))
    res = box.get("/api/fm").json()
    assert len(res["stations"]) == 2 and res["capped"]


def test_results_of_another_version_do_not_break_the_list(box):
    _store(box, {"frequency_hz": "x"}, at=20)
    _store(box, _station(), at=10)
    assert len(box.get("/api/fm").json()["stations"]) == 1


def test_listen_starts_the_finder_and_refuses_other_bands(box):
    bad = box.post("/api/fm/listen", json={"device": "hackrf", "freq": "145M"})
    assert bad.status_code == 422 and "87.5" in bad.json()["detail"]
    assert box.post("/api/fm/listen", json={"device": "nope"}).status_code == 404
    ok = box.post("/api/fm/listen", json={"device": "hackrf", "freq": "101.5M"})
    assert ok.status_code == 200, ok.text
    run = box.get("/api/fm").json()["running"]
    assert [(r["station"], r["freq"]) for r in run] == [(NAME, 101_500_000)]
    assert box.ext.status() == {"monitoring": [NAME]}


def test_without_a_store_the_panel_says_so(box):
    del box.manager.message_store
    res = box.get("/api/fm").json()
    assert res["store"] is False and res["stations"] == []
