"""Bias tee: one setting, honoured by every path that opens a radio."""

import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from sdrbox.inventory import Device

from sdrbox import biastee, capabilities, commands, gain, gainmodel, sdrdsp_jobs
from sdrbox import config as cfg
from sdrbox import openwebrx as ow

RTL = Device("rtlsdr", "00000001")
BLOG = Device("rtlsdr", "00001090", extra=(("manufacturer", "RTLSDRBlog"), ("product", "Blog V4")))
AIR = Device("airspy", "a7")
HACK = Device("hackrf", "457863")
BLADE = Device("bladerf", "f12c")
S = commands.Settings(scripts_dir=Path("/opt/box/scripts"), data_dir=Path("/srv/sdr"))


def conf(driver="airspy", device=None, **station):
    dev = {"match": {"driver": driver}, **(device or {})}
    data = {"devices": {"d": dev}, "stations": {"s": {"device": "d", **station}}}
    return cfg.parse(data)


def station(driver="airspy", device=None, **kw):
    c = conf(driver, device, **kw)
    return c.stations["s"], c.devices["d"]


# -- the stations file ---------------------------------------------------------------


def test_off_unless_asked():
    st, spec = station(run="decoder", decoder="rtl_433", freq="433.92M")
    assert spec.bias_tee is None and not biastee.wanted(st, spec)


def test_radio_setting_and_station_override():
    st, spec = station(device={"bias_tee": True}, run="free")
    assert spec.bias_tee is True and biastee.wanted(st, spec)
    st, spec = station(device={"bias_tee": True}, run="free", bias_tee=False)
    assert not biastee.wanted(st, spec)
    st, spec = station(device={"bias_tee": "off"}, run="free", bias_tee="yes")
    assert spec.bias_tee is False and biastee.wanted(st, spec)


def test_old_option_spellings_become_the_radio_setting():
    for key in ("biastee", "bias_tx", "biastee_rx", "bias_tee"):
        _, spec = station(device={"options": {key: "true", "xb200": "auto"}}, run="free")
        assert spec.bias_tee is True
        assert spec.options == {"xb200": "auto"}  # never passed on under a wrong name
    st, spec = station(run="free", settings={"biastee": True})
    assert biastee.wanted(st, spec)


def test_bad_values_are_refused():
    with pytest.raises(cfg.ConfigError, match="bias_tee is true or false"):
        station(device={"bias_tee": "maybe"}, run="free")
    with pytest.raises(cfg.ConfigError, match="bias_tee is true or false"):
        station(run="free", bias_tee=3)


# -- Soapy settings: spelt per driver ------------------------------------------------


@pytest.mark.parametrize(
    "driver,key",
    [
        ("airspy", "biastee"),
        ("rtlsdr", "biastee"),
        ("hackrf", "bias_tx"),
        ("bladerf", "biastee_rx"),
    ],
)
def test_sdrdsp_gets_the_drivers_own_key(driver, key):
    st, spec = station(driver, {"bias_tee": True}, run="sdrdsp", command="rx", freq="145.5M",
                       mode="nbfm")  # fmt: skip
    dev = Device(driver, "1")
    argv = sdrdsp_jobs.build(st, dev, spec, S)
    assert f"{key}=true" in argv
    assert not any(a.startswith("bias_tee=") for a in argv)


def test_explicit_off_is_written_where_the_radio_always_has_one():
    st, spec = station("airspy", run="sdrdsp", command="rx", freq="145.5M", mode="nbfm",
                       bias_tee=False)  # fmt: skip
    assert "biastee=false" in sdrdsp_jobs.build(st, AIR, spec, S)
    st, spec = station("rtlsdr", run="sdrdsp", command="rx", freq="145.5M", mode="nbfm")
    assert not any("bias" in a for a in sdrdsp_jobs.build(st, RTL, spec, S))


def test_fm_pipe_ais_acars_through_sdrdsp_get_it():
    st, spec = station("hackrf", {"bias_tee": True}, run="decoder", decoder="direwolf",
                       freq="144.8M")  # fmt: skip
    assert "bias_tx=true" in commands.build(st, HACK, spec, S)[-1]


# -- programs that switch it themselves -------------------------------------------------


