import itertools
import math
import os
import shlex
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from sdrbox.inventory import Device

from sdrbox import commands
from sdrbox import config as cfg

RTL = Device("rtlsdr", "00000001")
AIR = Device("airspy", "a7")
linux_only = pytest.mark.skipif(os.name == "nt", reason="runs the station's bash script")
ROOT = Path(__file__).resolve().parents[2]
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


@pytest.mark.usefixtures("as_linux")
def test_an_aircraft_station_may_use_the_boxs_own_decoder():
    st, spec = station(run="decoder", decoder="readsb", freq="1090M", own_decoder=True)
    argv = commands.build(st, RTL, spec, S)
    assert argv[argv.index("-m") + 1 : argv.index("-m") + 3] == ["sdrdsp", "adsb"]
    assert Path(argv[argv.index("--json-dir") + 1]) == Path("/srv/sdr/decoded/s")
    st, spec = station(run="decoder", decoder="readsb", freq="1090M", own_decoder=False)
    assert commands.build(st, RTL, spec, S)[0] == "readsb"
    st, spec = station(run="decoder", decoder="readsb", freq="1090M", own_decoder="yes please")
    with pytest.raises(commands.CommandError, match="true or false"):
        commands.build(st, RTL, spec, S)


@pytest.mark.usefixtures("as_linux")
def test_readsb_needs_a_supported_radio():
    st, spec = station(run="decoder", decoder="readsb", freq="1090M")
    with pytest.raises(commands.CommandError, match="an Airspy, a HackRF or a bladeRF"):
        commands.build(st, Device("limesdr", "f00d"), spec, S)


def test_readsb_on_a_bladerf_runs_the_adsb_fpga_into_readsb():
    blade = Device("bladerf", "f12ce1037830a1b27f3ceeba1f521413")
    st, spec = station(run="decoder", decoder="readsb", freq="1090M")
    here = commands.Settings(data_dir=Path("/srv/sdr"), location=(46.2, 6.1))
    argv = commands.build(st, blade, spec, here)
    assert argv[:2] == ["bash", "-c"]
    script = argv[2]
    assert "cd /var/lib/sdrbox/bladerf-adsb || exit 1;" in script
    assert "sdrbox firmware fetch bladerf-adsb --dest /var/lib/sdrbox/bladerf-adsb" in script
    assert "readsb --net-only --lat 46.20000 --lon 6.10000" in script
    assert "--net-ri-port 30001 --net-bo-port 30005" in script
    assert "bladeRF_adsb max 10 6 &" in script
    assert "wait -n; exit 1" in script
    st, spec = station(
        run="decoder", decoder="readsb", freq="1090M", lna="mid", vga1=20, vga2=3, fpga_dir="/x y"
    )
    script = commands.build(st, blade, spec, S)[2]
    assert "bladeRF_adsb mid 20 3 &" in script and "cd '/x y'" in script
    st, spec = station(run="decoder", decoder="readsb", freq="1090M", lna="unified")
    assert "bladeRF_adsb unified &" in commands.build(st, blade, spec, S)[2]
    for bad, match in (
        ({"gain": 30}, "not gain"),
        ({"lna": "loud"}, "min, mid, max or unified"),
        ({"vga1": 2}, "vga1 is 5 to 30"),
    ):
        st, spec = station(run="decoder", decoder="readsb", freq="1090M", **bad)
        with pytest.raises(commands.CommandError, match=match):
            commands.build(st, blade, spec, S)


def run_bladerf_adsb(tmp_path, version, **station_kw):
    """Run the real start script with stand-ins for the programs; returns (code, stderr, calls)."""
    bin_dir, fpga = tmp_path / "bin", tmp_path / "fpga"
    bin_dir.mkdir()
    fpga.mkdir()
    (fpga / "adsbx115.rbf").touch()
    log = tmp_path / "calls"
    stubs = {
        "bladeRF-cli": f"""case "$*" in
            *version*) printf '%s\\n' {shlex.quote(version)} ;;
            *) echo "bladeRF-cli $*" >> {log}; printf IQIQ >&3 ;; esac""",
        "readsb": f"""echo "readsb $*" >> {log}
            case "$*" in *--ifile=-*) echo "samples $(cat)" >> {log} ;; *) sleep 2 ;; esac""",
        "bladeRF_adsb": f'echo "bladeRF_adsb $*" >> {log}',
    }
    for name, body in stubs.items():
        (bin_dir / name).write_text(f"#!/bin/bash\n{body}\n")
        (bin_dir / name).chmod(0o755)
    st, spec = station(
        run="decoder", decoder="readsb", freq="1090M", fpga_dir=str(fpga), **station_kw
    )
    spec = replace(spec, options={"xb200": "auto"})
    argv = commands.build(st, Device("bladerf", "e479"), spec, S)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=20)
    return done.returncode, done.stderr, log.read_text() if log.exists() else ""


@linux_only
@pytest.mark.parametrize("fx3", ["2.5.0", "2.6.0-git-09c82087", "v2.10.1", "3.0.0"])
def test_bladerf_adsb_is_decoded_from_samples_on_new_fx3_firmware(tmp_path, fx3):
    """Firmware from 2.5.0 on refuses Nuand's 2021 ADS-B FPGA image (#262)."""
    _, _, calls = run_bladerf_adsb(tmp_path, f"  Firmware version:           {fx3}")
    assert "bladeRF_adsb" not in calls
    assert "samples IQIQ" in calls
    assert "--device-type ifile --ifile=- --iformat=SC16Q11" in calls and "30005" in calls
    cli = next(ln for ln in calls.splitlines() if ln.startswith("bladeRF-cli"))
    assert "-d *:serial=e479 " in cli and " rx " in cli and " tx" not in cli
    assert cli.index("xb 200 enable") < cli.index("set frequency rx 1090000000")
    # The offset changes with the gain, so it is measured after the gain is set.
    assert "set lnagain 6; set rxvga1 10; set rxvga2 6; cal dc rx; rx config" in cli
    assert "rxtx" not in cli and "cal lms" not in cli  # those switch the transmitter on


