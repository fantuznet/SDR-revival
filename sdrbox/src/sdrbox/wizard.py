"""`sdrbox setup`: find the radios, propose a stations file, write it.

The wizard knows the radios this box is built around and what each is good
at: two RTL sticks share ADS-B and ISM/airband, the Airspy gets every band
it reaches in OpenWebRX+ (24 MHz-1.8 GHz, plus HF only when a SpyVerter is
declared), the bladeRF reaches 6 m
and 2 m only with an XB-200, and the HackRF stays free because it is the TX
device. An RTL-SDR Blog V4, Airspy HF+ or SDRplay gets a manual OpenWebRX+
station on the full Linux profile. Other receivers stay free.

On a Raspberry Pi (board.py) it proposes the edge-node profile instead: RTL
sticks run local decoders (ADS-B, rtl_433, APRS on a Pi 4), nothing needs
OpenWebRX+ or Docker, and the Airspy, bladeRF and HackRF stay free so the main
box can use them over the network through SoapyRemote.

On Windows (docs/windows.md) there is no OpenWebRX+ or acarsdec, so it proposes
the decoders that run there, on every radio.

A stations file that somebody has changed belongs to them (sdrbox/README.md,
"Running setup again"). Setup adds the radios it does not know, with their
stations, and changes what it is asked to; everything else stays, comments
included. A radio that is not plugged in goes only when its owner says so on
the terminal. The packaged example is nobody's: there setup starts anew.

Interactive by default (plain questions on the terminal). `--yes` takes the
default answer to every question, and `--firstboot` is what
sdrbox-firstboot.service runs at every boot until radios were found. Without
radios it starts the dashboard, whose "Find radios" button runs it again
(firstrun.py).
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import difflib
import math
import os
import re
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from . import board as boards
from . import commands, fileio, regions
from . import config as cfg
from .inventory import (
    AIRSPYHF_RANGES,
    LOCAL_DRIVERS,
    MAX_EXTRA_DRIVERS,
    RTL_V4_USB,
    WEB_RECEIVERS,
    Backend,
    Device,
    SoapyBackend,
    blog_v4,
    local_drivers,
)
from .oscompat import WINDOWS
from .paths import native
from .sdrdsp_jobs import DRIVERS
from .units import parse_hz
from .yamledit import flow, newline_of, revise

MARKER = native("/etc/sdrbox/.configured")
# Untouched copy of the packaged stations.yaml; an /etc file that still
# matches it was never edited, so first boot may replace it. The Windows
# launchers name the copy in the program's own folder.
PRISTINE = native("/usr/share/sdrbox/stations.example.yaml")
if WINDOWS and os.environ.get("SDRBOX_PRISTINE"):
    PRISTINE = Path(os.environ["SDRBOX_PRISTINE"])

XB200_CONFIRMATION = "# XB-200 confirmed for Classic serial "
SPYVERTER_HZ = cfg.UPCONVERTERS["spyverter"]
MAX_FILE = 1 << 20  # bytes of a stations file; a big one has some thousands

Ask = Callable[[str], str]


class Prompter:
    """Asks questions through an injectable `ask` (input() by default)."""

    def __init__(self, out, ask: Ask | None = None, assume_yes: bool = False):
        self.out = out
        self.ask = ask or input
        self.assume_yes = assume_yes

    def _reply(self, prompt: str) -> str:
        try:
            return self.ask(prompt).strip().lower()
        except EOFError:
            return ""

    def yes_no(self, question: str, default: bool, preset: bool | None = None) -> bool:
        if preset is not None:
            self.out.write(f"{question} {'yes' if preset else 'no'} (from the command line)\n")
            return preset
        if self.assume_yes:
            self.out.write(f"{question} {'yes' if default else 'no'}\n")
            return default
        hint = "[Y/n]" if default else "[y/N]"
        for _ in range(3):
            reply = self._reply(f"{question} {hint} ")
            if reply == "":
                return default
            if reply in ("y", "yes"):
                return True
            if reply in ("n", "no"):
                return False
            self.out.write("Please answer y or n.\n")
        return default

    def choose(self, question: str, options: list[str], default: int = 0) -> int:
        self.out.write(question + "\n")
        for i, opt in enumerate(options, 1):
            mark = " (default)" if i - 1 == default else ""
            self.out.write(f"  {i}) {opt}{mark}\n")
        if self.assume_yes:
            self.out.write(f"Choice: {default + 1}\n")
            return default
        for _ in range(3):
            reply = self._reply(f"Choice [{default + 1}]: ")
            if reply == "":
                return default
            if reply.isdigit() and 1 <= int(reply) <= len(options):
                return int(reply) - 1
            self.out.write(f"Please enter a number from 1 to {len(options)}.\n")
        return default


@dataclass(frozen=True)
class Old:
    """The stations file as it stands. Without `data` setup starts anew: there is
    no file, or it is the packaged example, whose radios are nobody's."""

    text: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    conf: cfg.Config = field(default_factory=lambda: cfg.Config({}, {}))


