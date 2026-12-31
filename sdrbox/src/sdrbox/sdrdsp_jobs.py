"""`run: sdrdsp` stations: sdrbox starts and supervises sdrdsp receive jobs.

    rx:     {device: nesdr, run: sdrdsp, command: rx, freq: 145.5M, mode: nbfm,
             squelch: -45, events: signal}
            (mode: wbfm takes deemphasis: 50 or 75; default: the country's)
    record: {device: airspy, run: sdrdsp, command: record, freq: 137.9M,
             rate: 2.5M, channel: 200k, seconds: 900}
    multi:  {device: airspy, run: sdrdsp, command: multi, receivers: /etc/sdrbox/2m.toml}
    hunt:   {device: rtl-2, run: sdrdsp, command: hunt, band: 868, threshold: 12}
            (`sdrdsp gadget hunt`: a recording of every burst in <data dir>/hunt)
    invent: {device: airspy, run: sdrdsp, command: invent, name: meteors}
            (`sdrdsp invent live`: an experiment on the live radio, one JSON
            result per block; freq/rate/seconds default per experiment, freq
            also by the country in `regions:` or `licence:`.
            The text ones (aprs, ism-census, pmr446, spectrum-watch,
            coax-light) get their decoder pipe or power sweep from sdrdsp;
            span: LOW:HIGH moves a sweep)
    netwatch: {device: hackrf, run: sdrdsp, command: netwatch,
             slices: [tetra:420M, dmr:438.8M], search: [tetra:427M], dwell: 10}
            (`sdrdsp netwatch`: DMR and TETRA networks on several band slices;
            the dashboard's "Networks across radios" panel plans them)
    occupancy: {device: rtl, run: sdrdsp, command: occupancy, span: 144M:146M, channel: 12.5k}
            (`sdrdsp occupancy`: how much of the time each channel of a band is in use, kept
            by the hour for the "Band occupancy" panel; docs/band-occupancy.md)
    calls: {device: rtl, run: sdrdsp, command: calls, channels: [438.5125M, 438.7M]}
            (`sdrdsp calls live`: keeps the clear DMR and TETRA calls and texts of up to 16
            channels in <data dir>/calls, where the box may; docs/clear-traffic.md)

`source: file:<path>.sigmf-meta` replaces the radio with a recording (replay
and tests); a relative path is taken from the data directory.

sdrbox never transmits. Only the receive commands below are accepted, both
when the stations file is loaded (validate) and again on the final command
line (assert_receive_only), so a TX command cannot slip in through `args`.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import biastee, callchannels, edgeiq, netplan, shared
from .paths import native
from .units import parse_hz

if TYPE_CHECKING:  # pragma: no cover
    from .commands import Settings
    from .config import DeviceSpec, Station
    from .inventory import Device

COMMANDS = ("rx", "record", "multi", "hunt", "invent", "netwatch", "occupancy", "calls",
            "edge-iq")  # fmt: skip
# Inventions that run on live IQ from a radio, with their default frequency
# (None: the station gives freq), analysis rate and block length. The same
# table as sdrdsp/inventions/live.py LIVE (kind "iq"); a test keeps them equal.
INVENT_LIVE: dict[str, tuple[float | None, float, float]] = {
    "meteors": (143.049e6, 8000, 60),
    "hydrogen": (1420.405751e6, 2.4e6, 60),
    "presence": (433.92e6, 8000, 60),
    "navaids": (113.0e6, 48000, 10),
    "trunk-id": (446.00625e6, 96000, 5),
    "sync-id": (446.10625e6, 96000, 5),
    "tetra": (420e6, 2.4e6, 2.5),
    "dmr": (438.8e6, 2.4e6, 2.5),
    "radiosonde": (403e6, 2.4e6, 2.5),
    "fm-stations": (98e6, 2.4e6, 3),
    "known-senders": (113e6, 2.4e6, 10),  # and by freq: sdrdsp/known
    "doppler-pass": (145.825e6, 48000, 600),
    "sid": (23.4e3, 48000, 300),
    "sferics": (10e3, 96000, 60),
    "clocks": (10e6, 8000, 1800),
    "wspr": (14.0956e6, 12000, 120),
    "gps-tof": (1575.42e6, 2.048e6, 1),
    "echo-tof": (227.36e6, 2.048e6, 2),
    "moon-echo": (143.049e6, 8000, 120),
    "faraday": (145.9e6, 48000, 600),
    "radio-check": (99.8e6, 2.5e6, 2),
    "talk-o-meter": (98e6, 250e3, 30),
    "band-music": (98e6, 2.5e6, 10),
}
# Text inventions sdrdsp feeds from a radio itself (LIVE kind "lines" with a
# feed): the RF range they need (lo, hi; equal for one frequency) and the
# component whose programs the feed runs ("" = sdrdsp alone).
INVENT_FEED: dict[str, tuple[float, float, str]] = {
    "ism-census": (433.92e6, 433.92e6, "decoders"),  # sdrdsp iq | rtl_433
    "aprs": (144.8e6, 144.8e6, "decoders"),  # sdrdsp rx nbfm | direwolf
    "spectrum-watch": (2400e6, 2500e6, ""),  # power sweep (hackrf_sweep on a HackRF)
    "pmr446": (446.0e6, 446.2e6, ""),
    "coax-light": (1e6, 500e6, ""),
}
# The rest, and why no radio can run them live (listed, disabled, in menus).
INVENT_NO_RADIO: dict[str, str] = {
    "remote-id": "Bluetooth LE / WiFi frames: needs a BLE or WiFi sniffer, not an SDR",
    "wifi-census": "WiFi frames: needs a WiFi card in monitor mode (tshark), not an SDR",
    "inmarsat": "the Inmarsat EGC demodulator is not packaged; record L-band IQ and "
    "decode it with an external EGC decoder",
    "trunk-stats": "reads trunk-recorder's call log; trunk-recorder opens the radio itself",
    "aircraft-weather": "reads the ADS-B decoder's aircraft.json: start Aircraft (ADS-B), "
    "then sdrdsp invent live aircraft-weather json:<dir>/aircraft.json",
    "gps-watch": "reads the ADS-B decoder's aircraft.json: start Aircraft (ADS-B), "
    "then sdrdsp invent live gps-watch json:<dir>/aircraft.json",
    "passive-radar": "needs two coherent receive channels on one clock (one radio has one)",
    "crystal-tempco": "needs a thermometer log next to the frequency error log",
    "sidereal": "needs two or more days of hydrogen drift scans",
    "refraction": "needs hours of aircraft.json; run it on a folder",
}
INVENT_RADIO = (*INVENT_LIVE, *INVENT_FEED)  # what `command: invent` can run
HUNT_BANDS = ("315", "433", "868", "915")  # sdrdsp.gadgets.hunt.BANDS
# Receive commands behind a decoder station (FM audio, raw IQ, aircraft); not
# commands of a `run: sdrdsp` station.
PIPE_COMMANDS = ("rx", "iq", "adsb")
MODES = ("wbfm", "nbfm", "am")
DEEMPHASIS = (50, 75)  # microseconds, of broadcast FM
EVENT_KINDS = ("signal", "morse")
FORMATS = ("ci16_le", "cf32_le")
# sdrdsp drivers (sdrdsp/devices.py); anything else has no sdrdsp source.
DRIVERS = ("rtlsdr", "airspy", "airspyhf", "hackrf", "bladerf", "sdrplay")
REPO_DIR = Path(__file__).resolve().parents[3]


class NeverTransmit(ValueError):
    """A station tried to make sdrbox transmit."""


def default_repo_dir() -> Path:
    """Folder that holds the sdrdsp package (the repository checkout)."""
    return Path(os.environ.get("SDRBOX_SDRDSP_DIR") or REPO_DIR)


def default_python() -> str:
    """Interpreter with GNU Radio: the distro's python3, not sdrbox's venv."""
    return os.environ.get("SDRBOX_SDRDSP_PYTHON") or "python3"


def _is_tx_word(token: Any) -> bool:
    t = str(token).strip().lower()
    return t in ("tx", "tx-test", "tx_test", "txtest", "--tx", "transmit") or t.startswith("tx-")


def validate(raw: dict[str, Any]) -> None:
    """Check a raw station mapping; raises ValueError with a readable reason."""
    command = str(raw.get("command", "")).strip()
    if _is_tx_word(command) or "tx" in command.lower():
        raise NeverTransmit(
            f"sdrdsp command {command!r} transmits; sdrbox never transmits "
            "(use sdrdsp tx-test by hand on a device marked free)"
        )
    if command not in COMMANDS:
        raise ValueError(f"run 'sdrdsp' needs command: one of {', '.join(COMMANDS)}")
    args = raw.get("args", []) or []
    if not isinstance(args, list):
        raise ValueError("args must be a list of command-line words")
    bad = [a for a in args if _is_tx_word(str(a))]
    if bad:
        raise NeverTransmit(f"args {bad} would transmit; sdrbox never transmits")
    source = raw.get("source")
    if source is not None and not str(source).startswith("file:"):
        raise ValueError("source must be file:<path>.sigmf-meta (the device is the radio)")
    if command in ("rx", "record") and "freq" not in raw:
        raise ValueError(f"sdrdsp {command} needs 'freq'")
    if command == "rx":
        if raw.get("mode") not in MODES:
            raise ValueError(f"sdrdsp rx needs mode: one of {', '.join(MODES)}")
        if raw.get("deemphasis", 50) not in DEEMPHASIS:
            raise ValueError("deemphasis is 50 or 75 (microseconds, broadcast FM only)")
        events = raw.get("events", "signal")
        if events not in (*EVENT_KINDS, None, False, "none"):
            raise ValueError(f"events must be one of {', '.join(EVENT_KINDS)} or none")
    if command == "edge-iq":
        edgeiq.validate(raw)
    if command == "record" and raw.get("format", "ci16_le") not in FORMATS:
        raise ValueError(f"format must be one of {', '.join(FORMATS)}")
    if command == "multi" and "channels" in raw:
        shared.channels(raw)
    elif command == "multi":
        if not raw.get("receivers"):
            raise ValueError("sdrdsp multi needs receivers: <path to receivers.toml> or channels")
        if any(str(a).startswith("--sh") and "--shared".startswith(str(a)) for a in args):
            raise ValueError("use channels for a shared capture instead of --shared")
        if source is not None:
            raise ValueError("sdrdsp multi takes its devices from the receivers file, not source")
    if command == "hunt":
        if str(raw.get("band", "433")) not in HUNT_BANDS:
            raise ValueError(f"sdrdsp hunt band must be one of {', '.join(HUNT_BANDS)}")
        if raw.get("threshold") is not None:
            float(raw["threshold"])
    if command == "netwatch":
        netplan.check_station(raw)
        if source is not None:
            raise ValueError("sdrdsp netwatch needs a radio: a recording has one slice only")
        if raw.get("freq") is not None:
            raise ValueError("sdrdsp netwatch takes slices: [tetra:420M], not freq")
    if command == "occupancy":
        occupancy_options(raw)
        if source is not None:
            raise ValueError("sdrdsp occupancy needs a radio: a recording is too short")
        if raw.get("freq") is not None:
            raise ValueError("sdrdsp occupancy takes span: 144M:146M, not freq")
    if command == "calls":
        callchannels.parse_channels(raw.get("channels"))
        callchannels.recording_options(raw)
        if source is not None:
            raise ValueError("use `sdrdsp calls read` for a recording")
        if raw.get("freq") is not None:
            raise ValueError("sdrdsp calls takes channels: [438.5125M], not freq")
    if command == "invent":
        name = str(raw.get("name", ""))
        if name in INVENT_NO_RADIO:
            raise ValueError(f"sdrdsp invent {name} cannot run on a radio: {INVENT_NO_RADIO[name]}")
        if name not in INVENT_RADIO:
            raise ValueError(
                f"sdrdsp invent needs name: one of {', '.join(INVENT_RADIO)} "
                "(the experiments a radio can run live; `sdrdsp invent live-list`)"
            )
        if name in INVENT_LIVE and INVENT_LIVE[name][0] is None and "freq" not in raw:
            raise ValueError(f"sdrdsp invent {name} needs 'freq' (what to listen to)")
        if raw.get("span") is not None:
            lo, _, hi = str(raw["span"]).partition(":")
            if parse_hz(lo) >= parse_hz(hi):
                raise ValueError("span must be LOW:HIGH, e.g. 863M:870M")
        for key in ("seconds", "blocks"):
            if raw.get(key) is not None and float(raw[key]) <= 0:
                raise ValueError(f"{key} must be positive")
        opts = raw.get("set") or {}
        if not isinstance(opts, dict):
            raise ValueError("set must be a mapping of experiment options")
    for key in ("center", "channel"):
        if key in raw:
            parse_hz(raw[key])


def occupancy_span(raw: dict[str, Any]) -> tuple[int, int]:
    """Lowest and highest frequency of a `command: occupancy` station, Hz."""
    low, sep, high = str(raw.get("span", "")).partition(":")
    try:
        lo, hi = parse_hz(low), parse_hz(high)
    except ValueError:
        sep, lo, hi = "", 0, 0
    if not sep or not 0 < lo < hi <= 6e9:
        raise ValueError("sdrdsp occupancy needs span: LOW:HIGH, e.g. 144M:146M")
    return lo, hi


# As in sdrdsp/occupancy.py; a test keeps them equal.
OCCUPANCY_NUMBERS = {"every": (5.0, 600.0), "threshold": (3.0, 40.0)}
OCCUPANCY_CHANNEL = (1e3, 10e6)


def occupancy_options(raw: dict[str, Any]) -> list[str]:
    """The command line of a `command: occupancy` station, without its radio."""
    lo, hi = occupancy_span(raw)
    out = ["--span", f"{lo}:{hi}"]
    if raw.get("channel") is not None:
        width = parse_hz(raw["channel"])
        if not OCCUPANCY_CHANNEL[0] <= width <= OCCUPANCY_CHANNEL[1]:
            raise ValueError("sdrdsp occupancy: channel is 1k to 10M wide")
        out += ["--channel", str(width)]
    for key, (least, most) in OCCUPANCY_NUMBERS.items():
        if raw.get(key) is not None:
            value = float(raw[key])
            if not least <= value <= most:
                raise ValueError(f"sdrdsp occupancy: {key} is {least:g} to {most:g}")
            out += [f"--{key}", f"{value:g}"]
    return out


def restarts(st: Station) -> bool:
    """rx and multi keep running; recordings and file replays end on their own."""
    if st.extra.get("command") == "calls" and "seconds" in st.extra:
        return False
    if st.extra.get("command") in ("record", "edge-iq"):
        return False
    if st.extra.get("command") == "multi" and "channels" in st.extra and st.extra.get("seconds"):
        return False
    return st.extra.get("source") is None


def _file_path(text: str, s: Settings) -> str:
    path = native(text[len("file:") :]).expanduser()
    if not path.is_absolute():
        path = s.data_dir / path
    return f"file:{path}"


def radio_choice(dev: Device, options: dict[str, Any]) -> list[str]:
    """What an SDRplay takes only when it is opened: the input, and the mode of an RSPduo."""
    if dev.driver != "sdrplay":
        return []
    out = []
    for key in biastee.CHOICES:
        value = str(options.get(key) or dev.get(key) or "")
        if value and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{0,31}", value):
            raise ValueError(f"options: {key}: {value[:40]!r} is not an {key} of an SDRplay")
        out += [f"{key}={value}"] if value else []
    return out


def target(dev: Device, options: dict[str, Any] | None = None) -> str:
    """The radio as `sdrdsp` names it, for a view or a measurement."""
    args = [f"serial={dev.serial}"] if dev.serial else []
    args += radio_choice(dev, options or {})
    if dev.remote:
        args.append(f"remote={dev.remote}")
    return f"{dev.driver}:{','.join(args)}" if args else dev.driver


def device_spec(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> str:
    """What sdrdsp's parse_spec reads: 'rtlsdr:serial=00000001' or 'file:...'."""
    source = st.extra.get("source")
    if source is not None:
        return _file_path(str(source), s)
    if dev.driver not in DRIVERS:
        raise ValueError(
            f"station {st.name!r}: sdrdsp has no source for {dev.driver} "
            f"(supported: {', '.join(DRIVERS)})"
        )
    args = [f"serial={dev.serial}"] if dev.serial else []
    args += radio_choice(dev, spec.options)
    if dev.remote:  # sdrdsp opens it through SoapyRemote (driver=remote)
        args.append(f"remote={dev.remote}")
    return f"{dev.driver}:{','.join(args)}" if args else dev.driver