OLD_FX3 = "  Firmware version:  2.4.0-git-a3d5c55f"
ONLY_A_WARNING = (
    "[WARNING] FPGA v0.5.0 was detected. Firmware v2.4.0 requires FPGA v0.6.0 or later."
)


@linux_only
@pytest.mark.parametrize("version", [OLD_FX3, f"{ONLY_A_WARNING}\n{OLD_FX3}", "not found"])
def test_bladerf_adsb_keeps_the_fpga_decoder_on_older_firmware(tmp_path, version):
    code, _, calls = run_bladerf_adsb(tmp_path, version)
    assert code == 1  # bladeRF_adsb ended: the supervisor starts it again
    assert "bladeRF_adsb max 10 6" in calls and "ifile" not in calls


@linux_only
def test_bladerf_micro_adsb_needs_no_offset_calibration(tmp_path):
    _, _, calls = run_bladerf_adsb(tmp_path, "  Firmware version:  2.6.0", lna="unified")
    assert "set gain rx 35; rx config" in calls and "cal dc" not in calls


@linux_only
def test_bladerf_adsb_says_what_to_do_when_an_old_image_is_loaded(tmp_path):
    refused = "[ERROR] FPGA v0.11.1 was detected. Firmware v2.6.0 requires FPGA v0.16.0 or later."
    code, err, calls = run_bladerf_adsb(tmp_path, refused)
    assert code == 1 and calls == ""
    assert "Unplug and replug" in err and "v0.16.0" in err


@pytest.mark.usefixtures("as_linux")
def test_readsb_on_a_hackrf_uses_its_own_driver():
    hackrf = Device("hackrf", "0000000000000000457863c8")
    st, spec = station(run="decoder", decoder="readsb", freq="1090M")
    argv = commands.build(st, hackrf, spec, S)
    assert argv[:5] == ["readsb", "--device-type", "hackrf", "--device", hackrf.serial]
    assert argv[argv.index("--gain") + 1] == "32"
    assert argv[argv.index("--hackrf-vgagain") + 1] == "48"
    assert "--hackrf-enable-ampgain" not in argv and "--enable-biastee" not in argv
    assert "--ppm" not in argv  # readsb applies ppm to RTL sticks only
    assert "--sdr-buffer-size=256" in argv  # libhackrf's block; else half is dropped
    assert argv[argv.index("--net-bo-port") + 1] == "30005"
    st, spec = station(
        run="decoder", decoder="readsb", freq="1090M", gain=27, vga_gain=31, amp=True, bias_tee=True
    )
    argv = commands.build(st, hackrf, spec, S)
    assert argv[argv.index("--gain") + 1] == "24"  # LNA steps of 8 dB
    assert argv[argv.index("--hackrf-vgagain") + 1] == "30"  # 2 dB steps
    assert "--hackrf-enable-ampgain" in argv and "--enable-biastee" in argv
    st, spec = station(run="decoder", decoder="readsb", freq="1090M", gain=45)
    with pytest.raises(commands.CommandError, match="0 to 40 dB"):
        commands.build(st, hackrf, spec, S)


def test_readsb_on_an_airspy_runs_airspy_adsb_into_readsb():
    st, spec = station(run="decoder", decoder="readsb", freq="1090M", gain=17, bias_tee=True)
    here = commands.Settings(data_dir=Path("/srv/sdr"), location=(46.2, 6.1))
    argv = commands.build(st, Device("airspy", "a74068c82f531693"), spec, here)
    assert argv[:2] == ["bash", "-c"]
    script = argv[2]
    assert "airspy_adsb -v" in script and "-s 0xa74068c82f531693" in script
    assert "-g 17" in script and " -b " in script and "-m 12" in script
    assert "-c 127.0.0.1:30104:beast" in script
    assert "readsb --net-only --lat 46.20000 --lon 6.10000" in script
    assert "--net-bi-port 30104 --net-bo-port 30005" in script
    assert "--write-json /srv/sdr/decoded/s" in script
    assert script.endswith("wait -n; exit 1")
    # Defaults: automatic gain, no bias tee.
    st, spec = station(run="decoder", decoder="readsb", freq="1090M")
    script = commands.build(st, AIR, spec, S)[2]
    assert "-g auto" in script and " -b " not in script and "-s 0xa7" in script


@pytest.mark.usefixtures("as_linux")
def test_readsb_airspy_gain_is_a_step():
    st, spec = station(run="decoder", decoder="readsb", freq="1090M", gain=38.6)
    with pytest.raises(commands.CommandError, match="0 to 21"):
        commands.build(st, AIR, spec, S)


@pytest.mark.usefixtures("as_linux")
def test_dump1090_still_needs_rtl():
    st, spec = station(run="decoder", decoder="dump1090", freq="1090M")
    with pytest.raises(commands.CommandError, match="use decoder: readsb"):
        commands.build(st, AIR, spec, S)


def test_rtl_433_rtl_and_soapy():
    st, spec = station(run="decoder", decoder="rtl_433", freq="433.92M")
    assert commands.build(st, RTL, spec, S)[:5] == ["rtl_433", "-d", ":00000001", "-f", "433920000"]
    st, spec = station(run="decoder", decoder="rtl_433", freq="433.92M", rate="2.5M")
    assert commands.build(st, AIR, spec, S)[2] == "driver=airspy,serial=a7"


