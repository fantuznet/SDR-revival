import io
import json
import subprocess
import threading
import time

import pytest
from helpers import py, wait_for
from sdrbox.leases import DeviceBusy, LeaseManager
from sdrbox.supervisor import MAX_CACHED_MESSAGE_BYTES, Job, Supervisor

from sdrbox import supervisor


@pytest.fixture
def sup():
    s = Supervisor(LeaseManager(), max_restarts=2, backoff=(0.05,))
    yield s
    s.stop_all()


def test_runs_and_collects_json(sup):
    job = sup.start(
        "ism",
        "rtlsdr:1",
        py(
            "import json,time\n"
            "print('starting', flush=True)\n"
            "print(json.dumps({'model':'Acurite','temp_C':4.5}), flush=True)\n"
            "time.sleep(30)"
        ),
    )
    assert wait_for(lambda: len(job.messages) == 1)
    assert job.state == "running" and job.pid
    assert job.messages[0]["model"] == "Acurite"
    assert "starting" in job.log
    assert sup.leases.holder("rtlsdr:1") == "ism"
    sup.stop("ism")
    assert job.state == "stopped" and sup.leases.holder("rtlsdr:1") is None


def test_message_history_has_entry_and_byte_budgets(sup):
    job = Job("messages", "device", None)
    payload = "x" * 20_000
    for i in range(200):
        line = json.dumps({"i": i, "payload": payload})
        sup._line(job, line)

    assert job._message_bytes <= MAX_CACHED_MESSAGE_BYTES
    assert len(job.messages) <= job.messages.maxlen
    assert job.messages[-1]["i"] == 199
    assert job.messages[0]["i"] > 0


def test_pipe_read_error_fails_cleanly_and_releases_lease(monkeypatch):
    class BrokenPipe:
        def read(self, _size):
            raise OSError("simulated pipe failure")

    class Process:
        pid = 12345
        stdout = BrokenPipe()

        @staticmethod
        def wait():
            return 0

    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *_a, **_kw: Process())
    monkeypatch.setattr(supervisor, "_signal_group", lambda *_a, **_kw: None)
    local = Supervisor(LeaseManager())
    job = local.start("broken", "device", ["decoder"], restart=False)

    assert wait_for(lambda: job.state == "failed")
    assert any("cannot read decoder output" in line for line in job.log)
    assert local.leases.holder("device") is None


def test_restarts_then_gives_up(sup):
    job = sup.start("crash", "rtlsdr:1", py("import sys; sys.exit(3)"))
    assert wait_for(lambda: job.state == "failed")
    assert job.restarts == 2 and job.exit_code == 3
    assert "gave up after 2 restarts" in job.log
    assert sup.leases.holder("rtlsdr:1") is None


def test_finite_job_finishes(sup):
    job = sup.start("rec", "airspy:1", py("print('done')"), restart=False)
    assert wait_for(lambda: job.state == "finished")
    assert job.restarts == 0 and sup.leases.holder("airspy:1") is None


def test_missing_program_fails(sup):
    job = sup.start("x", "d", ["/nonexistent/prog"], restart=False)
    assert wait_for(lambda: job.state == "failed")
    assert job.exit_code == 127 and "cannot start" in job.log[0]


def test_program_not_installed_is_not_restarted(sup):
    # Straight away: exec fails.
    job = sup.start("ships", "d1", ["/nonexistent/AIS-catcher", "-r"])
    assert wait_for(lambda: job.state == "failed")
    assert job.restarts == 0 and job.missing == "AIS-catcher"
    assert "AIS-catcher is not installed: not restarting" in job.log[-1]


def test_program_missing_inside_a_shell_pipeline_is_not_restarted(sup):
    # Inside a pipeline the shell runs, bash says "command not found".
    job = sup.start("adsb", "d2", ["bash", "-c", "no_such_prog_xyz -v; exit 1"])
    assert wait_for(lambda: job.state == "failed")
    assert job.restarts == 0 and job.missing == "no_such_prog_xyz"
    assert job.summary()["missing"] == "no_such_prog_xyz"


def test_not_found_only_from_a_shell():
    from sdrbox.supervisor import NOT_FOUND

    hits = {
        "bash: line 1: airspy_adsb: command not found": "airspy_adsb",
        "sh: 1: AIS-catcher: not found": "AIS-catcher",
        "/usr/bin/env: \u2018readsb\u2019: No such file or directory": "readsb",
        "env: 'rtl_433': No such file or directory": "rtl_433",
    }
    for line, prog in hits.items():
        assert NOT_FOUND.match(line).group(1) == prog, line
    for line in ("station ABC: not found", "cannot open /srv/x.wav: No such file or directory"):
        assert not NOT_FOUND.match(line), line


