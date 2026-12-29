"""Leo Bodnar GPS clock (bodnar.py) against a fake HID transport.

The reports follow hamarituc/lbgpsdo and bvernoux/lbe-142x; no physical
device is attached in CI, so these tests prove the encoding, the planner,
the guards and the budgets, not behaviour on real hardware."""

from __future__ import annotations

import io
import json
import sys
from fractions import Fraction
from pathlib import Path

import pytest

from sdrbox import bodnar
from sdrbox import config as cfg

# lbgpsdo's examples/25_10.json: output 1 = 10 MHz, output 2 = 25 MHz.
EXAMPLE = {
    "out1": True, "out2": True, "level": 0, "fin": 6000000, "n3": 3, "n2_hs": 10,
    "n2_ls": 270, "n1_hs": 9, "nc1_ls": 60, "nc2_ls": 24, "skew": 0, "bw": 15,
}  # fmt: skip


def report(s: bodnar.Settings) -> bytes:
    """The feature report the device would answer with for these settings."""
    cmd = bytearray(s.pll_command()[1:])  # the PLL command minus report id and opcode...
    buf = bytearray(bodnar.REPORT_SIZE)
    buf[2:21] = cmd[1:20]  # ...shares offsets 2..20 with the settings report
    buf[0] = (1 if s.out1 else 0) | (2 if s.out2 else 0)
    buf[1] = s.level
    return bytes(buf)


class FakeHid:
    """A Leo Bodnar clock that applies the commands it receives."""

    def __init__(self, settings: bodnar.Settings, status=(3, 0x00), frames=None, lie=False):
        self.settings = settings
        self.status = status
        self.frames = frames
        self.sent: list[bytes] = []
        self.closed = False
        self.lie = lie

    def __call__(self, path):  # used as the opener
        self.closed = False
        return self

    def get_feature(self, report_id, size):
        assert report_id == bodnar.FEATURE_REPORT_ID and size == bodnar.REPORT_SIZE
        return report(self.settings)

    def set_feature(self, data):
        assert len(data) == bodnar.REPORT_SIZE and data[0] == 0
        self.sent.append(bytes(data))
        if self.lie:
            return
        cmd, s = data[1], self.settings
        if cmd == bodnar.CMD_OUTPUT:
            self.settings = bodnar.replace(s, out1=bool(data[2] & 1), out2=bool(data[2] & 2))
        elif cmd == bodnar.CMD_LEVEL:
            self.settings = bodnar.replace(s, level=data[2])
        elif cmd == bodnar.CMD_PLL:
            got = bodnar.Settings.decode(bytes([0, 0]) + bytes(data[2:]))
            self.settings = bodnar.replace(got, out1=s.out1, out2=s.out2, level=s.level)

    def read_input(self, size, timeout):
        if self.frames is not None:
            return self.frames.pop(0) if self.frames else b""
        return bytes(self.status) + b"\xff" * 62

    def close(self):
        self.closed = True


def device(pid=bodnar.CLASSIC, serial="0C7B12345678"):
    return bodnar.DeviceInfo("/dev/hidraw3", pid, "GPS Reference Clock", serial, "1.9", "1-2")


SETTINGS = bodnar.Settings(**EXAMPLE)


def test_example_settings_decode_and_plan():
    s = bodnar.Settings.decode(report(SETTINGS))
    assert s == SETTINGS
    assert (s.f3, s.fosc, s.fout1, s.fout2) == (2_000_000, 5_400_000_000, 10_000_000, 25_000_000)
    assert s.problems() == [] and s.drive_ma == 8
    assert s.to_json() == EXAMPLE  # lbgpsdo backup format round trip
    assert bodnar.Settings.from_json(EXAMPLE) == s


def test_pll_command_layout_matches_lbgpsdo():
    cmd = SETTINGS.pll_command()
    assert cmd[0] == 0 and cmd[1] == bodnar.CMD_PLL and len(cmd) == 60
    assert cmd[2:5] == (6_000_000).to_bytes(3, "little")
    assert cmd[5:8] == (3 - 1).to_bytes(3, "little")
    assert cmd[8] == 10 - 4 and cmd[12] == 9 - 4
    assert cmd[9:12] == (270 - 1).to_bytes(3, "little")
    assert cmd[13:16] == (60 - 1).to_bytes(3, "little") and cmd[16:19] == (24 - 1).to_bytes(
        3, "little"
    )
    assert cmd[19] == 0 and cmd[20] == 15


