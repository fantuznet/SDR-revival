"""`sdrbox drivers`: the USB driver each radio has on Windows, and WinUSB for it.

A radio is reached through libusb, which on Windows needs a generic USB driver
on the device. An Airspy and a HackRF ask Windows for WinUSB themselves. An
RTL-SDR comes up as a TV receiver or without any driver, and a bladeRF without
one, so until now each needed Zadig once.

    sdrbox drivers                 what is plugged in and whether it is ready
    sdrbox drivers install         give the radios that need it WinUSB
    sdrbox drivers restore 77771   back to the driver Windows would choose

`install` assigns the WinUSB driver that Windows itself carries (winusb.py), to
the radios in RADIOS and nothing else. The part that changes a driver runs in a
second process behind Windows' administrator prompt and looks the devices up
again there, so it cannot be told to touch any other device.

The service's health check names a radio without its driver, because SoapySDR
does not list it at all.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from . import winusb
from .extensions import Extension
from .winusb import UsbNode, WinError

WINDOWS = sys.platform == "win32"
START_MENU = "Start menu > SDR box > Radio drivers"

# vendor and product number -> what it is. The RTL2832U has two functions: the
# samples are on the first, the remote control on the second.
RADIOS = {
    ("0BDA", "2838"): "RTL-SDR",
    ("0BDA", "2832"): "RTL-SDR",
    ("1D50", "60A1"): "Airspy",
    ("03EB", "800C"): "Airspy HF+",
    ("1D50", "6089"): "HackRF One",
    ("2CF0", "5246"): "bladeRF",
    ("2CF0", "5250"): "bladeRF 2.0 micro",
    ("1D50", "6066"): "bladeRF",  # FX3 firmware older than 2.0.0
}
# The SoapySDR driver of each.
SOAPY = {
    "RTL-SDR": "rtlsdr",
    "Airspy": "airspy",
    "Airspy HF+": "airspyhf",
    "HackRF One": "hackrf",
    "bladeRF": "bladerf",
    "bladeRF 2.0 micro": "bladerf",
}
ID_RE = re.compile(r"^USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})(?:&REV_[0-9A-F]+)?(?:&MI_(\d\d))?$")

# Drivers libusb works through, by service name. Zadig offers the last two.
USABLE = {"winusb", "libusbk", "libusb0"}
COMPOSITE = "usbccgp"  # Windows' own parent of a device with several functions


@dataclass(frozen=True)
class Radio:
    name: str
    serial: str
    node: UsbNode

    @property
    def label(self) -> str:
        return f"{self.name} {self.serial}".strip()

    @property
    def ready(self) -> bool:
        service = self.node.service.lower()
        # libusb finds a WinUSB device by its interface GUID; the others bring their own.
        return service in USABLE and not self.node.problem and (service != "winusb" or self.guid)

    @property
    def guid(self) -> bool:
        return self.node.has_guid

    @property
    def replaces(self) -> str:
        """The working driver another program may rely on, '' when there is none."""
        node = self.node
        if not node.service or node.service.lower() in USABLE:
            return ""
        return " ".join(part for part in (node.maker, node.name) if part) or node.service

    @property
    def state(self) -> str:
        if self.ready:
            return "ready"
        if self.replaces:
            return f"has another driver: {self.replaces}"
        if self.node.problem and self.node.service:
            return f"did not start (Device Manager code {self.node.problem})"
        return "needs WinUSB"


def _serial(node: UsbNode) -> str:
    """The USB serial number in Windows' name for the device. A device without
    one has a made-up part with '&' there; a function of a device has its parent's."""
    for instance in (node.instance, node.parent):
        head, _, last = instance.rpartition("\\")
        if head.upper().startswith("USB\\VID_") and last and "&" not in last:
            return last
    return ""


def usb_serial(serial: str) -> str:
    """The serial number as SoapySDR gives it, in lower case: Windows writes it
    in capitals, and an Airspy puts "AIRSPY SN:" in front of its own."""
    return serial.lower().rpartition("sn:")[2]


