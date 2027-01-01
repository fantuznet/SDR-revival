"""Tuned gains in OpenWebRX+'s bands (issue 330): which one, when, and whose."""

from __future__ import annotations

import json
import os
import time
from dataclasses import replace

import pytest
from helpers import wait_for
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, Device, SimulatedBackend
from sdrbox.manager import Manager
from test_openwebrx import FakeClient, FakeRunner, owrx, station

from sdrbox import config as cfg
from sdrbox import gain as gainext
from sdrbox import gainstore, owrxgain
from sdrbox import openwebrx as ow

STEP_12 = {"preset": "linearity", "step": 12}
STEP_12_TEXT = "LNA=9,MIX=0,VGA=10"
START = "LNA=9,MIX=6,VGA=11"


def tuned(store, radio, driver, bkey, setting, rate=10e6):
    gainstore.save_tune(
        store,
        radio,
        driver,
        bkey,
        {"best": {"setting": setting}, "rate": rate, "steps": []},
        "full",
    )


def bands(store, policy=None):
    return owrxgain.BandGains(store, lambda: policy or gainstore.parse_policy(None))


def render(driver, gains, section=None, **kw):
    st, spec = station({"driver": driver}, **owrx(["2m", "70cm"], **kw))
    bridge = ow.parse_section(section)
    return ow.render_device(st, spec, Device(driver, "S1"), bridge, gains)[0]


@pytest.fixture
def store(tmp_path):
    return gainstore.Store(tmp_path / "tuning.json")


def test_each_band_gets_its_tuned_gain(store):
    key = Device("airspy", "S1").key
    tuned(store, key, "airspy", "2m", STEP_12)
    entry = render("airspy", bands(store))
    assert entry["rf_gain"] == START  # what a band without a tuned gain starts at
    assert entry["profiles"]["2m"]["rf_gain"] == STEP_12_TEXT
    assert "rf_gain" not in entry["profiles"]["70cm"]


def test_a_hackrf_starts_the_fm_band_with_less(store):
    """68 dB is at the edge of its range there, and 56 hears 1 dB less (issue 645)."""
    section = {"profiles": {"fm": {"name": "FM", "low": "88M", "high": "96M", "start": "92M"}}}
    st, spec = station({"driver": "hackrf"}, **owrx(["fm", "70cm"]))
    args = st, spec, Device("hackrf", "S1"), ow.parse_section(section), bands(store)
    entry = ow.render_device(*args)[0]
    assert entry["rf_gain"] == "AMP=0,LNA=40,VGA=28"
    assert entry["profiles"]["fm"]["rf_gain"] == "AMP=0,LNA=40,VGA=16"
    assert "rf_gain" not in entry["profiles"]["70cm"]
    gainstore.set_pin(store, args[2].key, "hackrf", "fm", {"stages": {"LNA": 16, "VGA": 20}})
    assert ow.render_device(*args)[0]["profiles"]["fm"]["rf_gain"] == "AMP=0,LNA=16,VGA=20"


def test_an_airspy_gain_of_the_older_tuner_does_not_reach_a_band(store):
    """Issue 358: it was often far too low."""
    key = Device("airspy", "S1").key
    tuned(store, key, "airspy", "2m", STEP_12)
    with store.edit() as data:
        data["radios"][key]["bands"]["2m"].pop("rule")
    assert "rf_gain" not in render("airspy", bands(store))["profiles"]["2m"]
    gainstore.set_pin(store, key, "airspy", "2m", STEP_12)
    assert render("airspy", bands(store))["profiles"]["2m"]["rf_gain"] == STEP_12_TEXT


def test_a_pinned_gain_comes_before_the_tuned_one(store):
    key = Device("rtlsdr", "S1").key
    tuned(store, key, "rtlsdr", "2m", {"stages": {"TUNER": 25.4}}, rate=2.4e6)
    gainstore.set_pin(store, key, "rtlsdr", "2m", {"stages": {"TUNER": 38.6}})
    entry = render("rtlsdr", bands(store))
    assert entry["profiles"]["2m"]["rf_gain"] == 38.6 and "rf_gain" not in entry