def test_decoder_flags_follow_the_radio_setting():
    st, spec = station("rtlsdr", {"bias_tee": True}, run="decoder", decoder="readsb", freq="1090M")
    assert "--enable-biastee" in commands.build(st, RTL, spec, S)
    st, spec = station("airspy", {"bias_tee": True}, run="decoder", decoder="readsb", freq="1090M")
    assert " -b " in commands.build(st, AIR, spec, S)[2]
    st, spec = station("airspy", {"bias_tee": True}, run="decoder", decoder="acarsdec",
                       freq="131.725M")  # fmt: skip
    assert "-B" in commands.build(st, AIR, spec, S)
    st, spec = station("airspy", {"bias_tee": True}, run="decoder", decoder="ais-catcher",
                       freq="162M")  # fmt: skip
    assert "BIASTEE" in commands.build(st, AIR, spec, S)
    st, spec = station("airspy", {"bias_tee": True}, run="decoder", decoder="readsb",
                       freq="1090M", bias_tee=False)  # fmt: skip
    assert " -b " not in commands.build(st, AIR, spec, S)[2]


def test_recorder_passes_it_to_the_script():
    st, spec = station("airspy", {"bias_tee": True}, run="recorder", freq="137.9M", rate="2.5M")
    assert commands.build(st, AIR, spec, S)[-1] == "bias"
    st, spec = station("airspy", run="recorder", freq="137.9M", rate="2.5M")
    assert commands.build(st, AIR, spec, S)[-1] == "s"
    script = (Path(__file__).parents[2] / "scripts" / "record-iq.sh").read_text()
    assert '-b "$bias"' in script and '-p "$bias"' in script


def test_bladerf_adsb_and_unknown_radios_refuse_it():
    st, spec = station("bladerf", run="decoder", decoder="readsb", freq="1090M", bias_tee=True)
    with pytest.raises(commands.CommandError, match="cannot keep a bias tee on"):
        commands.build(st, BLADE, spec, S)
    st, spec = station("limesdr", run="decoder", decoder="rtl_433", freq="433.92M", bias_tee=True)
    with pytest.raises(commands.CommandError, match="cannot switch a bias tee on limesdr"):
        commands.build(st, Device("limesdr", "1"), spec, S)


# -- OpenWebRX+ ------------------------------------------------------------------------


def test_openwebrx_gets_its_own_field_not_a_device_arg():
    st, spec = station("airspy", {"bias_tee": True}, run="openwebrx", profiles=["2m"])
    entry, _ = ow.render_device(st, spec, AIR, ow.BridgeConfig())
    assert entry["bias_tee"] is True and "bias" not in entry.get("device", "")
    st, spec = station("airspy", {"options": {"biastee": "true"}}, run="openwebrx",
                       profiles=["2m"])  # fmt: skip
    entry, _ = ow.render_device(st, spec, AIR, ow.BridgeConfig())
    assert entry["bias_tee"] is True and entry["device"] == "serial=a7"
    st, spec = station("rtlsdr", {"bias_tee": True}, run="openwebrx", profiles=["2m"])
    assert ow.render_device(st, spec, RTL, ow.BridgeConfig())[0]["bias_tee"] is True


def test_openwebrx_switches_it_off_on_airspy_and_hackrf_and_leaves_rtl_alone():
    st, spec = station("airspy", run="openwebrx", profiles=["2m"])
    assert ow.render_device(st, spec, AIR, ow.BridgeConfig())[0]["bias_tee"] is False
    st, spec = station("rtlsdr", run="openwebrx", profiles=["2m"])
    assert "bias_tee" not in ow.render_device(st, spec, RTL, ow.BridgeConfig())[0]


def test_openwebrx_bladerf_cannot():
    st, spec = station("bladerf", run="openwebrx", profiles=["70cm"], bias_tee=True)
    with pytest.raises(ow.RenderError, match="cannot switch a bias tee on bladerf"):
        ow.render_device(st, spec, BLADE, ow.BridgeConfig())


