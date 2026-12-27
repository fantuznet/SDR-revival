"""TETRA panel: live scan results folded per carrier, starting the monitor on a
radio, scanning a recording and the self-test (python3 -m sdrdsp.panel)."""

import dataclasses
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.commands import Settings, build
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.store import Store
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import monitors, tetra

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def sdrdsp_here(monkeypatch):
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(ROOT))


@pytest.fixture
def box(example_config_path, tmp_path):
    conf = cfg.load(example_config_path)
    conf = dataclasses.replace(conf, sections={**conf.sections, "regions": ["CH"]})
    m = Manager(
        conf,
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True, data_dir=tmp_path / "data"),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    m.message_store = Store(tmp_path / "messages.db")
    ext = tetra.make_extension(None, conf, m)
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as c:
        c.manager, c.ext = m, ext
        yield c
        m.shutdown()


def _block(carriers, freq=420e6, rate=2.4e6):
    result = {"carriers": carriers}
    return {"event": "invent", "name": "tetra", "freq": freq, "rate": rate, "result": result}


def _near(f, la, net="228-12", load="low"):
    return {"main_carrier_hz": f, "location_area": la, "network": net, "load": load}


def _carrier(
    f, net="228-12", la=7, enc="clear: no air-interface encryption offered or seen", **more
):
    return {
        "frequency_hz": f,
        "tetra": True,
        "network": net,
        "country": "Switzerland",
        "colour_code": 3,
        "location_area": la,
        "main_carrier": True,
        "air_encryption": enc.startswith("signalling"),
        "encryption": enc,
        "traffic_share": 0.25,
        "level_db": 20.0,
        **more,
    }


def test_live_results_fold_into_carriers_and_networks(box):
    store = box.manager.message_store
    now = time.time()
    st = "invent-tetra@hackrf"
    store.add(st, _block([_carrier(420112480), _carrier(420512500, la=8)]), now - 600)
    store.add(st, _block([_carrier(420112520, enc="signalling encrypted")]), now - 60)
    store.add(st, _block([_carrier(419406250, net="208-2", la=300)]), now - 3 * 86400)
    store.add(st, {"event": "invent", "name": "meteors", "result": {"carriers": []}}, now)
    res = box.get("/api/tetra").json()
    assert res["store"] and res["scans"] == 2 and res["hours"] == 24
    rows = {r["frequency_hz"]: r for r in res["carriers"]}
    assert set(rows) == {420_112_500, 420_512_500}  # snapped to the raster
    assert rows[420_112_500]["heard"] == 2 and rows[420_112_500]["last"] == pytest.approx(now - 60)
    assert rows[420_112_500]["encryption"] == "signalling encrypted"  # newest kept
    (net,) = res["networks"]
    assert net == {
        "network": "228-12",
        "country": "Switzerland",
        "carriers": 2,
        "location_areas": [7, 8],
        "air_encryption": True,
        "security": [],
        "neighbours": [],
    }
    week = box.get("/api/tetra?hours=168").json()
    assert {n["network"] for n in week["networks"]} == {"228-12", "208-2"}
    assert any("public-service radio" in n for n in res["notes"])  # the Swiss region's


def test_a_day_lists_what_was_heard_hours_ago_while_the_monitor_runs(box, monkeypatch):
    """A radio scans 1,440 times an hour: the newest results alone reach back 80 minutes."""
    store, now = box.manager.message_store, 1_800_000_000.0
    monkeypatch.setattr(tetra.time, "time", lambda: now)
    monkeypatch.setattr(monitors, "MAX_EVENTS", 20)  # per hour
    st = "invent-tetra@hackrf"
    store.add(st, _block([_carrier(420_112_500)]), now - 10 * 3600)
    for hour in range(9):
        for k in range(15):
            store.add(st, _block([]), now - hour * 3600 - 200 * k - 5)
    store.add(st, _block([_carrier(424_512_500)], freq=424.4e6, rate=2.048e6), now - 2)
    res = box.get("/api/tetra").json()
    assert [r["frequency_hz"] for r in res["carriers"]] == [420_112_500, 424_512_500]
    assert res["scans"] == 137 and not res["capped"]
    # What the radio really received, not only what was asked for.
    assert res["latest"] == {st: {"time": now - 2, "low_hz": 423.376e6, "high_hz": 425.424e6}}
    assert box.get("/api/tetra?hours=9999").json()["hours"] == 168
    store.add(st, {"event": "invent", "name": "tetra", "error": "no samples"}, now - 1)
    res = box.get("/api/tetra").json()
    assert res["latest"] == {st: {"time": now - 1, "note": "no samples"}}
    assert res["scans"] == 137


def test_a_look_without_the_cells_own_message_leaves_its_main_carrier(box):
    """On a real cell 77 of 517 looks held no such message. When the last one was among them,
    the cell became a traffic channel and counted as not heard."""
    store, now, st = box.manager.message_store, time.time(), "invent-tetra@hackrf"
    mute = {"location_area": None, "main_carrier": False, "cell_hz": None}
    store.add(st, _block([_carrier(420_112_500, cell_hz=420_112_500)]), now - 60)
    store.add(st, _block([_carrier(420_112_500, **mute)]), now - 5)
    (row,) = box.get("/api/tetra").json()["carriers"]
    assert row["main_carrier"] is True and row["location_area"] == 7
    # A carrier that names another one as the main one of its cell is a traffic channel.
    store.add(st, _block([_carrier(420_112_500, main_carrier=False, cell_hz=420_512_500)]), now)
    (row,) = box.get("/api/tetra").json()["carriers"]
    assert row["main_carrier"] is False