def test_direwolf_pipe():
    st, spec = station(run="decoder", decoder="direwolf", freq="144.8M")
    argv = commands.build(st, RTL, spec, S)
    assert argv[:2] == ["sh", "-c"]
    assert (
        argv[2]
        == "rtl_fm -d 00000001 -f 144800000 -s 22050 - | direwolf -c /opt/box/scripts/direwolf-rx.conf -r 22050 -t 0 -"
    )


def test_direwolf_on_windows_starts_beside_its_config_file(monkeypatch):
    """It reads 99 letters of a path there: a longer one was cut short."""
    monkeypatch.setattr(commands.oscompat, "WINDOWS", True)
    deep = commands.Settings(scripts_dir=Path("/" + "/".join(["long folder"] * 12)))
    line = commands.direwolf_cmd(deep, 48000)
    before, run = line.split(" && exec ")
    assert before == f"(cd '{deep.scripts_dir}'"
    # and winpipe has it write each packet at once, not 4 KB at a time
    helper = ["env", f"PYTHONPATH={deep.sdrdsp_dir}", deep.sdrdsp_python, "-m", "sdrdsp.winpipe"]
    assert (
        run == f"{shlex.join([*helper, '--lines'])} direwolf -c direwolf-rx.conf -r 48000 -t 0 -)"
    )
    st, spec = station(run="decoder", decoder="direwolf", freq="144.8M")
    assert commands.build(st, RTL, spec, deep)[-1].endswith("-r 22050 -t 0 -)")


def test_direwolf_opens_the_ports_a_station_asks_for(monkeypatch, tmp_path):
    st, spec = station(
        run="decoder", decoder="direwolf", freq="144.8M", kiss_port=8001, agw_port="8000"
    )
    here = replace(S, data_dir=tmp_path / "it's data", scripts_dir=ROOT / "scripts")
    folder = commands.live_json_dir(here, st.name)
    for windows in (False, True):
        monkeypatch.setattr(commands.oscompat, "WINDOWS", windows)
        line = commands.build(st, RTL, spec, here)[-1]
        assert f"cd {shlex.quote(str(folder))} && " in line
        assert line.endswith("direwolf -c direwolf.conf -r 22050 -t 0 -)")
    monkeypatch.undo()
    # The replay of a recording must not take the ports of the running station.
    assert "PORT" not in commands.direwolf_cmd(here, 48000)
    if shutil.which("sh") is None:
        return
    # And what Dire Wolf then reads: `cat` stands in for it.
    line = commands.direwolf_cmd(here, 48000, folder, commands.direwolf_ports(st))
    line = line.rsplit("exec ", 1)[0] + "cat direwolf.conf)"
    out = subprocess.run(["sh", "-c", line], capture_output=True, text=True, check=True).stdout
    shipped = (ROOT / "scripts" / "direwolf-rx.conf").read_text()
    assert out == shipped + "KISSPORT 8001\nAGWPORT 8000\n"


@pytest.mark.parametrize(
    ("options", "problem"),
    [
        ({"kiss_port": 80}, "kiss_port is a port from 1024 to 65535"),
        ({"agw_port": 70000}, "agw_port is a port from 1024 to 65535"),
        ({"kiss_port": True}, "kiss_port is a port"),
        ({"kiss_port": "8001; reboot"}, "kiss_port is a port"),
        ({"kiss_port": 8001, "agw_port": 8001}, "need two ports"),
    ],
)
def test_direwolf_refuses_other_ports(options, problem):
    st, spec = station(run="decoder", decoder="direwolf", freq="144.8M", **options)
    with pytest.raises(commands.CommandError, match=problem):
        commands.build(st, RTL, spec, S)


def test_direwolf_ports_can_be_zero():
    st, _spec = station(run="decoder", decoder="direwolf", freq="144.8M", kiss_port=0, agw_port=0)
    assert commands.direwolf_ports(st) == {}


def test_two_direwolfs_need_their_own_ports():
    def aprs(name, device, **ports):
        return cfg.Station(name, device, "decoder", decoder="direwolf", extra=ports)

    here = aprs("here", "a", kiss_port=8001)
    fine = [
        here,
        aprs("same-radio", "a", kiss_port=8001),
        aprs("closed", "b"),
        aprs("own", "b", kiss_port=8002, agw_port=8000),
        aprs("wrong", "b", kiss_port="x"),
        cfg.Station("ships", "b", "decoder", decoder="ais-catcher", extra={"kiss_port": 8001}),
    ]
    commands.check_ports(here, fine)
    with pytest.raises(commands.CommandError, match="port 8001 belongs to station 'there'"):
        commands.check_ports(here, [*fine, aprs("there", "b", agw_port=8001)])
    commands.check_ports(aprs("closed", "b"), [here])


def ships(name, device, **extra):
    return cfg.Station(name, device, "decoder", decoder="ais-catcher", extra=extra)


def test_two_ship_maps_need_their_own_ports():
    here = ships("here", "a", map_port=8101)
    fine = [
        here,
        ships("same-radio", "a", map_port=8101),
        ships("no-map", "b", map_port=0),
        ships("usual", "b"),
        ships("wrong", "b", map_port="x"),
    ]
    commands.check_ports(here, fine)
    with pytest.raises(commands.CommandError, match=r"port 8101 .*'there'.*map_port"):
        commands.check_ports(here, [*fine, ships("there", "b", map_port=8101)])


def test_a_second_ship_station_leaves_the_map_to_the_first():
    """AIS-catcher stops at the start when another one has its port."""
    first, second = ships("one", "a"), ships("two", "b")
    assert commands.share_ship_map(second, []) is second
    assert commands.share_ship_map(second, [second]) is second
    assert commands.share_ship_map(second, [first]).extra == {"map_port": 0}
    own = ships("own", "b", map_port=8101)
    assert commands.share_ship_map(own, [first]) is own
    aprs = cfg.Station("aprs", "b", "decoder", decoder="direwolf")
    assert commands.share_ship_map(aprs, [first]) is aprs


