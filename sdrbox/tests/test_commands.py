from pathlib import Path

import pytest
from sdrbox.inventory import Device

from sdrbox import commands
from sdrbox import config as cfg

RTL = Device("rtlsdr", "00000001")
AIR = Device("airspy", "a7")
S = commands.Settings(scripts_dir=Path("/opt/box/scripts"), data_dir=Path("/srv/sdr"))


def station(**kw):
    data = {"devices": {"d": {"match": {"driver": "x"}}}, "stations": {"s": {"device": "d", **kw}}}
    conf = cfg.parse(data)
    return conf.stations["s"], conf.devices["d"]


def test_readsb():
    st, spec = station(run="decoder", decoder="readsb", freq="1090M", gain=40)
    argv = commands.build(st, RTL, spec, S)
    assert argv[:5] == ["readsb", "--device-type", "rtlsdr", "--device", "00000001"]
    assert "--gain" in argv and "40" in argv
    assert argv[-1] == "/srv/sdr/decoded/s"


def test_readsb_needs_rtl():
    st, spec = station(run="decoder", decoder="readsb", freq="1090M")
    with pytest.raises(commands.CommandError, match="needs an RTL-SDR"):
        commands.build(st, AIR, spec, S)


def test_rtl_433_rtl_and_soapy():
    st, spec = station(run="decoder", decoder="rtl_433", freq="433.92M")
    assert commands.build(st, RTL, spec, S)[:5] == ["rtl_433", "-d", ":00000001", "-f", "433920000"]
    assert commands.build(st, AIR, spec, S)[2] == "driver=airspy,serial=a7"


def test_direwolf_pipe():
    st, spec = station(run="decoder", decoder="direwolf", freq="144.8M")
    argv = commands.build(st, RTL, spec, S)
    assert argv[:2] == ["sh", "-c"]
    assert argv[2] == "rtl_fm -d 00000001 -f 144800000 -s 22050 - | direwolf -r 22050 -D 1 -t 0 -"


def test_recorder_and_extra_args():
    st, spec = station(run="recorder", freq="137.9M", rate="2.5M", seconds=900, args=["--x"])
    argv = commands.build(st, AIR, spec, S)
    assert argv == [
        "/opt/box/scripts/record-iq.sh",
        "airspy:a7",
        "137900000",
        "2500000",
        "900",
        "",
        "s",
        "--x",
    ]


def test_free_and_openwebrx_have_no_command():
    st, spec = station(run="free")
    assert commands.build(st, RTL, spec, S) is None
    st, spec = station(run="openwebrx", profiles=["2m"])
    assert commands.build(st, RTL, spec, S) is None


def test_unknown_decoder():
    st, spec = station(run="decoder", decoder="nope", freq="1M")
    with pytest.raises(commands.CommandError, match="unknown decoder"):
        commands.build(st, RTL, spec, S)


def test_default_scripts_dir_is_repo_scripts():
    assert (commands.Settings().scripts_dir / "record-iq.sh").exists()


def test_scripts_dir_env_and_installed_fallback(monkeypatch, tmp_path):
    monkeypatch.setenv("SDRBOX_SCRIPTS_DIR", str(tmp_path))
    assert commands.Settings().scripts_dir == tmp_path
    monkeypatch.delenv("SDRBOX_SCRIPTS_DIR")
    monkeypatch.setattr(commands, "__file__", str(tmp_path / "a" / "b" / "c" / "commands.py"))
    assert commands.default_scripts_dir() == commands.INSTALLED_SCRIPTS


def ppm_station(**kw):
    data = {
        "devices": {"d": {"match": {"driver": "rtlsdr"}, "ppm": 1.5}},
        "stations": {"s": {"device": "d", **kw}},
    }
    conf = cfg.parse(data)
    return conf.stations["s"], conf.devices["d"]


@pytest.mark.parametrize(
    "decoder,flag",
    [("readsb", "--ppm"), ("dump1090", "--ppm"), ("rtl_433", "-p")],
)
def test_device_ppm_reaches_decoders(decoder, flag):
    st, spec = ppm_station(run="decoder", decoder=decoder, freq="433.92M")
    argv = commands.build(st, RTL, spec, S)
    assert argv[argv.index(flag) + 1] == "1.5"


def test_device_ppm_reaches_rtl_fm_pipes():
    st, spec = ppm_station(run="decoder", decoder="direwolf", freq="144.8M")
    assert "-p 1.5 " in commands.build(st, RTL, spec, S)[2]


def test_device_ppm_reaches_sdrdsp_and_openwebrx():
    from sdrbox import openwebrx

    st, spec = ppm_station(run="sdrdsp", command="rx", freq="145.5M", mode="nbfm")
    argv = commands.build(st, RTL, spec, S)
    assert argv[argv.index("--ppm") + 1] == "1.5"
    st, spec = ppm_station(run="openwebrx", profiles=["2m"])
    entry, _ = openwebrx.render_device(st, spec, RTL, openwebrx.parse_section(None))
    assert entry["ppm"] == 2