@pytest.mark.parametrize(
    "f1,f2",
    [(10_000_000, None), (10_000_000, 25_000_000), (10_000_000, 7_000_000), (450, None),
     (1_000_000, None), (27_000_000, None), (432_000_000, None), (800_000_000, None)],
)  # fmt: skip
def test_planner_is_exact_and_valid(f1, f2):
    s = bodnar.plan(f1, f2, current=SETTINGS)
    assert s.problems() == []
    assert s.fout1 == f1
    if f2:
        assert s.fout2 == f2
    assert s.fin == SETTINGS.fin  # keeps the GPS frequency already in the device


def test_planner_keeps_output_2_when_only_output_1_changes():
    s = bodnar.plan(10_000_000, current=SETTINGS)
    assert s.fout2 == 25_000_000


def test_planner_refuses_impossible_pairs_and_ranges():
    with pytest.raises(bodnar.BodnarError, match="outside"):
        bodnar.plan(100)
    with pytest.raises(bodnar.BodnarError, match="outside"):
        bodnar.plan(900_000_000)
    with pytest.raises(bodnar.BodnarError, match="no divider plan"):
        bodnar.plan(800_000_000, 799_999_999)


def test_problems_flag_bad_dividers_and_ranges():
    assert any("N2_LS" in p for p in bodnar.replace(SETTINGS, n2_ls=271).problems())
    assert any("NC1_LS" in p for p in bodnar.replace(SETTINGS, nc1_ls=3).problems())
    assert any("oscillator" in p for p in bodnar.replace(SETTINGS, n2_ls=200).problems())
    with pytest.raises(bodnar.BodnarError, match="unknown"):
        bodnar.Settings.from_json(EXAMPLE | {"x": 1})
    with pytest.raises(bodnar.BodnarError, match="whole number"):
        bodnar.Settings.from_json(EXAMPLE | {"fin": "6M"})


def test_status_bits_and_snapshot_closes_the_device():
    fake = FakeHid(SETTINGS, status=(7, 0x01))
    rows = bodnar.snapshot([device()], fake)
    st = rows[0]["status"]
    assert st["sat_lock"] is False and st["pll_lock"] is True and st["loss_count"] == 7
    assert st["locked"] is False and fake.closed
    assert rows[0]["settings"]["outputs"][1]["text"] == "25 MHz"


def test_status_bit_7_frames_still_carry_lock_bits():
    # bvernoux: bit 7 = the rest is UBX data; bits 0/1 are valid on every frame.
    fake = FakeHid(SETTINGS, frames=[b"", b"\x02\x80\xb5\x62"])
    st = bodnar.read_status(fake, timeout=1.0)
    assert st.sat_lock and st.pll_lock and st.loss_count == 2


def test_truncated_ubx_cannot_establish_clock_lock():
    # The following 0x45 is the reported LBE-1418 pattern from #207.
    fake = FakeHid(SETTINGS, frames=[b"\x00\x80", b"\x01\x45"])
    rows = bodnar.snapshot([device()], fake)
    st = rows[0]["status"]
    assert st["sat_lock"] is False and st["pll_lock"] is True and st["loss_count"] == 1
    assert bodnar.health_lines(rows, bodnar.GpsdoConf(), [])[0][0] == "WARN"
    assert fake.closed and not fake.sent

    fake = FakeHid(SETTINGS, frames=[b"\x00\x80", bytes(bodnar.INPUT_SIZE + 1)])
    rows = bodnar.snapshot([device()], fake)
    assert rows[0]["status"]["sat_lock"] is rows[0]["status"]["pll_lock"] is None
    assert rows[0]["settings"] and not fake.sent


def test_status_read_is_bounded_in_time_and_frames():
    t = [0.0]

    def clock():
        t[0] += 0.3
        return t[0]

    fake = FakeHid(SETTINGS, frames=[b"\x00"] * 100)  # short frames forever
    st = bodnar.read_status(fake, timeout=1.0, clock=clock)
    assert st.sat_lock is None and "within 1 s" in st.error
    assert len(fake.frames) > 90  # stopped by the time budget, not by draining