@pytest.mark.usefixtures("as_linux")
def test_airspy_adsb_packs_when_the_radio_does():
    dev = Device("airspy", "a74068c82f531693")
    for packed in (False, True):
        st, spec = station(run="decoder", decoder="readsb", freq="1090M")
        spec.options.update({"bitpack": "true"} if packed else {})
        argv = " ".join(commands.build(st, dev, spec, S))
        assert (" -p -c " in argv) is packed


def test_direwolf_opens_no_network_ports():
    """Its defaults are 8000 and 8001, for everyone who reaches the computer."""
    conf = (ROOT / "scripts" / "direwolf-rx.conf").read_text()
    assert {"AGWPORT 0", "KISSPORT 0"} <= set(conf.splitlines())


@pytest.mark.parametrize("deviation", [2000, 2500, 3000, 3500, 5000])
def test_normal_aprs_packets_are_not_too_loud_for_direwolf(deviation):
    # sdrdsp's audio is 1.0 at 2.5 kHz deviation, less the 75 us de-emphasis at
    # 1200 Hz, and Dire Wolf calls full scale 200 and complains above 110.
    tone = 1 / math.hypot(1, 2 * math.pi * 1200 * 75e-6)
    level = 200 * min(1, deviation / 2500 * tone * float(commands.DIREWOLF_VOLUME[1]))
    assert 25 <= level < 110


HACKRF = Device("hackrf", "0000000000000000457863c82b3b4c1f")
BLADE = Device("bladerf", "f12ce1037830a1b27f3ceeba1f521413")


def test_direwolf_on_an_airspy_goes_through_sdrdsp():
    st, spec = station(run="decoder", decoder="direwolf", freq="144.8M", gain=15)
    argv = commands.build(st, AIR, spec, S)
    assert argv[:2] == ["sh", "-c"]
    script = argv[2]
    assert "rtl_fm" not in script
    assert "import gnuradio" in script and "needs sdrdsp with GNU Radio" in script
    assert (
        " -m sdrdsp rx airspy:serial=a7 144800000 nbfm --volume 0.25 --out fd:3:48000 --gain 15 "
        in script
    )
    # Airspy samples a real IF: no DC spike, so no centre offset.
    assert "--center" not in script
    assert script.endswith(
        "3>&1 1>&2 | dd bs=4096 iflag=fullblock status=none | "
        "direwolf -c /opt/box/scripts/direwolf-rx.conf -r 48000 -t 0 -"
    )


def test_multimon_on_hackrf_and_bladerf_tunes_off_the_dc_spike():
    st, spec = station(run="decoder", decoder="multimon", freq="439.9875M", modes=["POCSAG1200"])
    for dev in (HACKRF, BLADE):
        script = commands.build(st, dev, spec, S)[2]
        assert f"sdrdsp rx {dev.driver}:serial={dev.serial} 439987500 nbfm" in script
        assert "--out fd:3:22050 --center 440237500 --rate 2000000" in script
        assert script.endswith("multimon-ng -t raw -a POCSAG1200 -")


def test_fm_decoders_on_sdrdsp_honour_rate_center_offset_and_ppm():
    data = {
        "devices": {"d": {"match": {"driver": "x"}, "ppm": 1.5}},
        "stations": {
            "s": {
                "device": "d",
                "run": "decoder",
                "decoder": "direwolf",
                "freq": "10.1476M",
                "rate": "10M",
                "offset": "120M",
                "center": "10.2M",
            }
        },
    }
    conf = cfg.parse(data)
    script = commands.build(conf.stations["s"], AIR, conf.devices["d"], S)[2]
    assert "--center 10200000 --rate 10000000 --upconverter 120000000 --ppm 1.5" in script
    # An RTL-SDR behind an upconverter also needs sdrdsp: rtl_fm has no offset.
    script = commands.build(conf.stations["s"], RTL, conf.devices["d"], S)[2]
    assert "rtl_fm" not in script and "rtlsdr:serial=00000001" in script


def test_fm_decoders_refuse_audio_rate_and_unknown_radios():
    st, spec = station(run="decoder", decoder="direwolf", freq="144.8M", rate=22050)
    with pytest.raises(commands.CommandError, match="radio's sample rate"):
        commands.build(st, AIR, spec, S)
    st, spec = station(run="decoder", decoder="multimon", freq="439.9875M")
    with pytest.raises(commands.CommandError, match="an Airspy, a HackRF or a bladeRF"):
        commands.build(st, Device("limesdr", "1"), spec, S)


@pytest.mark.parametrize("dev", [AIR, HACKRF, BLADE], ids=lambda d: d.driver)
@pytest.mark.parametrize(
    ("decoder", "freq", "by_name"),
    [
        ("rtl_433", "433.92M", "rtl_433 -r cs16:@samples@ "),
        ("ais-catcher", "162M", "AIS-catcher -r CS16 @samples@ "),
    ],
)
def test_windows_decoders_get_their_samples_by_name(monkeypatch, dev, decoder, freq, by_name):
    """Their Windows builds read standard input as text: a byte 0x1A ends it."""
    monkeypatch.setattr(commands.oscompat, "WINDOWS", True)
    monkeypatch.setattr(commands.oscompat, "shell_argv", lambda line: ["sh", "-c", line])
    st, spec = station(run="decoder", decoder=decoder, freq=freq)
    if decoder == "ais-catcher" and dev is not BLADE:
        st = replace(st, offset=1000)  # these two radios it opens itself otherwise
    line = commands.build(st, dev, spec, S)[2]
    before, after = line.rsplit(" | ", 1)
    assert after.startswith(shlex.join(["env", f"PYTHONPATH={S.sdrdsp_dir}"]) + " ")
    assert f" -m sdrdsp.winpipe {by_name}" in after
    assert "--out fd:" in before and "@samples@" not in before