def hardware_flags(st: Station, spec: DeviceSpec, driver: str = "") -> list[str]:
    """--rate/--gain/--setting/--upconverter/--ppm for sdrdsp. The bias tee
    is spelt for `driver` (biastee, bias_tx, biastee_rx; sdrbox/biastee.py)."""
    if st.extra.get("source") is not None:
        return []  # a recording has no gain, settings or converter
    out: list[str] = []
    if st.rate:
        out += ["--rate", str(st.rate)]
    if st.gain is not None:
        out += ["--gain", f"{st.gain:g}"]
    settings = biastee.radio_settings(st, spec, driver or spec.match.get("driver", ""))
    for key, value in settings.items():
        out += ["--setting", f"{key}={value}"]
    if st.offset:
        out += ["--upconverter", str(st.offset)]
    if spec.ppm:
        out += ["--ppm", f"{spec.ppm:g}"]
    return out


def _rx_out(st: Station, s: Settings) -> str:
    out = str(st.extra.get("out", "null"))
    kind, _, rest = out.partition(":")
    if kind == "wav" and rest and not Path(rest).is_absolute():
        return f"wav:{s.data_dir / 'audio' / st.name / rest}"
    return out


def recording_folder(label: str) -> str:
    """Keep all passes of a satellite together, even with a per-run label."""
    tagged = re.fullmatch(r"p[0-9a-f]{24}_([a-z0-9-]+)", label)
    return tagged[1] if tagged else label


