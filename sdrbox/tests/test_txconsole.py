"""The dashboard's TX page: arm, confirm, guard, stop, limits and the audit log.

The band check is the real one (`sdrdsp tx-test --check` from this checkout);
the transmitter is the --simulate stand-in or a fake process.
"""

import io
import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import DeviceBusy, LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import config as cfg
from sdrbox import oscompat, txconsole, txguard

pytestmark = pytest.mark.checkout  # runs sdrdsp from the repository

numpy = pytest.importorskip("numpy")  # sdrdsp's --check needs it

RAW = {
    "devices": {
        "nesdr": {"match": {"driver": "rtlsdr", "serial": "00000002"}},
        "blade": {"match": {"driver": "bladerf"}, "options": {"xb200": "auto"}},
        "hackrf": {"match": {"driver": "hackrf"}},
    },
    "stations": {
        "aprs": {"device": "nesdr", "run": "decoder", "decoder": "direwolf", "freq": "144.8M",
                 "rate": "24k"},
        "uhf": {"device": "blade", "run": "openwebrx", "profiles": ["70cm"]},
        "explore": {"device": "hackrf", "run": "free"},
    },
    "tx_guard": {"guard": "5M", "max_seconds": 600},
    "licence": {"country": "CH", "callsign": "HB9GUS"},
}  # fmt: skip

GOOD = {"device": "hackrf", "mode": "cw", "freq": "432.5M", "gain": 5, "dummy_load": True}


def make(tmp_path, raw=RAW, console=None, **kw):
    conf = cfg.parse(raw)
    m = Manager(
        conf,
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True, data_dir=tmp_path / "data"),
        Supervisor(LeaseManager(), backoff=(0.01,)),
    )
    guard = txguard.TxGuard(m, txguard.parse_section(raw.get("tx_guard"), conf.stations))
    if console is None:
        console = {"audit_log": str(tmp_path / "audit.jsonl")}
    c = txconsole.parse_section(console)
    opts = {"allow_tx": True, "token_set": True, "switch": tmp_path / "tx-enabled", **kw}
    guard.console = txconsole.TxConsole(m, guard, c, **opts)
    return m, guard, guard.console


def audit(tmp_path):
    lines = (tmp_path / "audit.jsonl").read_text().splitlines()
    return [json.loads(x) for x in lines]


@pytest.fixture
def sdrdsp_env(monkeypatch):
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)


def test_parse_section():
    c = txconsole.parse_section(None)
    assert c.max_seconds == 120 and c.allow_amp is False and c.max_gain["hackrf"] == 10
    c = txconsole.parse_section({"max_gain": {"bladerf": 0}, "modes": ["cw"], "allow_amp": True})
    assert c.max_gain == {"hackrf": 10.0, "bladerf": 0.0} and c.modes == ("cw",) and c.allow_amp
    for bad, msg in (
        ([], "mapping"),
        ({"x": 1}, "unknown keys"),
        ({"max_gain": {"rtlsdr": 1}}, "cannot transmit"),
        ({"max_gain": {"hackrf": 60}}, "0..47"),
        ({"max_seconds": 0}, "1..900"),
        ({"max_seconds": "x"}, "tx_console"),
        ({"arm_seconds": 1}, "5..600"),
        ({"modes": ["ssb"]}, "unknown modes"),
    ):
        with pytest.raises(cfg.ConfigError, match=msg):
            txconsole.parse_section(bad)


def test_gain_ranges_match_sdrdsp():
    from sdrdsp.devices import DEVICES

    for k, (lo, hi) in txconsole.TX_GAIN.items():
        assert DEVICES[k].tx_gain_range == (lo, hi)
        assert DEVICES[k].tx_default_gain == txconsole.TX_DEFAULT_GAIN[k]


def test_off_until_flag_token_and_callsign(tmp_path):
    raw = {k: v for k, v in RAW.items() if k != "licence"}
    _, _, c = make(tmp_path, raw, allow_tx=False, token_set=False)
    why = c.reasons()
    assert len(why) == 3
    assert any("--allow-tx" in w for w in why) and any("token" in w for w in why)
    assert any("callsign" in w for w in why)
    with pytest.raises(txconsole.ConsoleError) as exc:
        c.arm(GOOD, "1.2.3.4")
    assert exc.value.status == 403
    assert audit(tmp_path)[-1]["event"] == "refused"
    _, _, c = make(tmp_path)
    assert c.reasons() == [] and c.callsign() == "HB9GUS"


def test_band_limits_must_match_licence_country(tmp_path, sdrdsp_env, monkeypatch):
    # Issue 158: the stations file's licence country and the band file's
    # licence ceiling must agree, or the page refuses to arm.
    hb9 = tmp_path / "hb9.toml"
    hb9.write_text('licence = "CH-HB9"\n[[band]]\nname="2 m"\nlow="144M"\nhigh="146M"\n')
    monkeypatch.setenv("SDRDSP_TX_BANDS", str(hb9))
    _, _, c = make(tmp_path)
    st = c.state()
    assert st["enabled"] and st["bands_licence"] == "CH-HB9"
    raw = {**RAW, "licence": {"country": "FR", "callsign": "F4XYZ"}}
    _, _, c = make(tmp_path, raw)
    with pytest.raises(txconsole.ConsoleError, match="licence CH-HB9") as exc:
        c.arm({**GOOD, "freq": "145.5M"}, "x")
    assert exc.value.status == 403
    assert any("country FR" in r for r in c.state()["reasons"])


@pytest.mark.parametrize("licence", ["CH-HB9", "CH-HB3"])
def test_real_arm_requires_matching_licence_and_ceiling(tmp_path, sdrdsp_env, monkeypatch, licence):
    path = tmp_path / "limits.toml"
    path.write_text(f'licence = "{licence}"\n[[band]]\nname="70 cm"\nlow="430M"\nhigh="440M"\n')
    monkeypatch.setenv("SDRDSP_TX_BANDS", str(path))
    raw = {**RAW, "licence": {"country": "CH", "callsign": f"{licence[3:]}XYZ"}}
    _, guard, c = make(tmp_path, raw, simulate=False, popen=FakeProc)
    armed = c.arm(GOOD, "x")
    assert armed["plan"]["band"] == "70 cm"
    assert c.state()["bands_licence"] == licence and guard.session is None


@pytest.mark.parametrize(
    "bad",
    [
        None,  # tx-bands fails, even though tx-test --check would accept the request
        {},  # older sdrdsp
        {"licence": "CH-HB9"},
        {"licence": "CH-unknown", "ceiling": [[430000000, 440000000]]},
        {"licence": "CH-HB9", "ceiling": [[440000000, 430000000]]},
        {"licence": "CH-HB9", "ceiling": [[True, 440000000]]},
        {"licence": "CH-HB9", "ceiling": [[144000000, 146000000]]},
    ],
)
def test_real_arm_refuses_unverified_limits_even_after_good_poll(tmp_path, monkeypatch, bad):
    _, guard, c = make(tmp_path, simulate=False, popen=FakeProc)
    bands = [{"name": "70 cm", "low": 430000000, "high": 440000000}]
    limits = {"licence": "CH-HB9", "ceiling": [[430000000, 440000000]]}

    def control(argv, cwd, timeout):
        if argv[-1] == "tx-bands":
            if limits is None:
                return txconsole.ProcessOutput(1, "", "lookup failed")
            return txconsole.ProcessOutput(0, json.dumps({"bands": bands, **limits}), "")
        assert argv[-1] == "--check"
        return txconsole.ProcessOutput(0, '{"ok":true,"band":"70 cm"}', "")

    monkeypatch.setattr(c, "_control", control)
    assert c.state()["enabled"]
    limits = bad
    with pytest.raises(txconsole.ConsoleError, match="licence") as exc:
        c.arm(GOOD, "x")
    assert exc.value.status == 403
    assert not c.armed and guard.session is None and not c.state()["enabled"]
    assert audit(tmp_path)[-1]["event"] == "refused"


