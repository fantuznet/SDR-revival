import io
import os
import re
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sdrbox.cli import main, read_token
from sdrbox.doctor import Probe

from sdrbox import cli, doctor


def fake_runner(calls):
    def run(argv, timeout):
        calls.append(list(argv))
        if argv[0] == "hackrf_info":
            return 127, "(hackrf_info is not installed)"
        if argv[0] == "dmesg":
            return 0, "noise\nusb 1-2: new high-speed USB device\nmore noise\nhackrf reset"
        if argv[0] == "cat":
            return 0, "api_key = abc123\nNAME=Debian"
        return 0, f"ok {argv[0]}"

    return run


def test_on_windows_it_asks_what_windows_has(monkeypatch, tmp_path):
    """`sdrbox doctor` ended in an AttributeError there: os.geteuid does not exist."""
    monkeypatch.delattr(os, "geteuid")
    monkeypatch.setattr(doctor.oscompat, "WINDOWS", True)
    monkeypatch.setattr(doctor, "native", lambda path: tmp_path / Path(path).name)
    (tmp_path / "stations.yaml").write_text("location: {name: Zürich}\n", encoding="utf-8")
    calls = []
    text = doctor.report(runner=fake_runner(calls))
    assert "running as a normal user\n" in text and "Zürich" in text
    asked = [" ".join(c[1:]) if c[0] == sys.executable else c[0] for c in calls]
    assert asked[:3] == ["cmd", "-m sdrbox drivers", "-m sdrdsp cpu"]
    assert {"rtl_test", "airspy_info", "hackrf_info", "bladeRF-cli", "SoapySDRUtil"} <= set(asked)
    assert not {"lsusb", "dmesg", "systemctl", "journalctl", "cat"} & set(asked)
    assert "Local installer overrides" not in text


def test_a_windows_download_says_its_commit(monkeypatch, tmp_path):
    first = lambda: doctor.report(runner=fake_runner([]), probes=(), files=())  # noqa: E731
    monkeypatch.setenv("SDRBOX_HOME", str(tmp_path))
    assert "commit" not in first().splitlines()[2]
    (tmp_path / "build.txt").write_text("commit " + "0123456789" * 4 + "\r\n", encoding="ascii")
    assert f"sdrbox {doctor.__version__} (commit 01234567), Python" in first()
    (tmp_path / "build.txt").write_text("commit <script>alert(1)</script>\n", encoding="ascii")
    assert "script" not in first()


def test_a_report_can_be_pasted_into_a_public_issue(monkeypatch, tmp_path):
    monkeypatch.setattr(doctor.platform, "node", lambda: "LAPTOP-7Q")
    monkeypatch.setattr(doctor, "native", lambda path: tmp_path / Path(path).name)
    stations = tmp_path / "stations.yaml"
    stations.write_text(
        "location: {name: roof, lat: 52.1234, lon: -3.5678}\n"
        "remotes:\n  attic: {host: attic-pi.local, dashboard_pin: 0460ab1172, radios: false}\n",
        encoding="utf-8",
    )
    said = (
        r"C:\Users\Jo Doe\AppData\x.log, /home/jo/sdr-box; readsb --lat 52.12340 --lon -3.56780; "
        "locator: IO82af; attic: paired with attic-pi.local on LAPTOP-7Q; latency 12 ms"
    )
    text = doctor.report(
        runner=lambda argv, timeout: (4294967041, said),
        probes=[Probe("bladeRF", ["bladeRF-cli"])],
        files=[("Stations file", str(stations))],
        computed=(),
    )
    for private in ("LAPTOP", "Jo", "Doe", "/jo", "52.1", "3.56", "IO82", "attic", "0460ab"):
        assert private not in text, private
    assert "<box-1>: paired with <host-1> on <this-box>; latency 12 ms" in text
    assert r"C:\Users\<user>\AppData\x.log, /home/<user>/sdr-box" in text
    assert "- bladeRF: exit -255" in text


