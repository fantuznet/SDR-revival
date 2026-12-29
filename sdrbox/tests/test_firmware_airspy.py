"""Exercise the full CLI write and restore with an in-memory Airspy, never a USB device."""

import io
import json
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from sdrbox import firmware as fw

SERIAL = "0x0123456789ABCDEF"
HEADER = struct.pack("<II", 0x10091FE0, 0x101)
ORIGINAL = (HEADER + b"Original").ljust(65520, b"\xff") + b"old sector tail!"
NEW = (HEADER + b"Short candidate").ljust(21556, b"X")
CAL = b"\xff" * 12


class Device:
    sector = ORIGINAL
    serial = SERIAL
    fault = ""
    reads = 0
    writes = 0
    calibration = CAL

    def __call__(self, argv, timeout):
        if argv[0] == "airspy_info":
            return 0, (
                "Found AirSpy board 1\nBoard ID Number: 0 (AIRSPY)\n"
                f"Firmware Version: AirSpy NOS v1.0.0-rc10-6\nSerial Number: {self.serial}\n"
            )
        if argv[0] == "airspy_si5351c":
            assert argv[1:3] == ["-s", self.serial]
            reg = int(argv[4])
            if self.fault == "missing_probe":
                return 127, ""
            external = self.fault == "external" or (self.fault == "changed_clock" and self.reads)
            signal = external or self.fault == "late_clock"
            values = {0: 0 if signal else 0x10, 15: 0x0C if external else 0}
            return 0, f"[{reg:3d}] -> 0x{values[reg]:02x}"
        if argv[0] != "airspy_spiflash":
            return 127, ""
        assert argv[1:3] == ["-s", self.serial]
        if "-w" in argv:
            self.writes += 1
            self.sector = Path(argv[-1]).read_bytes().ljust(65536, b"\xff")
            if self.fault == "write":
                return 1, "interrupted"
            if self.fault == "tail":
                self.sector = self.sector[:-1] + b"!"
            if self.fault == "calibration":
                self.calibration = b""
            return 0, ""
        dest = Path(argv[argv.index("-r") + 1])
        if "-a" in argv:
            assert argv[-4:] == ["-a", "0x20000", "-l", "12"]
            dest.write_bytes(self.calibration)
            return 0, ""
        self.reads += 1
        assert argv[-2:] == ["-l", "65536"]
        data = self.sector
        if self.fault == "disagree" and self.reads == 2:
            data = b"!" + data[1:]
        if self.fault == "readback" and self.reads == 3:
            return 1, "lost USB"
        dest.write_bytes(data)
        return 0, ""


@pytest.fixture
def stock_device(tmp_path):
    file = tmp_path / "image.bin"
    file.write_bytes(NEW)
    return Device(), SimpleNamespace(
        target="airspy",
        member=None,
        file=str(file),
        sha256=fw.sha256(NEW),
        no_backup=False,
        dry_run=False,
        confirm="CDEF",
        backup_dir=str(tmp_path / "saved"),
        serial=None,
        tag=None,
        replace_mayhem=False,
        board=None,
        portapack=None,
        any_radio=False,
    )


@pytest.fixture
def setup(stock_device, monkeypatch):
    monkeypatch.setattr(fw.firmware_airspy, "STOCK_DIGEST", fw.sha256(NEW))
    return stock_device


def invoke(cmd, dev, args):
    out = io.StringIO()
    rc = cmd(args, out, dev, sysfs=Path(args.backup_dir) / "absent")
    return rc, out.getvalue()


def test_local_checksum_cannot_authorize_nonstock_payload(stock_device):
    dev, args = stock_device
    args.dry_run = True
    assert args.sha256 == fw.sha256(NEW) != fw.firmware_airspy.STOCK_DIGEST
    code, text = invoke(fw.cmd_flash, dev, args)
    assert code == 1 and "reviewed rc10-6 stock payload" in text
    assert "--sha256 cannot authorize a lab image" in text
    assert dev.reads == dev.writes == 0


def test_lab_label_blocks_maintenance_even_with_correct_stock_backup(stock_device, monkeypatch):
    monkeypatch.setattr(fw.airspy_cal, "write", lambda *_: pytest.fail("calibration write"))
    dev, args = stock_device
    assert invoke(fw.cmd_backup_airspy, dev, args)[0] == 0
    (backup,) = Path(args.backup_dir).glob("*.bin")
    assert backup.read_bytes() == ORIGINAL
    label = "AirSpy NOS SDR-revival lab 0.1.0-alpha.2"

    def lab(argv, timeout):
        assert argv[0] not in ("airspy_spiflash", "airspy_si5351c")
        code, text = dev(argv, timeout)
        return code, text.replace("AirSpy NOS v1.0.0-rc10-6", label)

    args.json = args.offline = args.dry_run = True
    code, text = invoke(fw.cmd_status, lab, args)
    (row,) = json.loads(text)["radios"]
    assert code == 0 and row["action"] == "report only"
    assert row["firmware"] == label and row["board"] == "Airspy One (unverified model)"
    assert any("no USB flash commands" in note for note in row["notes"])
    args.backup = str(backup)
    for cmd in (fw.cmd_flash, fw.cmd_backup_airspy, fw.cmd_restore, fw.cmd_calibrate):
        if cmd == fw.cmd_restore:
            args.sha256 = None  # Use the original full-sector backup note.
        code, text = invoke(cmd, lab, args)
        assert code == 1 and "Unverified SDR-revival lab label" in text
        assert "independent recovery" in text and " -w " not in text
    assert dev.reads == 2 and dev.writes == 0