ANNEMASSE = (46.194, 6.235)  # France, a kilometre from Geneva
SAN_FRANCISCO = (37.77, -122.42)
NEW_YORK = (40.71, -74.0)
TAHOE = (38.955, -119.945)


def abroad(tmp_path, where, raw=RAW, **kw):
    return make(tmp_path, at(where, raw), **kw)


def at(where, raw=RAW):
    return {**raw, "location": {"lat": where[0], "lon": where[1]}} if where else raw


def move(manager, where):
    """As when `location:` in the stations file is edited."""
    manager.reload(cfg.parse(at(where)))


def test_a_visitor_identifies_with_the_prefix(tmp_path, sdrdsp_env):
    _, _, c = abroad(tmp_path, ANNEMASSE, simulate=False, popen=FakeProc)
    st = c.state()
    assert st["enabled"] and st["rules"]["visiting"] and st["rules"]["prefix"] == "F"
    assert st["rules"]["country"] == "France"
    armed = c.arm(GOOD, "x")
    assert armed["confirm"] == "F/HB9GUS" and "ID F/HB9GUS" in armed["plan"]["what"]
    # Shown, never enforced: the box cannot measure its power.
    assert [p["country"] for p in armed["plan"]["power"]] == ["Switzerland", "France"]
    with pytest.raises(txconsole.ConsoleError, match="type your callsign"):
        c.fire({"arm_id": armed["arm_id"], "confirm": "I/HB9GUS"}, "x")
    # 1.85 to 2 MHz is Swiss only, 7.05 MHz is on neither list.
    with pytest.raises(txconsole.ConsoleError, match="visitor in France"):
        c.arm({**GOOD, "freq": "7.05M"}, "x")


@pytest.mark.parametrize("typed", ["hb9gus", "f/hb9gus"])
def test_either_form_of_the_call_confirms(tmp_path, sdrdsp_env, typed):
    _, guard, c = abroad(tmp_path, ANNEMASSE)
    armed = c.arm(GOOD, "x")
    assert c.fire({"arm_id": armed["arm_id"], "confirm": typed}, "x")["on_air"]
    c.stop("x")
    wait_for(lambda: c.current is None and guard.session is None)


def test_the_district_comes_from_the_position(tmp_path, sdrdsp_env):
    _, _, c = abroad(tmp_path, SAN_FRANCISCO, simulate=False, popen=FakeProc)
    assert c.arm(GOOD, "x")["confirm"] == "W6/HB9GUS"
    assert c.state()["rules"]["prefixes"] == ["W6"]
    raw = {**RAW, "licence": {**RAW["licence"], "abroad_as": "w6"}}
    _, _, c = abroad(tmp_path, SAN_FRANCISCO, raw, simulate=False, popen=FakeProc)
    assert c.arm(GOOD, "x")["confirm"] == "W6/HB9GUS"
    # The same line in New York is left over from an earlier stay.
    _, _, c = abroad(tmp_path, NEW_YORK, raw, simulate=False, popen=FakeProc)
    with pytest.raises(txconsole.ConsoleError, match="the call is W2/HB9GUS"):
        c.arm(GOOD, "x")
    # Beside Lake Tahoe both districts are too near to tell apart: the line picks one.
    raw = {**RAW, "licence": {**RAW["licence"], "abroad_as": "W7"}}
    _, _, c = abroad(tmp_path, TAHOE, raw, simulate=False, popen=FakeProc)
    armed = c.arm(GOOD, "x")
    assert armed["confirm"] == "W7/HB9GUS" and armed["plan"]["on_air_also"] == ["W6/HB9GUS"]


def test_a_country_without_rules_stops_the_page(tmp_path, sdrdsp_env):
    _, _, c = abroad(tmp_path, (35.68, 139.69), simulate=False, popen=FakeProc)
    with pytest.raises(txconsole.ConsoleError, match="licence limits"):
        c.arm(GOOD, "x")
    st = c.state()
    assert not st["enabled"] and "in or next to JP" in st["bands_error"]


def test_a_new_position_asks_for_the_limits_again(tmp_path, sdrdsp_env):
    m, _, c = abroad(tmp_path, (46.204, 6.143), simulate=False, popen=FakeProc)
    assert not c.state()["rules"]["visiting"]
    move(m, ANNEMASSE)
    assert c.state()["rules"]["visiting"]


def test_a_move_after_arming_asks_to_arm_again(tmp_path, sdrdsp_env):
    m, _, c = abroad(tmp_path, (46.204, 6.143), simulate=False, popen=FakeProc)
    armed = c.arm(GOOD, "x")
    assert armed["confirm"] == "HB9GUS"
    move(m, ANNEMASSE)
    assert m.settings.location == ANNEMASSE
    with pytest.raises(txconsole.ConsoleError, match="position has changed"):
        c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")
    assert c.arm(GOOD, "x")["confirm"] == "F/HB9GUS"


@pytest.mark.parametrize(
    "file",
    ["lat: 45.8\nlon: [9.0", "latitude: 45.8\nlongitude: 9.0\n", "lat: 45.8N\nlon: 9E\n", "", "\n"],
)
def test_a_position_that_cannot_be_read_stops_the_page(tmp_path, sdrdsp_env, monkeypatch, file):
    saved = tmp_path / "location.yaml"
    saved.write_text(file)
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(saved))
    _, _, c = abroad(tmp_path, (46.204, 6.143), simulate=False, popen=FakeProc)
    # The dashboard goes by the stations file, transmitting goes by neither.
    with pytest.raises(txconsole.ConsoleError, match="which country"):
        c.arm(GOOD, "x")
    assert "which country" in c.state()["bands_error"]
    saved.write_text("lat: 45.808\nlon: 9.085\n")
    assert c.arm(GOOD, "x")["confirm"] == "I/HB9GUS"


def test_an_edited_stations_file_counts_before_the_restart(tmp_path, sdrdsp_env):
    path = tmp_path / "stations.yaml"
    path.write_text(cfg.yaml.safe_dump(at((46.204, 6.143))))
    m, _, c = make(tmp_path, simulate=False, popen=FakeProc)
    m.reload(cfg.load(path))
    assert not c.state()["rules"]["visiting"]
    path.write_text(cfg.yaml.safe_dump(at(ANNEMASSE)))
    assert c.arm(GOOD, "x")["confirm"] == "F/HB9GUS"
    path.write_text(cfg.yaml.safe_dump({**RAW, "Location": {"lat": 1, "lon": 2}}))
    with pytest.raises(txconsole.ConsoleError, match="which country"):
        c.arm(GOOD, "x")
    assert "'Location' must be written" in c.state()["bands_error"]


def test_a_novice_call_needs_the_novice_limits(tmp_path, sdrdsp_env):
    raw = {**RAW, "licence": {"country": "CH", "callsign": "HB3XYZ"}}
    _, _, c = make(tmp_path, raw, simulate=False, popen=FakeProc)
    with pytest.raises(txconsole.ConsoleError, match="CH-HB3"):
        c.arm(GOOD, "x")


