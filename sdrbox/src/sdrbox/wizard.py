"""`sdrbox setup`: find the radios, propose a stations file, write it.

The wizard knows the radios this box is built around and what each is good
at: two RTL sticks share ADS-B and ISM/airband, the Airspy gets every band
it reaches in OpenWebRX+ (24 MHz-1.8 GHz, plus HF only when a SpyVerter is
declared), the bladeRF reaches 6 m
and 2 m only with an XB-200, and the HackRF stays free because it is the TX
device. Anything else it finds is listed and left free.

On a Raspberry Pi (board.py) it proposes the edge-node profile instead: RTL
sticks run local decoders (ADS-B, rtl_433, APRS on a Pi 4), nothing needs
OpenWebRX+ or Docker, and the Airspy, bladeRF and HackRF stay free so the main
box can use them over the network through SoapyRemote.

On Windows (docs/windows.md) there is no OpenWebRX+ or acarsdec, so it proposes
the decoders that run there, on every radio.

Interactive by default (plain questions on the terminal). `--yes` takes the
default answer to every question, and `--firstboot` is what
sdrbox-firstboot.service runs at every boot until radios were found. Without
radios it starts the dashboard, whose "Find radios" button runs it again
(firstrun.py).
"""

from __future__ import annotations

import argparse
import difflib
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from . import board as boards
from . import config as cfg
from . import regions
from .inventory import LOCAL_DRIVERS, MAX_EXTRA_DRIVERS, Backend, Device, SoapyBackend
from .oscompat import WINDOWS
from .paths import native
from .units import parse_hz

MARKER = native("/etc/sdrbox/.configured")
# Untouched copy of the packaged stations.yaml; an /etc file that still
# matches it was never edited, so first boot may replace it. The Windows
# launchers name the copy in the program's own folder.
PRISTINE = native("/usr/share/sdrbox/stations.example.yaml")
if WINDOWS and os.environ.get("SDRBOX_PRISTINE"):
    PRISTINE = Path(os.environ["SDRBOX_PRISTINE"])

XB200_CONFIRMATION = "# XB-200 confirmed for Classic serial "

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


@dataclass
class Proposal:
    devices: dict[str, dict[str, Any]] = field(default_factory=dict)
    stations: dict[str, dict[str, Any]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    # `regions:` and `licence:`, when a country or call was given.
    place: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"devices": self.devices, "stations": self.stations, **self.place}

    def tuning(self, feature: str, freq: str) -> dict[str, Any]:
        """The frequency of a decoder, and its channels, where the box stands."""
        here = regions.features(cfg.Config({}, {}, sections=self.place)).get(feature) or {}
        if "freq" in here:
            freq = f"{here['freq'] / 1e6:.6g}M"
        return {"freq": freq, **here.get("fields", {})}


def model(device: Device) -> str:
    """Which known radio this is, from the driver and the label."""
    label = device.label.lower()
    if device.driver == "rtlsdr":
        if "nesdr" in label or "nooelec" in label:
            return "nesdr"
        if "blog" in label or "generic rtl2832u" in label:
            return "rtl-v3"
        return "rtlsdr"
    if device.driver in ("airspy", "bladerf", "hackrf"):
        return device.driver
    return "unknown"


def _unique(name: str, used: dict[str, Any]) -> str:
    out, n = name, 2
    while out in used:
        out, n = f"{name}-{n}", n + 1
    return out


def _match(device: Device, found: list[Device]) -> dict[str, str]:
    """Match by driver when it is the only one of its kind, else by serial too."""
    same = [d for d in found if d.driver == device.driver]
    if len(same) == 1:
        return {"driver": device.driver}
    return {"driver": device.driver, "serial": device.serial}


def _add_device(p: Proposal, name: str, dev: Device, found: list[Device], **options: str) -> str:
    name = _unique(name, p.devices)
    entry: dict[str, Any] = {"match": _match(dev, found)}
    if options:
        entry["options"] = dict(options)
    p.devices[name] = entry
    return name


def _add_station(p: Proposal, name: str, **fields: Any) -> None:
    p.stations[_unique(name, p.stations)] = fields


