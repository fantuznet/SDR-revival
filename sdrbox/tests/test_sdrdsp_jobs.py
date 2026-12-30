import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import wait_for
from sdrbox.config import Station
from sdrbox.inventory import Device, SimulatedBackend
from sdrbox.manager import Manager, StationError

from sdrbox import commands, sdrdsp_jobs
from sdrbox import config as cfg

RTL = Device("rtlsdr", "00000001")
AIR = Device("airspy", "a74068c82f531693")
BLADE = Device("bladerf", "b7f3")
S = commands.Settings(
    data_dir=Path("/srv/sdr"), sdrdsp_dir=Path("/opt/sdr-revival"), sdrdsp_python="python3"
)
PREFIX = ["env", "PYTHONPATH=/opt/sdr-revival", "python3", "-m", "sdrdsp"]


def station(options=None, **kw):
    dev = {"match": {"driver": "x"}}
    if options:
        dev["options"] = options
    conf = cfg.parse({"devices": {"d": dev}, "stations": {"s": {"device": "d", **kw}}})
    return conf.stations["s"], conf.devices["d"]


def rx(**kw):
    return station(run="sdrdsp", command="rx", freq="145.5M", mode="nbfm", **kw)


# -- never transmit -----------------------------------------------------------


@pytest.mark.parametrize("command", ["tx-test", "tx", "TX-Test", "tx_test", "txtest"])
def test_config_rejects_tx_commands(command):
    with pytest.raises(cfg.ConfigError, match="never transmits"):
        station(run="sdrdsp", command=command, freq="145.5M", mode="nbfm")


@pytest.mark.parametrize("arg", ["tx-test", "tx", "--tx", "transmit"])
def test_config_rejects_tx_in_args(arg):
    with pytest.raises(cfg.ConfigError, match="never transmits"):
        rx(args=[arg])


def test_builder_rejects_tx_even_without_config_check():
    # A Station made in code skips cfg.parse; the command builder still refuses.
    st = Station(
        name="evil",
        device="d",
        run="sdrdsp",
        freq=145_500_000,
        extra={"command": "tx-test", "mode": "nbfm"},
    )
    spec = cfg.DeviceSpec("d", {"driver": "hackrf"})
    with pytest.raises(commands.CommandError, match="never transmits"):
        commands.build(st, Device("hackrf", "1"), spec, S)
    sneaky = Station(
        name="sneaky",
        device="d",
        run="sdrdsp",
        freq=145_500_000,
        extra={"command": "rx", "mode": "nbfm", "args": ["tx-test"]},
    )
    with pytest.raises(commands.CommandError, match="never transmits"):
        commands.build(sneaky, Device("hackrf", "1"), spec, S)


@pytest.mark.parametrize(
    "argv",
    [
        [*PREFIX, "tx-test", "hackrf", "145.5M", "cw"],
        [*PREFIX, "rx", "hackrf", "145.5M", "nbfm", "tx-test"],
        [*PREFIX, "testsignal", "/tmp/x"],
        ["python3", "-c", "print(1)"],
        [*PREFIX],
    ],
)
def test_assert_receive_only(argv):
    with pytest.raises(sdrdsp_jobs.NeverTransmit):
        sdrdsp_jobs.assert_receive_only(argv)


def test_receive_only_allows_hackrf_bias_setting():
    argv = [*PREFIX, "rx", "hackrf", "145.5M", "nbfm", "--setting", "bias_tx=true"]
    assert sdrdsp_jobs.assert_receive_only(argv) == argv


def test_extra_args_are_checked_on_full_command(monkeypatch):
    st, spec = rx()
    # Simulate a builder bug that would emit a TX command: still refused.
    monkeypatch.setattr(sdrdsp_jobs, "build", lambda *a: [*PREFIX, "tx-test", "hackrf", "1M", "cw"])
    with pytest.raises(commands.CommandError, match="never transmits"):
        commands.build(st, RTL, spec, S)