def test_licence_of_another_country(tmp_path, sdrdsp_env, monkeypatch):
    path = tmp_path / "fr.toml"
    path.write_text('licence = "FR-HAREC"\n')
    monkeypatch.setenv("SDRDSP_TX_BANDS", str(path))
    raw = {**RAW, "licence": {"country": "FR", "callsign": "F4XYZ"}}
    _, _, c = abroad(tmp_path, ANNEMASSE, raw, simulate=False, popen=FakeProc)
    assert c.arm(GOOD, "x")["confirm"] == "F4XYZ"
    monkeypatch.delenv("SDRDSP_TX_BANDS")
    _, _, c = abroad(tmp_path, None, raw, simulate=False, popen=FakeProc)
    c.state()
    assert "FR-HAREC, FR-3" in c.licence_mismatch()
    raw = {**RAW, "licence": {"country": "NZ", "callsign": "ZL1XYZ"}}
    _, _, c = abroad(tmp_path, None, raw, simulate=False, popen=FakeProc)
    c.state()
    assert "no rules for NZ yet" in c.licence_mismatch()


def test_devices_are_only_the_transmitters(tmp_path):
    _, _, c = make(tmp_path)
    devs = {d["name"]: d for d in c.devices()}
    assert set(devs) == {"blade", "hackrf"}
    assert devs["hackrf"]["gain_max"] == 10 and devs["hackrf"]["amp"] is False
    assert devs["blade"]["gain_min"] == -35 and devs["blade"]["gain_max"] == -10


@pytest.mark.parametrize(
    "change,status,msg",
    [
        ({"dummy_load": False}, 422, "dummy load"),
        ({"device": "nesdr"}, 422, "not a HackRF or bladeRF"),
        ({"mode": "ssb"}, 422, "mode must be"),
        ({"gain": 11}, 422, "0..10 dB"),
        ({"amp": True}, 422, "amplifier is off"),
        ({"freq": "abc"}, 422, "not a frequency"),
        ({"text": "<script>"}, 422, "beacon text"),
        ({"freq": "98.5M"}, 422, "not inside one allowed band"),
        # The CW signal's own 500 Hz reaches 429.99995 MHz, whichever side the LO is.
        ({"freq": "430.0002M"}, 422, "not inside one allowed band"),
        ({"freq": "439.997M", "mode": "nbfm"}, 422, "not inside one allowed band"),
        ({"mode": "playback"}, 422, "pick one of your recordings"),
    ],
)
def test_arm_refuses(tmp_path, sdrdsp_env, change, status, msg):
    _, _, c = make(tmp_path)
    with pytest.raises(txconsole.ConsoleError, match=msg) as exc:
        c.arm({**GOOD, **change}, "1.2.3.4")
    assert exc.value.status == status
    assert c.armed == {}
    last = audit(tmp_path)[-1]
    assert last["event"] == "refused" and last["client"] == "1.2.3.4"


def test_arm_confirm_transmit_stop(tmp_path, sdrdsp_env):
    m, guard, c = make(tmp_path)
    m.start_station("uhf")  # 70 cm: within the guard of 432.5 MHz
    m.start_station("aprs")  # 2 m: far away, keeps running
    armed = c.arm({**GOOD, "text": "test"}, "10.0.0.5")
    assert armed["confirm"] == "HB9GUS"
    assert armed["plan"]["band"] == "70 cm" and armed["plan"]["lo"] == 432_400_000
    assert set(armed["will_pause"]) == {"uhf"}
    state = c.state()
    assert state["armed"]["arm_id"] == armed["arm_id"] and state["on_air"] is None

    with pytest.raises(txconsole.ConsoleError, match="callsign exactly"):
        c.fire({"arm_id": armed["arm_id"], "confirm": "HB9XXX"}, "10.0.0.5")
    with pytest.raises(txconsole.ConsoleError, match="not armed"):
        c.fire({"arm_id": "nope", "confirm": "HB9GUS"}, "10.0.0.5")
    on = c.fire({"arm_id": armed["arm_id"], "confirm": "hb9gus"}, "10.0.0.5")
    assert on["on_air"] and set(on["paused"]) == {"uhf"}
    assert guard.session is not None and guard.session.device == "hackrf"
    assert m.supervisor.get("aprs").state in txguard.RUNNING
    assert c.summary() == {"enabled": True, "on_air": True, "freq": "432.5 MHz"}
    # One at a time; the arm was used up.
    with pytest.raises(txconsole.ConsoleError, match="not armed"):
        c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "10.0.0.5")
    assert wait_for(lambda: "nothing is transmitted" in "".join(c.current.lines))

    c.stop("10.0.0.5")
    assert wait_for(lambda: c.current is None)
    assert guard.session is None
    assert wait_for(lambda: m.supervisor.get("uhf").state in txguard.RUNNING)
    events = [e["event"] for e in audit(tmp_path)]
    assert events == ["armed", "refused", "refused", "fire", "refused", "stop", "ended"]
    ended = audit(tmp_path)[-1]
    assert ended["stopped"] == "stopped by hand" and ended["resumed"] == ["uhf"]
    assert c.state()["last"]["stop_reason"] == "stopped by hand"


def test_stop_is_audited_before_signal_and_completion_is_durable(tmp_path, sdrdsp_env):
    _, _, c = make(tmp_path)
    writing_ended = threading.Event()
    finish_ended = threading.Event()
    actions = []
    real_audit = c.audit
    real_signal = c._signal

    def audit_with_barrier(event, **data):
        actions.append(event)
        if event == "ended":
            writing_ended.set()
            assert finish_ended.wait(5)
        real_audit(event, **data)

    def record_signal(tx, sig):
        actions.append("signal")
        real_signal(tx, sig)

    c.audit = audit_with_barrier
    c._signal = record_signal
    armed = c.arm(GOOD, "x")
    c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")
    tx = c.current

    c.stop("x")
    assert writing_ended.wait(5)
    # The process has exited, but completion is not observable until the
    # fsync-backed ended audit call above has returned.
    assert c.current is tx and c.last is None and tx.ended is None
    assert [e["event"] for e in audit(tmp_path)][-1] == "stop"
    # Stopping RF is never held up by an audit write, while the transition
    # lock still commits stop before completion can become observable.
    assert actions.index("signal") < actions.index("stop") < actions.index("ended")

    finish_ended.set()
    assert wait_for(lambda: c.current is None)
    assert c.last is tx and tx.ended is not None
    assert [e["event"] for e in audit(tmp_path)][-2:] == ["stop", "ended"]


def test_ended_audit_failure_is_visible_without_sticking_on_air(tmp_path, sdrdsp_env):
    m, guard, c = make(tmp_path)
    m.start_station("uhf")
    restarted_states = []
    m.subscribe("started", lambda **_: restarted_states.append(c.state()["on_air"]))
    armed = c.arm(GOOD, "x")
    c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")
    real_audit = c.audit

    def fail_ended(event, **data):
        if event == "ended":
            raise txconsole.ConsoleError("cannot write ended audit: disk full", 503)
        real_audit(event, **data)

    c.audit = fail_ended
    c.stop("x")
    assert wait_for(lambda: c.current is None)

    state = c.state()
    assert state["on_air"] is None and state["last"]["audit_error"].endswith("disk full")
    assert c.summary()["audit_error"].endswith("disk full")
    assert guard.session is None and restarted_states[-1]["on_air"]
    event = [item["data"] for item in m.feed if item["data"].get("event") == "tx"][-1]
    assert event["state"] == "off air" and event["audit_error"].endswith("disk full")
    assert [e["event"] for e in audit(tmp_path)][-1] == "stop"


