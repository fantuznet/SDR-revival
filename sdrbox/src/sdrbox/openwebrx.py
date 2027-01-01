"""OpenWebRX+ bridge: give OpenWebRX+ exactly the devices sdrbox assigned to it.

When a `run: openwebrx` station starts or stops, sdrbox writes the `sdrs`
section of OpenWebRX+'s settings for every device currently held by such a
station, then restarts the container (several changes in a row cause one
write and one restart). A restart drops every listener, so the bridge avoids
it where it safely can (issue 116):

- A device taken away from OpenWebRX+ is removed live, through OpenWebRX+'s
  own settings page, when `openwebrx: login:` names an OpenWebRX+ account.
  Listeners on the other devices stay connected.
- A change that only adds devices or bands waits while listeners are
  connected (`openwebrx: hold:`, 10 minutes by default; OpenWebRX+'s public
  /metrics.json gives the count), then writes and restarts once.
- A device that must leave OpenWebRX+ and cannot be removed live is written
  and restarted at once, as before: two programs must never share a radio.

OpenWebRX+ keeps what is set in its web UI in <data_directory>/settings.json
(/var/lib/openwebrx on the host and in the supplied container). Only entries
whose id starts with "sdrbox-" belong to sdrbox. Everything else is kept.

    sdrs:
      sdrbox-airspy:                   one entry per device
        name, type, enabled, device, lfo_offset, bias_tee, ...
        profiles:
          40m: {name, center_freq, samp_rate, start_freq, start_mod, tuning_step}

Field names and types follow OpenWebRX+'s owrx/source/*.py: "rtl_sdr"
takes the serial as `device`, the SoapySDR-based types ("airspy", "hackrf",
"bladerf", ...) take a Soapy string such as "serial=...,xb200=auto", and
`lfo_offset` is added to the centre frequency to tune the radio (SpyVerter:
120 MHz). OpenWebRX+ lets a profile override any device field, so an HF
profile through an upconverter carries its own lfo_offset (and bias_tee for
a SpyVerter) while the VHF/UHF profiles of the same radio tune it directly.

Only bands a radio can really reach are written: its own tuning range, plus
HF when the device declares an upconverter (`upconverter: spyverter` in
stations.yaml; nothing assumes one is fitted). A station lists profile ids,
group names (ham, broadcast, aviation, marine, pmr, ism, satellite, utility)
or `all`; groups and `all` quietly leave out what the radio cannot reach.
"""

from __future__ import annotations

import contextlib
import copy
import http.client
import json
import math
import os
import re
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import biastee, gainmodel, owrxgain
from .config import ConfigError, DeviceSpec, Station, xb200_filter
from .extensions import Extension
from .inventory import AIRSPYHF_RANGES, RTL_V4_RANGE, SDRPLAY_RANGE, Device, blog_v4
from .processio import bounded_run
from .units import format_hz, parse_hz

ID_PREFIX = "sdrbox-"
OWRX_DEEMPHASIS_US = 50  # OpenWebRX+'s own wfm_deemphasis_tau (owrx/config/defaults.py)
DEFAULT_SETTINGS = Path("/var/lib/openwebrx/settings.json")
DOCKER_RESTART = ("docker", "restart", "openwebrx")
# `restart: request`: sdrbox (user sdr, no Docker rights) writes REQUEST_FILE
# and sdrbox-openwebrx-restart.path, installed by the sdrbox package, restarts
# the container as root. The default wherever that unit is installed.
RESTART_REQUEST = ("request",)
REQUEST_FILE = Path("/var/lib/sdrbox/openwebrx-restart")
REQUEST_UNIT = Path("/usr/lib/systemd/system/sdrbox-openwebrx-restart.path")


def default_restart() -> tuple[str, ...]:
    return RESTART_REQUEST if REQUEST_UNIT.exists() else DOCKER_RESTART


DEFAULT_RESTART = DOCKER_RESTART  # kept for callers; see default_restart()
SETTINGS_VERSION = 8  # OpenWebRX+ config version; a new file must carry it
BACKUP_SUFFIX = ".sdrbox-orig"
RESTART_TIMEOUT = 120.0
RESTART_STDOUT_LIMIT = 64 * 1024
RESTART_STDERR_LIMIT = 16 * 1024
RESTART_DETAIL_LIMIT = 4096
MAX_SETTINGS_BYTES = 8 * 1024 * 1024
# systemd restart requests are asynchronous. Allow Docker's normal stop
# timeout and startup, then check once with at most one corrective restart.
VERIFY_DELAY = 15.0
DEFAULT_URL = "http://127.0.0.1:8073"
DEFAULT_HOLD = 600.0  # seconds an additive change may wait for listeners to leave
HOLD_POLL = 20.0  # how often a held change asks OpenWebRX+ for its listener count
GAIN_POLL = 300.0  # how often a new gain looks whether everybody has left
HTTP_TIMEOUT = 5.0
MAX_LOGIN_BYTES = 4096
MAX_METRICS_BYTES = 256 * 1024
MAX_CONTINUITY_EVENTS = 32
MAX_LIVE_REMOVALS = 8
MAX_DEVICE_ID_CHARS = 256
# Written by scripts/lib.sh (openwebrx_bridge_login) for the OpenWebRX+ user
# sdrbox; used when stations.yaml has no `openwebrx: login:`.
DEFAULT_LOGIN_USER = "sdrbox"
DEFAULT_LOGIN_FILE = Path("/etc/sdrbox/openwebrx-login")


# ---------------------------------------------------------------- profiles


@dataclass(frozen=True)
class Profile:
    """A band to listen to. Centre and rate are fitted to each device unless fixed."""

    id: str
    name: str
    low: int
    high: int
    start_freq: int
    start_mod: str
    tuning_step: int
    center: int | None = None  # fixed centre frequency (else fitted)
    rate: int | None = None  # fixed sample rate (else fitted)
    extra: dict[str, Any] = field(default_factory=dict)  # raw OpenWebRX+ profile keys
    group: str = ""  # ham, broadcast, aviation, ... (station `profiles: [ham]`)


def _p(id_, name, low, high, start, mod, step, group) -> Profile:
    return Profile(
        id_, name, parse_hz(low), parse_hz(high), parse_hz(start), mod, step, group=group
    )