def test_unknown_model_is_not_opened():
    def opener(path):
        raise AssertionError("must not open")

    rows = bodnar.snapshot([device(pid="2445")], opener)
    assert not rows[0]["read_only"] and not rows[0]["supported"]
    assert "unknown" in rows[0]["error"]


def test_open_failure_is_reported_not_raised():
    def opener(path):
        raise bodnar.BodnarError("no permission to open /dev/hidraw3")

    rows = bodnar.snapshot([device()], opener)
    assert rows[0]["status"] is None and "permission" in rows[0]["error"]


def test_apply_writes_only_changes_in_order_and_verifies():
    fake = FakeHid(SETTINGS)
    res = bodnar.apply(device(), bodnar.Change(drive_ma=24), opener=fake, sleep=lambda s: None)
    assert res["sent"] == ["drive level"] and [c[1] for c in fake.sent] == [bodnar.CMD_LEVEL]
    assert fake.settings.level == 2 and fake.closed

    fake = FakeHid(SETTINGS)
    res = bodnar.apply(
        device(),
        bodnar.Change(f1=10_000_000, f2=5_000_000, out2=False),
        opener=fake,
        sleep=lambda s: None,
    )
    assert res["sent"] == ["PLL dividers", "output enables"]
    assert fake.settings.fout2 == 5_000_000 and not fake.settings.out2


def test_apply_dry_run_writes_nothing():
    fake = FakeHid(SETTINGS)
    res = bodnar.apply(device(), bodnar.Change(f1=12_000_000), dry_run=True, opener=fake)
    assert fake.sent == [] and res["new"]["outputs"][0]["text"] == "12 MHz"


def test_apply_detects_a_device_that_ignored_the_write():
    fake = FakeHid(SETTINGS, lie=True)
    with pytest.raises(bodnar.BodnarError, match="different settings"):
        bodnar.apply(device(), bodnar.Change(drive_ma=32), opener=fake, sleep=lambda s: None)
    assert fake.closed


def test_feeds_guard_protects_radios_on_the_cable():
    feeds = {1: ["airspy", "hackrf"]}
    fake = FakeHid(SETTINGS)
    with pytest.raises(bodnar.BodnarError, match="airspy, hackrf: they take 10 MHz"):
        bodnar.apply(device(), bodnar.Change(f1=12_000_000), feeds=feeds, opener=fake)
    with pytest.raises(bodnar.BodnarError, match="switching it off"):
        bodnar.apply(device(), bodnar.Change(out1=False), feeds=feeds, opener=fake)
    assert fake.sent == []
    # output 2 is free to change; --force overrides
    bodnar.apply(
        device(), bodnar.Change(f2=5_000_000), feeds=feeds, opener=fake, sleep=lambda s: None
    )
    res = bodnar.apply(
        device(),
        bodnar.Change(out1=False),
        feeds=feeds,
        force=True,
        opener=fake,
        sleep=lambda s: None,
    )
    assert res["warnings"] and not fake.settings.out1


def test_mini_has_one_output():
    fake = FakeHid(SETTINGS)
    with pytest.raises(bodnar.BodnarError, match="one output"):
        bodnar.apply(device(pid=bodnar.MINI), bodnar.Change(f2=5_000_000), opener=fake)
    with pytest.raises(bodnar.BodnarError, match="output must be"):
        bodnar.identify(device(pid=bodnar.MINI), 2, fake)


def test_identify_sends_the_blink_command():
    fake = FakeHid(SETTINGS)
    bodnar.identify(device(), 2, fake)
    assert fake.sent[0][1:3] == bytes([bodnar.CMD_IDENTIFY, 2]) and fake.closed