def _record_meta(st: Station, dev: Device, spec: DeviceSpec) -> list[str]:
    """Rich SigMF metadata for the capture workbench: which station, radio, clock."""
    from . import __version__

    pairs = {
        "station": st.name,
        "device": spec.name,
        "serial": dev.serial if dev else "",
        "label": dev.label if dev else "",
        "remote": dev.remote if dev else "",
        "clock": spec.clock,
        "sdrbox": __version__,
    }
    if st.extra.get("antenna"):
        pairs["antenna"] = str(st.extra["antenna"])
    out: list[str] = []
    for key, value in pairs.items():
        if value:
            out += ["--meta", f"{key}={value}"]
    return out


def build(st: Station, dev: Device, spec: DeviceSpec, s: Settings) -> list[str]:
    command = st.extra.get("command")
    validate(
        {**st.extra, "command": command, "rate": st.rate, **({"freq": st.freq} if st.freq else {})}
    )
    prefix = ["env", f"PYTHONPATH={s.sdrdsp_dir}", s.sdrdsp_python, "-m", "sdrdsp"]
    x = st.extra
    if command == "edge-iq":
        return assert_receive_only(edgeiq.command(st, s, edgeiq.arguments(st, dev, spec)))
    if command == "multi":
        if "channels" in x:
            plan = shared.plan(st, dev, spec, device_spec(st, dev, spec, s))
            argv = [*prefix, "multi", "--shared", plan]
        else:
            receivers = native(str(x["receivers"])).expanduser()
            argv = [*prefix, "multi", str(receivers)]
        if x.get("events") in EVENT_KINDS:
            argv += ["--events", x["events"]]
        if "stall_timeout" in x:
            argv.append("--heartbeat")
        if x.get("seconds"):
            argv += ["--seconds", str(x["seconds"])]
        return assert_receive_only(argv)
    target = device_spec(st, dev, spec, s)
    if command == "hunt":
        return assert_receive_only(_hunt_argv(prefix, target, st, spec, s))
    if command == "invent":
        return assert_receive_only(_invent_argv(prefix, target, st, spec, s.country))
    if command == "netwatch":
        return assert_receive_only(_netwatch_argv(prefix, target, st, spec, dev.driver))
    if command == "occupancy":
        argv = [*prefix, "occupancy", target, "--leased", *occupancy_options(x)]
        return assert_receive_only([*argv, *hardware_flags(st, spec, dev.driver)])
    if command == "calls":
        argv = [*prefix, "calls", "live", target, "--leased", "--folder"]
        argv += [str(callchannels.folder(s.data_dir)), *hardware_flags(st, spec, dev.driver)]
        argv += callchannels.recording_options(x)
        for wanted in callchannels.parse_channels(x.get("channels")):
            argv += ["--freq", str(wanted)]
        return assert_receive_only(argv)
    argv = [*prefix, command, target, str(st.freq)]
    if command == "rx":
        argv.append(x["mode"])
        if "stall_timeout" in x:
            argv.append("--heartbeat")
        if "center" in x:
            argv += ["--center", str(parse_hz(x["center"]))]
        argv += hardware_flags(st, spec, dev.driver if dev else "")
        if x.get("squelch") is not None:
            argv += ["--squelch", f"{float(x['squelch']):g}"]
        if x["mode"] == "wbfm":  # the country's, unless the station says
            argv += ["--deemphasis", str(x.get("deemphasis", s.deemphasis_us))]
        argv += ["--out", _rx_out(st, s)]
        events = x.get("events", "signal")
        if events in EVENT_KINDS:
            argv += ["--events", events]
            if x.get("threshold") is not None:
                argv += ["--threshold", f"{float(x['threshold']):g}"]
    else:  # record
        argv += hardware_flags(st, spec, dev.driver if dev else "")
        if "channel" in x:
            argv += ["--channel", str(parse_hz(x["channel"]))]
        argv += [
            "--seconds",
            str(x.get("seconds", 60)),
            "--format",
            str(x.get("format", "ci16_le")),
            "--out",
            str(s.data_dir / "recordings" / recording_folder(st.name)),
            "--label",
            st.name,
            "--events",
            *_record_meta(st, dev, spec),
        ]
    if x.get("seconds") and command == "rx":
        argv += ["--seconds", str(x["seconds"])]
    return assert_receive_only(argv)


