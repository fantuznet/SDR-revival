"""Capability table and the per-radio feature menus (dashboard dropdowns)."""

import pytest
from fastapi.testclient import TestClient
from sdrbox.commands import Settings
from sdrbox.config import Station
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager, StationError
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import capabilities as caps
from sdrbox import config as cfg


@pytest.fixture
def client(example_config_path, tmp_path):
    m = Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    app = create_app(m, health_interval=3600, extensions=[caps.FeaturesExtension(m)])
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        c.manager = m
        yield c
        m.shutdown()


def test_ranges_follow_the_converter_boards():
    assert caps.ranges("bladerf", {}, set()) == [(300e6, 3800e6)]
    assert caps.ranges("bladerf", {"xb200": "auto"}, set()) == [(60e3, 3800e6)]
    assert caps.ranges("bladerf", {"xb200": "bypass"}, set()) == [(300e6, 3800e6)]
    assert (0.5e6, 28.8e6) in caps.ranges("rtlsdr", {"direct_samp": "2"}, set())
    spy = caps.ranges("airspy", {}, {120_000_000})
    assert caps.reaches(spy, 7.1e6) and caps.reaches(spy, 1090e6)
    assert not caps.reaches(caps.ranges("airspy", {}, set()), 7.1e6)
    assert caps.ranges("funcube", {}, set()) == []


def by_id(menu, device):
    return {f["id"]: f for f in menu[device]["features"]}


def test_every_radio_gets_the_whole_menu(client):
    menu = caps.menu(client.manager)
    ids = [f.id for f in caps.FEATURES]
    for name, entry in menu.items():
        assert [f["id"] for f in entry["features"]] == ids, name
        assert entry["hardware"], name
    # The Airspy can be explored like the HackRF: free is offered everywhere.
    assert by_id(menu, "airspy")["explore"]["ok"] and by_id(menu, "hackrf")["explore"]["ok"]
    assert by_id(menu, "airspy")["invent-meteors"]["ok"]
    # Genuine limits stay listed, disabled, with the reason.
    tx = by_id(menu, "airspy")["tx"]
    assert not tx["ok"] and "receive-only" in tx["why"]
    assert "tx-test" in by_id(menu, "hackrf")["tx"]["why"]
    sid = by_id(menu, "hackrf")["invent-sid"]
    assert not sid["ok"] and "outside this radio's range" in sid["why"]
    assert "frequency" in by_id(menu, "airspy")["invent-presence"]["why"]


def test_bladerf_without_xb200_cannot_hear_2m(client):
    from dataclasses import replace

    m = client.manager
    spec = m.config.devices["bladerf"]
    m.config = replace(m.config, devices={**m.config.devices, "bladerf": replace(spec, options={})})
    m.refresh()
    f = by_id(caps.menu(m), "bladerf")
    assert not f["aprs"]["ok"] and "XB-200" in f["aprs"]["why"]
    assert f["adsb"]["ok"] and f["ism868"]["ok"]


def test_start_a_feature_from_the_menu(client):
    r = client.post("/api/devices/airspy/features/invent-meteors/start")
    assert r.status_code == 200, r.text
    name = "invent-meteors@airspy"
    status = client.get("/api/status").json()
    row = next(s for s in status["stations"] if s["name"] == name)
    assert row["quick"] and row["extra"] == {"command": "invent", "name": "meteors"}
    dev = next(d for d in status["devices"] if d["name"] == "airspy")
    assert dev["active"] == name and name not in dev["stations"]
    assert status["features"]["airspy"]["features"]
    # A second menu pick on the same radio replaces it; Free forgets it.
    assert client.post("/api/devices/airspy/features/ism/start").status_code == 200
    names = {s["name"] for s in client.get("/api/status").json()["stations"]}
    assert "ism@airspy" in names and name not in names
    assert client.post("/api/stations/ism@airspy/stop").status_code == 200
    assert client.post("/api/devices/airspy/features/explore/start").status_code == 200
    names = {s["name"] for s in client.get("/api/status").json()["stations"]}
    assert "ism@airspy" not in names


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("/api/devices/airspy/features/tx/start", 409),
        ("/api/devices/hackrf/features/invent-sid/start", 409),
        ("/api/devices/airspy/features/invent-presence/start", 409),
        ("/api/devices/airspy/features/nope/start", 404),
        ("/api/devices/nope/features/ism/start", 404),
        ("/api/devices/airspy/features/spectrum/start", 409),
    ],
)
def test_menu_refuses_what_cannot_run(client, url, code):
    assert client.post(url).status_code == code


def test_quick_station_cannot_shadow_the_stations_file(client):
    m = client.manager
    with pytest.raises(StationError, match="stations file"):
        m.start_quick(Station("adsb", "rtl-v3", "decoder", freq=1090_000_000, decoder="readsb"))
    with pytest.raises(StationError, match="unknown device"):
        m.start_quick(Station("x@y", "y", "decoder", freq=1, decoder="readsb"))


def test_api_features(client):
    menu = client.get("/api/features").json()
    assert set(menu) == set(client.manager.config.devices)