def test_spyverter_per_band_unless_the_file_says():
    dev = {"upconverter": "spyverter"}
    st, spec = station("airspy", dev, run="openwebrx", profiles=["40m", "2m"])
    entry, warnings = ow.render_device(st, spec, AIR, ow.BridgeConfig())
    by_name = {p["name"]: p for p in entry["profiles"].values()}
    assert [p["bias_tee"] for p in by_name.values()] == [True, False] and not warnings
    st, spec = station("airspy", {**dev, "bias_tee": True}, run="openwebrx", profiles=["40m", "2m"])
    entry, warnings = ow.render_device(st, spec, AIR, ow.BridgeConfig())
    assert all("bias_tee" not in p for p in entry["profiles"].values())
    assert entry["bias_tee"] is True and "every band" in warnings[0]


# -- gain tuning and views ---------------------------------------------------------------


def test_gain_tuning_runs_with_the_lna_powered():
    st, spec = station("hackrf", {"bias_tee": True}, run="decoder", decoder="rtl_433",
                       freq="433.92M")  # fmt: skip
    settings = gain.station_settings(st, spec, "hackrf")
    assert settings == {"bias_tx": "true"}
    assert gainmodel.path_tag(0, settings) == "biastee"
    _, spec = station("airspy", {"bias_tee": True, "options": {"x": "1"}}, run="free")
    assert biastee.device_settings(spec, "airspy") == {"x": "1", "biastee": "true"}


def test_capabilities_say_what_each_radio_can():
    assert "none on the bladeRF 1" in capabilities.CAPS["bladerf"].bias_tee
    assert "Blog V3/V4" in capabilities.CAPS["rtlsdr"].bias_tee
    assert biastee.support("hackrf").current == "50 mA max"
    assert biastee.support("limesdr").can == "unknown"


# -- the launch hook ---------------------------------------------------------------------


def hook_for(c, demo=False):
    manager = SimpleNamespace(settings=SimpleNamespace(demo=demo), config=c, launch_hooks=[])
    ext = biastee.make_extension(None, c, manager)
    ext.attach(manager)
    return manager.launch_hooks[0]


def run_hook(c, dev, argv=("prog",), demo=False):
    st, spec = c.stations["s"], c.devices["d"]
    return hook_for(c, demo)(st, SimpleNamespace(device=dev, spec=spec), list(argv))


def test_hook_switches_it_off_before_a_job_on_airspy_and_hackrf():
    c = conf("airspy", run="decoder", decoder="rtl_433", freq="433.92M")
    argv = run_hook(c, AIR)
    assert argv[1:5] == ["-m", "sdrbox", "bias-tee", "launch"]
    assert argv[argv.index("--state") + 1] == "off" and argv[argv.index("--key") + 1] == "biastee"
    assert argv[-2:] == ["--", "prog"] and argv[argv.index("--args") + 1].startswith(
        "driver=airspy"
    )
    c = conf("hackrf", {"bias_tee": True}, run="decoder", decoder="rtl_433", freq="433.92M")
    argv = run_hook(c, HACK)
    assert argv[argv.index("--state") + 1] == "on" and argv[argv.index("--key") + 1] == "bias_tx"


def test_hook_leaves_generic_rtl_sticks_and_bladerf_alone_unless_on():
    c = conf("rtlsdr", run="decoder", decoder="rtl_433", freq="433.92M")
    assert run_hook(c, RTL) == ["prog"]
    assert run_hook(c, BLOG)[3:5] == ["bias-tee", "launch"]  # a Blog stick has one: off
    c = conf("rtlsdr", run="decoder", decoder="rtl_433", freq="433.92M", bias_tee=True)
    assert "on" in run_hook(c, RTL)
    c = conf("bladerf", run="sdrdsp", command="rx", freq="433.92M", mode="nbfm")
    assert run_hook(c, BLADE) == ["prog"]


def test_hook_skips_demo_openwebrx_free_and_recordings():
    c = conf("airspy", run="decoder", decoder="rtl_433", freq="433.92M")
    assert run_hook(c, AIR, demo=True) == ["prog"]
    assert run_hook(conf("airspy", run="free"), AIR) == ["prog"]
    assert run_hook(conf("airspy", run="openwebrx", profiles=["2m"]), AIR) == ["prog"]
    c = conf("airspy", run="sdrdsp", command="rx", freq="1M", mode="am", source="file:/x")
    assert run_hook(c, AIR) == ["prog"]