def test_report_sections_summary_grep_and_redaction(tmp_path):
    calls = []
    health = tmp_path / "health.log"
    health.write_text("2026-12-13\trtl\tPASS\n")
    text = doctor.report(
        runner=fake_runner(calls),
        probes=[
            Probe("OS", ["cat", "/etc/os-release"]),
            Probe("HackRF", ["hackrf_info"]),
            Probe("Kernel log", ["dmesg"], grep="usb|hackrf"),
        ],
        files=[("Health", str(health)), ("Missing", str(tmp_path / "nope"))],
        stations_check=lambda: "stations OK",
    )
    assert "## Summary" in text
    assert "- HackRF: missing" in text and "- Missing: missing" in text
    assert "api_key = <redacted>" in text and "abc123" not in text
    assert "new high-speed USB device" in text and "noise" not in text
    assert "rtl\tPASS" in text and "stations OK" in text
    assert [c[0] for c in calls] == ["cat", "hackrf_info", "dmesg"]


@pytest.mark.parametrize(
    "tool, says, summary",
    [
        ("rtl_test", "No supported devices found.", "- radio: none found"),
        (
            "hackrf_info",
            "hackrf_info version: 2024.02.1\nNo HackRF boards found.",
            "- radio: none found",
        ),
        (
            "bladeRF-cli",
            "\n  No devices are available. If one is attached, ensure",
            "- radio: none found",
        ),
        ("bladeRF-cli", "No bladeRF device(s) available.\n", "- radio: none found"),
        ("hackrf_info", "hackrf_open() failed: Access denied (-1000)", "- radio: exit 1"),
        ("sdrbox", "no devices found", "- radio: exit 1"),
    ],
)
def test_a_radio_that_is_not_there_is_no_fault(tool, says, summary):
    probe = doctor.Probe("radio", [tool])
    text = doctor.report(runner=lambda _argv, _t: (1, says), probes=[probe], files=[], computed=[])
    assert summary in text.splitlines()


def test_local_overrides_lists_only_shadowed_paths(tmp_path):
    unit = "sdrbox-backup.service"
    local = tmp_path / "etc/systemd/system" / unit
    packaged = tmp_path / "usr/lib/systemd/system" / unit
    local.parent.mkdir(parents=True)
    packaged.parent.mkdir(parents=True)
    local.write_text("private local settings")
    assert "WARN" not in doctor.local_overrides(tmp_path)
    packaged.write_text("packaged settings")
    result = doctor.local_overrides(tmp_path)
    assert result.count("WARN") == 1
    assert str(local) in result and str(packaged) in result
    assert "settings" not in result
    assert local.read_text() == "private local settings"


@pytest.mark.skipif(os.name != "posix", reason="Linux package symlinks")
def test_local_overrides_understands_shortcuts_and_masks(tmp_path):
    local = tmp_path / "usr/local/bin/sdr-check"
    packaged = tmp_path / "usr/bin/sdr-check"
    local.parent.mkdir(parents=True)
    packaged.parent.mkdir(parents=True)
    packaged.write_text("feature")
    local.symlink_to(packaged)
    assert "WARN" not in doctor.local_overrides(tmp_path)
    local.unlink()
    local.symlink_to(tmp_path / "missing")
    assert str(local) in doctor.local_overrides(tmp_path)


def test_probes_never_transmit_or_flash():
    words = {"-t", "flash", "--load-fpga", "-l", "transfer", "tx", "-w", "-r"}
    for p in doctor.PROBES:
        if p.argv[0] in {"hackrf_info", "airspy_info", "bladeRF-cli", "SoapySDRUtil"}:
            assert not words & set(p.argv[1:]) - {"-e", "version", "-p"}, p
    assert all(p.argv[0] != "hackrf_transfer" for p in doctor.PROBES)