@pytest.mark.skipif(sys.platform == "win32", reason="sysfs names use ':'")
def test_find_reads_sysfs_and_skips_joysticks(tmp_path):
    def hid(name, hid_id, uniq="", usbdir="1-2"):
        usb = tmp_path / "devices" / usbdir
        node = usb / f"{usbdir}:1.0" / f"0003:{hid_id}.0001"
        node.mkdir(parents=True)
        (usb / "bcdDevice").write_text("0109\n")
        (node / "uevent").write_text(
            f"HID_ID=0003:{hid_id}\nHID_NAME=Leo Bodnar\x1b GPS\nHID_UNIQ={uniq}\n"
        )
        (tmp_path / "class").mkdir(exist_ok=True)
        (tmp_path / "class" / name).mkdir()
        (tmp_path / "class" / name / "device").symlink_to(node)

    hid("hidraw0", "00001DD2:00002210", "ABC123", "1-2")
    hid("hidraw1", "00001DD2:00001001", "", "1-3")  # a Leo Bodnar joystick board
    hid("hidraw2", "00001DD2:00002444", "X", "1-4")
    got = bodnar.find(tmp_path / "class", Path("/dev"))
    assert [(d.path, d.product_id, d.serial, d.firmware) for d in got] == [
        ("/dev/hidraw0", "2210", "ABC123", "1.09"),
        ("/dev/hidraw2", "2444", "X", "1.09"),
    ]
    assert got[0].name == "Leo Bodnar GPS" and got[0].usb_port == "1-2"
    assert bodnar.find(tmp_path / "missing") == []
    for i in range(3, bodnar.MAX_DEVICES + 2):
        hid(f"hidraw{i}", "00001DD2:00002210", f"clock{i}", f"2-{i}")
    truncated = bodnar.find(tmp_path / "class", Path("/dev"))
    assert len(truncated) == bodnar.MAX_DEVICES
    assert not any(d.inventory_complete for d in truncated)
    with pytest.raises(bodnar.BodnarError, match="truncated"):
        bodnar.identify(truncated[0], 1, FakeHid(SETTINGS))


@pytest.mark.parametrize(
    ("raw", "shown"), [("0117", "1.17"), ("0109", "1.09"), ("0200", "2.00"), ("010a", "1.10")]
)
def test_firmware_is_read_like_lsusb_does(raw, shown):
    """bcdDevice is BCD: 0x0117 is 1.17, not 1.23. Invalid BCD is shown as plain numbers."""
    assert bodnar.firmware_text(raw) == shown


def test_conf_parsing_and_stations_file_check(tmp_path):
    conf = bodnar.parse_conf(
        {"serial": "ABC", "feeds": {1: ["airspy"], "2": "hackrf"}}, ["airspy", "hackrf"]
    )
    assert conf.feeds == {1: ["airspy"], 2: ["hackrf"]}
    for bad, words in (
        ([], "mapping"),
        ({"feeds": {3: []}}, "1 or 2"),
        ({"feeds": {1: ["nope"]}}, "not a device"),
        ({"feeds": {1: ["airspy"], 2: ["airspy"]}}, "both outputs"),
        ({"colour": 1}, "unknown"),
    ):
        with pytest.raises(ValueError, match=words):
            bodnar.parse_conf(bad, ["airspy", "hackrf"])
    with pytest.raises(cfg.ConfigError, match="not a device"):
        cfg.parse({"devices": {}, "stations": {}, "gpsdo": {"feeds": {1: ["ghost"]}}})


def test_health_lines():
    rows = bodnar.snapshot([device()], FakeHid(SETTINGS, status=(1, 0x00)))
    conf = bodnar.GpsdoConf(feeds={1: ["airspy"], 2: ["hackrf"]})
    got = bodnar.health_lines(rows, conf, [])
    assert got[0][0] == "PASS"
    # output 2 gives 25 MHz but feeds a radio that takes 10 MHz
    assert got[1][0] == "WARN" and "output 2 feeds hackrf" in got[1][1]
    rows = bodnar.snapshot([device()], FakeHid(SETTINGS, status=(4, 0x03)))
    got = bodnar.health_lines(rows, bodnar.GpsdoConf(), ["airspy"])
    assert got == [
        ("WARN", "GPS and PLL not locked according to the clock. Verify the reference independently; "
         "radios on this reference: airspy")
    ]  # fmt: skip
    other = bodnar.health_lines(rows, bodnar.GpsdoConf(serial="other"), [])[0][1]
    assert "not on this box's USB" in other and "another supply" in other
    assert bodnar.health_lines([], bodnar.GpsdoConf(), []) == []
    assert bodnar.health_lines([], conf, [])[0][0] == "WARN"
    assert "Multiple" in bodnar.health_lines(rows * 2, conf, [])[0][1]


