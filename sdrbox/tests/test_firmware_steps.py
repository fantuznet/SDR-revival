"""Flash steps against a fake `bladeRF-cli` process, through the real runner.

The fake (fake_bladerf_cli.py) writes the log volume of the real tool. These
tests are about software behaviour only: no radio was flashed.
"""

import io
import re
import stat
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fake_bladerf_cli import SERIAL, image
from helpers import py, wait_for
from test_firmware_bladerf import args, catalogue, info  # noqa: F401

from sdrbox import firmware as fw
from sdrbox import firmware_steps, oscompat, processio


@pytest.fixture
def cli(catalogue, monkeypatch, tmp_path):  # noqa: F811
    """The fake bladeRF-cli first in PATH, and a log of the flash operations it finished."""
    if oscompat.WINDOWS:
        pytest.skip("the fake tool is a script with a #! line")
    tools = tmp_path / "bin"
    tools.mkdir()
    tool = tools / "bladeRF-cli"
    fake = Path(__file__).with_name("fake_bladerf_cli.py")
    tool.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n')
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "flash.log"
    log.touch()
    radio = tmp_path / "info.txt"
    radio.write_text(info(fw_version="2.4.0", fpga="0.6.0", speed="Hi-Speed"))
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")
    monkeypatch.setenv("FAKE_BLADERF_LOG", str(log))
    monkeypatch.setenv("FAKE_BLADERF_INFO", str(radio))
    backups = tmp_path / "bk"
    return SimpleNamespace(
        fetch=catalogue.fetch,
        radio=radio,
        backups=backups,
        finished=lambda: log.read_text().splitlines(),
        args=lambda **kw: args(**{"confirm": SERIAL[-4:], "backup_dir": str(backups), **kw}),
    )


def flash(cli, **kw):
    out = io.StringIO()
    return fw.cmd_flash(cli.args(**kw), out, fetcher=cli.fetch), out.getvalue()


def test_flash_survives_more_log_than_the_capture_limit(cli):
    code, text = flash(cli)
    assert code == 0, text[-2000:]
    assert cli.finished() == ["backup cal", "backup fpga115", "-L hostedx115.rbf"]
    found = fw.list_backups(cli.backups)
    assert [note["region"] for _, note in found] == ["cal", "fpga115"]
    assert "exceeded" not in text


def test_old_fx3_firmware_stops_the_fpga_write_before_any_step(cli):
    cli.radio.write_text(info(fw_version="2.2.0", fpga="0.6.0", speed="Hi-Speed"))
    code, text = flash(cli)
    assert code == 1 and "sdrbox firmware flash bladerf-fx3" in text
    assert cli.finished() == [] and not cli.backups.exists()
    code, text = flash(cli, target="bladerf-fx3")
    assert code == 0 and "erase-autoload" in text
    assert cli.finished() == ["backup cal", "backup fw", "-f f240.img"]


def test_long_steps_show_progress_instead_of_every_page(cli):
    _, text = flash(cli)
    backup, write = text.split("fpga115.bin fpga115'\n")[-1].split("-L ")[:2]
    tens = [f"  reading flash: {p}%" for p in range(0, 101, 10)]
    assert [line for line in backup.splitlines() if "reading flash" in line] == tens
    phases = [line.split(":")[0].strip() for line in write.splitlines() if "flash: 0%" in line]
    assert phases == ["erasing flash", "writing flash", "reading flash"]
    assert len(text.splitlines()) < 120 and "Done writing 13952 pages" in text


@pytest.mark.parametrize(
    "fault, why",
    [
        ("read-error", "not read to the end"),
        ("no-file", "File or device I/O failure|Failed to write image file"),
        ("truncated", "incomplete"),
    ],
)
def test_no_write_without_a_good_backup(cli, monkeypatch, fault, why):
    """bladeRF-cli exits 0 in all three cases."""
    monkeypatch.setenv("FAKE_BLADERF", fault)
    code, text = flash(cli)
    assert code == 1 and "Nothing was written to the radio" in text
    assert re.search(why, text.split("error: ")[-1]), text[-600:]
    assert not any(line.startswith("-L") for line in cli.finished())
    assert [note["region"] for _, note in fw.list_backups(cli.backups)] == ["cal"]
    assert len(list(cli.backups.glob("*.incomplete"))) == (0 if fault == "no-file" else 1)


def test_write_reports_the_tool_result(cli, monkeypatch):
    monkeypatch.setenv("FAKE_BLADERF", "write-error")
    code, text = flash(cli, no_backup=True)
    assert code == 1 and "bladeRF-cli: exit 255" in text and "is not bricked" in text