def test_run_handles_missing_and_timeouts():
    assert doctor.run(["definitely-not-a-tool-xyz"], 1)[0] == 127
    code, text = doctor.run(["sleep", "5"], 0.2)
    assert code == 124 and "no answer" in text
    assert doctor.run(["true"], 5) == (0, "")


def test_tail_limits_lines():
    out = doctor._tail("\n".join(str(i) for i in range(500)), limit=10)
    assert out.splitlines()[0].startswith("... 490 earlier") and out.endswith("499")


def test_cli_doctor_writes_file(tmp_path, example_config_path, monkeypatch):
    monkeypatch.setattr(doctor, "PROBES", (Probe("Echo", ["echo", "hi"]),))
    monkeypatch.setattr(doctor, "FILES", ())
    out = io.StringIO()
    target = tmp_path / "r.md"
    assert main(["--config", str(example_config_path), "doctor", "-o", str(target)], out) == 0
    text = target.read_text()
    assert "## Echo" in text and "6 devices" in text
    out = io.StringIO()
    assert main(["--config", str(example_config_path), "doctor", "--stdout"], out) == 0
    assert "## Echo" in out.getvalue()


def test_token_command_and_reading(tmp_path):
    out = io.StringIO()
    path = tmp_path / "token"
    group = "no-such-group-xyz"
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        import grp

        assert main(["token", "--file", str(path), "--group", group], out) == 2
        assert "does not exist" in out.getvalue()
        group = grp.getgrgid(os.getgid()).gr_name
        out = io.StringIO()
    assert main(["token", "--file", str(path), "--group", group], out) == 0
    value = path.read_text().strip()
    assert len(value) >= 30 and value in out.getvalue()
    assert oct(path.stat().st_mode & 0o777) == "0o640"
    assert read_token(str(path), io.StringIO()) == value
    assert read_token(str(tmp_path / "absent"), io.StringIO()) is None
    (tmp_path / "empty").write_text("\n")
    assert read_token(str(tmp_path / "empty"), io.StringIO()) is None
    assert read_token(None, io.StringIO()) is None

    before = path.read_text()
    quiet = io.StringIO()
    assert main(["token", "--file", str(path), "--if-missing", "--quiet"], quiet) == 0
    assert path.read_text() == before and quiet.getvalue() == ""

    empty = tmp_path / "empty"
    assert main(["token", "--file", str(empty), "--if-missing", "--quiet"], io.StringIO()) == 0
    assert read_token(str(empty), io.StringIO())
    assert oct(empty.stat().st_mode & 0o777) == "0o640"

    target = tmp_path / "target"
    target.write_text("do-not-change\n")
    link = tmp_path / "link"
    link.symlink_to(target)
    out = io.StringIO()
    assert main(["token", "--file", str(link), "--if-missing"], out) == 2
    assert "non-regular" in out.getvalue() and target.read_text() == "do-not-change\n"
    if getattr(os, "O_NOFOLLOW", 0):
        with pytest.raises(SystemExit, match="cannot safely read"):
            read_token(str(link), io.StringIO())

    oversized = tmp_path / "oversized"
    oversized.write_bytes(b"x" * 4097)
    with pytest.raises(SystemExit, match="larger than 4096 bytes"):
        read_token(str(oversized), io.StringIO())

    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "fifo"
        os.mkfifo(fifo)
        with pytest.raises(SystemExit, match="not a regular file"):
            read_token(str(fifo), io.StringIO())

    directory = tmp_path / "directory"
    directory.mkdir()
    assert main(["token", "--file", str(directory)], io.StringIO()) == 2


