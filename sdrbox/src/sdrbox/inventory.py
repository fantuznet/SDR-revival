"""Find SDRs on the USB bus.

Real devices come from SoapySDR, which covers RTL-SDR, Airspy, Airspy HF+,
SDRplay, HackRF and bladeRF. The simulated backend returns fake devices so the
rest of sdrbox can be developed and tested without hardware.
"""

from __future__ import annotations

import contextlib
import os
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from . import oscompat

if TYPE_CHECKING:
    from .config import Config, DeviceSpec

SYSFS_USB = Path("/sys/bus/usb/devices")

# Keep the normal scan aligned with OpenWebRX+ device types. A bare Soapy
# find also starts desktop audio, LAN discovery and unrelated SDR plugins.
LOCAL_DRIVERS = ("airspy", "airspyhf", "bladerf", "hackrf", "rtlsdr", "sdrplay")
MAX_EXTRA_DRIVERS = 32
MAX_DRIVER_BYTES = 64

# Receive profiles only. Keep the Airspy HF+ tuner gap and the common
# lower limit of both variants. SDRplay coverage depends on model and port.
WEB_RECEIVERS = {
    "airspyhf": "Airspy HF+ Dual Port / Discovery",
    "sdrplay": "SDRplay RSP",
}
AIRSPYHF_RANGES = ((9_000, 31_000_000), (64_000_000, 260_000_000))
SDRPLAY_RANGE = (1_000, 2_000_000_000)
RTL_V4_RANGE = (500_000, 1_766_000_000)
RTL_V4_USB = {"manufacturer": "RTLSDRBlog", "product": "Blog V4"}


def blog_v4(identity: Device | dict[str, str]) -> bool:
    """Use the driver's USB pair, never a display label, tuner or serial."""
    return identity.get("driver") == "rtlsdr" and all(
        identity.get(key) == value for key, value in RTL_V4_USB.items()
    )


# Models that a driver serves with a plainer one, and that tune lower (sdrdsp/devices.py
# WIDER has the same): their name and range. A HackRF Pro has its name from libhackrf
# 2026.01 on, before that it counts as a HackRF One.
HACKRF_PRO_RANGE = (100_000, 6_000_000_000)


def wider_model(identity: Device | dict[str, str] | None) -> tuple[str, tuple[int, int]] | None:
    if identity is None:
        return None
    if blog_v4(identity):
        return "RTL-SDR Blog V4", RTL_V4_RANGE
    if identity.get("driver") == "hackrf" and identity.get("device") == "HackRF Pro":
        return "HackRF Pro", HACKRF_PRO_RANGE
    return None


def local_drivers(
    devices: Iterable[DeviceSpec], *, configured_only: bool = False
) -> tuple[str, ...]:
    """Resolve the bounded set of local drivers, including explicit custom ones."""
    drivers = set() if configured_only else set(LOCAL_DRIVERS)
    for spec in devices:
        if spec.match.get("node") or spec.match.get("remote"):
            continue
        driver = spec.match.get("driver")
        if not driver:
            # A serial-only match must still detect ambiguity across radios.
            drivers.update(LOCAL_DRIVERS)
        elif driver not in {"audio", "remote"}:
            if len(driver.encode()) > MAX_DRIVER_BYTES:
                raise ValueError(f"device {spec.name!r}: driver exceeds {MAX_DRIVER_BYTES} bytes")
            drivers.add(driver)
            if len(drivers.difference(LOCAL_DRIVERS)) > MAX_EXTRA_DRIVERS:
                raise ValueError(f"at most {MAX_EXTRA_DRIVERS} extra local drivers")
    return tuple(sorted(drivers))


# Radios whose SoapySDR module opens them to list them. SoapyHackRF's find
# claims each HackRF to read its board ID and serial; a HackRF another
# program streams from (OpenWebRX+, a station's sdrdsp, SDR++) cannot be
# claimed, so it is left out of the list as if unplugged. These are found
# on the USB bus instead. (RTL-SDR, Airspy and bladeRF read the serial from
# the USB descriptor without claiming, so a busy one is still listed. Windows
# lets one program at a time open a radio at all: there each kind can be
# missing, and Windows' device list has them, see _on_bus.)
OPEN_TO_LIST = {
    ("1d50", "6089"): "hackrf",  # HackRF One
    ("1d50", "cc15"): "hackrf",  # rad1o
    ("1d50", "604b"): "hackrf",  # Jawbreaker
}


