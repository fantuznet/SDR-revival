"""sdrdsp is started without env.exe in front of it on Windows.

Found with a real RTL-SDR: closing the live spectrum ended env.exe, sdrdsp
behind it kept receiving, and every station then said the radio was held.
"""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from helpers import wait_for

from sdrbox import bench, oscompat, processio, txconsole, workbench
from sdrbox import spectrum as sp

ROOT = r"C:\Radio tools\SDR"
SDRDSP = [ROOT + r"\python.exe", "-m", "sdrdsp", "spectrum", "--simulate"]
WRAPPED = ["env", f"PYTHONPATH={ROOT}", *SDRDSP]


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setenv("SDRDSP_ACCEL", "cpu")
    monkeypatch.setenv("PYTHONPATH", "ours")


class Started(Exception):
    """Raised by the stand-in for Popen, which only notes what it was given."""


@pytest.fixture
def popen():
    def start(argv, **kw):
        start.argv, start.env = argv, kw["env"]
        assert "stdin" in kw  # never the window the dashboard runs in
        raise Started

    return start


def test_env_goes_and_its_path_stays(windows):
    argv, env = oscompat.direct(WRAPPED)
    assert argv == SDRDSP
    assert env["PYTHONPATH"] == ROOT and env["SDRDSP_ACCEL"] == "cpu"
    argv, env = oscompat.direct(WRAPPED, {"A": "1", "PYTHONPATH": "theirs"})
    assert argv == SDRDSP and env == {"A": "1", "PYTHONPATH": ROOT}
    for other in (["sh", "-c", "a | b"], ["env", "X=1", *SDRDSP], ["env"], ["rtl_433"], []):
        assert oscompat.direct(other) == (other, None)
        assert oscompat.direct(tuple(other), {"A": "1"}) == (other, {"A": "1"})


def test_linux_keeps_env(monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", False)
    assert oscompat.direct(WRAPPED) == (WRAPPED, None)
    assert oscompat.direct(WRAPPED, {"A": "1"}) == (WRAPPED, {"A": "1"})


def _spectrum(popen, _monkeypatch):
    sp.Feed("device:rtl", WRAPPED, {}, popen, lambda feed: None)


def _bounded_run(popen, _monkeypatch):
    processio.bounded_run(WRAPPED, 5, popen=popen, stdout_limit=10, stderr_limit=10)


def _bench(popen, monkeypatch):
    monkeypatch.setattr(bench.subprocess, "Popen", popen)
    bench.run(WRAPPED, 5)


def _replay(popen, _monkeypatch):
    replays = workbench.Replays(SimpleNamespace(), SimpleNamespace(), popen)
    replays._run(1, "aprs", WRAPPED, "sdrdsp", {})


def _tx_control(popen, _monkeypatch):
    slots = SimpleNamespace(acquire=lambda **_: True, release=lambda: None)
    console = SimpleNamespace(control_popen=popen, _control_slots=slots, _place=lambda: None)
    console._direct = lambda argv: txconsole.TxConsole._direct(console, argv)
    txconsole.TxConsole._control(console, WRAPPED, None, 5)


@pytest.mark.parametrize("start", [_spectrum, _bounded_run, _bench, _replay, _tx_control])
def test_every_start_of_sdrdsp_leaves_env_out(windows, popen, monkeypatch, start):
    with pytest.raises(Started):
        start(popen, monkeypatch)
    assert popen.argv == SDRDSP and popen.env["PYTHONPATH"] == ROOT


ROWS = """
import json, sys, time
print(json.dumps({"type": "start"}), flush=True)
while True:
    print(json.dumps({"type": "row"}), flush=True)
    with open("alive", "a") as f:
        f.write(".")
    time.sleep(0.05)
"""


def test_closing_the_live_spectrum_ends_the_program_that_has_the_radio(tmp_path, monkeypatch):
    """With real processes: Windows went wrong only with a real env.exe."""
    monkeypatch.chdir(tmp_path)  # `python -m` looks in the current folder first
    Path("sdrdsp").mkdir()
    Path("sdrdsp", "__init__.py").touch()
    Path("sdrdsp", "__main__.py").write_text(ROWS)
    argv = ["env", f"PYTHONPATH={tmp_path}", sys.executable, "-m", "sdrdsp", "spectrum"]
    feed = sp.Feed("device:rtl", argv, {}, subprocess.Popen, lambda feed: None)
    alive = tmp_path / "alive"
    try:
        assert wait_for(lambda: feed.rows > 2 and alive.exists(), timeout=20), feed.done
    finally:
        feed.stop("closed")
    size = alive.stat().st_size
    assert not wait_for(lambda: alive.stat().st_size > size, timeout=1)