def radios(nodes: Iterable[UsbNode]) -> list[Radio]:
    """The receivers among Windows' USB devices, each by the function that
    carries its samples."""
    out = []
    for node in nodes:
        for hardware_id in node.hardware_ids:
            match = ID_RE.match(hardware_id.upper())
            name = RADIOS.get((match[1], match[2])) if match else None
            if not match or not name:
                continue
            if match[3] in (None, "00") and node.service.lower() != COMPOSITE:
                out.append(Radio(name, _serial(node), node))
            break
    return sorted(out, key=lambda r: (r.name, r.serial, r.node.instance))


def plugged_in() -> list[Radio]:
    return radios(winusb.usb_nodes())


# -- the part that runs as administrator ---------------------------------------


def change(action: Callable[[str], bool], instances: Iterable[str], out) -> int:
    """Run `action` on the radios among `instances`. The exit code tells the
    process that asked: 0, 3010 (restart Windows) or Windows' error number."""
    known = {r.node.instance.upper(): r for r in plugged_in()}
    reboot, failed = False, 0
    for instance in instances:
        radio = known.get(instance.upper())
        if radio is None:
            out.write(f"{instance}: not a radio that is plugged in\n")
            failed = failed or 1
            continue
        try:
            reboot = action(radio.node.instance) or reboot
        except WinError as exc:
            out.write(f"{radio.label}: {exc}\n")
            failed = failed or exc.code
    return failed or (winusb.REBOOT_REQUIRED if reboot else 0)


def apply_argv(verb: str, instances: list[str]) -> list[str]:
    # -I: nothing from this user's environment or folder gets into that process.
    return [sys.executable, "-I", "-m", "sdrbox", "drivers", verb, "--apply", *instances]


def elevated(verb: str, instances: list[str], out) -> int:
    """The same `change`, here when this is an administrator, else behind the prompt."""
    if winusb.is_admin():
        return change(ACTIONS[verb], instances, out)
    out.write("Windows asks for administrator rights now.\n")
    out.flush()
    return winusb.run_as_admin(apply_argv(verb, instances))


ACTIONS: dict[str, Callable[[str], bool]] = {
    "install": winusb.assign_winusb,
    "restore": winusb.forget,
}


# -- command ---------------------------------------------------------------------


def _table(found: list[Radio], out) -> None:
    rows = [("RADIO", "SERIAL", "DRIVER", "STATE")]
    rows += [(r.name, r.serial or "-", r.node.service or "none", r.state) for r in found]
    widths = [max(len(row[i]) for row in rows) for i in range(3)]
    for row in rows:
        cells = [cell.ljust(width) for cell, width in zip(row, widths, strict=False)]
        out.write("  ".join([*cells, row[3]]) + "\n")


def _choose(found: list[Radio], wanted: list[str]) -> list[Radio]:
    if not wanted:
        return found
    want = {w.upper() for w in wanted}
    return [r for r in found if want & {r.serial.upper(), r.node.instance.upper()}]


def _agreed(args, text: str, out) -> bool:
    if args.yes:
        return True
    out.write(text + " [y/N] ")
    out.flush()
    try:
        return input().strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _finished(code: int, out) -> bool:
    if code == winusb.REBOOT_REQUIRED:
        out.write("Restart Windows to finish.\n")
    elif code:
        out.write(f"That did not work: {winusb.describe(code)}\n")
    return code in (0, winusb.REBOOT_REQUIRED)


