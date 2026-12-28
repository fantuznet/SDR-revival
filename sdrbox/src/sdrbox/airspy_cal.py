"""Airspy R2 / Mini: the clock correction stored in the radio, and its clock source.

What the airspyone firmware (v1.0.0-rc10, github.com/airspy/airspyone_firmware,
common/airspy_core.c and airspy_calib.h) does at power-up:

- it reads a 12-byte record at SPI flash offset 0x20000 (sector 2):
  header 0xCA1B0001, Unix time, correction in ppb (all little-endian). When
  the header is valid and the radio runs on its own 25 MHz crystal, the tuner
  is told the crystal runs at 25 MHz x (1 + ppb / 1e9). Every program that
  opens the radio then gets the correction, with no ppm setting of its own;
- on an R2, it checks the Si5351C clock chip's loss-of-signal bit (register 0,
  bit 4). With a signal on the clock input it loads the 10 MHz CLKIN plan
  (register 15 = 0x0C: both PLLs from CLKIN) and ignores the stored
  correction; without one, the crystal plan (register 15 = 0x00). This
  happens once, at power-up: a reference connected later is not used until
  the radio is replugged.

Flashing firmware (airspy_spiflash -w) erases only the first 64 KB, so the
record survives an update; sdrbox still reads it before and after.

Reading uses the vendor's tools from the distribution's airspy package
(airspy_spiflash -a/-l, airspy_si5351c). Writing needs airspy_calibrate, which
Debian and Ubuntu do not ship (airspy 1.0.10), so sdrbox does what it does
through libairspy itself: erase sector 2 (the firmware refuses sectors 0 and
1, where it lives), write the record, read it back.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import re
import struct
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from .fileio import read_regular_bytes

Runner = Callable[[Sequence[str], float], tuple[int, str]]

CALIB_OFFSET = 0x20000
CALIB_SECTOR = 2  # 64 KB sectors: 2 x 64 KB = 0x20000
CALIB_HEADER = 0xCA1B0001
CALIB_SIZE = 12
# Same bound as the stations file's ppm (config.py): a crystal 200 ppm off is broken.
MAX_PPB = 200_000

SI5351C_SYS_INIT = 0x80
SI5351C_LOL_A = 0x20  # live status, not the sticky interrupt register
SI5351C_LOL_B = 0x40
SI5351C_LOS_CLKIN = 0x10  # register 0, bit 4: no signal on CLKIN
SI5351C_PLL_SRC_CLKIN = 0x0C  # register 15, bits 2-3: PLL A and B from CLKIN


@dataclass(frozen=True)
class Calibration:
    valid: bool
    ppb: int = 0
    timestamp: int = 0
    raw: bytes = b""

    @property
    def ppm(self) -> float:
        return self.ppb / 1000.0

    def describe(self) -> str:
        if not self.valid:
            return "none stored"
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.timestamp))
        return f"{self.ppm:+.3f} ppm ({self.ppb:+d} ppb), written {when}"


def parse(data: bytes) -> Calibration:
    """The 12-byte record; an erased sector (0xFF...) is 'none stored'."""
    if len(data) < CALIB_SIZE:
        return Calibration(False, raw=bytes(data))
    header, stamp, ppb = struct.unpack("<IIi", data[:CALIB_SIZE])
    if header != CALIB_HEADER:
        return Calibration(False, raw=bytes(data[:CALIB_SIZE]))
    return Calibration(True, ppb, stamp, bytes(data[:CALIB_SIZE]))


def pack(ppb: int, stamp: int | None = None) -> bytes:
    if not -MAX_PPB <= ppb <= MAX_PPB:
        raise ValueError(f"{ppb} ppb is not a plausible clock error (limit +-{MAX_PPB})")
    return struct.pack("<IIi", CALIB_HEADER, int(time.time() if stamp is None else stamp), ppb)


def ppm_to_ppb(ppm: float) -> int:
    return round(ppm * 1000.0)


def _dev(serial: str) -> list[str]:
    return ["-s", serial] if serial else []


def read(serial: str, runner: Runner) -> tuple[Calibration | None, str]:
    """The stored record via airspy_spiflash, or (None, why not)."""
    with tempfile.TemporaryDirectory(prefix="sdrbox-airspy-") as tmp:
        path = Path(tmp) / "calib.bin"
        argv = [
            "airspy_spiflash",
            *_dev(serial),
            "-r",
            str(path),
            "-a",
            hex(CALIB_OFFSET),
            "-l",
            str(CALIB_SIZE),
        ]
        code, text = runner(argv, 30.0)
        if code == 127:
            return None, "airspy_spiflash is not installed"
        if code != 0 or not path.exists():
            last = (text.strip().splitlines() or ["no output"])[-1]
            return None, f"airspy_spiflash exit {code}: {last}"
        try:
            data = read_regular_bytes(path, CALIB_SIZE).data
        except (OSError, ValueError) as exc:
            return None, f"cannot read calibration: {exc}"
        if len(data) != CALIB_SIZE:
            return None, "incomplete calibration record"
        return parse(data), ""


REG_RE = re.compile(r"\[ *([0-9]{1,3})\] *-> *0x([0-9a-fA-F]{2})")


def _register(serial: str, reg: int, runner: Runner) -> tuple[int, int | None]:
    """(exit code, register value or None)."""
    code, text = runner(["airspy_si5351c", *_dev(serial), "-n", str(reg), "-r"], 15.0)
    if code != 0:
        return code, None
    rows = [line.strip() for line in text.splitlines() if line.strip()]
    if rows and rows[0].startswith("Board serial number to open:"):
        echo = rows.pop(0).split(":", 1)[1].strip()
        selected = serial.lower().removeprefix("0x")
        if (
            not re.fullmatch(r"[0-9a-f]{1,16}", selected)
            or not int(selected, 16)
            or echo.lower() != "0x" + selected.zfill(16)
        ):
            return code, None
    m = REG_RE.fullmatch(rows[0]) if len(rows) == 1 else None
    return code, int(m[2], 16) if m and int(m[1]) == reg else None


@dataclass(frozen=True)
class ClockState:
    source: str  # "external" | "crystal" | "unknown"
    signal_now: bool | None  # a signal on the clock input right now
    detail: str

    def describe(self) -> str:
        return self.detail


def clock_state(serial: str, runner: Runner) -> ClockState:
    """Which clock the R2 booted on, and whether a reference is there now."""
    code, status = _register(serial, 0, runner)
    if code == 127:
        return ClockState("unknown", None, "")  # airspy_si5351c not installed
    _, plan = _register(serial, 15, runner)
    if status is None or plan is None:
        return ClockState("unknown", None, "clock source unknown (airspy_si5351c could not read)")
    now = not status & SI5351C_LOS_CLKIN
    inputs = plan & SI5351C_PLL_SRC_CLKIN
    if status & SI5351C_SYS_INIT:
        return ClockState("unknown", None, "Si5351C still initializing. Retry after USB startup.")
    if inputs not in (0, SI5351C_PLL_SRC_CLKIN):
        return ClockState("unknown", now, "Mixed PLL inputs. Cannot identify a single reference.")
    # In airspy_nos_conf.c (rc10-6), channel 7 feeds the LPC4370 from
    # PLL B on both plans. Only the external plan needs PLL A for the tuner.
    lock_bits = SI5351C_LOL_B | (SI5351C_LOL_A if inputs else 0)
    if status & lock_bits and (now or not inputs):
        return ClockState(
            "unknown",
            now,
            f"Si5351C reports PLL loss of lock (status 0x{status:02x}). Check the reference and retry.",
        )
    if inputs:
        if now:
            return ClockState(
                "external",
                True,
                "PLLs locked to the external input (frequency and GPS lock unverified)",
            )
        return ClockState(
            "external",
            False,
            "booted on the external reference, but no signal on the clock input now: "
            "check the GPSDO and cable",
        )
    if now:
        return ClockState(
            "crystal",
            True,
            "on its own crystal; a signal is on the clock input now. The R2 selects at "
            "power-up. Verify input levels before you replug USB.",
        )
    return ClockState("crystal", False, "on its own crystal (no reference on the clock input)")


# ---------------------------------------------------------------- writing


class AirspyError(RuntimeError):
    pass


class Lib:
    """The libairspy calls airspy_calibrate makes (libairspy >= 1.0.10)."""

    def __init__(self, path: str | None = None):
        name = path or ctypes.util.find_library("airspy") or "libairspy.so.0"
        try:
            self.lib = ctypes.CDLL(name)
        except OSError as exc:
            raise AirspyError(
                f"cannot load libairspy ({exc}); install the airspy package"
            ) from None
        lib = self.lib
        if not hasattr(lib, "airspy_spiflash_erase_sector"):
            raise AirspyError("this libairspy has no airspy_spiflash_erase_sector (need 1.0.10+)")
        vp = ctypes.c_void_p
        lib.airspy_open_sn.argtypes = [ctypes.POINTER(vp), ctypes.c_uint64]
        lib.airspy_open.argtypes = [ctypes.POINTER(vp)]
        lib.airspy_close.argtypes = [vp]
        lib.airspy_spiflash_erase_sector.argtypes = [vp, ctypes.c_uint16]
        lib.airspy_spiflash_write.argtypes = [vp, ctypes.c_uint32, ctypes.c_uint16, ctypes.c_char_p]
        lib.airspy_spiflash_read.argtypes = [vp, ctypes.c_uint32, ctypes.c_uint16, ctypes.c_char_p]
        for fn in ("airspy_open_sn", "airspy_open", "airspy_close"):
            getattr(lib, fn).restype = ctypes.c_int
        for fn in (
            "airspy_spiflash_erase_sector",
            "airspy_spiflash_write",
            "airspy_spiflash_read",
        ):
            getattr(lib, fn).restype = ctypes.c_int
        self.dev = ctypes.c_void_p()

    def _check(self, what: str, code: int) -> None:
        if code != 0:
            raise AirspyError(f"{what} failed ({code})")

    def open(self, serial: str) -> None:
        if serial:
            self._check(
                "airspy_open_sn", self.lib.airspy_open_sn(ctypes.byref(self.dev), int(serial, 16))
            )
        else:
            self._check("airspy_open", self.lib.airspy_open(ctypes.byref(self.dev)))

    def close(self) -> None:
        if self.dev:
            self.lib.airspy_close(self.dev)
            self.dev = ctypes.c_void_p()

    def erase_sector(self, sector: int) -> None:
        self._check("erase sector", self.lib.airspy_spiflash_erase_sector(self.dev, sector))

    def write(self, address: int, data: bytes) -> None:
        self._check("write", self.lib.airspy_spiflash_write(self.dev, address, len(data), data))

    def read(self, address: int, length: int) -> bytes:
        buf = ctypes.create_string_buffer(length)
        self._check("read", self.lib.airspy_spiflash_read(self.dev, address, length, buf))
        return buf.raw


def write(serial: str, record: bytes | None, lib: Lib | None = None) -> Calibration:
    """Erase sector 2 and write the record (None: leave it erased). Returns what reads back."""
    if record is not None and len(record) != CALIB_SIZE:
        raise ValueError("a calibration record is 12 bytes")
    lib = lib or Lib()
    lib.open(serial)
    try:
        lib.erase_sector(CALIB_SECTOR)
        if record is not None:
            lib.write(CALIB_OFFSET, record)
        back = lib.read(CALIB_OFFSET, CALIB_SIZE)
    finally:
        lib.close()
    got = parse(back)
    if record is not None and back != record:
        raise AirspyError(f"read back {back.hex()} after writing {record.hex()}")
    if record is None and got.valid:
        raise AirspyError("the record is still there after erasing sector 2")
    return got