def _hunt_argv(prefix: list[str], target: str, st: Station, spec: DeviceSpec, s: Settings):
    x = st.extra
    out = native(str(x["out"])).expanduser() if x.get("out") else s.data_dir / "hunt"
    if not out.is_absolute():
        out = s.data_dir / out
    argv = [*prefix, "gadget", "hunt", "--source", target, "--band", str(x.get("band", "433"))]
    argv += ["--out", str(out)]
    if st.freq:
        argv += ["--freq", str(st.freq)]
    if x.get("threshold") is not None:
        argv += ["--threshold", f"{float(x['threshold']):g}"]
    # hunt takes rate, gain and Soapy settings; no upconverter or ppm.
    flags = hardware_flags(st, spec, target.partition(":")[0])
    keep, i = [], 0
    while i < len(flags):
        if flags[i] in ("--rate", "--gain", "--setting"):
            keep += flags[i : i + 2]
        i += 2
    argv += keep
    if x.get("seconds"):
        argv += ["--seconds", str(x["seconds"])]
    return argv


def _invent_argv(
    prefix: list[str], target: str, st: Station, spec: DeviceSpec, country: str | None = None
) -> list[str]:
    """`sdrdsp invent live`: sdrbox holds the lease (--leased); rate is the analysis rate.
    country: whose frequencies it uses where the station gives none. Always said:
    sdrdsp alone would also look at the position, and tune elsewhere than the menu
    and the TX guard think."""
    x = st.extra
    argv = [*prefix, "invent", "live", str(x["name"]), target, "--leased"]
    argv += ["--country", country or "ITU1"]
    if st.freq:
        argv += ["--freq", str(st.freq)]
    if st.rate:
        argv += ["--rate", str(st.rate)]
    for key in ("seconds", "blocks", "every"):
        if x.get(key) is not None:
            argv += [f"--{key}", str(int(x[key])) if key == "blocks" else f"{float(x[key]):g}"]
    if x.get("span"):
        argv += ["--span", str(x["span"])]
    if target.startswith("file:"):
        argv.append("--realtime")  # a replay behaves like the radio would
    else:
        flags = hardware_flags(replace(st, rate=None), spec, target.partition(":")[0])
        argv += flags
    for key, value in (x.get("set") or {}).items():
        argv += ["--set", f"{key}={value}"]
    return argv