def test_cli_status_plan_set_backup_restore(tmp_path):
    fake = FakeHid(SETTINGS)
    config = tmp_path / "stations.yaml"
    config.write_text("devices: {}\nstations: {}\n")
    base = ["--config", str(config)]

    def run(*argv):
        from sdrbox import cli

        args = cli.build_parser().parse_args(["gpsdo", *base, *argv])
        out = io.StringIO()
        code = bodnar.cmd_gpsdo(args, out, opener=fake, finder=lambda: [device()])
        return code, out.getvalue()

    code, text = run("status")
    assert code == 0 and "GPS locked, PLL locked, signal lost 3 times" in text
    assert "output 2: 25 MHz on" in text
    code, text = run("plan", "10M", "25M")
    assert code == 0 and "output 2: 25 MHz" in text and fake.sent == []
    code, text = run("set", "--out1", "10M", "--drive", "16", "--dry-run")
    assert code == 0 and "would write" in text and fake.sent == []
    code, text = run("set", "--drive", "16")
    assert code == 0 and "read back and verified" in text and fake.settings.level == 1
    code, text = run("set")
    assert code == 1 and "nothing to change" in text
    backup = tmp_path / "b.json"
    assert run("backup", str(backup))[0] == 0
    assert json.loads(backup.read_text())["level"] == 1
    backup.write_text(json.dumps(EXAMPLE))
    code, text = run("restore", str(backup))
    assert code == 0 and fake.settings == SETTINGS
    code, text = run("identify", "off")
    assert code == 0 and fake.sent[-1][1:3] == bytes([bodnar.CMD_IDENTIFY, 0])


def test_hz_text():
    assert bodnar._hz(10_000_000) == "10 MHz"
    assert bodnar._hz(Fraction(10_000_000, 3)).endswith("(not exact)")
    assert bodnar._hz(450) == "450 Hz"


@pytest.mark.parametrize("subconfig", [False, True])
@pytest.mark.parametrize("action", ["set", "restore", "identify"])
@pytest.mark.parametrize(
    "bad", [None, "", "gpsdo: [", "gpsdo: {feeds: false}", "gpsdo: {feeds: {1: ghost}}"]
)
def test_config_errors_never_write(tmp_path, action, subconfig, bad):
    from sdrbox import cli

    file = tmp_path / "stations.yaml"
    if bad is not None:
        file.write_text(bad)
    backup = tmp_path / "clock.json"
    backup.write_text(json.dumps(EXAMPLE | {"out1": False}))
    flags = ["--config", str(file)]
    start = ["gpsdo", *flags] if subconfig else [*flags, "gpsdo"]
    args = {
        "set": ["--enable1", "off", "--force"],
        "identify": ["1"],
        "restore": [str(backup), "--force"],
    }[action]
    fake = FakeHid(SETTINGS)

    def run(*argv):
        parsed = cli.build_parser().parse_args(start + list(argv))
        assert parsed.config == str(file)
        out = io.StringIO()
        rc = bodnar.cmd_gpsdo(parsed, out, opener=fake, finder=lambda: [device()])
        return rc, out.getvalue()

    rc, text = run(action, *args)
    assert rc == 1 and "stations file" in text and fake.sent == []
    rc, text = run("status")
    assert rc == 0 and "GPS locked" in text and "stations file" in text


def test_ambiguous_clock_and_feed_config_rejected(tmp_path):
    for raw in (
        {"serial": True},
        {"serial": "/dev/hidraw3"},
        {"serial": "  "},
        {"feeds": {1: ["A"], "1": ["B"]}},
        {"feeds": []},
    ):
        with pytest.raises(ValueError):
            bodnar.parse_conf(raw)
    with pytest.raises(bodnar.BodnarError, match="multiple"):
        bodnar._select([device(), device()], device().serial)
    path = tmp_path / "excess"
    path.write_bytes(b" " * (1024 * 1024 + 1))
    with pytest.raises(bodnar.BodnarError, match="stations file"):
        bodnar.load_conf(path)