@dataclass(frozen=True)
class Device:
    driver: str
    serial: str
    label: str = ""
    extra: tuple[tuple[str, str], ...] = field(default_factory=tuple)

    serial_fallback: bool = False

    @property
    def selectable_by_serial(self) -> bool:
        """A label or ambiguous Soapy argument cannot select a receiver for DC power."""
        return (
            not self.serial_fallback
            and bool(self.serial)
            and all(
                value == value.strip()
                and value.isprintable()
                and not {",", "="}.intersection(value)
                for value in (self.serial, self.remote)
            )
        )

    @property
    def key(self) -> str:
        """Stable identity: driver plus serial number (plus '@node' on an edge node)."""
        node = dict(self.extra).get("node")
        return f"{self.driver}:{self.serial}@{node}" if node else f"{self.driver}:{self.serial}"

    def get(self, name: str) -> str | None:
        if name == "driver":
            return self.driver
        if name == "serial":
            # The inventory key can use a label or device ID. An explicit
            # serial match must see only the serial the driver reported.
            return None if self.serial_fallback or not self.serial else self.serial
        if name == "label":
            return self.label
        return dict(self.extra).get(name)

    @property
    def remote(self) -> str:
        """SoapyRemote URL of the node the radio is on, or '' for a local radio."""
        return dict(self.extra).get("remote", "")

    def soapy_args(self) -> str:
        """Device string for SoapySDR-based tools: 'driver=rtlsdr,serial=...'.

        A radio on an edge node goes through SoapyRemote:
        'driver=remote,remote=tcp://pi:55132,remote:driver=rtlsdr,serial=...'.
        """
        if self.remote:
            return (
                f"driver=remote,remote={self.remote},remote:driver={self.driver},"
                f"serial={self.serial}"
            )
        return f"driver={self.driver},serial={self.serial}"

    @classmethod
    def from_kwargs(cls, kwargs: dict[str, str]) -> Device:
        kw = {str(k): str(v) for k, v in kwargs.items()}
        driver = kw.pop("driver", "unknown")
        reported = kw.pop("serial", "")
        if kwargs.get("serial") is None:
            reported = ""
        # A label still helps inventory display and matching, but must never
        # silently become a serial-number selector for an electrical switch.
        serial = reported or kw.get("device_id", "") or kw.get("label", "")
        label = kw.pop("label", "")
        return cls(
            driver=driver,
            serial=serial,
            label=label,
            extra=tuple(sorted(kw.items())),
            serial_fallback=not reported,
        )


@dataclass(frozen=True)
class UsbRadio:
    driver: str
    serial: str  # the USB serial string, lower case; '' when the firmware has none
    path: str  # sysfs name, e.g. '1-4.2'


def usb_radios(root: Path = SYSFS_USB) -> list[UsbRadio]:
    """Radios of OPEN_TO_LIST on the USB bus, read from sysfs without opening them."""
    out: list[UsbRadio] = []
    try:
        entries = sorted(root.iterdir())
    except OSError:  # no sysfs (Windows, a container): nothing to add
        return out
    for d in entries:
        try:
            vid = (d / "idVendor").read_text().strip().lower()
            pid = (d / "idProduct").read_text().strip().lower()
        except OSError:
            continue
        driver = OPEN_TO_LIST.get((vid, pid))
        if driver is None:
            continue
        try:
            serial = (d / "serial").read_text().strip().lower()
        except OSError:
            serial = ""
        out.append(UsbRadio(driver, serial, d.name))
    return out


