"""The bladeRF 1's DC offset calibration at station starts. No radio: bladeRF-cli is faked."""

import io
import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.commands import Settings, build
from sdrbox.inventory import Device, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import dccal, gain, gainstore

KEY = "bladerf:b7f3b2c9"
INFO = "Serial #: b7f3b2c9\nFPGA size: 115 KLE\nSMB mode: disabled\n"
PIN = {"stages": {"lna": 6, "rxvga1": 30, "rxvga2": 15}}
DONE = "\nRX DC I: Value =  -224, Error =  0.412\nRX DC Q: Value =    96, Error = -0.105\n"


class Cli:
    """Stands in for bladeRF-cli: records the calls, answers in turn."""

    def __init__(self, *answers, info=INFO):
        self.answers, self.calls = list(answers), []
        self.info, self.probes = info, []

    def __call__(self, argv, **kw):
        assert kw["timeout"] <= 30
        if argv[4] == "info":
            self.probes.append(argv)
            return subprocess.CompletedProcess(argv, 0, self.info, "")
        self.calls.append(argv)
        out = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(out, Exception):
            raise out
        return subprocess.CompletedProcess(argv, 0, out, "")


@pytest.fixture
def box(tmp_path):
    def st(**kw):
        return {"device": "blade", "run": "decoder", "autostart": False, **kw}

    conf = cfg.parse(
        {
            "devices": {"blade": {"match": {"driver": "bladerf"}, "options": {"xb200": "auto"}}},
            "stations": {
                "adsb": st(decoder="readsb", freq="1090M"),
                "aprs": st(decoder="direwolf", freq="144.8M"),
                "own": st(decoder="direwolf", freq="144.8M", gain=40),
                "micro": st(decoder="readsb", freq="1090M", lna="unified"),
            },
        }
    )
    m = Manager(
        conf,
        SimpleNamespace(enumerate=lambda: [Device("bladerf", "b7f3b2c9", "bladeRF")]),
        Settings(demo=False, data_dir=tmp_path / "data", sdrdsp_python=sys.executable),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    ext = gain.Gain(m, gainstore.Store(tmp_path / "tuning.json"), None, tmp_path / "launch")
    ext.attach(m)
    yield m, ext
    m.shutdown()


def _hook(m, ext, name):
    st = m.config.stations[name]
    r = m.resolved[st.device]
    return ext.hook(st, r, build(st, r.device, r.spec, m.settings))


def _start(m, ext, name, cli):
    out, ran = io.StringIO(), []
    argv = _hook(m, ext, name)
    assert argv[1:5] == ["-m", "sdrbox", "gain", "launch"]
    code = gain.launch(
        Path(argv[5]),
        out,
        execute=lambda c, e: ran.append((len(cli.calls), c)) or 0,
        calibrator=cli,
    )
    assert code == 0 and len(ran) == 1  # the station's program always starts
    return out.getvalue(), ran[0]


def test_every_start_calibrates_with_the_gain_pinned_for_the_band(box):
    m, ext = box
    band = gain.where(m.config.stations["adsb"], m.resolved["blade"].spec)[1]
    ext.pin("blade", band, PIN)
    cli = Cli(DONE)
    for start in (1, 2):  # a restart does it again
        out, (calls_before, _) = _start(m, ext, "adsb", cli)
        assert len(cli.calls) == start == calls_before  # before the program opens the radio
        assert "DC offset removed for adsb (I -224, Q 96)" in out
    assert cli.calls[0] == [
        "bladeRF-cli", "-d", "*:serial=b7f3b2c9", "-e",
        "xb 200 enable; set frequency rx 1090000000; set lnagain 6; set rxvga1 30; "
        "set rxvga2 15; cal dc rx",
    ]  # fmt: skip
    assert cli.probes == [[*cli.calls[0][:3], "-e", "info", "-e", "print smb_mode"]] * 2
    rec = ext.store.record(KEY, band)
    assert (rec["dc"]["i"], rec["dc"]["q"], rec["dc"]["left"]) == (-224, 96, 0.412)
    assert rec["pin"] == PIN and "dc_failed" not in rec
    row = next(b for b in ext.view()["radios"][0]["bands"] if b["band_key"] == band)
    assert row["dc"]["label"] == "lna 6 rxvga1 30 rxvga2 15"


def test_each_band_keeps_its_own_result_and_an_own_gain_counts(box):
    m, ext = box
    cli = Cli(DONE)
    _start(m, ext, "own", cli)
    assert "set frequency rx 144800000" in cli.calls[0][-1]
    bands = json.loads(ext.store.path.read_text())["radios"][KEY]["bands"]
    assert [k for k, v in bands.items() if v.get("dc")] == [
        gain.where(m.config.stations["own"], m.resolved["blade"].spec)[1]
    ]


def test_a_failed_calibration_is_shown_and_the_station_starts(box):
    m, ext = box
    band = gain.where(m.config.stations["adsb"], m.resolved["blade"].spec)[1]
    ext.pin("blade", band, PIN)
    out, _ = _start(m, ext, "adsb", Cli("Error: Timeout\n"))
    assert "warning: the DC offset stays, calibration failed (Error: Timeout)" in out
    assert ext.store.record(KEY, band)["dc_failed"] == "Error: Timeout"
    _start(m, ext, "adsb", Cli(FileNotFoundError()))
    assert "not installed" in ext.store.record(KEY, band)["dc_failed"]
    _start(m, ext, "adsb", Cli(DONE))
    assert "dc_failed" not in ext.store.record(KEY, band)


def test_a_radio_still_closing_is_tried_again():
    dev, spec = Device("bladerf", "b7f3b2c9"), cfg.DeviceSpec("b", {"driver": "bladerf"})
    waits = []
    busy = "Failed to open device: No device(s) available"
    cli = Cli(DONE, info=busy)

    def wait(seconds):
        waits.append(seconds)
        cli.info = INFO

    assert dccal.run(dev, spec, 433.92e6, None, cli, sleep=wait)["i"] == -224
    assert len(cli.probes) == 2 and len(cli.calls) == 1 and len(waits) == 1
    assert "xb 200" not in cli.calls[0][-1]  # no XB-200 declared
    cli = Cli(DONE, info=busy)
    with pytest.raises(dccal.CalError, match="No device"):
        dccal.run(dev, spec, 433.92e6, None, cli, sleep=waits.append)
    assert len(cli.probes) == 3 and not cli.calls
    cli = Cli(busy, DONE)
    with pytest.raises(dccal.CalError, match="No device"):
        dccal.run(dev, spec, 433.92e6, None, cli, sleep=waits.append)
    assert len(cli.calls) == 1  # no replay after a possible write


def test_probe_error_overrules_an_apparent_match():
    class ProbeError(Cli):
        def __call__(self, argv, **kw):
            proc = super().__call__(argv, **kw)
            if argv[4] == "info":
                proc.stderr = "Error: probe failed"
            return proc

    cli = ProbeError(DONE)
    with pytest.raises(dccal.CalError, match="probe failed"):
        dccal.run(Device("bladerf", "b7f3b2c9"), cfg.DeviceSpec("b", {}), 433.92e6, None, cli)
    assert len(cli.probes) == 1 and not cli.calls


@pytest.mark.parametrize(
    "reply",
    [
        DONE + DONE,
        DONE + "Error: Timeout",
        "Error: calibration failed" + DONE,
        DONE + "RX DC I: Value = invalid",
    ],
)
def test_contradictory_calibration_output_is_not_a_success_or_retried(reply):
    cli = Cli(reply, DONE)
    with pytest.raises(dccal.CalError):
        dccal.run(Device("bladerf", "b7f3b2c9"), cfg.DeviceSpec("b", {}), 433.92e6, None, cli)
    assert len(cli.calls) == 1


def test_other_radios_and_a_bladerf_2_are_left_alone(box):
    m, ext = box
    on = {"dc_calibration": True}
    assert not dccal.wanted(on, Device("hackrf", "1"))
    assert not dccal.wanted(on, None)
    assert not dccal.wanted(on, m.resolved["blade"].device, m.config.stations["micro"])
    assert not dccal.wanted({"dc_calibration": False}, m.resolved["blade"].device)
    # A bladeRF 2.0 nobody declared: identify it before changing any setting.
    ext.pin("blade", gain.where(m.config.stations["aprs"], m.resolved["blade"].spec)[1], PIN)
    cli = Cli(DONE, info=INFO.replace("115 KLE", "49 KLE"))
    out, _ = _start(m, ext, "aprs", cli)
    assert cli.probes and not cli.calls
    assert "DC offset" not in out
    ext.store.set_policy({"dc_calibration": False}, None)
    st = m.config.stations["own"]
    r = m.resolved["blade"]
    assert _hook(m, ext, "own") == build(st, r.device, r.spec, m.settings)


def test_the_calibration_only_receives():
    dev, spec = Device("bladerf", "b7f3b2c9"), cfg.DeviceSpec("b", {}, {"xb200": "auto"})
    for setting in (None, 10, 60, PIN):
        steps = dccal.argv(dev, spec, 1090e6, setting)[-1].split("; ")
        assert steps[-1] == "cal dc rx" and sum(s.startswith("cal") for s in steps) == 1
        assert not any(re.search(r"\btx|rxtx|\blms\b|table|loopback", s) for s in steps)


def test_calibrate_now_from_the_dashboard(box, monkeypatch):
    _, ext = box
    app = FastAPI()
    ext.routes(app)
    cli = Cli(DONE)
    monkeypatch.setattr(ext, "_popen", lambda label: cli)
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        assert c.get("/api/gain").json()["radios"][0]["calibrates"]
        ok = c.post("/api/gain/calibrate", json={"device": "blade", "freq": "1090M"})
        assert ok.status_code == 200 and ok.json()["i"] == -224
        assert ext.store.record(KEY, ok.json()["band_key"])["dc"]["q"] == 96
        assert c.post("/api/gain/calibrate", json={"device": "no", "freq": "1M"}).status_code == 422
        cli.answers = ["Error: Timeout"]
        bad = c.post("/api/gain/calibrate", json={"device": "blade", "freq": "1090M"})
        assert bad.status_code == 422 and "Timeout" in bad.json()["detail"]


@pytest.mark.parametrize(
    "dev",
    [
        Device("bladerf", ""),
        Device("bladerf", "00000000"),
        Device("bladerf", "b7f3b2c9", serial_fallback=True),
        Device("bladerf", "b7f3b2c9", "bladeRF 2.0 micro"),
        Device("bladerf", "b7f3b2c9", extra=(("node", "edge"),)),
    ],
)
def test_unselectable_radio_never_opens(dev):
    cli = Cli(DONE)
    with pytest.raises(dccal.CalError):
        dccal.run(dev, cfg.DeviceSpec("b", {}), 433.92e6, None, cli)
    assert not cli.probes and not cli.calls


@pytest.mark.parametrize(
    "info",
    [
        INFO.replace("b7f3b2c9", "abcdef12"),
        INFO + INFO,
        INFO.replace("115 KLE", "unknown"),
        INFO.replace("disabled", "output"),
    ],
)
def test_uncertain_identity_or_smb_stops_before_tuning(box, info):
    m, _ = box
    r = m.resolved["blade"]
    cli = Cli(DONE, info=info)
    with pytest.raises(dccal.CalError):
        dccal.run(r.device, r.spec, 1090e6, None, cli)
    assert len(cli.probes) == 1 and not cli.calls


def test_simulated_inventory_never_calibrates_even_with_a_realistic_serial(box, monkeypatch):
    m, ext = box
    m.backend = SimulatedBackend([{"driver": "bladerf", "serial": "b7f3b2c9"}])
    m.refresh()
    monkeypatch.setattr(ext, "_popen", lambda _: pytest.fail("unexpected radio access"))
    assert not ext.view()["radios"][0]["calibrates"]
    with pytest.raises(gain.GainError):
        ext.calibrate_now("blade", "1090M")
    cli = Cli(DONE)
    ext.pin("blade", gain.where(m.config.stations["aprs"], m.resolved["blade"].spec)[1], PIN)
    _start(m, ext, "aprs", cli)
    assert not cli.probes and not cli.calls
    for action in ("calibrate", "launch"):
        args = SimpleNamespace(gain_cmd=action, simulate="inventory.yaml")
        assert gain.cmd_gain(args, io.StringIO()) == 2


def test_busy_or_disabled_radio_cannot_be_calibrated(box, monkeypatch):
    m, ext = box
    monkeypatch.setattr(ext, "_popen", lambda _: pytest.fail("unexpected radio access"))
    lease = m.leases.acquire(KEY, "survey")
    with pytest.raises(gain.GainError, match="busy"):
        ext.calibrate_now("blade", "1090M", pause=True)
    assert m.leases.release(KEY, "survey", lease)
    ext.store.set_policy({"dc_calibration": False}, None)
    assert not ext.view()["radios"][0]["calibrates"]
    with pytest.raises(gain.GainError, match="enabled"):
        ext.calibrate_now("blade", "1090M")


@pytest.mark.parametrize("action", ["resume", "stop", "free", "cancel"])
def test_calibration_owns_the_paused_radio_and_respects_operator_intent(box, monkeypatch, action):
    m, ext = box
    # Use the real supervisor's leases without starting any child processes.
    job = m.supervisor.start("own", KEY, None)
    job.state = "running"
    with pytest.raises(gain.GainError, match="busy"):
        ext.calibrate_now("blade", "1090M")
    assert job.state == "running"
    cli = Cli(DONE)

    def run(argv, **kw):
        assert job.state == "stopped" and m.leases.holder(KEY) == "gain calibration"
        if action == "stop":
            m.stop_station("own")
        if action == "free":
            m.free_device("blade")
        if action == "cancel":
            raise gain.GainError("cancelled")
        return cli(argv, **kw)

    monkeypatch.setattr(ext, "_popen", lambda _: run)
    monkeypatch.setattr(m, "start_station", lambda name: m.supervisor.start(name, KEY, None))
    resume = action in ("resume", "cancel")
    if action == "cancel":
        with pytest.raises(gain.GainError, match="cancelled"):
            ext.calibrate_now("blade", "1090M", pause=True)
    else:
        result = ext.calibrate_now("blade", "1090M", pause=True)
        assert result["restarted"] == (["own"] if resume else [])
    assert m.leases.holder(KEY) == ("own" if resume else None)