def test_held_job_and_busy_device(sup):
    job = sup.start("explore", "hackrf:1", None)
    assert job.state == "held"
    with pytest.raises(DeviceBusy):
        sup.start("other", "hackrf:1", py("pass"))
    sup.stop("explore")
    assert sup.leases.holder("hackrf:1") is None


def test_stop_kills_stubborn_process_group(sup):
    job = sup.start("stubborn", "d", ["sh", "-c", "trap '' TERM; sleep 30 & wait; sleep 30"])
    assert wait_for(lambda: job.state == "running")
    sup.stop("stubborn", timeout=0.3)
    assert job.state == "stopped"


def test_stop_right_after_start_kills_the_process():
    import time as _time

    sup = Supervisor(LeaseManager())
    for i in range(5):
        t0 = _time.time()
        sup.start(f"j{i}", "dev", py("import time; time.sleep(30)"))
        job = sup.stop(f"j{i}")
        assert _time.time() - t0 < 3 and job.state == "stopped"


def test_handover_retries_while_the_radio_is_still_busy(tmp_path):
    """A radio taken from another job can stay open a moment (or until
    OpenWebRX+ restarts): exits in that window do not use up restarts."""
    s = Supervisor(LeaseManager(), max_restarts=1, backoff=(0.05,), handover_retry=0.05)
    busy = tmp_path / "busy"
    busy.write_text("")
    script = (
        "import os, sys, time\n"
        f"if os.path.exists({str(busy)!r}): sys.exit(1)\n"
        "print('streaming', flush=True)\n"
        "time.sleep(30)"
    )
    try:
        job = s.start("acars", "hackrf:1", py(script), handover=30)
        assert wait_for(lambda: job.restarts >= 3)  # more than max_restarts, still trying
        assert job.state in ("restarting", "running")
        assert any("right after taking over the radio" in line for line in job.log)
        busy.unlink()  # the previous owner let go
        assert wait_for(lambda: "streaming" in job.log)
        assert job.state == "running" and job.streak == 0
    finally:
        s.stop_all()


def test_handover_does_not_rerun_a_finished_job(sup):
    job = sup.start("once", "hackrf:1", py("pass"), restart=False, handover=30)
    assert wait_for(lambda: job.state == "finished")
    assert job.restarts == 0


def test_without_handover_a_crash_still_gives_up(sup):
    job = sup.start("crash", "hackrf:1", py("import sys; sys.exit(1)"), handover=0)
    assert wait_for(lambda: job.state == "failed")


def test_late_release_of_a_failed_job_keeps_the_new_jobs_lease():
    """start(name) between the old thread marking the job failed and giving the
    lease back must not let the old thread free the new job's radio."""
    leases = LeaseManager()
    s = Supervisor(leases, backoff=(0.05,))
    restarted = []
    real_release = leases.release

    def release(device, owner, *lease):
        if not restarted:  # the old job thread, in its gap after state=failed
            assert s.get("ism").state == "failed"
            restarted.append(s.start("ism", "rtlsdr:1", None))  # held: no process
        return real_release(device, owner, *lease)

    leases.release = release
    try:
        old = s.start("ism", "rtlsdr:1", py("import sys; sys.exit(3)"), restart=False)
        assert wait_for(lambda: restarted and old.exit_code == 3)
        assert wait_for(lambda: not s._threads.get("ism") or not s._threads["ism"].is_alive())
        new = restarted[0]
        assert new is not old and new.state == "held"
        assert leases.holder("rtlsdr:1") == "ism"  # still held for the new job
        s.stop("ism")
        assert leases.holder("rtlsdr:1") is None
    finally:
        leases.release = real_release
        s.stop_all()


class _StuckProc:
    """Only the test can wake this process from an uninterruptible USB call."""

    def __init__(self, pid):
        self.pid = pid
        self.stdout = io.BytesIO()
        self.waiting = threading.Event()
        self.exited = threading.Event()

    def poll(self):
        return 0 if self.exited.is_set() else None

    def wait(self, timeout=None):
        if timeout is None:
            self.waiting.set()
            assert self.exited.wait(10)
        elif not self.exited.is_set():
            raise subprocess.TimeoutExpired("stuck", timeout)
        return 0


