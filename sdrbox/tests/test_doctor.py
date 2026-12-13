import io

from sdrbox.cli import main, read_token
from sdrbox.doctor import Probe

from sdrbox import doctor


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
    assert "## Echo" in text and "5 devices" in text
    out = io.StringIO()
    assert main(["--config", str(example_config_path), "doctor", "--stdout"], out) == 0
    assert "## Echo" in out.getvalue()


def test_token_command_and_reading(tmp_path):
    out = io.StringIO()
    path = tmp_path / "token"
    assert main(["token", "--file", str(path), "--group", "no-such-group-xyz"], out) == 0
    value = path.read_text().strip()
    assert len(value) >= 30 and value in out.getvalue()
    assert oct(path.stat().st_mode & 0o777) == "0o640"
    assert read_token(str(path), io.StringIO()) == value
    assert read_token(str(tmp_path / "absent"), io.StringIO()) is None
    (tmp_path / "empty").write_text("\n")
    assert read_token(str(tmp_path / "empty"), io.StringIO()) is None
    assert read_token(None, io.StringIO()) is None
