"""Bias tee: DC power on a radio's antenna port, one setting for every job.

A bias tee feeds a few volts up the coax to an LNA on the mast, an active
antenna or a converter (the SpyVerter). It is OFF unless the stations file
asks for it: on a DC-shorted antenna (a loop, many folded dipoles and ADS-B
ground planes, some filters) it drives current into a short, and some gear
behind the antenna port does not want DC at all.

Where it is set (docs/bias-tee.md):

    devices:
      airspy: {match: {driver: airspy}, bias_tee: true}    # LNA on the mast: every job
    stations:
      adsb:   {device: rtl-v3, ..., bias_tee: true}         # only while this station runs
      wide:   {device: airspy, ..., bias_tee: false}        # this one never, whatever the radio says

A station's `bias_tee:` wins over its radio's; with neither it is off. The
older spellings in a radio's `options:` (biastee, bias_tx, biastee_rx) still
count and are turned into the right SoapySDR key for the radio's driver.

What each radio can do (checked against the vendors' documentation and
driver source, see docs/bias-tee.md for the links):

    Airspy R2 / Mini   4.5 V, software switched (verify the model-specific current limit)
    HackRF One         3.0-3.3 V, max 50 mA, software switched ("antenna port power")
    RTL-SDR Blog V3/V4 4.5 V, 180 mA, software switched
    other RTL sticks   none (NooElec SMArTee: 4.5 V always on, cannot be switched)
    bladeRF 2.0 micro  yes (biastee_rx); bladeRF 1 (x40, x115): none at all

A driver may leave DC enabled after a program closes the radio, so a
job can hand a powered antenna port to the next one. sdrbox
therefore sets it explicitly, on or off, just before each station starts
(`sdrbox bias-tee launch`, a launch hook), on radios that have one.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any

from .extensions import Extension
from .inventory import Device

# SoapySDR setting that switches it, per driver (SoapyAirspy, SoapyRTLSDR,
# SoapyHackRF, SoapyBladeRF).
SOAPY_KEY = {
    "airspy": "biastee",
    "rtlsdr": "biastee",
    "hackrf": "bias_tx",
    "bladerf": "biastee_rx",
    "sdrplay": "biasT_ctrl",
}
# Every spelling found in a radio's options or a station's settings.
SOAPY_KEYS = ("biastee", "bias_tx", "biastee_rx", "bias_tee", "biast_ctrl")
# Options of an SDRplay that choose its input and mode when it is opened. No settings.
CHOICES = ("mode", "antenna")


@dataclass(frozen=True)
class Support:
    can: str  # "yes", "some" (depends on the model), "no" or "unknown"
    volts: str
    current: str
    models: str
    note: str = ""


SUPPORT: dict[str, Support] = {
    "airspy": Support(
        "yes",
        "4.5 V",
        "check the receiver specification",
        "Airspy R2 and Airspy Mini",
        "powers the SpyVerter; the SpyVerter R2 passes VHF straight through only when unpowered",
    ),
    "hackrf": Support(
        "yes",
        "3.0-3.3 V",
        "50 mA max",
        "HackRF One, all revisions (in HackRF mode, also with a PortaPack/Mayhem)",
        "called antenna port power; 3.3 V is too little for some 5 V LNAs",
    ),
    "rtlsdr": Support(
        "some",
        "4.5 V",
        "180 mA",
        "RTL-SDR Blog V3 and V4 only",
        "generic sticks and NooElec NESDR / SMArt have none; NooElec SMArTee has 4.5 V "
        "always on (not switchable, 250 mA); declare bias_tee on the device if yours has one",
    ),
    "bladerf": Support(
        "some",
        "board supply",
        "see Nuand",
        "bladeRF 2.0 micro (xA4/xA9) only",
        "the bladeRF 1 (x40, x115) has no bias tee: use an external bias tee or powered splitter",
    ),
    "sdrplay": Support(
        "some",
        "4.7 V",
        "100 mA",
        "SDRplay RSP models after the RSP1",
        "on one input only where there are several: antenna B of an RSPdx or RSPdx-R2",
    ),
}


def support(driver: str) -> Support:
    """What sdrbox knows about the bias tee of a driver's radios ("unknown"
    for drivers it does not drive itself: the stations file's word counts)."""
    return SUPPORT.get(
        driver, Support("unknown", "", "", "", f"sdrbox does not know the bias tee of {driver}")
    )