# IARU Region 1 band plans (Switzerland HB9, France F) and European
# allocations. Regions add their own (radiosondes, time signals), and in ITU
# Regions 2 and 3 regions/itu2.yaml and itu3.yaml change this list to the plan
# there. Override or add in stations.yaml. Ordered by frequency, which is the order OpenWebRX+
# lists them in. A band with one purpose (APRS, ACARS, DAB+, ADS-B) opens with
# its decoder on. scripts/ci/owrx-profiles.py checks every start_mod against
# the pinned image. The other decoders (FT8, AIS, ...) are picked in the receiver.
_HAM, _BC, _AIR, _SEA, _PMR, _ISM, _SAT, _UTIL = (
    "ham", "broadcast", "aviation", "marine", "pmr", "ism", "satellite", "utility"
)  # fmt: skip
CATALOGUE: dict[str, Profile] = {
    p.id: p
    for p in (
        # HF and below: an RTL-SDR Blog V3 in direct sampling, a HackRF, or a
        # radio behind an upconverter (SpyVerter, Ham It Up).
        _p("2200m", "2200 m", "135.7k", "137.8k", "136k", "usb", 100, _HAM),
        # Solec Kujawski, day and night. The BBC left 198 kHz on 27 June 2026.
        _p("lw", "LW broadcast", "148.5k", "283.5k", "225k", "am", 9000, _BC),
        _p("630m", "630 m", "472k", "479k", "474.2k", "usb", 100, _HAM),
        _p("mw", "MW broadcast", "531k", "1602k", "1000k", "am", 9000, _BC),
        _p("160m", "160 m", "1.81M", "2.0M", "1.84M", "lsb", 500, _HAM),
        _p("120m", "120 m broadcast", "2.3M", "2.495M", "2.4M", "am", 5000, _BC),
        _p("90m", "90 m broadcast", "3.2M", "3.4M", "3.3M", "am", 5000, _BC),
        _p("80m", "80 m", "3.5M", "3.8M", "3.65M", "lsb", 500, _HAM),
        _p("75m", "75 m broadcast", "3.9M", "4.0M", "3.955M", "am", 5000, _BC),
        _p("60m-bc", "60 m broadcast", "4.75M", "4.995M", "4.885M", "am", 5000, _BC),
        _p("60m", "60 m", "5.3515M", "5.3665M", "5.357M", "usb", 500, _HAM),
        _p("49m", "49 m broadcast", "5.9M", "6.2M", "6.07M", "am", 5000, _BC),
        _p("40m", "40 m", "7.0M", "7.2M", "7.1M", "lsb", 500, _HAM),
        _p("41m", "41 m broadcast", "7.2M", "7.45M", "7.3M", "am", 5000, _BC),
        _p("hf-aero", "HF aero / VOLMET 8-11 MHz", "8.8M", "8.96M", "8.957M", "usb", 1000, _AIR),
        _p("31m", "31 m broadcast", "9.4M", "9.9M", "9.6M", "am", 5000, _BC),
        _p("30m", "30 m", "10.1M", "10.15M", "10.136M", "usb", 500, _HAM),
        _p("25m", "25 m broadcast", "11.6M", "12.1M", "11.8M", "am", 5000, _BC),
        _p("22m", "22 m broadcast", "13.57M", "13.87M", "13.7M", "am", 5000, _BC),
        _p("20m", "20 m", "14.0M", "14.35M", "14.2M", "usb", 500, _HAM),
        _p("19m", "19 m broadcast", "15.1M", "15.8M", "15.4M", "am", 5000, _BC),
        _p("16m", "16 m broadcast", "17.48M", "17.9M", "17.7M", "am", 5000, _BC),
        _p("17m", "17 m", "18.068M", "18.168M", "18.13M", "usb", 500, _HAM),
        _p("15m-bc", "15 m broadcast", "18.9M", "19.02M", "18.95M", "am", 5000, _BC),
        _p("15m", "15 m", "21.0M", "21.45M", "21.3M", "usb", 500, _HAM),
        _p("13m", "13 m broadcast", "21.45M", "21.85M", "21.6M", "am", 5000, _BC),
        _p("12m", "12 m", "24.89M", "24.99M", "24.94M", "usb", 500, _HAM),
        _p("11m", "11 m broadcast", "25.67M", "26.1M", "25.8M", "am", 5000, _BC),
        _p("cb", "CB 27 MHz", "26.965M", "27.405M", "27.185M", "am", 10000, _PMR),
        _p("10m", "10 m", "28.0M", "29.7M", "28.5M", "usb", 500, _HAM),
        # VHF and up: every radio here (Airspy from 24 MHz, bladeRF from 300 MHz).
        _p("6m", "6 m", "50.0M", "52.0M", "50.15M", "usb", 500, _HAM),
        _p("4m", "4 m", "70.0M", "70.5M", "70.2M", "usb", 500, _HAM),
        # A window is 10 MHz at most, so FM and the airband come in parts.
        _p("fm-low", "FM broadcast 87.5-96.5", "87.5M", "96.5M", "92.0M", "wfm", 50000, _BC),
        _p("fm", "FM broadcast", "87.5M", "108.0M", "98.0M", "wfm", 50000, _BC),
        _p("fm-high", "FM broadcast 99-108", "99.0M", "108.0M", "104.0M", "wfm", 50000, _BC),
        _p("airband", "Airband", "118.0M", "137.0M", "121.5M", "am", 8330, _AIR),
        _p("airband-high", "Airband 127-136", "127.0M", "136.0M", "132.0M", "am", 8330, _AIR),
        _p(
            "acars", "ACARS / VDL2 131-137 MHz", "131.4M", "137.0M", "131.725M", "acars", 8330, _AIR
        ),
        _p(
            "wxsat",
            "Weather satellites 137 MHz (Meteor-M)",
            "137.0M",
            "138.0M",
            "137.9M",
            "nfm",
            5000,
            _SAT,
        ),
        _p("2m", "2 m", "144.0M", "146.0M", "145.5M", "nfm", 12500, _HAM),
        _p("2m-ssb", "2 m SSB/CW/FT8", "144.0M", "144.4M", "144.3M", "usb", 500, _HAM),
        _p("aprs", "APRS 144.800", "144.79M", "144.81M", "144.8M", "packet", 12500, _HAM),
        _p(
            "2m-sat",
            "2 m satellites / ISS 145.8-146",
            "145.8M",
            "146.0M",
            "145.8M",
            "nfm",
            5000,
            _SAT,
        ),
        _p("marine", "Marine VHF / AIS", "156.0M", "162.025M", "156.8M", "nfm", 25000, _SEA),
        _p("dab", "DAB+ band III", "174.0M", "240.0M", "227.36M", "dab", 1000, _BC),
        _p("70cm", "70 cm", "430.0M", "440.0M", "433.5M", "nfm", 12500, _HAM),
        _p("ism433", "ISM / LPD 433 MHz", "433.05M", "434.79M", "433.92M", "nfm", 25000, _ISM),
        _p("70cm-sat", "70 cm satellites 435-438", "435.0M", "438.0M", "436.5M", "nfm", 5000, _SAT),
        _p(
            "70cm-rpt",
            "70 cm repeaters 438.6-439.4",
            "438.6M",
            "439.4M",
            "439.0M",
            "nfm",
            12500,
            _HAM,
        ),
        _p("pmr446", "PMR446", "446.0M", "446.2M", "446.00625M", "nfm", 12500, _PMR),
        _p("ism868", "SRD / LoRa 868 MHz", "863.0M", "870.0M", "868.3M", "nfm", 25000, _ISM),
        _p("adsb", "ADS-B 1090 MHz", "1089.0M", "1091.0M", "1090.0M", "adsb", 50000, _AIR),
        _p("23cm", "23 cm", "1240M", "1300M", "1297.5M", "nfm", 12500, _HAM),
        _p(
            "lband-wx",
            "L-band weather sats 1690-1710 (dish)",
            "1690M",
            "1710M",
            "1701.3M",
            "nfm",
            10000,
            _SAT,
        ),
        _p(
            "13cm",
            "13 cm / QO-100 uplink 2400-2450",
            "2400M",
            "2450M",
            "2400.25M",
            "usb",
            500,
            _HAM,
        ),
        _p("ism2400", "ISM 2.4 GHz", "2400M", "2483.5M", "2440M", "nfm", 25000, _ISM),
        _p("9cm", "9 cm 3400-3475", "3400M", "3475M", "3400.1M", "usb", 500, _HAM),
        _p("6cm", "6 cm 5650-5850", "5650M", "5850M", "5760.1M", "usb", 500, _HAM),
        _p("ism5800", "ISM 5.8 GHz / FPV video", "5725M", "5875M", "5800M", "wfm", 50000, _ISM),
    )
}
GROUPS = (_HAM, _BC, _AIR, _SEA, _PMR, _ISM, _SAT, _UTIL)
ALL = "all"
# What an HF upconverter passes (SpyVerter: 1 kHz-60 MHz; Ham It Up: ~65 MHz).
# Above this the radio is tuned directly (SpyVerter and Ham It Up both pass
# VHF through when unpowered or switched over; the profile sets bias_tee).
CONVERTER_TOP = 60_000_000
SPYVERTER_LO = 120_000_000


def expand(
    ids: tuple[str, ...] | list[str], profiles: dict[str, Profile]
) -> list[tuple[str, bool]]:
    """A station's profile list as (profile id, named explicitly), in order, no repeats.

    Entries are profile ids, group names or `all` (every known profile, by frequency).
    """
    out: dict[str, bool] = {}
    ordered = sorted(profiles.values(), key=lambda p: (p.low, p.high, p.id))
    for item in ids:
        if item == ALL:
            for prof in ordered:
                out.setdefault(prof.id, False)
        elif item in profiles:
            out[item] = True
        elif item in GROUPS:
            for prof in ordered:
                if prof.group == item:
                    out.setdefault(prof.id, False)
        else:
            out[item] = True  # unknown: render_device reports it
    return list(out.items())


# ---------------------------------------------------------------- devices


@dataclass(frozen=True)
class DeviceType:
    owrx_type: str  # "type" in OpenWebRX+ (module name in owrx/source/)
    # Sample rates that work well, ascending. Capped at 10 MS/s: every client's
    # waterfall is computed from the full stream, which a small box must keep up with.
    rates: tuple[int, ...]
    low: int  # tuning range without converters (Hz)
    high: int
    soapy: bool = True  # device string is a SoapySDR query, else the bare serial
    dc_offset: bool = False  # adds a strong constant at its centre frequency


DEVICE_TYPES: dict[str, DeviceType] = {
    "rtlsdr": DeviceType(
        "rtl_sdr", (1_024_000, 2_048_000, 2_400_000), 24_000_000, 1_766_000_000, False
    ),
    "airspy": DeviceType("airspy", (2_500_000, 10_000_000), 24_000_000, 1_800_000_000),
    "airspyhf": DeviceType(
        "airspyhf",
        (192_000, 384_000, 768_000),
        AIRSPYHF_RANGES[0][0],
        AIRSPYHF_RANGES[1][1],
    ),
    "hackrf": DeviceType(
        "hackrf",
        (2_000_000, 4_000_000, 8_000_000, 10_000_000),
        1_000_000,
        6_000_000_000,
        dc_offset=True,
    ),
    "bladerf": DeviceType(
        "bladerf",
        (2_000_000, 4_000_000, 5_000_000, 10_000_000),
        300_000_000,
        3_800_000_000,
        dc_offset=True,
    ),
    "sdrplay": DeviceType(
        "sdrplay", (2_000_000, 4_000_000, 6_000_000, 8_000_000, 10_000_000), *SDRPLAY_RANGE
    ),
}
AIRSPY_MINI_RATES = (3_000_000, 6_000_000)  # it ignores an R2's rates without a word
# Rates that only some firmware of an HF+ has: a station gets one by its `rate:`.
AIRSPYHF_OTHER_RATES = (256_000, 456_000, 512_000, 650_000, 912_000, 1_024_000, 1_475_000)
# Both the HF+ Dual Port and Discovery have separate HF and VHF tuners.
AIRSPYHF_HF_MAX, AIRSPYHF_VHF_MIN = AIRSPYHF_RANGES[0][1], AIRSPYHF_RANGES[1][0]
RTL_DIRECT = (500_000, 28_800_000)  # RTL-SDR Blog V3 direct sampling (Q branch)
BLADERF_GAIN = 30  # dB, the same start as sdrdsp
# Where the connector's AGC does not do the job. A bladeRF 1 with an FPGA older
# than 0.7.0 refuses it and the connector gives up. SoapyHackRF has none and
# stays at 32 dB, too little for its 8 bits (issue 645). An Airspy's covers LNA
# and mixer and leaves the VGA at 0.
START_GAIN: dict[str, Any] = {
    "bladerf": BLADERF_GAIN,
    "hackrf": gainmodel.hackrf_stages(gainmodel.HACKRF_START),
    "airspy": {"preset": "linearity", "step": 15},
}
# Drivers OpenWebRX+ corrects the crystal of, in whole ppm. For the others,
# and for the rest of a ppm, the bridge moves the tuning (lfo_offset).
PPM_DRIVERS = ("rtlsdr", "sdrplay")
XB200_LOW = 60_000  # bladeRF with the XB-200 transverter
# Options OpenWebRX+ has its own fields for; other device options go into the Soapy string.
OWRX_FIELDS = {"bias_tee", "direct_sampling", "rf_gain", "antenna", "ppm"}
# OpenWebRX+ types with a bias_tee field (owrx/source/*.py): not the bladeRF.
OWRX_BIAS_TEE = ("rtlsdr", "airspy", "hackrf", "sdrplay")


def _truthy(v: Any) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _check_v4(options: dict[str, Any], where: str) -> None:
    if any(str(options.get(k, "0")) != "0" for k in ("direct_sampling", "direct_samp")):
        raise RenderError(
            f"{where}: Blog V4 uses its built-in HF converter. Remove direct sampling."
        )