def _on_bus(root: Path) -> tuple[set[str], list[UsbRadio]]:
    """The drivers whose list can miss a radio that is in use, and those radios
    on the USB bus."""
    if not oscompat.WINDOWS:
        return set(OPEN_TO_LIST.values()), usb_radios(root)
    from . import windrivers  # reads this module through the extensions

    try:
        radios = windrivers.plugged_in()
    except OSError:
        radios = []
    return set(windrivers.SOAPY.values()), [
        UsbRadio(windrivers.SOAPY[r.name], windrivers.usb_serial(r.serial), r.node.instance)
        for r in radios
        if r.ready  # without its driver it is not in use, `sdrbox drivers` names it
    ]


def add_busy(
    found: list[Device],
    usb: list[UsbRadio],
    seen: dict[str, Device],
    drivers: Iterable[str] = frozenset(OPEN_TO_LIST.values()),
) -> list[Device]:
    """Add the radios that are on the bus but that SoapySDR did not list
    because another program has them open.

    `seen` maps key -> Device for radios SoapySDR listed before (kept up to
    date here), so a busy radio comes back with the same key, label and
    fields it had when it was free. A busy radio sdrbox never saw free gets
    its USB serial, which is the serial SoapyHackRF reports. Without one
    (old firmware), it is only added when exactly one such radio was seen.
    """
    for d in found:
        if not d.remote and d.driver in drivers:
            seen[d.key] = d
    listed = {d.key for d in found}
    out = list(found)
    for r in usb:
        listed_serials = {d.serial.lower() for d in out if d.driver == r.driver and not d.remote}
        if r.serial:
            if r.serial in listed_serials:
                continue
            prev = seen.get(f"{r.driver}:{r.serial}") or next(
                (d for d in seen.values() if d.driver == r.driver and d.serial.lower() == r.serial),
                None,
            )
            dev = prev or Device(
                driver=r.driver,
                serial=r.serial,
                label=f"{r.driver} {r.serial.lstrip('0') or r.serial} (in use)",
            )
        else:
            missing = [
                d
                for k, d in seen.items()
                if d.driver == r.driver and k not in listed and d.key not in {x.key for x in out}
            ]
            on_bus = [x for x in usb if x.driver == r.driver]
            if len(missing) != 1 or len(on_bus) - len(listed_serials) != 1:
                continue
            dev = missing[0]
        out.append(_in_use(dev))
    return out


def _in_use(dev: Device) -> Device:
    extra = dict(dev.extra)
    extra["in_use"] = "1"
    return replace(dev, extra=tuple(sorted(extra.items())))


def not_in_use(dev: Device) -> Device:
    """The radio as it is listed when nothing has it open."""
    return replace(dev, extra=tuple(kv for kv in dev.extra if kv[0] != "in_use"))


# What add_busy can tell about a radio: SoapySDR did not list it. Usually
# another program has it open, but a radio that hangs looks the same.
NOT_ANSWERING = "on USB but not answering, perhaps open in another program"


class Backend(Protocol):
    def enumerate(self) -> list[Device]: ...


class SimulatedBackend:
    """Fake devices, given as dicts like {'driver': 'rtlsdr', 'serial': '1'}."""

    def __init__(self, devices: Iterable[dict[str, str]] = ()):
        self._devices = [Device.from_kwargs(d) for d in devices]

    def enumerate(self) -> list[Device]:
        return list(self._devices)

    def plug(self, **kwargs: str) -> Device:
        dev = Device.from_kwargs(kwargs)
        self._devices.append(dev)
        return dev

    def unplug(self, key: str) -> None:
        self._devices = [d for d in self._devices if d.key != key]


def from_remote(result: dict[str, str], node: str) -> Device | None:
    """A SoapyRemote find result as a Device of its real driver, tagged with its node.

    SoapyRemote reports the server's driver as 'remote:driver' (and SoapySDR
    sets 'driver' to 'remote'); the URL is in 'remote'.
    """
    kw = {str(k): str(v) for k, v in result.items()}
    real = kw.pop("remote:driver", "")
    if not real or real in {"remote", "audio"} or not kw.get("remote"):
        return None
    kw.pop("remote:type", None)
    kw["driver"] = real
    kw["node"] = node
    return Device.from_kwargs(kw)


# SoapyHackRF opens each HackRF to list it, so two listings at once hide it
# from each other. Shared by every backend in the process.
_LISTING = threading.Lock()