@pytest.mark.parametrize("dev", [RTL, AIR, HACKRF, BLADE], ids=lambda d: d.driver)
@pytest.mark.parametrize("decoder", ["readsb", "dump1090"])
def test_windows_aircraft_are_decoded_by_sdrdsp(monkeypatch, dev, decoder):
    monkeypatch.setattr(commands.oscompat, "WINDOWS", True)
    here = replace(S, location=(46.2, 6.1))
    st, spec = station(run="decoder", decoder=decoder, freq="1090M", gain=20)
    argv = commands.build(st, dev, spec, here)
    assert argv[argv.index("sdrdsp") + 1 :][:4] == [
        *("adsb", f"{dev.driver}:serial={dev.serial}", "--freq", "1090000000")
    ]
    assert Path(argv[argv.index("--json-dir") + 1]) == S.data_dir / "decoded" / "s"
    assert argv[-4:] == ["--lat", "46.20000", "--lon", "6.10000"]
    assert argv[argv.index("--gain") + 1] == "20" and "--rate" not in argv


def test_windows_aircraft_need_a_radio_and_rate_that_fit(monkeypatch):
    monkeypatch.setattr(commands.oscompat, "WINDOWS", True)
    st, spec = station(run="decoder", decoder="readsb", freq="1090M")
    with pytest.raises(commands.CommandError, match="no source for limesdr"):
        commands.build(st, Device("limesdr", "f00d"), spec, S)
    with pytest.raises(commands.CommandError, match=r"2\.4M to 12M, not 2000000"):
        commands.build(replace(st, rate=2_000_000), RTL, spec, S)


@pytest.mark.usefixtures("as_linux")
def test_linux_decoders_read_samples_from_standard_input():
    st, spec = station(run="decoder", decoder="rtl_433", freq="433.92M")
    assert " | rtl_433 -r cs16:- " in commands.build(st, BLADE, spec, S)[2]
    st, spec = station(run="decoder", decoder="ais-catcher", freq="162M")
    assert " | AIS-catcher -r CS16 . " in commands.build(st, BLADE, spec, S)[2]


@pytest.mark.usefixtures("as_linux")
@pytest.mark.parametrize("dev", [AIR, HACKRF], ids=lambda d: d.driver)
def test_rtl_433_hears_a_slice_of_a_wide_radio(dev):
    """rtl_433 measures the level of all it is given: in 2 to 2.5 MHz that is ten
    times the noise of the 250 kHz an RTL-SDR gives it, and weak sensors vanish."""
    st, spec = station(run="decoder", decoder="rtl_433", freq="433.92M", gain=15)
    script = commands.build(st, dev, spec, S)[2]
    radio, decoder = script.split(" | rtl_433 ")
    assert f"sdrdsp iq {dev.driver}:serial={dev.serial}" in radio and " 433920000 " in radio
    assert "--channel 250000" in radio and "--gain 15" in radio
    assert decoder.startswith("-r cs16:- -f 433920000 -s 250000 -Y autolevel ")
    if dev is AIR:  # no spike at its centre, and sdrdsp picks the lowest rate it has
        assert "--center" not in radio and "--rate" not in radio
    else:
        assert "--center 434170000" in radio and "--rate 2000000" in radio


@linux_only
@pytest.mark.parametrize(("dev", "rate"), [(AIR, "2500000"), (HACKRF, "2000000")])
def test_rtl_433_opens_a_wide_radio_itself_without_gnu_radio(tmp_path, dev, rate):
    """A small edge node has no GNU Radio (config/packages/edge.list)."""
    decoder = tmp_path / "rtl_433"
    decoder.write_text('#!/bin/sh\necho "$@"\n')
    decoder.chmod(0o755)
    st, spec = station(run="decoder", decoder="rtl_433", freq="433.92M", args=["-R", "19"])
    argv = commands.build(st, dev, spec, replace(S, sdrdsp_python="/bin/false"))
    path = f"{tmp_path}:{os.environ['PATH']}"
    p = subprocess.run(argv, env={"PATH": path}, capture_output=True, text=True, timeout=30)
    assert p.returncode == 0
    ran = p.stdout.split()
    assert ran[:2] == ["-d", dev.soapy_args()] and ran[ran.index("-s") + 1] == rate
    assert ran[-2:] == ["-R", "19"]
    assert "GNU Radio" in p.stderr and "weak" in p.stderr


def test_rtl_433_opens_a_wide_radio_itself_for_a_rate():
    """`rate:` keeps the whole band, for sensors spread over more than 250 kHz."""
    st, spec = station(run="decoder", decoder="rtl_433", freq="433.92M", rate="2.5M")
    for dev in (AIR, HACKRF):
        argv = commands.build(st, dev, spec, S)
        assert argv[0] == "rtl_433" and argv[argv.index("-s") + 1] == "2500000"
    st, spec = station(run="decoder", decoder="rtl_433", freq="433.92M")
    assert "-s" not in commands.build(st, RTL, spec, S)
    st, spec = station(run="decoder", decoder="rtl_433", freq="433.92M", rate="1M")
    with pytest.raises(commands.CommandError, match=r"2\.5M or 3M"):
        commands.build(st, AIR, spec, S)
    st, spec = station(run="decoder", decoder="rtl_433", freq="868.3M", rate="10M")
    argv = commands.build(st, AIR, spec, S)
    assert argv[argv.index("-s") + 1] == "10000000"