def fake_soapy(monkeypatch, fail=False, reads="true"):
    written = []

    class Dev:
        def __init__(self, args):
            if fail:
                raise RuntimeError("busy")
            self.args = args

        def writeSetting(self, k, v):
            written.append((self.args, k, v))

        def readSetting(self, k):
            return reads

    monkeypatch.setitem(sys.modules, "SoapySDR", types.SimpleNamespace(Device=Dev))
    return written


def test_launch_sets_it_then_runs_the_program(monkeypatch):
    written = fake_soapy(monkeypatch)
    ran = []
    monkeypatch.setattr(biastee, "run_program", lambda a: ran.append(a) or 0)
    args = SimpleNamespace(args="driver=airspy,serial=a7", key="biastee", state="on",
                           cmd=["--", "prog", "x"])  # fmt: skip
    assert biastee.cmd_launch(args, None) == 0
    assert written == [("driver=airspy,serial=a7", "biastee", "true")]
    assert ran == [["prog", "x"]]


def test_launch_refuses_to_start_when_on_failed(monkeypatch):
    fake_soapy(monkeypatch, fail=True)
    monkeypatch.setattr(biastee.time, "sleep", lambda s: None)
    monkeypatch.setattr(biastee, "run_program", lambda a: pytest.fail("must not run"))
    args = SimpleNamespace(args="driver=bladerf", key="biastee_rx", state="on", cmd=["prog"])
    assert biastee.cmd_launch(args, None) == 1


def test_launch_runs_anyway_when_off_could_not_be_checked(monkeypatch):
    fake_soapy(monkeypatch, fail=True)
    monkeypatch.setattr(biastee.time, "sleep", lambda s: None)
    ran = []
    monkeypatch.setattr(biastee, "run_program", lambda a: ran.append(a) or 0)
    args = SimpleNamespace(args="driver=airspy", key="biastee", state="off", cmd=["prog"])
    biastee.cmd_launch(args, None)
    assert ran == [["prog"]]


def test_cli_status_and_info(tmp_path):
    from sdrbox.cli import main

    f = tmp_path / "s.yaml"
    f.write_text(
        "devices:\n  air: {match: {driver: airspy}, bias_tee: true}\n"
        "  rtl: {match: {driver: rtlsdr}}\n"
        "stations:\n  a: {device: air, run: free}\n"
        "  b: {device: rtl, run: decoder, decoder: readsb, freq: 1090M, bias_tee: true}\n"
    )
    sim = tmp_path / "sim.yaml"
    sim.write_text("- {driver: airspy, serial: a7}\n- {driver: rtlsdr, serial: '1'}\n")
    out = __import__("io").StringIO()
    assert main(["--config", str(f), "--simulate", str(sim), "bias-tee", "status"], out) == 0
    text = out.getvalue()
    assert "air" in text and "ON" in text and "some models" in text and "b" in text
    out = __import__("io").StringIO()
    assert main(["bias-tee", "info"], out) == 0
    assert "bladeRF 1 (x40, x115) has no bias tee" in out.getvalue()


def test_run_program_returns_the_exit_code_without_exec(monkeypatch):
    monkeypatch.setattr(biastee.os, "name", "nt")
    assert biastee.run_program([sys.executable, "-c", "raise SystemExit(3)"]) == 3
    assert biastee.run_program(["no-such-program-xyz"]) == 127


def test_multi_hook_sets_each_resolved_radio_and_limits_station_override():
    c = conf("airspy", {"bias_tee": True}, run="sdrdsp", command="multi",
             receivers="r.toml", bias_tee=False, freq="145M")  # fmt: skip
    c.devices["other"] = cfg.DeviceSpec("other", {"driver": "hackrf"}, bias_tee=True)
    c.devices["missing"] = cfg.DeviceSpec("missing", {"driver": "bladerf"}, bias_tee=True)
    remote = Device("hackrf", "h7", extra=(("remote", "tcp://pi:55132"),))
    resolved = cfg.resolve(c, [AIR, remote])
    manager = SimpleNamespace(settings=S, config=c, resolved=resolved)
    st = c.stations["s"]
    assert gain.tunable(st, AIR) == "sdrdsp multi: no single frequency"
    argv = commands.build(st, AIR, c.devices["d"], S)
    assert biastee.BiasTee(manager).hook(st, resolved["d"], argv) == [
        *argv,
        "--receiver-bias", "airspy:serial=a7", "off",
        "--receiver-bias", "hackrf:serial=h7,remote=tcp://pi:55132", "on",
    ]  # fmt: skip


