"""Airspy stored clock correction, clock source, and `sdrbox firmware calibrate`."""

import io
import json
import struct
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from sdrbox import airspy_cal as ac
from sdrbox import calibration
from sdrbox import firmware as fw

AIRSPY = """airspy_lib_version: 1.0.10

Found AirSpy board 1
Board ID Number: 0 (AIRSPY)
Firmware Version: AirSpy NOS v1.0.0-rc10-6-g4008185 2020-05-08
Part ID Number: 0x6906002B 0x00000030
Serial Number: 0x644064DC2354AACD
"""
MINI = AIRSPY.replace("AirSpy NOS", "AirSpy MINI")
SERIAL = "0x644064DC2354AACD"


def record(ppb: int, stamp: int = 1_700_000_000) -> bytes:
    return struct.pack("<IIi", ac.CALIB_HEADER, stamp, ppb)


class Radio:
    """A fake Airspy: flash sector 2 and Si5351C registers behind the vendor tools."""

    def __init__(self, cal: bytes = b"\xff" * 12, reg0: int = 0x10, reg15: int = 0x00):
        self.cal = cal
        self.regs = {0: reg0, 15: reg15}
        self.calls: list[list[str]] = []
        self.info = AIRSPY
        self.sector = struct.pack("<II", 0x10091FE0, 0x101).ljust(65536, b"\xff")

    def __call__(self, argv, timeout):
        argv = list(argv)
        self.calls.append(argv)
        tool = argv[0]
        if tool == "airspy_info":
            return 0, self.info
        if tool == "airspy_spiflash" and "-a" in argv:
            path = Path(argv[argv.index("-r") + 1])
            assert argv[argv.index("-a") + 1] == "0x20000"
            path.write_bytes(self.cal[: int(argv[argv.index("-l") + 1])])
            return 0, "Reading 12 bytes from 0x020000."
        if tool == "airspy_spiflash":
            if "-r" in argv:
                Path(argv[argv.index("-r") + 1]).write_bytes(self.sector)
            if "-w" in argv:
                self.sector = Path(argv[-1]).read_bytes().ljust(65536, b"\xff")
            return 0, "ok"
        if tool == "airspy_si5351c":
            reg = int(argv[argv.index("-n") + 1])
            return 0, f"[{reg:3d}] -> 0x{self.regs[reg]:02x}\n"
        return 127, f"({tool} is not installed)"

    def writer(self, serial, rec):
        """Stands in for airspy_cal.write (libairspy)."""
        self.written = (serial, rec)
        self.cal = rec if rec is not None else b"\xff" * 12
        return ac.parse(self.cal)


# ---------------------------------------------------------------- the record


def test_parse_and_pack_round_trip():
    data = ac.pack(-1234, stamp=1_700_000_000)
    assert len(data) == 12
    cal = ac.parse(data)
    assert cal.valid and cal.ppb == -1234 and cal.timestamp == 1_700_000_000
    assert cal.ppm == pytest.approx(-1.234)
    assert "-1.234 ppm" in cal.describe()


def test_erased_sector_is_none_stored():
    cal = ac.parse(b"\xff" * 12)
    assert not cal.valid and cal.describe() == "none stored"
    assert not ac.parse(b"\x01\x02").valid


def test_pack_refuses_implausible_values():
    with pytest.raises(ValueError):
        ac.pack(250_000)
    assert ac.ppm_to_ppb(1.2345) == 1234 or ac.ppm_to_ppb(1.2345) == 1235
    assert ac.ppm_to_ppb(-0.5) == -500


def test_read_uses_spiflash_at_0x20000():
    radio = Radio(record(800))
    cal, why = ac.read(SERIAL, radio)
    assert why == "" and cal.ppb == 800
    argv = radio.calls[-1]
    assert argv[:3] == ["airspy_spiflash", "-s", SERIAL]
    assert argv[-4:] == ["-a", "0x20000", "-l", "12"]


def test_read_reports_missing_tool_and_failures():
    cal, why = ac.read("", lambda argv, t: (127, "missing"))
    assert cal is None and "not installed" in why
    cal, why = ac.read("", lambda argv, t: (1, "airspy_open() failed: busy"))
    assert cal is None and "busy" in why