def truthy(value: Any) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def parse_flag(what: str, raw: Any) -> bool | None:
    """A `bias_tee:` value: true/false (yes/no, on/off), None when left out."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{what}: bias_tee is true or false, got {raw!r}")


def split_options(what: str, options: dict[str, str]) -> tuple[dict[str, str], bool | None]:
    """(options without any bias-tee key, the bias tee they asked for or None)."""
    found: bool | None = None
    rest: dict[str, str] = {}
    for key, value in options.items():
        if key.lower() in SOAPY_KEYS:
            found = parse_flag(f"{what}: options: {key}", value)
        else:
            rest[key] = value
    return rest, found


def station_flag(st) -> bool | None:
    """The station's own choice: bias_tee:, or a bias key in its settings:, else None."""
    raw = st.extra.get("bias_tee")
    if raw is not None:
        return parse_flag(f"station {st.name!r}", raw)
    for key, value in (st.extra.get("settings") or {}).items():
        if str(key).lower() in SOAPY_KEYS:
            return parse_flag(f"station {st.name!r}: settings: {key}", value)
    return None


def wanted(st, spec) -> bool:
    """Whether the antenna port is powered while station `st` runs on radio `spec`."""
    own = station_flag(st)
    if own is not None:
        return own
    return bool(getattr(spec, "bias_tee", None))


def explicit(st, spec) -> bool:
    """Whether the stations file says anything about it for this station."""
    return station_flag(st) is not None or getattr(spec, "bias_tee", None) is not None


def soapy_setting(driver: str, on: bool) -> dict[str, str]:
    """The SoapySDR setting for it on this driver, {} when the driver has none."""
    key = SOAPY_KEY.get(driver)
    return {key: "true" if on else "false"} if key else {}


def strip_settings(settings: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in settings.items() if str(k).lower() not in SOAPY_KEYS}


def _no_choices(settings: dict[str, str], driver: str) -> dict[str, str]:
    if driver != "sdrplay":
        return settings
    return {k: v for k, v in settings.items() if k not in CHOICES}


def radio_settings(st, spec, driver: str) -> dict[str, str]:
    """The radio's SoapySDR settings for station `st` with the bias tee as wanted:
    options, then the station's settings, bias spelt for the driver. The bias
    key is there only when it is on, or explicitly off, so a radio without one
    is not asked to switch it."""
    raw = {**spec.options, **{str(k): v for k, v in (st.extra.get("settings") or {}).items()}}
    out = {k: ("true" if v is True else "false" if v is False else str(v)) for k, v in raw.items()}
    out = _no_choices(strip_settings(out), driver)
    on = wanted(st, spec)
    if on or (explicit(st, spec) and support(driver).can == "yes"):
        out.update(soapy_setting(driver, on))
    return out


def device_settings(spec, driver: str) -> dict[str, str]:
    """A radio's options with its own bias tee (views that open the radio
    without a station: spectrum, survey, bench, calibration, gain tuning)."""
    out = strip_settings({str(k): str(v) for k, v in spec.options.items()})
    out = _no_choices(out, driver)
    # Views bypass the station launch hook. A previous job can leave DC on.
    on = bool(getattr(spec, "bias_tee", None))
    if on or support(driver).can == "yes":
        out.update(soapy_setting(driver, on))
    return out


def problem(st, spec, driver: str) -> str | None:
    """Why this station cannot have the bias tee it asks for, or None."""
    if not wanted(st, spec):
        return None
    if driver and driver not in SOAPY_KEY:
        return (
            f"station {st.name!r}: sdrbox cannot switch a bias tee on {driver}; "
            "set bias_tee: false and power the antenna another way"
        )
    return None


def controllable(driver: str, dev, spec, config=None) -> bool:
    """Whether sdrbox may switch this radio's bias tee before a job (off too).

    Airspy and HackRF always have one. An RTL stick only when it is known to
    have one: an RTL-SDR Blog stick by its USB strings, or the stations file
    declares one on the radio or on any of its stations; generic sticks use
    the same pin for other things or not at all, so sdrbox leaves them alone.
    A bladeRF only when it is asked to switch it on (a bladeRF 1 has none).
    """
    if driver in ("airspy", "hackrf"):
        return True
    if driver == "rtlsdr":
        if getattr(spec, "bias_tee", None) is not None:
            return True
        # Soapy display labels can include the user-programmable serial.
        # Only a model-specific USB pair can establish switch capability.
        if (
            dev is not None
            and dev.get("manufacturer") == "RTLSDRBlog"
            and dev.get("product") in ("Blog V3", "Blog V4")
        ):
            return True
        if config is not None:
            return any(station_flag(s) for s in config.stations_for(spec.name))
        return False
    return False