def _netwatch_argv(
    prefix: list[str], target: str, st: Station, spec: DeviceSpec, driver: str
) -> list[str]:
    argv = [*prefix, "netwatch", target, "--leased"]
    for key, flag in (("slices", "--slice"), ("search", "--search")):
        for s in netplan.parse_slices(key, st.extra.get(key)):
            argv += [flag, str(s)]
    argv += ["--dwell", f"{netplan.parse_dwell(st.extra.get('dwell')):g}"]
    return argv + hardware_flags(st, spec, driver)


def assert_receive_only(argv: Iterable[str]) -> list[str]:
    """Last check before a command runs: an sdrdsp receive job, nothing that sends."""
    argv = [str(a) for a in argv]
    bad = [a for a in argv if _is_tx_word(a)]
    try:
        i = argv.index("sdrdsp")
        sub = argv[i + 1]
    except (ValueError, IndexError):
        raise NeverTransmit(f"not an sdrdsp command: {argv}") from None
    if sub == "gadget":  # of the gadgets only the hunter, which only listens
        sub = argv[i + 2] if len(argv) > i + 2 else ""
    if sub == "calls" and (len(argv) <= i + 2 or argv[i + 2] != "live"):
        sub = ""  # the switches are not a station's to turn
    if sub == "invent" and (len(argv) <= i + 2 or argv[i + 2] != "live"):
        sub = ""  # of the inventions only `live`, which only listens
    if bad or sub not in (*COMMANDS, *PIPE_COMMANDS):
        raise NeverTransmit(f"refusing {' '.join(argv)}: sdrbox never transmits")
    return argv


