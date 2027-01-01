"""Turn a station into the command line of the program that does the job.

sdrbox does no DSP: each job is an existing tool started with the right
device and frequency. Stations can add arguments with `args: [...]`.
"""

from __future__ import annotations

import os
import shlex
import shutil
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import biastee, boxconf, gainmodel, oscompat, sdrdsp_jobs
from .config import DeviceSpec, Station, decoder_name, xb200_filter
from .inventory import Device
from .paths import native
from .units import parse_hz


class CommandError(ValueError):
    pass


# What a recorder station does without `seconds:` and `rate:`.
RECORDER_SECONDS = 60
RECORDER_RATE = 2_400_000
RECORDER_RATES = {"airspyhf": 768_000, "sdrplay": 2_000_000}  # what each of the models has


# Where the .deb puts record-iq.sh and friends.
INSTALLED_SCRIPTS = Path("/usr/lib/sdr-box/scripts")


def default_scripts_dir() -> Path:
    """$SDRBOX_SCRIPTS_DIR, else the repo's scripts/ in a checkout, else the packaged copy."""
    if env := os.environ.get("SDRBOX_SCRIPTS_DIR"):
        return Path(env)
    repo = Path(__file__).resolve().parents[3] / "scripts"
    return repo if (repo / "record-iq.sh").exists() else INSTALLED_SCRIPTS


@dataclass(frozen=True)
class Settings:
    scripts_dir: Path = field(default_factory=default_scripts_dir)
    data_dir: Path = field(default_factory=lambda: boxconf.data_dir())  # SDR_DATA, else /srv/sdr
    demo: bool = False  # replace real tools with a fake that prints sample output
    # run: sdrdsp jobs: the checkout holding sdrdsp/ and a python3 with GNU Radio.
    sdrdsp_dir: Path = field(default_factory=sdrdsp_jobs.default_repo_dir)
    sdrdsp_python: str = field(default_factory=sdrdsp_jobs.default_python)
    # Antenna position (lat, lon) from the stations file's `location:`; readsb
    # uses it to place aircraft from a single position message.
    location: tuple[float, float] | None = None
    # Whose frequencies the receivers follow (regions.receiving): a code such as
    # US or ITU2, None when nobody said; and the treble of broadcast FM there.
    country: str | None = None
    deemphasis_us: int = 50
    # ADS-B merging (adsb.py): every ADS-B station feeds one merged readsb (the
    # "hub") instead of serving port 30005 itself, so several radios can run
    # ADS-B at once. adsb_slots gives each device a fixed number: its station
    # serves Beast on FEEDER_PORT + slot, the hub reads them all.
    adsb_hub: bool = False
    adsb_hub_port: int = 30005  # the merged Beast output (BEAST_PORT unless set)
    adsb_slots: dict[str, int] = field(default_factory=dict)
    gpsd: str = ""  # "host,port" while the station moves (moving.py): readsb follows it


def live_json_dir(s: Settings, station: str, env: dict | None = None) -> Path:
    """Where readsb / dump1090 rewrite aircraft.json every second.

    Under systemd (RuntimeDirectory=sdrbox-jobs) that is
    /run/sdrbox-jobs/decoded/<station>,
    in RAM: rewriting a file every second wears an SD card and keeps a disk
    awake, and the file is live state that nothing needs after a reboot.
    Without it (a source checkout, tests) the data folder, as before.
    """
    runtime = (os.environ if env is None else env).get("RUNTIME_DIRECTORY", "")
    if runtime and not s.demo:
        path = Path(runtime.split(os.pathsep, 1)[0]) / "decoded" / station
        try:
            path.mkdir(parents=True, exist_ok=True)
            return path
        except OSError:
            pass
    return s.data_dir / "decoded" / station


