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
    assert caps.ranges("bladerf", {}) == [(300e6, 3800e6)]
    assert caps.ranges("bladerf", {"xb200": "auto"}) == [(60e3, 3800e6)]
    assert caps.ranges("bladerf", {"xb200": "bypass"}) == [(300e6, 3800e6)]
    assert (0.5e6, 28.8e6) in caps.ranges("rtlsdr", {"direct_samp": "2"})
    spy = caps.ranges("airspy", {}, 120_000_000)
    assert caps.reaches(spy, 7.1e6) and caps.reaches(spy, 1090e6)
    assert not caps.reaches(caps.ranges("airspy", {}), 7.1e6)
    assert caps.ranges("funcube", {}) == []


def test_antenna_power_and_reference_claims_are_model_specific():
    airspy = caps.hardware_lines("airspy", [])
    assert any("4.5 V" in line and "50 mA" not in line for line in airspy)
    assert any("10 MHz" in line and "R2 only" in line for line in airspy)
    assert any("50 mA max" in line for line in caps.hardware_lines("hackrf", []))


def test_spyverter_only_when_the_device_says_so(client):
    from dataclasses import replace

    m = client.manager
    # The example declares no upconverter; fit a SpyVerter and offset a station.
    spec = m.config.devices["airspy"]
    m.config = replace(
        m.config,
        devices={**m.config.devices, "airspy": replace(spec, upconverter=120_000_000)},
        stations={
            **m.config.stations,
            "hf": cfg.Station("hf", "airspy", "openwebrx", profiles=("40m",), offset=120_000_000),
        },
    )
    m.refresh()
    menu = caps.menu(m)["airspy"]
    assert menu["upconverter"] == 120_000_000
    assert any("Upconverter fitted" in h for h in menu["hardware"])
    assert by_id(caps.menu(m), "airspy")["invent-sid"]["ok"]  # VLF through it
    assert caps.converter_check(m) == []
    # Take it off: no HF, no VLF, and the hf station (offset: 120M) is flagged.
    spec = m.config.devices["airspy"]
    m.config = replace(
        m.config, devices={**m.config.devices, "airspy": replace(spec, upconverter=0)}
    )
    m.refresh()
    menu = caps.menu(m)["airspy"]
    assert menu["upconverter"] == 0 and not any("fitted" in h for h in menu["hardware"])
    assert not by_id(caps.menu(m), "airspy")["invent-sid"]["ok"]
    warn = caps.converter_check(m)
    assert [w.check for w in warn] == ["upconverter"] and "hf" in warn[0].detail


@pytest.mark.parametrize(
    ("raw", "lo"),
    [
        ("spyverter", 120_000_000),
        ("ham-it-up", 125_000_000),
        ("125M", 125_000_000),
        ("none", 0),
        (None, 0),
        (False, 0),
    ],
)
def test_upconverter_key(raw, lo):
    dev = {"match": {"driver": "airspy"}}
    if raw is not None:
        dev["upconverter"] = raw
    assert cfg.parse({"devices": {"a": dev}}).devices["a"].upconverter == lo


def test_upconverter_key_rejects_nonsense():
    with pytest.raises(cfg.ConfigError, match="upconverter"):
        cfg.parse({"devices": {"a": {"match": {"driver": "airspy"}, "upconverter": "magic"}}})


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
    # Every experiment a radio can run is offered on the Airspy R2 and the HackRF,
    # IQ ones and the text ones sdrdsp feeds itself (decoder pipe or sweep).
    for radio in ("airspy", "hackrf"):
        m = by_id(menu, radio)
        for name in ("presence", "navaids", "trunk-id", "doppler-pass", "hydrogen"):
            assert m[f"invent-{name}"]["ok"], (radio, name, m[f"invent-{name}"])
        for name in ("aprs", "ism-census", "pmr446", "coax-light"):
            assert m[f"invent-{name}"]["ok"], (radio, name, m[f"invent-{name}"])
        pr = m["invent-passive-radar"]
        assert not pr["ok"] and "coherent" in pr["why"]
    assert not by_id(menu, "airspy")["invent-spectrum-watch"]["ok"]
    assert "outside this radio's range" in by_id(menu, "airspy")["invent-spectrum-watch"]["why"]
    assert by_id(menu, "hackrf")["invent-spectrum-watch"]["ok"]
    assert (
        by_id(menu, "hackrf")["invent-wspr"]["ok"] and by_id(menu, "hackrf")["invent-clocks"]["ok"]
    )
    wspr = by_id(menu, "airspy")["invent-wspr"]
    if menu["airspy"]["upconverter"]:  # HF through the SpyVerter
        assert wspr["ok"]
    else:
        assert not wspr["ok"] and "outside this radio's range" in wspr["why"]