@pytest.mark.parametrize(
    "kw",
    [
        {"gain": 10},
        {"gain_stages": {"LNA": 1, "MIX": 1, "VGA": 1}},
        {"gain": "agc"},
    ],
)
def test_the_stations_own_gain_wins(store, kw):
    key = Device("airspy", "S1").key
    tuned(store, key, "airspy", "2m", STEP_12)
    entry = render("airspy", bands(store), **kw)
    assert not any("rf_gain" in p for p in entry["profiles"].values())


def test_autotune_switched_off_and_a_missing_radio(store):
    key = Device("airspy", "S1").key
    tuned(store, key, "airspy", "2m", STEP_12)
    off = gainstore.parse_policy({"prelaunch": "off"})
    assert "rf_gain" not in render("airspy", bands(store, off))["profiles"]["2m"]
    assert "rf_gain" not in render("airspy", None)["profiles"]["2m"]


def test_a_narrower_measurement_never_raises_the_gain_of_a_wider_view(store):
    """The tuner saw less spectrum than the band shows: a strong neighbour
    outside its view can still overload the radio."""
    key = Device("airspy", "S1").key
    high, low = {"preset": "linearity", "step": 19}, {"preset": "linearity", "step": 9}
    tuned(store, key, "airspy", "2m", high, rate=1e6)
    tuned(store, key, "airspy", "70cm", low, rate=1e6)
    entry = render("airspy", bands(store))
    assert "rf_gain" not in entry["profiles"]["2m"]
    assert entry["profiles"]["70cm"]["rf_gain"].startswith("LNA=")
    tuned(store, key, "airspy", "2m", high, rate=10e6)
    assert "rf_gain" in render("airspy", bands(store))["profiles"]["2m"]
    # An RTL-SDR's bands follow the signal by themselves: only a full view beats that.
    rtl = Device("rtlsdr", "S1").key
    tuned(store, rtl, "rtlsdr", "2m", {"stages": {"TUNER": 25.4}}, rate=1e6)
    assert "rf_gain" not in render("rtlsdr", bands(store))["profiles"]["2m"]


def test_a_band_is_looked_up_by_its_middle_then_by_where_it_opens(store):
    key = Device("airspy", "S1").key
    tuned(store, key, "airspy", "ism433", STEP_12)
    assert render("airspy", bands(store))["profiles"]["70cm"]["rf_gain"] == STEP_12_TEXT
    gainstore.set_pin(store, key, "airspy", "70cm", {"preset": "linearity", "step": 15})
    assert render("airspy", bands(store))["profiles"]["70cm"]["rf_gain"] == START


def test_the_path_in_front_of_the_radio_counts(store):
    """Tuned with an LNA fed over the antenna cable, or through a converter:
    not the gain of a band without them."""
    key = Device("airspy", "S1").key
    tuned(store, key, "airspy", "2m|biastee", STEP_12)
    tuned(store, key, "airspy", "40m|up120M", STEP_12)
    assert "rf_gain" not in render("airspy", bands(store))["profiles"]["2m"]
    entry = render("airspy", bands(store), bias_tee=True)
    assert entry["profiles"]["2m"]["rf_gain"] == STEP_12_TEXT


def test_a_gain_written_in_the_stations_file_for_a_band_wins(store):
    key = Device("airspy", "S1").key
    tuned(store, key, "airspy", "2m", STEP_12)
    entry = render("airspy", bands(store), {"profiles": {"2m": {"rf_gain": 5}}})
    assert entry["profiles"]["2m"]["rf_gain"] == 5


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("LNA=9,MIX=6,VGA=11", "VGA=11,LNA=9.0,MIX=6", True),
        ("AMP=0,LNA=24,VGA=20", "LNA=24,VGA=20", True),
        (30, "30.0", True),
        ("auto", None, True),
        ("LNA=9,MIX=6,VGA=11", "LNA=9,MIX=6,VGA=12", False),
        (30, "auto", False),
        ("what?", "what?", True),
        ("what?", 3, False),
    ],
)
def test_gains_compare_by_meaning(a, b, same):
    assert owrxgain.same(a, b) is same and owrxgain.same(b, a) is same


# ---------------------------------------------------------------- the bridge


