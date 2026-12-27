"""Stopping a station on Windows: the program that has the radio must go too.

Found with a real RTL-SDR: `sdrbox gain launch` went at the Ctrl-Break, rtl_433
behind it took that as "next frequency" and kept the radio.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from helpers import py, wait_for
from sdrbox.leases import LeaseManager
from sdrbox.supervisor import Supervisor

from sdrbox import oscompat, wintree

windows = pytest.mark.skipif(os.name != "nt", reason="job objects are Windows'")

# A program that starts another one and waits for it, as `gain launch` does.
LAUNCH = "import subprocess, sys; sys.exit(subprocess.call([sys.executable, '-u', '-c', {!r}]))"
DEAF = (  # what rtl_433 does with a Ctrl-Break
    "import signal, time\n"
    "signal.signal(signal.SIGBREAK, lambda *a: print('next frequency', flush=True))\n"
    "print('receiving', flush=True)\n"
    "while True: time.sleep(0.1)\n"
)
TIDY = (  # what sdrdsp does with it
    "import signal, sys, time\n"
    "def bye(*a): time.sleep(0.3); print('closed the radio', flush=True); sys.exit(0)\n"
    "signal.signal(signal.SIGBREAK, bye)\n"
    "print('receiving', flush=True)\n"
    "while True: time.sleep(0.1)\n"
)


@pytest.fixture
def sup():
    s = Supervisor(LeaseManager(), max_restarts=2, backoff=(0.05,))
    yield s
    s.stop_all()


def running(sup, child):
    job = sup.start("ism", "rtlsdr:1", py(LAUNCH.format(child)))
    assert wait_for(lambda: "receiving" in job.log, timeout=20), list(job.log)
    return job


@windows
def test_a_program_that_ignores_the_stop_goes_with_its_station(sup):
    job = running(sup, DEAF)
    tree = job._tree
    assert tree.running() >= 2
    began = time.monotonic()
    sup.stop("ism")
    assert job.state == "stopped" and sup.leases.holder("rtlsdr:1") is None
    assert tree.running() == 0 and time.monotonic() - began < 6
    # and the radio is free for the next station
    assert running(sup, TIDY).state == "running"


@windows
def test_a_program_that_closes_its_radio_gets_the_time_for_it(sup):
    job = running(sup, TIDY)
    sup.stop("ism")
    assert job.state == "stopped" and "closed the radio" in job.log


@windows
def test_what_a_dead_leader_left_behind_is_stopped(sup):
    job = running(sup, DEAF)
    subprocess.run(["taskkill", "/F", "/PID", str(job.pid)], check=True, capture_output=True)
    assert wait_for(lambda: sup._procs["ism"].poll() is not None)
    sup.stop("ism")
    assert job.state == "stopped" and sup.leases.holder("rtlsdr:1") is None


@windows
def test_stations_go_when_sdrbox_itself_is_ended():
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.DEVNULL
    )
    tree = wintree.around(child)
    assert tree.running() >= 1
    tree._api.CloseHandle(tree._handle)  # what Windows does with every handle of a dead process
    tree._handle = None
    assert child.wait(10) is not None


# Runs in a window of its own. Its input mode decides whether Ctrl-C is a signal.
WINDOW = """
import ctypes, json, msvcrt, os, shlex, subprocess, sys
from sdrbox.leases import LeaseManager
from sdrbox.supervisor import Supervisor
from sdrbox import oscompat, wintree
from helpers import wait_for

kernel32 = ctypes.WinDLL("kernel32")
window = ctypes.c_void_p(msvcrt.get_osfhandle(os.open("CONIN$", os.O_RDWR)))

def mode():
    value = ctypes.c_ulong()
    assert kernel32.GetConsoleMode(window, ctypes.byref(value))
    return value.value

radio = shlex.join([sys.executable, "-u", "-c", "import time; print(1); time.sleep(60)"])
station = ["sh", "-c", f"echo receiving; {radio} | (cd / && exec cat)"]
before = mode()

# The old way: the station's shell has the window as its input.
proc = subprocess.Popen(station, stdout=subprocess.PIPE, **oscompat.GROUP)
tree = wintree.around(proc)
assert proc.stdout.readline().split() == [b"receiving"] and proc.stdout.readline()
tree.close()
proc.wait(10)
old_way = mode()
kernel32.SetConsoleMode(window, before)

sup = Supervisor(LeaseManager())
job = sup.start("aprs", "rtlsdr:1", station)
assert wait_for(lambda: len(job.log) >= 2, timeout=20), list(job.log)
running = mode()
sup.stop("aprs")
json.dump([before, old_way, running, mode()], open(sys.argv[1], "w"))
"""


@windows
def test_ctrl_c_still_works_after_a_station_with_a_shell(tmp_path):
    """After an APRS station the dashboard's window took Ctrl-C for a plain key."""
    if shutil.which("sh") is None:
        pytest.skip("no sh here")
    out, log = tmp_path / "modes.json", tmp_path / "log"
    hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)
    argv = [sys.executable, "-c", f"import sys; sys.stderr = open({str(log)!r}, 'w')\n{WINDOW}"]
    subprocess.run(
        [*argv, str(out)],
        cwd=Path(__file__).parent,
        startupinfo=hidden,
        creationflags=subprocess.CREATE_NEW_CONSOLE,
        timeout=90,
    )
    assert out.exists(), log.read_text()
    before, old_way, running, after = json.loads(out.read_text())
    assert before & 1 and running == before and after == before, (before, old_way, running, after)
    if old_way == before:
        pytest.skip(f"this sh leaves the window's input alone ({before:#x})")


@pytest.mark.skipif(os.name == "nt", reason="Linux has process groups")
def test_no_job_object_on_linux():
    proc = subprocess.Popen(["true"])
    assert wintree.around(proc) is None
    proc.wait()


class FakeTree:
    def __init__(self, polls):
        self.polls, self.killed = polls, False

    def running(self):
        self.polls -= 1
        return max(self.polls, 0)

    def kill(self):
        self.killed = True
        return True


def test_the_wait_ends_early_and_what_stays_is_killed():
    quick, stuck = FakeTree(2), FakeTree(10**6)
    began = time.monotonic()
    wintree.end([quick, None], grace=5)
    assert time.monotonic() - began < 2
    wintree.end([quick, stuck], grace=0.2)
    assert stuck.killed and time.monotonic() - began < 3


def test_the_dashboard_ends_with_0_after_ctrl_break(monkeypatch):
    """Its web server raises the signal again when everything is closed. That ended
    Python with 3, which `sdrbox serve` in a script takes for a crash."""
    import uvicorn
    import uvicorn.server

    brk = getattr(signal, "SIGBREAK", None) or signal.SIGUSR1
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setattr(signal, "SIGBREAK", brk, raising=False)
    monkeypatch.setattr(uvicorn.server, "HANDLED_SIGNALS", (brk,))
    before = signal.getsignal(brk)
    try:
        oscompat.end_well_on_break()
        server = uvicorn.Server(uvicorn.Config(None))
        with pytest.raises(SystemExit) as end, server.capture_signals():
            signal.raise_signal(brk)
            assert server.should_exit  # it still closes first
        assert end.value.code == 0
    finally:
        signal.signal(brk, before)