# -- validation ---------------------------------------------------------------


@pytest.mark.parametrize(
    "kw,msg",
    [
        ({"command": "devices"}, "needs command"),
        ({}, "needs command"),
        ({"command": "rx", "mode": "nbfm"}, "needs 'freq'"),
        ({"command": "rx", "freq": "1M", "mode": "usb"}, "needs mode"),
        ({"command": "rx", "freq": "1M", "mode": "am", "events": "ft8"}, "events must be"),
        ({"command": "rx", "freq": "1M", "mode": "am", "source": "rtlsdr"}, "source must be"),
        ({"command": "rx", "freq": "1M", "mode": "wbfm", "deemphasis": 60}, "50 or 75"),
        ({"command": "record", "freq": "1M", "format": "wav"}, "format must be"),
        ({"command": "multi"}, "needs receivers"),
        ({"command": "multi", "receivers": "r.toml", "source": "file:x"}, "not source"),
        ({"command": "record", "freq": "1M", "channel": "lots"}, "frequency"),
        ({"command": "hunt", "band": "27"}, "band must be"),
        ({"command": "hunt", "threshold": "loud"}, "could not convert|threshold"),
    ],
)
def test_validation_errors(kw, msg):
    with pytest.raises(cfg.ConfigError, match=msg):
        station(run="sdrdsp", **kw)


# -- command lines ------------------------------------------------------------


def test_rx_rtl():
    st, spec = rx(squelch=-45, gain=30)
    argv = commands.build(st, RTL, spec, S)
    assert argv[:9] == [*PREFIX, "rx", "rtlsdr:serial=00000001", "145500000", "nbfm"]
    assert argv[argv.index("--gain") + 1] == "30"
    assert argv[argv.index("--squelch") + 1] == "-45"
    assert argv[argv.index("--out") + 1] == "null"
    assert argv[-2:] == ["--events", "signal"]


def test_broadcast_sound_follows_the_country():
    def tau(conf_sections, **kw):
        fm = {"device": "d", "run": "sdrdsp", "command": "rx", "freq": "98.5M", "mode": "wbfm"}
        conf = cfg.parse(
            {
                "devices": {"d": {"match": {"driver": "rtlsdr"}}},
                "stations": {"s": {**fm, **kw}},
                **conf_sections,
            }
        )
        s = Manager(
            conf, SimulatedBackend([{"driver": "rtlsdr", "serial": "00000001"}]), S
        ).settings
        argv = commands.build(conf.stations["s"], RTL, conf.devices["d"], s)
        return argv[argv.index("--deemphasis") + 1] if "--deemphasis" in argv else None

    assert tau({}) == tau({"licence": {"country": "CH"}}) == "50"
    assert tau({"licence": {"country": "US"}}) == tau({"regions": ["US"]}) == "75"
    assert tau({"regions": ["US"]}, deemphasis=50) == "50"
    assert tau({"licence": {"country": "BR"}}) == "50"
    assert tau({"regions": ["US"]}, mode="nbfm") is None  # narrow FM has no country


def test_a_reload_takes_the_new_country():
    st = {"device": "d", "run": "free"}
    raw = {"devices": {"d": {"match": {"driver": "rtlsdr"}}}, "stations": {"s": st}}
    m = Manager(cfg.parse(raw), SimulatedBackend([{"driver": "rtlsdr", "serial": "00000001"}]), S)
    assert (m.settings.country, m.settings.deemphasis_us) == (None, 50)
    m.reload(cfg.parse({**raw, "regions": ["US"]}))
    assert (m.settings.country, m.settings.deemphasis_us) == ("US", 75)
    assert m.settings.data_dir == S.data_dir