@pytest.fixture
def box(example_config_path, tmp_path):
    if os.name == "nt":  # like test_openwebrx.py; the tests without a bridge run everywhere
        pytest.skip("OpenWebRX+ is not in the Windows bundle")
    conf = cfg.load(example_config_path)
    manager = Manager(conf, SimulatedBackend(DEMO_DEVICES), Settings(demo=True))
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"version": 8, "sdrs": {}}))
    store = gainstore.Store(tmp_path / "gain" / "tuning.json")
    runner = FakeRunner()
    bridge = ow.Bridge(
        conf,
        manager,
        ow.BridgeConfig(settings=settings, debounce=0.02, profiles=ow.CATALOGUE),
        runner=runner,
        client=FakeClient(settings, users=0),
        gains=bands(store),
    )
    bridge.attach(manager)
    bridge.start()
    manager.start_station("wide")
    assert wait_for(lambda: "sdrbox-airspy" in entries(settings) and not bridge.pending)
    yield manager, bridge, runner, settings, store
    bridge.stop()
    manager.shutdown()


def entries(path):
    return json.loads(path.read_text())["sdrs"]


def airspy_key(manager):
    return manager.resolved["airspy"].device.key


def gain_of(path, band="2m"):
    return entries(path)["sdrbox-airspy"]["profiles"][band].get("rf_gain")


def hand(path, value, band=None):
    data = json.loads(path.read_text())
    entry = data["sdrs"]["sdrbox-airspy"]
    (entry if band is None else entry["profiles"][band])["rf_gain"] = value
    path.write_text(json.dumps(data, indent=4))


def test_a_new_gain_reaches_openwebrx_when_nobody_listens(box):
    manager, bridge, runner, settings, store = box
    before = len(runner.calls)
    gainstore.set_pin(store, airspy_key(manager), "airspy", "2m", STEP_12)
    manager.emit("gains", device="airspy")
    assert wait_for(lambda: gain_of(settings) == STEP_12_TEXT and len(runner.calls) == before + 1)
    assert bridge.status()["gains_waiting"] is False


@pytest.mark.parametrize("users", [2, None])
def test_a_new_gain_never_cuts_off_listeners(box, users, monkeypatch):
    manager, bridge, runner, settings, store = box
    monkeypatch.setattr(ow, "GAIN_POLL", 0.05)
    bridge.bridge = replace(bridge.bridge, hold=0.1)  # a station change would go ahead by then
    bridge.client.users = users
    before = len(runner.calls)
    gainstore.set_pin(store, airspy_key(manager), "airspy", "2m", STEP_12)
    manager.emit("gains", device="airspy")
    assert wait_for(lambda: bridge.status()["gains_waiting"])
    time.sleep(0.4)
    assert gain_of(settings) is None and len(runner.calls) == before and bridge.held is None
    bridge.client.users = 0
    assert wait_for(lambda: gain_of(settings) == STEP_12_TEXT)
    assert bridge.status()["gains_waiting"] is False


def test_sync_now_applies_a_waiting_gain(box):
    manager, bridge, _runner, settings, store = box
    bridge.client.users = 3
    gainstore.set_pin(store, airspy_key(manager), "airspy", "2m", STEP_12)
    manager.emit("gains", device="airspy")
    assert wait_for(lambda: bridge.status()["gains_waiting"])
    # It answers "busy" while the check that saw the gain is still finishing.
    assert wait_for(lambda: not bridge.sync().get("busy"))
    assert gain_of(settings) == STEP_12_TEXT and not bridge.status()["gains_waiting"]


def test_a_gain_changed_by_hand_stays(box):
    manager, bridge, _runner, settings, store = box
    key = airspy_key(manager)
    gainstore.set_pin(store, key, "airspy", "2m", STEP_12)
    gainstore.set_pin(store, key, "airspy", "70cm", STEP_12)
    bridge.sync()
    assert gain_of(settings) == gain_of(settings, "70cm") == STEP_12_TEXT
    hand(settings, "LNA=3,MIX=3,VGA=3", "2m")
    gainstore.set_pin(store, key, "airspy", "2m", {"preset": "linearity", "step": 9})
    gainstore.set_pin(store, key, "airspy", "70cm", {"preset": "linearity", "step": 9})
    bridge.sync()
    assert gain_of(settings) == "LNA=3,MIX=3,VGA=3"  # by hand
    assert gain_of(settings, "70cm") not in (STEP_12_TEXT, None)  # ours: follows the pin
    assert bridge.status()["gains_by_hand"] == ["airspy: 2 m"]
    # Emptied in OpenWebRX+'s settings: the tuned gain comes back.
    data = json.loads(settings.read_text())
    del data["sdrs"]["sdrbox-airspy"]["profiles"]["2m"]["rf_gain"]
    settings.write_text(json.dumps(data))
    bridge.sync()
    assert gain_of(settings) == gain_of(settings, "70cm")
    assert bridge.status()["gains_by_hand"] == []