@pytest.mark.parametrize("fail", [1, 2, 3, 4])
@pytest.mark.fault
def test_interrupted_write_reports_progress_without_resending(fail):
    class Broken(FakeHid):
        reads = 0
        writes = 0

        def set_feature(self, data):
            self.writes += 1
            if self.writes == fail:
                raise bodnar.BodnarError("interrupted")
            super().set_feature(data)

        def get_feature(self, report_id, size):
            self.reads += 1
            if self.reads > 1 and fail == 4:
                raise bodnar.BodnarError("cannot verify")
            return super().get_feature(report_id, size)

    fake = Broken(SETTINGS)
    change = bodnar.Change(f1=20_000_000, drive_ma=16, out2=False)
    with pytest.raises(bodnar.BodnarError) as exc:
        bodnar.apply(device(), change, opener=fake, sleep=lambda s: None)
    text = str(exc.value)
    sent = ["PLL dividers", "drive level", "output enables"][: fail - 1]
    assert f"Commands sent: {', '.join(sent) or 'none confirmed'}." in text
    assert ("Clock state unknown" if fail == 4 else "Read-back") in text
    assert fake.closed and fake.writes == min(3, fail) and fake.reads == 2
    if fail == 2:
        assert "20 MHz" in text and fake.settings.level == 0


def test_drive_estimate_and_confirmation(tmp_path):
    from sdrbox import cli

    for pid, config, estimate in [
        (bodnar.CLASSIC, SETTINGS, 7.7),
        (bodnar.MINI, SETTINGS, None),
        (bodnar.CLASSIC, bodnar.replace(SETTINGS, out1=False), None),
    ]:
        row = bodnar.snapshot([device(pid)], FakeHid(config))[0]
        assert row["settings"]["drive_dbm"] == estimate
        assert ("dBm" in " ".join(bodnar.summary([row]))) == (estimate is not None)
    path = tmp_path / "stations.yaml"
    path.write_text("devices: {airspy: {match: {driver: airspy}}}\ngpsdo: {feeds: {1: airspy}}\n")
    backup = tmp_path / "backup.json"
    backup.write_text(json.dumps(EXAMPLE | {"level": 2}))
    for argv in (["restore", str(backup)], ["set", "--drive", "24"]):
        fake = FakeHid(SETTINGS)
        for ack in (False, True):
            args = cli.build_parser().parse_args(
                ["gpsdo", "--config", str(path), *argv, "--force"]
                + (["--confirm-drive"] if ack else [])
            )
            out = io.StringIO()
            rc = bodnar.cmd_gpsdo(args, out, opener=fake, finder=lambda: [device()])
            assert rc == int(not ack) and len(fake.sent) == int(ack)
            assert "airspy" in out.getvalue()
    with pytest.raises(bodnar.BodnarError, match="one output"):
        bodnar.apply(
            device(bodnar.MINI),
            bodnar.Change(raw=bodnar.replace(SETTINGS, out2=False)),
            opener=FakeHid(SETTINGS),
        )


def test_status_and_settings_can_fail_independently():
    class BrokenSettings(FakeHid):
        def get_feature(self, report_id, size):
            raise bodnar.BodnarError("lost report")

    class BrokenStatus(FakeHid):
        def read_input(self, size, timeout):
            raise bodnar.BodnarError("status error")

    rows = bodnar.snapshot([device()], BrokenSettings(SETTINGS))
    assert rows[0]["status"]["locked"] and rows[0]["settings"] is None
    assert "lost report" in " ".join(bodnar.summary(rows))
    assert bodnar.health_lines(rows, bodnar.GpsdoConf(), [])[1][0] == "WARN"
    rows = bodnar.snapshot([device()], BrokenStatus(SETTINGS))
    assert rows[0]["status"] is None and rows[0]["settings"]["drive_ma"] == 8
    assert "status error" in " ".join(bodnar.summary(rows))