def test_rx_airspy_spyverter_center_and_settings():
    st, spec = station(
        run="sdrdsp",
        command="rx",
        freq="7.074M",
        mode="am",
        center="7.1M",
        rate="2.5M",
        offset="120M",
        settings={"biastee": True},
        events="morse",
        threshold=-50,
        seconds=30,
    )
    argv = commands.build(st, AIR, spec, S)
    assert argv[6] == "airspy:serial=a74068c82f531693"
    assert argv[argv.index("--center") + 1] == "7100000"
    assert argv[argv.index("--rate") + 1] == "2500000"
    assert argv[argv.index("--upconverter") + 1] == "120000000"
    assert argv[argv.index("--setting") + 1].startswith("biastee=")
    assert argv[argv.index("--events") + 1] == "morse"
    assert argv[argv.index("--threshold") + 1] == "-50"
    assert argv[argv.index("--seconds") + 1] == "30"


def test_rx_device_options_become_settings_and_no_events():
    st, spec = rx(options={"xb200": "auto"}, events="none")
    argv = commands.build(st, BLADE, spec, S)
    assert "xb200=auto" in argv
    assert "--events" not in argv


def test_rx_wav_out_goes_to_data_dir():
    st, spec = rx(out="wav:rx.wav")
    argv = commands.build(st, RTL, spec, S)
    assert argv[argv.index("--out") + 1] == "wav:/srv/sdr/audio/s/rx.wav"
    st, spec = rx(out="udp:127.0.0.1:7355")
    assert "udp:127.0.0.1:7355" in commands.build(st, RTL, spec, S)


def test_file_source_replaces_device():
    st, spec = rx(source="file:rec/cw.sigmf-meta", gain=20, offset="120M")
    argv = commands.build(st, RTL, spec, S)
    assert argv[6] == "file:/srv/sdr/rec/cw.sigmf-meta"
    assert "--gain" not in argv and "--upconverter" not in argv  # nothing to tune in a file
    st, spec = rx(source="file:/data/x.sigmf-meta")
    assert commands.build(st, RTL, spec, S)[6] == "file:/data/x.sigmf-meta"


def test_unsupported_driver():
    st, spec = rx()
    with pytest.raises(commands.CommandError, match="no source for plutosdr"):
        commands.build(st, Device("plutosdr", "1"), spec, S)


def test_device_without_serial():
    st, spec = rx()
    assert commands.build(st, Device("hackrf", ""), spec, S)[6] == "hackrf"


def test_record():
    st, spec = station(
        run="sdrdsp", command="record", freq="137.9M", rate="2.5M", channel="200k", seconds=900
    )
    argv = commands.build(st, AIR, spec, S)
    assert argv[5:8] == ["record", "airspy:serial=a74068c82f531693", "137900000"]
    assert argv[argv.index("--channel") + 1] == "200000"
    assert argv[argv.index("--seconds") + 1] == "900"
    assert argv[argv.index("--out") + 1] == "/srv/sdr/recordings/s"
    assert argv[argv.index("--label") + 1] == "s"
    assert "--events" in argv
    # Rich SigMF metadata for the capture workbench
    metas = [argv[i + 1] for i, a in enumerate(argv) if a == "--meta"]
    assert "station=s" in metas and "serial=a74068c82f531693" in metas
    assert any(m.startswith("sdrbox=") for m in metas)


def test_multi():
    st, spec = station(
        run="sdrdsp", command="multi", receivers="/etc/sdrbox/2m.toml", events="signal"
    )
    argv = commands.build(st, AIR, spec, S)
    assert argv == [*PREFIX, "multi", "/etc/sdrbox/2m.toml", "--events", "signal"]
    st, spec = station(run="sdrdsp", command="multi", receivers="r.toml", seconds=5)
    assert commands.build(st, AIR, spec, S)[-2:] == ["--seconds", "5"]


