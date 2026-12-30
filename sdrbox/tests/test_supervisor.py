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


# -- one program that hangs must not hold up the others -------------------------------


NOBODY = 2**22 + 1  # above the highest process number that Linux gives
SLEEP = py("import time; time.sleep(60)")
STUBBORN = py(
    "import signal,time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "print('ready', flush=True)\n"
    "time.sleep(60)"
)


@pytest.fixture
def wedged(monkeypatch):
    """The program "wedged" hangs in the kernel until the test lets it go; others are real."""
    proc = _StuckProc(NOBODY)
    popen, signal_group = subprocess.Popen, supervisor._signal_group
    monkeypatch.setattr(
        supervisor.subprocess,
        "Popen",
        lambda argv, **kw: proc if "wedged" in argv else popen(argv, **kw),
    )
    monkeypatch.setattr(
        supervisor, "_signal_group", lambda p, sig: None if p is proc else signal_group(p, sig)
    )
    yield proc
    proc.exited.set()


def test_stopping_everything_gets_past_what_does_not_stop(sup, wedged):
    sup.kill_wait = 0.1
    stuck = sup.start("stuck", "d0", ["wedged"])
    held = sup.start("held", "d1", None)
    done = sup.start("done", "d2", py("pass"), restart=False)
    crashed = sup.start("crashed", "d3", py("raise SystemExit(3)"), restart=False)
    hard = sup.start("hard", "d4", STUBBORN)
    last = sup.start("last", "d5", SLEEP)
    assert wait_for(lambda: "ready" in hard.log and last.state == "running")
    assert wait_for(lambda: (done.state, crashed.state) == ("finished", "failed"))
    began = time.monotonic()
    sup.stop_all(timeout=0.3)
    assert time.monotonic() - began < 8  # one grace for all; the wedged one is not waited out
    assert stuck.state == "stopping" and sup.leases.all().keys() == {"d0"}
    assert [job.state for job in (held, hard, last)] == ["stopped"] * 3
    # What had ended by itself keeps saying how.
    assert (done.state, crashed.state) == ("finished", "failed")
    # It is still there when the others run again, and stopping them works as before.
    again = sup.start("last", "d5", SLEEP)
    assert wait_for(lambda: again.state == "running")
    assert set(sup._stop_many(["nobody", "stuck", "last"], 0.3)) == {"stuck", "last"}
    assert again.state == "stopped" and sup.leases.all().keys() == {"d0"}
    wedged.exited.set()
    assert wait_for(lambda: stuck.state == "stopped" and not sup.leases.all())


def test_a_radio_that_is_not_free_yet_is_named(sup, wedged):
    """Before a handover and at a start: who has it, not just "busy"."""
    sup.kill_wait = 0.05
    sup.start("stuck", "d0", ["wedged"])
    assert wedged.waiting.wait(5)
    sup.stop("stuck", timeout=0.05)
    freed = []
    for ask in (
        lambda: sup.check_capacity("stuck", "d1"),
        lambda: sup.start("stuck", "d1", SLEEP),
        lambda: sup.stop("stuck", timeout=0.05, on_late_stop=freed.append),
    ):
        with pytest.raises(DeviceBusy) as exc:
            ask()
        assert (exc.value.device, exc.value.holder) == ("d0", "stuck")
    assert freed == []
    wedged.exited.set()
    assert wait_for(lambda: [job.name for job in freed] == ["stuck"])


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_program_whose_reader_died_can_still_be_stopped(wedged):
    """Whatever ends the thread that reads a program, the radio is not given
    away while the program runs, and a stop still reaches it."""

    def broken(job, line):
        raise RuntimeError("listener")

    s = Supervisor(LeaseManager(), kill_wait=0.05)
    s.on_line = broken
    wedged.stdout = io.BytesIO(b"hello\n")
    try:
        job = s.start("a", "d", ["wedged"])
        assert wait_for(lambda: any("decoder stopped" in line for line in job.log))
        assert s.leases.holder("d") == "a"
        other = s.start("b", "e", SLEEP)
        s.stop_all(timeout=0.05)
        assert job.state == "stopping" and s.leases.holder("d") == "a"
        assert other.state == "stopped" and not s.leases.holder("e")
    finally:
        wedged.exited.set()
        s.stop_all()


# -- how a program ended ----------------------------------------------------------------


class _Ends:
    """A program that is over with exit code 0 as soon as somebody asks."""

    pid = NOBODY

    def __init__(self, stdout, running=False):
        self.stdout, self.running = stdout, running

    def poll(self):
        return None if self.running else 0

    def wait(self, timeout=None):
        return 0