def test_feed_mapping_is_not_silently_replaced(tmp_path):
    path = tmp_path / "stations.yaml"
    path.write_text("gpsdo: {serial: FIRST}\ngpsdo: {}\n")
    with pytest.raises(bodnar.BodnarError, match="duplicate"):
        bodnar.load_conf(path)
    rows = bodnar.snapshot([device(serial="A"), device(serial="B")], FakeHid(SETTINGS))
    lines = bodnar.summary(rows, {1: ["airspy"]}, "B")
    assert sum("airspy" in line for line in lines) == 1
    assert not any("airspy" in line for line in bodnar.summary(rows, {1: ["airspy"]}))


@pytest.mark.parametrize("pid", ["2443", "2444", "226f"])
def test_read_only_family_never_exposes_legacy_commands(pid):
    from test_bodnar_142x import report as newer_report

    clock = device(pid=pid)

    class ReadOnly(FakeHid):
        def get_feature(self, report_id, size):
            assert (report_id, size) == (0x4B, 60)
            return bytes(newer_report(flags=0x67))

        def read_input(self, size, timeout):
            pytest.fail("classic status read for a newer device")

    fake = ReadOnly(SETTINGS)
    rows = bodnar.snapshot([clock], fake)
    assert rows[0]["read_only"] and not rows[0]["supported"]
    assert rows[0]["status"]["locked"] and fake.closed
    summary = " ".join(bodnar.summary(rows))
    assert "GPS locked" in summary and "None" not in summary and "mA" not in summary
    assert "enable unknown" in summary if pid == "2443" else "enable unknown" not in summary
    health = bodnar.health_lines(rows, bodnar.GpsdoConf(), [])
    assert health == [("PASS", "GPS and PLL locked")]
    if pid == "226f":
        fed = bodnar.health_lines(rows, bodnar.GpsdoConf(feeds={1: ["airspy"]}), [])
        assert fed[0] == health[0]
        assert fed[1][0] == "WARN" and "flags only" in fed[1][1] and "airspy" in fed[1][1]
        assert "no answer" not in fed[1][1]
    with pytest.raises(bodnar.BodnarError, match="read-only"):
        bodnar._select([clock], clock.serial)
    with pytest.raises(bodnar.BodnarError, match="multiple"):
        bodnar._select([clock, device()], clock.serial)
    with pytest.raises(bodnar.BodnarError):
        bodnar.apply(clock, bodnar.Change(out1=False), opener=fake)
    with pytest.raises(bodnar.BodnarError):
        bodnar.identify(clock, 1, fake)
    with pytest.raises(bodnar.BodnarError):
        bodnar.telemetry(clock, fake)
    assert not fake.sent


@pytest.mark.parametrize("as_json", [False, True])
def test_cli_passive_telemetry(as_json, tmp_path):
    from test_bodnar_ubx import packets, pvt, sat

    from sdrbox import cli

    cfg_path = tmp_path / "stations.yaml"
    cfg_path.write_text("devices: {}\nstations: {}\n")
    flags = ["--json"] if as_json else []
    args = cli.build_parser().parse_args(["gpsdo", "--config", str(cfg_path), *flags, "telemetry"])
    out = io.StringIO()
    fake = FakeHid(SETTINGS, frames=packets(pvt() + sat()))
    assert bodnar.cmd_gpsdo(args, out, opener=fake, finder=lambda: [device()]) == 0
    assert fake.closed and not fake.sent
    if as_json:
        assert json.loads(out.getvalue())["used"] == 1
    else:
        assert "43 dB-Hz" in out.getvalue()
    assert "location" not in out.getvalue()
    with bodnar._open_lock, pytest.raises(bodnar.BusyError):
        bodnar.telemetry(device(), fake)
    assert bodnar.cmd_gpsdo(args, io.StringIO(), opener=fake, finder=lambda: [device()]) == 3
    assert fake.closed and not fake.sent