class SoapyBackend:
    """Real devices through the SoapySDR Python bindings.

    `remotes` (remotes.Remote) adds the radios of Raspberry Pi edge nodes,
    found through their SoapyRemote servers. A node that does not answer adds
    nothing: its devices show as "not plugged in".
    """

    def __init__(self, remotes=()) -> None:
        import SoapySDR

        self._soapy = SoapySDR
        if oscompat.WINDOWS and "SOAPY_SDR_LOG_LEVEL" not in os.environ:
            # Its RTL-SDR plugin logs an [ERROR] at each listing for a stick that another
            # program uses. add_busy() adds that radio, `sdrbox drivers` names other faults.
            with contextlib.suppress(AttributeError):
                SoapySDR.setLogLevel(SoapySDR.SOAPY_SDR_CRITICAL)
        self._remotes = list(remotes)
        self._seen: dict[str, Device] = {}
        self.usb_root = SYSFS_USB

    def enumerate(self, *, local_drivers: tuple[str, ...] | None = None) -> list[Device]:
        with _LISTING:
            found = self._local(LOCAL_DRIVERS if local_drivers is None else local_drivers)
        for r in self._remotes:
            try:
                results = self._soapy.Device.enumerate(
                    {"driver": "remote", "remote": r.url, "remote:timeout": "2000000"}
                )
            except Exception:  # an unreachable node must not hide the local radios
                continue
            for result in results:
                dev = from_remote({k: result[k] for k in result}, r.name)
                if dev is not None:
                    found.append(dev)
        return found

    def _local(self, queries: tuple[str, ...]) -> list[Device]:
        found = []
        find = self._soapy.Device.enumerate
        for driver in queries:
            if not driver or driver in {"audio", "remote"}:
                continue
            results = find({"driver": driver})
            for result in results:
                dev = Device.from_kwargs({k: result[k] for k in result})
                # Some plugins return extra entries. Remote radios come only
                # from configured nodes, and audio interfaces are not SDRs.
                if dev.driver != driver or dev.remote or dev.get("node"):
                    continue
                found.append(dev)
        hidden, usb = _on_bus(self.usb_root)
        if hidden.intersection(queries):
            usb = [d for d in usb if d.driver in queries]
            found = add_busy(found, usb, self._seen, hidden)
        return found


def discover_radios(
    backend: Backend, config: Config, *, configured_only: bool = False
) -> list[Device]:
    """Include custom local drivers from the current stations file on every refresh."""
    if not isinstance(backend, SoapyBackend):
        return backend.enumerate()
    drivers = local_drivers(config.devices.values(), configured_only=configured_only)
    return backend.enumerate(local_drivers=drivers)


def calibration_radios(backend: Backend, config: Config) -> list[Device]:
    """Resolve all configured names to detect conflicts, even for one-radio commands."""
    return discover_radios(backend, config, configured_only=True)


# Typical set for this box, used by `--simulate` with no file.
DEMO_DEVICES = [
    {
        "driver": "rtlsdr",
        "serial": "00000001",
        "label": "RTLSDRBlog Blog V3 :: 00000001",
        "manufacturer": "RTLSDRBlog",
        "product": "Blog V3",
        "tuner": "R820T",
    },
    {
        "driver": "rtlsdr",
        "serial": "00000002",
        "label": "NooElec NESDR :: 00000002",
        "tuner": "R820T",
    },
    {
        "driver": "rtlsdr",
        "serial": "00000003",
        "label": "Realtek RTL2838UHIDIR :: 00000003",
        "tuner": "R820T",
    },
    {"driver": "airspy", "serial": "a74068c82f531693", "label": "AirSpy R2 [a74068c82f531693]"},
    {
        "driver": "bladerf",
        "serial": "b7f3b2c9a1d0e8f6",
        "label": "bladeRF #0 [b7f3..e8f6]",
        "backend": "libusb",
    },
    {
        "driver": "hackrf",
        "serial": "0000000000000000457863c82f3a2b4f",
        "label": "HackRF One #0 457863c8",
    },
]