def _rtl_433_gain(dev, **kw):
    st, spec = station(run="decoder", decoder="rtl_433", freq="433.92M", rate="2.5M", **kw)
    argv = commands.build(st, dev, spec, S)
    return argv[argv.index("-g") + 1] if "-g" in argv else None


def test_rtl_433_names_the_gain_stages_of_a_wide_radio():
    """rtl_433 hands a plain number to SoapySDR's overall gain, which fills an
    Airspy's LNA first and leaves its VGA at 0, and drops a HackRF's tuned VGA."""
    assert _rtl_433_gain(AIR, gain=15) == "LNA=9,MIX=6,VGA=11"
    assert _rtl_433_gain(AIR, gain=21) == "LNA=14,MIX=12,VGA=13"
    # What the gain tuner sets for its other table (sensitivity).
    assert _rtl_433_gain(AIR, gain=15, airspy_preset="sensitivity") == "LNA=14,MIX=10,VGA=7"
    # Its AGC does not cover the VGA either: without a gain, sdrdsp's step.
    assert _rtl_433_gain(AIR) == "LNA=9,MIX=6,VGA=11"
    assert _rtl_433_gain(HACKRF, gain=32, vga_gain=24) == "AMP=0,LNA=32,VGA=24"
    assert _rtl_433_gain(HACKRF, gain=16, vga_gain=30, amp=True) == "AMP=14,LNA=16,VGA=30"
    assert _rtl_433_gain(HACKRF) == "AMP=0,LNA=40,VGA=28"
    assert _rtl_433_gain(RTL, gain=33.8) == "33.8"
    assert _rtl_433_gain(AIR, gain=45) == "45"  # an overall gain, as in sdrdsp


@pytest.mark.usefixtures("as_linux")
@pytest.mark.parametrize("dev", [RTL, AIR, HACKRF, BLADE], ids=lambda d: d.driver)
def test_rtl_433_follows_the_noise_level(dev):
    """Its fixed level ignores sensors below 6 % of full scale, however clean."""
    st, spec = station(
        run="decoder", decoder="rtl_433", freq="433.92M", args=["-Y", "minlevel=-30"]
    )
    argv = commands.build(st, dev, spec, S)
    line = argv if argv[0] == "rtl_433" else argv[2].split()
    assert line[line.index("autolevel") - 1] == "-Y"
    assert line.index("autolevel") < line.index("minlevel=-30")  # the station's own wins


@pytest.mark.usefixtures("as_linux")
def test_rtl_433_on_a_bladerf_stays_beside_the_dc_offset():
    st, spec = station(run="decoder", decoder="rtl_433", freq="433.92M", gain=40)
    script = commands.build(st, BLADE, spec, S)[2]
    radio, decoder = script.split(" | rtl_433 ")
    assert f"sdrdsp iq bladerf:serial={BLADE.serial}" in radio and " 433920000 " in radio
    assert "--channel 250000" in radio and "--center 434170000" in radio
    assert "--rate 2000000" in radio and "--gain 40" in radio
    assert decoder.startswith("-r cs16:- -f 433920000 -s 250000 -Y autolevel ")
    assert "-F json" in decoder and "-g" not in decoder.split()

    # A wider slice still ends before the offset, inside what the radio samples.
    st, spec = station(run="decoder", decoder="rtl_433", freq="868.3M", rate="1M")
    script = commands.build(st, BLADE, spec, S)[2]
    assert "--channel 1000000" in script and "--center 868900000" in script
    assert "--rate 3000000" in script and " -s 1000000 " in script
    st, spec = station(run="decoder", decoder="rtl_433", freq="868.3M", rate="10M")
    with pytest.raises(commands.CommandError, match="up to 2M"):
        commands.build(st, BLADE, spec, S)
    st, spec = station(run="decoder", decoder="rtl_433", freq="868.3M", args=["-R", "19"])
    argv = commands.build(st, BLADE, spec, S)
    assert argv[-1].endswith("-F json -R 19")  # flags belong to the decoder only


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


def test_a_recorder_on_windows_is_sdrdsp_record(monkeypatch):
    """record-iq.sh needs awk, df and Unix pipes, which the Windows bundle has not."""
    monkeypatch.setattr(commands.oscompat, "WINDOWS", True)
    st, spec = station(
        run="recorder", freq="100M", rate="2.4M", seconds=5, gain=30, bias_tee=True, args=["--x"]
    )
    argv = commands.build(st, RTL, spec, S)
    assert not any("record-iq.sh" in a for a in argv) and argv[0] != "sh"
    at = argv.index("sdrdsp")
    assert argv[at + 1 : at + 4] == ["record", "rtlsdr:serial=00000001", "100000000"]
    said = dict(itertools.pairwise(argv))
    assert said["--rate"] == "2400000" and said["--seconds"] == "5" and said["--gain"] == "30"
    assert said["--setting"] == "biastee=true" and said["--label"] == "s"
    assert Path(said["--out"]) == S.data_dir / "recordings" / "s"
    assert argv[-1] == "--x" and commands.restarts(st) is False
    st, spec = station(run="recorder", freq="100M")
    said = commands.build(st, RTL, spec, S)
    assert said[said.index("--rate") + 1] == "2400000" and said[said.index("--seconds") + 1] == "60"