def test_a_device_gain_changed_by_hand_holds_for_every_band(box):
    manager, bridge, _runner, settings, store = box
    gainstore.set_pin(store, airspy_key(manager), "airspy", "2m", STEP_12)
    bridge.sync()
    hand(settings, "LNA=3,MIX=3,VGA=3")
    bridge.sync()
    assert entries(settings)["sdrbox-airspy"]["rf_gain"] == "LNA=3,MIX=3,VGA=3"
    assert gain_of(settings) is None
    assert bridge.status()["gains_by_hand"] == ["airspy: every band"]


def test_saving_openwebrx_settings_unchanged_is_not_a_change_by_hand(box):
    """Its form writes the same stages in its own order."""
    manager, bridge, runner, settings, store = box
    gainstore.set_pin(store, airspy_key(manager), "airspy", "2m", STEP_12)
    bridge.sync()
    before = len(runner.calls)
    hand(settings, "VGA=10,LNA=9,MIX=0", "2m")
    bridge.sync()
    assert len(runner.calls) == before and bridge.status()["gains_by_hand"] == []


def test_a_forgotten_gain_leaves_the_band(box):
    manager, bridge, _runner, settings, store = box
    key = airspy_key(manager)
    gainstore.set_pin(store, key, "airspy", "2m", STEP_12)
    bridge.sync()
    gainstore.forget(store, key, "2m")
    bridge.sync()
    assert gain_of(settings) is None and bridge.status()["gains_by_hand"] == []


def test_an_interrupted_write_does_not_look_like_a_hand(box, monkeypatch):
    """OpenWebRX+ can put its old copy of the file back while it restarts."""
    manager, bridge, _runner, settings, store = box
    key = airspy_key(manager)
    gainstore.set_pin(store, key, "airspy", "2m", STEP_12)
    bridge.sync()
    old = settings.read_text()
    gainstore.set_pin(store, key, "airspy", "2m", {"preset": "linearity", "step": 9})
    bridge.sync()
    new = gain_of(settings)
    settings.write_text(old)
    with bridge._lock:
        bridge._cancel("check")
    bridge.sync()
    assert gain_of(settings) == new != STEP_12_TEXT


def test_the_stations_file_gain_replaces_one_set_by_hand(box):
    _manager, bridge, _runner, settings, _store = box
    hand(settings, "LNA=3,MIX=3,VGA=3", "2m")
    stations = dict(bridge.config.stations)
    stations["wide"] = replace(stations["wide"], gain=10.0)
    bridge.config = replace(bridge.config, stations=stations)
    bridge.sync()
    assert gain_of(settings) is None


def test_a_stopped_station_comes_back_with_the_gain_set_by_hand(box):
    manager, bridge, _runner, settings, _store = box
    hand(settings, "LNA=3,MIX=3,VGA=3", "2m")
    hand(settings, "LNA=2,MIX=2,VGA=2")
    manager.stop_station("wide")
    assert wait_for(lambda: "sdrbox-airspy" not in entries(settings))
    manager.start_station("wide")
    assert wait_for(lambda: "sdrbox-airspy" in entries(settings) and not bridge.pending)
    assert gain_of(settings) == "LNA=3,MIX=3,VGA=3"
    assert entries(settings)["sdrbox-airspy"]["rf_gain"] == "LNA=2,MIX=2,VGA=2"


def test_the_gain_panel_tells_the_bridge(box):
    manager, _bridge, _runner, settings, store = box
    ext = gainext.Gain(manager, store, None, store.path.parent / "launch")
    ext.attach(manager)
    ext.pin("airspy", "2m", STEP_12)
    assert wait_for(lambda: gain_of(settings) == STEP_12_TEXT)
    ext.forget("airspy", "2m")
    assert wait_for(lambda: gain_of(settings) is None)