_DEMO = {
    "aprs": [{"event": "aprs", "src": "N0CALL-9", "dst": "APRS", "info": ">Simulated packet"}],
    "rx": [
        {"event": "signal", "state": "open", "t": 0.0, "level_db": -31.5},
        {"event": "signal", "state": "close", "t": 2.4, "duration_s": 2.4, "peak_db": -28.0},
    ],
    "morse": [{"event": "morse", "text": "CQ DE HB9XYZ K", "wpm": 18.0}],
}


def demo_code(st: Station, s: Settings) -> str:
    """Stand-in job for --simulate demo: sdrdsp-shaped JSON lines, no GNU Radio."""
    x = st.extra
    if x.get("command") == "netwatch":
        given = {**{k: x.get(k) for k in ("slices", "search", "dwell")}, "rate": st.rate}
        return f"from sdrbox import netdemo; netdemo.run({st.device!r}, {given!r})"
    if x.get("command") == "occupancy":
        given = {k: x[k] for k in ("span", "channel", "threshold") if x.get(k) is not None}
        return f"from sdrbox import occupancydemo; occupancydemo.run({st.device!r}, {given!r})"
    if x.get("command") == "calls":
        return (
            f"from sdrbox import callsdemo; callsdemo.run({x['channels']!r}, {x.get('seconds')!r})"
        )
    if x.get("command") == "invent":
        res = {"event": "invent", "name": x.get("name"), "freq": st.freq, "result": {"count": 1}}
        return (
            "import json,time\n"
            "b=0\n"
            "while True:\n"
            f"    print(json.dumps({{**{res!r},'block':b}}),flush=True); b+=1; time.sleep(5)\n"
        )
    if x.get("command") == "record":
        path = str(s.data_dir / "recordings" / st.name / "demo.sigmf-data")
        start = {"event": "recording", "state": "start", "path": path, "freq": st.freq}
        done = {**start, "state": "done", "seconds": 20}
        return (
            "import json,time\n"
            f"print(json.dumps({start!r}),flush=True)\n"
            "time.sleep(20)\n"
            f"print(json.dumps({done!r}),flush=True)\n"
        )
    if x.get("command") == "multi" and "channels" in x:
        samples = []
        for ch in shared.channels({**x, "freq": st.freq, "rate": st.rate}):
            events = _DEMO.get(ch["events"], _DEMO["rx"])
            samples.extend({**m, "freq": ch["freq"], "channel": ch["name"]} for m in events)
    else:
        samples = _DEMO["morse" if x.get("events") == "morse" else "rx"]
        samples = [{**m, "freq": st.freq} for m in samples]
    return (
        "import json,random,time\n"
        f"ms={samples!r}\n"
        "while True:\n"
        "    for m in ms:\n"
        "        print(json.dumps(m),flush=True); time.sleep(random.uniform(1,4))\n"
    )


def demo_command(st: Station, s: Settings) -> list[str]:
    if st.extra.get("command") == "edge-iq":
        return edgeiq.command(st, s, ["--simulate"])
    return [sys.executable, "-c", demo_code(st, s)]