@pytest.fixture
def ends(monkeypatch):
    """Runs one such program: its job, and the signals it got."""

    def run(output, running=False, stopping=False, **options):
        class Pipe(io.BytesIO):
            def read(self, size=-1):
                if stopping:
                    s._stops["x"].set()  # stop() has been called, just now
                if output is None:
                    raise OSError("gone")
                return super().read(size)

        proc, got = _Ends(Pipe(output or b""), running), []
        monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *_a, **_kw: proc)
        monkeypatch.setattr(supervisor, "_signal_group", lambda p, sig: got.append((p, sig)))
        s = Supervisor(LeaseManager())
        job = s.start("x", "d", ["decoder"], restart=False, **options)
        assert wait_for(lambda: not s.leases.all())
        assert all(p is proc for p, _ in got)
        return job, [sig for _, sig in got]

    return run


def test_output_that_cannot_be_read_ends_the_program(ends):
    job, signals = ends(None)
    assert job.state == "failed" and job.exit_code == 1
    assert "cannot read decoder output: gone; decoder stopped" in job.log
    assert signals == [supervisor.oscompat.SIGKILL]


def test_output_without_end_is_a_failure_whatever_the_exit_code(ends):
    job, signals = ends(b"x" * (supervisor.MAX_OUTPUT_LINE_BYTES + 1))
    assert job.state == "failed" and job.exit_code == 1
    assert signals == [supervisor.oscompat.SIGKILL]
    assert job.log[-1].endswith("; decoder stopped")


@pytest.mark.parametrize("running", [False, True])
def test_a_stall_is_a_failure_whatever_the_exit_code(ends, running):
    from sdrbox import flowhealth

    watch = flowhealth.Watch(0)
    job, signals = ends(b"noise\n", running, flow_watch=watch)
    assert job.state == "failed" and job.exit_code == 1
    assert job.stall_error and job.stalls == 1 and "stalled decoder stopped" in job.log[-1]
    assert signals == [supervisor.oscompat.SIGKILL]


@pytest.mark.parametrize("running", [False, True])
def test_a_stop_by_hand_is_no_stall(ends, running):
    """The deadline passes while the program is being stopped: it is ended, not blamed."""
    from sdrbox import flowhealth

    watch = flowhealth.Watch(0)
    job, signals = ends(b"noise\n", running, stopping=True, flow_watch=watch)
    assert job.state == "stopped" and job.stalls == 0 and not job.stall_error
    assert signals == ([supervisor.oscompat.SIGKILL] if running else [])


def test_restarts_wait_longer_each_time(sup):
    s = Supervisor(LeaseManager(), max_restarts=3, backoff=(0.01, 0.02))
    job = s.start("crash", "d", py("raise SystemExit(3)"))
    assert wait_for(lambda: job.state == "failed")
    assert [line for line in job.log if "restart " in line] == [
        "exited with 3; restart 1 in 0.01s",
        "exited with 3; restart 2 in 0.02s",
        "exited with 3; restart 3 in 0.02s",
    ]
    # Waiting for the next try it still has the radio, and a stop ends the waiting.
    sup.backoff = (60,)
    job = sup.start("crash", "d", py("raise SystemExit(3)"))
    assert wait_for(lambda: job.state == "restarting")
    assert sup.start("crash", "d", SLEEP) is job and sup.leases.holds("d") == 1
    sup.stop("crash")
    assert job.state == "stopped" and not sup.leases.all()


def test_a_program_that_ran_well_gets_all_its_restarts_again():
    s = Supervisor(LeaseManager(), max_restarts=1, backoff=(0.01,), stable_after=0.0)
    try:
        job = s.start("a", "d", py("raise SystemExit(3)"))
        assert wait_for(lambda: job.restarts >= 3), list(job.log)
    finally:
        s.stop_all()


def test_handover_counts_each_try(tmp_path):
    s = Supervisor(LeaseManager(), handover_retry=0.01)
    count = tmp_path / "count"
    script = (
        "import pathlib, sys\n"
        f"p = pathlib.Path({str(count)!r})\n"
        "n = int(p.read_text()) if p.exists() else 0\n"
        "p.write_text(str(n + 1))\n"
        "sys.exit(n < 2)"
    )
    job = s.start("a", "d", py(script), restart=False, handover=0.9)
    job.handover_until += 60  # a slow machine: only the count matters here
    assert wait_for(lambda: job.state == "finished")
    assert job.restarts == 2 and count.read_text() == "3"


def test_a_station_whose_limits_cannot_be_set_does_not_run(sup, monkeypatch):
    from sdrbox import stationlimits

    def refuse(self, argv):
        raise stationlimits.LimitError("no memory limit here")

    monkeypatch.setattr(stationlimits.Scope, "wrap", refuse)
    job = sup.start("a", "d", SLEEP, limits={"memory_mb": 100})
    assert wait_for(lambda: job.state == "failed" and not sup.leases.all())
    assert "no memory limit here" in job.log
    assert job.limit_error and not job.restart and job.restarts == 0
    assert job.exit_code == stationlimits.LIMIT_FAILURE