# ---------------------------------------------------------------- clock source


@pytest.mark.parametrize(
    ("reg0", "reg15", "source", "words"),
    [
        (0x00, 0x0C, "external", "locked to the external"),
        (0x10, 0x0C, "external", "no signal on the clock input now"),
        (0x00, 0x00, "crystal", "replug"),
        (0x10, 0x00, "crystal", "no reference"),
        (0x31, 0x00, "crystal", "no reference"),  # internal plan leaves PLL A unused
    ],
)
def test_clock_state(reg0, reg15, source, words):
    state = ac.clock_state(SERIAL, Radio(reg0=reg0, reg15=reg15))
    assert state.source == source
    assert words in state.describe()


def test_clock_state_without_tool_or_answer():
    assert ac.clock_state("", lambda a, t: (127, "")).describe() == ""
    state = ac.clock_state("", lambda a, t: (0, "garbage"))
    assert state.source == "unknown" and "unknown" in state.describe()


# ---------------------------------------------------------------- writing via libairspy


class FakeLib:
    def __init__(self, flash: bytes = b"\xff" * 12, stuck: bool = False):
        self.flash = bytearray(flash)
        self.log: list[str] = []
        self.stuck = stuck

    def open(self, serial):
        self.log.append(f"open {serial}")

    def close(self):
        self.log.append("close")

    def erase_sector(self, sector):
        self.log.append(f"erase {sector}")
        if not self.stuck:
            self.flash[:] = b"\xff" * 12

    def write(self, address, data):
        self.log.append(f"write {address:#x} {len(data)}")
        if not self.stuck:
            self.flash[:] = data

    def read(self, address, length):
        return bytes(self.flash[:length])


def test_write_erases_sector_2_only_and_verifies():
    lib = FakeLib(record(100))
    got = ac.write(SERIAL, record(-2500), lib)
    assert got.ppb == -2500
    assert lib.log == [f"open {SERIAL}", "erase 2", "write 0x20000 12", "close"]


def test_write_clear_and_failed_verify():
    lib = FakeLib(record(100))
    assert not ac.write(SERIAL, None, lib).valid
    assert "write" not in " ".join(lib.log)
    with pytest.raises(ac.AirspyError):
        ac.write(SERIAL, record(5), FakeLib(record(100), stuck=True))
    with pytest.raises(ac.AirspyError):
        ac.write(SERIAL, None, FakeLib(record(100), stuck=True))
    with pytest.raises(ValueError):
        ac.write(SERIAL, b"short", FakeLib())


def test_lib_missing_is_a_clear_error():
    with pytest.raises(ac.AirspyError, match="libairspy"):
        ac.Lib("/nonexistent/libairspy.so.0")


# ---------------------------------------------------------------- sdrbox firmware calibrate


def args(tmp_path, **kw):
    base = dict(
        target="airspy",
        ppm=None,
        ppb=None,
        from_log=None,
        clear=False,
        log=str(tmp_path / "log.jsonl"),
        serial=None,
        confirm=None,
        dry_run=False,
        backup_dir=str(tmp_path / "backups"),
    )
    base.update(kw)
    return SimpleNamespace(**base)


def calibrate(tmp_path, radio, **kw):
    out = io.StringIO()
    code = fw.cmd_calibrate(
        args(tmp_path, **kw),
        out,
        radio,
        writer=radio.writer,
        sysfs=tmp_path / "nosys",
        proc=tmp_path / "noproc",
    )
    return code, out.getvalue()


def test_calibrate_shows_stored_value_and_clock(tmp_path):
    code, text = calibrate(tmp_path, Radio(record(1500), reg0=0x00, reg15=0x0C))
    assert code == 0
    assert "+1.500 ppm" in text
    assert "PLLs locked to the external input" in text


