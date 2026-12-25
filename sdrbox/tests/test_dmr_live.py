"""The live DMR monitor: starting it on a radio, and the channels heard over the hours."""

import dataclasses
import json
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
from sdrbox.store import Store, StoreExtension
from sdrbox.supervisor import Supervisor

from sdrbox import capabilities, dmr, dmr_heard, monitors
from sdrbox import config as cfg

ROOT = Path(__file__).resolve().parents[2]


def _open(config, tmp_path, demo=True):
    settings = Settings(
        demo=demo, data_dir=tmp_path / "data", sdrdsp_dir=str(ROOT), sdrdsp_python=sys.executable
    )
    m = Manager(
        config,
        SimulatedBackend(DEMO_DEVICES),
        settings,
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    ext = dmr.make_extension(None, config, m)
    app = FastAPI()
    ext.routes(app)
    return m, ext, app


@pytest.fixture
def box(example_config_path, tmp_path):
    m, ext, app = _open(cfg.load(example_config_path), tmp_path)
    m.message_store = Store(tmp_path / "messages.db")
    with TestClient(app) as c:
        c.manager, c.ext = m, ext
        yield c
        m.shutdown()


def _block(*channels, freq=438.8e6, rate=2.4e6):
    result = {"channels": list(channels), "networks": [], "dmr_channels": len(channels)}
    return {"event": "invent", "name": "dmr", "freq": freq, "rate": rate, "result": result}


def _channel(freq=438.7e6, slot="1", voice=20, **more):
    return {
        "frequency_hz": freq,
        "level_db": 20.0,
        "type": "conventional",
        "colour_code": 7,
        "system": None,
        "control_channel": False,
        "makers": [],
        "encryption": "clear",
        "slots": [
            {"slot": slot, "voice_bursts": voice, "data_bursts": 0, "encryption": "clear"},
            {"slot": "2", "voice_bursts": 0, "data_bursts": 0, "encryption": None},
        ],
        **more,
    }


def test_channels_heard_over_the_hours(box, monkeypatch):
    now = 1_800_000_000.0  # on the hour
    monkeypatch.setattr(dmr.time, "time", lambda: now)
    store, st = box.manager.message_store, "invent-dmr@nesdr"
    home = {"model": "small", "net": 31, "site": 5}
    flagged = {"encryption": "encrypted", "colour_code": None, "makers": ["Motorola"]}
    store.add(st, _block(_channel(438.7008e6), _channel(439.0e6, system=home)), now - 5 * 3600)
    # The same repeater as a warmer radio measures it, then an unreadable numbering.
    store.add(st, _block(_channel(438.7021e6, **flagged)), now - 3 * 3600 + 5)
    store.add(st, _block(_channel(438.7019e6, slot="B", voice=5)), now - 60)
    store.add(st, _block(freq=439.4e6), now - 20)
    store.add(st, _block(_channel(145.75e6)), now - 30 * 3600)
    store.add(st, {"event": "invent", "name": "tetra", "result": {"channels": [_channel()]}}, now)
    store.add(st, {"event": "invent", "name": "dmr", "state": "paused", "why": "TX"}, now - 25)
    store.add(st, {"event": "invent", "name": "dmr", "result": {"count": 1}}, now - 10)
    odd = _block({"frequency_hz": "x"}, _channel())
    store.add(st, odd, now - 30)

    got = box.get("/api/dmr").json()
    assert got["store"] and got["hours"] == 24 and got["scans"] == 6 and not got["capped"]
    one, two = got["channels"]
    assert one["frequency_hz"] == 438_701_900 and one["heard"] == 3
    assert (one["first"], one["last"]) == (now - 5 * 3600, now - 60)
    assert one["colour_code"] == 7 and one["makers"] == ["Motorola"]
    assert one["encryption"] == "mixed"
    assert one["calls"] == {"1": {"voice": 2.4}, "?": {"voice": 0.3}}
    assert two["system"] == home and two["calls"] == {"1": {"voice": 1.2}}
    (net,) = got["networks"]
    assert net["net"] == 31 and net["sites"] == [5] and net["channels"] == [439_000_000]
    assert got["latest"] == {st: {"time": now - 20, "low_hz": 438.2e6, "high_hz": 440.6e6}}

    store.add(st, {"event": "invent", "name": "dmr", "error": "no samples"}, now + 1)
    assert box.get("/api/dmr").json()["latest"] == {st: {"time": now + 1, "note": "no samples"}}

    got = box.get("/api/dmr").json()
    assert box.get("/api/dmr?hours=1").json()["channels"][0]["heard"] == 1
    week = box.get("/api/dmr?hours=9999").json()
    assert week["hours"] == 168 and len(week["channels"]) == 3
    # Finished hours come from memory now and give the same answer.
    calls = []
    search = store.search
    monkeypatch.setattr(store, "search", lambda **k: calls.append(k) or search(**k))
    assert box.get("/api/dmr").json() == got
    assert len(calls) == 2  # this hour, and the one that ended a moment ago


def test_network_layout_heard_over_the_hours(box, monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(dmr.time, "time", lambda: now)
    store, st = box.manager.message_store, "invent-dmr@nesdr"
    site = {"model": "small", "net": 31}
    near = {**site, "channel": 206, "online": True}
    control = {"system": {**site, "site": 5}, "control_channel": True, "type": "tier3"}
    plan = [{"channel": 206, "frequency_hz": 438_212_500}]
    first = _channel(438.2e6, neighbours=[{**near, "site": 6}], channel_plan=plan, **control)
    store.add(st, _block(first), now - 5 * 3600)
    # Later the same site names another neighbour and moves the first to another channel.
    later = [{**near, "site": 6, "channel": 44, "online": False}, {**near, "site": 7}]
    store.add(st, _block(_channel(438.2e6, neighbours=later, **control)), now - 3600)
    other = {**control, "system": {**site, "site": 7}}
    store.add(st, _block(_channel(439.1e6, **other)), now - 60)

    got = box.get("/api/dmr").json()
    (net,) = got["networks"]
    assert net["sites"] == [5, 7]
    assert net["neighbours"] == [
        {**near, "site": 6, "channel": 44, "online": False, "frequency_hz": None, "heard": False},
        {**near, "site": 7, "frequency_hz": 438_212_500, "heard": True},
    ]
    assert not {"neighbours", "channel_plan"} & set(got["channels"][0])  # said once, per network


def test_vendor_system_name_is_kept(box):
    store, now = box.manager.message_store, time.time()
    named = {"type": "manufacturer", "trunking": "Capacity Plus"}
    store.add("s", _block(_channel(**named)), now - 60)
    store.add("s", _block(_channel(type="manufacturer")), now - 30)  # as stored by v0.21.0
    (ch,) = box.get("/api/dmr").json()["channels"]
    assert ch["trunking"] == "Capacity Plus" and ch["heard"] == 2


def test_rows_and_events_are_bounded(box, monkeypatch):
    store, now = box.manager.message_store, time.time()
    monkeypatch.setattr(dmr_heard, "MAX_CHANNELS", 3)
    store.add("s", _block(*(_channel(438e6 + k * 12.5e3) for k in range(5))), now)
    got = box.get("/api/dmr").json()
    assert got["capped"] and len(got["channels"]) == 3
    monkeypatch.setattr(dmr_heard, "MAX_CHANNELS", 300)
    monkeypatch.setattr(monitors, "MAX_EVENTS", 2)
    for _ in range(3):
        store.add("s", _block(), now)
    got = box.get("/api/dmr").json()
    assert got["capped"] and got["scans"] >= 2


def test_monitor_starts_on_a_radio_and_stops(box):
    rows = {r["device"]: r for r in box.get("/api/dmr").json()["receivers"]}
    assert rows["hackrf"]["ok"] and set(rows) == set(box.manager.config.devices)
    r = box.post("/api/dmr/listen", json={"device": "hackrf", "freq": "439M"})
    assert r.status_code == 200, r.text
    m = box.manager
    st = m.station("invent-dmr@hackrf")
    assert st.freq == 439_000_000 and st.extra == {"command": "invent", "name": "dmr"}
    (run,) = box.get("/api/dmr").json()["running"]
    assert (run["station"], run["freq"], run["quick"]) == (st.name, 439_000_000, True)
    assert box.ext.status() == {"monitoring": [st.name]}
    real = dataclasses.replace(m.settings, demo=False)
    argv = " ".join(build(st, m.resolved["hackrf"].device, m.config.devices["hackrf"], real))
    assert "invent live dmr" in argv and "--freq 439000000" in argv and "--leased" in argv
    m.stop_station(st.name)
    assert box.ext.status() is None


@pytest.mark.parametrize(
    ("body", "code", "why"),
    [
        ({"device": "nope"}, 404, "unknown device"),
        ({}, 404, "unknown device"),
        ({"device": "hackrf", "freq": "14M"}, 422, "between 30 MHz and 1 GHz"),
        ({"device": "hackrf", "freq": "lots"}, 422, "such as 438.8M"),
        ({"device": "hackrf", "freq": ["438.8M"]}, 422, "such as 438.8M"),
        ({"device": "hackrf", "freq": True}, 422, "such as 438.8M"),
    ],
)
def test_monitor_refuses_what_cannot_run(box, body, code, why):
    r = box.post("/api/dmr/listen", json=body)
    assert r.status_code == code and why in r.json()["detail"], r.text


def test_monitor_takes_the_radio_over_like_every_start_button(box):
    m = box.manager
    m.start_station("watch-2m")
    r = box.post("/api/dmr/listen", json={"device": "nesdr"})
    assert r.status_code == 200, r.text
    active = [job.name for job in m.supervisor.active_on(m.device_key("nesdr"))]
    assert active == ["invent-dmr@nesdr"]
    m.start_station("watch-2m")  # and gives it back the same way
    (run,) = box.get("/api/dmr").json()["running"]
    assert run["state"] == "stopped"


def test_without_a_message_store(box):
    box.manager.message_store = None
    got = box.get("/api/dmr").json()
    assert got["store"] is False and "channels" not in got and got["receivers"]


@pytest.mark.checkout
def test_whole_chain_on_a_replayed_recording(example_config_path, tmp_path):
    """Radio replaced by a recording: the real job, its results, the store and the API."""
    folder = tmp_path / "data"
    folder.mkdir()
    subprocess.run(
        [sys.executable, "-m", "sdrdsp", "dmr", "synth", str(folder / "rep"), "--freq", "438.7M",
         "--rate", "1.024M", "--seconds", "3", "--colour", "9", "--slot1", "voice",
         "--slot2", "encrypted"],
        cwd=ROOT, check=True, capture_output=True,
    )  # fmt: skip
    conf = cfg.load(example_config_path)
    device = next(iter(conf.devices))
    extra = {"command": "invent", "name": "dmr", "source": "file:rep.sigmf-meta", "seconds": 1.4}
    station = cfg.Station("dmr", device, "sdrdsp", autostart=False, extra=extra)
    m, _ext, app = _open(dataclasses.replace(conf, stations={"dmr": station}), tmp_path, demo=False)
    store = StoreExtension(Store(tmp_path / "messages.db"))
    store.attach(m)
    try:
        m.start_station("dmr")
        with TestClient(app) as box:
            for _ in range(100):
                got = box.get("/api/dmr").json()
                if got["scans"] >= 2:
                    break
                time.sleep(0.2)
    finally:
        m.shutdown()
    (ch,) = got["channels"]
    assert abs(ch["frequency_hz"] - 438_700_000) < 60 and ch["colour_code"] == 9
    assert ch["heard"] >= 2 and ch["encryption"] == "mixed"
    assert ch["calls"]["1"]["voice"] > 1 and ch["calls"]["2"]["voice"] > 1
    assert got["running"][0]["station"] == "dmr" and not got["running"][0]["quick"]
    kept = json.dumps(store.store.search(kind="other")["items"])
    for word in ("talkgroup", "address", "source_id", "destination"):
        assert word not in kept


def test_unreadable_radio_list_keeps_details_in_the_log(monkeypatch, caplog):
    def broken(manager):
        raise RuntimeError("cannot open /etc/sdrbox/private")

    monkeypatch.setattr(capabilities, "menu", broken)
    rows = monitors.receivers(None, "dmr")
    assert rows == [
        {"device": "", "ok": False, "why": "The radio list cannot be read. See the sdrbox log."}
    ]
    assert "cannot open /etc/sdrbox/private" in caplog.text