def test_a_recorder_on_windows_leaves_room_on_the_disk(monkeypatch, tmp_path):
    here = commands.Settings(data_dir=tmp_path / "not" / "there yet")
    free = SimpleNamespace(total=500e9, free=21e9)
    monkeypatch.setattr(commands.shutil, "disk_usage", lambda p: free if p == tmp_path else 1 / 0)
    minute, _ = station(run="recorder", freq="100M", rate="2.4M", seconds=60)  # 0.6 GB
    hour, _ = station(run="recorder", freq="100M", rate="2.4M", seconds=3600)  # 34.6 GB
    monkeypatch.setattr(commands.oscompat, "WINDOWS", False)
    commands.check_room(hour, here)  # record-iq.sh looks itself
    monkeypatch.setattr(commands.oscompat, "WINDOWS", True)
    commands.check_room(hour, replace(here, demo=True))
    commands.check_room(minute, here)
    with pytest.raises(commands.CommandError, match=r"35 GB, and 21 GB are free.*20 GB"):
        commands.check_room(hour, here)
    commands.check_room(station(run="decoder", decoder="rtl_433", freq="433.92M")[0], here)


def test_free_and_openwebrx_have_no_command():
    st, spec = station(run="free")
    assert commands.build(st, RTL, spec, S) is None
    st, spec = station(run="openwebrx", profiles=["2m"])
    assert commands.build(st, RTL, spec, S) is None


def test_unknown_decoder():
    st, spec = station(run="decoder", decoder="nope", freq="1M")
    with pytest.raises(commands.CommandError, match="unknown decoder"):
        commands.build(st, RTL, spec, S)


@pytest.mark.checkout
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


@pytest.mark.usefixtures("as_linux")
def test_readsb_serves_beast_for_the_map_and_knows_where_it_is():
    st, spec = station(run="decoder", decoder="readsb", freq="1090M")
    argv = commands.build(st, RTL, spec, S)
    assert argv[argv.index("--net-bo-port") + 1] == "30005"
    assert "--lat" not in argv and "--enable-biastee" not in argv
    here = commands.Settings(data_dir=Path("/srv/sdr"), location=(45.5, 7.25))
    st, spec = station(
        run="decoder", decoder="readsb", freq="1090M", bias_tee=True, beast_port=30105
    )
    argv = commands.build(st, RTL, spec, here)
    assert argv[argv.index("--lat") + 1] == "45.50000"
    assert argv[argv.index("--lon") + 1] == "7.25000"
    assert "--enable-biastee" in argv
    assert argv[argv.index("--net-bo-port") + 1] == "30105"
    # SDR options come after --device-type, as readsb requires.
    assert argv.index("--device-type") < argv.index("--device")


def test_location_of():
    assert commands.location_of({"location": {"lat": 45.5, "lon": 7.25, "alt": 430}}) == (
        45.5,
        7.25,
    )
    assert commands.location_of({}) is None
    assert commands.location_of({"location": {"lat": "x", "lon": 1}}) is None
    assert commands.location_of({"location": {"lat": 95, "lon": 1}}) is None
    assert commands.location_of({"location": "somewhere"}) is None


def test_decoder_aliases():
    for typed, real in (("multimon-ng", "multimon"), ("AIS", "ais-catcher"), ("acars", "acarsdec")):
        st, _ = station(run="decoder", decoder=typed, freq="162M")
        assert st.decoder == real


def test_the_ship_map_is_for_this_computer_on_windows(monkeypatch):
    """Open to others, Windows Firewall asked about it at the station's start."""
    monkeypatch.setattr(commands.oscompat, "WINDOWS", True)
    st, spec = station(run="decoder", decoder="ais-catcher", freq="162M")
    argv = commands.build(st, RTL, spec, S)
    at = argv.index("-N")
    assert argv[at : at + 4] == ["-N", "8100", "IP_BIND", "127.0.0.1"]
    st, spec = station(run="decoder", decoder="ais-catcher", freq="162M", map_port=0)
    assert "IP_BIND" not in commands.build(st, RTL, spec, S)


def test_ais_catcher_drives_rtl_airspy_and_hackrf_itself(as_linux):
    st, spec = station(run="decoder", decoder="ais-catcher", freq="162M", gain=38.6)
    here = commands.Settings(location=(46.2, 6.1))
    assert commands.build(st, RTL, spec, here) == [
        "AIS-catcher", "-d", "00000001", "-gr", "TUNER", "38.6",
        "-o", "5", "-N", "8100", "-Z", "46.20000", "6.10000",
    ]  # fmt: skip
    st, spec = station(
        run="decoder", decoder="ais", freq="162M", gain=12, bias_tee=True, map_port=0
    )
    assert commands.build(st, AIR, spec, S) == [
        "AIS-catcher", "-d", "00000000000000A7", "-gm", "LINEARITY", "12", "BIASTEE", "on",
        "-o", "5",
    ]  # fmt: skip
    st, spec = station(run="decoder", decoder="ais", freq="162M", vga_gain=21, amp=True)
    argv = commands.build(st, HACKRF, spec, S)
    assert argv[:3] == ["AIS-catcher", "-d", HACKRF.serial]
    assert argv[3:11] == ["-gf", "LNA", "40", "VGA", "20", "PREAMP", "on", "-o"]
    for gain, stages in ((None, ("40", "28")), (24, ("24", "40"))):  # a station's LNA: VGA as ever
        st, spec = station(run="decoder", decoder="ais", freq="162M", gain=gain)
        argv = commands.build(st, HACKRF, spec, S)
        assert argv[3:10] == ["-gf", "LNA", stages[0], "VGA", stages[1], "PREAMP", "off"]


def test_ais_catcher_on_a_bladerf_reads_an_sdrdsp_slice():
    data = {
        "devices": {"b": {"match": {"driver": "bladerf"}, "options": {"xb200": "auto"}}},
        "stations": {
            "s": {"device": "b", "run": "decoder", "decoder": "ais-catcher", "freq": "162M"}
        },
    }
    conf = cfg.parse(data)
    script = commands.build(conf.stations["s"], BLADE, conf.devices["b"], S)[2]
    assert (
        f"sdrdsp iq bladerf:serial={BLADE.serial} 162000000 --channel 288000 --out fd:3 "
        "--center 162250000 --rate 2000000 --setting xb200=auto 3>&1 1>&2 | "
        "AIS-catcher -r CS16 . -s 288000 -o 5 -N 8100"
    ) in script
    assert "dd bs" not in script