@pytest.mark.parametrize("fault", ["external", "late_clock", "missing_probe", "changed_clock"])
def test_unsafe_program_clock_blocks_before_erase(setup, fault):
    dev, args = setup
    dev.fault = fault
    code, text = invoke(fw.cmd_flash, dev, args)
    assert code == 1 and "internal crystal" in text
    assert dev.writes == 0 and dev.sector == ORIGINAL
    assert dev.reads == (2 if fault == "changed_clock" else 0)


def test_external_clock_allows_read_only_backup_but_blocks_restore(setup):
    dev, args = setup
    dev.fault = "external"
    assert invoke(fw.cmd_backup_airspy, dev, args)[0] == 0
    (path,) = Path(args.backup_dir).glob("*.bin")
    args.backup, args.sha256 = str(path), None
    code, text = invoke(fw.cmd_restore, dev, args)
    assert code == 1 and "internal crystal" in text
    assert dev.writes == 0 and path.read_bytes() == ORIGINAL


def test_mini_programming_needs_no_clock_chip(setup):
    dev, args = setup

    def mini(argv, timeout):
        assert argv[0] != "airspy_si5351c"
        code, text = dev(argv, timeout)
        return code, text.replace("AirSpy NOS", "AirSpy MINI")

    code, text = invoke(fw.cmd_flash, mini, args)
    assert code == 0, text
    assert dev.writes == 1


def test_shorter_image_backup_and_complete_same_radio_restore(setup):
    dev, args = setup
    assert invoke(fw.cmd_flash, dev, args)[0] == 0
    (path,) = Path(args.backup_dir).glob("*.bin")
    assert path.read_bytes() == ORIGINAL and dev.sector == NEW.ljust(65536, b"\xff")
    note = json.loads(path.with_suffix(".json").read_bytes())
    assert note["size"] == 65536 and note["sha256"] == fw.sha256(ORIGINAL)
    assert note["calibration_hex"] == CAL.hex() and note["image_sha256"] == fw.sha256(NEW)
    args.backup, args.sha256 = str(path), None
    assert invoke(fw.cmd_restore, dev, args)[0] == 0
    assert dev.sector == ORIGINAL and dev.calibration == CAL
    assert dev.writes == 2 and dev.reads == 6
    assert path.read_bytes() == ORIGINAL and len(list(path.parent.glob("*.bin"))) == 2


@pytest.mark.parametrize(
    "fault",
    [
        "short",
        "long",
        "blank",
        "zero",
        "disagree",
        "no_cal",
        "no_backup",
        "disk",
        "bad_serial",
        "oversize",
        "uniform",
    ],
)
def test_incomplete_evidence_never_reaches_write(setup, fault):
    dev, args = setup
    dev.fault = fault
    if fault == "short":
        dev.sector = ORIGINAL[:-1]
    if fault == "long":
        dev.sector = ORIGINAL + b"!"
    if fault in ("blank", "zero"):
        dev.sector = (b"\xff" if fault == "blank" else b"\0") * 65536
    if fault == "no_cal":
        dev.calibration = CAL[:-1]
    if fault == "no_backup":
        args.no_backup = True
    if fault == "disk":
        Path(args.backup_dir).write_bytes(b"directory unavailable")
    if fault == "bad_serial":
        dev.serial = "0xCDEF"
    if fault in ("oversize", "uniform"):
        data = NEW * 4 if fault == "oversize" else b"\xff" * 1024
        Path(args.file).write_bytes(data)
        args.sha256 = fw.sha256(data)
    assert invoke(fw.cmd_flash, dev, args)[0] == 1
    assert dev.writes == 0


@pytest.mark.parametrize("fault", ["write", "tail", "readback", "calibration"])
def test_failed_verification_retains_backup_and_never_retries(setup, fault):
    dev, args = setup
    dev.fault = fault
    code, text = invoke(fw.cmd_flash, dev, args)
    assert code == 1 and "Write attempted" in text and "Sector and correction verified" not in text
    assert dev.writes == 1
    (path,) = Path(args.backup_dir).glob("*.bin")
    assert path.read_bytes() == ORIGINAL and path.with_suffix(".json").exists()