def test_calibrate_writes_after_confirm_and_saves_old_value(tmp_path):
    radio = Radio(record(1500))
    code, text = calibrate(tmp_path, radio, ppm=-2.25, confirm="AACD")
    assert code == 0, text
    assert radio.written[0] == SERIAL
    assert ac.parse(radio.written[1]).ppb == -2250
    assert "-2.250 ppm" in text and "--ppb 1500" in text
    saved = list((tmp_path / "backups").glob("airspy-*-correction-*.json"))
    assert len(saved) == 1
    note = json.loads(saved[0].read_text())
    assert note["ppb"] == 1500 and note["serial"] == SERIAL


def test_calibrate_needs_the_serial(tmp_path):
    radio = Radio()
    code, text = calibrate(tmp_path, radio, ppb=300, confirm="0000")
    assert code == 3 and not hasattr(radio, "written")
    assert "Not confirmed" in text


def test_calibrate_dry_run_and_external_clock_note(tmp_path):
    radio = Radio(reg0=0x00, reg15=0x0C)
    code, text = calibrate(tmp_path, radio, ppb=300, dry_run=True)
    assert code == 0 and not hasattr(radio, "written")
    assert "ignores the stored correction" in text
    assert "erase flash sector 2" in text


def test_calibrate_clear(tmp_path):
    radio = Radio(record(-700))
    code, text = calibrate(tmp_path, radio, clear=True, confirm="AACD")
    assert code == 0 and radio.written[1] is None
    assert "none stored" in text


def logged_measurement(**changes):
    now = time.time()
    return {
        "kind": "ppm",
        "device": "airspy",
        "driver": "airspy",
        "method": "dab",
        "simulated": False,
        "time": now - 1,
        "ppm": -0.4,
        "expected_clock": "internal",
        "clock_state": "crystal",
        "clock_checked": now - 10,
        "airspy_id": calibration.airspy_id(SERIAL),
        **changes,
    }


@pytest.mark.parametrize("state", ["crystal", "present"])
def test_calibrate_from_log_adds_to_stored_value(tmp_path, state):
    radio = Radio(record(1000, stamp=1_000))
    log = tmp_path / "log.jsonl"
    rows = [
        {"kind": "ppm", "device": "airspy", "time": 2_000, "ppm": 0.9},
        logged_measurement(clock_state=state),
        {"kind": "ppm", "device": "rtl", "time": time.time(), "ppm": 30.0},
    ]
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    code, text = calibrate(tmp_path, radio, from_log="airspy", confirm="AACD")
    assert code == 0, text
    assert ac.parse(radio.written[1]).ppb == 600
    assert "stored +1000 ppb + measured -400 ppb" in text


@pytest.mark.parametrize(
    "change",
    [
        {"simulated": True},
        {"simulated": None},
        {"driver": "rtlsdr"},
        {"driver": None},
        {"method": "gps"},
        {"kind": "ppm_miss"},
        {"airspy_id": None},
        {"airspy_id": calibration.airspy_id(SERIAL[-8:])},
        {"expected_clock": "external"},
        {"expected_clock": None},
        {"clock_state": None},
        {"clock_state": "lost"},
        {"clock_state": "external"},
        {"clock_checked": None},
        {"clock_checked": time.time() + 3600},
        {"clock_checked": time.time() - 3600},
        {"time": time.time() - 90000, "clock_checked": time.time() - 90010},
        {"time": 1e30},
        {"time": None},
        {"ppm": None},
        {"ppm": float("nan")},
        {"ppm": float("inf")},
        {"ppm": True},
    ],
)
def test_calibrate_from_log_does_not_skip_an_unsafe_latest_reading(tmp_path, change):
    radio = Radio(record(1000, stamp=1))
    old = logged_measurement(time=time.time() - 60, clock_checked=time.time() - 70)
    latest = logged_measurement(**change)
    (tmp_path / "log.jsonl").write_text(json.dumps(old) + "\n" + json.dumps(latest) + "\n")
    code, text = calibrate(tmp_path, radio, from_log="airspy", confirm="AACD")
    assert code == 1, text
    assert not hasattr(radio, "written")