def _install(args, found: list[Radio], out) -> int:
    chosen = _choose(found, args.radio)
    if not chosen:
        out.write(f"\nNo radio {' '.join(args.radio)} is plugged in.\n")
        return 2
    todo = [r for r in chosen if not r.ready]
    if not todo:
        out.write("\nNothing to do: the driver is in place.\n")
        return 0
    for r in todo:
        if r.replaces:
            out.write(
                f"\n{r.label} has {r.replaces} now. Programs that need it (TV programs, or a "
                "vendor's own) no longer see the radio afterwards; `sdrbox drivers restore` "
                "brings it back.\n"
            )
    names = ", ".join(r.label for r in todo)
    if not _agreed(args, f"\nUse Windows' WinUSB driver for {names}?", out):
        out.write("Nothing changed.\n")
        return 1
    code = elevated("install", [r.node.instance for r in todo], out)
    if code == winusb.CANCELLED:
        out.write("Nothing changed: Windows did not get permission.\n")
        return 1
    good = _finished(code, out)
    now = plugged_in()
    out.write("\n")
    _table(now, out)
    changed = {r.node.instance for r in todo}
    left = [r for r in now if r.node.instance in changed and not r.ready]
    if left and code != winusb.REBOOT_REQUIRED:
        out.write(
            "\nUnplug the radio, plug it in again and look once more with `sdrbox drivers`. "
            "If it still needs WinUSB, use Zadig (https://zadig.akeo.ie): docs/windows.md.\n"
        )
    return 0 if good and not left else 1


def _restore(args, found: list[Radio], out) -> int:
    todo = _choose(found, args.radio) if args.radio else []
    if not todo:
        out.write("Name a plugged-in radio by its serial number: `sdrbox drivers` lists them.\n")
        return 2
    names = ", ".join(r.label for r in todo)
    if not _agreed(args, f"Let Windows choose the driver of {names} again?", out):
        out.write("Nothing changed.\n")
        return 1
    code = elevated("restore", [r.node.instance for r in todo], out)
    if code == winusb.CANCELLED:
        out.write("Nothing changed: Windows did not get permission.\n")
        return 1
    if not _finished(code, out):
        return 1
    _table(plugged_in(), out)
    return 0


def cmd_drivers(args, out) -> int:
    if not WINDOWS:
        out.write("Only Windows needs this: on Linux the radios work without a driver step.\n")
        return 2
    if args.apply:
        if args.action not in ACTIONS or not winusb.is_admin():
            return 2
        return change(ACTIONS[args.action], args.radio, out)
    found = plugged_in()
    if not found:
        out.write("No radio found on USB. Plug it in, wait a few seconds and try again.\n")
        return 1
    _table(found, out)
    if args.action == "install":
        return _install(args, found, out)
    if args.action == "restore":
        return _restore(args, found, out)
    if any(not r.ready for r in found):
        out.write("\n`sdrbox drivers install` sets up the radios that are not ready.\n")
        return 1
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser("drivers", help="Windows: the radios' USB drivers, without Zadig")
    p.add_argument("action", nargs="?", choices=("status", *ACTIONS), default="status")
    p.add_argument("radio", nargs="*", help="serial number (default for install: all that need it)")
    p.add_argument("--yes", action="store_true", help="do not ask first")
    p.add_argument("--apply", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_drivers)


# -- service ------------------------------------------------------------------------


def missing_note() -> str:
    """For an empty `sdrbox devices` on Windows: '' or which radio lacks its driver."""
    if not WINDOWS:
        return ""
    try:
        left = [r.label for r in plugged_in() if not r.ready]
    except OSError:
        return ""
    if not left:
        return ""
    return f"Plugged in, but without the driver it needs: {', '.join(left)}. {ADVICE}"


ADVICE = f"Run {START_MENU}, or `sdrbox drivers install`."


def health() -> list:
    from .health import Result

    try:
        found = plugged_in()
    except OSError as exc:
        return [Result("usb", "driver", "WARN", f"cannot read the USB devices: {exc}")]
    return [
        Result("usb", "driver", "FAIL", f"{r.label} {r.state}. {ADVICE}")
        for r in found
        if not r.ready
    ]


class DriverWatch(Extension):
    name = "drivers"

    def attach(self, manager) -> None:
        manager.health_checks.append(health)


def make_extension(args, config, manager):
    if not WINDOWS or getattr(args, "simulate", None):
        return None
    return DriverWatch()
