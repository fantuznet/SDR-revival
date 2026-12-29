"""Leo Bodnar GPS reference clocks over USB HID: lock status, outputs, settings.

Supported: the classic two-output Precision GPS Reference Clock (LBE-1418,
USB 1dd2:2210) and the one-output Mini (1dd2:2211). Both carry a u-blox GPS
receiver whose time pulse feeds a Silicon Labs Si5328 PLL; the PLL makes the
outputs. The newer LBE-1420/1421/1423 (1dd2:2443, 2444, 226f) use a different
command set and expose read-only status through bodnar_142x.

The protocol was worked out by others and is documented in their open tools;
this module is an independent implementation of the same reports, so sdrbox
needs no extra library (stdlib only, Linux hidraw):

- hamarituc/lbgpsdo (lbgpsdo.py, GPLv3): feature report 9 for the settings,
  feature commands 1 (outputs), 2 (blink an output LED), 3 (drive level) and
  4 (PLL dividers), and the two status bytes of each input report.
- bvernoux/lbe-142x (model_mini.c): the same layout for the Mini, the meaning
  of status bit 7 (the rest of the report carries u-blox UBX bytes) and the
  drive-level encoding.

Report layout (byte offsets in the 60-byte feature report, little endian):

    0      outputs enabled: bit 0 = output 1, bit 1 = output 2
    1      drive level: 0..3 = 8, 16, 24, 32 mA (both outputs)
    2..4   GPS time-pulse frequency fin, Hz
    5..7   N3 - 1          input divider          f3   = fin / N3
    8      N2_HS - 4       feedback dividers      fosc = f3 * N2_HS * N2_LS
    9..11  N2_LS - 1
    12     N1_HS - 4       output dividers        fout = fosc / (N1_HS * NCn_LS)
    13..15 NC1_LS - 1
    16..18 NC2_LS - 1
    19     SKEW            output 2 phase, in steps of N1_HS / fosc
    20     BWSEL           PLL loop bandwidth code

Input report: byte 0 = signal-loss count, byte 1 = status, bit 0 set = no GPS
lock, bit 1 set = no PLL lock.

Budgets: one device open at a time (a lock), every read bounded in time
(READ_TIMEOUT) and size (REPORT_SIZE, MAX_FRAMES), at most MAX_DEVICES listed,
and the file descriptor is closed on every way out. Writes happen only through
`apply()`, which validates the whole frequency plan first, writes only what
changed, then reads the settings back and compares.

The device layer is one small class (Transport). Another implementation, such
as one that calls a maintained lbgpsdo fork, can replace HidrawTransport
without touching the rest; tests use a fake one.
"""

from __future__ import annotations

import argparse
import json
import os
import select
import struct
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field, replace
from fractions import Fraction
from pathlib import Path
from typing import Any, Protocol

from . import bodnar_142x

VENDOR = "1dd2"
CLASSIC = "2210"  # Precision GPS Reference Clock, two outputs (LBE-1418)
MINI = "2211"  # Mini Precision GPS Reference Clock, one output
NEWER = {"2443": "LBE-1420", "2444": "LBE-1421", "226f": "LBE-1423"}
MODELS = {
    CLASSIC: ("Precision GPS Reference Clock (LBE-1418, two outputs)", 2),
    MINI: ("Mini Precision GPS Reference Clock (one output)", 1),
}

SYSFS_HIDRAW = Path("/sys/class/hidraw")
DEV = Path("/dev")
REPORT_SIZE = 60
FEATURE_REPORT_ID = 9  # what lbgpsdo asks for; the device answers with its settings
READ_TIMEOUT = 2.0  # seconds to wait for one input report
INPUT_SIZE = 64
MAX_FRAMES = 32
MAX_DEVICES = 8
WRITE_PAUSE = 0.01  # lbgpsdo: the device refuses a write right after a read

CMD_OUTPUT, CMD_IDENTIFY, CMD_LEVEL, CMD_PLL = 1, 2, 3, 4
CMD_UBX = 8  # passes a UBX message to the GPS receiver, used here only to ask
LEVEL_MA = (8, 16, 24, 32)
# Output power into 50 ohm at 10 MHz, from the LBE-1418 product page.
LEVEL_DBM = {8: 7.7, 16: 11.4, 24: 12.7, 32: 13.3}

# Limits as lbgpsdo applies them (Si5328 datasheet and reference manual,
# u-blox time pulse, and what its author found by trial).
FIN_MIN, FIN_MAX = 10_000, 16_000_000
F3_MIN, F3_MAX = 10_000, 2_000_000
FOSC_MIN, FOSC_MAX = 4_850_000_000, 5_670_000_000
# Leo Bodnar's own setting for 10 MHz (GPS 97.6 kHz, N2 10*6250, N1_HS 5, NC1
# 122) runs above that range. Clocks have it after a firmware flash and lock
# with it, so this one frequency is no fault. The planner never picks it.
FACTORY_FOSC = 6_100_000_000
FOUT_MIN, FOUT_MAX = 450, 808_000_000
N3_MAX, N2LS_MAX, NCLS_MAX = 2**19, 2**20, 2**20
HS_RANGE = range(4, 12)


class BodnarError(Exception):
    pass


class BusyError(BodnarError):
    """A nonblocking sample would interfere with another HID operation."""


# ------------------------------------------------------------------ settings