@dataclass
class Proposal:
    devices: dict[str, dict[str, Any]] = field(default_factory=dict)
    stations: dict[str, dict[str, Any]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    # `regions:` and `licence:`, as far as this run writes them.
    place: dict[str, Any] = field(default_factory=dict)
    old: Old = field(default_factory=Old)
    # Radios of the file that are plugged in: Device.key -> name.
    known: dict[str, str] = field(default_factory=dict)
    # Keep an existing serial requirement intact when its old inventory
    # match turns out to be just a label or device ID.
    unverified: set[Device] = field(default_factory=set)
    # Names of those that have stations already. They get no others.
    settled: set[str] = field(default_factory=set)
    # Names of bladeRFs whose XB-200 this run confirms.
    expanded: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """What the whole file says."""
        out = {**self.old.data, **self.place}
        for key, now in (("devices", self.devices), ("stations", self.stations)):
            if not self.old.data or now != (out.get(key) or {}):
                out[key] = now
        return out

    def needs(self, dev: Device) -> bool:
        """Whether a radio is new here, or has no stations yet."""
        return self.known.get(dev.key) not in self.settled

    def candidates(self, found: list[Device]) -> list[Device]:
        """Skip new assignments for unresolved radios, but count them in uniqueness checks."""
        return [d for d in found if d not in self.unverified or d.key in self.known]

    def tuning(self, feature: str, freq: str) -> dict[str, Any]:
        """The frequency of a decoder, and its channels, where the box stands."""
        conf = cfg.Config({}, {}, sections={**self.old.conf.sections, **self.place})
        here = regions.features(cfg.with_location(conf)).get(feature) or {}
        if "freq" in here:
            freq = f"{here['freq'] / 1e6:.6g}M"
        return {"freq": freq, **here.get("fields", {})}


def model(device: Device) -> str:
    """Which known radio this is, from the driver and the label."""
    if device.driver == "rtlsdr":
        if blog_v4(device):
            return "rtl-v4"
        if device.get("manufacturer") == "RTLSDRBlog" and device.get("product") == "Blog V3":
            return "rtl-v3"
        label = device.label.partition(" :: ")[0].lower()
        if "nesdr" in label or "nooelec" in label:
            return "nesdr"
        return "rtlsdr"
    if device.driver in ("airspy", "bladerf", "hackrf") or device.driver in WEB_RECEIVERS:
        return device.driver
    return "unknown"


def _unique(name: str, used: dict[str, Any]) -> str:
    out, n = name, 2
    while out in used:
        out, n = f"{name}-{n}", n + 1
    return out


def _identity(device: Device) -> tuple[str, str]:
    for key in ("serial", "device_id", "label"):
        if value := device.get(key):
            return key, value
    raise cfg.ConfigError(f"cannot distinguish {device.driver} radios without an identifier")


def _match(p: Proposal, device: Device, found: list[Device]) -> dict[str, str]:
    """Match by driver when it is the only one of its kind, else by identifier too.
    One in the file counts as well, also when it is not plugged in now."""
    same = [d for d in found if d.driver == device.driver]
    filed = [e for e in p.devices.values() if str(e["match"].get("driver")) == device.driver]
    if len(same) == 1 and not filed:
        return {"driver": device.driver}
    key, value = _identity(device)
    return {"driver": device.driver, key: value}


def _pin(entry: dict[str, Any], serial: str) -> None:
    """Match one radio by its serial."""
    if str(entry["match"].get("serial")) != serial:
        entry["match"] = {**entry["match"], "serial": serial}


def _add_device(p: Proposal, name: str, dev: Device, found: list[Device]) -> str:
    """The radio's name. One that is in the file keeps the name and the settings it has."""
    if dev.key in p.known:
        return p.known[dev.key]
    name = _unique(name, p.devices)
    p.devices[name] = {"match": _match(p, dev, found)}
    return name


def _add_station(p: Proposal, name: str, **fields: Any) -> None:
    if fields.get("decoder") in ("readsb", "dump1090"):
        # It writes its list of aircraft every second, also under an empty sky: when that
        # stops for so long, it hangs (docs/station-health.md).
        fields["stall_timeout"] = 300
    if fields["device"] not in p.settled:
        p.stations[_unique(name, p.stations)] = fields


def _rtl_name(device: Device) -> str:
    kind = model(device)
    return kind if kind in ("rtl-v3", "rtl-v4", "nesdr") else "rtl"


def _rspduo_single_tuner(dev: Device, found: list[Device]) -> bool:
    """SoapySDRPlay3 lists one row per available mode of an RSPduo."""
    if dev.remote or dev.get("node") or not dev.selectable_by_serial:
        return False
    identity = dict(dev.extra)
    identity.pop("mode")
    modes = set()
    for other in found:
        if other.driver != dev.driver or other.serial.casefold() != dev.serial.casefold():
            continue
        # Only the mode and its display label may differ. SL means another
        # application is already running the master tuner.
        attributes = dict(other.extra)
        mode = attributes.pop("mode", None)
        if (
            mode not in ("ST", "DT", "MA", "MA8")
            or mode in modes
            or other.serial != dev.serial
            or other.serial_fallback
            or attributes != identity
        ):
            return False
        modes.add(mode)
    return "ST" in modes


def _web_receiver(p: Proposal, dev: Device, found: list[Device], name: str | None = None) -> None:
    """Offer a serial-selected receive station only on a full Linux box."""
    kind = model(dev)
    duo = kind == "sdrplay" and dev.get("mode") is not None
    if duo:
        # A busy RSPduo can advertise only SL. Its saved ST match then
        # looks absent to keep(), but the serial still belongs to that radio.
        if dev.key not in p.known and any(
            saved in p.devices
            and not _elsewhere(spec)
            and spec.match.get("driver") == dev.driver
            and spec.match.get("serial") == dev.serial
            and "mode" in spec.match
            for saved, spec in p.old.conf.devices.items()
        ):
            return
        unique = _rspduo_single_tuner(dev, found)
        if unique and dev.get("mode") != "ST":
            return
    else:
        unique = (
            dev.selectable_by_serial
            and sum(
                d.driver == dev.driver and d.serial.casefold() == dev.serial.casefold()
                for d in found
            )
            == 1
        )
    if name is None:
        name = _add_device(p, kind, dev, found)
    entry = p.devices[name]
    if duo:
        options = entry.get("options") or {}
        if not unique or options.get("mode", "ST") != "ST":
            _add_station(p, f"{name}-free", device=name, run="free", autostart=False)
            p.notes.append(f"{name} needs one unambiguous RSPduo single-tuner (ST) entry.")
            return
        entry["match"]["mode"] = "ST"
        entry["options"] = {**options, "mode": "ST"}
    if not unique:
        if kind in WEB_RECEIVERS:
            _add_station(p, f"{name}-free", device=name, run="free")
        p.notes.append(f"{name} needs a unique device serial for its OpenWebRX+ station.")
        return
    _pin(entry, dev.serial)
    entry["match"].setdefault("driver", dev.driver)
    if kind == "rtl-v4":
        # An ordinary RTL stick may have the same factory serial.
        entry["match"].update(RTL_V4_USB)
        rate, hint = "2.4M", "use a V4-compatible librtlsdr with direct sampling off"
    elif kind == "airspyhf":
        rate, hint = "768k", "check the Airspy HF+ driver and the HF or VHF input"
    else:
        rate, hint = "2M", "check the SDRplay API, Soapy driver and selected input"
    _add_station(
        p,
        f"{name}-web",
        device=name,
        run="openwebrx",
        profiles=["40m", "20m", "2m"],
        rate=rate,
        one_rate=True,
        autostart=False,
    )
    p.notes.append(f"{name} has a manual OpenWebRX+ station. Before starting it, {hint}.")


def _rtl(
    p: Proposal,
    rtls: list[Device],
    found: list[Device],
    prompter: Prompter,
    board: boards.Board = boards.PC,
) -> None:
    if not rtls:
        return
    serials = [d.serial for d in rtls]
    dupes = sorted({s for s in serials if serials.count(s) > 1})
    if dupes:
        p.notes.append(
            f"RTL sticks share serial {', '.join(dupes)}: give each its own with "
            "`sdrbox rtl-serial set <index> <serial>` (one stick plugged in at a time), "
            "then run `sdrbox setup` again"
        )
    # Sticks that are in the file keep their jobs, plugged in or not; the new ones get
    # those that are left.
    new = [d for d in rtls if p.needs(d)]
    theirs = {n for n, s in p.old.conf.devices.items() if s.match.get("driver") == "rtlsdr"}
    theirs &= {st["device"] for st in p.stations.values()}
    runs = {
        cfg.decoder_name(str(st.get("decoder") or ""))
        for st in p.stations.values()
        if st["device"] in theirs
    }
    if not new:
        return
    busy = len(theirs)

    def add_rtl(dev: Device) -> str:
        name = _add_device(p, _rtl_name(dev), dev, found)
        if not board.edge and blog_v4(dev):
            _web_receiver(p, dev, found, name)
        return name

    # Prefer a Blog stick for ADS-B and the NESDR for ISM/airband.
    rank = {"rtl-v3": 0, "rtl-v4": 0, "nesdr": 1}
    new.sort(key=lambda d: (rank.get(model(d), 2), d.serial))
    if not runs & {"readsb", "dump1090"}:
        idx = 0
        if len(new) > 1:
            idx = prompter.choose(
                "Two or more RTL sticks: which one does ADS-B (1090 MHz, around the clock)?",
                [f"{d.label or d.driver} [{d.serial}]" for d in new],
            )
        adsb = new.pop(idx)
        name = add_rtl(adsb)
        _add_station(
            p, "adsb", device=name, run="decoder", decoder="readsb", freq="1090M", rate="2.4M"
        )
        busy += 1
        if len(rtls) == 1 and not theirs:
            _add_station(
                p, "ism", device=name, run="decoder", decoder="rtl_433", freq="433.92M",
                autostart=False,
            )  # fmt: skip
    jobs = [job for job in ("rtl_433", "direwolf") if job not in runs]
    if board.key == "pi3":
        # Two decoders already fill a Pi 3's USB 2 link next to Ethernet.
        jobs = jobs[: max(0, 2 - busy)]
        if len(new) > len(jobs):
            p.notes.append(
                "Raspberry Pi 3: only two RTL decoders autostart; the other sticks are left "
                "free (move them to a Pi 4 or the main box)"
            )
    for dev in new:
        name = add_rtl(dev)
        job = jobs.pop(0) if jobs else None
        if job == "rtl_433":
            _add_station(p, "ism", device=name, run="decoder", decoder=job, freq="433.92M")
            if not board.edge:  # an edge node has no OpenWebRX+
                _add_station(
                    p, "airband", device=name, run="openwebrx", profiles=["airband"],
                    autostart=False,
                )  # fmt: skip
        elif job == "direwolf":
            # APRS: 144.800 MHz unless the country has its own.
            _add_station(
                p, "aprs", device=name, run="decoder", decoder=job, **p.tuning("aprs", "144.8M")
            )
        else:
            _add_station(p, f"{name}-free", device=name, run="free")


def _airspy(
    p: Proposal, dev: Device, found: list[Device], prompter: Prompter, spyverter: bool | None
) -> None:
    filed = p.known.get(dev.key)
    lo = p.old.conf.devices[filed].upconverter if filed else 0
    fitted = lo == SPYVERTER_HZ
    if spyverter or lo in (0, SPYVERTER_HZ):  # another converter in the file: no question
        fitted = prompter.yes_no(
            f"Airspy {dev.serial}: is a SpyVerter (HF upconverter) attached?", fitted, spyverter
        )
    name = _add_device(p, "airspy", dev, found)
    if fitted and lo != SPYVERTER_HZ:
        p.devices[name]["upconverter"] = "spyverter"
    elif not fitted and lo == SPYVERTER_HZ:
        del p.devices[name]["upconverter"]
    if not p.needs(dev):
        return
    if fitted or lo not in (0, SPYVERTER_HZ):
        # The SpyVerter is powered from the Airspy bias tee and shifts HF up by 120 MHz.
        # Only when the user says so: an Airspy without one hears nothing below 24 MHz.
        # OpenWebRX+ powers it (bias tee) and adds the 120 MHz LO on the HF bands only.
        _add_station(p, "hf", device=name, run="openwebrx", profiles=["all"])
        if fitted:
            p.notes.append("Airspy: HF through the SpyVerter (120 MHz LO on HF bands) and VHF/UHF")
    else:
        _add_station(p, "vhf", device=name, run="openwebrx", profiles=["all"])
        _add_station(
            p, "meteor", device=name, run="recorder", freq="137.9M", rate="2.5M", autostart=False
        )
        if not any(st.get("decoder") == "direwolf" for st in p.stations.values()):
            # No RTL stick left for APRS: the Airspy can do it, from the dashboard.
            _add_station(
                p,
                "aprs",
                device=name,
                run="decoder",
                decoder="direwolf",
                **p.tuning("aprs", "144.8M"),
                autostart=False,
            )
        # Ships and aircraft messages, from the dashboard (docs/ais-acars.md).
        _add_station(
            p, "ships", device=name, run="decoder", decoder="ais-catcher", freq="162M",
            autostart=False,
        )  # fmt: skip
        _add_station(
            p, "acars", device=name, run="decoder", decoder="acarsdec",
            **p.tuning("acars", "131.725M"), autostart=False,
        )  # fmt: skip


def _bladerf(
    p: Proposal,
    dev: Device,
    found: list[Device],
    prompter: Prompter,
    choice: bool | None,
    previous: cfg.Config | None,
) -> tuple[str, bool]:
    """Add the bladeRF: its name, and whether it reaches below 300 MHz (XB-200)."""
    # Never let a driver-only match transfer an accessory to a replacement radio.
    eligible = (
        dev.selectable_by_serial
        and not dev.remote
        and dev.serial.strip("0") != ""
        and sum(
            d.driver == "bladerf" and d.serial.casefold() == dev.serial.casefold() for d in found
        )
        == 1
        and not re.search(r"\bmicro\b|\bxa[459]\b|bladerf\s*2\.0", dev.label, re.I)
    )
    prior = [
        spec.options["xb200"]
        for spec in (previous.devices.values() if previous else ())
        if "xb200" in spec.options and spec.match.get("serial") and spec.matches(dev)
    ]
    if choice is not False and (len(prior) > 1 or (not eligible and (choice or prior))):
        raise cfg.ConfigError(
            f"{dev.key}: XB-200 needs a single local Classic x40/x115 with a unique serial"
        )
    old = prior[0] if prior else None
    enabled = eligible and prompter.yes_no(
        f"bladeRF {dev.serial}: Classic x40/x115 with XB-200 fitted and J62 disconnected?",
        old not in (None, "disabled"),
        choice,
    )
    name = _add_device(p, "bladerf", dev, found)
    if enabled:
        # A filter in the file that was not confirmed until now counts from here on.
        filed = p.devices[name].get("options") or {}
        value = old or cfg.xb200_filter(filed)
        value = value if value != "disabled" else "auto"
        _set_xb200(p, name, value, dev.serial)
        if choice or value != old:  # else it was confirmed before, and stays as it is
            p.expanded.append(name)
    else:
        same = eligible and old == "disabled" and choice is None
        _set_xb200(p, name, "disabled" if same else None, dev.serial)
        if p.needs(dev):
            p.notes.append(f"{dev.key}: no XB-200 requested, using the native tuning range")
    return name, enabled


def _set_xb200(p: Proposal, name: str, value: str | None, serial: str) -> None:
    """Write the option for one Classic, matched by its serial, or take it out."""
    entry = p.devices[name]
    options = entry.get("options") or {}
    if value is None:
        if "xb200" in options:
            if cfg.xb200_filter(options) != "disabled":
                p.notes.append(f"{name}: xb200 taken out, no XB-200 was confirmed")
            options = {k: v for k, v in options.items() if k != "xb200"}
            entry["options"] = options
            if not options:
                del entry["options"]
        return
    if "xb200" not in options or cfg.xb200_filter(options) != value:
        entry["options"] = {**options, "xb200": value}
    _pin(entry, serial)


# What runs on Windows, in the order of who gets which first: the station's
# name, decoder and frequency. Dire Wolf wants a sound card there, so APRS
# never starts by itself.
WINDOWS_STATIONS = (
    ("ism", "rtl_433", "433.92M"),
    ("adsb", "readsb", "1090M"),
    ("ships", "ais-catcher", "162M"),
    ("aprs", "direwolf", "144.8M"),
)
BLADERF_NATIVE_HZ = 300_000_000


def _windows(
    p: Proposal, name: str, *, first: bool, from_hz: float = 0, to_hz: float = math.inf
) -> None:
    """The decoders for one radio on Windows. The first radio starts with the
    sensors, since anyone has some around; everything else waits for a click."""
    for station, decoder, freq in WINDOWS_STATIONS:
        if from_hz <= parse_hz(freq) <= to_hz:
            auto = {} if first and station == "ism" else {"autostart": False}
            here = p.tuning(station, freq)
            _add_station(p, station, device=name, run="decoder", decoder=decoder, **here, **auto)


def _propose_windows(
    p: Proposal,
    found: list[Device],
    prompter: Prompter,
    choice: Callable[[Device], bool | None],
    previous: cfg.Config | None,
) -> None:
    # An RTL-SDR costs the PC least, so the station that always runs goes there.
    for dev in sorted(p.candidates(found), key=lambda d: d.driver != "rtlsdr"):
        kind = model(dev)
        first = not any(s.get("autostart", True) for s in p.stations.values())
        if dev.driver == "rtlsdr":
            _windows(p, _add_device(p, _rtl_name(dev), dev, found), first=first)
        elif kind == "airspy":
            _windows(p, _add_device(p, "airspy", dev, found), first=first)
        elif kind == "airspyhf":
            name = _add_device(p, kind, dev, found)
            _windows(p, name, first=first, to_hz=AIRSPYHF_RANGES[1][1])
        elif kind == "bladerf":
            name, low = _bladerf(p, dev, found, prompter, choice(dev), previous)
            _windows(p, name, first=first, from_hz=0 if low else BLADERF_NATIVE_HZ)
        elif kind == "hackrf":
            name = _add_device(p, "hackrf", dev, found)
            _windows(p, name, first=first)
        else:
            _left_free(p, dev, found)


def _left_free(p: Proposal, dev: Device, found: list[Device]) -> None:
    if p.needs(dev):
        name = _add_device(p, dev.driver, dev, found)
        _add_station(p, f"{name}-free", device=name, run="free")
        if dev.driver in WEB_RECEIVERS:
            p.notes.append(f"{name} left free. OpenWebRX+ needs the full Linux profile.")
        else:
            p.notes.append(f"{dev.key}: not a radio sdrbox knows; left free")


def _check_xb200(conf: cfg.Config, names: list[str], out) -> None:
    """Verify only the serials selected for expansion. Never change J62."""
    from . import firmware, firmware_bladerf

    for name in names:
        serial = conf.devices[name].match["serial"]
        if not re.fullmatch("[0-9a-fA-F]{8,32}", serial):
            raise cfg.ConfigError("cannot verify bladeRF serial, use the full hexadecimal serial")
        argv = [firmware_bladerf.CLI, *firmware_bladerf.device_arg(serial)]
        code, text = firmware.run([*argv, "-e", "info", "-e", "print smb_mode"], 15.0)
        board = firmware_bladerf.parse_info(serial, text)
        if (
            code
            or board.revision not in ("x40", "x115")
            or [s.lower() for s in firmware_bladerf.parse_probe(text)] != [serial.lower()]
        ):
            raise cfg.ConfigError(f"cannot verify bladeRF Classic serial {serial} with bladeRF-cli")
        modes = re.findall(r"(?im)^[ \t]*SMB mode:[ \t]*(.*)$", text)
        mode = modes[0].strip().lower() if len(modes) == 1 else "unknown"
        if mode not in ("disabled", "unavailable"):
            raise cfg.ConfigError(f"bladeRF {serial}: J62 mode {mode!r}, leaving setup unchanged")
        if mode == "unavailable":
            out.write("J62 is unavailable. Only your confirmed setup identifies the XB-200.\n")


def _edge_shared(
    p: Proposal, dev: Device, found: list[Device], board: boards.Board, xb200: bool | None
) -> None:
    """On an edge node a wideband radio stays free, lent to the main box by SoapyRemote."""
    kind = model(dev)
    name = _add_device(p, kind, dev, found)
    if xb200 is False:
        _set_xb200(p, name, None, dev.serial)
    if not p.needs(dev):
        return
    _add_station(p, f"{name}-shared", device=name, run="free")
    cap = board.cap(dev.driver)
    limit = f" at up to {boards.msps(cap)}" if cap else ""
    p.notes.append(
        f"{kind}: left free on this {board.model}; the main box can use it{limit} over "
        "the network (add this node under 'remotes:' in its stations file). To see this "
        "node on the main box's Fleet page: sudo sdrbox fleet share"
    )


def propose(
    found: list[Device],
    prompter: Prompter,
    spyverter: bool | None = None,
    xb200: bool | None = None,
    board: boards.Board = boards.PC,
    *,
    xb200_serial: str | None = None,
    previous: cfg.Config | None = None,
    windows: bool | None = None,
    start: Proposal | None = None,
) -> Proposal:
    """Stations for the radios found. `start` holds what the file says already
    (keep()), `previous` its settings with only the XB-200s that were confirmed."""
    blades = [d for d in found if d.driver == "bladerf"]
    if board.edge and (xb200 or xb200_serial is not None):
        raise cfg.ConfigError("configure XB-200 on a full profile, edge radios are shared")
    if xb200_serial is not None:
        if xb200 is False or not xb200_serial or sum(d.serial == xb200_serial for d in blades) != 1:
            raise cfg.ConfigError("--xb200-serial needs one matching bladeRF and no --no-xb200")
    elif xb200 and len(blades) != 1:
        raise cfg.ConfigError("select a single Classic with --xb200-serial SERIAL")
    p = start or Proposal()

    def choice_for(dev: Device) -> bool | None:
        if xb200_serial is not None:
            return True if dev.serial == xb200_serial else None
        return xb200

    if WINDOWS if windows is None else windows:
        _propose_windows(p, found, prompter, choice_for, previous)
        return p
    candidates = p.candidates(found)
    _rtl(p, [d for d in candidates if d.driver == "rtlsdr"], found, prompter, board)
    for dev in candidates:
        kind = model(dev)
        if kind in WEB_RECEIVERS and p.needs(dev):
            if board.edge and kind in DRIVERS:
                _edge_shared(p, dev, found, board, xb200)
            elif board.edge:
                _left_free(p, dev, found)
            else:
                _web_receiver(p, dev, found)
        elif board.edge and kind in ("airspy", "bladerf", "hackrf"):
            _edge_shared(p, dev, found, board, xb200)
        elif kind == "airspy":
            _airspy(p, dev, found, prompter, spyverter)
        elif kind == "bladerf":
            name, low = _bladerf(p, dev, found, prompter, choice_for(dev), previous)
            station = "vhf-uhf" if low else "uhf"
            _add_station(p, station, device=name, run="openwebrx", profiles=["all"])
        elif kind == "hackrf" and p.needs(dev):
            name = _add_device(p, "hackrf", dev, found)
            _add_station(p, "explore", device=name, run="free")
            if not board.edge:
                # 1 MHz-6 GHz in OpenWebRX+, started from the dashboard when wanted.
                _add_station(
                    p, "hackrf-web", device=name, run="openwebrx", profiles=["all"],
                    autostart=False,
                )  # fmt: skip
            p.notes.append(
                "HackRF: left free (run: free), it is the TX device for GNU Radio, "
                "SDR++ and the PortaPack"
            )
        elif kind == "unknown":
            _left_free(p, dev, found)
    return p


def render(p: Proposal) -> str:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [
        f"# sdrbox stations file, written by `sdrbox setup` on {stamp}.",
        "# Edit freely; check it with `sdrbox check`. Serial numbers: `sdrbox devices`.",
        "# stations: run is one of openwebrx, decoder, recorder, free; one autostart",
        "# station per device, the others start from the dashboard or the CLI.",
    ]
    for entry in p.devices.values():
        if entry.get("options", {}).get("xb200") == "auto":
            lines.append(XB200_CONFIRMATION + entry["match"]["serial"])
    lines.extend(["", "devices:"])
    width = max((len(n) for n in [*p.devices, *p.stations]), default=0) + 1
    lines += [f"  {(n + ':').ljust(width)} {flow(v)}" for n, v in p.devices.items()]
    lines += ["", "stations:"]
    lines += [f"  {(n + ':').ljust(width)} {flow(v)}" for n, v in p.stations.items()]
    if p.place:
        lines += ["", "# Where the box listens, and whose licence counts (docs/regions.md)."]
        lines += [f"{k}: {flow(v)}" for k, v in p.place.items()]
    return "\n".join(lines) + "\n"


# -- a stations file that is there already ----------------------------------------


def read_old(path: Path, pristine: Path) -> Old:
    """What the file says. ConfigError when it is wrong: setup adds to a file it
    can read, and never writes over one it cannot."""
    if not path.exists():
        return Old()
    try:
        if path.stat().st_size > MAX_FILE:
            raise ValueError(f"larger than {MAX_FILE >> 10} KiB")
        text = path.read_text()
        if not _edited_by_admin(path, pristine):
            return Old(text)
        data = yaml.safe_load(text) or {}
        return Old(text, data, replace(_checked(data), source=path))
    except (ValueError, yaml.YAMLError) as exc:
        raise cfg.ConfigError(
            f"{path}: {exc}\nCorrect it first (sdrbox check), or move it away to start anew."
        ) from None


def _checked(data: dict[str, Any]) -> cfg.Config:
    """The configuration, with its schedules: they name stations too."""
    from .scheduler import parse_schedules

    conf = cfg.parse(data)
    try:
        parse_schedules(cfg.with_location(conf))
    except ValueError as exc:
        raise cfg.ConfigError(f"schedules: {exc}") from None
    return conf


def _names(kind: str, names: list[Any]) -> str:
    return f"{kind}{'' if len(names) == 1 else 's'} {', '.join(map(str, names))}"


def _stations_of(p: Proposal, name: str) -> list[str]:
    return [n for n, st in p.stations.items() if st["device"] == name]


def _elsewhere(spec: cfg.DeviceSpec) -> bool:
    """A radio of an edge node in `remotes:`. Setup looks at this box alone."""
    return bool(spec.match.get("node") or spec.match.get("remote"))


def keep(
    p: Proposal, old: Old, found: list[Device], prompter: Prompter, new_stations: bool = False
) -> None:
    """Start from the file: its radios and stations, and which of them are plugged in.

    A radio that is not plugged in stays with its stations, unless the owner
    says on the terminal that it is gone. `new_stations` leaves the stations of
    the others out, so that propose() makes them anew."""
    p.old = old
    p.devices = {n: copy.deepcopy(e) for n, e in (old.data.get("devices") or {}).items()}
    p.stations = {n: copy.deepcopy(e) for n, e in (old.data.get("stations") or {}).items()}
    absent = _bind(p, found, prompter)
    for name in absent:
        jobs = _stations_of(p, name)
        its = f"its {_names('station', jobs)}" if jobs else ""
        radio = f"{name} ({' '.join(old.conf.devices[name].match.values())})"
        if not prompter.yes_no(f"{radio} is not plugged in. Keep it{its and f' and {its}'}?", True):
            rest = replace(p, devices={n: e for n, e in p.devices.items() if n != name})
            rest.stations = {n: e for n, e in p.stations.items() if n not in jobs}
            try:
                _checked(rest.as_dict())
            except cfg.ConfigError as exc:
                prompter.out.write(f"It stays, because something else needs it: {exc}\n")
            else:
                p.devices, p.stations = rest.devices, rest.stations
                continue
        p.notes.append(
            f"WARNING: {radio} is not plugged in. It stays in the file{its and f', with {its}'}"
        )
        if old.conf.devices[name].options.get("xb200") == "auto" and name in _unconfirmed(old):
            p.notes.append(f"{name}: nobody confirmed its XB-200 yet; run setup with it plugged in")
    here = set(p.known.values())
    if new_stations:
        anew = here - p.settled
        p.stations = {n: st for n, st in p.stations.items() if st["device"] not in anew}
    p.settled |= {name for name in here if _stations_of(p, name)}


def _bind(p: Proposal, found: list[Device], prompter: Prompter) -> list[str]:
    """Which radio of the file each radio found is; the names of those that are not here.

    An entry that fits several radios, or two that say the same (sticks as
    they are sold share a serial, `sdrbox rtl-serial` changes it), gets the
    identifier of the radio it means."""
    specs = {n: s for n, s in p.old.conf.devices.items() if not _elsewhere(s)}
    keys = [d.key for d in found]
    free = [d for d in found if keys.count(d.key) == 1]
    twins = {n for n, s in specs.items() if sum(s.match == o.match for o in specs.values()) > 1}
    absent = []

    def take(name: str, dev: Device) -> None:
        free.remove(dev)
        p.known[dev.key] = name

    def kin(name: str) -> list[Device]:
        """The radios an entry may mean: those that fit, or for one of two that say
        the same any of its kind."""
        spec = specs[name]
        if name in twins:
            return [
                d
                for d in free
                if d.driver == spec.match.get("driver")
                and ("serial" not in spec.match or d.get("serial"))
            ]
        return [d for d in free if spec.matches(d)]

    def named_after(name: str, dev: Device) -> bool:
        return _rtl_name(dev) == re.sub(r"-\d+$", "", str(name))

    def order(name: str) -> int:
        """What says most about its radio first: a serial, and of two that say the
        same the one named after a stick that is here."""
        if name in twins:
            return 1 if any(named_after(name, d) for d in others) else 2
        return 0 if specs[name].match.get("serial") else 3

    claimed = {str(s.match.get("serial")) for n, s in specs.items() if n not in twins}
    others = [d for d in free if d.serial not in claimed]
    for name in sorted(specs, key=order):
        fits = [d for d in found if specs[name].matches(d)]
        if not fits and "serial" in specs[name].match:
            unresolved = [d for d in found if specs[name].matches_fallback(d)]
            if unresolved:
                p.unverified.update(unresolved)
                continue  # keep the original entry and its stations, even with --new-stations
        same = {d.key for d in fits if keys.count(d.key) > 1}
        if same:  # one serial on several sticks: nothing tells them apart
            p.known.update(dict.fromkeys(same, name))
            p.settled.add(name)
            continue
        may = kin(name)
        if not may:
            absent.append(name)
            continue
        dev = may[0]
        if len(may) > 1:
            like = [i for i, d in enumerate(may) if named_after(name, d)]
            dev = may[
                prompter.choose(
                    f"Which radio is {name} of the stations file?",
                    [f"{d.label or d.driver} [{d.serial}]" for d in may],
                    like[0] if like else 0,
                )
            ]
        take(name, dev)
        if name in twins or len(fits) > 1:
            key, value = _identity(dev)
            if specs[name].match.get(key) != value:
                p.devices[name]["match"] = {**p.devices[name]["match"], key: value}
                p.notes.append(f"{name}: now matched by {key} {value}")
    for dev in list(free):
        if not dev.get("serial"):
            continue  # replacing a saved radio below requires a reported serial
        gone = [n for n in absent if specs[n].match.get("driver") == dev.driver]
        if gone:
            pick = prompter.choose(
                f"{dev.label or dev.driver} [{dev.serial}] is not in the stations file. Is it",
                [
                    "an additional radio",
                    *(f"in place of {n}, which is not plugged in" for n in gone),
                ],
            )
            if pick:
                name = gone[pick - 1]
                absent.remove(name)
                take(name, dev)
                _pin(p.devices[name], dev.serial)
                if specs[name].ppm:
                    p.notes.append(f"{name}: ppm {specs[name].ppm:g} is of the radio before; "
                                   "measure it again")  # fmt: skip
    return absent


def _unconfirmed(old: Old) -> set[str]:
    """Radios with `xb200: auto` and no word that somebody confirmed it. An old
    wizard could set auto on every board, also on those matched by serial."""
    confirmed = {
        ln.removeprefix(XB200_CONFIRMATION).strip()
        for ln in old.text.splitlines()
        if ln.startswith(XB200_CONFIRMATION)
    }
    return {
        name
        for name, spec in old.conf.devices.items()
        if spec.options.get("xb200") == "auto" and spec.match.get("serial") not in confirmed
    }


def _confirmed(p: Proposal, unattended: bool) -> cfg.Config:
    """The file's settings with only the XB-200s that count as confirmed. Without
    anybody to ask, one in doubt on a radio that is plugged in stops the setup."""
    devices = dict(p.old.conf.devices)
    doubt = _unconfirmed(p.old)
    for name in p.known.values():
        spec = devices[name]
        if cfg.xb200_filter(spec.options) == "disabled":
            continue
        if unattended and (name in doubt or not spec.match.get("serial")):
            raise cfg.ConfigError(
                f"unconfirmed XB-200 for {name}, select --xb200-serial SERIAL or --no-xb200"
            )
        if name in doubt:
            # Interactive and explicitly targeted runs must opt in again for this board.
            options = {k: v for k, v in spec.options.items() if k != "xb200"}
            devices[name] = replace(spec, options=options)
    return replace(p.old.conf, devices=devices)


def merged(p: Proposal) -> tuple[str, bool]:
    """The file with the changes, and whether its comments could stay."""
    from . import editor

    data = p.as_dict()
    mark = "\ufeff" if p.old.text.startswith("\ufeff") else ""  # a byte order mark
    text = revise(p.old.text.removeprefix(mark), data)
    kept = text is not None
    if text is None:
        text = editor.render(data, "by `sdrbox setup`")
    doubt = _unconfirmed(p.old)
    conf = cfg.parse(data)
    auto = {
        spec.match.get("serial", ""): name in p.expanded or name not in doubt
        for name, spec in conf.devices.items()
        if spec.options.get("xb200") == "auto"
    }
    want = [XB200_CONFIRMATION + serial for serial, sure in auto.items() if sure]
    lines = [
        ln
        for ln in text.splitlines(keepends=True)
        if not ln.startswith(XB200_CONFIRMATION) or ln.rstrip() in want
    ]
    new = [f"{ln}\n" for ln in want if not any(old.rstrip() == ln for old in lines)]
    top = next((i for i, ln in enumerate(lines) if not ln.startswith("#")), len(lines))
    return "".join([mark, *lines[:top], *new, *lines[top:]]), kept


def _say_what_changes(was: dict[str, Any], now: dict[str, Any], out) -> None:
    came, changed, gone = [], [], []
    for section, kind in (("devices", "radio"), ("stations", "station")):
        a, b = was.get(section) or {}, now.get(section) or {}
        for said, names in (
            (came, [n for n in b if n not in a]),
            (changed, [n for n in b if n in a and a[n] != b[n]]),
            (gone, [n for n in a if n not in b]),
        ):
            if names:
                said.append(_names(kind, names))
    for key in now:
        if key not in ("devices", "stations") and now[key] != was.get(key):
            (changed if key in was else came).append(f"{key}:")
    for word, said in (("New", came), ("Changed", changed), ("Goes", gone)):
        if said:
            out.write(f"{word}: {', '.join(said)}\n")
    out.write("Everything else stays as it is.\n")


# -- where the box stands ----------------------------------------------------------


def _suggested(p: Proposal, out) -> list[tuple[str, str]]:
    """Regions for the saved position, with the reason for each."""
    from .invent import PanelError
    from .location import LocationError, standing

    try:
        here = standing(p.old.conf)
        return regions.near(*here) if here else []
    except (LocationError, PanelError, cfg.ConfigError) as exc:
        out.write(f"note: no regions suggested from the saved position: {exc}\n")
        return []


def locate(p: Proposal, said: dict[str, Any], call: str, prompter: Prompter) -> None:
    """`licence:` and `regions:`: what the command line says, and what the saved
    position suggests. A list in the file is its owner's. Setup only offers to add to it."""
    out = prompter.out
    if licence := said.get("licence"):
        now = p.old.data.get("licence")
        now = now if isinstance(now, dict) else {}
        call_now = str(now.get("callsign") or "").upper()
        if (regions.country_code(now.get("country")), licence.get("callsign", call_now)) != (
            licence["country"],
            call_now,
        ):
            p.place["licence"] = {**now, **licence}
    mine = p.old.data.get("regions")
    listed = "regions" in p.old.data
    have = [mine] if isinstance(mine, str) else mine or []
    if not isinstance(have, list):
        return  # `sdrbox check` says what is wrong with it
    codes = [regions.country_code(c) for c in have]
    by_call = regions.names_a_place(call)
    named = said.get("regions", [])
    near = _suggested(p, out)
    if by_call and near and near[0][0] not in named:
        out.write(f"note: {call} says another country than the saved position; "
                  "set the position again\n")  # fmt: skip
        near = []
    first = [c for c in named if c not in codes] if by_call or not (listed or near) else []
    more = [(code, why) for code, why in near if code not in codes and code not in first]
    if first:
        out.write(f"Regions to receive in: {first[0]}, from {call or 'the country'}\n")
    if more:
        out.write("Regions to receive in, from the saved position (docs/regions.md):\n")
        out.write("".join(f"  {code:<5} {why}\n" for code, why in more))
        names = ", ".join(code for code, _why in more)
        ask = f"Add {names} to regions: [{', '.join(codes)}]?" if listed else f"Receive in {names}?"
        if not prompter.yes_no(ask, not listed):
            more = []
            first = first or ([] if listed else named)
    if first or more:
        p.place["regions"] = [*first, *have, *(code for code, _why in more)]


def write_with_backup(path: Path, text: str, out) -> Path | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = was = None
    if path.exists():
        was = path.stat()
        backup = path.with_name(f"{path.name}.{datetime.now():%Y%m%d-%H%M%S}.bak")
        shutil.copy2(path, backup)
        out.write(f"Backup: {backup}\n")
    newline = newline_of(path)
    real = Path(os.path.realpath(path))  # a link stays one: the file may be in a repository
    fd, tmp = tempfile.mkstemp(dir=real.parent, prefix=f".{real.name}.")
    try:
        with os.fdopen(fd, "w", newline=newline) as fh:
            fh.write(text)
        if was and hasattr(os, "chown"):  # its group may be allowed to write it (--allow-edit)
            with contextlib.suppress(PermissionError):
                os.chown(tmp, was.st_uid, was.st_gid)
        os.chmod(tmp, stat.S_IMODE(was.st_mode) if was else 0o644)
        fileio.replace(tmp, real)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    out.write(f"Wrote {path}\n")
    return backup


def _edited_by_admin(path: Path, pristine: Path) -> bool:
    if not path.exists():
        return False
    if not pristine.exists():
        return True  # no reference copy: assume a person wrote it
    return path.read_bytes() != pristine.read_bytes()


def _systemctl(out, runner, *args: str) -> bool | None:
    """Run systemctl for sdrbox.service. None when there is no systemd."""
    try:
        res = runner(["systemctl", *args, "sdrbox.service"], check=False)
    except FileNotFoundError:
        out.write("systemctl not found: start sdrbox yourself (sdrbox serve)\n")
        return None
    return getattr(res, "returncode", 0) == 0


def _enable_service(out, runner) -> None:
    # Restart, not start: the dashboard may run already, without radios
    # (firstrun.py), and has to read the new stations file.
    done = _systemctl(out, runner, "enable")
    if done:
        done = _systemctl(out, runner, "restart", "--no-block")
    if done:
        out.write("Enabled and started sdrbox.service\n")
    elif done is not None:
        out.write("warning: could not enable sdrbox.service; run: systemctl enable --now sdrbox\n")


def _start_without_radios(out, runner) -> None:
    """Show the dashboard, which has a button for the same setup. Not enabled:
    until radios are found, each boot comes through here."""
    if _systemctl(out, runner, "start", "--no-block"):
        out.write("Started the dashboard: plug radios in and press Find radios there.\n")


def _new_file(
    args,
    old: Old,
    found: list[Device],
    prompter: Prompter,
    board: boards.Board,
    said: dict[str, Any],
    call: str,
) -> tuple[Proposal, str, cfg.Config]:
    """What setup proposes, as text and as the configuration it means."""
    out = prompter.out
    p = Proposal(old=old)
    locate(p, said, call, prompter)
    serial = getattr(args, "xb200_serial", None)
    previous = None
    if old.data:
        keep(p, old, found, prompter, getattr(args, "new_stations", False))
        if args.xb200 is not False and not board.edge:
            previous = _confirmed(p, args.yes and args.xb200 is None and not serial)
        if p.settled:
            out.write(f"In the file already, with stations: {', '.join(sorted(p.settled))}\n")
    propose(
        found,
        prompter,
        spyverter=args.spyverter,
        xb200=args.xb200,
        board=board,
        xb200_serial=serial,
        previous=previous,
        start=p,
    )
    if not old.data:
        text = render(p)
        out.write("\nProposed stations file:\n\n" + text + "\n")
    else:
        text, kept = merged(p)
        if not kept:
            p.notes.append("this layout cannot be changed in place: the file is written "
                           "anew, and only the backup has its comments")  # fmt: skip
        if p.settled and getattr(args, "profile", "auto") != "auto":
            p.notes.append("--profile counts for the radios that get stations now; "
                           "--new-stations makes those of the others anew")  # fmt: skip
    conf = _checked(yaml.safe_load(text))
    for name, r in cfg.resolve(conf, found).items():
        if r.device is None and (r.problem != "not plugged in" or not old.data):
            p.notes.append(f"device {name!r}: {r.problem}")
    p.notes += regions.licence_notes(conf)
    before, now = (regions.aprs_hz(cfg.with_location(c)) for c in (old.conf, conf))
    if p.place and before != now:
        stay = [
            n for n, st in conf.stations.items() if st.decoder == "direwolf" and st.freq == before
        ]
        if stay := [n for n in stay if n in old.conf.stations]:
            p.notes.append(f"APRS is on {now / 1e6:.3f} MHz here; {_names('station', stay)} stays "
                           f"on {before / 1e6:.3f} MHz until you change it")  # fmt: skip
    p.notes += _treble(old.conf, conf)
    return p, text, conf


def _treble(old: cfg.Config, new: cfg.Config) -> list[str]:
    """What another country changes for the FM stations that were in the file before."""
    was, now = (regions.receiving(cfg.with_location(c))["deemphasis_us"] for c in (old, new))
    if was == now:
        return []
    out = []
    known = [st for name, st in new.stations.items() if name in old.stations]
    if names := [st.name for st in known if commands.countrys_treble(st)]:
        out.append(f"broadcast FM has the treble for {now} µs here, not {was}: "
                   f"{_names('station', names)} from the next start on")  # fmt: skip
    if names := [st.name for st in known if st.extra.get("deemphasis", now) != now]:
        out.append(f"broadcast FM has the treble for {now} µs here: {_names('station', names)} "
                   "with a `deemphasis:` of its own until you change it")  # fmt: skip
    return out


def run_setup(
    args, out, ask: Ask | None = None, runner=subprocess.run, backend: Backend | None = None
) -> int:
    from .cli import make_backend

    path = Path(args.config)
    marker = Path(args.marker)
    firstboot = args.firstboot
    if firstboot and marker.exists():
        out.write(f"Already configured ({marker} exists); nothing to do.\n")
        return 0

    call, country = getattr(args, "callsign", None) or "", getattr(args, "country", None) or ""
    keeps = firstboot and _edited_by_admin(path, Path(args.pristine))
    try:
        said = regions.suggest(call, country) if call or country else {}
        old = Old() if keeps else read_old(path, Path(args.pristine))
    except (cfg.ConfigError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    # Radios in the file count too: without its driver one would seem to be gone.
    extras = {*getattr(args, "extra_driver", ()), *local_drivers(old.conf.devices.values())}
    extras = sorted(extras.difference(LOCAL_DRIVERS))
    if (
        len(getattr(args, "extra_driver", ())) > MAX_EXTRA_DRIVERS
        or len(extras) > MAX_EXTRA_DRIVERS
    ):
        out.write(f"Specify at most {MAX_EXTRA_DRIVERS} extra drivers.\n")
        return 2
    backend = backend or make_backend(args.simulate)
    if isinstance(backend, SoapyBackend):
        found = backend.enumerate(local_drivers=(*LOCAL_DRIVERS, *extras))
    else:
        found = backend.enumerate()
    if not found:
        where = "`sdrbox drivers`" if WINDOWS else "`lsusb`"
        out.write(f"No radios found. Plug them in, check {where}, then run `sdrbox setup`.\n")
        out.write("For another local driver try, for example, sdrbox setup --extra-driver lime.\n")
        if firstboot:
            out.write("First boot setup will try again on the next boot.\n")
            if not args.dry_run and not WINDOWS:
                _start_without_radios(out, runner)
            return 0
        return 1
    out.write(f"Found {len(found)} radio(s):\n")
    for d in found:
        out.write(f"  {d.key:<40} {d.label}\n")

    if keeps:
        out.write(f"{path} was edited by hand; keeping it.\n")
    else:
        prompter = Prompter(out, ask, assume_yes=args.yes or firstboot)
        board = _board(getattr(args, "profile", "auto"))
        if board.edge:
            out.write(f"Edge-node profile for this {board.model} ({board.advice}).\n")
        try:
            p, text, conf = _new_file(args, old, found, prompter, board, said, call)
            if not args.simulate:
                _check_xb200(conf, p.expanded, out)
        except (cfg.ConfigError, yaml.YAMLError) as exc:
            out.write(f"error: proposed file is invalid or unsafe: {exc}\nNothing written.\n")
            return 2
        for note in p.notes:
            out.write(f"note: {note}\n" if not note.startswith("WARNING") else f"{note}\n")
        if old.text == text:
            out.write(f"{path} already says this; nothing to write.\n")
        else:
            if old.text:
                diff = difflib.unified_diff(
                    old.text.splitlines(keepends=True),
                    text.splitlines(keepends=True),
                    fromfile=str(path),
                    tofile=f"{path} (proposed)",
                )
                out.write("\nChanges:\n" + "".join(diff) + "\n")
            if old.data:
                _say_what_changes(old.data, p.as_dict(), out)
            if args.dry_run:
                out.write("Dry run: nothing written.\n")
                return 0
            if not prompter.yes_no(f"Write {path}?", True):
                out.write("Nothing written.\n")
                return 0
            # The questions take minutes, and the dashboard edits this file too.
            if (path.read_text() if path.exists() else "") != old.text:
                out.write(f"error: {path} was changed meanwhile; run setup again\n"
                          "Nothing written.\n")  # fmt: skip
                return 2
            try:
                write_with_backup(path, text, out)
            except OSError as exc:  # without sudo, or a full disk
                out.write(f"{path} stays as it was. As another user try sudo.\nerror: {exc}\n")
                return 2

    if firstboot:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"configured by sdrbox setup --firstboot on {datetime.now():%F %T}\n")
        if not WINDOWS:
            _enable_service(out, runner)
    elif WINDOWS and not args.dry_run:
        out.write("Next: close the dashboard's window and start it again.\n")
    elif not args.dry_run:
        # enable --now would leave a dashboard that runs already with the old file.
        out.write(
            "Next: sdrbox check && sudo systemctl enable sdrbox && sudo systemctl restart sdrbox\n"
        )
    return 0


def _board(profile: str) -> boards.Board:
    detected = boards.detect()
    if profile == "full":
        return boards.PC
    if profile == "edge" and not detected.edge:
        return boards.PI4  # an edge node on other hardware: the Pi 4 limits
    return detected


def cmd_setup(args, out) -> int:
    return run_setup(args, out)


def _extra_driver(name: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) or name.lower() in {"audio", "remote"}:
        raise argparse.ArgumentTypeError("expected a local radio driver name, e.g. lime")
    return name


def add_commands(sub) -> None:
    p = sub.add_parser(
        "setup",
        help="detect the radios and write a stations file (first-boot wizard)",
        description="Detect the radios, propose a stations file, show the diff, write it.",
    )
    p.add_argument(
        "--extra-driver",
        type=_extra_driver,
        action="append",
        default=[],
        metavar="NAME",
        help="also look for a local SoapySDR driver, e.g. lime or uhd (repeatable)",
    )
    p.add_argument("-y", "--yes", action="store_true", help="take every default, ask nothing")
    p.add_argument("--dry-run", action="store_true", help="show the proposal, write nothing")
    p.add_argument(
        "--new-stations",
        action="store_true",
        help="make the stations of every radio that is plugged in anew (default: those in the "
        "file stay)",
    )
    p.add_argument(
        "--spyverter",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Airspy has a SpyVerter attached (default: ask; no with --yes)",
    )
    p.add_argument(
        "--xb200",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="confirm XB-200 on the only Classic, J62 disconnected (default: off on new setups)",
    )
    p.add_argument(
        "--xb200-serial",
        metavar="SERIAL",
        help="confirm XB-200 for this Classic serial when several radios are present",
    )
    p.add_argument(
        "--firstboot",
        action="store_true",
        help="non-interactive first-boot mode: keep a hand-edited file, mark the box "
        "configured and enable sdrbox.service",
    )
    p.add_argument(
        "--profile",
        choices=("auto", "edge", "full"),
        default="auto",
        help="edge: Raspberry Pi node (local decoders, wideband radios shared); "
        "full: the PC box; auto: edge on a Raspberry Pi (default)",
    )
    p.add_argument(
        "--callsign",
        help="your amateur call: writes licence: and regions:, and picks the APRS frequency",
    )
    p.add_argument(
        "--country",
        metavar="CODE",
        help="ISO code of the country, e.g. CH or US (default: from the callsign)",
    )
    p.add_argument("--marker", default=str(MARKER), help=argparse.SUPPRESS)
    p.add_argument("--pristine", default=str(PRISTINE), help=argparse.SUPPRESS)
    # Also accepted after the subcommand: `sdrbox setup --simulate demo`.
    p.add_argument("--config", default=argparse.SUPPRESS, help="stations file to write")
    p.add_argument("--simulate", default=argparse.SUPPRESS, metavar="FILE|demo")
    p.set_defaults(func=cmd_setup)