def test_hunt():
    st, spec = station(
        options={"biastee": True},
        run="sdrdsp",
        command="hunt",
        band=868,
        threshold=10,
        rate="2M",
        gain=20,
        offset="120M",
    )
    argv = commands.build(st, RTL, spec, S)
    assert argv[5:9] == ["gadget", "hunt", "--source", "rtlsdr:serial=00000001"]
    assert argv[argv.index("--band") + 1] == "868"
    assert argv[argv.index("--out") + 1] == "/srv/sdr/hunt"
    assert argv[argv.index("--threshold") + 1] == "10"
    assert argv[argv.index("--setting") + 1].startswith("biastee=")
    assert "--gain" in argv and "--rate" in argv
    assert "--upconverter" not in argv and "--ppm" not in argv
    st, spec = station(run="sdrdsp", command="hunt", freq="433.5M", out="catches", seconds=60)
    argv = commands.build(st, RTL, spec, S)
    assert argv[argv.index("--out") + 1] == "/srv/sdr/catches"
    assert argv[argv.index("--freq") + 1] == "433500000"
    assert argv[-2:] == ["--seconds", "60"]
    assert commands.restarts(st) is True


@pytest.mark.parametrize(
    "argv",
    [
        [*PREFIX, "gadget", "paint", "--text", "x", "--tx", "hackrf"],
        [*PREFIX, "gadget", "pocsag", "send"],
        [*PREFIX, "gadget"],
    ],
)
def test_only_the_hunter_gadget_runs_as_a_station(argv):
    with pytest.raises(sdrdsp_jobs.NeverTransmit):
        sdrdsp_jobs.assert_receive_only(argv)


def test_restart_policy():
    assert commands.restarts(rx()[0]) is True
    assert commands.restarts(rx(source="file:x.sigmf-meta")[0]) is False
    rec = station(run="sdrdsp", command="record", freq="1M")[0]
    assert commands.restarts(rec) is False
    assert commands.restarts(station(run="recorder", freq="1M")[0]) is False
    assert commands.restarts(station(run="decoder", decoder="readsb", freq="1M")[0]) is True


@pytest.mark.checkout
def test_settings_from_environment(monkeypatch):
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", "/usr/share/sdr-revival")
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", "/usr/bin/python3.12")
    s = commands.Settings()
    assert s.sdrdsp_dir == Path("/usr/share/sdr-revival")
    assert s.sdrdsp_python == "/usr/bin/python3.12"
    monkeypatch.delenv("SDRBOX_SDRDSP_DIR")
    assert (commands.Settings().sdrdsp_dir / "sdrdsp" / "__main__.py").exists()


# -- demo mode ----------------------------------------------------------------


def _demo_lines(st, **settings):
    argv = commands.build(
        st, RTL, cfg.DeviceSpec("d", {}), commands.Settings(demo=True, **settings)
    )
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, text=True)
    try:
        return json.loads(proc.stdout.readline())
    finally:
        proc.kill()
        proc.wait()


def test_demo_rx_prints_signal_events():
    msg = _demo_lines(rx()[0])
    assert msg["event"] == "signal" and msg["freq"] == 145_500_000


def test_demo_morse_and_record(tmp_path):
    assert _demo_lines(rx(events="morse")[0])["event"] == "morse"
    rec = station(run="sdrdsp", command="record", freq="1M")[0]
    data = tmp_path / "radio recordings"
    event = _demo_lines(rec, data_dir=data)
    assert event["state"] == "start"
    assert Path(event["path"]) == data / "recordings" / rec.name / "demo.sigmf-data"


def test_manager_runs_demo_sdrdsp_station():
    conf = cfg.parse(
        {
            "devices": {"nesdr": {"match": {"driver": "rtlsdr"}}},
            "stations": {
                "2m": {
                    "device": "nesdr",
                    "run": "sdrdsp",
                    "command": "rx",
                    "freq": "145.5M",
                    "mode": "nbfm",
                }
            },
        }
    )
    mgr = Manager(
        conf,
        SimulatedBackend([{"driver": "rtlsdr", "serial": "1"}]),
        commands.Settings(demo=True),
    )
    try:
        job = mgr.start_station("2m")
        assert job.restart is True
        assert wait_for(lambda: len(mgr.feed) >= 1)
        assert mgr.feed[0]["data"]["event"] == "signal"
        snap = {s["name"]: s for s in mgr.snapshot()["stations"]}
        assert snap["2m"]["extra"]["command"] == "rx"
    finally:
        mgr.shutdown()