def test_calibrate_from_log_refuses_stale_or_missing(tmp_path):
    radio = Radio(record(1000, stamp=int(time.time())))
    log = tmp_path / "log.jsonl"
    code, text = calibrate(tmp_path, radio, from_log="airspy")
    assert code == 1 and "sdrbox calibrate ppm airspy" in text
    log.write_text(json.dumps(logged_measurement()) + "\n")
    code, text = calibrate(tmp_path, radio, from_log="airspy")
    assert code == 1 and "older than the stored correction" in text
    code, text = calibrate(tmp_path, radio, from_log="nope")
    assert code == 1 and "sdrbox calibrate ppm nope" in text


@pytest.mark.parametrize("status,plan", [(0, 12), (16, 12), (0, 4), (0x40, 0), (0x80, 0)])
def test_from_log_requires_current_crystal(tmp_path, status, plan):
    radio = Radio(reg0=status, reg15=plan)
    (tmp_path / "log.jsonl").write_text(json.dumps(logged_measurement()) + "\n")
    code, text = calibrate(tmp_path, radio, from_log="airspy", confirm="AACD")
    assert code == 1 and "crystal" in text and not hasattr(radio, "written")
    assert not (tmp_path / "backups").exists()


@pytest.mark.parametrize("during_confirmation", [False, True])
def test_from_log_refuses_a_replugged_receiver(tmp_path, monkeypatch, during_confirmation):
    dev = tmp_path / "nosys" / "1-1"
    (dev / "power").mkdir(parents=True)
    (dev / "idVendor").write_text("1d50")
    (dev / "idProduct").write_text("60a1")
    (dev / "serial").write_text("AIRSPY SN:" + SERIAL[2:])
    age = dev / "power" / "connected_duration"
    age.write_text("60000" if during_confirmation else "5000")
    if during_confirmation:
        monkeypatch.setattr(fw, "confirm", lambda *args: bool(age.write_text("5000")))
    (tmp_path / "log.jsonl").write_text(json.dumps(logged_measurement()) + "\n")
    radio = Radio()
    code, text = calibrate(tmp_path, radio, from_log="airspy", confirm="AACD")
    assert code == 1 and "replugged" in text and not hasattr(radio, "written")


def test_from_log_mini_needs_identity_but_has_no_clock_input(tmp_path):
    radio = Radio()
    radio.info = MINI
    row = logged_measurement()
    del row["clock_checked"], row["clock_state"]
    (tmp_path / "log.jsonl").write_text(json.dumps(row) + "\n")
    code, text = calibrate(tmp_path, radio, from_log="airspy", confirm="AACD")
    assert code == 0, text
    assert ac.parse(radio.written[1]).ppb == -400
    assert not any(c[0] == "airspy_si5351c" for c in radio.calls)


@pytest.mark.parametrize("change", ["clock", "correction", "log"])
def test_from_log_rechecks_after_confirmation(tmp_path, monkeypatch, change):
    radio = Radio()
    (tmp_path / "log.jsonl").write_text(json.dumps(logged_measurement()) + "\n")

    def confirm(*args):
        if change == "clock":
            radio.regs = {0: 0, 15: 12}
        elif change == "log":
            (tmp_path / "log.jsonl").write_text(json.dumps(logged_measurement(ppm=0.1)) + "\n")
        else:
            radio.cal = record(700)
        return True

    monkeypatch.setattr(fw, "confirm", confirm)
    code, text = calibrate(tmp_path, radio, from_log="airspy")
    assert code == 1 and "Nothing written" in text and not hasattr(radio, "written")


@pytest.mark.parametrize("limit", ["MAX_LOG_ROW_BYTES", "MAX_LOG_BYTES"])
def test_from_log_size_limits_block_a_write(tmp_path, monkeypatch, limit):
    radio = Radio()
    monkeypatch.setattr(calibration, limit, 128)
    (tmp_path / "log.jsonl").write_text(json.dumps(logged_measurement()) + "\n")
    code, _ = calibrate(tmp_path, radio, from_log="airspy", confirm="AACD")
    assert code == 1 and not hasattr(radio, "written")