def test_ais_wrong_frequency_and_airspy_gain():
    st, spec = station(run="decoder", decoder="ais-catcher", freq="156.8M")
    with pytest.raises(commands.CommandError, match="162M"):
        commands.build(st, RTL, spec, S)
    st, spec = station(run="decoder", decoder="ais-catcher", freq="162M", gain=30)
    with pytest.raises(commands.CommandError, match="0 to 21"):
        commands.build(st, AIR, spec, S)


def test_acarsdec_native_and_through_sdrdsp():
    st, spec = station(run="decoder", decoder="acarsdec", freq="131.725M", gain=40)
    assert commands.build(st, RTL, spec, S) == [
        "acarsdec", "--output", "json:file", "-i", "s", "-g", "40",
        "--rtlsdr", "00000001", "131.525", "131.725", "131.825",
    ]  # fmt: skip
    st, spec = station(run="decoder", decoder="acars", freq="131.725M", station_id="HB-ACARS")
    assert commands.build(st, AIR, spec, S) == [
        "acarsdec", "--output", "json:file", "-i", "HB-ACARS",
        "--airspy", "00000000000000A7", "131.525", "131.725", "131.825",
    ]  # fmt: skip
    script = commands.build(st, HACKRF, spec, S)[2]
    # 131.525-131.825 plus edges: a 576 kS/s slice (48 x 12 kS/s) centred on 131.675 MHz,
    # tuned far enough off that the DC spike stays outside it.
    assert "sdrdsp iq hackrf:serial=" in script
    assert "131675000 --channel 576000 --out fd:3 --center 132063000 --rate 2000000" in script
    assert script.endswith(
        "acarsdec --output json:file -i HB-ACARS --iqfile file=/dev/stdin,sr=576000,format=S16 "
        "-c 131.675 131.525 131.725 131.825"
    )


def test_acarsdec_channels():
    st, spec = station(
        run="decoder", decoder="acarsdec", freq="131.55M", channels=["131.55M", "130.025M"]
    )
    assert commands.build(st, RTL, spec, S)[-2:] == ["130.025", "131.550"]
    st, spec = station(run="decoder", decoder="acarsdec", freq="131M", channels=["129M", "136M"])
    with pytest.raises(commands.CommandError, match="within 2 MHz"):
        commands.build(st, RTL, spec, S)


# -- several ADS-B radios into one merged readsb (adsb.py) -----------------


def two_radio_conf():
    return cfg.parse(
        {
            "devices": {
                "rtl": {"match": {"driver": "rtlsdr", "serial": "00001090"}},
                "air": {"match": {"driver": "airspy"}},
                "hack": {"match": {"driver": "hackrf"}},
                "blade": {"match": {"driver": "bladerf"}},
            },
            "stations": {
                n: {"device": n, "run": "decoder", "decoder": "readsb", "freq": "1090M"}
                for n in ("rtl", "air", "hack", "blade")
            },
        }
    )


def merging():
    return commands.Settings(data_dir=Path("/srv/sdr"), adsb_hub=True)


@pytest.mark.usefixtures("as_linux")
def test_merging_gives_each_radio_its_own_beast_port():
    conf, s = two_radio_conf(), merging()
    from sdrbox import adsb

    adsb.assign_slots(conf, s)
    radios = {
        "rtl": RTL,
        "air": AIR,
        "hack": Device("hackrf", "0000abcd"),
        "blade": Device("bladerf", "b1"),
    }
    ports = {}
    for name, dev in radios.items():
        argv = commands.build(conf.stations[name], dev, conf.devices[name], s)
        text = " ".join(argv)
        ports[name] = text.split("--net-bo-port ")[1].split()[0]
        assert "--net-bo-port 30005" not in text
    assert ports == {"rtl": "30200", "air": "30201", "hack": "30202", "blade": "30203"}
    # The Airspy's private airspy_adsb -> readsb link moves off 30104 too.
    air = " ".join(commands.build(conf.stations["air"], AIR, conf.devices["air"], s))
    assert "127.0.0.1:30301:beast" in air and "--net-bi-port 30301" in air
    # Without merging, the old layout: the station serves the map itself.
    old = commands.Settings(data_dir=Path("/srv/sdr"))
    argv = commands.build(conf.stations["rtl"], RTL, conf.devices["rtl"], old)
    assert argv[argv.index("--net-bo-port") + 1] == "30005"


@pytest.mark.usefixtures("as_linux")
def test_merging_keeps_a_stations_own_beast_port_unless_it_is_the_maps():
    s = merging()
    st, spec = station(run="decoder", decoder="readsb", freq="1090M", beast_port=30105)
    argv = commands.build(st, RTL, spec, s)
    assert argv[argv.index("--net-bo-port") + 1] == "30105"
    st, spec = station(run="decoder", decoder="readsb", freq="1090M", beast_port=30005)
    argv = commands.build(st, RTL, spec, s)
    assert argv[argv.index("--net-bo-port") + 1] == "30200"


@pytest.mark.usefixtures("as_linux")
def test_merging_dump1090_opens_only_its_own_port():
    st, spec = station(run="decoder", decoder="dump1090", freq="1090M")
    argv = commands.build(st, RTL, spec, merging())
    for opt in ("--net-ri-port", "--net-ro-port", "--net-sbs-port", "--net-bi-port"):
        assert argv[argv.index(opt) + 1] == "0"
    assert argv[argv.index("--net-bo-port") + 1] == "30200"
    assert "--net-bo-port" not in commands.build(st, RTL, spec, S)