def launch_argv(python: str, args: str, driver: str, on: bool, argv: list[str]) -> list[str]:
    """`argv`, run after the radio's bias tee is set on or off."""
    key = SOAPY_KEY[driver]
    return [
        python,
        "-m",
        "sdrbox",
        "bias-tee",
        "launch",
        "--args",
        args,
        "--key",
        key,
        "--state",
        "on" if on else "off",
        "--",
        *argv,
    ]


# Cap argv growth even if a catalogue contains far more radios than this job.
MAX_MULTI_BIAS = 64
MAX_SELECTOR_BYTES = 256


def multi_bias(st, radios, config=None) -> list[str]:
    """`--receiver-bias` arguments for `sdrdsp multi`, by exact hardware identity.

    A radio's (or, for the station's own radio, the station's) explicit
    setting is sent as on or off and needs an unambiguous serial. A radio
    with no setting that sdrbox would switch off before a single-radio job
    (`controllable`) is sent as `default`: off unless receivers.toml sets it
    for that receiver. Nothing is ever sent as on that the stations file
    does not ask for, and only receivers the flowgraph opens are touched.
    """
    args: list[str] = []
    defaults: list[str] = []
    for name, radio in radios.items():
        dev, spec = radio.device, radio.spec
        if dev is None or dev.serial.startswith("SIM") or dev.driver not in SOAPY_KEY:
            continue
        on = spec.bias_tee
        if name == st.device and explicit(st, spec):
            on = wanted(st, spec)
        # Off by default is best effort. Explicit settings must be enforced.
        if on is None and (
            not dev.selectable_by_serial or not controllable(dev.driver, dev, spec, config)
        ):
            continue
        if dev.selectable_by_serial:
            target = f"{dev.driver}:serial={dev.serial}"
            if dev.remote:
                target += f",remote={dev.remote}"
            state = "on" if on else "off"
        else:
            # Only the flowgraph knows which other radios its TOML will use.
            # An unidentifiable radio blocks its driver on that node, never
            # an unrelated driver. Do not promote a fallback label to a serial.
            if (
                name == st.device
                or dev.remote != dev.remote.strip()
                or not dev.remote.isprintable()
                or {",", "="}.intersection(dev.remote)
            ):
                raise ValueError(f"multi bias tee needs an unambiguous serial for {name}")
            target = dev.driver + (f":remote={dev.remote}" if dev.remote else "")
            state = "unresolved"
        if len(target.encode()) > MAX_SELECTOR_BYTES:
            if on is None:
                continue
            raise ValueError("multi bias tee receiver list or identifier is too long")
        if on is None:
            if len(defaults) < 3 * MAX_MULTI_BIAS:
                defaults.extend(["--receiver-bias", target, "default"])
            continue
        if len(args) >= 3 * MAX_MULTI_BIAS:
            raise ValueError("multi bias tee receiver list or identifier is too long")
        args.extend(["--receiver-bias", target, state])
    # Explicit settings first; defaults only while there is room under the cap.
    return args + defaults[: max(0, 3 * MAX_MULTI_BIAS - len(args))]


# Stations whose program never opens the radio itself, or not here.
_NO_RADIO = ("openwebrx", "free")


class BiasTee(Extension):
    """Launch hook: before a station starts, set its radio's bias tee as the
    stations file says (on, or off where the radio has one)."""

    name = "bias_tee"

    def __init__(self, manager) -> None:
        self.manager = manager

    def attach(self, manager) -> None:
        manager.launch_hooks.append(self.hook)

    def hook(self, st, resolved, argv: list[str] | None) -> list[str] | None:
        if argv is None or self.manager.settings.demo or st.run in _NO_RADIO:
            return argv
        if st.extra.get("source") is not None:
            return argv  # plays a recording
        dev, spec = resolved.device, resolved.spec
        if dev is None or dev.serial.startswith("SIM"):
            return argv
        driver = dev.driver
        on = wanted(st, spec)
        if why := problem(st, spec, driver):
            raise ValueError(why)
        if st.run == "sdrdsp" and st.extra.get("command") == "multi":
            # Only the flowgraph knows which receivers will actually open.
            # Never energise the primary socket ahead of TOML validation.
            return [*argv, *multi_bias(st, self.manager.resolved, self.manager.config)]
        if driver not in SOAPY_KEY:
            return argv
        if not on and not controllable(driver, dev, spec, self.manager.config):
            return argv
        if driver == "bladerf" and not on:
            return argv  # bladeRF 1 has none; a 2.0 starts with it off
        if not dev.selectable_by_serial:
            raise ValueError(f"bias tee needs an unambiguous serial for {st.device}")
        return launch_argv(sys.executable, dev.soapy_args(), driver, on, argv)