def _rtl_name(device: Device) -> str:
    kind = model(device)
    return kind if kind in ("rtl-v3", "nesdr") else "rtl"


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
    # ADS-B gets the V3 (TCXO, bias tee) and ISM/airband the NESDR when both are here.
    rank = {"rtl-v3": 0, "nesdr": 1}
    rtls = sorted(rtls, key=lambda d: (rank.get(model(d), 2), d.serial))
    adsb_idx = 0
    if len(rtls) > 1:
        adsb_idx = prompter.choose(
            "Two or more RTL sticks: which one does ADS-B (1090 MHz, around the clock)?",
            [f"{d.label or d.driver} [{d.serial}]" for d in rtls],
        )
    adsb = rtls[adsb_idx]
    others = [d for i, d in enumerate(rtls) if i != adsb_idx]
    name = _add_device(p, _rtl_name(adsb), adsb, found)
    _add_station(p, "adsb", device=name, run="decoder", decoder="readsb", freq="1090M", rate="2.4M")
    if not others:
        _add_station(
            p, "ism", device=name, run="decoder", decoder="rtl_433", freq="433.92M", autostart=False
        )
        return
    second = others[0]
    name = _add_device(p, _rtl_name(second), second, found)
    _add_station(p, "ism", device=name, run="decoder", decoder="rtl_433", freq="433.92M")
    if not board.edge:  # an edge node has no OpenWebRX+
        _add_station(
            p, "airband", device=name, run="openwebrx", profiles=["airband"], autostart=False
        )
    if len(others) > 1 and board.key == "pi3":
        # Two decoders already fill a Pi 3's USB 2 link next to Ethernet.
        for extra in others[1:]:
            name = _add_device(p, _rtl_name(extra), extra, found)
            _add_station(p, f"{name}-free", device=name, run="free")
        p.notes.append(
            "Raspberry Pi 3: only two RTL decoders autostart; the other sticks are left "
            "free (move them to a Pi 4 or the main box)"
        )
        return
    if len(others) > 1:
        # A third stick listens to APRS (144.800 MHz unless the country has its own).
        third = others[1]
        name = _add_device(p, _rtl_name(third), third, found)
        _add_station(
            p, "aprs", device=name, run="decoder", decoder="direwolf", **p.tuning("aprs", "144.8M")
        )
    for extra in others[2:]:
        name = _add_device(p, _rtl_name(extra), extra, found)
        _add_station(p, f"{name}-free", device=name, run="free")


def _airspy(
    p: Proposal, dev: Device, found: list[Device], prompter: Prompter, spyverter: bool | None
) -> None:
    if prompter.yes_no(
        f"Airspy {dev.serial}: is a SpyVerter (HF upconverter) attached?", False, spyverter
    ):
        # The SpyVerter is powered from the Airspy bias tee and shifts HF up by 120 MHz.
        # Only when the user says so: an Airspy without one hears nothing below 24 MHz.
        # OpenWebRX+ powers it (bias tee) and adds the 120 MHz LO on the HF bands only.
        name = _add_device(p, "airspy", dev, found)
        p.devices[name]["upconverter"] = "spyverter"
        _add_station(p, "hf", device=name, run="openwebrx", profiles=["all"])
        p.notes.append("Airspy: HF through the SpyVerter (120 MHz LO on HF bands) and VHF/UHF")
    else:
        name = _add_device(p, "airspy", dev, found)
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
    options = {}
    if enabled:
        options["xb200"] = old if old and old != "disabled" else "auto"
    elif eligible and old == "disabled" and choice is None:
        options["xb200"] = "disabled"
    name = _add_device(p, "bladerf", dev, found, **options)
    if options:
        p.devices[name]["match"]["serial"] = dev.serial
    if not enabled:
        p.notes.append(f"{dev.key}: no XB-200 requested, using the native tuning range")
    return name, enabled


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