def test_stop_audit_failure_still_stops_and_remains_visible(tmp_path, sdrdsp_env):
    m, guard, c = make(tmp_path)
    armed = c.arm(GOOD, "x")
    c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")
    real_audit = c.audit

    def fail_stop(event, **data):
        if event == "stop":
            raise txconsole.ConsoleError("cannot write stop audit: read-only filesystem", 503)
        real_audit(event, **data)

    c.audit = fail_stop
    immediate = c.stop("x")
    assert immediate["audit_error"].endswith("read-only filesystem")
    assert wait_for(lambda: c.current is None)

    assert c.last.audit_error.endswith("read-only filesystem")
    assert guard.session is None
    event = [item["data"] for item in m.feed if item["data"].get("event") == "tx"][-1]
    assert event["state"] == "off air" and event["audit_error"].endswith("read-only filesystem")
    # Completion is still durable, so the missing stop record is explicit
    # rather than leaving the end of the transmission unaudited as well.
    assert [e["event"] for e in audit(tmp_path)][-1] == "ended"


def test_max_seconds_stops_it(tmp_path, sdrdsp_env):
    _, guard, c = make(tmp_path)
    a = c.arm(GOOD, "x")
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    tx = c.current
    tx.until = 0  # as if the planned length had passed
    assert wait_for(lambda: c.current is None)
    assert tx.stop_reason == "max_seconds" and guard.session is None
    assert audit(tmp_path)[-1]["stopped"] == "max_seconds"


def test_lo_goes_above_the_signal_at_a_lower_band_edge(tmp_path, sdrdsp_env):
    # 144.050 MHz is the 2 m CW calling frequency; 100 kHz below is 143.95 MHz.
    _, _, c = make(tmp_path)
    a = c.arm({**GOOD, "freq": "144.05"}, "x")
    assert a["plan"]["band"] == "2 m" and a["plan"]["lo"] == 144_150_000
    assert a["plan"]["span_low"] == 144_049_750 and a["plan"]["span_high"] == 144_150_000


def test_guard_session_outlasts_the_watchdog(tmp_path, sdrdsp_env):
    # The guard resumes the receivers after tx_guard: max_seconds; the
    # transmission must be over (watchdog, Ctrl-C, kill) before that.
    raw = {**RAW, "tx_guard": {"guard": "5M", "max_seconds": 30}}
    _, _, c = make(tmp_path, raw=raw)
    assert c.max_seconds() == 30 - txconsole.GUARD_MARGIN
    assert c.state()["max_seconds"] == 30 - txconsole.GUARD_MARGIN
    with pytest.raises(txconsole.ConsoleError, match="longer than the 10 s limit"):
        c.arm(GOOD, "x")  # the CW beacon lasts about 15 s
    raw = {**RAW, "tx_guard": {"guard": "5M", "max_seconds": 20}}
    _, _, c = make(tmp_path, raw=raw)
    with pytest.raises(txconsole.ConsoleError, match="leaves no time") as exc:
        c.arm(GOOD, "x")
    assert exc.value.status == 409 and audit(tmp_path)[-1]["event"] == "refused"
    assert c.state()["max_seconds"] == 0


def test_guard_api_cannot_join_or_end_the_pages_transmission(tmp_path, sdrdsp_env):
    m, guard, c = make(tmp_path)
    app = create_app(m, autostart=False, extensions=[guard])
    a = c.arm(GOOD, "x")
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    session = guard.session
    with TestClient(app, headers={"X-Sdrbox": "1"}) as client:
        r = client.post("/api/tx/begin", json={"freq": "144.8M", "device": "blade"})
        assert r.status_code == 409 and "TX page is on air" in r.json()["detail"]
        assert client.post("/api/tx/end").status_code == 409
        assert guard.session is session and session.freq == 432_500_000
        c.stop("x")
        assert wait_for(lambda: c.current is None)
        assert client.post("/api/tx/end").json() == {"resumed": [], "errors": {}}


def test_playback_pauses_receivers_near_its_edges(tmp_path, sdrdsp_env):
    from sdrdsp import sigmf_io

    rec = tmp_path / "data" / "recordings"
    sigmf_io.write_samples(rec / "wide", numpy.zeros(20_000, numpy.complex64), 8e6, 1250e6)
    raw = {
        **RAW,
        "stations": {
            **RAW["stations"],
            "l23": {"device": "nesdr", "run": "decoder", "decoder": "direwolf",
                    "freq": "1261M", "rate": "24k", "autostart": False},
        },
    }  # fmt: skip
    m, _, c = make(tmp_path, raw=raw)
    m.start_station("l23")
    rid = c.state()["recordings"][0]["id"]
    body = {**GOOD, "mode": "playback", "freq": "1252M", "recording": rid}
    a = c.arm(body, "x")  # 1248..1256 MHz on air; 1261 MHz is 5 MHz from the edge
    assert a["plan"]["span_low"] == 1248e6 and a["plan"]["span_high"] == 1256e6
    assert "l23" in a["will_pause"]


def test_watchdog_fires_when_the_wall_clock_steps_back(tmp_path, sdrdsp_env):
    now = [1_000_000.0]
    _, guard, c = make(tmp_path, clock=lambda: now[0])
    a = c.arm(GOOD, "x")
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    tx = c.current
    now[0] -= 3600  # NTP steps the clock back an hour: tx.until is far away now
    tx.deadline = 0  # ...but the planned length has passed on the monotonic clock
    assert wait_for(lambda: c.current is None)
    assert tx.stop_reason == "max_seconds" and guard.session is None


def test_arm_expires_and_disarm(tmp_path, sdrdsp_env):
    now = [1000.0]
    _, _, c = make(tmp_path, clock=lambda: now[0])
    a = c.arm(GOOD, "x")
    now[0] += 61
    assert c.state()["armed"] is None
    with pytest.raises(txconsole.ConsoleError, match="expired"):
        c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    a = c.arm(GOOD, "x")
    assert c.disarm("x") == {"disarmed": [a["arm_id"]]}
    assert audit(tmp_path)[-1]["event"] == "disarmed"


def test_nothing_is_sent_without_an_audit_log(tmp_path, sdrdsp_env):
    blocked = tmp_path / "file"
    blocked.write_text("")
    _, _, c = make(tmp_path, console={"audit_log": str(blocked / "audit.jsonl")})
    with pytest.raises(txconsole.ConsoleError, match="audit log") as exc:
        c.arm(GOOD, "x")
    assert exc.value.status == 503 and c.armed == {}


def test_fire_refuses_a_radio_that_cannot_be_freed(tmp_path, sdrdsp_env, monkeypatch):
    def unexpected_start(*args, **kwargs):
        pytest.fail("the transmitter must not start")

    m, guard, console = make(tmp_path, popen=unexpected_start)
    app = create_app(m, autostart=False, extensions=[guard], token="test-token")
    headers = {"Authorization": "Bearer test-token", "X-Sdrbox": "1"}
    with TestClient(app, headers=headers) as client:
        job = m.start_station("explore")

        def stuck(device):
            assert device == "hackrf"
            raise DeviceBusy(job.device, job.name)

        monkeypatch.setattr(m, "free_device", stuck)
        armed = client.post("/api/tx/arm", json=GOOD).json()
        fire = {"arm_id": armed["arm_id"], "confirm": "HB9GUS"}
        response = client.post("/api/tx/fire", json=fire)
        assert response.status_code == 409 and job.name in response.json()["detail"]
        assert guard.session is None and console.current is None
        assert audit(tmp_path)[-1]["event"] == "failed"