def test_multi_bias_limits_and_identity_checks():
    c = conf("airspy", {"bias_tee": True}, run="sdrdsp", command="multi", receivers="r.toml")
    st = c.stations["s"]
    for key in ("label", "device_id"):
        with pytest.raises(ValueError, match="serial"):
            biastee.multi_bias(
                st, cfg.resolve(c, [Device.from_kwargs({"driver": "airspy", key: "a7"})])
            )
    for serial in ("", "a,driver=hackrf", "x" * 256):
        with pytest.raises(ValueError, match=r"serial|too long"):
            biastee.multi_bias(st, cfg.resolve(c, [Device("airspy", serial)]))
    r = cfg.resolve(c, [AIR])["d"]
    with pytest.raises(ValueError, match="too long"):
        biastee.multi_bias(st, {str(i): r for i in range(biastee.MAX_MULTI_BIAS + 1)})


def test_multi_bias_switches_undeclared_receivers_off_only_by_default():
    """#125: a radio with no setting gets the off a single-radio job gets,
    softly (receivers.toml may still choose); never on, never a generic stick."""
    c = conf("airspy", None, run="sdrdsp", command="multi", receivers="r.toml")
    c.devices["hack"] = cfg.DeviceSpec("hack", {"driver": "hackrf"})
    c.devices["rtl"] = cfg.DeviceSpec("rtl", {"driver": "rtlsdr", "serial": "00000001"})
    c.devices["blog"] = cfg.DeviceSpec("blog", {"driver": "rtlsdr", "serial": "00001090"})
    c.devices["blade"] = cfg.DeviceSpec("blade", {"driver": "bladerf"})
    st = c.stations["s"]
    resolved = cfg.resolve(c, [AIR, HACK, RTL, BLOG, BLADE])
    assert biastee.multi_bias(st, resolved, c) == [
        "--receiver-bias", "airspy:serial=a7", "default",
        "--receiver-bias", "hackrf:serial=457863", "default",
        "--receiver-bias", "rtlsdr:serial=00001090", "default",
    ]  # fmt: skip
    assert "on" not in biastee.multi_bias(st, resolved, c)
    # A radio that cannot be named exactly is skipped, not a refused station.
    loose = cfg.resolve(c, [Device.from_kwargs({"driver": "airspy", "label": "a7"})])
    assert biastee.multi_bias(st, loose, c) == []


def test_multi_bias_keeps_explicit_settings_ahead_of_defaults_under_the_cap():
    c = conf("airspy", {"bias_tee": True}, run="sdrdsp", command="multi", receivers="r.toml")
    c.devices["hack"] = cfg.DeviceSpec("hack", {"driver": "hackrf"})
    st = c.stations["s"]
    resolved = cfg.resolve(c, [AIR, HACK])
    explicit = {str(i): resolved["d"] for i in range(biastee.MAX_MULTI_BIAS)}
    args = biastee.multi_bias(st, {"hack": resolved["hack"], **explicit}, c)
    assert len(args) == 3 * biastee.MAX_MULTI_BIAS and "default" not in args
    args = biastee.multi_bias(st, resolved, c)
    assert args == [
        "--receiver-bias", "airspy:serial=a7", "on",
        "--receiver-bias", "hackrf:serial=457863", "default",
    ]  # fmt: skip


def test_ambiguous_secondary_radio_only_blocks_matching_multi_receivers():
    c = conf("airspy", run="sdrdsp", command="multi", receivers="r.toml")
    c.devices["other"] = cfg.DeviceSpec("other", {"driver": "hackrf"}, bias_tee=True)
    node = Device.from_kwargs({"driver": "hackrf", "label": "unknown", "remote": "tcp://pi:55132"})
    resolved = cfg.resolve(c, [AIR, node])
    manager = SimpleNamespace(settings=S, config=c, resolved=resolved)
    argv = biastee.BiasTee(manager).hook(c.stations["s"], resolved["d"], ["multi"])
    assert argv == [
        "multi",
        "--receiver-bias",
        "hackrf:remote=tcp://pi:55132",
        "unresolved",
        "--receiver-bias",
        "airspy:serial=a7",
        "default",
    ]