@pytest.mark.parametrize("change", ["serial", "digest", "truncated", "note", "board"])
def test_restore_requires_full_backup_and_matching_note(setup, change):
    dev, args = setup
    assert invoke(fw.cmd_flash, dev, args)[0] == 0
    (path,) = Path(args.backup_dir).glob("*.bin")
    meta = path.with_suffix(".json")
    note = json.loads(meta.read_bytes())
    if change == "serial":
        note["serial"] = "0x111111111111CDEF"
    if change == "board":
        note["board"] = "Airspy Mini"
    if change == "digest":
        path.write_bytes(b"!" + ORIGINAL[1:])
    if change == "truncated":
        path.write_bytes(ORIGINAL[:21556])
        note.update(sha256=fw.sha256(path.read_bytes()), size=21556)
    meta.write_text(json.dumps(note) if change != "note" else "null")
    args.backup, args.kind, args.sha256, args.any_radio = (
        str(path),
        "airspy",
        fw.sha256(path.read_bytes()),
        True,
    )
    assert invoke(fw.cmd_restore, dev, args)[0] == 1 and dev.writes == 1


def test_mutated_image_after_confirmation_refused(setup):
    dev, args = setup
    args.confirm = None

    def swap(_):
        Path(args.file).write_bytes(b"different bytes")
        return "CDEF"

    assert fw.cmd_flash(args, io.StringIO(), dev, ask=swap, sysfs=Path(args.backup_dir)) == 1
    assert dev.writes == 0


@pytest.mark.parametrize(
    "fault",
    ["zero", "partial", "unknown_board", "no_board", "wrong_usb", "duplicate_usb", "failed_info"],
)
def test_unverified_id_never_reaches_probe_even_during_dry_run(setup, fault, tmp_path):
    dev, args = setup
    args.dry_run = True
    if fault == "zero":
        dev.serial = "0x0000000000000000"
    if fault == "partial":
        dev.serial = "0xCDEF"
    if fault in ("wrong_usb", "duplicate_usb"):
        serials = [SERIAL[2:]] * 2 if fault == "duplicate_usb" else ["8123456789ABCDEF"]
        for i, serial in enumerate(serials):
            folder = tmp_path / f"1-{i}"
            folder.mkdir()
            (folder / "serial").write_text("AIRSPY SN:" + serial)
            (folder / "idVendor").write_text("1d50")
            (folder / "idProduct").write_text("60a1")

    def run(argv, timeout):
        assert argv[0] != "airspy_spiflash"
        code, text = dev(argv, timeout)
        if argv[0] == "airspy_info":
            if fault == "no_board":
                text = text.replace("Board ID Number", "Unknown")
            if fault == "unknown_board":
                text = text.replace("0 (AIRSPY)", "1 (other)")
            if fault == "failed_info":
                code = 1
        return code, text

    assert fw.cmd_flash(args, io.StringIO(), run, sysfs=tmp_path) == 1


@pytest.mark.parametrize(
    "fault", ["oversize_cal", "missing_cal", "bad_header", "untrusted", "member"]
)
def test_dry_run_validates_before_offering_a_write(setup, fault, monkeypatch):
    dev, args = setup
    args.dry_run = True
    if fault == "oversize_cal":
        dev.calibration = CAL + b"!"
    if fault == "missing_cal":
        dev.calibration = b""
    if fault == "bad_header":
        Path(args.file).write_bytes(b"bad image" * 90)
        args.sha256 = fw.sha256(Path(args.file).read_bytes())
        monkeypatch.setattr(fw.firmware_airspy, "STOCK_DIGEST", args.sha256)
    if fault == "untrusted":
        monkeypatch.setattr(fw.firmware_airspy, "STOCK_DIGEST", "0" * 64)
    if fault == "member":
        args.member = "dfu-programmer"
    code, text = invoke(fw.cmd_flash, dev, args)
    assert code == 1 and " -w " not in text
    assert dev.writes == dev.reads == 0


def test_dry_run_mentions_limits_without_printing_an_unprotected_write(setup):
    dev, args = setup
    args.dry_run = True
    code, text = invoke(fw.cmd_flash, dev, args)
    assert code == 0 and "entire first sector twice" in text and "cannot guarantee" in text
    assert " -w " not in text and dev.writes == dev.reads == 0


@pytest.mark.parametrize("devices,exit_code", [(2, 0), (1, 1)])
def test_ambiguous_or_incomplete_dfu_scan_cannot_start_recovery(devices, exit_code, monkeypatch):
    def run(argv, timeout):
        assert argv[0] != "dfu-util"
        if argv[0] == "lsusb":
            return exit_code, "ID 1fc9:000c LPC\n" * devices
        return 127, ""

    monkeypatch.setattr(fw, "usb_devices", lambda *a: [])
    args = SimpleNamespace(run=True, confirm="DFU")
    out = io.StringIO()
    assert fw.cmd_recover(args, out, run, lambda _: pytest.fail("no download")) == 1
    assert "Airspy" in out.getvalue()


