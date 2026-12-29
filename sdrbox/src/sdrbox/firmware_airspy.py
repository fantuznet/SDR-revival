"""Protect the Airspy One sector erased by airspy_spiflash -w.

Stock rc10-6 erases sector zero even for a much smaller image. Recovery
through the normal USB interface is possible only while the device still
enumerates and can read and program flash.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import tempfile
import time
from pathlib import Path

from . import airspy_cal
from .fileio import read_regular_bytes
from .firmware_steps import run_step

SECTOR = 64 * 1024  # airspy_m0/airspy_usb_req.c, usb_vendor_request_erase_spiflash
NOTE_LIMIT = 16 * 1024
# airspy_rom_to_ram.bin inside the archive pinned in firmware.PINS.
STOCK_TAG = "v1.0.0-rc10-6"
STOCK_DIGEST = "0348c6ac750af7ca37d50dd21f2dc79751a4653b210ad3a648157d18313fac90"


def usb_matches(serial: str, usb_serial: str) -> bool:
    reported = usb_serial.upper().removeprefix("AIRSPY SN:").removeprefix("0X")
    return (
        bool(re.fullmatch("[0-9A-F]{16}", reported))
        and reported == serial.removeprefix("0x").upper()
    )


def compatible(version: str) -> bool:
    """rc8 introduced real flash reads. rc9 introduced unified calibration."""
    return isinstance(version, str) and bool(
        re.fullmatch(r"v1\.0\.0-rc(?:9|10)(?:-[0-9]{1,2})?(?:-g[0-9a-fA-F]{7,40})?", version)
    )


def check_radio(radio) -> None:
    # A self-reported lab label can explain a refusal. It proves neither
    # the board revision nor support for the stock maintenance commands.
    if (
        radio.kind == "airspy"
        and isinstance(radio.firmware, str)
        and radio.firmware.startswith("AirSpy NOS SDR-revival lab ")
    ):
        raise ValueError(
            "Unverified SDR-revival lab label. The source preview has no USB flash commands. "
            "Backup, update and restore are unavailable. Keep any existing backup and "
            "consult Airspy about independent recovery"
        )
    if (
        radio.kind != "airspy"
        or radio.board_id != 0
        or not re.fullmatch(r"0x[0-9A-Fa-f]{16}", radio.serial)
        or not int(radio.serial, 16)
    ):
        raise ValueError("need Airspy One board ID 0 and a full nonzero serial")
    if radio.board not in ("Airspy R0/R2", "Airspy Mini"):
        raise ValueError("Airspy One model could not be identified")
    if radio.usb and not usb_matches(radio.serial, radio.usb["serial"]):
        raise ValueError("Airspy USB serial and airspy_info disagree")


def check_flash_support(radio) -> None:
    check_radio(radio)
    if not compatible(radio.firmware):
        raise ValueError(
            "Airspy flash reads and unified calibration require a recognised rc9 or rc10 build. "
            "Contact Airspy for older or unknown firmware"
        )


def check_program_clock(radio, runner) -> None:
    """Loss of CLKIN can stall both the R2 processor and USB during an erase."""
    if radio.board == "Airspy Mini":
        return
    clock = airspy_cal.clock_state(radio.serial, runner)
    if clock.source != "crystal" or clock.signal_now is not False:
        raise ValueError(
            "Airspy firmware programming requires the internal crystal and no CLKIN signal. "
            "Check airspy_si5351c and the startup clock. Never disconnect a running reference"
        )


def _check_header(data: bytes) -> None:
    # LPC4370 M4 vector table from common/lpc43xx_rom_to_ram.ld.
    # This catches truncated images and DFU programmers. It does not prove authorship.
    if len(data) < 256:
        raise ValueError("Airspy firmware is too short")
    stack, entry = struct.unpack_from("<II", data)
    if stack != 0x10091FE0 or not entry & 1 or not 64 <= entry < len(data):
        raise ValueError("invalid Airspy ROM-to-RAM image header")


def checked_image(path: Path, digest: str) -> bytes:
    data = read_regular_bytes(path, SECTOR).data
    _check_header(data)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Airspy image changed after verification")
    return data


def check_restore(note: dict, radio, image: bytes, digest: str) -> None:
    if not compatible(note.get("firmware", "")):
        raise ValueError("unknown or incompatible Airspy backup firmware")
    if len(image) != SECTOR or note.get("size") != SECTOR:
        raise ValueError("Airspy restore requires a backup of the entire first 64 KiB sector")
    if note.get("sha256") != digest:
        raise ValueError("Airspy backup digest differs from its original note")
    check_flash_support(radio)
    if note.get("serial") != radio.serial or note.get("board") != radio.board:
        raise ValueError("Airspy restore requires the original board and serial number")


def _persist(path: Path, data: bytes) -> None:
    # Never overwrite an earlier rollback file, even on a same-second restore.
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    if read_regular_bytes(path, len(data)).data != data:
        raise ValueError(f"backup verification failed for {path}")


def _save(backup: Path, sector: bytes, radio, image, calibration) -> None:
    note = {
        "kind": "airspy",
        "serial": radio.serial,
        "board": radio.board,
        "revision": radio.revision,
        "firmware": radio.firmware,
        "size": SECTOR,
        "sha256": hashlib.sha256(sector).hexdigest(),
        "taken": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "replaced_by": image.source if image else None,
        "image_sha256": image.sha256 if image else None,
        "calibration_ppb": calibration.ppb if calibration.valid else None,
        "calibration_hex": calibration.raw.hex(),
    }
    details = json.dumps(note, indent=2).encode() + b"\n"
    if len(details) > NOTE_LIMIT:
        raise ValueError("Airspy backup note too large")
    backup.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _persist(backup, sector)
    _persist(backup.with_suffix(".json"), details)
    if os.name == "posix":
        fd = os.open(backup.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _read_sector(runner, out, serial: str, path: Path) -> bytes:
    cmd = ["airspy_spiflash", "-s", serial, "-r", str(path), "-l", str(SECTOR)]
    code, _ = run_step(runner, cmd, 300.0, out)
    if code:
        raise ValueError(f"Airspy sector read failed (exit {code})")
    data = read_regular_bytes(path, SECTOR).data
    if len(data) != SECTOR:
        raise ValueError("incomplete Airspy sector read")
    _check_header(data)
    return data


def save_backup(runner, out, radio, backup: Path, before, image=None) -> None:
    """Two independent sector reads, with calibration checked on both sides."""
    check_flash_support(radio)
    if before is None or len(before.raw) != airspy_cal.CALIB_SIZE:
        raise ValueError("could not read the complete Airspy calibration record")
    with tempfile.TemporaryDirectory(prefix="sdrbox-airspy-bk-") as tmp:
        original = _read_sector(runner, out, radio.serial, Path(tmp) / "first.bin")
        if original != _read_sector(runner, out, radio.serial, Path(tmp) / "second.bin"):
            raise ValueError("Airspy backup reads disagree")
    current, _ = airspy_cal.read(radio.serial, runner)
    if current is None or current.raw != before.raw:
        raise ValueError("Airspy calibration changed or became unreadable during backup")
    _save(backup, original, radio, image, before)
    out.write(f"Verified 64 KiB backup and calibration note at {backup}\n")


def program(runner, out, radio, image, backup: Path, before) -> int:
    """Called only after confirmation. Stop on any ambiguity and never retry a write."""
    attempted = False
    try:
        data = checked_image(image.path, image.sha256)
        with tempfile.TemporaryDirectory(prefix="sdrbox-airspy-fw-") as tmp:
            root = Path(tmp)
            # Pass only the already checked bytes to the vendor tool.
            staged = root / "airspy_rom_to_ram.bin"
            staged.write_bytes(data)
            save_backup(runner, out, radio, backup, before, image)
            check_program_clock(radio, runner)
            checked_image(staged, image.sha256)
            cmd = ["airspy_spiflash", "-s", radio.serial, "-w", str(staged)]
            out.write(
                "Keep the Airspy connected until sector and correction verification finishes. "
                "If interrupted, consult Airspy before disconnecting or retrying.\n"
            )
            out.flush()
            attempted = True
            code, _ = run_step(runner, cmd, 300.0, out)
            if code:
                raise ValueError(f"airspy_spiflash exit {code}")
            actual = _read_sector(runner, out, radio.serial, root / "verify.bin")
            if actual != data.ljust(SECTOR, b"\xff"):
                raise ValueError("Airspy firmware readback differs from the expected sector")
            after, _ = airspy_cal.read(radio.serial, runner)
            if after is None or after.raw != before.raw:
                hint = f"saved --ppb {before.ppb}" if before.valid else "see the calibration note"
                raise ValueError(f"cannot verify unchanged clock correction ({hint})")
    except (OSError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        if attempted:
            out.write(
                f"Write attempted. Keep the backup and note at {backup}. "
                "Stop and contact Airspy before disconnecting or retrying. "
                "Do not use HackRF recovery.\n"
            )
        else:
            out.write("Nothing was written to the radio.\n")
        return 1
    out.write(
        "Sector and correction verified. Reconnect and check sdrbox firmware status and reception.\n"
    )
    return 0