def test_root_directory_policy_accepts_only_root_sticky_writable_boundaries():
    directory = stat.S_IFDIR | 0o755
    assert cli._safe_root_directory(SimpleNamespace(st_mode=directory, st_uid=0))
    assert cli._safe_root_directory(
        SimpleNamespace(st_mode=stat.S_IFDIR | stat.S_ISVTX | 0o777, st_uid=0)
    )
    assert not cli._safe_root_directory(SimpleNamespace(st_mode=stat.S_IFDIR | 0o777, st_uid=0))
    assert not cli._safe_root_directory(
        SimpleNamespace(st_mode=stat.S_IFDIR | stat.S_ISVTX | 0o777, st_uid=1000)
    )
    assert not cli._safe_root_directory(SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=0))

    assert cli._private_root_directory(SimpleNamespace(st_mode=directory, st_uid=0))
    assert not cli._private_root_directory(
        SimpleNamespace(st_mode=stat.S_IFDIR | stat.S_ISVTX | 0o777, st_uid=0)
    )
    assert not cli._private_root_directory(SimpleNamespace(st_mode=directory, st_uid=1000))


def test_a_token_file_of_zeros_is_made_anew(tmp_path):
    """After a power cut: nobody could log in with it."""
    path = tmp_path / "token"
    path.write_bytes(b"\0" * 40)
    with pytest.raises(SystemExit, match="it is damaged"):
        read_token(str(path), io.StringIO())
    group = "x"
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        import grp

        group = grp.getgrgid(os.getgid()).gr_name
    argv = ["token", "--file", str(path), "--if-missing", "--quiet", "--group", group]
    assert main(argv, io.StringIO()) == 0
    value = read_token(str(path), io.StringIO())
    assert len(value) >= 30
    assert main(argv, io.StringIO()) == 0
    assert read_token(str(path), io.StringIO()) == value


def test_token_atomic_failure_keeps_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "token"
    path.write_text("\n")
    real_replace = os.replace

    def fail_replace(source, destination, **kwargs):
        if destination in (path, path.name):
            raise OSError("injected replacement failure")
        return real_replace(source, destination, **kwargs)

    monkeypatch.setattr(os, "replace", fail_replace)
    out = io.StringIO()
    assert main(["token", "--file", str(path), "--if-missing", "--quiet"], out) == 2
    assert "injected replacement failure" in out.getvalue()
    assert path.read_text() == "\n"
    assert list(tmp_path.glob(".token.*")) == []


def test_token_parent_rename_cannot_redirect_replacement(tmp_path, monkeypatch):
    parent = tmp_path / "tokens"
    moved = tmp_path / "moved-tokens"
    parent.mkdir()
    path = parent / "token"
    path.write_text("\n")
    real_replace = os.replace

    def race_replace(source, destination, **kwargs):
        parent.rename(moved)
        parent.mkdir()
        path.write_text("attacker-file\n")
        return real_replace(source, destination, **kwargs)

    monkeypatch.setattr(os, "replace", race_replace)
    out = io.StringIO()
    assert main(["token", "--file", str(path), "--if-missing", "--quiet"], out) == 2
    assert "token parent changed during replacement" in out.getvalue()
    assert path.read_text() == "attacker-file\n"
    # The held directory descriptor keeps the secret write in the original
    # directory, never in the attacker's replacement path.
    assert read_token(str(moved / "token"), io.StringIO())


def test_usb_links_flags_slow_ports(tmp_path):
    def dev(name, vid, pid, speed):
        d = tmp_path / name
        d.mkdir()
        (d / "idVendor").write_text(vid + "\n")
        (d / "idProduct").write_text(pid + "\n")
        (d / "speed").write_text(speed + "\n")

    dev("2-1", "2cf0", "5246", "480")  # bladeRF on USB 2
    dev("1-3", "1d50", "6089", "480")  # HackRF fine
    dev("1-4", "0bda", "2838", "12")  # RTL on a full-speed hub
    dev("1-5", "046d", "c52b", "12")  # a mouse: ignored
    (tmp_path / "usb1").mkdir()  # a root hub without ids
    text = doctor.usb_links(tmp_path)
    lines = text.splitlines()
    assert len(lines) == 3
    assert "bladeRF 1 (x40/x115) at port 2-1: 480 Mbit/s  WARN: on a USB 2 link" in text
    assert "HackRF One at port 1-3: 480 Mbit/s" in text and "1-3: 480 Mbit/s  WARN" not in text
    assert "RTL-SDR at port 1-4: 12 Mbit/s  WARN: slower" in text
    assert doctor.usb_links(tmp_path / "none") == "(no USB information in sysfs)"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert doctor.usb_links(empty) == "(no radio found on the USB bus)"