def test_stop_does_not_hang_on_a_process_that_ignores_sigkill(monkeypatch):
    first, second = _StuckProc(1), _StuckProc(2)
    children = iter((first, second))
    signals = []
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *_a, **_kw: next(children))
    monkeypatch.setattr(supervisor, "_signal_group", lambda proc, sig: signals.append(sig))
    leases = LeaseManager()
    s = Supervisor(leases, kill_wait=0.1)
    finishing, resume = threading.Event(), threading.Event()
    try:
        job = s.start("adsb", "rtlsdr:1", ["decoder"], restart=False)
        assert first.waiting.wait(2)
        worker = s._threads["adsb"]
        t0 = time.monotonic()
        assert s.stop("adsb", timeout=0.1) is job
        assert time.monotonic() - t0 < 2.0
        assert signals == [supervisor.signal.SIGTERM, supervisor.oscompat.SIGKILL]
        assert any("did not exit" in line and "SIGKILL" in line for line in job.log)
        assert job.state == "stopping" and job.pid == first.pid
        assert s.active_on("rtlsdr:1") == [job]
        assert leases.holder("rtlsdr:1") == "adsb"
        s.stop_all(timeout=0.1)
        for name in ("adsb", "other"):
            with pytest.raises(DeviceBusy):
                s.start(name, "rtlsdr:1", ["decoder"])
        assert s._procs["adsb"] is first and leases.holds("rtlsdr:1") == 1

        # As soon as the process exits a replacement can start, even if the
        # old worker has not finished its own final lease cleanup.
        release = leases.release

        def pause_release(device, owner, lease):
            if lease is job.lease:
                finishing.set()
                assert resume.wait(5)
            return release(device, owner, lease)

        monkeypatch.setattr(leases, "release", pause_release)
        first.exited.set()
        assert finishing.wait(2)
        assert job.state == "stopped" and job.pid is None
        assert "adsb" not in s._procs
        new = s.start("adsb", "rtlsdr:1", ["decoder"], restart=False)
        assert second.waiting.wait(2)
        resume.set()
        worker.join(2)
        assert not worker.is_alive() and leases.holds("rtlsdr:1") == 1
        assert new is not job and s._procs["adsb"] is second
    finally:
        resume.set()
        first.exited.set()
        second.exited.set()
        s.stop_all()
    assert not leases.all()


def test_late_stop_blocks_controller_handover_and_survives_reload(monkeypatch, example_config_path):
    from dataclasses import replace

    from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
    from sdrbox.manager import Manager

    from sdrbox import config, health

    m = Manager(config.load(example_config_path), SimulatedBackend(DEMO_DEVICES))
    proc = _StuckProc(1)
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *_a, **_kw: proc)
    monkeypatch.setattr(supervisor, "_signal_group", lambda *_a: None)
    events = []
    m.subscribe("stopped", lambda station: events.append(station))
    key = m.device_key("nesdr")
    try:
        m.supervisor.start("ism", key, ["decoder"])
        assert proc.waiting.wait(2)
        worker = m.supervisor._threads["ism"]
        with pytest.raises(DeviceBusy):
            m.stop_station("ism")
        with pytest.raises(DeviceBusy):
            m.free_device("nesdr")
        with pytest.raises(DeviceBusy):
            m.start_station("airband")
        stations = {n: st for n, st in m.config.stations.items() if n != "ism"}
        assert "error:" in m.reload(replace(m.config, stations=stations))["ism"]
        assert events == [] and m.leases.holder(key) == "ism"
        assert any(r.status == "WARN" and "ism still stopping" in r.detail for r in health.check(m))
        proc.exited.set()
        worker.join(2)
        assert events == ["ism"] and m.leases.holder(key) is None
        assert m.start_station("airband").state == "held"
    finally:
        proc.exited.set()
        m.shutdown()


def test_stop_while_process_is_still_starting(monkeypatch, sup):
    starting = threading.Event()
    ready = threading.Event()
    proc = _StuckProc(1)
    signals = []

    def spawn(*args, **kwargs):
        starting.set()
        assert ready.wait(5)
        return proc

    monkeypatch.setattr(supervisor.subprocess, "Popen", spawn)
    monkeypatch.setattr(supervisor, "_signal_group", lambda proc, sig: signals.append(sig))
    sup.kill_wait = 0.01
    try:
        job = sup.start("adsb", "rtl", ["decoder"])
        assert starting.wait(2)
        worker = sup._threads["adsb"]
        sup.stop("adsb", timeout=0.01)
        assert job.state == "stopping" and sup.leases.holder("rtl") == "adsb"
        ready.set()
        assert proc.waiting.wait(2)
        assert signals == [supervisor.oscompat.SIGKILL]
        assert job.state == "stopping" and sup.leases.holder("rtl") == "adsb"
        proc.exited.set()
        worker.join(2)
        assert job.state == "stopped" and not sup.leases.all()
    finally:
        ready.set()
        proc.exited.set()


def test_stop_all_signals_every_job_before_waiting():
    s = Supervisor(LeaseManager(), kill_wait=1.0)
    stubborn = py(
        "import signal,time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)"
    )
    jobs = [s.start(f"job{i}", f"rtlsdr:{i}", stubborn) for i in range(4)]
    assert wait_for(lambda: all("ready" in j.log for j in jobs))
    t0 = time.monotonic()
    s.stop_all(timeout=0.5)
    took = time.monotonic() - t0
    # One after another this took 4 x (0.5 s TERM grace + kill); together it is one grace.
    assert took < 1.8, took
    assert all(j.state == "stopped" for j in jobs)
    assert not s.leases.all()
