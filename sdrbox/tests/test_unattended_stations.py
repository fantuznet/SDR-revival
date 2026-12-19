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

from sdrbox import commands, config, supervisor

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
        m.start_station("watch", extra={"reader_uid": 1001})
    assert not m.supervisor.jobs()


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
            m.start_station("watch")
    assert m.leases.holder(m.device_key("rtl")) == "listening"
    launch.assert_not_called()
    m.start_station("watch")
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