def test_cli_asks_the_receiver_only_on_request(tmp_path):
    """--ask sends UBX polls, which read a value and change no setting."""
    from test_bodnar_ubx import packets, pvt, sat

    from sdrbox import cli

    class Asked(FakeHid):
        def set_feature(self, data):
            super().set_feature(data)
            assert data[1] == bodnar.CMD_UBX and data[4:] == bytes(len(data) - 4)
            self.frames += packets({b"\x01\x07": pvt(), b"\x01\x30": sat()}.get(data[2:4], b""))

        def read_input(self, size, timeout):
            return self.frames.pop(0) if self.frames else b"\0\0" + bytes(62)

    cfg_path = tmp_path / "stations.yaml"
    cfg_path.write_text("devices: {}\nstations: {}\n")
    parser, out = cli.build_parser(), io.StringIO()
    argv = ["gpsdo", "--config", str(cfg_path), "telemetry"]
    fake = Asked(SETTINGS, frames=[])
    assert (
        bodnar.cmd_gpsdo(parser.parse_args(argv), out, opener=fake, finder=lambda: [device()]) == 3
    )
    assert not fake.sent and "--ask" in out.getvalue()
    argv.append("--ask")
    out = io.StringIO()
    assert (
        bodnar.cmd_gpsdo(parser.parse_args(argv), out, opener=fake, finder=lambda: [device()]) == 0
    )
    assert [c[2:4] for c in fake.sent] == [b"\x01\x07", b"\x01\x30"]
    assert fake.closed and fake.settings == SETTINGS and "43 dB-Hz" in out.getvalue()


@pytest.mark.parametrize("serial", ["", "0", "0000000000", "A B", "bad/name", "A" * 41])
def test_invalid_identity_keeps_status_but_blocks_commands(serial):
    clock = device(serial=serial)
    fake = FakeHid(SETTINGS)
    rows = bodnar.snapshot([clock], fake)
    assert rows[0]["status"]["locked"]
    assert not rows[0]["command_identity_ok"] and rows[0]["only_clock"]
    assert "Commands disabled" in " ".join(bodnar.summary(rows))
    assert bodnar.health_lines(rows, bodnar.GpsdoConf(), [])[0][0] == "WARN"
    with pytest.raises(bodnar.BodnarError, match="USB serial"):
        bodnar.apply(clock, bodnar.Change(out1=False), opener=fake, force=True, confirm_drive=True)
    with pytest.raises(bodnar.BodnarError, match="USB serial"):
        bodnar.identify(clock, 1, fake)
    with pytest.raises(bodnar.BodnarError, match="USB serial"):
        bodnar.telemetry(clock, fake, ask=True)
    assert not fake.sent and fake.settings == SETTINGS


def test_duplicate_serial_is_not_resolved_by_a_unique_device_path():
    first = device(serial="Ab123")
    second = bodnar.replace(first, path="/dev/hidraw4", serial="aB123")
    rows = bodnar.snapshot([first, second], FakeHid(SETTINGS))
    assert all(r["status"] and not r["command_identity_ok"] for r in rows)
    with pytest.raises(bodnar.BodnarError, match="same USB serial"):
        bodnar._select([first, second], first.path)
    assert bodnar._select([first], first.path) == first


def test_old_firmware_disables_receiver_queries_even_on_padded_reports():
    old = bodnar.replace(device(), firmware="1.05")
    fake = FakeHid(SETTINGS)
    row = bodnar.snapshot([old], fake)[0]
    assert row["command_identity_ok"] and not row["can_query_receiver"]
    with pytest.raises(bodnar.BodnarError, match=r"Firmware 1\.05"):
        bodnar.telemetry(old, fake, ask=True)
    assert not fake.sent


def test_cli_keeps_valid_receiver_fix_and_unlocked_clock_separate(tmp_path):
    from test_bodnar_ubx import packets, pvt, sat

    from sdrbox import cli

    cfg = tmp_path / "stations.yaml"
    cfg.write_text("devices: {}\nstations: {}\n")
    args = cli.build_parser().parse_args(["gpsdo", "--config", str(cfg), "telemetry"])
    frames = [bytes((1, 0x81)) + frame[2:] for frame in packets(pvt() + sat())]
    out = io.StringIO()
    assert (
        bodnar.cmd_gpsdo(
            args, out, opener=FakeHid(SETTINGS, frames=frames), finder=lambda: [device()]
        )
        == 0
    )
    text = out.getvalue()
    assert "Clock GPS: unlocked, PLL: locked" in text
    assert "disagree" in text and "3D (valid)" in text
