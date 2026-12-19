"""Exercise unattended policy from stations.yaml through the dashboard and manager."""

from unittest.mock import Mock

import pytest
import yaml
from fastapi.testclient import TestClient
from sdrbox.commands import Settings
from sdrbox.editor import EditError, StationsFile
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import DeviceBusy
from sdrbox.manager import Manager, StationError
from sdrbox.web import create_app

from sdrbox import commands, config, gain, gainstore, scheduler, supervisor, txguard

RTL = {"driver": "rtlsdr", "serial": "00000001"}
ADSB = {"device": "rtl", "run": "decoder", "decoder": "adsb", "freq": "1090M"}
POLICY = {"limits": {"memory_mb": 256, "cpu_percent": 125}, "stall_timeout": 30}
EDGE = {
    "device": "rtl",
    "run": "sdrdsp",
    "command": "edge-iq",
    "freq": "162M",
    "channel": "288k",
    "seconds": 60,
    "reader_uid": 1002,
    "autostart": False,
}


def stations(fields, match=RTL):
    return {"devices": {"rtl": {"match": match}}, "stations": {"watch": fields}}


@pytest.mark.parametrize(
    "change",
    [
        {"run": "free", "limits": {"memory_mb": 256}},
        {"run": "openwebrx", "profiles": ["fm"], "limits": {"cpu_percent": 75}},
        {"limits": {"cpu_percent": True}},
        {"limits": {}},
        {"stall_timeout": 0},
        {"stall_timeout": 60, "decoder": "rtl_433"},
    ],
)
def test_bad_policy_names_station_before_launch(change):
    with pytest.raises(config.ConfigError, match="station 'watch'"):
        config.parse(stations({**ADSB, **change}))


@pytest.mark.parametrize("demo", [True, False])
def test_supervisor_gets_both_policies_only_for_real_commands(tmp_path, monkeypatch, demo):
    cfg = config.parse(stations({**ADSB, **POLICY}))
    monkeypatch.delenv("RUNTIME_DIRECTORY", raising=False)
    m = Manager(cfg, SimulatedBackend(DEMO_DEVICES), Settings(demo=demo, data_dir=tmp_path))
    launch = Mock()
    monkeypatch.setattr(m.supervisor, "start", launch)
    m.start_station("watch")
    options = launch.call_args.kwargs
    if demo:
        assert "limits" not in options and "flow_watch" not in options
    else:
        assert options["limits"] == POLICY["limits"]
        watch = options["flow_watch"]
        assert watch.timeout == 30
        assert watch.aircraft == tmp_path / "decoded/watch/aircraft.json"
    for replacement in ({"limits": None}, {"stall_timeout": 300}, EDGE):
        with pytest.raises(StationError, match="overrides"):
            m.start_station("watch", extra=replacement)
    launch.assert_called_once()


def test_dashboard_preserves_operator_policy(tmp_path):
    path = tmp_path / "stations.yaml"
    path.write_text(yaml.safe_dump(stations({**ADSB, **POLICY})))
    sf = StationsFile(path)
    manager = Manager(config.load(path), SimulatedBackend(DEMO_DEVICES), Settings(demo=True))
    app = create_app(manager, health_log=tmp_path / "health.log", stations_file=sf)
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        url = "/api/stations/watch"
        for value in ({"limits": None}, {"limits": {"cpu_percent": 900}}, {"stall_timeout": None}):
            assert c.put(url, json={"station": {**ADSB, **value}}).status_code == 422
        assert c.delete(url).status_code == 422
        assert (
            c.put("/api/stations/b", json={"station": ADSB, "rename_from": "watch"}).status_code
            == 422
        )
        assert not list(tmp_path.glob("*.bak"))
        assert c.put(url, json={"station": {**ADSB, "gain": 30}}).status_code == 200
        assert sf.raw()["stations"]["watch"] == {**ADSB, "gain": 30, **POLICY}
        assert manager.config.stations["watch"].extra == POLICY


def test_edge_iq_only_from_fixed_local_file(tmp_path):
    for match in ({"driver": "rtlsdr"}, {**RTL, "node": "pi"}, {**RTL, "remote": "host"}):
        with pytest.raises(config.ConfigError, match="edge-iq"):
            config.parse(stations(EDGE, match))
    with pytest.raises(config.ConfigError, match="autostart"):
        config.parse(stations({**EDGE, "autostart": True}))

    path = tmp_path / "stations.yaml"
    text = yaml.safe_dump(stations(EDGE))
    path.write_text(text)
    sf = StationsFile(path)
    with pytest.raises(EditError, match="edge-iq"):
        sf.upsert("new", EDGE)
    with pytest.raises(EditError, match="edge-iq"):
        sf.upsert("watch", ADSB)
    with pytest.raises(EditError, match="edge-iq"):
        sf.upsert("new", ADSB, rename_from="watch")
    with pytest.raises(EditError, match="edge-iq"):
        sf.delete("watch")
    assert path.read_text() == text
    cfg = config.load(path)
    m = Manager(cfg, SimulatedBackend(DEMO_DEVICES), Settings(demo=True))
    with pytest.raises(StationError, match="edge-iq"):
        m.start_quick(cfg.stations["watch"])
    with pytest.raises(StationError, match="overrides"):
        m.start_station("watch", manual=True, extra={"reader_uid": 1001})
    assert not m.supervisor.jobs()