def _windows(p: Proposal, name: str, *, first: bool, from_hz: float = 0) -> None:
    """The decoders for one radio on Windows. The first radio starts with the
    sensors, since anyone has some around; everything else waits for a click."""
    for station, decoder, freq in WINDOWS_STATIONS:
        if parse_hz(freq) >= from_hz:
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
    for dev in sorted(found, key=lambda d: d.driver != "rtlsdr"):
        kind, first = model(dev), not any("autostart" not in s for s in p.stations.values())
        if dev.driver == "rtlsdr":
            _windows(p, _add_device(p, _rtl_name(dev), dev, found), first=first)
        elif kind == "airspy":
            _windows(p, _add_device(p, "airspy", dev, found), first=first)
        elif kind == "bladerf":
            name, low = _bladerf(p, dev, found, prompter, choice(dev), previous)
            _windows(p, name, first=first, from_hz=0 if low else BLADERF_NATIVE_HZ)
        elif kind == "hackrf":
            name = _add_device(p, "hackrf", dev, found)
            _windows(p, name, first=first)
        else:
            name = _add_device(p, dev.driver, dev, found)
            _add_station(p, f"{name}-free", device=name, run="free")
            p.notes.append(f"{dev.key}: not a radio sdrbox knows; left free")


def _check_xb200(conf: cfg.Config, out) -> None:
    """Verify only the serial explicitly selected for expansion. Never change J62."""
    from . import firmware, firmware_bladerf

    for spec in conf.devices.values():
        if spec.match.get("driver") != "bladerf" or cfg.xb200_filter(spec.options) == "disabled":
            continue
        serial = spec.match["serial"]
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


def _edge_shared(p: Proposal, dev: Device, found: list[Device], board: boards.Board) -> None:
    """On an edge node a wideband radio stays free, lent to the main box by SoapyRemote."""
    kind = model(dev)
    name = _add_device(p, kind, dev, found)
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
    place: dict[str, Any] | None = None,
) -> Proposal:
    blades = [d for d in found if d.driver == "bladerf"]
    if board.edge and (xb200 or xb200_serial is not None):
        raise cfg.ConfigError("configure XB-200 on a full profile, edge radios are shared")
    if xb200_serial is not None:
        if xb200 is False or not xb200_serial or sum(d.serial == xb200_serial for d in blades) != 1:
            raise cfg.ConfigError("--xb200-serial needs one matching bladeRF and no --no-xb200")
    elif xb200 and len(blades) != 1:
        raise cfg.ConfigError("select a single Classic with --xb200-serial SERIAL")
    p = Proposal(place=place or {})

    def choice_for(dev: Device) -> bool | None:
        if xb200_serial is not None:
            return True if dev.serial == xb200_serial else None
        return xb200

    if WINDOWS if windows is None else windows:
        _propose_windows(p, found, prompter, choice_for, previous)
        return p
    _rtl(p, [d for d in found if d.driver == "rtlsdr"], found, prompter, board)
    for dev in found:
        kind = model(dev)
        if board.edge and kind in ("airspy", "bladerf", "hackrf"):
            _edge_shared(p, dev, found, board)
        elif kind == "airspy":
            _airspy(p, dev, found, prompter, spyverter)
        elif kind == "bladerf":
            name, low = _bladerf(p, dev, found, prompter, choice_for(dev), previous)
            station = "vhf-uhf" if low else "uhf"
            _add_station(p, station, device=name, run="openwebrx", profiles=["all"])
        elif kind == "hackrf":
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
            name = _add_device(p, dev.driver, dev, found)
            _add_station(p, f"{name}-free", device=name, run="free")
            p.notes.append(f"{dev.key}: not a radio sdrbox knows; left free")
    return p


def _flow(value: Any) -> str:
    return yaml.safe_dump(value, default_flow_style=True, sort_keys=False, width=10**6).strip()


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
    lines += [f"  {(n + ':').ljust(width)} {_flow(v)}" for n, v in p.devices.items()]
    lines += ["", "stations:"]
    lines += [f"  {(n + ':').ljust(width)} {_flow(v)}" for n, v in p.stations.items()]
    if p.place:
        lines += ["", "# Where the box listens, and whose licence counts (docs/regions.md)."]
        lines += [f"{k}: {_flow(v)}" for k, v in p.place.items()]
    return "\n".join(lines) + "\n"


def _body(text: str) -> list[str]:
    """Ignore timestamps, but persist a new confirmation even on identical YAML."""
    return [
        ln
        for ln in text.splitlines(keepends=True)
        if not ln.startswith("#") or ln.startswith(XB200_CONFIRMATION)
    ]