@pytest.mark.parametrize("status", [127, 1])
def test_from_log_missing_or_failed_clock_tool_is_not_internal(tmp_path, status):
    class Unreadable(Radio):
        def __call__(self, argv, timeout):
            if argv[0] == "airspy_si5351c":
                return status, ""
            return super().__call__(argv, timeout)

    radio = Unreadable()
    (tmp_path / "log.jsonl").write_text(json.dumps(logged_measurement()) + "\n")
    code, text = calibrate(tmp_path, radio, from_log="airspy", confirm="AACD")
    assert code == 1 and "crystal" in text and not hasattr(radio, "written")
    assert calibrate(tmp_path, radio, ppb=35, confirm="AACD")[0] == 0
    assert ac.parse(radio.cal).ppb == 35


@pytest.mark.parametrize("tail", ["{", '{"device":"airspy","device":"other"}', "legacy"])
def test_from_log_never_skips_an_unreadable_or_legacy_tail(tmp_path, tail):
    radio = Radio()
    if tail == "legacy":
        tail = json.dumps({"kind": "ppm", "device": "airspy", "time": time.time(), "ppm": 1})
    (tmp_path / "log.jsonl").write_text(json.dumps(logged_measurement()) + "\n" + tail)
    code, _ = calibrate(tmp_path, radio, from_log="airspy", confirm="AACD")
    assert code == 1 and not hasattr(radio, "written")


def test_calibration_backup_never_overwrites_an_earlier_copy(tmp_path, monkeypatch):
    radio = Radio(record(1500))
    monkeypatch.setattr(fw.uuid, "uuid4", lambda: SimpleNamespace(hex="123456789abc"))
    monkeypatch.setattr(fw.time, "strftime", lambda *args: "fixed")
    assert calibrate(tmp_path, radio, ppb=1, confirm="AACD")[0] == 0
    (backup,) = (tmp_path / "backups").glob("*.json")
    original = backup.read_bytes()
    code, text = calibrate(tmp_path, radio, ppb=2, confirm="AACD")
    assert code == 1 and "Nothing written" in text and backup.read_bytes() == original
    assert ac.parse(radio.cal).ppb == 1


def test_correction_backup_must_be_synced_before_write(tmp_path, monkeypatch):
    def fail(fd):
        raise OSError("cannot sync backup")

    monkeypatch.setattr(fw.os, "fsync", fail)
    radio = Radio()
    code, text = calibrate(tmp_path, radio, clear=True, confirm="AACD")
    assert code == 1 and "cannot sync backup" in text and not hasattr(radio, "written")


def test_calibrate_refuses_implausible_and_unreadable(tmp_path):
    code, text = calibrate(tmp_path, Radio(), ppm=500)
    assert code == 1 and "plausible" in text

    def broken(argv, timeout):
        if argv[0] == "airspy_info":
            return 0, AIRSPY
        return 1, "airspy_open() failed"

    broken.writer = None
    code, text = calibrate(tmp_path, broken)
    assert code == 1 and "cannot read the stored correction" in text


def test_calibrate_mini_has_no_clock_input(tmp_path):
    radio = Radio(record(10))
    radio.info = MINI
    code, text = calibrate(tmp_path, radio)
    assert code == 0 and "Mini has no clock input" in text
    assert not any(c[0] == "airspy_si5351c" for c in radio.calls)


# ---------------------------------------------------------------- status and flash


def status_args(tmp_path, config=None):
    return SimpleNamespace(offline=True, json=False, config=config)


def test_status_shows_clock_and_correction(tmp_path):
    radio = Radio(record(-300), reg0=0x00, reg15=0x00)
    out = io.StringIO()
    fw.cmd_status(status_args(tmp_path), out, radio, sysfs=tmp_path / "x", proc=tmp_path / "y")
    text = out.getvalue()
    assert "clock: on its own crystal; a signal is on the clock input now" in text
    assert "stored correction: -0.300 ppm" in text


def test_status_warns_when_stations_file_disagrees(tmp_path):
    stations = tmp_path / "stations.yaml"
    stations.write_text(
        "devices:\n"
        "  r2:\n"
        "    match: {driver: airspy, serial: 644064dc2354aacd}\n"
        "    clock: external\n"
        "stations: {}\n"
    )
    out = io.StringIO()
    fw.cmd_status(
        status_args(tmp_path, str(stations)),
        out,
        Radio(),
        sysfs=tmp_path / "x",
        proc=tmp_path / "y",
    )
    assert "devices: r2 is set to `clock: external`" in out.getvalue()