@dataclass(frozen=True)
class Settings:
    out1: bool
    out2: bool
    level: int  # 0..3
    fin: int
    n3: int
    n2_hs: int
    n2_ls: int
    n1_hs: int
    nc1_ls: int
    nc2_ls: int
    skew: int = 0
    bw: int = 15

    # -- report <-> settings -------------------------------------------------
    @classmethod
    def decode(cls, buf: bytes) -> Settings:
        if len(buf) < 21:
            raise BodnarError(f"settings report too short ({len(buf)} bytes)")

        def u24(i: int) -> int:
            return int.from_bytes(buf[i : i + 3], "little")

        return cls(
            out1=bool(buf[0] & 1),
            out2=bool(buf[0] & 2),
            level=buf[1] & 3,
            fin=u24(2),
            n3=u24(5) + 1,
            n2_hs=buf[8] + 4,
            n2_ls=u24(9) + 1,
            n1_hs=buf[12] + 4,
            nc1_ls=u24(13) + 1,
            nc2_ls=u24(16) + 1,
            skew=buf[19],
            bw=buf[20],
        )

    def pll_command(self) -> bytes:
        buf = bytearray(REPORT_SIZE)
        buf[0] = 0  # report id 0: the kernel sends the rest as the report
        buf[1] = CMD_PLL
        for off, value in (
            (2, self.fin),
            (5, self.n3 - 1),
            (9, self.n2_ls - 1),
            (13, self.nc1_ls - 1),
            (16, self.nc2_ls - 1),
        ):
            buf[off : off + 3] = struct.pack("<I", value)[:3]
        buf[8] = self.n2_hs - 4
        buf[12] = self.n1_hs - 4
        buf[19] = self.skew
        buf[20] = self.bw
        return bytes(buf)

    def pll_key(self) -> tuple:
        return (
            self.fin, self.n3, self.n2_hs, self.n2_ls, self.n1_hs,
            self.nc1_ls, self.nc2_ls, self.skew, self.bw,
        )  # fmt: skip

    # -- frequency plan ----------------------------------------------------
    @property
    def f3(self) -> Fraction:
        return Fraction(self.fin, self.n3)

    @property
    def fosc(self) -> Fraction:
        return self.f3 * self.n2_hs * self.n2_ls

    @property
    def fout1(self) -> Fraction:
        return self.fosc / (self.n1_hs * self.nc1_ls)

    @property
    def fout2(self) -> Fraction:
        return self.fosc / (self.n1_hs * self.nc2_ls)

    @property
    def drive_ma(self) -> int:
        return LEVEL_MA[self.level]

    def problems(self) -> list[str]:
        """Everything lbgpsdo would refuse to upload, in plain words."""
        out = []

        def need(ok: bool, text: str) -> None:
            if not ok:
                out.append(text)

        need(FIN_MIN <= self.fin <= FIN_MAX, "GPS frequency must be 10 kHz to 16 MHz")
        need(1 <= self.n3 <= N3_MAX, "N3 must be 1 to 524288")
        need(self.n2_hs in HS_RANGE, "N2_HS must be 4 to 11")
        need(
            2 <= self.n2_ls <= N2LS_MAX and self.n2_ls % 2 == 0, "N2_LS must be even, 2 to 1048576"
        )
        need(self.n1_hs in HS_RANGE, "N1_HS must be 4 to 11")
        for name, v in (("NC1_LS", self.nc1_ls), ("NC2_LS", self.nc2_ls)):
            # Si5328 and lbgpsdo 0.4.7 both allow 1 or an even divider.
            need(
                v == 1 or (2 <= v <= NCLS_MAX and v % 2 == 0),
                f"{name} must be 1 or even, up to 1048576",
            )
        max_skew = min(255, max(self.nc2_ls - 2, 0))  # one byte in the PLL command
        need(0 <= self.skew <= max_skew, f"SKEW must be 0 to {max_skew}")
        need(0 <= self.bw <= 15, "BWSEL must be 0 to 15")
        need(0 <= self.level <= 3, "drive level must be 8, 16, 24 or 32 mA")
        if out:
            return out
        need(
            F3_MIN <= self.f3 <= F3_MAX, f"phase detector {_hz(self.f3)} is outside 10 kHz to 2 MHz"
        )
        need(
            FOSC_MIN <= self.fosc <= FOSC_MAX or self.fosc == FACTORY_FOSC,
            f"oscillator {_hz(self.fosc)} is outside 4.85 to 5.67 GHz",
        )
        need(
            FOUT_MIN <= self.fout1 <= FOUT_MAX,
            f"output 1 {_hz(self.fout1)} is outside 450 Hz to 808 MHz",
        )
        need(
            FOUT_MIN <= self.fout2 <= FOUT_MAX,
            f"output 2 {_hz(self.fout2)} is outside 450 Hz to 808 MHz",
        )
        return out

    def to_json(self) -> dict:
        """The settings in lbgpsdo's backup format (`lbgpsdo.py backup`)."""
        return asdict(self)

    @classmethod
    def from_json(cls, data: Any) -> Settings:
        if not isinstance(data, dict):
            raise BodnarError("settings must be a JSON object")
        names = {f for f in cls.__dataclass_fields__}
        unknown = set(data) - names
        if unknown:
            raise BodnarError(f"unknown settings: {', '.join(sorted(unknown))}")
        missing = names - set(data) - {"skew", "bw"}
        if missing:
            raise BodnarError(f"missing settings: {', '.join(sorted(missing))}")
        for k, v in data.items():
            want = bool if k in ("out1", "out2") else int
            if type(v) is not want:
                raise BodnarError(
                    f"{k} must be {'true or false' if want is bool else 'a whole number'}"
                )
        s = cls(**data)
        bad = s.problems()
        if bad:
            raise BodnarError("; ".join(bad))
        return s

    def estimated_dbm(self, outputs: int) -> float | None:
        # Only the dual-output LBE-1418 has this documented 10 MHz calibration.
        if outputs == 2 and (
            (self.out1 and self.fout1 == REFERENCE_HZ) or (self.out2 and self.fout2 == REFERENCE_HZ)
        ):
            return LEVEL_DBM[self.drive_ma]
        return None

    def describe(self, outputs: int = 2) -> list[str]:
        lines = []
        for n, on, f in ((1, self.out1, self.fout1), (2, self.out2, self.fout2))[:outputs]:
            lines.append(f"output {n}: {_hz(f)} {'on' if on else 'OFF'}")
        lines.append(f"drive: {self.drive_ma} mA")
        lines.append(
            f"PLL: GPS {_hz(self.fin)} / N3 {self.n3} = {_hz(self.f3)}, "
            f"x N2 {self.n2_hs}*{self.n2_ls} = {_hz(self.fosc)}, N1_HS {self.n1_hs}, "
            f"NC1 {self.nc1_ls}, NC2 {self.nc2_ls}, BW {self.bw}"
        )
        return lines


def _hz(value: Fraction | int | float) -> str:
    v = Fraction(value)
    exact = v.denominator == 1
    for unit, scale in (("GHz", 10**9), ("MHz", 10**6), ("kHz", 10**3)):
        if abs(v) >= scale:
            text = f"{float(v / scale):.9f}".rstrip("0").rstrip(".")
            return f"{text} {unit}" + ("" if exact else " (not exact)")
    return f"{float(v):g} Hz" + ("" if exact else " (not exact)")


# ------------------------------------------------------------------ planning

PLAN_BUDGET = 400_000  # candidate oscillator frequencies tried, at most
FIN_FALLBACKS = (8_000_000, 6_000_000, 12_000_000, 4_000_000, 10_000_000, 5_000_000, 16_000_000)