def _rates(st: Station, driver: str, dtype: DeviceType, warnings: list[str]) -> DeviceType:
    """dtype with the station's `rate:` as its widest view.

    On an Airspy 3M or 6M also says it is a Mini, which cannot be told from an
    R2 while another program holds it. `one_rate: true` gives every band that
    widest view: OpenWebRX+ loses an Airspy for 6 seconds at each change of
    rate (issue 115, docs/airspy-report.md).
    """
    known = dtype.rates
    if driver == "airspy" and st.rate in AIRSPY_MINI_RATES:
        known = AIRSPY_MINI_RATES
    if driver == "airspyhf" and st.rate in AIRSPYHF_OTHER_RATES:
        known = tuple(sorted((*known, st.rate)))
    rates = tuple(r for r in known if not st.rate or r <= st.rate)
    if not rates:
        rates = known[:1]
        warnings.append(
            f"{st.name}: rate {format_hz(st.rate)} is below what OpenWebRX+ can use here, "
            f"taking {format_hz(rates[0])}"
        )
    if _truthy(st.extra.get("one_rate")):
        rates = rates[-1:]
    return replace(dtype, rates=rates)


def _rf_gain(st: Station, driver: str, warnings: list[str]) -> float | str | None:
    """OpenWebRX+'s rf_gain: dB, "STAGE=dB,..." or None for the radio's AGC."""
    stages = st.extra.get("gain_stages")
    if isinstance(stages, dict) and driver not in gainmodel.DRIVERS:
        return _raw_stages(st, stages)
    setting: Any = stages if isinstance(stages, dict) else st.gain
    if setting is None:
        if st.extra.get("gain_mode") == "agc":
            if driver == "hackrf":
                warnings.append(f"{st.name}: a HackRF has no automatic gain, using a fixed one")
            else:
                if driver == "airspy":
                    warnings.append(
                        f"{st.name}: an Airspy's automatic gain leaves its VGA where the last "
                        "program set it (0 after power-up): weak signals may be lost"
                    )
                return None
        setting = START_GAIN.get(driver)
    if driver == "airspyhf" and isinstance(setting, int | float):
        return _hf_stages(setting)
    if driver == "hackrf" and isinstance(setting, int | float):  # the amplifier stays off
        setting = gainmodel.hackrf_stages(setting)
    if driver == "sdrplay" and isinstance(setting, int | float):  # as in sdrdsp/gainenv.py
        return f"IFGR={min(59, max(20, 59 - round(setting)))}"
    if setting is None or (isinstance(setting, int | float) and not _is_step(driver, setting)):
        return setting
    try:
        return _written(driver, setting)
    except gainmodel.GainError as exc:
        raise RenderError(f"station {st.name!r}: gain: {exc}") from None


def _hf_stages(gain: float) -> str:
    """The two stages of an HF+ for one number, as sdrdsp/gainenv.py sets them:
    the preamplifier above 0 dB, the attenuator below. SoapySDR would give a
    negative number to neither."""
    lna = 6 if gain > 0 else 0
    return f"LNA={lna},RF={min(0, max(-48, 6 * round((gain - lna) / 6)))}"


def _written(driver: str, setting: Any) -> float | str:
    """A gain setting as OpenWebRX+ takes it."""
    elements = gainmodel.soapy_elements(driver, setting)
    if driver == "rtlsdr":
        return elements["TUNER"]
    return gainmodel.elements_env(elements)


def _is_step(driver: str, gain: float) -> bool:
    """An Airspy's gain counts the steps of its linearity preset, as in every
    other station. SoapyAirspy would give all of a number to the LNA first."""
    return driver == "airspy" and 0 <= gain < gainmodel.AIRSPY_STEPS


def _raw_stages(st: Station, stages: dict[str, Any]) -> str:
    """gain_stages for a radio sdrbox has no gain model of, as SoapySDR names them."""
    for name, value in stages.items():
        number = isinstance(value, int | float) and not isinstance(value, bool)
        if not re.fullmatch(r"[A-Za-z0-9_]{1,32}", str(name)) or not number:
            raise RenderError(
                f"station {st.name!r}: gain_stages is a mapping like {{IFGR: 40}}, got "
                f"{name!r}: {value!r}"
            )
    return ",".join(f"{k}={v:g}" for k, v in stages.items())


def _ppm(st: Station, spec: DeviceSpec, opts: dict[str, Any]) -> float:
    """The radio's clock error (its `ppm:`, or the older `options: {ppm: }`)."""
    raw = opts.get("ppm", spec.ppm)
    try:
        ppm = float(raw or 0)
    except (TypeError, ValueError):
        ppm = float("nan")
    if not math.isfinite(ppm):
        raise RenderError(f"station {st.name!r}: ppm of {spec.name} is a number, got {raw!r}")
    return ppm


def fit(
    profile: Profile, dtype: DeviceType, *, limits: tuple[int, int] | None = None
) -> tuple[int, int]:
    """(center_freq, samp_rate) for a profile on a device type.

    The smallest good rate whose usable 90 % covers the band; if none does,
    the largest rate, centred on the start frequency but kept inside the band.
    """
    span = profile.high - profile.low
    rate = profile.rate or next((r for r in dtype.rates if r * 0.9 >= span), dtype.rates[-1])
    if profile.center is not None:
        return profile.center, rate
    usable = rate * 0.9
    if span <= usable:
        center = (profile.low + profile.high) / 2
    else:
        center = min(max(profile.start_freq, profile.low + usable / 2), profile.high - usable / 2)
    center = int(round(center / 1000) * 1000)
    if dtype.dc_offset and profile.id in CHANNEL:
        return _channel_beside(profile, dtype, limits) or (center, rate)
    if dtype.dc_offset and profile.id not in DC_NULL:
        return _beside(profile, dtype, center, rate, limits)
    return center, rate


# A radio with a strong DC offset hides the channel at its centre. Put the
# centre outside the band where that fits, else this far from the frequency
# OpenWebRX+ opens on (sdrdsp shifts by the same 250 kHz).
DC_EDGE, DC_SHIFT = 100_000, 250_000
# What OpenWebRX+ cuts out for a decoder of one wide channel (Hz, owrx/modes.py):
# the centre goes beside all of it, at a rate that has room for both.
CHANNEL = {"adsb": 2_400_000}
# A DAB+ ensemble sends nothing on its middle carrier: the offset does no harm there.
DC_NULL = {"dab"}


def _channel_beside(
    profile: Profile, dtype: DeviceType, limits: tuple[int, int] | None
) -> tuple[int, int] | None:
    half = CHANNEL[profile.id] // 2
    for rate in (profile.rate,) if profile.rate else dtype.rates:
        if rate * 0.45 < 2 * half + DC_EDGE:
            continue
        for shift in (half + DC_EDGE, -half - DC_EDGE):
            center = profile.start_freq + shift
            if not limits or limits[0] <= center <= limits[1]:
                return center, rate
    return None


def _beside(
    profile: Profile, dtype: DeviceType, center: int, rate: int, limits: tuple[int, int] | None
) -> tuple[int, int]:
    """A centre that keeps the DC offset away and the same bandwidth of the band in view."""
    low, high, start = profile.low, profile.high, profile.start_freq
    whole = high - low <= rate * 0.9
    half = rate * 0.45
    for c in (high + DC_EDGE, low - DC_EDGE):
        candidate = round(c / 1000) * 1000
        if limits and not limits[0] <= candidate <= limits[1]:
            continue
        if low >= candidate - half and high <= candidate + half:
            return candidate, rate
    if abs(center - start) >= DC_SHIFT:
        return center, rate
    # A rate somebody chose stays: a decoder may need it.
    for r in (rate,) if profile.rate else (r for r in dtype.rates if r >= rate):
        half = r * 0.45
        for shifted in (start + DC_SHIFT, start - DC_SHIFT):
            c = round(shifted / 1000) * 1000
            if limits and not limits[0] <= c <= limits[1]:
                continue
            if (
                (c - half <= low and high <= c + half)
                if whole
                else (low <= c - half and c + half <= high)
            ):
                return c, r
    return center, rate


# ---------------------------------------------------------------- settings


@dataclass(frozen=True)
class BridgeConfig:
    settings: Path = DEFAULT_SETTINGS
    restart: tuple[str, ...] | None = DEFAULT_RESTART
    debounce: float = 2.0
    request_file: Path = REQUEST_FILE
    profiles: dict[str, Profile] = field(default_factory=lambda: dict(CATALOGUE))
    # Built-in profiles that the country does not have: only for a station that names one.
    elsewhere: dict[str, Profile] = field(default_factory=dict)
    url: str = DEFAULT_URL
    hold: float = DEFAULT_HOLD
    login_user: str | None = None
    login_password_file: Path | None = None
    deemphasis_us: int = OWRX_DEEMPHASIS_US  # of broadcast FM, by country
    rbds: bool = False  # the American programme types of RDS, by country

    def profile(self, pid: str) -> Profile | None:
        """What a station means that names this band."""
        return self.profiles.get(pid) or self.elsewhere.get(pid)

    @property
    def restart_text(self) -> str | None:
        return shlex.join(self.restart) if self.restart else None


_PROFILE_ALIASES = {
    "center_freq": "center",
    "samp_rate": "rate",
    "mod": "start_mod",
    "step": "tuning_step",
    "start": "start_freq",
}
_HZ = ("low", "high", "start_freq", "center", "rate")


def _profile(pid: str, raw: Any, base: Profile | None) -> Profile:
    if not isinstance(raw, dict):
        raise ConfigError(f"openwebrx profile {pid!r}: expected a mapping")
    known: dict[str, Any] = {}
    extra: dict[str, Any] = dict(base.extra) if base else {}
    for key, value in raw.items():
        key = _PROFILE_ALIASES.get(str(key), str(key))
        if key in _HZ:
            try:
                known[key] = parse_hz(value)
            except ValueError as exc:
                raise ConfigError(f"openwebrx profile {pid!r}: {key}: {exc}") from None
        elif key in ("name", "start_mod", "group"):
            known[key] = str(value)
        elif key == "tuning_step":
            known[key] = int(value)
        else:
            extra[key] = value
    if base is not None:
        out = replace(base, extra=extra, **known)
    else:
        if "start_freq" not in known or "start_mod" not in known:
            raise ConfigError(f"openwebrx profile {pid!r}: needs start_freq and start_mod")
        if "center" not in known and not ("low" in known and "high" in known):
            raise ConfigError(f"openwebrx profile {pid!r}: needs low and high, or center")
        center = known.get("center")
        half = known.get("rate", 0) // 2
        out = Profile(
            id=pid,
            name=known.get("name", pid),
            low=known.get("low", (center or 0) - half),
            high=known.get("high", (center or 0) + half),
            start_freq=known["start_freq"],
            start_mod=known["start_mod"],
            tuning_step=known.get("tuning_step", 1000),
            center=center,
            rate=known.get("rate"),
            extra=extra,
            group=known.get("group", ""),
        )
    if out.low > out.high:
        raise ConfigError(f"openwebrx profile {pid!r}: low is above high")
    return out