@pytest.mark.checkout
def test_clock_permissions_survive_later_companion_rules():
    root = Path(__file__).resolve().parents[2]
    rules = (root / "system/udev-60-sdr-box.rules").read_text()
    rows = [line for line in rules.splitlines() if 'ATTRS{idVendor}=="1dd2"' in line]
    modes = {}
    for line in rows:
        assert 'SUBSYSTEM=="hidraw"' in line and 'ENV{.SDR_BOX_CLOCK}="1"' in line
        assert 'GROUP:="plugdev"' in line and "uaccess" not in line
        products = re.search(r'ATTRS\{idProduct\}=="([^"]+)"', line)[1].split("|")
        for product in products:
            assert product not in modes
            modes[product] = re.search(r'MODE:="([0-7]+)"', line)[1]
    assert modes == dict.fromkeys(["2210", "2211"], "0660") | dict.fromkeys(
        ["2443", "2444", "226f"], "0640"
    )


@pytest.mark.checkout
def test_usb_ids_agree_with_the_udev_rule_and_the_scripts():
    """doctor's speed table, the udev rule and scripts/lib.sh know the same radios."""
    root = Path(__file__).resolve().parents[2]
    rules = (root / "system/udev-60-sdr-box.rules").read_text()
    udev = {
        (vid, pid)
        for vid, pid in re.findall(
            r'ATTR\{idVendor\}=="([0-9a-f]{4})", ATTR\{idProduct\}=="([0-9a-f]{4})", MODE', rules
        )
    }
    lib = (root / "scripts/lib.sh").read_text()
    scripts = {
        tuple(m.split(":")) for m in re.findall(r'^USB_\w+="([0-9a-f]{4}:[0-9a-f]{4})"', lib, re.M)
    }
    assert set(doctor.SDR_USB) == udev == scripts
    assert ("2cf0", "5250") in udev and ("0bda", "2832") in udev


def test_usb_links_names_the_driver_that_holds_a_radio(tmp_path):
    def dev(name, vid, pid, driver=None):
        d = tmp_path / name
        d.mkdir()
        (d / "idVendor").write_text(vid + "\n")
        (d / "idProduct").write_text(pid + "\n")
        (d / "speed").write_text("480\n")
        if driver:
            (d / f"{name}:1.0").mkdir()
            os.symlink(f"../../../../bus/usb/drivers/{driver}", d / f"{name}:1.0" / "driver")

    dev("1-1", "1d50", "60a1", "airspy")  # the in-kernel V4L2 driver grabbed the Airspy
    dev("1-2", "0bda", "2838", "usbfs")  # OpenWebRX+ has the RTL stick open
    dev("1-4", "1d50", "6089")  # HackRF free
    text = doctor.usb_links(tmp_path)
    assert "Airspy R2 at port 1-1: 480 Mbit/s  WARN: kernel driver 'airspy' holds it" in text
    assert "sudo modprobe -r airspy" in text
    assert "RTL-SDR at port 1-2: 480 Mbit/s  (open by a program" in text
    assert "HackRF One at port 1-4: 480 Mbit/s" in text and "1-4: 480 Mbit/s  " not in text


def test_report_includes_computed_sections():
    text = doctor.report(
        runner=lambda a, t: (0, ""),
        probes=[],
        files=[],
        computed=[("USB link per radio", lambda: "bladeRF x115 at port 2-1  WARN: slow")],
    )
    assert "## USB link per radio" in text and "- USB link per radio: warning" in text