def _previous_setup(text: str, unattended: bool) -> cfg.Config:
    """An old wizard could set auto on every board, including serial-pinned entries."""
    conf = cfg.parse(yaml.safe_load(text) or {})
    confirmed = {
        ln.removeprefix(XB200_CONFIRMATION)
        for ln in text.splitlines()
        if ln.startswith(XB200_CONFIRMATION)
    }
    devices = dict(conf.devices)
    for name, spec in conf.devices.items():
        if spec.options.get("xb200") != "auto" or spec.match.get("serial") in confirmed:
            continue
        if unattended:
            raise cfg.ConfigError(
                f"unconfirmed XB-200 for {name}, select --xb200-serial SERIAL or --no-xb200"
            )
        # Interactive and explicitly targeted runs must opt in again for this board.
        devices[name] = replace(
            spec, options={k: v for k, v in spec.options.items() if k != "xb200"}
        )
    return replace(conf, devices=devices)


def write_with_backup(path: Path, text: str, out) -> Path | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if path.exists():
        backup = path.with_name(f"{path.name}.{datetime.now():%Y%m%d-%H%M%S}.bak")
        shutil.copy2(path, backup)
        out.write(f"Backup: {backup}\n")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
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

    call, country = getattr(args, "callsign", None), getattr(args, "country", None)
    try:
        place = regions.suggest(call or "", country or "") if call or country else {}
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    extras = getattr(args, "extra_driver", ())
    if len(extras) > MAX_EXTRA_DRIVERS:
        out.write(f"Specify at most {MAX_EXTRA_DRIVERS} extra drivers.\n")
        return 2
    backend = backend or make_backend(args.simulate)
    if isinstance(backend, SoapyBackend):
        drivers = tuple(dict.fromkeys((*LOCAL_DRIVERS, *extras)))
        found = backend.enumerate(local_drivers=drivers)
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

    if firstboot and _edited_by_admin(path, Path(args.pristine)):
        out.write(f"{path} was edited by hand; keeping it.\n")
    else:
        prompter = Prompter(out, ask, assume_yes=args.yes or firstboot)
        board = _board(getattr(args, "profile", "auto"))
        if board.edge:
            out.write(f"Edge-node profile for this {board.model} ({board.advice}).\n")
        old = path.read_text() if path.exists() else ""
        try:
            previous = None
            if old and not firstboot and args.xb200 is not False:
                unattended = (
                    args.yes and args.xb200 is None and not getattr(args, "xb200_serial", None)
                )
                previous = _previous_setup(old, unattended)
                if unattended:
                    for spec in previous.devices.values():
                        if cfg.xb200_filter(spec.options) == "disabled":
                            continue
                        if board.edge or not any(
                            device.driver == "bladerf"
                            and spec.match.get("serial")
                            and spec.matches(device)
                            for device in found
                        ):
                            raise cfg.ConfigError(
                                f"cannot confirm XB-200 for {spec.name}, select --xb200-serial "
                                "SERIAL or --no-xb200"
                            )
            proposal = propose(
                found,
                prompter,
                spyverter=args.spyverter,
                xb200=args.xb200,
                board=board,
                xb200_serial=getattr(args, "xb200_serial", None),
                previous=previous,
                place=place,
            )
            text = render(proposal)
            conf = cfg.parse(yaml.safe_load(text))
            if not args.simulate:
                _check_xb200(conf, out)
        except (cfg.ConfigError, yaml.YAMLError) as exc:
            out.write(f"error: proposed file is invalid or unsafe: {exc}\n")
            return 2
        for name, r in cfg.resolve(conf, found).items():
            if r.device is None:
                proposal.notes.append(f"device {name!r}: {r.problem}")
        out.write("\nProposed stations file:\n\n" + text + "\n")
        for note in proposal.notes:
            out.write(f"note: {note}\n")
        if old and _body(old) == _body(text):
            out.write(f"{path} already says this; nothing to write.\n")
        else:
            if old:
                diff = difflib.unified_diff(
                    old.splitlines(keepends=True),
                    text.splitlines(keepends=True),
                    fromfile=str(path),
                    tofile=f"{path} (proposed)",
                )
                out.write("\nChanges:\n" + "".join(diff) + "\n")
            if args.dry_run:
                out.write("Dry run: nothing written.\n")
                return 0
            if not prompter.yes_no(f"Write {path}?", True):
                out.write("Nothing written.\n")
                return 0
            write_with_backup(path, text, out)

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