def test_restore_reads_the_error_behind_exit_0(cli, monkeypatch):
    flash(cli)
    backup = next(cli.backups.glob("*fpga115.bin"))
    out = io.StringIO()
    assert fw.cmd_restore(cli.args(backup=str(backup)), out) == 0, out.getvalue()
    assert cli.finished()[-1] == "restore"
    monkeypatch.setenv("FAKE_BLADERF", "restore-error")
    out = io.StringIO()
    assert fw.cmd_restore(cli.args(backup=str(backup)), out) == 1
    assert "Checksum mismatch" in out.getvalue() and "Written." not in out.getvalue()


def test_backups_left_by_an_earlier_failed_run(cli):
    """Before this fix the .bin stayed without its .json note."""
    cli.backups.mkdir()
    good = cli.backups / "bladerf-1-fpga115.bin"
    cut = cli.backups / "bladerf-2-fpga115.bin"
    good.write_bytes(image("fpga115"))
    cut.write_bytes(image("fpga115")[:5000])
    (cli.backups / "hackrf-3.bin").write_bytes(b"X")
    out = io.StringIO()
    fw.cmd_backups(cli.args(), out)
    lines = out.getvalue().splitlines()
    assert f"fpga115 region of serial {SERIAL}, intact: restore needs --sha256" in lines[1]
    assert "incomplete bladeRF flash image" in lines[3]
    assert lines[5].strip() == "no .json note: restore needs --sha256"
    out = io.StringIO()
    digest = fw.sha256(cut.read_bytes())
    assert fw.cmd_restore(cli.args(backup=str(cut), kind="bladerf", sha256=digest), out) == 1
    assert "incomplete" in out.getvalue() and cli.finished() == []


def test_hackrf_backup_that_fails_stops_the_write(tmp_path):
    target = fw.TARGETS["hackrf"]
    calls = []

    def runner(argv, timeout):
        calls.append(argv)
        Path(argv[-1]).write_bytes(b"HALF")
        return 1, "hackrf_spiflash_read() failed: Pipe error (-1000)"

    img = fw.Image(target, tmp_path / "x.bin", "0" * 64, "test", ["--sha256"])
    radio = fw.Radio(kind="hackrf", serial="0" * 32)
    out = io.StringIO()
    a = args(confirm="0000", backup_dir=str(tmp_path))
    assert fw._write(a, out, runner, None, target, radio, img, [], "t") == 1
    assert len(calls) == 1 and "-r" in calls[0]
    assert "Nothing was written" in out.getvalue() and fw.list_backups(tmp_path) == []


def test_a_stalled_terminal_does_not_hold_up_the_tool(tmp_path, monkeypatch):
    """Ctrl-S or a dead SSH link: the tool finishes while nothing can be printed."""
    marker = tmp_path / "written"
    release = threading.Event()

    class Stalled(io.StringIO):
        def write(self, text):
            assert release.wait(20)
            return super().write(text)

    code = (
        "import sys, pathlib\n"
        "sys.stderr.write('a log line of the vendor tool\\n' * 60000)\n"
        "sys.stderr.flush()\n"
        f"pathlib.Path({str(marker)!r}).touch()\n"
    )
    out = Stalled()
    result = []
    step = threading.Thread(
        target=lambda: result.append(firmware_steps.run_live(py(code), 20, out)), daemon=True
    )
    step.start()
    assert wait_for(marker.exists, timeout=15)
    release.set()
    step.join(20)
    ((status, text),) = result
    assert status == 0 and len(text) <= processio.CONTROL_STDERR_MAX
    assert re.search(r"\(\d+ log lines not shown\)", out.getvalue())


def test_live_step_reports_timeout_missing_tool_and_broken_output():
    out = io.StringIO()
    assert firmware_steps.run_live(py("import time; time.sleep(20)"), 0.3, out)[0] == 124
    assert "timed out" in out.getvalue()
    out = io.StringIO()
    assert firmware_steps.run_live(["no-such-tool-sdrbox"], 1, out)[0] == 127
    assert "not installed" in out.getvalue()
    out.close()  # like `sdrbox firmware flash ... | head`
    log = firmware_steps.StepLog(out)
    log.feed("stderr", b"x" * 40000 + b"\nend")
    log.close()


def test_overflow_is_only_waived_for_a_child_that_may_finish():
    with pytest.raises(ValueError, match="needs finish_on_overflow"):
        processio.bounded_run(py("pass"), 5, stdout_limit=1, stderr_limit=1, overflow_error=False)