def test_status_warns_about_double_correction(tmp_path):
    stations = tmp_path / "stations.yaml"
    stations.write_text(
        "devices:\n  r2:\n    match: {driver: airspy}\n    ppm: 1.5\nstations: {}\n"
    )
    notes = fw.clock_config_notes(
        [fw.Radio(kind="airspy", serial=SERIAL, clock="x", calibration="+1.500 ppm")],
        str(stations),
    )
    assert any("corrected twice" in n for n in notes)
    assert fw.clock_config_notes([], str(tmp_path / "missing.yaml")) == []
    (tmp_path / "bad.yaml").write_text("devices: [")
    assert fw.clock_config_notes([], str(tmp_path / "bad.yaml")) == []


def test_status_hackrf_clkin():
    def run(argv, timeout):
        if argv[0] == "hackrf_clock":
            return 0, "CLKIN status: clock signal detected\n"
        return 127, ""

    r = fw.Radio(kind="hackrf", serial="abc")
    fw.probe_clocks([r], run)
    assert r.clock.startswith("signal detected")
    r = fw.Radio(kind="hackrf", serial="abc")
    fw.probe_clocks([r], lambda a, t: (0, "CLKIN status: no clock signal detected"))
    assert "own crystal" in r.clock
    r = fw.Radio(kind="hackrf", serial="abc")
    fw.probe_clocks([r], lambda a, t: (1, "hackrf_get_clkin_status() failed"))
    assert "unknown" in r.clock
    busy = fw.Radio(kind="airspy", serial=SERIAL, users=["openwebrx"])
    fw.probe_clocks([busy], lambda a, t: pytest.fail("a radio in use is not probed"))


def test_flash_records_and_checks_the_correction(tmp_path, monkeypatch):
    radio = Radio(record(1234))
    image = tmp_path / "fw.bin"
    image.write_bytes(struct.pack("<II", 0x10091FE0, 0x101) + b"AB" * 200)

    def changing(argv, timeout):
        code, text = radio(argv, timeout)
        if argv[0] == "airspy_spiflash" and "-w" in argv:
            radio.cal = record(9)  # a write that touched sector 2
        return code, text

    target = fw.TARGETS["airspy"]
    img = fw.Image(target, image, fw.sha256(image.read_bytes()), "test image", ["--sha256"])
    r = fw.Radio(
        kind="airspy", serial=SERIAL, board="Airspy R0/R2", board_id=0, firmware="v1.0.0-rc10-6"
    )
    a = SimpleNamespace(
        no_backup=False, backup_dir=str(tmp_path / "bk"), dry_run=False, confirm="AACD"
    )
    out = io.StringIO()
    assert fw._write(a, out, changing, None, target, r, img, [], "Flash") == 1
    text = out.getvalue()
    assert "stored clock correction: +1.234 ppm" in text
    assert "--ppb 1234" in text  # how to put it back
    note = json.loads(next((tmp_path / "bk").glob("*.json")).read_text())
    assert note["calibration_ppb"] == 1234


class FakeCDLL:
    """Stands in for ctypes.CDLL('libairspy'): records calls, keeps 12 bytes of flash."""

    def __init__(self, name, fail=""):
        self.calls = []
        self.flash = b"\xff" * 12
        self.fail = fail

        def fn(name, impl=None):
            def call(*a):
                self.calls.append(name)
                if name == self.fail:
                    return -1
                return impl(*a) if impl else 0

            return call

        def write(dev, addr, length, data):
            self.flash = bytes(data[:length])
            return 0

        def read(dev, addr, length, buf):
            ac.ctypes.memmove(buf, self.flash, length)
            return 0

        for name in ("airspy_open_sn", "airspy_open", "airspy_close"):
            setattr(self, name, fn(name))
        self.airspy_spiflash_erase_sector = fn("airspy_spiflash_erase_sector")
        self.airspy_spiflash_write = fn("airspy_spiflash_write", write)
        self.airspy_spiflash_read = fn("airspy_spiflash_read", read)