def _feedback(fosc: int, fin: int, budget: list[int]) -> tuple[int, int, int] | None:
    """(N3, N2_HS, N2_LS) with fin / N3 * N2_HS * N2_LS == fosc exactly and the
    phase detector as fast as allowed (less PLL noise), or None."""
    ratio = Fraction(fosc, fin)  # = N2_HS * N2_LS / N3
    p, q = ratio.numerator, ratio.denominator
    # N3 = q*k, N2_HS*N2_LS = p*k, f3 = fin / (q*k) must sit in [F3_MIN, F3_MAX]
    k = max(1, -(-fin // (q * F3_MAX)))
    while fin / (q * k) >= F3_MIN and q * k <= N3_MAX:
        budget[0] -= 1
        if budget[0] <= 0:
            return None
        prod = p * k
        for hs in range(11, 3, -1):
            if prod % hs:
                continue
            ls = prod // hs
            if ls % 2 == 0 and 2 <= ls <= N2LS_MAX:
                return q * k, hs, ls
        k += 1
    return None


def plan(
    f1: int,
    f2: int | None = None,
    *,
    current: Settings | None = None,
    fins: Iterable[int] = (),
) -> Settings:
    """Dividers that give output 1 = f1 and output 2 = f2 exactly (whole Hz).

    lbgpsdo leaves the dividers to the user; this searches them. It keeps the
    device's GPS frequency (fin), loop bandwidth, drive level and skew when it
    can. Output 2 shares the oscillator, so f2 must divide it as well; with no
    f2 output 2 keeps its frequency if possible, else follows output 1."""
    for name, f in (("output 1", f1), ("output 2", f2)):
        if f is not None and not (FOUT_MIN <= f <= FOUT_MAX):
            raise BodnarError(f"{name} {_hz(f)} is outside 450 Hz to 808 MHz")
    keep2 = None
    if f2 is None and current is not None and current.fout2.denominator == 1:
        keep2 = int(current.fout2)
    order = []
    for fin in (*([current.fin] if current else []), *fins, *FIN_FALLBACKS):
        if FIN_MIN <= fin <= FIN_MAX and fin not in order:
            order.append(fin)
    base = current or Settings(True, f2 is not None, 0, order[0], 1, 4, 2, 4, 2, 2)
    budget = [PLAN_BUDGET]
    for want2 in (keep2, None) if f2 is None else (f2,):
        for hs in range(11, 3, -1):
            lo = -(-FOSC_MIN // (f1 * hs))
            hi = FOSC_MAX // (f1 * hs)
            lo += lo % 2
            ncs = range(max(2, lo), min(hi, NCLS_MAX) + 1, 2)
            if lo <= 2 and f1 * hs >= FOSC_MIN:
                ncs = [1, *ncs] if f1 * hs <= FOSC_MAX else []
            for nc1 in ncs:
                budget[0] -= 1
                if budget[0] <= 0:
                    raise BodnarError("no divider plan found within the search budget")
                fosc = f1 * hs * nc1
                if want2 is None:
                    nc2 = nc1
                else:
                    if (f1 * nc1) % want2:
                        continue
                    nc2 = f1 * nc1 // want2
                    if not (nc2 == 1 or (nc2 % 2 == 0 and 2 <= nc2 <= NCLS_MAX)):
                        continue
                for fin in order:
                    fb = _feedback(fosc, fin, budget)
                    if fb is None:
                        continue
                    n3, n2hs, n2ls = fb
                    s = replace(
                        base, fin=fin, n3=n3, n2_hs=n2hs, n2_ls=n2ls, n1_hs=hs,
                        nc1_ls=nc1, nc2_ls=nc2, skew=min(base.skew, max(nc2 - 2, 0)),
                    )  # fmt: skip
                    if not s.problems():
                        return s
        if f2 is not None:
            break
    raise BodnarError(
        f"no divider plan gives {_hz(f1)}"
        + (f" and {_hz(f2)}" if f2 else "")
        + ": output 2 must divide the same 4.85-5.67 GHz oscillator as output 1"
    )


# ------------------------------------------------------------------ devices


def firmware_text(bcd: str) -> str:
    """Firmware version from sysfs bcdDevice, as lsusb prints it: 0117 is 1.17.

    A value that is not binary coded decimal is shown as two plain numbers."""
    v = int(bcd, 16)
    if f"{v:04x}".isdecimal():
        return f"{v >> 8:x}.{v & 0xFF:02x}"
    return f"{v >> 8}.{v & 0xFF}"


@dataclass(frozen=True)
class DeviceInfo:
    path: str  # /dev/hidrawN
    product_id: str
    name: str  # as the device reports it
    serial: str
    firmware: str  # "1.17", see firmware_text
    usb_port: str = ""
    inventory_complete: bool = True

    @property
    def model(self) -> str:
        if self.product_id in MODELS:
            return MODELS[self.product_id][0]
        return NEWER.get(self.product_id, "unknown Leo Bodnar device")

    @property
    def outputs(self) -> int:
        if self.product_id == bodnar_142x.SINGLE:
            return 1
        if self.product_id == bodnar_142x.DIFFERENTIAL:
            return 0  # no decoded frequency outputs
        return MODELS.get(self.product_id, ("", 2))[1]

    @property
    def readable(self) -> bool:
        return self.supported or bodnar_142x.supports(self.product_id)

    @property
    def supported(self) -> bool:
        return self.product_id in MODELS


def usable_serial(serial: str) -> bool:
    """A placeholder serial cannot distinguish a clock after USB re-enumeration."""
    return (
        0 < len(serial) <= 40
        and serial.isascii()
        and serial.isprintable()
        and not any(c in serial for c in (" ", "/", "\\"))
        and bool(serial.strip("0"))
    )


def can_query_receiver(device: DeviceInfo) -> bool:
    """Whether the model and firmware answer. `_require_identity` checks which clock it is."""
    return (
        device.supported
        and device.inventory_complete
        and not (device.product_id == CLASSIC and device.firmware in ("1.05", "1.5"))
    )


Finder = Callable[[], list[DeviceInfo]]


def is_only_clock(device: DeviceInfo, devices: list[DeviceInfo]) -> bool:
    """No serial identifies this clock, but USB shows no other one of its model.

    The whole entry has to match: another path, or a serial that came back, is
    not the clock that was selected."""
    return (
        device.supported
        and device.inventory_complete
        and not usable_serial(device.serial)
        and [d for d in devices if d.product_id == device.product_id] == [device]
    )


def _require_identity(device: DeviceInfo, only_clock: Finder | None = None) -> None:
    """`only_clock` lists the clocks again, to accept one without a usable
    serial while it is the only one of its model. It never relaxes the checks
    of a clock that has a serial."""
    if not device.inventory_complete:
        raise BodnarError("GPS clock inventory truncated. Check the connected clocks.")
    if usable_serial(device.serial):
        return
    if only_clock is None:
        raise BodnarError(
            "Missing, all-zero or invalid USB serial. Clock commands disabled. "
            "If it is the only clock of its model, --only-clock allows them."
        )
    if not is_only_clock(device, only_clock()):
        raise BodnarError(
            "No usable USB serial, and this is not or no longer the only GPS clock of its "
            "model at this USB path. Unplug the others and check status again."
        )


def _verify_target(t: Transport, device: DeviceInfo, only_clock: Finder | None = None) -> None:
    """Identify the clock and its open USB handle before any command."""
    _require_identity(device, only_clock)
    if isinstance(t, HidrawTransport):
        t.verify_writer(device)


def _unique(device: DeviceInfo, devices: list[DeviceInfo]) -> bool:
    return sum(d.serial.lower() == device.serial.lower() for d in devices if d.readable) == 1


def _read(path: Path, limit: int = 512) -> str:
    try:
        with path.open("rb") as fh:
            return fh.read(limit).decode("utf-8", "replace").strip()
    except OSError:
        return ""


def _clean(text: str, limit: int = 80) -> str:
    return "".join(c for c in text if c.isprintable())[:limit]


def find(root: Path = SYSFS_HIDRAW, dev: Path = DEV) -> list[DeviceInfo]:
    """Leo Bodnar GPS clocks among the hidraw devices. Reads sysfs only."""
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    out = []
    for d in entries:
        uevent = dict(
            line.split("=", 1)
            for line in _read(d / "device" / "uevent", 2048).splitlines()
            if "=" in line
        )
        parts = uevent.get("HID_ID", "").split(":")
        if len(parts) != 3 or parts[1][-4:].lower() != VENDOR:
            continue
        pid = parts[2][-4:].lower()
        if pid not in MODELS and pid not in NEWER:
            continue  # Leo Bodnar joystick boards share the vendor id
        if len(out) == MAX_DEVICES:
            # An unseen clock could share the selected serial.
            return [replace(device, inventory_complete=False) for device in out]
        firmware, port = "", ""
        try:
            usb = (d / "device").resolve().parent.parent
            bcd = _read(usb / "bcdDevice", 8)
            if bcd:
                firmware = firmware_text(bcd)
                port = usb.name
        except (OSError, ValueError):
            pass
        out.append(
            DeviceInfo(
                path=str(dev / d.name),
                product_id=pid,
                name=_clean(uevent.get("HID_NAME", "")),
                serial=_clean(uevent.get("HID_UNIQ", ""), 40),
                firmware=firmware,
                usb_port=port,
            )
        )
    return out


class Transport(Protocol):
    def get_feature(self, report_id: int, size: int) -> bytes: ...
    def set_feature(self, data: bytes) -> None: ...
    def read_input(self, size: int, timeout: float) -> bytes: ...
    def close(self) -> None: ...


def _ioc(nr: int, size: int) -> int:
    # _IOC(_IOC_READ | _IOC_WRITE, 'H', nr, size) from linux/hidraw.h
    return (3 << 30) | (size << 16) | (ord("H") << 8) | nr


class HidrawTransport:
    """Linux /dev/hidrawN with the HIDIOC[GS]FEATURE ioctls."""

    def __init__(self, path: str, *, read_only: bool = False) -> None:
        if not sys.platform.startswith("linux"):
            raise BodnarError("reading a Leo Bodnar GPS clock needs Linux (hidraw)")
        try:
            self.read_only = read_only
            access = os.O_RDONLY if read_only else os.O_RDWR
            self.fd = os.open(path, access | os.O_NONBLOCK | os.O_CLOEXEC)
        except PermissionError:
            raise BodnarError(
                f"no permission to open {path}: install the sdr-box udev rule "
                "(group plugdev) or run as root"
            ) from None
        except OSError as exc:
            raise BodnarError(f"cannot open {path}: {exc.strerror or exc}") from None

    def verify_writer(self, device: DeviceInfo) -> None:
        """Check the opened USB handle, since a hidraw path can be reused."""
        import fcntl

        # linux/hidraw.h: HIDIOCGRAWINFO and HIDIOCGRAWUNIQ are _IOR,
        # unlike the bidirectional feature-report ioctls.
        read = (2 << 30) | (ord("H") << 8)
        try:
            info = fcntl.ioctl(self.fd, read | (8 << 16) | 0x03, bytes(8))
            serial = fcntl.ioctl(self.fd, read | (256 << 16) | 0x08, bytes(256))
        except OSError as exc:
            raise BodnarError(f"cannot verify clock identity: {exc.strerror or exc}") from None
        bus, vendor, product = struct.unpack("=IHH", info)
        if (
            bus != 0x03  # BUS_USB
            or vendor != int(VENDOR, 16)
            or product != int(device.product_id, 16)
            or serial.split(b"\0", 1)[0] != device.serial.encode()
        ):
            raise BodnarError("clock identity changed; check the USB connection and refresh status")

    def get_feature(self, report_id: int, size: int) -> bytes:
        import fcntl

        buf = bytearray(size)
        buf[0] = report_id
        try:
            n = fcntl.ioctl(self.fd, _ioc(0x07, size), buf, True)
        except OSError as exc:
            raise BodnarError(f"reading the settings failed: {exc.strerror or exc}") from None
        return bytes(buf[: max(0, min(n, size))])

    def set_feature(self, data: bytes) -> None:
        import fcntl

        if self.read_only:
            raise BodnarError("read-only GPS clock handle")
        buf = bytearray(data)
        try:
            fcntl.ioctl(self.fd, _ioc(0x06, len(buf)), buf, True)
        except OSError as exc:
            raise BodnarError(f"writing to the device failed: {exc.strerror or exc}") from None

    def read_input(self, size: int, timeout: float) -> bytes:
        ready, _, _ = select.select([self.fd], [], [], max(0.0, timeout))
        if not ready:
            return b""
        try:
            return os.read(self.fd, size)
        except BlockingIOError:
            return b""
        except OSError as exc:
            raise BodnarError(f"reading the status failed: {exc.strerror or exc}") from None

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


@dataclass
class Status:
    sat_lock: bool | None = None
    pll_lock: bool | None = None
    loss_count: int | None = None
    error: str = ""

    @property
    def locked(self) -> bool:
        return bool(self.sat_lock and self.pll_lock)


def read_status(
    t: Transport, timeout: float = READ_TIMEOUT, clock: Callable[[], float] = time.monotonic
) -> Status:
    """The two status bytes of the next input report, within `timeout`."""
    from .bodnar_ubx import valid_report

    deadline = clock() + timeout
    for _ in range(MAX_FRAMES):
        left = deadline - clock()
        if left <= 0:
            break
        frame = t.read_input(INPUT_SIZE, left)
        if valid_report(frame):
            return Status(
                sat_lock=not frame[1] & 0x01, pll_lock=not frame[1] & 0x02, loss_count=frame[0]
            )
    return Status(error=f"no status report from the device within {timeout:g} s")


def read_settings(t: Transport) -> Settings:
    return Settings.decode(t.get_feature(FEATURE_REPORT_ID, REPORT_SIZE))


def write_settings(
    t: Transport,
    new: Settings,
    old: Settings,
    sleep: Callable[[float], None] = time.sleep,
    *,
    outputs: int = 2,
) -> list[str]:
    """Send only what changed, in lbgpsdo's order; returns what was sent."""
    bad = new.problems()
    if bad:
        raise BodnarError("; ".join(bad))
    commands = []
    if new.pll_key() != old.pll_key():
        commands.append(("PLL dividers", new.pll_command()))
    if new.level != old.level:
        commands.append(("drive level", _command(CMD_LEVEL, new.level)))
    if (new.out1, new.out2) != (old.out1, old.out2):
        enabled = (1 if new.out1 else 0) | (2 if new.out2 else 0)
        commands.append(("output enables", _command(CMD_OUTPUT, enabled)))
    if not commands:
        return []
    sleep(WRITE_PAUSE)
    sent = []
    failure = ""
    for name, command in commands:
        try:
            t.set_feature(command)
        except (BodnarError, OSError) as exc:
            failure = f"{name} failed: {exc}. "
            break
        sent.append(name)
    # A failed transfer may still have reached nonvolatile storage. Never
    # replay or roll back commands. Perform a single independent read-back.
    sleep(WRITE_PAUSE)
    progress = f"Commands sent: {', '.join(sent) or 'none confirmed'}. "
    try:
        back = read_settings(t)
    except (BodnarError, OSError) as exc:
        raise BodnarError(
            f"{failure}{progress}Clock state unknown: {exc}. Check status before retrying."
        ) from None
    if failure or back != new:
        problem = failure or "The device reports different settings after the write. "
        raise BodnarError(
            f"{problem}{progress}Read-back: {', '.join(back.describe(outputs))}. Check status before retrying."
        )
    return sent


def _command(cmd: int, value: int) -> bytes:
    buf = bytearray(REPORT_SIZE)
    buf[1], buf[2] = cmd, value
    return bytes(buf)


def _ubx_poll(message: bytes) -> bytes:
    """Ask the GPS receiver for one UBX message: class, id and no payload."""
    buf = bytearray(REPORT_SIZE)
    buf[1], buf[2:4] = CMD_UBX, message
    return bytes(buf)


# ------------------------------------------------------------------ high level

Opener = Callable[[str], Transport]
_open_lock = threading.Lock()  # one HID conversation at a time in this process


def _select(
    devices: list[DeviceInfo], serial: str | None, *, allow_read_only: bool = False
) -> DeviceInfo:
    usable = [d for d in devices if d.readable]
    if serial:
        usable = [d for d in usable if d.serial.lower() == serial.lower() or d.path == serial]
        if not usable:
            raise BodnarError(f"no Leo Bodnar GPS clock with serial or path {serial}")
        if len(usable) > 1:
            raise BodnarError("multiple GPS clocks match this serial or path")
    if not usable:
        raise BodnarError("no Leo Bodnar GPS clock found")
    if len(usable) > 1:
        raise BodnarError("more than one Leo Bodnar GPS clock: choose one with --serial")
    device = usable[0]
    # A path is a convenience selector. It cannot disambiguate two clocks
    # with the same serial when a USB device is replaced.
    if not _unique(device, devices):
        raise BodnarError("multiple GPS clocks share the same USB serial")
    if not device.supported and not allow_read_only:
        raise BodnarError(f"{device.model} is read-only; use gpsdo status")
    return device


def _reader(opener: Opener, path: str) -> Transport:
    if opener is HidrawTransport:
        return HidrawTransport(path, read_only=True)
    return opener(path)


def telemetry(
    device: DeviceInfo, opener: Opener = HidrawTransport, ask: bool = False, finder: Finder = find
) -> dict:
    """Sample the existing input stream. `ask` polls the receiver once per message.

    A poll reads a value. No enable or configuration command is ever sent, so
    the only clock of its model can be asked without a usable serial."""
    from .bodnar_ubx import read_telemetry

    if not device.supported:
        raise BodnarError("satellite telemetry needs an LBE-1418 or Mini")
    if ask:
        _require_identity(device, finder)
        if not can_query_receiver(device):
            raise BodnarError("Firmware 1.05 cannot return receiver data. Use gpsdo status.")
    if not _open_lock.acquire(blocking=False):
        raise BusyError("GPS clock busy; try another sample later")
    try:
        t = opener(device.path) if ask else _reader(opener, device.path)
        try:
            if ask:
                _verify_target(t, device, finder)
            return read_telemetry(t, ask=(lambda m: t.set_feature(_ubx_poll(m))) if ask else None)
        finally:
            t.close()
    finally:
        _open_lock.release()


def _status_row(d: DeviceInfo, row: dict, t: Transport, timeout: float) -> None:
    if not d.supported:
        try:
            row["status"], row["settings"] = bodnar_142x.read_status(d.product_id, t)
            row["error"] = row["status"]["error"]
        except ValueError as exc:
            raise BodnarError(str(exc)) from None
        return
    errors = []
    try:
        st = read_status(t, timeout)
        row["status"] = asdict(st) | {"locked": st.locked}
        if st.error:
            errors.append(st.error)
    except BodnarError as exc:
        errors.append(str(exc))
    try:
        row["settings"] = settings_view(read_settings(t), d.outputs)
    except BodnarError as exc:
        errors.append(str(exc))
    row["error"] = "; ".join(errors)


def snapshot(
    devices: list[DeviceInfo] | None = None,
    opener: Opener = HidrawTransport,
    timeout: float = READ_TIMEOUT,
) -> list[dict]:
    """Status and settings of every Leo Bodnar clock found. Read only."""
    devices = find() if devices is None else devices
    out = []
    for d in devices:
        alone = _unique(d, devices)
        unique = alone and d.inventory_complete and usable_serial(d.serial)
        only = alone and is_only_clock(d, devices)
        row: dict[str, Any] = {
            "command_identity_ok": unique and d.supported,
            "can_query_receiver": (unique or only) and can_query_receiver(d),
            "identity_ok": unique,
            "only_clock": only,
            "path": d.path,
            "product_id": d.product_id,
            "model": d.model,
            "name": d.name,
            "serial": d.serial,
            "firmware": d.firmware,
            "usb_port": d.usb_port,
            "outputs": d.outputs,
            "supported": d.supported,
            "read_only": d.readable and not d.supported,
            "status": None,
            "settings": None,
            "error": "",
        }
        if not d.readable:
            row["error"] = "unknown GPS clock model"
            out.append(row)
            continue
        try:
            with _open_lock:
                t = _reader(opener, d.path)
                try:
                    _status_row(d, row, t, timeout)
                finally:
                    t.close()
        except BodnarError as exc:
            row["error"] = str(exc)
        out.append(row)
    return out


def settings_view(s: Settings, outputs: int = 2) -> dict:
    view = {
        "outputs": [
            {"n": n, "enabled": on, "hz": float(f), "exact": f.denominator == 1, "text": _hz(f)}
            for n, on, f in ((1, s.out1, s.fout1), (2, s.out2, s.fout2))[:outputs]
        ],
        "drive_ma": s.drive_ma,
        "drive_dbm": s.estimated_dbm(outputs),
        "raw": s.to_json(),
        "problems": s.problems(),
    }
    return view


@dataclass
class Change:
    """What the user asked to change. None = leave as it is."""

    f1: int | None = None
    f2: int | None = None
    out1: bool | None = None
    out2: bool | None = None
    drive_ma: int | None = None
    raw: Settings | None = None  # a whole settings set (restore)

    def empty(self) -> bool:
        return all(v is None for v in asdict(self).values())


def proposed(old: Settings, change: Change, outputs: int = 2) -> Settings:
    if change.raw is not None:
        return change.raw
    new = old
    if change.f1 is not None or change.f2 is not None:
        if outputs < 2 and change.f2 is not None:
            raise BodnarError("this model has one output")
        f1 = change.f1 if change.f1 is not None else old.fout1
        if Fraction(f1).denominator != 1:
            raise BodnarError("output 1 is not a whole number of Hz now: give its frequency too")
        new = plan(int(f1), change.f2, current=old)
    if change.drive_ma is not None:
        if change.drive_ma not in LEVEL_MA:
            raise BodnarError("drive must be 8, 16, 24 or 32 mA")
        new = replace(new, level=LEVEL_MA.index(change.drive_ma))
    if change.out1 is not None:
        new = replace(new, out1=change.out1)
    if change.out2 is not None:
        if outputs < 2:
            raise BodnarError("this model has one output")
        new = replace(new, out2=change.out2)
    return new


REFERENCE_HZ = 10_000_000  # what the radios' clock inputs take


def guard(old: Settings, new: Settings, feeds: dict[int, list[str]]) -> list[str]:
    """Reasons to refuse: an output cabled to radios (`gpsdo: feeds:`) would
    stop giving 10 MHz or be switched off."""
    out = []
    for n, on, f in ((1, new.out1, new.fout1), (2, new.out2, new.fout2)):
        radios = feeds.get(n) or []
        if not radios:
            continue
        who = ", ".join(radios)
        if not on:
            out.append(f"output {n} feeds {who}: switching it off would take away their reference")
        elif f != REFERENCE_HZ:
            out.append(f"output {n} feeds {who}: they take 10 MHz, not {_hz(f)}")
    return out


def apply(
    device: DeviceInfo,
    change: Change,
    *,
    feeds: dict[int, list[str]] | None = None,
    force: bool = False,
    confirm_drive: bool = False,
    dry_run: bool = False,
    only_clock: Finder | None = None,
    opener: Opener = HidrawTransport,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """Plan, guard, write and verify one change. Returns old/new/sent."""
    if not device.supported:
        raise BodnarError(f"{device.model}: sdrbox does not write this model")
    with _open_lock:
        t = _reader(opener, device.path) if dry_run else opener(device.path)
        try:
            # Even a restore preview must identify the open handle used to read the plan.
            if not dry_run or change.raw is not None:
                _verify_target(t, device, only_clock)
            old = read_settings(t)
            new = proposed(old, change, device.outputs)
            feeds = feeds or {}
            if device.outputs == 1 and (feeds.get(2) or old.out2 != new.out2):
                raise BodnarError("this model has one output; check the backup and feeds")
            if problems := new.problems():
                raise BodnarError("; ".join(problems))
            refused = guard(old, new, feeds)
            if refused and not force:
                raise BodnarError("; ".join(refused) + " (use --force if the cables changed)")
            if old.level != new.level and any(feeds.values()):
                cables = "; ".join(
                    f"output {i}: {', '.join(names)}" for i, names in sorted(feeds.items()) if names
                )
                warning = f"Drive changes from {old.drive_ma} to {new.drive_ma} mA for {cables}"
                if confirm_drive is not True:
                    raise BodnarError(
                        f"{warning}. Check input levels and acknowledge with --confirm-drive."
                    )
                refused.append(warning)
            sent = [] if dry_run else write_settings(t, new, old, sleep, outputs=device.outputs)
        finally:
            t.close()
    return {
        "old": settings_view(old, device.outputs),
        "new": settings_view(new, device.outputs),
        "sent": sent,
        "dry_run": dry_run,
        "warnings": refused,
    }


def identify(
    device: DeviceInfo,
    output: int,
    opener: Opener = HidrawTransport,
    only_clock: Finder | None = None,
) -> None:
    """Blink the LED of output 1 or 2; 0 stops blinking."""
    if not device.supported:
        raise BodnarError("this clock does not support identification")
    if output not in (0, 1, 2) or output > device.outputs:
        raise BodnarError(f"output must be 0 (stop) or 1..{device.outputs}")
    with _open_lock:
        t = opener(device.path)
        try:
            _verify_target(t, device, only_clock)
            t.set_feature(_command(CMD_IDENTIFY, output))
        finally:
            t.close()


# ------------------------------------------------------------------ stations file


@dataclass(frozen=True)
class GpsdoConf:
    serial: str = ""
    feeds: dict[int, list[str]] = field(default_factory=dict)


def parse_conf(raw: Any, devices: Iterable[str] | None = None) -> GpsdoConf:
    """`gpsdo:` in the stations file:

    gpsdo:
      serial: 0C7BB80E7123      # only needed with more than one
      feeds:                    # which radios each output's cable reaches
        1: [airspy, hackrf]
        2: [bladerf]
    """
    if raw is None:
        return GpsdoConf()
    if not isinstance(raw, dict):
        raise ValueError("gpsdo: must be a mapping with serial: and feeds:")
    unknown = set(raw) - {"serial", "feeds"}
    if unknown:
        raise ValueError(f"gpsdo: unknown keys {', '.join(sorted(map(str, unknown)))}")
    serial = raw.get("serial", "")
    if (
        type(serial) not in (str, int)
        or len(str(serial)) > 40
        or str(serial) != str(serial).strip()
        or "/" in str(serial)
        or not str(serial).isprintable()
    ):
        raise ValueError("gpsdo: serial: use the clock serial, not a device path")
    feeds_raw = raw.get("feeds", {})
    if not isinstance(feeds_raw, dict):
        raise ValueError("gpsdo: feeds: must map an output number to radio names")
    known = None if devices is None else set(devices)
    feeds: dict[int, list[str]] = {}
    seen: set[str] = set()
    for k, v in feeds_raw.items():
        if str(k) not in ("1", "2"):
            raise ValueError(f"gpsdo: feeds: output {k!r} must be 1 or 2")
        if int(k) in feeds:
            raise ValueError(f"gpsdo: feeds: duplicate output {k}")
        names = [v] if isinstance(v, str) else v
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ValueError(f"gpsdo: feeds: {k}: must be a radio name or a list of them")
        for n in names:
            if known is not None and n not in known:
                raise ValueError(f"gpsdo: feeds: {k}: {n!r} is not a device in this file")
            if n in seen:
                raise ValueError(f"gpsdo: feeds: {n!r} is listed on both outputs")
            seen.add(n)
        feeds[int(k)] = list(names)
    return GpsdoConf(serial=str(serial), feeds=feeds)


# ------------------------------------------------------------------ text


def summary(
    rows: list[dict], feeds: dict[int, list[str]] | None = None, serial: str = ""
) -> list[str]:
    lines = []
    selected = [
        r
        for r in rows
        if (r["supported"] or r.get("read_only"))
        and (not serial or r["serial"].lower() == serial.lower())
    ]
    if (serial or feeds) and len(selected) != 1:
        lines.append("Configured GPS clock missing or ambiguous. Check USB and serial.")
    for r in rows:
        head = f"Leo Bodnar {r['model']}"
        if r["serial"]:
            head += f" s/n {r['serial']}"
        if r["firmware"]:
            head += f", firmware {r['firmware']}"
        st = r["status"]
        if st and st["sat_lock"] is not None:
            gps = "locked" if st["sat_lock"] else "NOT LOCKED"
            pll = "locked" if st["pll_lock"] else "NOT LOCKED"
            extra = (
                f", signal lost {st['loss_count']} times"
                if st.get("loss_count") is not None
                else ""
            )
            if st.get("mode"):
                extra += f", {st['mode']} mode"
            if "antenna_ok" in st:
                extra += ", antenna OK" if st["antenna_ok"] else ", antenna warning"
            lines.append(f"{head}: GPS {gps}, PLL {pll}{extra}")
        else:
            lines.append(f"{head}: {r['error'] or 'status not read'}")
        if r.get("only_clock"):
            lines.append("  No usable USB serial. Commands disabled without --only-clock.")
        elif r.get("identity_ok") is False:
            lines.append("  USB identity missing or ambiguous. Commands disabled.")
        s = r["settings"]
        if s:
            for o in s["outputs"]:
                fed = ", ".join((feeds or {}).get(o["n"], [])) if selected == [r] else ""
                state = {True: "on", False: "OFF", None: "enable unknown"}[o["enabled"]]
                if "power_low" in o:
                    state += ", low power" if o["power_low"] else ", normal power"
                lines.append(
                    f"  output {o['n']}: {o['text']} {state}" + (f" -> {fed}" if fed else "")
                )
            if s["drive_ma"] is None:
                continue
            drive = f"  drive {s['drive_ma']} mA"
            if s["drive_dbm"] is not None:
                drive += f" (about {s['drive_dbm']:+.1f} dBm into 50 ohm at 10 MHz)"
            lines.append(drive)
        elif r["status"] and r["error"]:
            lines.append(f"  {r['error']}")
    return lines


def health_lines(rows: list[dict], conf: GpsdoConf, external: list[str]) -> list[tuple[str, str]]:
    """(PASS|WARN, text) per GPS clock for the periodic health check."""
    out = []
    matches = [
        r
        for r in rows
        if (r["supported"] or r.get("read_only"))
        and (not conf.serial or r["serial"].lower() == conf.serial.lower())
    ]
    if conf.serial or any(conf.feeds.values()):
        if not matches:
            text = "The configured GPS clock is not on this box's USB, or not a supported one. "
            return [("WARN", text + "On another supply it can still give its 10 MHz, unseen")]
        if len(matches) > 1:
            return [
                ("WARN", "Multiple GPS clocks match the configured feeds; select a unique serial")
            ]
    for r in matches:
        st = r["status"] or {}
        fed = sorted({n for names in conf.feeds.values() for n in names}) or external
        who = f"; radios on this reference: {', '.join(fed)}" if fed else ""
        if r.get("identity_ok") is False:
            out.append(
                ("WARN", "GPS clock identity is missing or ambiguous. Check USB and serial.")
            )
        if st.get("sat_lock") is None:
            out.append(("WARN", f"status not read: {r['error'] or 'no answer'}{who}"))
        elif st["locked"] and r.get("identity_ok") is not False:
            extra = (
                f", signal lost {st['loss_count']} times so far"
                if st.get("loss_count") is not None
                else ""
            )
            out.append(("PASS", f"GPS and PLL locked{extra}"))
        elif not st["locked"]:
            lost = [x for x, ok in (("GPS", st["sat_lock"]), ("PLL", st["pll_lock"])) if not ok]
            out.append(
                (
                    "WARN",
                    f"{' and '.join(lost)} not locked according to the clock. Verify the reference independently{who}",
                )
            )
        s = r["settings"]
        if st.get("antenna_ok") is False:
            out.append(("WARN", "GPS clock reports an antenna warning"))
        if not s and st and r.get("product_id") == bodnar_142x.DIFFERENTIAL and conf.feeds:
            out.append(("WARN", f"LBE-1423 reports flags only. Cannot verify output settings{who}"))
        elif not s and st.get("sat_lock") is not None and (r["error"] or conf.feeds):
            out.append(("WARN", f"settings not read: {r['error'] or 'no answer'}{who}"))
        if s and conf.feeds:
            for n, names in conf.feeds.items():
                if names and n > len(s["outputs"]):
                    out.append(("WARN", f"output {n} is missing for {', '.join(names)}"))
            for o in s["outputs"]:
                names = conf.feeds.get(o["n"])
                if names and o["enabled"] is None:
                    out.append(
                        (
                            "WARN",
                            f"output {o['n']} feeds {', '.join(names)}: {o['text']}, enable unknown",
                        )
                    )
                elif names and (not o["enabled"] or o["hz"] != REFERENCE_HZ):
                    out.append(
                        ("WARN", f"output {o['n']} feeds {', '.join(names)} but gives "
                         f"{o['text'] if o['enabled'] else 'nothing (off)'}")
                    )  # fmt: skip
    return out


# ------------------------------------------------------------------ command


MAX_STATIONS_BYTES = 1024 * 1024
MAX_BACKUP_BYTES = 16 * 1024


# When a file declares any metadata, the USB ID is required, and the serial or,
# for a clock that reported no usable one, the model. Other labels are optional.
_BACKUP_MODELS = {
    CLASSIC: "GPS Reference Clock (dual output, LBE-1418 family)",
    MINI: "Mini GPS Reference Clock (single output)",
}


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict:
    data = {}
    for name, value in pairs:
        if name in data:
            raise BodnarError("duplicate JSON field in GPS clock backup")
        data[name] = value
    return data


def _restore_settings(path: Path, device: DeviceInfo, only_clock: Finder | None = None) -> Settings:
    from .fileio import read_regular_bytes

    _require_identity(device, only_clock)
    data = json.loads(
        read_regular_bytes(path, MAX_BACKUP_BYTES).data, object_pairs_hook=_unique_fields
    )
    if not isinstance(data, dict) or "meta" not in data:
        return Settings.from_json(data)  # legacy unbound settings
    meta = data.pop("meta")
    if not isinstance(meta, dict):
        raise BodnarError("invalid GPS clock backup metadata")
    if "restore_warning" in meta:
        raise BodnarError("backup contains a restore warning. Inspect the saved plan offline.")
    bound = meta["serial"] == device.serial if "serial" in meta else "model" in meta
    if meta.get("usb_id") != f"{VENDOR}:{device.product_id}" or not bound:
        raise BodnarError("backup USB model or serial missing or different from the selected clock")
    if "model" in meta and meta["model"] != _BACKUP_MODELS[device.product_id]:
        raise BodnarError("backup model conflicts with the USB identity")
    labels = ("firmware", "saved", "tool", "reason")  # GUI backups include a reason
    if set(meta) - {"usb_id", "serial", "model", "fout1", "fout2", *labels}:
        raise BodnarError("unknown GPS clock backup metadata")
    for field_name in labels:
        if field_name in meta:
            value = meta[field_name]
            if not isinstance(value, str) or not value.strip() or not value.isprintable():
                raise BodnarError(f"invalid backup {field_name}")
    if set(data) != set(Settings.__dataclass_fields__):
        raise BodnarError("device-bound backup has missing or unknown settings")
    settings = Settings.from_json(data)
    for key, hz in (("fout1", settings.fout1), ("fout2", settings.fout2)):
        if key in meta and meta[key] != {
            "exact": f"{hz.numerator}/{hz.denominator}",
            "value": float(hz),
        }:
            raise BodnarError(f"backup {key} disagrees with the divider plan")
    return settings


def _save_backup(path: Path, text: str) -> None:
    """Keep USB serials private and never partially overwrite an existing backup."""
    import tempfile

    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise BodnarError("backup destination must be a regular file")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, mode="w", encoding="utf-8", delete=False
        ) as f:
            tmp = Path(f.name)
            f.write(text)
        tmp.replace(path)
    except OSError:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        raise


def load_conf(path: Path) -> GpsdoConf:
    """A write must use the exact stations file the operator selected."""
    import yaml

    from . import config as cfg
    from .fileio import read_regular_bytes

    class StationsLoader(yaml.SafeLoader):
        # Reject duplicate explicit keys before PyYAML silently replaces
        # the first mapping. Keep YAML merge keys for station templates.
        def construct_mapping(self, node, deep=False):
            seen = set()
            for key, _ in node.value:
                if key.tag == "tag:yaml.org,2002:merge":
                    continue
                name = self.construct_object(key, deep=False)
                if name in seen:
                    raise BodnarError("duplicate key in stations file")
                seen.add(name)
            return super().construct_mapping(node, deep)

    try:
        raw = yaml.load(read_regular_bytes(path, MAX_STATIONS_BYTES).data, Loader=StationsLoader)
        if not isinstance(raw, dict) or not raw:
            raise BodnarError("empty or invalid stations file")
        c = cfg.parse(raw)
        return parse_conf(c.sections.get("gpsdo"), c.devices)
    except yaml.YAMLError:
        # Parser diagnostics can include secrets in neighbouring YAML lines.
        raise BodnarError("invalid YAML in stations file") from None
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise BodnarError(f"cannot validate stations file ({type(exc).__name__})") from None


def _conf(args) -> tuple[GpsdoConf, list[str]]:
    from . import config as cfg

    try:
        return load_conf(Path(getattr(args, "config", None) or cfg.DEFAULT_PATH)), []
    except BodnarError as exc:
        return GpsdoConf(), [f"{exc}. Check the file with sdrbox check before changing the clock."]


def _freq(text: str) -> int:
    from .units import parse_freq

    hz = parse_freq(text)
    if hz <= 0:
        raise BodnarError(f"not a frequency: {text}")
    return hz


def cmd_gpsdo(
    args, out, opener: Opener = HidrawTransport, finder: Callable[[], list[DeviceInfo]] = find
) -> int:
    action = args.gpsdo_action
    try:
        if action == "plan":
            s = plan(_freq(args.f1), _freq(args.f2) if args.f2 else None)
            if args.json:
                out.write(json.dumps(s.to_json(), indent=2) + "\n")
            else:
                for line in s.describe():
                    out.write(line + "\n")
            return 0
        conf, notes = _conf(args)
        devices = finder()
        if action == "status":
            rows = snapshot(devices, opener)
            if args.json:
                out.write(
                    json.dumps(
                        {
                            "devices": rows,
                            "feeds": conf.feeds,
                            "gpsdo_serial": conf.serial,
                            "notes": notes,
                        },
                        indent=2,
                    )
                    + "\n"
                )
            else:
                for line in summary(rows, conf.feeds, conf.serial) or [
                    "no Leo Bodnar GPS clock found on USB"
                ]:
                    out.write(line + "\n")
                for n in notes:
                    out.write(f"note: {n}\n")
            return 0
        if notes and action != "backup":
            raise BodnarError(notes[0])
        compare = action == "compare"
        device = _select(devices, args.serial or conf.serial or None, allow_read_only=compare)
        if action != "backup":
            if conf.serial and _select(devices, conf.serial, allow_read_only=compare) != device:
                raise BodnarError("selected clock differs from gpsdo.serial in the stations file")
            if any(conf.feeds.values()) and not conf.serial:
                _select(
                    devices, None, allow_read_only=compare
                )  # a CLI override cannot disambiguate feed wiring

        if action == "compare":
            from . import bodnar_compare

            return bodnar_compare.cmd_compare(args, out, device, opener)
        if action == "telemetry":
            report = telemetry(device, opener, ask=args.ask, finder=finder)
            if args.json:
                out.write(json.dumps(report, indent=2) + "\n")
            else:
                flags = report["clock"]
                states = {True: "locked", False: "unlocked", None: "unknown"}
                out.write(
                    f"Clock GPS: {states[flags['sat_lock']]}, PLL: {states[flags['pll_lock']]}\n"
                )
                if report["note"]:
                    out.write(report["note"] + "\n")
                if report["available"]:
                    valid = {True: "valid", False: "invalid", None: "unconfirmed"}[report["fix_ok"]]
                    out.write(f"Fix: {report['fix'] or 'unknown'} ({valid})\n")
                    if flags["sat_lock"] is False and report["fix_ok"] is True:
                        out.write(
                            "Receiver fix and clock GPS flag disagree. Check the reference.\n"
                        )
                    for key in ("seen", "used"):
                        if report[key] is not None:
                            out.write(f"Satellites {key}: {report[key]}\n")
                    for sat in report["satellites"]:
                        status = "used" if sat["used"] else "unused"
                        out.write(f"{sat['gnss']} {sat['sv']}: {sat['cno']} dB-Hz ({status})\n")
            return 0 if report["available"] else 3
        only_clock = finder if getattr(args, "only_clock", False) else None
        if action == "identify":
            identify(device, 0 if args.output == "off" else int(args.output), opener, only_clock)
            out.write(
                "stopped blinking\n"
                if args.output == "off"
                else f"output {args.output} LED blinks\n"
            )
            return 0
        if action == "backup":
            _require_identity(device, finder)
            with _open_lock:
                t = _reader(opener, device.path)
                try:
                    _verify_target(t, device, finder)  # read-only identity ioctls
                    s = read_settings(t)
                finally:
                    t.close()
            meta = {"usb_id": f"{VENDOR}:{device.product_id}"}
            if usable_serial(device.serial):
                meta["serial"] = device.serial
            else:  # still fits once the clock reports its serial again
                meta["model"] = _BACKUP_MODELS[device.product_id]
            if problems := s.problems():
                meta["restore_warning"] = ". ".join(problems)
            text = json.dumps({**s.to_json(), "meta": meta}, indent=2) + "\n"
            if args.file == "-":
                out.write(text)
            else:
                _save_backup(Path(args.file), text)
                out.write(f"saved to {args.file}\n")
                if problems:
                    out.write(
                        "warning: saved for diagnosis only. The clock's plan failed validation.\n"
                    )
            return 0
        if action == "restore":
            change = Change(raw=_restore_settings(Path(args.file), device, only_clock))
        else:  # set
            change = Change(
                f1=_freq(args.out1) if args.out1 else None,
                f2=_freq(args.out2) if args.out2 else None,
                out1={"on": True, "off": False}.get(args.enable1 or ""),
                out2={"on": True, "off": False}.get(args.enable2 or ""),
                drive_ma=args.drive,
            )
            if change.empty():
                raise BodnarError("nothing to change: give --out1, --out2, --enable1/2 or --drive")
        res = apply(
            device,
            change,
            feeds=conf.feeds,
            force=args.force,
            confirm_drive=args.confirm_drive,
            dry_run=args.dry_run,
            only_clock=only_clock,
            opener=opener,
        )
    except (BodnarError, OSError, ValueError, RecursionError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    if args.json:
        out.write(json.dumps(res, indent=2) + "\n")
        return 0
    new = Settings.from_json(res["new"]["raw"])
    out.write(("would write" if res["dry_run"] else "written") + ":\n")
    for line in new.describe(device.outputs):
        out.write(f"  {line}\n")
    for w in res["warnings"]:
        out.write(f"warning: {w}\n")
    if not res["dry_run"]:
        out.write(
            ("sent " + ", ".join(res["sent"]) if res["sent"] else "nothing changed")
            + "; read back and verified\n"
        )
        out.write(
            "Radios that pick their clock at power-up (Airspy R2) need a power cycle to use a new reference.\n"
        )
    return 0


def add_commands(sub) -> None:
    from . import bodnar_compare

    p = sub.add_parser(
        "gpsdo", help="Leo Bodnar GPS reference clock: lock status, outputs, settings"
    )
    p.add_argument(
        "--config",
        default=argparse.SUPPRESS,
        help="stations file (default /etc/sdrbox/stations.yaml)",
    )
    p.add_argument("--json", action="store_true")
    p.add_argument("--serial", help="which GPS clock, when more than one (serial or /dev/hidrawN)")
    s = p.add_subparsers(dest="gpsdo_action", required=True)
    bodnar_compare.add_command(s)
    te = s.add_parser("telemetry", help="sample satellite signals for up to two seconds")
    te.add_argument(
        "--ask",
        action="store_true",
        help="ask the receiver once for its fix and satellites (changes no setting)",
    )
    s.add_parser("status", help="GPS and PLL lock, signal-loss count, outputs (read only)")
    pl = s.add_parser("plan", help="show the PLL dividers for output frequencies; opens no device")
    pl.add_argument("f1", help="output 1, e.g. 10M")
    pl.add_argument("f2", nargs="?", help="output 2, e.g. 25M")
    st = s.add_parser("set", help="change output frequencies, enables or drive level")
    st.add_argument("--out1", metavar="FREQ", help="output 1 frequency, e.g. 10M")
    st.add_argument(
        "--out2", metavar="FREQ", help="output 2 frequency (shares the oscillator with output 1)"
    )
    st.add_argument("--enable1", choices=("on", "off"))
    st.add_argument("--enable2", choices=("on", "off"))
    st.add_argument(
        "--drive", type=int, choices=LEVEL_MA, help="drive strength in mA (both outputs)"
    )
    rs = s.add_parser("restore", help="write settings saved by `backup` (or by lbgpsdo.py backup)")
    rs.add_argument("file")
    for q in (st, rs):
        q.add_argument("--dry-run", action="store_true", help="show what would be written")
        q.add_argument(
            "--force", action="store_true", help="override the 10 MHz feed check after rewiring"
        )
        q.add_argument(
            "--confirm-drive",
            action="store_true",
            help="acknowledge the shared drive change on connected receivers",
        )
    bk = s.add_parser("backup", help="save settings as JSON bound to the USB model and serial")
    bk.add_argument("file", help="file, or - for standard output")
    idf = s.add_parser("identify", help="blink an output's LED")
    idf.add_argument("output", choices=("1", "2", "off"))
    for q in (st, rs, idf):
        q.add_argument(
            "--only-clock",
            action="store_true",
            help="accept a clock without a usable serial while it is the only one of its model",
        )
    p.set_defaults(func=cmd_gpsdo)