def parse_section(raw: Any, extra_profiles: dict[str, Any] | None = None) -> BridgeConfig:
    """The optional `openwebrx:` section of stations.yaml.

    extra_profiles: profiles from the active regions, added to the built-in
    catalogue before the section's own profiles (which win); None takes a
    built-in profile away."""
    base = dict(CATALOGUE)
    for pid, praw in (extra_profiles or {}).items():
        if praw is None:
            base.pop(str(pid), None)
        else:
            base[str(pid)] = _profile(str(pid), praw, base.get(str(pid)))
    if raw is None:
        user, password_file = _parse_login(_DEFAULT)
        return BridgeConfig(
            restart=default_restart(),
            profiles=base,
            login_user=user,
            login_password_file=password_file,
        )
    if not isinstance(raw, dict):
        raise ConfigError("openwebrx: expected a mapping")
    unknown = set(raw) - {"settings", "restart", "debounce", "profiles", "url", "hold", "login"}
    if unknown:
        raise ConfigError(f"openwebrx: unknown keys {', '.join(sorted(unknown))}")
    restart: tuple[str, ...] | None = default_restart()
    if "restart" in raw:
        value = raw["restart"]
        if not value:
            restart = None
        elif isinstance(value, str) and value.strip() == "request":
            restart = RESTART_REQUEST
        elif isinstance(value, str):
            restart = tuple(shlex.split(value))
        elif isinstance(value, list):
            restart = tuple(str(v) for v in value)
        else:
            raise ConfigError("openwebrx: restart must be a command (string or list) or empty")
    profiles = dict(base)
    for pid, praw in (raw.get("profiles") or {}).items():
        pid = str(pid)
        # One that the country does not have is still a built-in one: the owner wants it.
        profiles[pid] = _profile(pid, praw, profiles.get(pid) or CATALOGUE.get(pid))
    try:
        debounce = float(raw.get("debounce", 2.0))
        if not 0 <= debounce <= threading.TIMEOUT_MAX:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ConfigError("openwebrx: debounce must be a valid non-negative delay") from None
    url = _bridge_url(raw.get("url", DEFAULT_URL))
    user, password_file = _parse_login(raw.get("login", _DEFAULT if url == DEFAULT_URL else False))
    return BridgeConfig(
        settings=Path(str(raw.get("settings", DEFAULT_SETTINGS))).expanduser(),
        restart=restart,
        debounce=debounce,
        profiles=profiles,
        url=url,
        hold=_parse_hold(raw.get("hold", DEFAULT_HOLD)),
        login_user=user,
        login_password_file=password_file,
    )


def _bridge_url(value: Any) -> str:
    """Only the local container. Numeric loopback avoids DNS and URL ambiguity."""
    pattern = r"https?://(?:127\.0\.0\.1|\[::1\])(?::([0-9]{1,5}))?/?"
    match = re.fullmatch(pattern, value) if isinstance(value, str) else None
    if not match or (match[1] and not 1 <= int(match[1]) <= 65535):
        raise ConfigError("openwebrx: url must be a local HTTP(S) origin on 127.0.0.1 or [::1]")
    return value.removesuffix("/")


def _parse_hold(value: Any) -> float:
    """`hold:` 10m, 90s, a number of seconds, or 0/false/"" to never wait."""
    from .scheduler import ScheduleError, parse_duration

    if value in (0, None, False, "", "0", "off", "no"):
        return 0.0
    try:
        secs = parse_duration(value).total_seconds()
    except ScheduleError as exc:
        raise ConfigError(f"openwebrx: hold: {exc}") from None
    if secs > threading.TIMEOUT_MAX:
        raise ConfigError("openwebrx: hold is too long")
    return secs


_DEFAULT = object()


def _parse_login(raw: Any) -> tuple[str | None, Path | None]:
    """`login: {user: sdrbox, password_file: /etc/sdrbox/openwebrx-login}`.

    Not given: the installer's account when its password file exists.
    false or empty: never log in (always restart to remove a radio)."""
    if raw is _DEFAULT:
        if DEFAULT_LOGIN_FILE.exists():
            return DEFAULT_LOGIN_USER, DEFAULT_LOGIN_FILE
        return None, None
    if raw in (None, False, ""):
        return None, None
    if not isinstance(raw, dict) or set(raw) - {"user", "password_file"}:
        raise ConfigError("openwebrx: login must be a mapping with user and password_file")
    user = str(raw.get("user") or "").strip()
    path = str(raw.get("password_file") or "").strip()
    if not user or not path:
        raise ConfigError("openwebrx: login needs both user and password_file")
    if len(user) > 128 or "\0" in path:
        raise ConfigError(
            "openwebrx: login needs a valid password_file and a user of at most 128 characters"
        )
    return user, Path(path).expanduser()


# ---------------------------------------------------------------- rendering


class RenderError(ValueError):
    pass


def device_id(device_name: str) -> str:
    return ID_PREFIX + device_name