def test_manager_reports_command_errors():
    conf = cfg.parse(
        {
            "devices": {"pluto": {"match": {"driver": "plutosdr"}}},
            "stations": {
                "x": {
                    "device": "pluto",
                    "run": "sdrdsp",
                    "command": "rx",
                    "freq": "1M",
                    "mode": "am",
                }
            },
        }
    )
    mgr = Manager(conf, SimulatedBackend([{"driver": "plutosdr", "serial": "1"}]))
    with pytest.raises(StationError, match="no source for plutosdr"):
        mgr.start_station("x")


def test_invent_live():
    st, spec = station(
        options={"biastee": True},
        run="sdrdsp",
        command="invent",
        name="meteors",
        gain=12,
        seconds=30,
        set={"snr": 12},
    )
    argv = commands.build(st, AIR, spec, S)
    assert argv[5:10] == ["invent", "live", "meteors", "airspy:serial=a74068c82f531693", "--leased"]
    assert "--freq" not in argv  # meteors listens on GRAVES by default
    assert argv[argv.index("--country") + 1] == "ITU1"  # what the menu shows, wherever the box is
    assert argv[argv.index("--seconds") + 1] == "30"
    assert argv[argv.index("--gain") + 1] == "12"
    assert argv[argv.index("--setting") + 1].startswith("biastee=")
    assert argv[-2:] == ["--set", "snr=12"]
    assert commands.restarts(st) is True
    # The experiment knows the frequencies of the country, or why there are none.
    argv = commands.build(st, AIR, spec, replace(S, country="US"))
    assert argv[argv.index("--country") + 1] == "US" and "--freq" not in argv
    st, spec = station(
        run="sdrdsp",
        command="invent",
        name="presence",
        freq="433.92M",
        rate="8k",
        source="file:rec.sigmf-meta",
    )
    argv = commands.build(st, RTL, spec, S)
    assert argv[8] == "file:/srv/sdr/rec.sigmf-meta"
    assert argv[argv.index("--freq") + 1] == "433920000"
    assert argv[argv.index("--rate") + 1] == "8000" and "--realtime" in argv


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        ({"name": "passive-radar"}, "cannot run on a radio"),
        ({"name": "nonsense"}, "needs name"),
        ({"name": "pmr446", "span": "446.2M:446M"}, "LOW:HIGH"),
        ({"name": "meteors", "seconds": 0}, "positive"),
        ({"name": "meteors", "set": ["x"]}, "mapping"),
    ],
)
def test_invent_needs(raw, why):
    with pytest.raises(cfg.ConfigError, match=why):
        station(run="sdrdsp", command="invent", **raw)


def test_only_invent_live_runs():
    ok = [*PREFIX, "invent", "live", "meteors", "airspy", "--leased"]
    assert sdrdsp_jobs.assert_receive_only(ok) == ok
    for bad in (["invent", "run", "x", "y"], ["invent", "demo", "all"], ["invent"]):
        with pytest.raises(sdrdsp_jobs.NeverTransmit):
            sdrdsp_jobs.assert_receive_only([*PREFIX, *bad])


def test_marked_satellite_uses_its_usual_recording_folder():
    st, spec = station(run="sdrdsp", command="record", freq="137.9M", rate="2.5M", seconds=120)
    tagged = "p" + "1" * 24 + "_meteor-m2-4"
    argv = commands.build(replace(st, name=tagged), AIR, spec, S)
    assert Path(argv[argv.index("--out") + 1]).name == "meteor-m2-4"
    assert argv[argv.index("--label") + 1] == tagged