def test_refuses_while_the_command_line_holds_the_guard(tmp_path, sdrdsp_env):
    _, guard, c = make(tmp_path)
    a = c.arm(GOOD, "x")
    guard.begin(432_000_000, "hackrf", 30)
    with pytest.raises(txconsole.ConsoleError, match="holds the TX guard"):
        c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    assert c.state()["external"]["freq"] == 432_000_000
    guard.end()


class FakeProc:
    def __init__(self, argv, **kw):
        self.argv, self.kw = argv, kw
        self.code = None
        self.signals = []
        self.pid = None  # no process group: send_signal is used
        self.stdout = io.BytesIO(b"transmitting; Ctrl-C stops\n")

    def poll(self):
        return self.code

    def send_signal(self, sig):
        self.signals.append(sig)
        self.code = -sig


def test_guard_is_exclusive_while_the_console_process_is_starting(tmp_path, sdrdsp_env):
    launching, proceed = threading.Event(), threading.Event()

    def popen(argv, **kw):
        launching.set()
        assert proceed.wait(5)
        return FakeProc(argv, **kw)

    m, guard, c = make(tmp_path, simulate=False, popen=popen)
    app = create_app(m, autostart=False, extensions=[guard])
    with TestClient(app, headers={"X-Sdrbox": "1"}) as client, ThreadPoolExecutor(1) as pool:
        m.start_station("uhf")
        a = c.arm(GOOD, "x")
        fire = pool.submit(c.fire, {"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
        try:
            assert launching.wait(5) and c.current is None
            session = guard.session
            assert client.post("/api/tx/end").status_code == 409
            assert client.post("/api/tx/begin", json={"freq": "144.8M"}).status_code == 409
            assert guard.session is session and m.supervisor.get("uhf").state == "stopped"
        finally:
            proceed.set()
        assert fire.result(timeout=5)["on_air"]
        c.stop("x")
        assert wait_for(lambda: c.current is None)
        assert guard.session is None and m.supervisor.get("uhf").state in txguard.RUNNING


def test_guard_claimed_by_cli_during_fire_audit_is_left_intact(tmp_path, sdrdsp_env):
    _, guard, c = make(tmp_path, popen=FakeProc)
    armed = c.arm(GOOD, "x")
    audit_event = c.audit

    def audit_then_claim(event, **data):
        audit_event(event, **data)
        if event == "fire":
            guard.begin(144_800_000, "blade")

    c.audit = audit_then_claim
    try:
        with pytest.raises(txconsole.ConsoleError, match="holds the TX guard") as exc:
            c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")
        assert exc.value.status == 409 and c.current is None
        assert guard.session.freq == 144_800_000
    finally:
        guard.stop()


def test_clock_jump_does_not_resume_receivers_before_tx_child_exits(tmp_path, sdrdsp_env):
    m, guard, c = make(tmp_path, simulate=False, popen=FakeProc)
    m.start_station("uhf")
    a = c.arm(GOOD, "x")
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    try:
        session = guard.session
        guard.clock = lambda: session.until + 3600
        guard.monotonic = lambda: session.deadline + 1
        assert guard.expire() is None
        assert guard.session is session and m.supervisor.get("uhf").state == "stopped"
    finally:
        c.stop("x")
        assert wait_for(lambda: c.current is None)
    assert guard.session is None and m.supervisor.get("uhf").state in txguard.RUNNING
    m.shutdown()


def test_shutdown_does_not_resume_receivers_under_a_stuck_tx_child(
    tmp_path, sdrdsp_env, monkeypatch
):
    class Stuck(FakeProc):
        def send_signal(self, sig):
            self.signals.append(sig)

    monkeypatch.setattr(txconsole, "STOP_GRACE", 0)
    m, guard, c = make(tmp_path, simulate=False, popen=Stuck)
    m.start_station("uhf")
    a = c.arm(GOOD, "x")
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    proc = c.current.proc
    try:
        guard.stop()
        assert proc.poll() is None and oscompat.SIGKILL in proc.signals
        assert guard.session is not None and m.supervisor.get("uhf").state == "stopped"
    finally:
        proc.code = 0
        assert wait_for(lambda: c.current is None)
    assert guard.session is None and m.supervisor.get("uhf").state == "stopped"
    m.shutdown()


def test_real_radio_command_line_and_lease(tmp_path, sdrdsp_env):
    procs = []

    def popen(argv, **kw):
        procs.append(FakeProc(argv, **kw))
        return procs[-1]

    m, guard, c = make(tmp_path, simulate=False, popen=popen)
    a = c.arm({**GOOD, "device": "blade", "gain": -12, "mode": "aprs", "packets": 2}, "x")
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    argv = procs[0].argv
    if not oscompat.WINDOWS:  # there Python itself is started, see oscompat.direct
        assert argv[0] == "env" and argv[1].startswith("PYTHONPATH=")  # the checkout, like jobs
        argv = argv[2:]
    assert argv[1:4] == ["-m", "sdrdsp", "tx-test"]
    assert argv[4].startswith("bladerf:serial=") and argv[5:7] == ["432500000", "aprs"]
    for flag in ("--dummy-load", "--no-guard"):
        assert flag in argv
    assert argv[argv.index("--callsign") + 1] == "HB9GUS"
    assert argv[argv.index("--gain") + 1] == "-12"
    assert argv[argv.index("--packets") + 1] == "2"
    assert argv[argv.index("--setting") + 1] == "xb200=auto"
    assert float(argv[argv.index("--max-seconds") + 1]) == 120
    assert "--allow-amp" not in argv and all(procs[0].kw[k] == v for k, v in oscompat.GROUP.items())
    key = m.resolved["blade"].device.key
    assert m.leases.holder(key) == txconsole.OWNER
    # A station cannot take the radio while it transmits.
    with pytest.raises(Exception, match="TX console"):
        m.supervisor.start("uhf", key, [sys.executable, "-c", "pass"])
    c.stop("x")
    assert wait_for(lambda: c.current is None)
    assert m.leases.holder(key) is None and guard.session is None
    assert audit(tmp_path)[-1]["exit_code"] == -2


def test_the_log_names_a_station_whose_radio_was_taken(tmp_path, sdrdsp_env):
    m, _, c = make(tmp_path)
    m.start_station("uhf")
    armed = c.arm(GOOD, "x")
    c.fire({"arm_id": armed["arm_id"], "confirm": armed["confirm"]}, "x")
    uhf = m.config.stations["uhf"]
    m.start_quick(
        replace(uhf, name="mine", run="decoder", decoder="rtl_433", profiles=(), freq=100_000_000)
    )
    c.stop("x")
    assert wait_for(lambda: c.current is None)
    ended = audit(tmp_path)[-1]
    assert ended["event"] == "ended" and ended["resumed"] == []
    assert ended["left_stopped"] == {"uhf": "mine"}
    m.shutdown()


def test_rejected_listen_during_tx_preserves_pager_settings(tmp_path, sdrdsp_env, monkeypatch):
    from sdrbox import pagers

    monkeypatch.setattr(pagers, "multimon_modes", lambda: {"FLEX", "POCSAG1200"})
    # Use the console's real lease with an in-memory transmitter and demo receiver.
    m, guard, console = make(tmp_path, simulate=False, popen=FakeProc)
    panel = pagers.make_extension(None, m.config, m)
    app = create_app(m, autostart=False, extensions=[guard, panel], token="test-token")
    headers = {"Authorization": "Bearer test-token", "X-Sdrbox": "1"}
    with TestClient(app, headers=headers) as client:
        original = {"device": "hackrf", "freq": "432.5M", "modes": ["FLEX"]}
        assert client.post("/api/pagers/start", json=original).status_code == 200
        armed = client.post("/api/tx/arm", json=GOOD).json()
        fire = {"arm_id": armed["arm_id"], "confirm": armed["confirm"]}
        assert "pager@hackrf" in client.post("/api/tx/fire", json=fire).json()["paused"]
        retry = {"device": "hackrf", "freq": "439.9875M", "modes": ["POCSAG1200"]}
        refused = client.post("/api/pagers/start", json=retry)
        assert refused.status_code == 409 and "TX console" in refused.json()["detail"]
        assert client.post("/api/tx/stop").status_code == 200
        assert wait_for(lambda: console.current is None)
        (listener,) = client.get("/api/pagers").json()["running"]
        assert listener["state"] in txguard.RUNNING
        assert (listener["freq"], listener["modes"]) == (432_500_000, ["FLEX"])
        assert m.leases.holder(m.device_key("hackrf")) == "pager@hackrf"
        assert audit(tmp_path)[-1]["resumed"] == ["pager@hackrf"]


def _fire_child(tmp_path, script):
    def popen(_argv, **kw):
        return subprocess.Popen([sys.executable, "-c", script], **kw)

    m, guard, console = make(tmp_path, simulate=False, popen=popen)
    armed = console.arm(GOOD, "x")
    console.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")
    return m, guard, console


@pytest.mark.parametrize(
    "script",
    [
        # Never terminates its line and would grow a text readline forever.
        "import os\nwhile True: os.write(1, b'x' * 4096)\n",
        # Even a child that exits immediately may not submit an oversized line.
        (
            "import sys\n"
            f"sys.stdout.buffer.write(b'y' * ({txconsole.TX_OUTPUT_LINE_BYTES} + 1) + b'\\n')\n"
            "sys.stdout.flush()\n"
        ),
    ],
    ids=("unterminated-flood", "huge-line"),
)
def test_transmitter_output_overflow_is_killed_and_audited(tmp_path, sdrdsp_env, script):
    manager, guard, console = _fire_child(tmp_path, script)

    assert wait_for(lambda: console.current is None)
    tx = console.last
    assert tx.output_error and "exceeded" in tx.output_error
    assert tx.stop_reason == "transmitter output failure"
    assert tx.exit_code != 0
    assert guard.session is None
    assert manager.leases.holder(tx.armed.device_key) is None
    assert all(len(line.encode("utf-8")) <= txconsole.TX_RETAINED_LINE_BYTES for line in tx.lines)
    ended = audit(tmp_path)[-1]
    assert ended["event"] == "ended" and ended["output_error"] == tx.output_error
    assert (
        len(json.dumps(ended["output"], ensure_ascii=True).encode("utf-8"))
        <= txconsole.TX_AUDIT_OUTPUT_BYTES
    )


def test_transmitter_output_keeps_invalid_utf8_and_final_unterminated_line(tmp_path, sdrdsp_env):
    _, guard, console = _fire_child(
        tmp_path,
        "import sys\nsys.stdout.buffer.write(b'final-\\xff-line')\nsys.stdout.flush()\n",
    )

    assert wait_for(lambda: console.current is None)
    assert console.last.output_error is None and console.last.exit_code == 0
    assert list(console.last.lines) == ["final-\ufffd-line"]
    assert guard.session is None
    ended = audit(tmp_path)[-1]
    assert ended["event"] == "ended" and ended["output"] == ["final-\ufffd-line"]


def test_amp_only_when_allowed(tmp_path, sdrdsp_env):
    procs = []
    _, _, c = make(
        tmp_path,
        console={"audit_log": str(tmp_path / "audit.jsonl"), "allow_amp": True},
        simulate=False,
        popen=lambda argv, **kw: procs.append(FakeProc(argv, **kw)) or procs[-1],
    )
    a = c.arm({**GOOD, "amp": True}, "x")
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    assert "--allow-amp" in procs[0].argv
    c.stop("x")
    assert wait_for(lambda: c.current is None)


def test_the_amplifier_is_refused_on_a_low_band(tmp_path, sdrdsp_env, monkeypatch):
    """sdrdsp decides when arming, before anything is armed or sent (issue 431)."""
    bands = tmp_path / "tx-bands.toml"
    bands.write_text('[[band]]\nname = "10 m"\nlow = "28M"\nhigh = "29.7M"\n')
    monkeypatch.setenv("SDRDSP_TX_BANDS", str(bands))
    _, _, c = make(
        tmp_path, console={"audit_log": str(tmp_path / "audit.jsonl"), "allow_amp": True}
    )
    low = {**GOOD, "freq": "28.2M"}
    with pytest.raises(txconsole.ConsoleError, match=r"amplifier stays off below 100\.000 MHz"):
        c.arm({**low, "amp": True}, "x")
    assert c.armed == {} and audit(tmp_path)[-1]["event"] == "refused"
    assert c.arm(low, "x")["arm_id"]


def test_playback_of_own_recording(tmp_path, sdrdsp_env):
    from sdrdsp import sigmf_io

    rec = tmp_path / "data" / "recordings"
    iq = numpy.zeros(20_000, numpy.complex64)
    sigmf_io.write_samples(rec / "ok", iq, 2_000_000, 433e6, "ci16_le")
    sigmf_io.write_samples(rec / "slow", iq, 250_000, 433e6, "ci16_le")
    _, _, c = make(tmp_path)
    recs = {r["name"]: r for r in c.state()["recordings"]}
    assert set(recs) == {"ok", "slow"}
    body = {**GOOD, "mode": "playback", "freq": "433M", "recording": recs["ok"]["id"]}
    a = c.arm(body, "x")
    assert a["plan"]["occupied_bw"] == 2e6 and a["request"]["recording"] == "ok"
    with pytest.raises(txconsole.ConsoleError, match="sends 2-20 MS/s"):
        c.arm({**body, "recording": recs["slow"]["id"]}, "x")
    with pytest.raises(txconsole.ConsoleError, match="not inside one allowed band"):
        c.arm({**body, "freq": "439.5M"}, "x")  # 2 MHz wide: 440.5 MHz is outside 70 cm


def test_api_needs_login_and_header(tmp_path, sdrdsp_env):
    m, guard, _ = make(tmp_path)
    app = create_app(m, autostart=False, extensions=[guard], token="secret-token-1")
    with TestClient(app) as client:
        assert client.get("/tx").status_code == 200  # the page shows the login form
        assert client.get("/api/tx/console").status_code == 401
        auth = {"Authorization": "Bearer secret-token-1"}
        assert client.post("/api/tx/arm", json=GOOD, headers=auth).status_code == 403  # no X-Sdrbox
        assert client.post("/api/tx/preview", json={}, headers={"X-Sdrbox": "1"}).status_code == 401
        assert client.post("/api/tx/preview", json={}, headers=auth).status_code == 403
        h = {**auth, "X-Sdrbox": "1"}
        st = client.get("/api/tx/console", headers=h).json()
        assert st["enabled"] and st["simulated"] and st["callsign"] == "HB9GUS"
        assert [b["name"] for b in st["bands"]] == ["2 m", "70 cm", "23 cm"]
        assert st["band_shape"]["lo_offset"] == 100_000 and st["watchdog_slack"] == 15
        assert st["band_shape"]["occupied_bw"]["cw"] == 500
        r = client.post("/api/tx/arm", json={**GOOD, "gain": 99}, headers=h)
        assert r.status_code == 422 and "dB" in r.json()["detail"]
        a = client.post("/api/tx/arm", json=GOOD, headers=h).json()
        r = client.post(
            "/api/tx/fire", json={"arm_id": a["arm_id"], "confirm": "HB9GUS"}, headers=h
        )
        assert r.status_code == 200 and r.json()["on_air"]
        assert client.get("/api/status", headers=h).json()["tx_guard"]["console"]["on_air"]
        assert client.post("/api/tx/stop", headers=h).status_code == 200
        assert wait_for(lambda: guard.console.current is None)
        assert client.post("/api/tx/disarm", headers=h).json() == {"disarmed": []}
        events = [e["event"] for e in client.get("/api/tx/audit", headers=h).json()]
        assert events[:4] == ["ended", "stop", "fire", "armed"]


def test_shutdown_stops_a_transmission(tmp_path, sdrdsp_env):
    _, guard, c = make(tmp_path)
    a = c.arm(GOOD, "x")
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    proc = c.current.proc
    guard.stop()
    assert proc.poll() is not None
    assert wait_for(lambda: c.current is None)


def test_serve_flag_and_token_warning(tmp_path):
    from sdrbox import cli

    stations = tmp_path / "s.yaml"
    stations.write_text(json.dumps(RAW))
    args = cli.build_parser().parse_args(
        ["--config", str(stations), "--simulate", "demo", "serve", "--allow-tx"]
    )
    assert args.allow_tx is True
    ext = txguard.make_extension(args, cfg.load(stations), make(tmp_path)[0])
    assert ext.console.allow_tx and not ext.console.token_set


def test_simulated_stand_in_handles_ctrl_c():
    # The same way the console stops it: its own process group, Ctrl-C there
    # (Ctrl-Break on Windows).
    p = subprocess.Popen(
        [sys.executable, "-c", txconsole.SIMULATED, "30"],
        stdout=subprocess.PIPE,
        text=True,
        **oscompat.GROUP,
    )
    assert p.stdout.readline().startswith("simulated radio")
    threading.Timer(0.2, lambda: oscompat.signal_group(p.pid, oscompat.SIGINT)).start()
    assert p.wait(5) == 0
    assert p.stdout.read().strip() == "stopped"


def test_simulated_audit_log_stays_in_the_data_directory(tmp_path, sdrdsp_env):
    _, _, c = make(tmp_path, console={})
    assert c.audit_path == tmp_path / "data" / "tx-audit.jsonl"
    with pytest.raises(txconsole.ConsoleError):
        c.arm({**GOOD, "freq": "98.5M"}, "x")
    assert c.audit_tail()[0]["freq"] == 98_500_000  # refusals log Hz too
    _, _, real = make(tmp_path, console={}, simulate=False)
    assert real.audit_path == txconsole.DEFAULT_AUDIT


def test_switch_file_turns_it_on_without_a_restart(tmp_path, sdrdsp_env):
    _, _, c = make(tmp_path, allow_tx=False)
    assert c.switched_on() is None and "sdrbox tx on" in c.reasons()[0]
    (tmp_path / "tx-enabled").write_text("on\n")
    assert "tx-enabled" in c.switched_on() and c.reasons() == []
    assert c.state()["switched_on_by"].endswith("(sudo sdrbox tx on)")


def test_turning_it_off_stops_what_is_on_the_air(tmp_path, sdrdsp_env):
    _, guard, c = make(tmp_path, allow_tx=False, simulate=False, popen=FakeProc)
    c.switch.write_text("on\n")
    armed = c.arm(GOOD, "x")
    c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")
    tx = c.current
    time.sleep(0.5)
    assert c.current is tx and tx.stop_reason is None
    c.switch.unlink()  # sudo sdrbox tx off
    assert wait_for(lambda: c.current is None and guard.session is None)
    assert "switched off" in tx.stop_reason
    assert [e["event"] for e in audit(tmp_path)][-2:] == ["stop", "ended"]
    assert "switched off" in audit(tmp_path)[-1]["stopped"]


def test_a_check_that_fails_stops_what_is_on_the_air(tmp_path, sdrdsp_env, monkeypatch):
    """An unreadable disk must end the transmission, not the watchdog that ends it."""
    _, guard, c = make(tmp_path, simulate=False, popen=FakeProc)
    armed = c.arm(GOOD, "x")
    c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")
    tx = c.current

    def broken():
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(c, "switched_on", broken)
    assert wait_for(lambda: c.current is None and guard.session is None)
    assert "Input/output error" in tx.stop_reason
    assert "Input/output error" in audit(tmp_path)[-1]["stopped"]


def test_the_page_is_free_again_when_the_receivers_do_not_start(tmp_path, sdrdsp_env, monkeypatch):
    m, guard, c = make(tmp_path, simulate=False, popen=FakeProc)
    armed = c.arm(GOOD, "x")
    c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")
    real = guard.end

    def broken(*a, **k):
        real(*a, **k)
        raise RuntimeError("surprise")

    monkeypatch.setattr(guard, "end", broken)
    c.stop("x")
    assert wait_for(lambda: c.current is None)
    assert audit(tmp_path)[-1]["resume_errors"] == {"tx_guard": "surprise"}
    assert not m.leases.all()


def test_a_switch_that_cannot_be_read_is_off(tmp_path, sdrdsp_env):
    class Unreadable:
        def is_file(self):
            raise OSError(5, "Input/output error")

    _, _, c = make(tmp_path, allow_tx=False, switch=Unreadable())
    assert c.switched_on() is None


def test_nothing_transmits_while_the_station_runs_with_an_old_file(tmp_path, sdrdsp_env):
    _, _, c = make(tmp_path, off="the stations file is damaged")
    c.switch.write_text("on\n")
    assert c.switched_on() is None and "file is damaged" in c.reasons()[0]
    with pytest.raises(txconsole.ConsoleError, match="file is damaged"):
        c.arm(GOOD, "x")


def test_plain_numbers_are_mhz():
    assert txconsole.parse_freq("432.5") == 432_500_000
    assert txconsole.parse_freq("144.8M") == 144_800_000
    assert txconsole.parse_freq(" 1296 ") == 1_296_000_000
    assert txconsole.parse_freq("50k") == 50_000  # a suffix is taken as typed
    assert txconsole.parse_freq("432500000") == 432_500_000


def test_will_pause_names_the_radios_own_station(tmp_path, sdrdsp_env):
    m, _, c = make(tmp_path)
    m.start_station("explore")  # free station on the HackRF
    a = c.arm({**GOOD, "freq": "1296"}, "x")  # 23 cm: nothing near it listens
    assert a["will_pause"] == {"explore": "holds the transmitting radio"}


def test_only_tx_options_reach_sdrdsp(tmp_path, sdrdsp_env):
    raw = {**RAW, "devices": {**RAW["devices"],
           "blade": {"match": {"driver": "bladerf"}, "options": {"xb200": "auto", "biastee": "true"}}}}  # fmt: skip
    procs = []
    _, _, c = make(
        tmp_path, raw, simulate=False,
        popen=lambda argv, **kw: procs.append(FakeProc(argv, **kw)) or procs[-1],
    )  # fmt: skip
    a = c.arm({**GOOD, "device": "blade", "gain": -20}, "x")
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    settings = [procs[0].argv[i + 1] for i, w in enumerate(procs[0].argv) if w == "--setting"]
    assert settings == ["xb200=auto"]
    c.stop("x")
    assert wait_for(lambda: c.current is None)


def test_bands_failure_is_shown_and_not_retried_every_poll(tmp_path):
    calls = []

    def popen(argv, **kw):
        calls.append(argv)
        raise FileNotFoundError("python3")

    _, _, c = make(tmp_path, control_popen=popen)
    st = c.state()
    assert st["bands"] == [] and "cannot run sdrdsp" in st["bands_error"]
    c.state()
    assert len(calls) == 1


def _control_child(script, processes):
    def popen(_argv, **kw):
        proc = subprocess.Popen([sys.executable, "-c", script], **kw)
        processes.append(proc)
        return proc

    return popen


def test_the_bands_are_asked_again_after_an_hour(tmp_path):
    """Some limits change on a date, and the page may stay open for weeks."""
    processes = []
    popen = _control_child('print(\'{"bands": [{"name": "2 m"}]}\')', processes)
    _, _, c = make(tmp_path, control_popen=popen)
    assert c.bands() == c.bands() == [{"name": "2 m"}]
    assert len(processes) == 1
    c._bands_at -= txconsole.BANDS_KEEP + 1
    assert c.bands() == c.bands() == [{"name": "2 m"}]
    assert len(processes) == 2


@pytest.mark.parametrize("operation", ["bands", "check"])
def test_control_command_output_flood_is_bounded_and_killed(tmp_path, operation):
    processes = []
    popen = _control_child("import os\nwhile True: os.write(1, b'x' * 4096)\n", processes)
    _, _, c = make(tmp_path, control_popen=popen)

    if operation == "bands":
        assert c.bands() == []
        detail = c._bands_error
    else:
        with pytest.raises(txconsole.ConsoleError) as caught:
            c._check(["tx-test"])
        assert caught.value.status == 503
        detail = str(caught.value)

    assert detail and "stdout exceeded" in detail
    assert processes and processes[0].poll() is not None
    assert len(detail.encode("utf-8")) < txconsole.TX_CONTROL_STDOUT_BYTES


def test_control_command_timeout_kills_process_group(tmp_path, monkeypatch):
    processes = []
    popen = _control_child("import time; time.sleep(60)", processes)
    monkeypatch.setattr(txconsole, "TX_CHECK_TIMEOUT", 0.05)
    _, _, c = make(tmp_path, control_popen=popen)

    with pytest.raises(txconsole.ConsoleError, match=r"0\.05-second limit") as caught:
        c._check(["tx-test"])

    assert caught.value.status == 503
    assert processes and processes[0].poll() is not None


def test_control_command_budget_refuses_excess_without_starting_a_child(tmp_path):
    calls = []

    def popen(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("capacity refusal must happen before Popen")

    _, _, c = make(tmp_path, control_popen=popen)
    for _ in range(txconsole.TX_CONTROL_JOBS):
        assert c._control_slots.acquire(blocking=False)
    try:
        with pytest.raises(txconsole.ConsoleError, match="already running") as caught:
            c._check(["tx-test"])
        assert caught.value.status == 429 and calls == []
        assert c.bands() == [] and "already running" in c._bands_error
        assert c._bands_retry == 0  # capacity is transient, not cached for a minute
    finally:
        for _ in range(txconsole.TX_CONTROL_JOBS):
            c._control_slots.release()


def test_control_command_invalid_utf8_is_safe_and_visible(tmp_path):
    processes = []
    popen = _control_child(
        "import sys; sys.stdout.buffer.write(b'not-json-\\xff\\n'); sys.stdout.flush()",
        processes,
    )
    _, _, c = make(tmp_path, control_popen=popen)

    with pytest.raises(txconsole.ConsoleError, match="not-json") as caught:
        c._check(["tx-test"])

    assert caught.value.status == 422 and "\ufffd" in str(caught.value)
    assert len(str(caught.value).encode("utf-8")) <= txconsole.TX_CONTROL_ERROR_BYTES + 64


PREVIEW = {"mean_dbfs": -3.1, "peak_dbfs": -3.1, "waterfall": [[0]], "spectrum": {"db": [0]}}


def _preview_popen(calls, reply=None):
    """The real sdrdsp, except that --preview (it needs GNU Radio) gets an answer here."""

    def popen(argv, **kw):
        calls.append(argv)
        if "--preview" in argv:
            text = json.dumps(reply or {"ok": True, "preview": PREVIEW})
            argv = [sys.executable, "-c", f"print({text!r})"]
        return subprocess.Popen(argv, **kw)

    return popen


def test_preview_measures_exactly_the_armed_request_and_opens_no_radio(tmp_path, sdrdsp_env):
    calls = []
    _, guard, c = make(tmp_path, control_popen=_preview_popen(calls))
    a = c.arm({**GOOD, "text": "TEST"}, "x")
    got = c.preview({"arm_id": a["arm_id"]})
    argv = calls[-1]
    assert argv[argv.index("tx-test") :] == [*c.armed[a["arm_id"]].argv, "--preview"]
    assert "--dummy-load" not in argv and argv[argv.index("--text") + 1] == "TEST"
    assert got["arm_id"] == a["arm_id"] and got["preview"]["peak_dbfs"] == -3.1
    # Gain 5 of the HackRF's 47 dB, samples 3.1 dB below full scale.
    assert got["below_most_db"] == pytest.approx(45.1)
    count = len(calls)
    assert c.preview({"arm_id": a["arm_id"]}) == got and len(calls) == count  # asked once
    assert guard.session is None and c.current is None
    assert [e["event"] for e in audit(tmp_path)] == ["armed"]  # nothing was sent


def test_preview_needs_an_armed_request_and_a_quiet_transmitter(tmp_path, sdrdsp_env):
    _, _, c = make(tmp_path, control_popen=_preview_popen([]))
    for body in (None, {}, {"arm_id": "nope"}):
        with pytest.raises(txconsole.ConsoleError, match=r"arm again|JSON object"):
            c.preview(body)
    first = c.arm(GOOD, "x")
    c.fire({"arm_id": first["arm_id"], "confirm": "HB9GUS"}, "x")
    second = c.arm(GOOD, "x")
    # It would take the processor from the transmission on air.
    with pytest.raises(txconsole.ConsoleError, match="on air"):
        c.preview({"arm_id": second["arm_id"]})
    c.stop("x")
    assert wait_for(lambda: c.current is None)
    assert c.preview({"arm_id": c.arm(GOOD, "x")["arm_id"]})["preview"]  # STOP disarmed it


def test_preview_failure_says_why_and_leaves_the_request_armed(tmp_path, sdrdsp_env):
    def popen(argv, **kw):
        if "--preview" in argv:
            argv = [sys.executable, "-c", "raise SystemExit('No module named gnuradio')"]
        return subprocess.Popen(argv, **kw)

    _, _, c = make(tmp_path, control_popen=popen)
    a = c.arm(GOOD, "x")
    with pytest.raises(txconsole.ConsoleError, match="gnuradio"):
        c.preview({"arm_id": a["arm_id"]})
    assert a["arm_id"] in c.armed


def test_sdrbox_tx_command(tmp_path):
    from io import StringIO

    from sdrbox import cli

    stations = tmp_path / "s.yaml"
    stations.write_text(json.dumps(RAW))
    switch, token = tmp_path / "sw" / "tx-enabled", tmp_path / "token"

    def run(*a):
        out = StringIO()
        argv = ["--config", str(stations), "tx", *a, "--switch", str(switch),
                "--token-file", str(token)]  # fmt: skip
        return cli.main(argv, out), out.getvalue()

    code, text = run()
    assert code == 0 and "NO  switch" in text and "NO  token" in text and "HB9GUS" in text
    token.write_text("t\n")
    code, text = run("on")
    assert switch.is_file() and "can transmit" in text
    code, text = run("off")
    assert not switch.exists() and "is off" in text and "on the air stops" in text