def test_edge_iq_cannot_be_scheduled_or_automated():
    rules = {"start-edge": {"kind": "aprs", "start": "watch"}}
    with pytest.raises(config.ConfigError, match="manual start"):
        config.parse({**stations(EDGE), "rules": rules})
    schedules = {"timed": {"station": "watch", "at": "12:00", "duration": "1m"}}
    cfg = config.parse({**stations(EDGE), "schedules": schedules})
    with pytest.raises(scheduler.ScheduleError, match="manual start"):
        scheduler.parse_schedules(cfg)


def test_edge_gain_hook_leaves_receiver_alone_even_with_stale_history(tmp_path):
    cfg = config.parse(stations(EDGE))
    m = Manager(cfg, SimulatedBackend(DEMO_DEVICES), Settings(data_dir=tmp_path))
    store = gainstore.Store(tmp_path / "tuning.json")
    gainstore.set_applied(store, "watch", {"label": "stale", "source": "tuned"})
    tuner = gain.Gain(m, store, None, tmp_path / "plans")
    st, radio = cfg.stations["watch"], m.resolved["rtl"]
    argv = ["sdrdsp", "edge-iq"]
    assert "edge-iq" in gain.tunable(st, radio.device)
    assert tuner.hook(st, radio, argv) is argv
    assert not tuner.plans.exists()
    assert tuner.view()["radios"][0]["stations"][0]["applied"] is None
    job = m.supervisor.start("watch", m.device_key("rtl"), None, edge_iq=True)
    try:
        with pytest.raises(gain.GainError, match="busy with edge-iq"):
            tuner.tune_now("rtl", "162M", pause=True)
        assert job.state == "held"
    finally:
        m.shutdown()


def test_edge_api_start_requires_fresh_request_after_interruption(tmp_path, monkeypatch):
    cfg = config.parse(stations(EDGE))
    m = Manager(cfg, SimulatedBackend(DEMO_DEVICES), Settings(demo=True))
    m.boot_stations.add("watch")
    assert not m.recover_station("watch", "rtl")
    # Hold the lease without opening the radio or an IQ socket.
    monkeypatch.setattr(commands, "build", lambda *_: None)
    app = create_app(m, health_log=tmp_path / "health.log")
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        assert c.post("/api/stations/watch/start").status_code == 200
        guard = txguard.TxGuard(m, txguard.GuardConfig(guard=0))
        assert "watch" in guard.begin(145_500_000)["paused"]
        assert c.post("/api/stations/watch/start").status_code == 409
        result = guard.end()
        assert not result["resumed"] and "Use Start" in result["errors"]["watch"]
        assert m.leases.holder(m.device_key("rtl")) is None
        assert c.post("/api/stations/watch/start").status_code == 200
        assert m.leases.holder(m.device_key("rtl")) == "watch"
        # Reloading a changed profile must not reopen the stream either.
        assert m.reload(config.parse(stations({**EDGE, "seconds": 1}))) == {"watch": "stopped"}
        assert m.leases.holder(m.device_key("rtl")) is None


def test_edge_budget_checked_before_handover_and_transfer_is_one_shot(monkeypatch):
    data = stations(EDGE)
    data["stations"]["listening"] = {"device": "rtl", "run": "openwebrx", "profiles": ["fm"]}
    m = Manager(config.parse(data), SimulatedBackend(DEMO_DEVICES), Settings(demo=True))
    m.start_station("listening")
    launch = Mock()
    monkeypatch.setattr(m.supervisor, "start", launch)
    monkeypatch.setattr(commands, "build", lambda *_: ["simulated"])
    with monkeypatch.context() as full:
        full.setattr(supervisor, "MAX_EDGE_IQ", 0)
        with pytest.raises(DeviceBusy, match="edge IQ"):
            m.start_station("watch", manual=True)
    assert m.leases.holder(m.device_key("rtl")) == "listening"
    launch.assert_not_called()
    m.start_station("watch", manual=True)
    assert launch.call_args.kwargs == {"edge_iq": True, "restart": False, "handover": 0.0}
    assert m.leases.holder(m.device_key("rtl")) is None


def test_shared_channels_survive_dashboard_edits_and_can_be_replaced(tmp_path):
    channels = [{"name": "near", "freq": "144.8M"}, {"name": "far", "freq": "145.5M"}]
    fields = {"device": "rtl", "run": "sdrdsp", "command": "multi", "freq": "145M", "rate": "2.4M"}
    path = tmp_path / "stations.yaml"
    path.write_text(yaml.safe_dump(stations({**fields, "channels": channels})))
    sf = StationsFile(path)
    sf.upsert("watch", {**fields, "gain": 20})
    assert sf.raw()["stations"]["watch"]["channels"] == channels
    sf.upsert("watch", {**fields, "channels": channels[::-1]})
    assert sf.raw()["stations"]["watch"]["channels"] == channels[::-1]
    sf.upsert("watch", {**fields, "receivers": "channels.toml"})
    assert "channels" not in sf.raw()["stations"]["watch"]