def test_lib_drives_libairspy(monkeypatch):
    made = []
    monkeypatch.setattr(ac.ctypes, "CDLL", lambda name: made.append(FakeCDLL(name)) or made[-1])
    lib = ac.Lib("libairspy.so.0")
    lib.dev = ac.ctypes.c_void_p(1)  # the fake open does not fill it in
    got = ac.write(SERIAL, record(42), lib)
    assert got.ppb == 42
    assert made[0].calls[:4] == [
        "airspy_open_sn",
        "airspy_spiflash_erase_sector",
        "airspy_spiflash_write",
        "airspy_spiflash_read",
    ]
    lib2 = ac.Lib("x")
    lib2.open("")
    assert made[1].calls == ["airspy_open"]


def test_lib_errors(monkeypatch):
    monkeypatch.setattr(ac.ctypes, "CDLL", lambda name: FakeCDLL(name, fail="airspy_open_sn"))
    with pytest.raises(ac.AirspyError, match="airspy_open_sn failed"):
        ac.Lib("x").open(SERIAL)

    class Old:
        pass

    monkeypatch.setattr(ac.ctypes, "CDLL", lambda name: Old())
    with pytest.raises(ac.AirspyError, match=r"1\.0\.10"):
        ac.Lib("x")


@pytest.mark.parametrize(
    "status, plan, why",
    [
        (0x80, 12, "initializing"),
        (0x20, 12, "loss of lock"),
        (0x40, 12, "loss of lock"),
        (0x50, 0, "loss of lock"),
        (0, 4, "Mixed PLL"),
        (0, 8, "Mixed PLL"),
    ],
)
def test_unstable_or_mixed_r2_is_not_verified(status, plan, why):
    state = ac.clock_state(SERIAL, Radio(reg0=status, reg15=plan))
    assert state.source == "unknown" and why in state.detail


def test_loss_of_input_takes_priority_over_pll_unlock():
    state = ac.clock_state(SERIAL, Radio(reg0=0x70, reg15=12))
    assert (state.source, state.signal_now) == ("external", False)


@pytest.mark.parametrize("line", ["[0] -> 0x100", "[0] -> 0x00 junk", "[0] -> 0x00\n[0] -> 0x10"])
def test_register_requires_one_byte(line):
    assert ac._register(SERIAL, 0, lambda *_: (0, line)) == (0, None)


@pytest.mark.parametrize(
    "message",
    [
        "unknown",
        "clock signal detected?",
        "clock signal detected\nCLKIN status: no clock signal detected",
    ],
)
def test_unrecognized_clkin_is_not_a_positive_result(message):
    radio = fw.Radio(kind="hackrf", serial="abc")
    fw.probe_clocks([radio], lambda *_: (0, "CLKIN status: " + message))
    assert radio.clock_state == "unknown"


@pytest.mark.parametrize(
    "fault", ["other_serial", "extra_echo", "reported_error", "swapped", "zero", "ok"]
)
def test_clock_source_rejects_crossed_serial_and_zero_exit_errors(fault):
    def run(argv, timeout):
        assert argv[0] == "airspy_si5351c" and "-r" in argv and "-w" not in argv
        reg = int(argv[argv.index("-n") + 1])
        echo = f"Board serial number to open: {SERIAL}\n"
        value = f"[{reg:3d}] -> 0x{12 if reg else 1:02x}\n"
        if fault == "other_serial":
            echo = echo.replace(SERIAL, "0xEEEEEEEEEEEEEEEE")
        if fault == "extra_echo":
            echo *= 2
        if fault == "reported_error":
            value += "airspy_si5351c_read() failed: AIRSPY_ERROR_OTHER (-9999)\n"
        if fault == "swapped" and reg == 15:
            value = "[  0] -> 0x0c\n"
        if fault == "zero":
            echo = echo.replace(SERIAL, "0x0000000000000000")
        return 0, echo + value

    status = ac.clock_state(SERIAL, run)
    assert status.source == ("external" if fault == "ok" else "unknown")