def test_cb_needs_no_converter_on_an_airspy(client):
    """27 MHz lies inside the Airspy's own range, which starts at 24 MHz."""
    menu = caps.menu(client.manager)
    for radio in ("airspy", "hackrf"):
        f = by_id(menu, radio)
        assert f["cb-packet"]["ok"] and f["watch-cb"]["ok"], radio
        assert "antenna" in f["cb-packet"]["why"]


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


def test_the_log_of_a_feature_from_the_menu(client):
    assert client.post("/api/devices/airspy/features/ism/start").status_code == 200
    r = client.get("/api/stations/ism@airspy/log")
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "ism@airspy" and r.json()["command"]


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("/api/devices/airspy/features/tx/start", 409),
        ("/api/devices/hackrf/features/invent-sid/start", 409),
        ("/api/devices/airspy/features/invent-passive-radar/start", 409),
        ("/api/devices/airspy/features/nope/start", 404),
        ("/api/devices/nope/features/ism/start", 404),
        ("/api/devices/airspy/features/spectrum/start", 409),
    ],
)
def test_menu_refuses_what_cannot_run(client, url, code):
    assert client.post(url).status_code == code


def test_aircraft_on_windows_need_no_readsb(monkeypatch):
    feature = next(f for f in caps.FEATURES if f.id == "adsb")
    only_sdrdsp = {"adsb"}.__contains__  # what components.installed says there
    ranges = [(24e6, 1766e6)]
    for windows, missing in ((False, "readsb is not installed on this box"), (True, None)):
        monkeypatch.setattr(caps.oscompat, "WINDOWS", windows)
        why = caps._why(feature, "rtlsdr", ranges, "", True, only_sdrdsp)
        assert why is None if missing is None else why.startswith(missing)


def test_quick_station_cannot_shadow_the_stations_file(client):
    m = client.manager
    with pytest.raises(StationError, match="stations file"):
        m.start_quick(Station("adsb", "rtl-v3", "decoder", freq=1090_000_000, decoder="readsb"))
    with pytest.raises(StationError, match="unknown device"):
        m.start_quick(Station("x@y", "y", "decoder", freq=1, decoder="readsb"))


def test_status_names_each_feature_once(client):
    """The status event goes to every open page: six radios with the same
    list must not repeat its names and groups six times."""
    menu, status = client.get("/api/features").json(), client.get("/api/status").json()
    names = status["feature_names"]
    assert set(status["features"]) == set(menu)
    for device, entry in menu.items():
        sent = status["features"][device]
        assert {k: sent[k] for k in ("driver", "hardware")} == {
            k: entry[k] for k in ("driver", "hardware")
        }
        assert all(set(f) <= {"id", "ok", "why"} for f in sent["features"])
        assert [names[f["id"]] | f for f in sent["features"]] == entry["features"]


def test_api_features(client):
    menu = client.get("/api/features").json()
    assert set(menu) == set(client.manager.config.devices)


@pytest.mark.usefixtures("as_linux")
def test_a_radio_specific_program_that_is_missing_is_named():
    from sdrbox import capabilities as cap

    adsb = next(f for f in cap.FEATURES if f.id == "adsb")
    rs = cap.ranges("airspy", {}, 0)
    have = lambda c: c != "prog:airspy_adsb"  # noqa: E731
    why = cap._why(adsb, "airspy", rs, "", True, have)
    assert why and why.startswith("airspy_adsb is not installed") and "extras install adsb" in why
    assert cap._why(adsb, "rtlsdr", cap.ranges("rtlsdr", {}, 0), "", True, have) is None