def location_of(sections: dict) -> tuple[float, float] | None:
    """(lat, lon) from the stations file's `location:` section, or None."""
    raw = sections.get("location")
    if not isinstance(raw, dict):
        return None
    try:
        lat, lon = float(raw["lat"]), float(raw["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 360 else None


def countrys_treble(st: Station) -> bool:
    """Whether a station takes the treble of broadcast FM from the country, when it starts."""
    fm = st.run == "sdrdsp" and st.extra.get("command") == "rx" and st.extra.get("mode") == "wbfm"
    return fm and "deemphasis" not in st.extra


def _local_only(station: Station, device: Device, tool: str) -> None:
    """Tools that open the USB device themselves cannot reach an edge node's radio."""
    if device.remote:
        raise CommandError(
            f"station {station.name!r}: {tool} needs the radio on this machine, but "
            f"{device.key} is on the edge node {device.remote}; run the station on that "
            "node, or use a SoapySDR job (rtl_433, run: sdrdsp) here"
        )


def _rtl_only(station: Station, device: Device) -> None:
    _local_only(station, device, station.decoder or station.run)
    if device.driver != "rtlsdr":
        raise CommandError(
            f"station {station.name!r}: {station.decoder} needs an RTL-SDR, "
            f"device is {device.driver}"
        )


def _gain(station: Station, flag: str) -> list[str]:
    return [flag, f"{station.gain:g}"] if station.gain is not None else []


def _ppm(spec: DeviceSpec, flag: str) -> list[str]:
    """Clock correction from the stations file (devices: <name>: ppm)."""
    return [flag, f"{spec.ppm:g}"] if spec.ppm else []


# Beast output for the map (adsb/docker-compose.yml) and feeders.
BEAST_PORT = 30005


# airspy_adsb pushes Beast frames into readsb on this local port.
AIRSPY_BEAST_IN = 30104

# With ADS-B merging on: each station's own Beast output is FEEDER_PORT +
# its device's slot (so one radio can be inspected alone), and an Airspy
# station's private airspy_adsb -> readsb link is AIRSPY_FEEDER_IN + slot.
FEEDER_PORT = 30200
AIRSPY_FEEDER_IN = 30300
MAX_SLOTS = 90


def adsb_slot(spec: DeviceSpec, s: Settings) -> int:
    """The device's fixed ADS-B slot (0..MAX_SLOTS-1), given out on first use."""
    slots = s.adsb_slots
    if spec.name not in slots:
        used = set(slots.values())
        free = next((i for i in range(MAX_SLOTS) if i not in used), None)
        if free is None:
            raise CommandError("too many radios for ADS-B merging")
        slots[spec.name] = free
    return slots[spec.name]


def beast_port(st: Station, spec: DeviceSpec, s: Settings) -> int:
    """Where the station's readsb serves Beast: the map's port in the old
    one-station layout, its own feeder port when merging (a `beast_port:` on
    the station still wins, unless it is the merged output's port)."""
    port = int(st.extra.get("beast_port", BEAST_PORT))
    if not s.adsb_hub:
        return port
    if "beast_port" in st.extra and port not in (BEAST_PORT, s.adsb_hub_port):
        return port
    return FEEDER_PORT + adsb_slot(spec, s)


def airspy_in(spec: DeviceSpec, s: Settings) -> int:
    return AIRSPY_FEEDER_IN + adsb_slot(spec, s) if s.adsb_hub else AIRSPY_BEAST_IN


# Nuand's bladeRF_adsb sends AVR ("*hex;") frames to 127.0.0.1:30001, fixed
# in its source, and loads ./adsb<size>.rbf from its working directory.
BLADERF_AVR_IN = 30001
BLADERF_ADSB_DIR = native("/var/lib/sdrbox/bladerf-adsb")
BLADERF_ADSB_FX3_END = 2005  # FX3 firmware 2.5 (major * 1000 + minor) refuses that image
BLADERF_LNA_DB = {"min": 0, "mid": 3, "max": 6}


def own_decoder(st: Station) -> bool:
    """Whether sdrdsp reads this station's aircraft."""
    wanted = st.extra.get("own_decoder", False)
    if not isinstance(wanted, bool):
        raise CommandError(f"station {st.name!r}: own_decoder is true or false, not {wanted!r}")
    return wanted or oscompat.WINDOWS


def _sdrdsp_adsb(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    """Aircraft with sdrdsp's own decoder, which reads weaker messages: on Windows, where
    readsb and dump1090-fa do not run, and with `own_decoder: true` everywhere. It keeps
    the same aircraft.json, but serves no Beast port."""
    if dev.driver == "airspyhf":
        raise CommandError(
            f"station {st.name!r}: airspyhf tunes up to 260 MHz; aircraft at 1090 MHz need "
            "another radio"
        )
    try:
        radio = sdrdsp_jobs.device_spec(st, dev, spec, s)
    except ValueError as exc:
        raise CommandError(str(exc)) from None
    if st.rate is not None and not 2_400_000 <= st.rate <= 12_000_000:
        raise CommandError(
            f"station {st.name!r}: aircraft need a sample rate of 2.4M to 12M, not {st.rate}; "
            "leave rate out for the radio's default"
        )
    argv = [
        "env",
        f"PYTHONPATH={s.sdrdsp_dir}",
        s.sdrdsp_python,
        "-m",
        "sdrdsp",
        "adsb",
        radio,
        *("--freq", str(st.freq or 1_090_000_000)),
        *sdrdsp_jobs.hardware_flags(st, spec, dev.driver),
        *("--json-dir", str(live_json_dir(s, st.name))),
    ]
    if s.location:
        argv += ["--lat", f"{s.location[0]:.5f}", "--lon", f"{s.location[1]:.5f}"]
    return sdrdsp_jobs.assert_receive_only(argv)


def readsb_place(s: Settings) -> list[str]:
    """Where the antenna is, and for a station that moves the gpsd that says it from then on."""
    where = ["--lat", f"{s.location[0]:.5f}", "--lon", f"{s.location[1]:.5f}"] if s.location else []
    return [*where, "--net-connector", f"{s.gpsd},gpsd_in,silent_fail"] if s.gpsd else where


def _readsb(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    if own_decoder(st):
        return _sdrdsp_adsb(st, dev, spec, s)
    where = readsb_place(s)
    if dev.driver == "airspy":
        return _readsb_airspy(st, dev, spec, s, where)
    if dev.driver == "hackrf":
        return _readsb_hackrf(st, dev, spec, s, where)
    if dev.driver == "bladerf":
        return _readsb_bladerf(st, dev, spec, s, where)
    if dev.driver == "sdrplay":  # readsb has no driver for it
        return _sdrdsp_adsb(st, dev, spec, s)
    if dev.driver != "rtlsdr":
        _local_only(st, dev, "readsb")
        raise CommandError(
            f"station {st.name!r}: readsb needs an RTL-SDR, an Airspy, a HackRF or a bladeRF, "
            f"device is {dev.driver}; point the station at one of those (sdrbox devices)"
        )
    _rtl_only(st, dev)
    return [
        "readsb",
        "--device-type",
        "rtlsdr",
        "--device",
        dev.serial,
        *_gain(st, "--gain"),
        *_ppm(spec, "--ppm"),
        # Powers an LNA or filtered preamp on the coax (RTL-SDR Blog V3/V4).
        *(["--enable-biastee"] if biastee.wanted(st, spec) else []),
        *where,
        "--net",
        "--net-bo-port",
        str(beast_port(st, spec, s)),
        "--write-json",
        str(live_json_dir(s, st.name)),
    ]


def _readsb_hackrf(
    st: Station, dev: Device, spec: DeviceSpec, s: Settings, where: list[str]
) -> list[str]:
    """HackRF (in HackRF mode, not PortaPack/Mayhem): readsb's own HackRF
    driver, receive only. gain: the LNA, 0-40 dB in 8 dB steps (default 32);
    vga_gain: baseband 0-62 dB in 2 dB steps (default 48); amp: true adds the
    ~11 dB RF amplifier (keep it off near an airport)."""
    _local_only(st, dev, "readsb")
    lna = 32.0 if st.gain is None else st.gain
    if not 0 <= lna <= 40:
        raise CommandError(
            f"station {st.name!r}: on a HackRF, gain is the LNA, 0 to 40 dB "
            f"(8 dB steps), not {lna:g}"
        )
    vga = int(st.extra.get("vga_gain", 48))
    if not 0 <= vga <= 62:
        raise CommandError(f"station {st.name!r}: vga_gain is 0 to 62 dB, not {vga}")
    return [
        "readsb",
        "--device-type",
        "hackrf",
        "--device",
        dev.serial,
        "--gain",
        f"{int(lna) // 8 * 8}",
        "--hackrf-vgagain",
        str(vga // 2 * 2),
        # libhackrf hands over 256 KiB at a time. readsb expects 128 and drops
        # the rest of a larger block, so half of the signal (#652).
        "--sdr-buffer-size=256",
        *(["--hackrf-enable-ampgain"] if st.extra.get("amp") else []),
        # Antenna port power (3.3 V, 50 mA) for a mast LNA.
        *(["--enable-biastee"] if biastee.wanted(st, spec) else []),
        *where,
        "--net",
        "--net-bo-port",
        str(beast_port(st, spec, s)),
        "--write-json",
        str(live_json_dir(s, st.name)),
    ]


def runs_airspy_adsb(st: Station) -> bool:
    return st.decoder in ("readsb", "dump1090") and not own_decoder(st)


def airspy_adsb_mhz(st: Station) -> int:
    """Its sample rate in millions of real samples a second."""
    return int(st.extra.get("mlat_freq", 12))


def _readsb_airspy(
    st: Station, dev: Device, spec: DeviceSpec, s: Settings, where: list[str]
) -> list[str]:
    """Airspy: airspy_adsb demodulates (12 MHz oversampling on an R2) and pushes
    Beast frames to readsb, which serves the map's Beast port and aircraft.json.
    Either one exiting stops both, so the supervisor restarts the pair."""
    _local_only(st, dev, "airspy_adsb")
    serial = dev.serial if dev.serial.lower().startswith("0x") else f"0x{dev.serial}"
    if st.gain is not None and not 0 <= st.gain <= 21:
        raise CommandError(
            f"station {st.name!r}: on an Airspy, gain is a step from 0 to 21 "
            f"(airspy_adsb), not {st.gain:g}; leave it out for automatic gain"
        )
    gain = f"{int(st.gain)}" if st.gain is not None else "auto"
    airspy = [
        "airspy_adsb",
        "-v",
        "-t",
        "90",
        "-f",
        "1",
        "-w",
        "5",
        "-P",
        "5",
        "-C",
        "60",
        "-E",
        "20",
        "-s",
        serial,
        "-g",
        gain,
        "-m",
        str(airspy_adsb_mhz(st)),
        *(["-p"] if spec.options.get("bitpack") == "true" else []),
        *(["-b"] if biastee.wanted(st, spec) else []),
        "-c",
        f"127.0.0.1:{airspy_in(spec, s)}:beast",
    ]
    readsb = [
        "readsb",
        "--net-only",
        *where,
        "--net",
        "--net-bi-port",
        str(airspy_in(spec, s)),
        "--net-bo-port",
        str(beast_port(st, spec, s)),
        "--write-json",
        str(live_json_dir(s, st.name)),
    ]
    script = (
        f"{shlex.join(readsb)} & r=$!; sleep 1; {shlex.join(airspy)} & a=$!; "
        'trap \'kill "$r" "$a" 2>/dev/null\' EXIT INT TERM; wait -n; exit 1'
    )
    return ["bash", "-c", script]


def _readsb_bladerf(
    st: Station, dev: Device, spec: DeviceSpec, s: Settings, where: list[str]
) -> list[str]:
    """bladeRF: Nuand's ADS-B FPGA decodes 1090 MHz in hardware; bladeRF_adsb
    (github.com/Nuand/bladeRF-adsb, built by scripts/06-adsb.sh) loads that
    FPGA image, reads the decoded frames and sends them to readsb's AVR input,
    which serves the map's Beast port and aircraft.json.

    That image is from 2021 and reports v0.11.1. FX3 firmware 2.5.0 and later
    refuses it, so there the hosted image stays loaded, bladeRF-cli pipes the
    samples into readsb, and readsb decodes them. The script asks the radio
    for its firmware at every start.

    bladeRF 1 (x40/x115): lna: min|mid|max (default max), vga1 5-30 (default
    10), vga2 0-30 (default 6). bladeRF 2.0 micro: lna: unified (one 35 dB
    gain, set by bladeRF_adsb). fpga_dir: where `sdrbox firmware fetch
    bladerf-adsb --dest` put the verified adsb<size>.rbf. bladeRF_adsb opens
    the first bladeRF on USB, so keep one bladeRF on a box running this."""
    _local_only(st, dev, "bladeRF_adsb")
    if biastee.wanted(st, spec):
        raise CommandError(
            f"station {st.name!r}: bladeRF_adsb loads its own FPGA image and cannot keep a "
            "bias tee on (the bladeRF x40/x115 has none); power the LNA with an external "
            "bias tee and set bias_tee: false"
        )
    if st.gain is not None:
        raise CommandError(
            f"station {st.name!r}: on a bladeRF set lna (min|mid|max) and vga1/vga2, not gain"
        )
    lna = str(st.extra.get("lna", "max"))
    if lna not in ("min", "mid", "max", "unified"):
        raise CommandError(f"station {st.name!r}: lna is min, mid, max or unified, not {lna!r}")
    adsb = ["bladeRF_adsb", lna]
    if lna != "unified":
        vga1, vga2 = int(st.extra.get("vga1", 10)), int(st.extra.get("vga2", 6))
        if not 5 <= vga1 <= 30 or not 0 <= vga2 <= 30:
            raise CommandError(
                f"station {st.name!r}: vga1 is 5 to 30 dB and vga2 0 to 30 dB "
                f"(bladeRF 1), not {vga1}/{vga2}"
            )
        adsb += [str(vga1), str(vga2)]
    fpga_dir = Path(str(st.extra.get("fpga_dir", BLADERF_ADSB_DIR)))
    serve = [
        "--net-bo-port",
        str(beast_port(st, spec, s)),
        "--write-json",
        str(live_json_dir(s, st.name)),
    ]
    readsb = ["readsb", "--net-only", *where, "--net", "--net-ri-port", str(BLADERF_AVR_IN), *serve]
    missing = (
        f"no adsb*.rbf in {fpga_dir}; run: sudo sdrbox firmware fetch bladerf-adsb "
        f"--dest {fpga_dir}"
    )
    in_fpga = (
        f"cd {shlex.quote(str(fpga_dir))} || exit 1; "
        f"ls adsb*.rbf >/dev/null 2>&1 || {{ echo {shlex.quote(missing)} >&2; exit 1; }}; "
        f"{shlex.join(readsb)} & r=$!; sleep 1; {shlex.join(adsb)} & a=$!; "
        'trap \'kill "$r" "$a" 2>/dev/null\' EXIT INT TERM; wait -n; exit 1'
    )
    radio = f"*:serial={dev.serial}"
    if lna == "unified":
        gain = "set agc rx off; set gain rx 35"
    else:
        # The bladeRF 1 adds a DC offset about ten times the noise, which hides most
        # frames. `cal dc rx` measures and removes it in about a second. It never
        # enables the transmitter; `cal lms` and `cal dc rxtx` do.
        gain = f"set lnagain {BLADERF_LNA_DB[lna]}; set rxvga1 {vga1}; set rxvga2 {vga2}; cal dc rx"
    receive = "; ".join(
        [
            # Before tuning: the board's switches may still point at the transverter.
            *(["xb 200 enable"] if xb200_filter(spec.options) != "disabled" else []),
            "set frequency rx 1090000000",
            "set samplerate rx 2400000",
            "set bandwidth rx 2500000",
            gain,
            "rx config file=/dev/fd/3 format=bin n=0",
            "rx start",
            "rx wait",
        ]
    )
    decode = ["readsb", "--device-type", "ifile", "--ifile=-", "--iformat=SC16Q11", *where, "--net"]
    in_software = (
        f"{shlex.join([*decode, *serve])} "
        f"< <(exec {shlex.join(['bladeRF-cli', '-d', radio, '-e', receive])} 3>&1 >/dev/null); "
        "exit 1"
    )
    old_image = (
        "The FPGA image in this bladeRF is too old for its FX3 firmware, which needs v0.16.0 or "
        "later. Unplug and replug the bladeRF. If that does not help, see docs/firmware.md"
    )
    script = (
        f"v=$({shlex.join(['bladeRF-cli', '-d', radio, '-e', 'version'])} 2>&1); "
        r"if [[ $v =~ Firmware\ version:[[:space:]]*v?([0-9]+)\.([0-9]+) ]]; then "
        f"if (( BASH_REMATCH[1] * 1000 + BASH_REMATCH[2] >= {BLADERF_ADSB_FX3_END} )); "
        f"then {in_software}; fi; "
        # No version line: the radio did not open. Old firmware only warns and goes on.
        f'elif [[ $v == *"requires FPGA"* ]]; then echo {shlex.quote(old_image)} >&2; exit 1; fi; '
        f"{in_fpga}"
    )
    return ["bash", "-c", script]


def _dump1090(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    if oscompat.WINDOWS:
        return _sdrdsp_adsb(st, dev, spec, s)
    if dev.driver in ("airspy", "hackrf", "bladerf") and not dev.remote:
        raise CommandError(
            f"station {st.name!r}: dump1090 needs an RTL-SDR, device is {dev.driver}; "
            "use decoder: readsb, which runs on an Airspy, a HackRF or a bladeRF too"
        )
    _rtl_only(st, dev)
    return [
        "dump1090-fa",
        "--device-index",
        dev.serial,
        *_gain(st, "--gain"),
        *_ppm(spec, "--ppm"),
        "--net",
        # Merging: only its own Beast port, so a second decoder can run too.
        *(
            [
                *("--net-ri-port", "0", "--net-ro-port", "0", "--net-sbs-port", "0"),
                *("--net-bi-port", "0", "--net-bo-port", str(beast_port(st, spec, s))),
            ]
            if s.adsb_hub
            else []
        ),
        "--quiet",
        "--write-json",
        str(live_json_dir(s, st.name)),
    ]


# rtl_433 looks for pulses above a fixed -12 dB, about 6 % of full scale, and
# misses any sensor below it. This lowers the limit to just above the noise it
# measures (its own documentation recommends it).
RTL433_LEVEL = ("-Y", "autolevel")

# rtl_433 asks for 250 kS/s, which only an RTL-SDR can do directly. The others
# give it a slice of that width. `rate:` on an Airspy or a HackRF makes rtl_433
# open the radio itself and listen to all of that band instead.
RTL433_SLICE, RTL433_SLICE_MAX = 250_000, 2_000_000
RTL433_RATES = {"airspy": (2_500_000, 3_000_000, 6_000_000, 10_000_000)}
# Without GNU Radio (a small edge node) it opens these itself, at their lowest rate.
RTL433_ALONE = {"airspy": 2_500_000, "hackrf": 2_000_000}


SLICED = ("airspyhf", "bladerf", "sdrplay")  # rtl_433 never opens these itself


def _rtl_433_sliced(st: Station, dev: Device) -> bool:
    return dev.driver in SLICED or (dev.driver in RTL433_ALONE and st.rate is None)


def _rtl_433_slice(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    """`sdrdsp iq | rtl_433`. rtl_433 looks for pulses in the level of everything
    it is given. All 2 to 2.5 MHz these radios sample hold ten times the noise of
    a 250 kHz slice, which hides sensors up to 12 dB above what the slice needs.
    A bladeRF adds a constant about ten times its noise at the tuned frequency,
    a HackRF one of 3 to 50 times, depending on the gain (issue 268): so tune
    beside the sensors, as for AIS and ACARS."""
    own = dev.driver in ("airspyhf", "sdrplay")  # `rate:` is the radio's own, as in its other jobs
    # What rtl_433 reads (only a bladeRF sets it here).
    width = RTL433_SLICE if own else st.rate or RTL433_SLICE
    if width > RTL433_SLICE_MAX:
        raise CommandError(
            f"station {st.name!r}: on a bladeRF rtl_433 reads up to "
            f"{RTL433_SLICE_MAX / 1e6:g}M, not {width}"
        )
    beside = max(DC_OFFSET_HZ, width // 2 + 100_000)
    rate = st.rate if own else None  # an Airspy: the lowest rate it has, 2.5M or 3M
    if dev.driver in FM_PIPE_RATE:
        # The slice has to end within 80 % of the sampled band: the filter's edges.
        need = max(FM_PIPE_RATE[dev.driver], int((beside + width / 2) / 0.4))
        rate = -(-need // width) * width
    extra = [str(a) for a in st.extra.get("args", [])]
    consumer = [
        *("rtl_433", "-r", f"cs16:{oscompat.SAMPLES}", "-f", str(st.freq), "-s", str(width)),
        *RTL433_LEVEL,
        *("-M", "time:iso", "-M", "level", "-F", "json"),
        *extra,
    ]
    alone = None
    if dev.driver in RTL433_ALONE and st.extra.get("source") is None:
        alone = _rtl_433(st, dev, spec, s) + extra
    return _sdrdsp_pipe(
        replace(st, rate=rate),
        dev,
        spec,
        s,
        command="iq",
        freq=st.freq or 0,
        tail=["--channel", str(width), "--out", oscompat.sample_out()],
        consumer=oscompat.sample_reader(consumer, "-", s.sdrdsp_python, s.sdrdsp_dir),
        dc_offset=beside,
        alone=alone,
    )


# An Airspy without a gain: the step sdrdsp and OpenWebRX+ start at.
RTL433_AIRSPY_STEP = 15


def _rtl_433_gain(st: Station, dev: Device) -> list[str]:
    """rtl_433 -g. It gives SoapySDR a plain number as the overall gain, which
    fills an Airspy's LNA first and leaves its VGA at 0 (its AGC never sets the
    VGA either), so weak sensors stay below the ADC's steps. A HackRF's
    vga_gain and amp would be dropped. Name each stage instead."""
    if dev.driver == "airspy":
        step = RTL433_AIRSPY_STEP if st.gain is None else st.gain
        if step > 21:  # an overall gain, as in sdrdsp
            return _gain(st, "-g")
        preset = str(st.extra.get("airspy_preset", "linearity"))
        setting: dict = {"preset": preset, "step": int(step)}
    elif dev.driver == "hackrf":
        named = {"LNA": st.gain, "VGA": st.extra.get("vga_gain")}
        setting = {k: v for k, v in named.items() if v is not None}
        if not setting:  # rtl_433 alone takes LNA 40, VGA 20
            setting = gainmodel.hackrf_stages(gainmodel.HACKRF_START)
        setting["AMP"] = 14 if st.extra.get("amp") else 0
    else:
        return _gain(st, "-g")
    try:
        stages = gainmodel.soapy_elements(dev.driver, setting)
    except gainmodel.GainError as exc:
        raise CommandError(f"station {st.name!r}: {exc}") from None
    return ["-g", gainmodel.elements_env(stages)]


def _rtl_433(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    # rtl_433 opens RTL sticks by ":serial" and anything else through SoapySDR.
    local_rtl = dev.driver == "rtlsdr" and not dev.remote
    target = f":{dev.serial}" if local_rtl else dev.soapy_args()
    # -M level adds rssi/snr/noise to each message: the gain tuner learns from the SNR.
    cmd = [
        "rtl_433",
        "-d",
        target,
        "-f",
        str(st.freq),
        *RTL433_LEVEL,
        "-M",
        "time:iso",
        "-M",
        "level",
        "-F",
        "json",
    ]
    allowed = RTL433_RATES.get(dev.driver)
    if st.rate and allowed and st.rate not in allowed:
        raise CommandError(
            f"station {st.name!r}: an {dev.driver} samples at "
            f"{' or '.join(f'{r / 1e6:g}M' for r in allowed)}, not {st.rate}"
        )
    rate = st.rate or RTL433_ALONE.get(dev.driver)
    if rate:
        cmd += ["-s", str(rate)]
    return cmd + _rtl_433_gain(st, dev) + _ppm(spec, "-p")


# Audio rate each FM decoder reads when sdrdsp demodulates (workbench replay
# uses the same): Dire Wolf takes 48 kHz as is, multimon-ng wants 22050 Hz.
SDRDSP_AUDIO_RATE = {"direwolf": 48000, "multimon": 22050}
# sdrdsp's FM audio is full scale at 2.5 kHz deviation, where Dire Wolf reads
# 150 to 200, clips the louder packets and warns before each. A quarter of it
# puts normal packets (2.5 to 3.5 kHz) at 40 to 65; Dire Wolf wants about 50.
# multimon-ng does not mind. sdrdsp/inventions/feeds.py has the same number.
DIREWOLF_VOLUME = ("--volume", "0.25")

# Zero-IF radios (RTL-SDR, HackRF, bladeRF) have a spike at the tuned
# frequency: sdrdsp tunes this far off and picks the channel out of the band.
# The Airspy samples a real IF and has no such spike, and libairspyhf takes it out.
DC_OFFSET_HZ = 250_000
CLEAN_MIDDLE = ("airspy", "airspyhf")

# One 12.5 kHz channel needs little bandwidth: run the wideband radios at a
# low rate they do well instead of sdrdsp's defaults (8 and 5 MS/s).
FM_PIPE_RATE = {"hackrf": 2_000_000, "bladerf": 2_000_000}


def _fm_pipe(st: Station, dev: Device, spec: DeviceSpec, s: Settings, consumer: str) -> list[str]:
    """FM audio into a decoder (Dire Wolf, multimon-ng).

    A local RTL-SDR uses rtl_fm, as before. Any other radio sdrdsp knows
    (Airspy, HackRF, bladeRF), and any radio on an edge node (SoapyRemote),
    goes through `sdrdsp rx ... nbfm`, which writes the same 16-bit audio.
    """
    if dev.driver == "rtlsdr" and not dev.remote and not st.offset:
        rate = st.rate or 22050
        gain = f" -g {st.gain:g}" if st.gain is not None else ""
        ppm = f" -p {spec.ppm:g}" if spec.ppm else ""
        fm = f"rtl_fm -d {shlex.quote(dev.serial)} -f {st.freq} -s {rate}{gain}{ppm} -"
        return oscompat.shell_argv(f"{fm} | {consumer.format(rate=rate)}")
    return _sdrdsp_fm_pipe(st, dev, spec, s, consumer)


def _sdrdsp_pipe(
    st: Station,
    dev: Device,
    spec: DeviceSpec,
    s: Settings,
    *,
    command: str,
    freq: int,
    tail: list[str],
    consumer: str,
    dc_offset: int = DC_OFFSET_HZ,
    dd: bool = False,
    alone: list[str] | None = None,
) -> list[str]:
    """`sdrdsp <command> <radio> <freq> ... --out fd:3 | consumer`: sdrdsp
    opens the radio (any it knows, local or on an edge node) and hands the
    decoder FM audio (rx) or a slice of raw IQ (iq) on fd 3. `alone` is what
    runs instead where GNU Radio is missing, for a decoder that can do without."""
    decoder = st.decoder or ""
    if dev.driver not in sdrdsp_jobs.DRIVERS:
        raise CommandError(
            f"station {st.name!r}: {decoder} needs an RTL-SDR, an Airspy, a HackRF or a "
            f"bladeRF, device is {dev.driver}"
        )
    # Here `rate` is the radio's sample rate (rtl_fm took it as the audio rate).
    if st.rate is not None and st.rate < 200_000:
        raise CommandError(
            f"station {st.name!r}: on {dev.driver}, rate is the radio's sample rate "
            f"(e.g. 2.5M on an Airspy), not {st.rate}; leave it out for the default"
        )
    if st.rate is None and dev.driver in FM_PIPE_RATE:
        st = replace(st, rate=FM_PIPE_RATE[dev.driver])
    center = st.extra.get("center")
    live = st.extra.get("source") is None  # `source: file:` replays a recording
    if center is None and live and dev.driver not in CLEAN_MIDDLE:
        center = freq + dc_offset
    argv = [
        "env",
        f"PYTHONPATH={s.sdrdsp_dir}",
        s.sdrdsp_python,
        "-m",
        "sdrdsp",
        command,
        sdrdsp_jobs.device_spec(st, dev, spec, s),
        str(freq),
        *tail,
        *(["--center", str(parse_hz(center))] if center is not None else []),
        *sdrdsp_jobs.hardware_flags(st, spec, dev.driver),
    ]
    sdrdsp_jobs.assert_receive_only(argv)
    py = shlex.quote(s.sdrdsp_python)
    missing = (
        f"{decoder} on {dev.driver} needs sdrdsp with GNU Radio (package sdrdsp); "
        "an edge node without it can lend the radio to the main box instead"
    )
    otherwise = "exit 1"
    if alone:
        missing = (
            f"no sdrdsp with GNU Radio: {decoder} opens the radio itself, hears weak signals less"
        )
        otherwise = f"exec {shlex.join(alone)}"
    # fd 3 carries the samples; sdrdsp's own messages on stdout go to stderr.
    # dd regroups the audio into whole blocks: multimon-ng loses sync on odd reads.
    regroup = "dd bs=4096 iflag=fullblock status=none | " if dd else ""
    script = (
        f"{py} -c 'import gnuradio' 2>/dev/null || {{ echo {shlex.quote(missing)} >&2; {otherwise}; }}; "
        f"{shlex.join(argv)}{oscompat.SAMPLE_REDIRECT} | {regroup}{consumer}"
    )
    return oscompat.shell_argv(script)


def _sdrdsp_fm_pipe(
    st: Station, dev: Device, spec: DeviceSpec, s: Settings, consumer: str
) -> list[str]:
    audio = SDRDSP_AUDIO_RATE[st.decoder or ""]
    # The live pager parser reads the channel meter on stderr. The separate
    # 16-bit audio pipe stays unchanged. A replay may run faster than real time.
    meter = st.decoder == "multimon" and st.extra.get("source") is None
    volume = DIREWOLF_VOLUME if st.decoder == "direwolf" else ()
    return _sdrdsp_pipe(
        st,
        dev,
        spec,
        s,
        command="rx",
        freq=st.freq or 0,
        tail=[
            "nbfm",
            *(["--meter"] if meter else []),
            *volume,
            "--out",
            oscompat.sample_out(audio),
        ],
        consumer=consumer.format(rate=audio),
        dd=True,
    )


# A station's options that let other APRS programs read its packets from Dire
# Wolf, and the word for each in Dire Wolf's settings.
DIREWOLF_PORTS = {"kiss_port": "KISSPORT", "agw_port": "AGWPORT"}


def direwolf_ports(st: Station) -> dict[str, int]:
    """The ports this station asks for, by Dire Wolf's word; none by default."""
    ports: dict[str, int] = {}
    if st.run != "decoder" or st.decoder != "direwolf":
        return ports
    for option, word in DIREWOLF_PORTS.items():
        port = st.extra.get(option) or 0
        if isinstance(port, str) and port.isdecimal():
            port = int(port)
        if type(port) is not int or (port and not 1024 <= port <= 65535):
            raise CommandError(
                f"station {st.name!r}: {option} is a port from 1024 to 65535, or 0 for none, "
                f"not {st.extra[option]!r}"
            )
        if port in ports.values():
            raise CommandError(f"station {st.name!r}: kiss_port and agw_port need two ports")
        if port:
            ports[word] = port
    return ports


def check_ports(st: Station, others: Iterable[Station]) -> None:
    """Refuse a port that another station has: the second Dire Wolf would run
    without it and say so only in its log, the second AIS-catcher stops."""
    mine = {*direwolf_ports(st).values(), *ais_ports(st, 0)}
    for other in others if mine else ():
        # Two stations on one radio never run together.
        if other.name == st.name or other.device == st.device:
            continue
        try:
            theirs = mine & {*direwolf_ports(other).values(), *ais_ports(other, 0)}
        except CommandError:
            continue  # its own start says what is wrong
        if theirs:
            ship_map = min(theirs) in ais_ports(st, 0)
            raise CommandError(
                f"station {st.name!r}: port {min(theirs)} belongs to station {other.name!r} "
                f"already; give each its own {'map_port' if ship_map else 'kiss_port and agw_port'}"
            )


def direwolf_cmd(
    s: Settings,
    rate: int | str = "{rate}",
    folder: Path | None = None,
    ports: Mapping[str, int] | None = None,
) -> str:
    # Dire Wolf refuses to start without a config file: ship a receive-only one.
    shipped = s.scripts_dir / "direwolf-rx.conf"
    at_once = oscompat.prompt_lines(s.sdrdsp_python, s.sdrdsp_dir)
    run = f"{at_once}direwolf -c {{conf}} -r {rate} -t 0 -"
    if ports and folder:
        # The shipped file turns both ports off, and a later line wins.
        here = shlex.quote(str(folder))
        lines = "; ".join(f"echo {word} {port}" for word, port in ports.items())
        return (
            f"(mkdir -p {here} && cd {here} && "
            f"(cat {shlex.quote(str(shipped))}; {lines}) > direwolf.conf && "
            f"exec {run.replace('{conf}', 'direwolf.conf')})"
        )
    if oscompat.WINDOWS:
        # It takes 99 letters of the file's path there, so it starts in that folder.
        beside = shlex.quote(str(s.scripts_dir))
        return f"(cd {beside} && exec {run.replace('{conf}', shipped.name)})"
    return run.replace("{conf}", shlex.quote(str(shipped)))


def _direwolf(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    ports = direwolf_ports(st)
    run = direwolf_cmd(s, folder=live_json_dir(s, st.name) if ports else None, ports=ports)
    return _fm_pipe(st, dev, spec, s, run)


def _multimon(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    modes = st.extra.get("modes", ["POCSAG512", "POCSAG1200", "POCSAG2400"])
    flags = " ".join(f"-a {shlex.quote(m)}" for m in modes)
    return _fm_pipe(st, dev, spec, s, f"multimon-ng -t raw {flags} -")


# -- AIS (ships) -------------------------------------------------------------

# AIS-catcher listens to both channels (161.975 and 162.025 MHz) around this.
AIS_CENTER = 162_000_000
# sdrdsp hands AIS-catcher this slice of IQ (one of its native rates).
AIS_SLICE = 288_000
# AIS-catcher's built-in ship map (`map_port: 0` turns it off).
AIS_MAP_PORT = 8100


def ais_ports(st: Station, default: int = AIS_MAP_PORT) -> tuple[int, ...]:
    """The port of this station's ship map, none for another kind of station.
    `default` is for one that names none; 0 leaves it out."""
    if st.run != "decoder" or st.decoder != "ais-catcher":
        return ()
    port = st.extra.get("map_port", default)
    try:
        return (int(port),) if port else ()
    except (TypeError, ValueError):
        raise CommandError(f"station {st.name!r}: map_port is a port, not {port!r}") from None


def share_ship_map(st: Station, running: Iterable[Station]) -> Station:
    """A second AIS-catcher on the usual port would stop at once: it runs without a
    ship map of its own, unless the station names a port for one."""
    if "map_port" in st.extra or not ais_ports(st):
        return st
    if any(o.name != st.name and AIS_MAP_PORT in ais_ports(o) for o in running):
        return replace(st, extra={**st.extra, "map_port": 0})
    return st


def _ais_freq(st: Station) -> None:
    if st.freq and abs(st.freq - AIS_CENTER) > 100_000:
        raise CommandError(
            f"station {st.name!r}: AIS is on 161.975 and 162.025 MHz; set freq: 162M, not {st.freq}"
        )


def _airspy_serial(st: Station, dev: Device) -> str:
    """Airspy serial as AIS-catcher lists it: 16 upper-case hex digits."""
    try:
        return f"{int(dev.serial, 16):016X}"
    except ValueError:
        raise CommandError(
            f"station {st.name!r}: Airspy serial {dev.serial!r} is not hexadecimal"
        ) from None


def _ais_catcher(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    """AIS-catcher drives a local RTL-SDR, Airspy or HackRF itself. A bladeRF
    (with the XB-200 below 300 MHz) or a radio on an edge node goes through
    `sdrdsp iq`: AIS-catcher reads a 288 kS/s slice around 162 MHz on stdin."""
    _ais_freq(st)
    out = ["-o", "5"]  # one JSON line per message
    for port in ais_ports(st):
        out += ["-N", str(port)]
        if oscompat.WINDOWS:
            # The dashboard is for this computer only there, too. Open to others,
            # Windows Firewall asks the person about it.
            out += ["IP_BIND", "127.0.0.1"]
    if s.location:
        out += ["-Z", f"{s.location[0]:.5f}", f"{s.location[1]:.5f}"]
    bias = ["BIASTEE", "on"] if biastee.wanted(st, spec) else []
    native = not dev.remote and st.extra.get("source") is None and not st.offset
    if native and dev.driver == "rtlsdr":
        gain = f"{st.gain:g}" if st.gain is not None else "auto"
        return [
            "AIS-catcher",
            "-d",
            dev.serial,
            "-gr",
            "TUNER",
            gain,
            *bias,
            *_ppm(spec, "-p"),
            *(["-s", str(st.rate)] if st.rate else []),
            *out,
        ]
    if native and dev.driver == "airspy":
        if st.gain is not None and not 0 <= st.gain <= 21:
            raise CommandError(
                f"station {st.name!r}: on an Airspy, gain is a linearity step from 0 to 21, "
                f"not {st.gain:g}"
            )
        # airspy_preset: sensitivity (set by the gain tuner) uses that table instead
        preset = "SENSITIVITY" if st.extra.get("airspy_preset") == "sensitivity" else "LINEARITY"
        gain = [preset, f"{int(st.gain)}"] if st.gain is not None else []
        return [
            "AIS-catcher",
            "-d",
            _airspy_serial(st, dev),
            *(["-gm", *gain, *bias] if gain or bias else []),
            *_ppm(spec, "-p"),
            *(["-s", str(st.rate)] if st.rate else []),
            *out,
        ]
    if native and dev.driver == "hackrf":
        start = gainmodel.hackrf_stages(gainmodel.HACKRF_START)
        lna = start["LNA"] if st.gain is None else st.gain
        # An LNA of the station's own keeps the VGA it always had.
        vga = int(st.extra.get("vga_gain", start["VGA"] if st.gain is None else 40))
        if not 0 <= lna <= 40 or not 0 <= vga <= 62:
            raise CommandError(
                f"station {st.name!r}: on a HackRF, gain is the LNA (0 to 40 dB) and "
                f"vga_gain 0 to 62 dB, not {lna:g}/{vga}"
            )
        return [
            "AIS-catcher",
            "-d",
            dev.serial,
            "-gf",
            "LNA",
            f"{int(lna) // 8 * 8}",
            "VGA",
            str(vga // 2 * 2),
            "PREAMP",
            "on" if st.extra.get("amp") else "off",
            *_ppm(spec, "-p"),
            *(["-s", str(st.rate)] if st.rate else []),
            *out,
        ]
    consumer = ["AIS-catcher", "-r", "CS16", oscompat.SAMPLES, "-s", str(AIS_SLICE), *out]
    return _sdrdsp_pipe(
        st,
        dev,
        spec,
        s,
        command="iq",
        freq=AIS_CENTER,
        tail=["--channel", str(AIS_SLICE), "--out", oscompat.sample_out()],
        consumer=oscompat.sample_reader(consumer, ".", s.sdrdsp_python, s.sdrdsp_dir),
    )


# -- ACARS (aircraft messages) ----------------------------------------------

# Europe's ACARS channels; elsewhere set `channels:` (e.g. 131.550M in the US).
ACARS_CHANNELS = (131_525_000, 131_725_000, 131_825_000)
ACARS_RATE_STEP = 12_000  # acarsdec works on multiples of 12 kS/s


def _acars_channels(st: Station) -> list[int]:
    raw = st.extra.get("channels")
    if raw is None:
        return list(ACARS_CHANNELS)
    if not isinstance(raw, list) or not raw:
        raise CommandError(f"station {st.name!r}: channels is a list of frequencies")
    try:
        chans = sorted({parse_hz(c) for c in raw})
    except ValueError as exc:
        raise CommandError(f"station {st.name!r}: channels: {exc}") from None
    if len(chans) > 8 or chans[-1] - chans[0] > 2_000_000:
        raise CommandError(f"station {st.name!r}: acarsdec takes up to 8 channels within 2 MHz")
    return chans


def _mhz(hz: int) -> str:
    return f"{hz / 1e6:.3f}"


def _acarsdec(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    """acarsdec drives a local RTL-SDR or Airspy itself; any other radio (or
    one on an edge node) goes through `sdrdsp iq`, a slice holding all the
    channels, read by acarsdec's --iqfile on stdin."""
    chans = _acars_channels(st)
    head = ["acarsdec", "--output", "json:file", "-i", str(st.extra.get("station_id", st.name))]
    bias = ["-B", "1"] if biastee.wanted(st, spec) else []
    native = not dev.remote and st.extra.get("source") is None and not st.offset
    if native and dev.driver == "rtlsdr":
        gain = ["-g", f"{st.gain:g}"] if st.gain is not None else []
        return [*head, *gain, *_ppm(spec, "-p"), *bias, "--rtlsdr", dev.serial, *map(_mhz, chans)]
    if native and dev.driver == "airspy":
        if st.gain is not None and not 0 <= st.gain <= 21:
            raise CommandError(
                f"station {st.name!r}: on an Airspy, gain is a linearity step from 0 to 21, "
                f"not {st.gain:g}"
            )
        gain = ["-g", f"{int(st.gain)}"] if st.gain is not None else []
        return [*head, *gain, *bias, "--airspy", _airspy_serial(st, dev), *map(_mhz, chans)]
    mid = (chans[0] + chans[-1]) // 2
    mid -= mid % 1000
    span = chans[-1] - chans[0] + 2 * 60_000  # channel edges and the filter
    rate = max(48, -(-span // ACARS_RATE_STEP)) * ACARS_RATE_STEP
    consumer = shlex.join(
        [
            *head,
            "--iqfile",
            f"file=/dev/stdin,sr={rate},format=S16",
            "-c",
            _mhz(mid),
            *map(_mhz, chans),
        ]
    )
    return _sdrdsp_pipe(
        st,
        dev,
        spec,
        s,
        command="iq",
        freq=mid,
        tail=["--channel", str(rate), "--out", oscompat.sample_out()],
        consumer=consumer,
        dc_offset=max(DC_OFFSET_HZ, rate // 2 + 100_000),
    )


DECODERS = {
    "readsb": _readsb,
    "dump1090": _dump1090,
    "rtl_433": _rtl_433,
    "direwolf": _direwolf,
    "multimon": _multimon,
    "ais-catcher": _ais_catcher,
    "acarsdec": _acarsdec,
}


def _records_with_sdrdsp(driver: str) -> bool:
    """Where record-iq.sh cannot run, and for a radio whose own recorder it does not know."""
    return oscompat.WINDOWS or driver in RECORDER_RATES


def _sdrdsp_recorder(st: Station, dev: Device, s: Settings, spec: DeviceSpec) -> list[str]:
    """A recorder without record-iq.sh (it needs awk, df and Unix pipes, and the radio's own
    recorder). The file is of the same kind, in recordings/<station> instead of iq/<day>."""
    seconds = int(st.extra.get("seconds", RECORDER_SECONDS))
    extra = {**st.extra, "command": "record", "seconds": seconds}
    rate = st.rate or RECORDER_RATES.get(dev.driver, RECORDER_RATE)
    job = replace(st, run="sdrdsp", rate=rate, extra=extra)
    try:
        return sdrdsp_jobs.build(job, dev, spec, s)
    except ValueError as exc:
        raise CommandError(f"station {st.name!r}: {exc}") from None


def check_room(st: Station, s: Settings, driver: str = "") -> None:
    """Refuse a recorder's start when the disk would get too full. record-iq.sh does
    this itself, so it is only for the recorder that replaces it. The demo records
    nothing."""
    if not _records_with_sdrdsp(driver) or st.run != "recorder" or s.demo:
        return
    from . import clean

    rate = st.rate or RECORDER_RATES.get(driver, RECORDER_RATE)
    need = rate * 4 * int(st.extra.get("seconds", RECORDER_SECONDS))
    disk = shutil.disk_usage(next(p for p in (s.data_dir, *s.data_dir.parents) if p.exists()))
    spare = clean.min_free_bytes(disk.total)
    if disk.free - need < spare:
        raise CommandError(
            f"station {st.name!r}: the recording needs {need / 1e9:.2g} GB, and "
            f"{disk.free / 1e9:.0f} GB are free, of which {spare / 1e9:.0f} GB stay free; "
            "record for a shorter time or at a lower rate"
        )


def recorder(st: Station, dev: Device, s: Settings, spec: DeviceSpec | None = None) -> list[str]:
    if spec is not None and _records_with_sdrdsp(dev.driver):
        return _sdrdsp_recorder(st, dev, s, spec)
    _local_only(st, dev, "record-iq.sh")
    seconds = int(st.extra.get("seconds", RECORDER_SECONDS))
    gain = f"{st.gain:g}" if st.gain is not None else ""
    # airspy_rx switches the bias tee off unless told (-b 1): the 7th argument
    # "bias" makes the script pass it on (airspy_rx -b 1, hackrf_transfer -p 1).
    bias = spec is not None and biastee.wanted(st, spec)
    return [
        str(s.scripts_dir / "record-iq.sh"),
        f"{dev.driver}:{dev.serial}",
        str(st.freq),
        str(st.rate or RECORDER_RATE),
        str(seconds),
        gain,
        st.name,
        *(["bias"] if bias else []),
    ]


_DEMO_OUTPUT = {
    "readsb": {
        "hex": "4b1805",
        "flight": "SWR123",
        "alt_baro": 37000,
        "gs": 451,
        "lat": 47.52,
        "lon": 8.61,
        "rssi": -18.4,
    },
    "dump1090": {"hex": "4b1a2e", "flight": "EZS45KP", "alt_baro": 12500, "gs": 288, "rssi": -24.0},
    "rtl_433": {
        "model": "Acurite-Tower",
        "id": 1234,
        "temperature_C": 4.5,
        "humidity": 81,
        "freq": 433.92,
        "rssi": -9.1,
        "snr": 14.2,
    },
    "direwolf": {"src": "HB9XYZ-9", "dst": "APRS", "info": "!4700.00N/00800.00E>"},
    "multimon": {"protocol": "POCSAG1200", "address": 1234567, "message": "TEST"},
    "ais-catcher": {
        "class": "AIS",
        "type": 1,
        "mmsi": 269000001,
        "lat": 46.41,
        "lon": 6.52,
        "speed": 7.5,
        "channel": "A",
        "signalpower": -31.5,
    },
    "acarsdec": {
        "station_id": "acars",
        "freq": 131.725,
        "channel": 1,
        "level": -21.4,
        "mode": "2",
        "label": "H1",
        "tail": ".HB-JXA",
        "flight": "EZS45KP",
        "text": "TEST MESSAGE",
    },
}


def restarts(st: Station) -> bool:
    """Whether the supervisor restarts the job when it exits."""
    if st.run == "sdrdsp":
        return sdrdsp_jobs.restarts(st)
    return st.run != "recorder"


def demo_command(st: Station, s: Settings) -> list[str]:
    """A stand-in job: prints one JSON line every few seconds."""
    if st.run == "sdrdsp":
        return sdrdsp_jobs.demo_command(st, s)
    sample = _DEMO_OUTPUT.get(decoder_name(st.decoder), {"note": f"{st.run} running"})
    code = (
        "import json,random,sys,time\n"
        f"m={sample!r}\n"
        "while True:\n"
        "    d=dict(m)\n"
        "    for k,v in d.items():\n"
        "        if k in ('lat','lon'): d[k]=round(v+random.uniform(-.08,.08),4); continue\n"
        "        if k not in ('id','address') and isinstance(v,(int,float)) and not isinstance(v,bool):\n"
        "            x=v*random.uniform(.97,1.03); d[k]=round(x,1) if isinstance(v,float) else int(x)\n"
        "    print(json.dumps(d),flush=True); time.sleep(random.uniform(1,4))\n"
    )
    if st.run == "recorder":
        code = "import time\nprint('recording (demo)',flush=True)\ntime.sleep(20)\nprint('done')\n"
    return [sys.executable, "-c", code]


def build(
    st: Station, dev: Device, spec: DeviceSpec, s: Settings | None = None
) -> list[str] | None:
    """Command for the station, or None when sdrbox only holds the device."""
    s = s or Settings()
    if st.run not in ("free", "openwebrx") and (why := biastee.problem(st, spec, dev.driver)):
        raise CommandError(why)
    argv = _build(st, dev, spec, s)
    if st.run == "sdrdsp":
        try:  # checked on the complete command line, extra args included
            sdrdsp_jobs.assert_receive_only(argv or [])
        except ValueError as exc:
            raise CommandError(f"station {st.name!r}: {exc}") from None
    if argv is not None and s.demo:
        return demo_command(st, s)
    return argv


def _build(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str] | None:
    extra = [str(a) for a in st.extra.get("args", [])]
    if st.run in ("free", "openwebrx"):
        return None
    if st.run == "recorder":
        return recorder(st, dev, s, spec) + extra
    if st.run == "sdrdsp":
        try:
            return sdrdsp_jobs.build(st, dev, spec, s) + extra
        except ValueError as exc:
            raise CommandError(str(exc)) from None
    try:
        builder = DECODERS[decoder_name(st.decoder)]
    except KeyError:
        raise CommandError(
            f"station {st.name!r}: unknown decoder {st.decoder!r} "
            f"(known: {', '.join(sorted(DECODERS))})"
        ) from None
    if st.decoder != decoder_name(st.decoder):
        st = replace(st, decoder=decoder_name(st.decoder))
    if builder is _rtl_433 and _rtl_433_sliced(st, dev):
        # The pipeline already quotes extra arguments for the decoder. Do
        # not also pass them as positional arguments to the outer shell.
        return _rtl_433_slice(st, dev, spec, s)
    return builder(st, dev, spec, s) + extra