def render_device(
    st: Station,
    spec: DeviceSpec,
    dev: Device | None,
    bridge: BridgeConfig,
    gains: owrxgain.BandGains | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """One OpenWebRX+ `sdrs` entry for a station. Returns (entry, warnings).

    gains: the pinned and tuned gains, for bands whose gain nobody wrote down.
    """
    driver = dev.driver if dev else spec.match.get("driver", "")
    serial = dev.serial if dev else spec.match.get("serial", "")
    dtype = DEVICE_TYPES.get(driver)
    if dtype is None:
        raise RenderError(
            f"station {st.name!r}: no OpenWebRX+ type for driver {driver!r} "
            f"(known: {', '.join(sorted(DEVICE_TYPES))})"
        )
    # The bias tee is its own field below (biastee.wanted), never a Soapy device arg.
    opts: dict[str, Any] = biastee.strip_settings({**spec.options})
    if driver == "bladerf" and "xb200" in opts:
        opts["xb200"] = xb200_filter(opts)
    if "direct_sampling" in st.extra:
        opts["direct_sampling"] = st.extra["direct_sampling"]
    bias, bias_set = biastee.wanted(st, spec), biastee.explicit(st, spec)
    warnings: list[str] = []
    dtype = _rates(st, driver, dtype, warnings)
    entry: dict[str, Any] = {
        "name": f"{spec.name} (sdrbox: {st.name})",
        "type": dtype.owrx_type,
        "enabled": True,
    }
    remote = dev.remote if dev else ""
    if remote:
        # A radio on an edge node: OpenWebRX+'s SoapyRemote source.
        entry["type"] = "soapy_remote"
        entry["remote"] = remote
        entry["remote_driver"] = driver
    if bridge.deemphasis_us != OWRX_DEEMPHASIS_US:
        # A device passes its own value on to the demodulator (owrx/dsp.py).
        entry["wfm_deemphasis_tau"] = bridge.deemphasis_us / 1e6
    if bridge.rbds:  # on the same way; its own default is off
        entry["wfm_rds_rbds"] = True
    if dtype.soapy or remote:
        parts = [f"serial={serial}"] if serial else []
        parts += [f"{k}={v}" for k, v in opts.items() if k not in OWRX_FIELDS]
        if remote and driver == "airspy":
            # OpenWebRX+'s remote source has no bias_tee field. SoapyAirspy
            # takes the setting when it opens the radio.
            parts.append(f"biastee={'true' if bias else 'false'}")
        if parts:
            entry["device"] = ",".join(parts)
    elif serial:
        entry["device"] = serial
    if not serial:
        warnings.append(f"{spec.name}: no serial, OpenWebRX+ takes the first {driver} it finds")
    gain = _rf_gain(st, driver, warnings)
    if gain is not None:
        entry["rf_gain"] = gain
    # The LO in front of the radio: only what the device declares counts. A
    # station offset: without one (a SpyVerter left over in an example file)
    # would offer HF bands the radio cannot hear, so it is ignored. A negative
    # offset is a downconverter (dish LNB) and applies to every profile.
    lo = spec.upconverter
    down = 0
    if st.offset < 0:
        down = st.offset
        entry["lfo_offset"] = st.offset
    elif st.offset and not lo:
        warnings.append(
            f"{st.name}: offset {format_hz(st.offset)} ignored, device {spec.name} declares "
            "no upconverter (add 'upconverter: spyverter' to the device if one is fitted)"
        )
    elif st.offset and st.offset != lo:
        warnings.append(
            f"{st.name}: offset {format_hz(st.offset)} differs from device {spec.name}'s "
            f"upconverter {format_hz(lo)}; using the station's"
        )
        lo = st.offset
    if bias and driver not in OWRX_BIAS_TEE:
        raise RenderError(
            f"station {st.name!r}: OpenWebRX+ cannot switch a bias tee on {driver} "
            "(and the bladeRF x115 has none); set bias_tee: false or use an external bias tee"
        )
    if remote:
        if bias and driver != "airspy":
            warnings.append(
                f"{st.name}: OpenWebRX+ cannot switch the bias tee of a {driver} on another "
                "computer: switch it on there"
            )
    elif driver in OWRX_BIAS_TEE and (bias_set or driver in ("airspy", "hackrf")):
        # Written out even when off: a port left powered by an earlier job is switched off.
        entry["bias_tee"] = bias
    spyverter = lo == SPYVERTER_LO and driver == "airspy"
    if bias_set and spyverter and not remote:
        warnings.append(
            f"{st.name}: bias_tee: {'true' if bias else 'false'} is used on every band; "
            "without it sdrbox powers the SpyVerter on HF only and lets VHF through unpowered"
        )
    if "antenna" in opts:
        entry["antenna"] = opts["antenna"]
    ppm = _ppm(st, spec, opts)
    if driver in PPM_DRIVERS and round(ppm):
        entry["ppm"] = round(ppm)  # OpenWebRX+ takes whole ppm
        ppm -= entry["ppm"]

    low, high = dtype.low, dtype.high
    v4 = blog_v4(dev or spec.match)
    if v4:
        low, high = RTL_V4_RANGE
        _check_v4(opts, st.name)
    direct = int(opts.get("direct_sampling", 0) or 0) if driver == "rtlsdr" else 0
    if driver == "bladerf" and opts.get("xb200", "disabled") != "disabled":
        low = XB200_LOW
    profiles: dict[str, Any] = {}
    skipped: list[str] = []
    for pid, named in expand(st.profiles, bridge.profiles):
        prof = bridge.profile(pid)
        if prof is not None and pid not in bridge.profiles:
            warnings.append(
                f"{st.name}: this country has no {prof.name} (docs/regions.md); the profile "
                f"{pid!r} is kept as the station names it"
            )
        if prof is None:
            raise RenderError(
                f"station {st.name!r}: unknown profile {pid!r} "
                f"(known: {', '.join(sorted(bridge.profiles))}, groups "
                f"{', '.join(GROUPS)} or all; add it under openwebrx: profiles:)"
            )
        converted = bool(lo) and not down and prof.high <= CONVERTER_TOP
        offset = lo if converted else down
        center, rate = fit(prof, dtype, limits=(low - offset, high - offset))
        out: dict[str, Any] = {
            "name": prof.name,
            "center_freq": center,
            "samp_rate": rate,
            "start_freq": prof.start_freq,
            "start_mod": prof.start_mod,
            "tuning_step": prof.tuning_step,
        }
        tuned = center + offset
        if lo and not down:
            # Every profile says whether it goes through the converter, so
            # switching bands in OpenWebRX+ switches the LO with it.
            out["lfo_offset"] = lo if converted else 0
            if spyverter and not bias_set and not remote:
                # The SpyVerter runs from the Airspy's bias tee and passes VHF
                # straight through when unpowered. A bias_tee: in the stations
                # file wins (an LNA in front needs it on every band).
                out["bias_tee"] = converted
            if spyverter and remote and converted != bias:
                if named:
                    skipped.append(
                        f"profile {pid!r} needs the SpyVerter {'on' if converted else 'off'}, which "
                        "OpenWebRX+ cannot switch on another computer (bias_tee: true receives "
                        "HF only, false everything above it)"
                    )
                continue
        if ppm:
            # On every band: a field one band lacks reaches the connector as "None".
            out["lfo_offset"] = offset - round(tuned * ppm / 1e6)
        in_gap = False
        if driver == "airspyhf" or v4:
            # Check the actual tuner centre after conversion, ppm correction
            # and any explicit OpenWebRX+ profile override.
            shift = prof.extra.get("lfo_offset", out.get("lfo_offset", offset))
            try:
                tuned = center + int(shift)
            except (TypeError, ValueError, OverflowError):
                raise RenderError(f"{st.name}/{pid}: lfo_offset must be in Hz") from None
            in_gap = driver == "airspyhf" and AIRSPYHF_HF_MAX < tuned < AIRSPYHF_VHF_MIN
        sampled = RTL_DIRECT[0] <= center <= RTL_DIRECT[1] and not converted and not down
        if direct and sampled and not remote:
            out["direct_sampling"] = direct
        elif in_gap or not low <= tuned <= high:
            if not named:
                continue  # a group or `all`: only what this radio reaches
            hint = ""
            coverage = f"{format_hz(low)}-{format_hz(high)}"
            if driver == "airspy" and not lo:
                hint = " (HF needs a SpyVerter: 'upconverter: spyverter' on the device)"
            elif driver == "airspyhf":
                coverage = (
                    f"{format_hz(low)}-{format_hz(AIRSPYHF_HF_MAX)} and "
                    f"{format_hz(AIRSPYHF_VHF_MIN)}-{format_hz(high)}"
                )
            elif driver == "rtlsdr" and direct and remote:
                hint = " (OpenWebRX+ cannot switch direct sampling over the network)"
            elif driver == "rtlsdr" and not v4:
                hint = " (RTL-SDR Blog V3 HF: device option direct_sampling: 2)"
            elif driver == "bladerf":
                hint = " (below 300 MHz needs the XB-200: device option xb200: auto)"
            # Rounding a corrected centre to 31 or 64 MHz can hide why it failed.
            frequency = f"{tuned} Hz" if in_gap else format_hz(tuned)
            skipped.append(
                f"profile {pid!r} tunes {driver} to {frequency}, outside {coverage}{hint}"
            )
            continue
        if not center - rate / 2 <= prof.start_freq <= center + rate / 2:
            warnings.append(
                f"{st.name}/{pid}: start frequency {format_hz(prof.start_freq)} is outside "
                f"the {format_hz(rate)} wide window"
            )
        if gains is not None and dev is not None and not owrxgain.owner_decides(st):
            path = gainmodel.path_tag(offset, biastee.radio_settings(st, spec, driver))
            where = ((prof.low + prof.high) / 2, prof.start_freq)
            start = START_GAIN.get(driver)
            if driver == "hackrf":  # less on the FM band
                view = gainmodel.hackrf_start(tuned - rate / 2, tuned + rate / 2)
                start = gainmodel.hackrf_stages(view)
            best = gains.setting(dev.key, driver, where, path, rate, start)
            if best is None and start != START_GAIN.get(driver):
                best = start
            if best is not None:
                out["rf_gain"] = _written(driver, best)
        if v4:
            _check_v4(prof.extra, f"{st.name}/{pid}")
        out.update(prof.extra)
        profiles[pid] = out
    if not profiles:
        why = "; ".join(skipped) or "no profile is within its tuning range"
        raise RenderError(f"station {st.name!r}: {why}")
    warnings += [f"{st.name}: {msg}, left out" for msg in skipped]
    entry["profiles"] = profiles
    return entry, warnings


def reachable(st: Station, spec: DeviceSpec, bridge: BridgeConfig) -> list[Profile]:
    """The profiles of an openwebrx station that its radio really gets (raises RenderError)."""
    entry, _ = render_device(st, spec, None, bridge)
    return [prof for pid in entry["profiles"] if (prof := bridge.profile(pid))]


def render(
    assigned: list[tuple[Station, DeviceSpec, Device | None]],
    bridge: BridgeConfig,
    gains: owrxgain.BandGains | None = None,
) -> tuple[dict[str, Any], list[str], list[str]]:
    """sdrbox's part of `sdrs` for the assigned stations: (sdrs, errors, warnings).

    A station that cannot be rendered is left out and reported; the others
    are still written, so one bad profile does not take every device away.
    """
    sdrs: dict[str, Any] = {}
    errors: list[str] = []
    warnings: list[str] = []
    for st, spec, dev in assigned:
        try:
            entry, warn = render_device(st, spec, dev, bridge, gains)
        except RenderError as exc:
            errors.append(str(exc))
            continue
        sdrs[device_id(spec.name)] = entry
        warnings += warn
    return sdrs, errors, warnings


def merge(existing: dict[str, Any], owned: dict[str, Any]) -> dict[str, Any]:
    """existing settings with sdrbox's devices replaced; nothing else is touched."""
    out = copy.deepcopy(existing)
    out.setdefault("version", SETTINGS_VERSION)
    sdrs = out.get("sdrs")
    if not isinstance(sdrs, dict):
        sdrs = {}
    kept = {k: v for k, v in sdrs.items() if not str(k).startswith(ID_PREFIX)}
    out["sdrs"] = {**kept, **copy.deepcopy(owned)}
    return out


def _contents(path: Path) -> bytes | None:
    try:
        with path.open("rb") as fh:
            content = fh.read(MAX_SETTINGS_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(content) > MAX_SETTINGS_BYTES:
        raise RenderError(f"{path}: settings exceed {MAX_SETTINGS_BYTES} bytes")
    return content


def _parse_settings(path: Path, content: bytes | None) -> dict[str, Any]:
    if content is None:
        return {}
    try:
        data = json.loads(content)
    except (ValueError, RecursionError) as exc:
        raise RenderError(f"{path}: not valid JSON ({exc}); not touching it") from None
    if not isinstance(data, dict):
        raise RenderError(f"{path}: expected a JSON object; not touching it")
    return data


def read_settings(path: Path) -> dict[str, Any]:
    return _parse_settings(path, _contents(path))


class _ConcurrentEdit(RenderError):
    pass


def write_settings(path: Path, data: dict[str, Any], *, merge_devices: bool = False) -> bool:
    """Atomically write settings if they changed. Keeps one backup of the original.

    With merge_devices, data contains the bridge's devices only. Re-read
    settings before publishing so we can retry a competing save from scratch.
    Returns True when the file changed.
    """
    existing = _contents(path)
    if merge_devices:
        current = _parse_settings(path, existing)
        data = merge(current, data)
        if data == current:  # Ignore formatting changes from the OpenWebRX+ UI.
            return False

    text = bytearray()
    for part in json.JSONEncoder(indent=4).iterencode(data):
        chunk = part.encode()
        if len(text) + len(chunk) + 1 > MAX_SETTINGS_BYTES:
            raise RenderError(f"{path}: merged settings exceed {MAX_SETTINGS_BYTES} bytes")
        text.extend(chunk)
    text.extend(b"\n")
    if text == existing:
        return False
    old = path.stat() if existing is not None else None
    if not path.parent.is_dir():
        raise RenderError(
            f"{path.parent} does not exist: start OpenWebRX+ with openwebrx/docker-compose.yml "
            "(it uses /var/lib/openwebrx) or point openwebrx: settings: at its data folder"
        )
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    if existing is not None and not backup.exists():
        # Save the exact bounded snapshot with restrictive permissions even
        # when the service's umask would grant other readers access.
        fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as saved:
                saved.write(existing)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                backup.unlink()
            raise
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if old is not None:
            os.chmod(tmp, old.st_mode & 0o7777)
            with contextlib.suppress(PermissionError):
                os.chown(tmp, old.st_uid, old.st_gid)
        if _contents(path) != existing:
            raise _ConcurrentEdit(f"{path} changed while merging. Retry Sync now after saving.")
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    return True


# ---------------------------------------------------------------- the bridge


Runner = Any  # (argv, timeout) -> (return code, bounded diagnostic)


def _restart_detail(text: str, maximum: int = RESTART_DETAIL_LIMIT) -> str:
    """Return the last diagnostic line without amplifying status/feed data."""
    line = text.strip().splitlines()[-1] if text.strip() else ""
    raw = line.encode("utf-8", "replace")
    if len(raw) <= maximum:
        return line
    marker = b"[truncated] "
    return (marker + raw[-(maximum - len(marker)) :]).decode("utf-8", "replace")


def run_restart(argv, timeout: float = RESTART_TIMEOUT) -> tuple[int, str]:
    """Run the restart command within strict time and diagnostic budgets."""
    try:
        result = bounded_run(
            argv,
            timeout,
            stdout_limit=RESTART_STDOUT_LIMIT,
            stderr_limit=RESTART_STDERR_LIMIT,
        )
    except OSError as exc:
        return 127, _restart_detail(f"cannot run {argv[0]}: {exc}")
    if result.error:
        return (124 if result.timed_out else 125), _restart_detail(result.error)
    diagnostic = _restart_detail(result.stdout + result.stderr)
    return result.returncode, diagnostic or f"exit {result.returncode}"


class OwrxClient:
    """What the bridge asks a running OpenWebRX+ over HTTP.

    listeners(): the public /metrics.json counter openwebrx.users.
    remove(): the same request as Settings > SDR devices > Remove device in the
    web UI (GET /settings/deletesdr/<id> behind a login session). OpenWebRX+
    shuts that source down in memory and saves settings.json itself; the other
    devices and their listeners are not touched (owrx/controllers/settings/sdr.py
    and owrx/sdr.py, MappedSdrSources). There is no JSON API for this.
    """

    def __init__(self, bridge: BridgeConfig, timeout: float = HTTP_TIMEOUT):
        self.url = _bridge_url(bridge.url)
        self.user = bridge.login_user
        self.password_file = bridge.login_password_file
        self.timeout = timeout

    @property
    def can_remove(self) -> bool:
        return bool(self.user and self.password_file)

    def _open(
        self, path: str, deadline: float, data: bytes | None = None, cookie: str | None = None
    ):
        # One direct request, no proxies or redirects. Only metrics need a body.
        url = urllib.parse.urlsplit(self.url)
        conn_type = (
            http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        headers = {"Connection": "close"}
        if data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if cookie:
            headers["Cookie"] = cookie
        with contextlib.closing(conn_type(url.hostname, url.port, timeout=remaining)) as conn:
            conn.connect()
            conn.auto_open = 0  # never retry a request after the deadline
            sock = conn.sock

            def abort():
                # A per-read timeout alone would allow a trickle to hold the sync open.
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            timer = threading.Timer(remaining, abort)
            timer.daemon = True
            timer.start()
            try:
                conn.request(
                    "POST" if data is not None else "GET", path, body=data, headers=headers
                )
                with conn.getresponse() as response:
                    body = response.read(MAX_METRICS_BYTES + 1) if path == "/metrics.json" else b""
                    if len(body) > MAX_METRICS_BYTES:
                        raise ValueError("OpenWebRX+ metrics are too large")
                    if time.monotonic() >= deadline:
                        raise TimeoutError
                    return response.status, response.headers, body
            finally:
                timer.cancel()
                timer.join()

    def listeners(self) -> int | None:
        """Connected listeners, or None when OpenWebRX+ does not answer."""
        try:
            code, _headers, body = self._open("/metrics.json", time.monotonic() + self.timeout)
            if code != 200:
                return None
            users = json.loads(body)["openwebrx"]["users"]
        except (
            OSError,
            http.client.HTTPException,
            ValueError,
            KeyError,
            TypeError,
            RecursionError,
        ):
            return None
        return users if type(users) is int and 0 <= users < 2**31 else None

    def _login(self, deadline: float) -> str:
        assert self.user and self.password_file
        try:
            fd = os.open(self.password_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as secret:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                    raise RenderError("OpenWebRX+ password requires a private regular file (0600)")
                raw = secret.read(MAX_LOGIN_BYTES + 1)
                if len(raw) > MAX_LOGIN_BYTES or not raw.strip():
                    raise RenderError("OpenWebRX+ password file is empty or too large")
                password = raw.decode("utf-8").strip()
        except (OSError, UnicodeError):
            raise RenderError("cannot read the OpenWebRX+ password file") from None
        data = urllib.parse.urlencode({"user": self.user, "password": password}).encode()
        _code, headers, _ = self._open("/login", deadline, data=data)
        for header in headers.get_all("Set-Cookie") or []:
            name, _, rest = header.partition("=")
            value = rest.split(";", 1)[0]
            if name.strip() == "owrx-session" and value:
                return f"owrx-session={value}"
        raise RenderError(
            f"OpenWebRX+ refused the login of user {self.user!r} (wrong password, disabled "
            "user, or a password change is pending)"
        )

    def remove(
        self, ids: list[str], *, current: Callable[[], bool] | None = None
    ) -> tuple[bool, str]:
        """Remove devices live. (ok, detail); ok False leaves the rest to a restart."""
        if not self.can_remove:
            return False, "no openwebrx: login configured"
        if len(ids) > MAX_LIVE_REMOVALS or any(len(dev) > MAX_DEVICE_ID_CHARS for dev in ids):
            return False, "device list exceeds live removal limits"
        deadline = time.monotonic() + self.timeout
        cookie = None
        try:
            cookie = self._login(deadline)
            for dev in ids:
                if current and not current():
                    return False, "bridge stopped"
                code, headers, _ = self._open(
                    "/settings/deletesdr/" + urllib.parse.quote(dev, safe=""),
                    deadline,
                    cookie=cookie,
                )
                where = headers.get("Location", "") or ""
                if code == 404:
                    continue  # already gone
                if code not in (301, 302, 303) or "login" in where:
                    return False, f"removing {dev} failed (HTTP {code})"
        except RenderError as exc:
            return False, str(exc)
        except (OSError, http.client.HTTPException, ValueError):
            return False, f"OpenWebRX+ at {self.url} did not answer"
        finally:
            if cookie:
                with contextlib.suppress(OSError, http.client.HTTPException, ValueError):
                    self._open("/logout", deadline, cookie=cookie)
        return True, "removed live: " + ", ".join(ids)


def leaving(current: dict[str, Any], owned: dict[str, Any]) -> list[str]:
    """sdrbox devices OpenWebRX+ has now that must leave it right away.

    Gone from the assignment, or pointing at another radio (type or device
    string changed). Band or option changes on the same radio are not here:
    they can wait for listeners to leave."""
    sdrs = current.get("sdrs")
    if not isinstance(sdrs, dict):
        return []
    out = []
    for key, entry in sdrs.items():
        if not str(key).startswith(ID_PREFIX):
            continue
        new = owned.get(key)
        moved = (
            isinstance(entry, dict) and any(entry.get(k) != new.get(k) for k in ("type", "device"))
            if new is not None
            else False
        )
        if new is None or moved:
            out.append(str(key))
            if len(out) > MAX_LIVE_REMOVALS:
                break  # enough to select the ordinary write + restart path
    return out


class Bridge(Extension):
    name = "openwebrx"
    script = "openwebrx.js"

    def __init__(
        self,
        config,
        manager,
        bridge: BridgeConfig,
        runner: Runner = run_restart,
        client: OwrxClient | None = None,
        gains: owrxgain.BandGains | None = None,
    ):
        self.config = config
        self.manager = manager
        self.bridge = bridge
        self.runner = runner
        self.client = client if client is not None else OwrxClient(bridge)
        self.gains = gains
        self.gains_waiting = False
        self.gains_by_hand: list[str] = []
        self.held: dict[str, Any] | None = None
        self._hold_started = 0.0
        self.last_live: dict[str, Any] | None = None
        self._lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._event_lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=MAX_CONTINUITY_EVENTS)
        self._event_number = 0
        self._started_at = time.monotonic()
        self._timers: dict[str, threading.Timer] = {}
        self._generation = 0
        self._active = False
        self.last_sync: float | None = None
        self.last_write: float | None = None
        self.last_restart: dict[str, Any] | None = None
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.devices: list[dict[str, Any]] = []
        self.syncs = 0

    def _record(self, event: str, listeners: int | None = None) -> None:
        # Only bridge decisions and counts. Never copy the full status, device
        # IDs, commands, credentials, URLs, or restart output into a report.
        with self._event_lock:
            self._event_number += 1
            self._events.append(
                {
                    "sequence": self._event_number,
                    "elapsed_ms": round((time.monotonic() - self._started_at) * 1000),
                    "event": event,
                    "listeners": listeners,
                }
            )

    def continuity(self) -> dict[str, Any]:
        """A bounded, read-only record of bridge actions, independent of live audio."""
        with self._event_lock:
            return {
                "schema": 1,
                "demo": bool(self.manager.settings.demo),
                "live_removal_configured": self.client.can_remove,
                "hold_seconds": self.bridge.hold,
                "truncated": self._event_number > len(self._events),
                "events": list(self._events),
            }

    # -- events ------------------------------------------------------------
    def attach(self, manager) -> None:
        manager.subscribe("started", self._on_change)
        manager.subscribe("stopped", self._on_change)
        manager.subscribe("reloaded", self._on_reload)
        manager.subscribe("gains", self._on_gains)

    def _on_reload(self, config) -> None:
        # Reloaded stations may have been renamed or reassigned. Keep the
        # service's settings path, restart command, URL and login fixed until
        # next launch; bands and the hold time follow the file.
        section = section_for(config)
        with self._lock:
            self.config = config
            self.bridge = replace(
                self.bridge,
                profiles=section.profiles,
                elsewhere=section.elsewhere,
                hold=section.hold,
                deemphasis_us=section.deemphasis_us,
                rbds=section.rbds,
            )
            if self._active:
                self._arm(self.bridge.debounce, "sync")

    def _on_change(self, station: str, **_kw) -> None:
        st = self.config.stations.get(station)
        if st is not None and st.run == "openwebrx":
            self.schedule()

    def _on_gains(self, device: str) -> None:
        """A gain was pinned, tuned or forgotten."""
        if any(st.device == device for st, _spec, _dev in self.assigned()):
            self.schedule()

    def _cancel(self, slot: str) -> None:
        if timer := self._timers.pop(slot, None):
            timer.cancel()

    def _arm(self, delay: float, stage: str) -> None:
        """One debounce and one post-write check. Only a write replaces a check."""
        slot = "sync" if stage == "sync" else "check"
        self._cancel(slot)
        timer = threading.Timer(delay, self._timed_sync, args=(slot, stage))
        timer.daemon = True
        self._timers[slot] = timer
        timer.start()

    def schedule(self) -> None:
        """Sync after a quiet interval, once startup has finished assigning radios."""
        with self._lock:
            if self._active:
                self._arm(self.bridge.debounce, "sync")

    def _timed_sync(self, slot: str, stage: str) -> None:
        with self._lock:
            if self._timers.get(slot) is not threading.current_thread():
                return
            if (slot == "check" and self.pending) or not self._sync_lock.acquire(blocking=False):
                # Don't let a check bypass a pending debounce or queue workers
                # behind a slow restart.
                self._arm(0.5, stage)
                return
            generation = self._generation
        try:
            self._sync(stage, generation)
        finally:
            with self._lock:
                if self._timers.get(slot) is threading.current_thread():
                    del self._timers[slot]
                self._sync_lock.release()

    @property
    def pending(self) -> bool:
        return "sync" in self._timers

    # -- work --------------------------------------------------------------
    def assigned(self) -> list[tuple[Station, DeviceSpec, Device | None]]:
        """openwebrx stations holding their device right now."""
        jobs = self.manager.supervisor.jobs()
        out = []
        for st in self.config.stations.values():
            job = jobs.get(st.name)
            if st.run != "openwebrx" or job is None or job.state != "held":
                continue
            r = self.manager.resolved.get(st.device)
            if r is not None:
                out.append((st, r.spec, r.device))
        return out

    def _merge_devices(self, sdrs: dict[str, Any], stage: str) -> bool:
        path = self.bridge.settings
        if stage == "confirm":
            # The one permitted repair already ran. Never restart in a loop.
            current = read_settings(path)
            if merge(current, sdrs) != current:
                raise RenderError("Device list changed again. Finish editing and press Sync now.")
            return False
        try:
            return write_settings(path, sdrs, merge_devices=True)
        except _ConcurrentEdit:
            # The administrator saved during the atomic write. Merge again
            # from the latest file, with only one retry per synchronization.
            return write_settings(path, sdrs, merge_devices=True)

    def sync(self) -> dict[str, Any]:
        """Explicit Sync now consumes a queued debounce and checks current assignments.

        It applies a held change at once, even with listeners connected."""
        if not self._sync_lock.acquire(blocking=False):
            return {"busy": True, "changed": False, **self.status()}
        try:
            with self._lock:
                self._cancel("sync")
                generation = self._generation
            return self._sync("now", generation)
        finally:
            self._sync_lock.release()

    def _owns_sync(self, stage: str, generation: int) -> bool:
        """Under _lock, a newer station event supersedes even Sync now or a check."""
        owner = threading.current_thread() if stage == "sync" else None
        return generation == self._generation and self._timers.get("sync") is owner

    def _remove_live(self, sdrs: dict[str, Any], stage: str, generation: int) -> None:
        """Take devices away from a running OpenWebRX+ without a restart."""
        current = read_settings(self.bridge.settings)
        gone = leaving(current, sdrs)
        if not gone or not self.client.can_remove:
            return

        def current_assignment():
            with self._lock:
                return self._owns_sync(stage, generation)

        # _sync_lock serializes bridge operations. Keep stop() and event handlers
        # responsive while a slow server answers, and recheck before each removal.
        if not current_assignment():
            return
        ok, detail = self.client.remove(gone, current=current_assignment)
        with self._lock:
            if not self._owns_sync(stage, generation):
                return
            self._record("live_request_ok" if ok else "live_request_failed")
            self.last_live = {
                "time": time.time(),
                "ok": ok,
                "detail": detail,
                "devices": [dev[:MAX_DEVICE_ID_CHARS] for dev in gone[:MAX_LIVE_REMOVALS]],
            }
        if not ok:
            self.manager.feed.append(
                {
                    "station": "openwebrx",
                    "received": time.time(),
                    "data": {"error": f"live removal failed, restarting instead: {detail}"},
                }
            )

    def _settle_gains(
        self, assigned: list[tuple[Station, DeviceSpec, Device | None]], sdrs: dict[str, Any],
        warnings: list[str], stage: str,
    ) -> dict[str, Any]:  # fmt: skip
        """Keep gains set by hand, and let a new gain alone never restart
        OpenWebRX+ while somebody listens: only Sync now does that."""
        gains = self.gains
        if gains is None:
            return sdrs
        current = read_settings(self.bridge.settings)
        skip = {device_id(spec.name) for st, spec, _ in assigned if owrxgain.owner_decides(st)}
        fixed = {pid for pid, prof in self.bridge.profiles.items() if "rf_gain" in prof.extra}
        settled = owrxgain.settle(current, sdrs, gains.noted(), skip, fixed)
        out = settled.sdrs
        same = merge(current, out) == current
        waiting = False
        if not same and stage in ("sync", "verify") and self.bridge.restart:
            kept = owrxgain.as_they_are(current, out, skip, fixed)
            if merge(current, kept) == current and self.client.listeners() != 0:
                out, waiting = kept, True
        try:
            gains.note(settled, written=same)
        except OSError as exc:
            # Without the note our own gains would look like somebody's choice.
            warnings.append(f"cannot note the bands' gains in {gains.store.path}: {exc}")
            out = render(assigned, self.bridge)[0]
        names = {device_id(spec.name): spec.name for _st, spec, _dev in assigned}
        by_hand = [
            f"{names[dev]}: {self.bridge.profiles[key].name if key else 'every band'}"
            for dev, values in settled.hand.items()
            for key in values
            if dev in names and (not key or key in self.bridge.profiles)
        ]
        with self._lock:
            self.gains_waiting, self.gains_by_hand = waiting, sorted(by_hand)
            self._cancel("gains")
            if waiting and self._active:
                timer = threading.Timer(GAIN_POLL, self.schedule)
                timer.daemon = True
                self._timers["gains"] = timer
                timer.start()
        return out

    def _release_hold(self, reason: str) -> None:
        if self.held:
            self._record(reason)
            self.held = None

    def _poll_listeners(
        self, sdrs: dict[str, Any], stage: str, generation: int
    ) -> tuple[float, int | None] | None:
        """Collect the start time and count for an additive change without changing the hold."""
        if stage != "sync" or not self.bridge.restart or self.bridge.hold <= 0:
            return None
        current = read_settings(self.bridge.settings)
        if merge(current, sdrs) == current or leaving(current, sdrs):
            return None  # nothing to do, or a radio must leave now
        with self._lock:
            if not self._owns_sync(stage, generation):
                return None
        started = self._hold_started if self.held else time.monotonic()
        if time.monotonic() - started >= self.bridge.hold:
            return started, None
        return started, self.client.listeners()

    def _should_hold(self, started: float, users: int | None) -> bool:
        """Apply a current poll under _lock, including time spent waiting for metrics."""
        self._hold_started = started
        if time.monotonic() - self._hold_started >= self.bridge.hold:
            self._release_hold("hold_expired")
            return False
        if users == 0:
            self._release_hold("listeners_left")
            return False
        if users is None:
            if not self.held:
                # An offline service may need a restart to become reachable.
                self._record("metrics_unavailable")
                return False
            # A missed poll cannot tell us that the last known listener left.
            if not self.held["stale"]:
                self._record("metrics_lost")
        elif not self.held:
            self._record("hold_started", users)
        elif self.held["stale"]:
            self._record("metrics_restored", users)
        since = (
            self.held["since"]
            if self.held
            else time.time() - (time.monotonic() - self._hold_started)
        )
        self.held = {
            "since": since,
            "until": since + self.bridge.hold,
            "listeners": users if users is not None else self.held["listeners"],
            "stale": users is None,
        }
        return True

    def _sync(self, stage: str, generation: int) -> dict[str, Any]:
        self.syncs += 1
        assigned = self.assigned()
        sdrs, errors, warnings = render(assigned, self.bridge, self.gains)
        changed = False
        folder = self.bridge.settings.parent
        if not folder.is_dir() and not sdrs:
            # OpenWebRX+ not set up (yet) and nothing to give it: not an error.
            warnings.append(
                f"{folder} does not exist: OpenWebRX+ is not set up here "
                "(openwebrx/docker-compose.yml creates it)"
            )
        else:
            try:
                sdrs = self._settle_gains(assigned, sdrs, warnings, stage)
                if stage != "confirm":
                    self._remove_live(sdrs, stage, generation)
                poll = self._poll_listeners(sdrs, stage, generation)
                # Commit the hold decision and settings only for the assignment
                # that still owns the sync, even when no metrics were needed.
                with self._lock:
                    if not self._owns_sync(stage, generation):
                        if self._timers.get("check") is threading.current_thread():
                            self._arm(0.5, stage)  # keep a check across a no-op reload
                        return {"changed": False, **self.status()}
                    if poll is None:
                        self._release_hold(
                            "hold_overridden" if stage == "now" else "hold_cancelled"
                        )
                    elif self._should_hold(*poll):
                        left = self._hold_started + self.bridge.hold - time.monotonic()
                        self._arm(max(0, min(HOLD_POLL, left)), "sync")
                        self.last_sync = time.time()
                        self.errors, self.warnings = errors, warnings
                        return {"changed": False, **self.status()}
                    changed = self._merge_devices(sdrs, stage)
            except PermissionError as exc:
                errors.append(
                    f"cannot write {self.bridge.settings}: {exc}. The folder must be "
                    "writable by group plugdev: sudo chgrp plugdev "
                    f"{folder} && sudo chmod 2775 {folder}"
                )
            except (RenderError, OSError, RecursionError) as exc:
                errors.append(f"cannot write {self.bridge.settings}: {exc}")
        now = time.time()
        self.last_sync = now
        if changed:
            self.last_write = now
            with self._lock:
                if generation != self._generation:
                    return {"changed": True, **self.status()}
                self._cancel("check")
            self._restart()
            result = self.last_restart["ok"]
            if result is not None:
                success = (
                    "restart_requested"
                    if self.bridge.restart == RESTART_REQUEST
                    else "restart_command_ok"
                )
                self._record(success if result else "restart_failed")
            with self._lock:
                if self._active and generation == self._generation and self.last_restart["ok"]:
                    self._arm(VERIFY_DELAY, "confirm" if stage == "verify" else "verify")
        self.errors, self.warnings = errors, warnings
        self.devices = [
            {
                "id": device_id(spec.name),
                "device": spec.name,
                "station": st.name,
                "profiles": list(sdrs.get(device_id(spec.name), {}).get("profiles", {})),
            }
            for st, spec, _ in assigned
            if device_id(spec.name) in sdrs
        ]
        for msg in errors:
            self.manager.feed.append(
                {"station": "openwebrx", "received": now, "data": {"error": msg}}
            )
        return {"changed": changed, **self.status()}

    def _restart(self) -> None:
        argv = self.bridge.restart
        if not argv:
            self.last_restart = {"time": time.time(), "ok": None, "detail": "no restart command"}
            return
        if tuple(argv) == RESTART_REQUEST:
            path = self.bridge.request_file
            try:
                path.write_text(f"{time.time():.0f}\n")
            except OSError as exc:
                ok, detail = False, f"cannot request a restart ({exc})"
            else:
                ok, detail = True, f"requested via {path}"
            self.last_restart = {"time": time.time(), "ok": ok, "detail": detail}
            if not ok:
                self.manager.feed.append(
                    {"station": "openwebrx", "received": time.time(), "data": {"error": detail}}
                )
            return
        try:
            code, detail = self.runner(list(argv), RESTART_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as exc:
            ok, detail = False, str(exc)
        else:
            ok = code == 0
            detail = _restart_detail(detail) or f"exit {code}"
        self.last_restart = {"time": time.time(), "ok": ok, "detail": detail}
        if not ok:
            self.manager.feed.append(
                {
                    "station": "openwebrx",
                    "received": time.time(),
                    "data": {"error": f"restart failed: {detail}"},
                }
            )

    # -- extension hooks ---------------------------------------------------
    def start(self) -> None:
        # web.lifespan starts extensions after inventory and autostart. Events
        # during that pass must not expose a partial device list to OpenWebRX+.
        with self._lock:
            self._active = True
            self._arm(self.bridge.debounce, "sync")

    def stop(self) -> None:
        with self._lock:
            self._active = False
            self._generation += 1
            self._cancel("sync")
            self._cancel("check")
            self._cancel("gains")

    def routes(self, app) -> None:
        from fastapi import HTTPException
        from fastapi.responses import JSONResponse

        @app.get("/api/openwebrx/continuity.json")
        async def continuity():
            return JSONResponse(
                self.continuity(),
                headers={
                    "Cache-Control": "no-store",
                    "Content-Disposition": 'attachment; filename="sdrbox-openwebrx.json"',
                },
            )

        @app.post("/api/openwebrx/sync")
        def sync_now():
            result = self.sync()
            if result.get("busy"):
                raise HTTPException(409, "OpenWebRX+ sync already in progress. Try again shortly.")
            return result

        @app.get("/api/openwebrx/render")
        def preview():
            sdrs, errors, warnings = render(self.assigned(), self.bridge, self.gains)
            return {"sdrs": sdrs, "errors": errors, "warnings": warnings}

    def status(self) -> dict[str, Any]:
        return {
            "settings": str(self.bridge.settings),
            "restart": self.bridge.restart_text,
            "pending": self.pending,
            "verifying": "check" in self._timers,
            "devices": self.devices,
            "last_sync": self.last_sync,
            "last_write": self.last_write,
            "last_restart": self.last_restart,
            "url": self.bridge.url,
            "hold": self.bridge.hold,
            "held": self.held,
            "gains_waiting": self.gains_waiting,
            "gains_by_hand": self.gains_by_hand,
            "live_removal": self.client.can_remove,
            "last_live": self.last_live,
            "errors": self.errors,
            "warnings": self.warnings,
        }


# ---------------------------------------------------------------- feature hooks


def section_for(config) -> BridgeConfig:
    """The openwebrx section with the active regions' profiles (regions: [CH, FR])."""
    from . import regions

    bridge = parse_section(config.sections.get("openwebrx"), regions.profiles(config))
    return replace(
        bridge,
        elsewhere={pid: p for pid, p in CATALOGUE.items() if pid not in bridge.profiles},
        deemphasis_us=regions.receiving(config)["deemphasis_us"],
        rbds=regions.rbds(config),
    )


def _bridge_config(args, config) -> BridgeConfig:
    bridge = section_for(config)
    if getattr(args, "openwebrx_settings", None):
        bridge = replace(bridge, settings=Path(args.openwebrx_settings))
    return bridge


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--openwebrx-settings",
        metavar="FILE",
        help="OpenWebRX+ settings.json to manage (default: openwebrx: settings: in the "
        f"stations file, else {DEFAULT_SETTINGS})",
    )
    parser.add_argument(
        "--no-openwebrx-bridge",
        action="store_true",
        help="never write OpenWebRX+ settings or restart it",
    )


def make_extension(args, config, manager) -> Bridge | None:
    if getattr(args, "no_openwebrx_bridge", False):
        return None
    uses = any(s.run == "openwebrx" for s in config.stations.values())
    if not uses and "openwebrx" not in config.sections:
        return None
    gains = _band_gains(args, manager.settings, lambda: manager.config)
    return Bridge(config, manager, _bridge_config(args, config), gains=gains)


def _band_gains(args, settings, config: Callable[[], Any]) -> owrxgain.BandGains:
    from . import regions
    from .gain import store_path
    from .gainstore import Store

    store = Store(store_path(args, settings))
    return owrxgain.BandGains(
        store,
        lambda: store.policy(config().sections.get("autotune")),
        lambda: regions.fm_band(config()),
    )


def cmd_render(args, out) -> int:
    from . import config as cfg
    from .commands import Settings

    try:
        conf = cfg.load(args.config)
        bridge = _bridge_config(args, conf)
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    if args.station:
        names = args.station
    else:  # what `sdrbox serve` would hand to OpenWebRX+ at boot
        names = [s.name for s in conf.stations.values() if s.run == "openwebrx" and s.autostart]
    found = _devices(args.simulate, conf)
    resolved = cfg.resolve(conf, found) if found else {}
    assigned = []
    for name in names:
        st = conf.stations.get(name)
        if st is None or st.run != "openwebrx":
            out.write(f"error: {name!r} is not an openwebrx station\n")
            return 2
        r = resolved.get(st.device)
        assigned.append((st, conf.devices[st.device], r.device if r else None))
    gains = _band_gains(args, Settings(), lambda: conf)
    sdrs, errors, warnings = render(assigned, bridge, gains)
    if args.merged:
        try:
            doc: dict[str, Any] = merge(read_settings(bridge.settings), sdrs)
        except RenderError as exc:
            out.write(f"error: {exc}\n")
            return 2
    else:
        doc = {"sdrs": sdrs}
    out.write(json.dumps(doc, indent=4) + "\n")
    for w in warnings:
        sys.stderr.write(f"warning: {w}\n")
    for e in errors:
        sys.stderr.write(f"error: {e}\n")
    return 1 if errors else 0


def cmd_bands(args, out) -> int:
    """Every band, and which of the configured radios can receive it."""
    from . import config as cfg

    try:
        conf = cfg.load(args.config)
        bridge = _bridge_config(args, conf)
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    names = args.device or list(conf.devices)
    reach: dict[str, set[str]] = {}
    for name in names:
        spec = conf.devices.get(name)
        if spec is None:
            out.write(f"error: no device {name!r} in the stations file\n")
            return 2
        probe = Station(name="bands", device=name, run="openwebrx", profiles=(ALL,))
        try:
            reach[name] = {p.id for p in reachable(probe, spec, bridge)}
        except RenderError:
            reach[name] = set()
        up = f", upconverter {format_hz(spec.upconverter)}" if spec.upconverter else ""
        out.write(f"{name} ({spec.match.get('driver', '?')}{up}): {len(reach[name])} bands\n")
    out.write("\n")
    width = max(len(p.id) for p in bridge.profiles.values())
    for prof in sorted(bridge.profiles.values(), key=lambda p: (p.low, p.high, p.id)):
        who = [n for n in names if prof.id in reach[n]]
        span = f"{format_hz(prof.low)}-{format_hz(prof.high)}"
        out.write(
            f"{prof.id:<{width}}  {prof.group or '-':<9}  {span:<24}  "
            f"{', '.join(who) or '(no radio here)'}\n"
        )
    return 0


def _devices(simulate: str | None, conf=None) -> list[Device]:
    """Plugged-in devices for serial numbers; without SoapySDR, the stations file's match.

    With `conf`, custom local drivers of the stations file (`match.driver`)
    are queried too, as on every dashboard refresh.
    """
    if simulate is not None:
        from .cli import make_backend

        return make_backend(simulate).enumerate()
    try:
        from .inventory import SoapyBackend, discover_radios

        backend = SoapyBackend()
        return discover_radios(backend, conf) if conf is not None else backend.enumerate()
    except Exception:  # no SoapySDR on this machine: render from the stations file
        return []


def add_commands(sub) -> None:
    owrx = sub.add_parser("openwebrx", help="OpenWebRX+ bridge")
    osub = owrx.add_subparsers(dest="openwebrx_command", required=True)
    render_p = osub.add_parser(
        "render", help="print the OpenWebRX+ device config sdrbox would write (dry run)"
    )
    render_p.add_argument(
        "--station",
        action="append",
        metavar="NAME",
        help="openwebrx station to include (repeatable; default: the autostart ones)",
    )
    render_p.add_argument(
        "--merged",
        action="store_true",
        help="print the whole settings file with sdrbox's devices merged in",
    )
    render_p.add_argument("--openwebrx-settings", metavar="FILE", help="settings.json to merge")
    render_p.set_defaults(func=cmd_render)
    bands_p = osub.add_parser(
        "bands", help="list the OpenWebRX+ bands and which radios can receive each"
    )
    bands_p.add_argument("device", nargs="*", help="devices to check (default: all)")
    bands_p.set_defaults(func=cmd_bands)