def test_no_thread_left_for_a_program(sup, monkeypatch):
    def refuse(self):
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as m:
        m.setattr(threading.Thread, "start", refuse)
        with pytest.raises(RuntimeError, match="new thread"):
            sup.start("a", "d", SLEEP)
    assert sup.get("a").state == "failed" and not sup.leases.all()
    job = sup.start("a", "d", SLEEP)  # and the next time there is one
    assert wait_for(lambda: job.state == "running")
    assert sup._threads["a"].daemon  # it does not keep sdrbox from ending


def test_a_program_gets_no_keyboard(sup):
    """A decoder that asks something reads "nobody there" instead of waiting for ever."""
    job = sup.start("a", "d", py("import sys; print(repr(sys.stdin.read()))"), restart=False)
    assert wait_for(lambda: job.state == "finished"), job.state
    assert list(job.log) == ["''"]


def test_a_station_without_a_program_only_holds_the_radio(sup):
    job = sup.start("explore", "d", None)
    assert job.state == "held" and sup.start("explore", "d", SLEEP) is job
    assert sup.leases.holds("d") == 1 and sup.active_on("d") == [job] and sup.active_on("e") == []


def test_the_summary_for_the_dashboard(sup):
    from sdrbox import flowhealth

    argv = py("import sys; [print(i) for i in range(30)]; sys.exit(3)")
    began = time.time()
    job = sup.start("a", "d", argv, restart=False, flow_watch=flowhealth.Watch(60))
    assert wait_for(lambda: not sup.leases.all())
    told = job.summary()
    assert began <= told.pop("started_at") <= time.time()
    assert told == {
        "name": "a",
        "device": "d",
        "state": "failed",
        "command": argv,
        "restarts": 0,
        "stall_timeout": 60,
        "stalls": 0,
        "stall_error": False,
        "limit_error": False,
        "pid": None,
        "exit_code": 3,
        "log_tail": [str(i) for i in range(10, 30)],
        "missing": None,
    }


# -- how many at once ---------------------------------------------------------------------


@pytest.mark.parametrize("cap", [1, 2])
@pytest.mark.parametrize(
    ("option", "value", "module", "limit", "label"),
    [
        ("flow_watch", "watch", "flowhealth", "MAX_WATCHES", "station health monitor"),
        ("shared_capture", True, "supervisor", "MAX_SHARED_CAPTURES", "shared capture"),
        ("edge_iq", True, "supervisor", "MAX_EDGE_IQ", "edge IQ"),
        ("limits", {}, "stationlimits", "MAX_SCOPES", "station limits"),
    ],
)
def test_so_many_of_a_kind_at_once(sup, monkeypatch, cap, option, value, module, limit, label):
    import importlib

    from sdrbox import flowhealth, stationlimits

    value = {"watch": flowhealth.Watch(60)}.get(value, value) if option != "limits" else {"cpu": 50}
    monkeypatch.setattr(importlib.import_module(f"sdrbox.{module}"), limit, cap)
    monkeypatch.setattr(stationlimits.Scope, "wrap", lambda self, argv: argv)
    sup.start("plain", "p", SLEEP)  # not of that kind: does not count
    for i in range(cap):
        sup.start(f"a{i}", f"d{i}", SLEEP, **{option: value})
    for ask in (
        lambda: sup.check_capacity("more", "e", **{option: value}),
        lambda: sup.start("more", "e", SLEEP, **{option: value}),
    ):
        with pytest.raises(DeviceBusy) as exc:
            ask()
        jobs = "1 active radio job" if cap == 1 else "2 active radio jobs"
        assert (exc.value.device, exc.value.holder) == (label, jobs)
    assert not sup.leases.holder("e")
    sup.check_capacity("more", "e")
    sup.check_capacity("more", "d0", **{option: value})  # takes the place of the first
    sup.start("more", "e", SLEEP)


# -- lines ----------------------------------------------------------------------------------


def test_lines_of_a_program(sup):
    told = []
    sup.on_line = lambda job, line: told.append(line)
    job = Job("a", "d", None)
    limit = supervisor.MAX_LOG_LINE_CHARS
    sup._line(job, "y" * limit)
    sup._line(job, "z" * (limit + 7))
    assert list(job.log) == ["y" * limit, "z" * limit + "... [7 chars truncated]"]
    assert told == ["y" * limit, "z" * (limit + 7)] and job.missing is None
    for line, name in (
        ("env: 'rtl_433': No such file or directory", "rtl_433"),
        ("bash: line 1: /opt/x/readsb: command not found", "readsb"),
    ):
        sup._line(job, line)
        assert job.missing == name and told[-1] == line