def test_traffic_is_the_share_of_all_looks_not_of_the_last_one(box):
    """A look lasts 2.5 s: one between two calls must not make a busy channel read 0 %."""
    store, now, st = box.manager.message_store, time.time(), "invent-tetra@hackrf"
    # Two hours apart, so finished hours are joined as well as single results.
    for ago, share in ((7300, 0.6), (7200, 0.3), (60, None), (30, 0.0)):
        store.add(st, _block([_carrier(420_112_500, traffic_share=share)]), now - ago)
    (row,) = box.get("/api/tetra").json()["carriers"]
    assert row["heard"] == 4 and row["traffic_share"] == pytest.approx(0.3)
    (row,) = box.get("/api/tetra?hours=1").json()["carriers"]
    assert row["traffic_share"] == 0.0
    store.add(st, _block([_carrier(424_512_500, traffic_share=None)], freq=424.4e6), now - 20)
    rows = {r["frequency_hz"]: r for r in box.get("/api/tetra").json()["carriers"]}
    assert rows[424_512_500]["traffic_share"] is None


def test_neighbour_cells_and_security_class_outlast_the_scans_without_them(box):
    """A cell says these every few seconds only: most 2.5 s scans come without."""
    store, now, st = box.manager.message_store, time.time(), "invent-tetra@hackrf"
    main = 420_112_500
    said = {"security": "class 3 (changing keys)", "neighbours": [_near(421_500_000, 9)]}
    later = {"neighbours": [_near(421_500_000, 9, load="high"), _near(420_512_500, 8)]}
    store.add(st, _block([_carrier(main, **said), _carrier(420_512_500, la=8)]), now - 7200)
    store.add(st, _block([_carrier(main, **later)]), now - 600)
    store.add(st, _block([_carrier(main, security=None, neighbours=[])]), now - 5)
    res = box.get("/api/tetra").json()
    row = next(r for r in res["carriers"] if r["frequency_hz"] == main)
    assert row["security"] == "class 3 (changing keys)" and "neighbours" not in row
    (net,) = res["networks"]
    assert net["security"] == ["class 3 (changing keys)"]
    assert net["neighbours"] == [
        {**_near(420_512_500, 8), "heard": True},
        {**_near(421_500_000, 9, load="high"), "heard": False},
    ]


def test_no_store_still_answers(box):
    box.manager.message_store = None
    res = box.get("/api/tetra").json()
    assert res["store"] is False and res["carriers"] == []


def test_monitor_starts_the_tetra_experiment_on_a_radio(box):
    rec = {r["device"]: r for r in box.get("/api/tetra").json()["receivers"]}
    assert rec["hackrf"]["ok"] and set(rec) == set(box.manager.config.devices)
    r = box.post("/api/tetra/listen", json={"device": "hackrf", "freq": "460M"})
    assert r.status_code == 200, r.text
    st = box.manager.station("invent-tetra@hackrf")
    assert st.freq == 460_000_000 and st.extra == {"command": "invent", "name": "tetra"}
    running = box.get("/api/tetra").json()["running"]
    assert [(x["station"], x["freq"], x["quick"]) for x in running] == [
        ("invent-tetra@hackrf", 460_000_000, True)
    ]
    m = box.manager
    real = dataclasses.replace(m.settings, demo=False)
    argv = " ".join(build(st, m.resolved["hackrf"].device, m.config.devices["hackrf"], real))
    assert "invent live tetra" in argv and "--freq 460000000" in argv and "--leased" in argv


@pytest.mark.parametrize(
    ("body", "code", "why"),
    [
        ({"device": "nope"}, 404, "unknown device"),
        ({"device": "hackrf", "freq": "145M"}, 409, "between 380 and 921 MHz"),
        ({"device": "hackrf", "freq": "lots"}, 409, "bad frequency"),
    ],
)
def test_monitor_refuses_what_cannot_run(box, body, code, why):
    r = box.post("/api/tetra/listen", json=body)
    assert r.status_code == code, r.text
    assert why in r.json()["detail"]


def test_self_test(box):
    r = box.post("/api/tetra/demo")
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["ok"] and len(res["scan"]["networks"]) == 2


def test_scan_a_recording_from_the_data_folder(box, tmp_path):
    rec = tmp_path / "data" / "recordings"
    rec.mkdir(parents=True)
    subprocess.run(
        [sys.executable, "-m", "sdrdsp", "tetra", "synth", str(rec / "tt"), "--freq", "420.1125M",
         "--centre", "420.3M", "--rate", "1.024M", "--seconds", "2", "--mcc", "228"],
        cwd=ROOT, check=True, capture_output=True,
    )  # fmt: skip
    files = box.get("/api/tetra/files").json()["files"]
    assert [f["path"] for f in files] == ["recordings/tt.sigmf-meta"]
    r = box.post("/api/tetra/scan", json={"path": "recordings/tt.sigmf-meta"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["tetra_carriers"] == 1 and res["networks"][0]["mcc"] == 228
    assert res["input"] == "recordings/tt.sigmf-meta"
    assert box.get("/api/tetra").json()["last_scan"]["tetra_carriers"] == 1
    for body in ({"path": "../outside.sigmf-meta"}, {"path": "/etc/passwd"}):
        assert box.post("/api/tetra/scan", json=body).status_code == 422, body
    assert box.post("/api/tetra/cancel").json() == {"cancelled": False}


def test_rows_are_bounded_and_the_answer_says_so(box, monkeypatch):
    monkeypatch.setattr(tetra, "MAX_CARRIERS", 5)
    many = [_carrier(400e6 + k * 25e3) for k in range(8)]
    box.manager.message_store.add("s", _block(many), time.time() - 5)
    res = box.get("/api/tetra").json()
    assert len(res["carriers"]) == 5 and res["capped"]