def make_extension(args, config, manager):
    if not hasattr(manager, "launch_hooks"):
        return None
    return BiasTee(manager)


# -- CLI ---------------------------------------------------------------------------


def _target(args: str, key: str) -> Device:
    """Accept only the single, serial-selected Device.soapy_args() form."""
    if len(args.encode()) > MAX_SELECTOR_BYTES:
        raise ValueError("bias tee device selector is too long")
    items = dict(part.split("=", 1) for part in args.split(","))
    driver = items.get("remote:driver", items.get("driver", ""))
    dev = Device(driver, items.get("serial", ""), extra=(("remote", items.get("remote", "")),))
    if SOAPY_KEY.get(driver) != key or not dev.selectable_by_serial or args != dev.soapy_args():
        raise ValueError("bias tee needs the correct driver setting and one unambiguous serial")
    return dev


class _SwitchRefused(RuntimeError):
    """A different receiver, unsupported control or contradictory driver reply."""


def _check_device(sdr: Any, dev: Device, key: str) -> None:
    """Check the opened receiver before applying DC. Some older bindings lack metadata."""
    if dev.driver not in ("airspy", "hackrf"):
        return
    if hasattr(sdr, "getHardwareInfo"):
        serial = dict(sdr.getHardwareInfo()).get("serial", "")
        if serial.lower() != dev.serial.lower():
            raise _SwitchRefused("opened radio serial does not match the selected receiver")
    if hasattr(sdr, "getSettingInfo") and not any(i.key == key for i in sdr.getSettingInfo()):
        raise _SwitchRefused(f"installed {dev.driver} driver does not advertise {key}")


def write_setting(args: str, key: str, value: str, tries: int = 10, wait: float = 0.5) -> str:
    """Retry busy opens only. A driver's reply can be its cached request."""
    dev = _target(args, key)
    import SoapySDR

    last: Exception | None = None
    for _ in range(tries):
        try:
            sdr = SoapySDR.Device(args)
        except RuntimeError as exc:  # busy, or gone for a moment
            last = exc
            time.sleep(wait)
            continue
        try:
            _check_device(sdr, dev, key)
            sdr.writeSetting(key, value)
            try:
                result = sdr.readSetting(key)
            except Exception:
                result = None
            if result in (None, "") and value == "true" and dev.driver in ("airspy", "hackrf"):
                raise _SwitchRefused("driver did not confirm its setting")
            return "" if result is None else str(result)
        finally:
            del sdr
    raise RuntimeError(f"could not open {args}: {last}")


def _feedback(back: str, on: bool) -> str:
    """Distinguish absent feedback from an explicit contradiction, including OFF."""
    if not back:
        return ""
    try:
        reported = parse_flag("driver", back)
    except ValueError:
        raise _SwitchRefused("driver returned an unreadable bias tee setting") from None
    if reported != on:
        raise _SwitchRefused(f"requested {'on' if on else 'off'}, driver reports {back}")
    return "driver setting matches, voltage unmeasured"


def cmd_launch(args, out) -> int:
    on = args.state == "on"
    value = "true" if on else "false"
    try:
        back = write_setting(args.args, args.key, value)
        note = _feedback(back, on)
    except Exception as exc:
        if on or isinstance(exc, _SwitchRefused):
            sys.stderr.write(f"sdrbox bias-tee: {exc}. Stop and check antenna power.\n")
            return 1
        # Preserve the best-effort OFF policy when the radio cannot be opened.
        sys.stderr.write(f"sdrbox bias-tee: could not make sure it is off: {exc}\n")
    else:
        note = note or "request sent, no driver feedback or voltage measurement"
        sys.stderr.write(f"sdrbox bias-tee: {args.key}={value} on {args.args} ({note})\n")
    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        return 0
    return run_program(cmd)


def run_program(cmd: list[str]) -> int:
    """Become `cmd` (POSIX exec), or run it and return its exit code."""
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        if os.name == "posix":
            os.execvp(cmd[0], cmd)  # the supervisor's process becomes the program
            return 127  # not reached
        # Windows has no exec: an emulated one would end this process early
        # and the supervisor would restart a job that still runs.
        return subprocess.call(cmd)
    except FileNotFoundError:
        sys.stderr.write(f"{cmd[0]}: command not found\n")
        return 127