def test_independent_backup_never_programs_and_is_restorable(setup):
    dev, args = setup
    assert invoke(fw.cmd_backup_airspy, dev, args)[0] == 0
    assert dev.reads == 2 and dev.writes == 0 and dev.sector == ORIGINAL
    (path,) = Path(args.backup_dir).glob("*.bin")
    note = json.loads(path.with_suffix(".json").read_bytes())
    assert note["replaced_by"] is None and note["image_sha256"] is None
    assert path.read_bytes() == ORIGINAL
    args.backup, args.sha256, args.dry_run = str(path), None, True
    assert invoke(fw.cmd_restore, dev, args)[0] == 0
    assert dev.writes == 0


def test_damaged_current_sector_needs_independent_recovery(setup):
    dev, args = setup
    assert invoke(fw.cmd_backup_airspy, dev, args)[0] == 0
    (path,) = Path(args.backup_dir).glob("*.bin")
    dev.sector = b"\xff" * 65536
    args.backup, args.sha256 = str(path), None
    code, text = invoke(fw.cmd_restore, dev, args)
    assert code == 1 and "image header" in text and dev.writes == 0
    assert path.read_bytes() == ORIGINAL


def test_prewrite_calibration_change_stops_operation(setup):
    dev, args = setup

    def run(argv, timeout):
        if "-a" in argv and dev.reads:
            dev.calibration = b"X" * 12
        return dev(argv, timeout)

    assert invoke(fw.cmd_flash, run, args)[0] == 1
    assert dev.writes == 0 and not Path(args.backup_dir).exists()


@pytest.mark.parametrize(
    "version",
    ["v1.0.0-rc7-0-gc2b2bbe", "v1.0.0-rc8-0-g26ff9cf", "v1.0.0-rc10-dirty", "development"],
)
def test_unverified_flash_protocol_is_inventory_only(setup, version):
    dev, args = setup

    def run(argv, timeout):
        assert argv[0] != "airspy_spiflash"
        code, text = dev(argv, timeout)
        return code, text.replace("v1.0.0-rc10-6", version)

    args.dry_run = True
    for cmd in (fw.cmd_backup_airspy, fw.cmd_flash, fw.cmd_calibrate):
        assert invoke(cmd, run, args)[0] == 1
    args.json, args.offline = True, True
    code, text = invoke(fw.cmd_status, run, args)
    assert code == 0 and json.loads(text)["radios"][0]["action"] == "report only"
    assert dev.reads == dev.writes == 0


@pytest.mark.parametrize(
    "version", ["v1.0.0-rc9-0-ga56adfd", "v1.0.0-rc10-0-g946184a", "v1.0.0-rc10-6-g4008185"]
)
def test_recognised_flash_protocol_is_eligible_for_read_only_backup(setup, version):
    dev, args = setup

    def run(argv, timeout):
        code, text = dev(argv, timeout)
        return code, text.replace("v1.0.0-rc10-6", version)

    assert invoke(fw.cmd_backup_airspy, run, args)[0] == 0
    assert dev.reads == 2 and dev.writes == 0


@pytest.mark.parametrize(
    "fault", ["duplicate", "conflicting", "malformed", "empty", "unknown", "mini"]
)
def test_no_airspy_clock_claim_for_ambiguous_or_incompatible_models(setup, fault):
    dev, args = setup
    args.json, args.offline = True, True

    def run(argv, timeout):
        assert argv[0] != "airspy_si5351c"
        code, text = dev(argv, timeout)
        if argv[0] == "airspy_info":
            if fault == "duplicate":
                text *= 2
            if fault == "conflicting":
                text += "Serial Number: 0x9999999999999999\n"
            if fault == "empty":
                text = text.replace("AirSpy NOS v1.0.0-rc10-6", "")
            if fault == "unknown":
                text = text.replace("NOS", "OTHER")
            if fault == "malformed":
                text = text.replace("Board ID Number: 0", "Board ID Number: 0oops")
            if fault == "mini":
                text = text.replace("NOS", "MINI")
        return code, text

    rc, text = invoke(fw.cmd_status, run, args)
    assert rc == 0
    rows = json.loads(text)["radios"]
    assert rows and all(r["clock_state"] != "external" for r in rows)
    if fault != "mini":
        assert all(r["action"] == "report only" for r in rows)
        assert invoke(fw.cmd_backup_airspy, run, args)[0] == 1
    else:
        assert rows[0]["board"] == "Airspy Mini"