def status_rows(conf, resolved: dict) -> list[list[str]]:
    rows = [["RADIO", "DRIVER", "BIAS TEE", "RADIO SETTING", "STATIONS WITH IT ON"]]
    for name, spec in conf.devices.items():
        r = resolved.get(name)
        driver = (r.device.driver if r and r.device else "") or spec.match.get("driver", "?")
        sup = support(driver)
        have = {"yes": "yes", "some": "some models", "no": "none"}.get(sup.can, "unknown")
        setting = {None: "off (not set)", True: "ON", False: "off"}[spec.bias_tee]
        on = [s.name for s in conf.stations_for(name) if wanted(s, spec)]
        rows.append([name, driver, have, setting, ", ".join(on) or "-"])
    return rows


def cmd_bias(args, out) -> int:
    if args.bias_cmd == "launch":
        return cmd_launch(args, out)
    from . import cli
    from . import config as cfg

    if args.bias_cmd == "info":
        for driver, sup in SUPPORT.items():
            out.write(
                f"{driver}: {sup.can}; {sup.models}; {sup.volts}, {sup.current}"
                + (f"; {sup.note}" if sup.note else "")
                + "\n"
            )
        return 0
    try:
        conf = cfg.load(args.config)
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    if args.bias_cmd == "status":
        found = cli.discover(args, conf)
        cli._table(status_rows(conf, cfg.resolve(conf, found)), out)
        out.write(
            "These are configured requests. No port voltage is measured. "
            "Never enable DC on a shorted antenna. docs/bias-tee.md\n"
        )
        return 0
    # set DEVICE on|off: by hand, on a free radio
    spec = conf.devices.get(args.device)
    if spec is None:
        out.write(f"error: unknown device {args.device!r} (see sdrbox status)\n")
        return 2
    found = cli.discover(args, conf)
    r = cfg.resolve(conf, found)[args.device]
    if r.device is None:
        out.write(f"error: {args.device}: {r.problem}\n")
        return 1
    driver = r.device.driver
    if driver not in SOAPY_KEY:
        out.write(f"error: {args.device}: {support(driver).note}\n")
        return 1
    if args.simulate is not None:
        out.write(f"(simulated) {args.device}: {SOAPY_KEY[driver]}={args.value}\n")
        return 0
    if not r.device.selectable_by_serial or r.device.get("in_use"):
        out.write("error: free the receiver and select it by an unambiguous serial first.\n")
        return 1
    if driver == "rtlsdr" and not controllable(driver, r.device, spec, conf):
        out.write("error: no switchable RTL bias tee identified. See docs/bias-tee.md.\n")
        return 1
    value = "true" if args.value == "on" else "false"
    try:
        back = write_setting(r.device.soapy_args(), SOAPY_KEY[driver], value, tries=1)
        note = _feedback(back, args.value == "on")
        if not note:
            raise RuntimeError("request sent but the driver did not confirm its setting")
    except Exception as exc:
        out.write(f"error: {exc}. Check antenna power before changing connections.\n")
        return 1
    out.write(f"{args.device}: bias tee {args.value} requested ({note})\n")
    if args.value == "on":
        out.write("Power may persist after closing the radio. Switch it off before rewiring.\n")
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser("bias-tee", help="antenna port power (bias tee): status, info, set")
    bsub = p.add_subparsers(dest="bias_cmd", required=True)
    bsub.add_parser(
        "status", help="each radio: has one, its setting, stations using it"
    ).set_defaults(func=cmd_bias)
    bsub.add_parser("info", help="which radios have one, voltage and current").set_defaults(
        func=cmd_bias
    )
    s = bsub.add_parser("set", help="switch it on or off now, on a free radio")
    s.add_argument("device")
    s.add_argument("value", choices=("on", "off"))
    s.set_defaults(func=cmd_bias)
    la = bsub.add_parser("launch", help="(internal) set it, then run a program")
    la.add_argument("--args", required=True, help="SoapySDR device string")
    la.add_argument("--key", required=True, choices=sorted(set(SOAPY_KEY.values())))
    la.add_argument("--state", required=True, choices=("on", "off"))
    la.add_argument("cmd", nargs=argparse.REMAINDER)
    la.set_defaults(func=cmd_bias)
