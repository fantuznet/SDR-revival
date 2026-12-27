"""Fault injection for the supervisor: decoders that misbehave the way real
ones do. Each test starts a small shell or Python child that crashes, hangs,
floods, ignores signals, forks, or prints garbage, and checks that sdrbox
keeps its promises: the job's state is true, its device lease is released,
and nothing (threads, processes, file descriptors) is left behind.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time

import pytest
from sdrbox.leases import LeaseManager
from sdrbox.supervisor import MAX_LOG_LINE_CHARS, MAX_OUTPUT_LINE_BYTES, Supervisor

pytestmark = pytest.mark.fault

PY = sys.executable


def wait_for(cond, timeout=10.0, step=0.02):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie still answers kill(0); it is gone for our purposes.
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().split(")")[-1].split()[0] != "Z"
    except OSError:
        return False


def open_fds() -> int:
    return len(os.listdir("/proc/self/fd"))


@pytest.fixture
def sup():
    s = Supervisor(LeaseManager(), max_restarts=3, backoff=(0.01,))
    yield s
    s.stop_all()


def test_non_utf8_output_does_not_freeze_the_job(sup):
    """A decoder that prints raw bytes (a corrupt frame, a Latin-1 callsign)
    must not kill the reader: the job stays observable and stoppable."""
    code = "import sys,time; sys.stdout.buffer.write(b'caf\\xe9 \\xff\\xfe\\n'); sys.stdout.flush(); print('after', flush=True); time.sleep(30)"
    job = sup.start("j", "dev", [PY, "-c", code])
    assert wait_for(lambda: any("after" in line for line in job.log)), list(job.log)
    assert job.state == "running"
    assert any("caf" in line for line in job.log)
    sup.stop("j")
    assert job.state == "stopped" and not sup.leases.holder("dev")


def test_sigterm_ignoring_child_is_killed(sup):
    code = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('up', flush=True); time.sleep(60)"
    job = sup.start("j", "dev", [PY, "-c", code])
    assert wait_for(lambda: "up" in job.log)
    pid = job.pid
    t0 = time.monotonic()
    sup.stop("j", timeout=0.5)
    assert time.monotonic() - t0 < 5
    assert wait_for(lambda: not alive(pid), 3)
    assert job.state == "stopped" and not sup.leases.holder("dev")


def test_grandchildren_die_with_the_job(sup, tmp_path):
    """Decoders are often pipelines (rtl_fm | multimon-ng): stopping the job
    stops every process of its group, not only the shell."""
    pids = tmp_path / "pids"
    script = f"sleep 60 & echo $! >> {pids}; sleep 60 & echo $! >> {pids}; echo up; wait"
    job = sup.start("j", "dev", ["sh", "-c", script])
    assert wait_for(lambda: "up" in job.log and len(pids.read_text().split()) == 2)
    kids = [int(p) for p in pids.read_text().split()]
    assert all(alive(p) for p in kids)
    sup.stop("j")
    assert wait_for(lambda: not any(alive(p) for p in kids), 5), kids


def test_crash_loop_gives_up_and_frees_the_device(sup):
    job = sup.start("j", "dev", ["sh", "-c", "echo boom; exit 3"])
    assert wait_for(lambda: job.state == "failed")
    assert job.restarts == 3 and job.exit_code == 3
    assert "gave up after 3 restarts" in job.log[-1]
    assert wait_for(lambda: not sup.leases.holder("dev"))
    # The device is usable again at once.
    sup.start("k", "dev", None)


def test_stable_runs_reset_the_crash_streak():
    """A job that runs for hours and then crashes now and then is restarted
    every time; only a fast crash loop is given up."""
    sup = Supervisor(LeaseManager(), max_restarts=2, backoff=(0.01,), stable_after=0.3)
    try:
        # Runs 0.4 s (longer than stable_after) then crashes, five times.
        job = sup.start("j", "dev", ["sh", "-c", "sleep 0.4; exit 1"])
        assert wait_for(lambda: job.restarts >= 4, 15), (job.state, list(job.log))
        assert job.state in ("running", "restarting")
    finally:
        sup.stop_all()


def test_missing_program_fails_cleanly(sup):
    job = sup.start("j", "dev", ["/nonexistent/decoder"], restart=False)
    assert wait_for(lambda: job.state == "failed")
    assert job.exit_code == 127 and "cannot start" in job.log[0]
    assert wait_for(lambda: not sup.leases.holder("dev"))


def test_output_flood_is_bounded(sup):
    """200k lines in a burst: the log keeps its tail, memory stays bounded,
    and messages keep flowing to the store hook."""
    seen = []
    sup.on_message = lambda job, msg: seen.append(msg["i"])
    code = "import json\nfor i in range(200000): print(json.dumps({'i': i}))"
    job = sup.start("j", "dev", [PY, "-c", code], restart=False)
    assert wait_for(lambda: job.state == "finished", 60)
    assert len(job.log) == job.log.maxlen and len(job.messages) == job.messages.maxlen
    assert len(seen) == 200000 and seen[-1] == 199999


def test_unterminated_output_line_is_killed_and_bounded(sup):
    """A child can never make the reader retain an unbounded partial line."""
    code = (
        "import sys,time\n"
        f"sys.stdout.buffer.write(b'x' * ({MAX_OUTPUT_LINE_BYTES} + 1))\n"
        "sys.stdout.flush()\n"
        "time.sleep(60)\n"
    )
    job = sup.start("j", "dev", [PY, "-c", code], restart=False)
    assert wait_for(lambda: job.state == "failed")
    assert any(f"exceeded {MAX_OUTPUT_LINE_BYTES} bytes" in line for line in job.log)
    assert all(len(line) <= MAX_LOG_LINE_CHARS + 100 for line in job.log)
    assert not job.messages
    assert wait_for(lambda: not sup.leases.holder("dev"))


def test_maximum_output_line_is_accepted_but_log_tail_is_small(sup):
    code = (
        "import sys\n"
        f"sys.stdout.buffer.write(b'x' * {MAX_OUTPUT_LINE_BYTES} + b'\\n')\n"
        "sys.stdout.flush()\n"
    )
    job = sup.start("j", "dev", [PY, "-c", code], restart=False)
    assert wait_for(lambda: job.state == "finished")
    assert len(job.log) == 1
    assert len(job.log[0]) <= MAX_LOG_LINE_CHARS + 100
    assert "truncated" in job.log[0]


def test_a_full_result_of_the_network_watch_arrives_whole(sup, tmp_path):
    """Sixteen TETRA cells in one slice, each with its neighbours: more than 32 kB."""
    monitor = pytest.importorskip("sdrdsp.inventions.tetra_monitor")
    first, step, net = 390_012_500, 25_000, {"mcc": 1, "mnc": 1, "country": None, "colour_code": 1}
    near = [
        {"main_carrier_hz": first + step * k, "location_area": k, "network": "1-1", "load": "low"}
        for k in range(16 * 12)
    ]
    carriers = [
        {
            "frequency_hz": first + 12 * step * i, "level_db": 20.5, "tetra": True, "network": net,
            "cell": {"location_area": i, "is_main_carrier": True, "air_encryption": True,
                     "main_carrier_hz": first + 12 * step * i, "security": {"text": "class 3"}},
            "neighbours": near[12 * i : 12 * i + 12],
            "granted": [{"carrier_hz": first + step * k, "times": 9} for k in range(8)],
            "encryption": "encrypted", "traffic_share": 0.25, "radio_error_ppm": 0.1,
        }
        for i in range(16)
    ]  # fmt: skip
    found = {**net, "carriers": carriers, "location_areas": list(range(16)), "neighbours": near}
    result = monitor._compact(
        {"radio_error_ppm": 0.1, "carriers": carriers, "networks": [{**found, "security": []}],
         "tetra_carriers": 16, "candidates": 16, "capped": False}
    )  # fmt: skip
    line = tmp_path / "line.json"
    line.write_text(json.dumps({"event": "invent", "name": "tetra", "result": result}))
    assert 32 * 1024 < line.stat().st_size < MAX_OUTPUT_LINE_BYTES / 4
    got = []
    sup.on_message = lambda job, msg: got.append(msg["result"])
    code = f"import sys; print(open({str(line)!r}).read())"
    job = sup.start("j", "dev", [PY, "-c", code], restart=False)
    assert wait_for(lambda: job.state == "finished"), list(job.log)
    assert got == [result]


def test_partial_and_broken_json_lines(sup):
    got = []
    sup.on_message = lambda job, msg: got.append(msg)
    lines = ["{", '{"a": 1}', "[1, 2]", '{"b": "x"} trailing', '{"c": NaN}', "plain"]
    code = "import sys\n" + "".join(f"print({line!r})\n" for line in lines)
    job = sup.start("j", "dev", [PY, "-c", code], restart=False)
    assert wait_for(lambda: job.state == "finished")
    assert {"a": 1} in got and all(isinstance(m, dict) for m in got)
    assert list(job.log)[-1] == "plain"


def test_start_stop_churn_leaks_nothing(sup):
    """Many fast start/stop cycles (the dashboard's buttons, schedules) leave
    no threads, child processes or file descriptors behind."""

    def cycle(i):
        sup.start("j", "dev", ["sleep", "30"])
        if i % 3 == 0:
            time.sleep(0.01)  # sometimes after the child is up, sometimes before
        sup.stop("j", timeout=2)

    cycle(0)  # first-use allocations are not a leak
    threads0, fds0 = threading.active_count(), open_fds()
    for i in range(1, 40):
        cycle(i)
    assert wait_for(lambda: threading.active_count() <= threads0, 5), threading.enumerate()
    assert open_fds() <= fds0 + 2
    assert not sup.leases.holder("dev")
    assert not [p for p in os.listdir("/proc") if p.isdigit() and _is_our_sleep(int(p))]


def _is_our_sleep(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat") as f:
            fields = f.read().split(")")[-1].split()
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmd = f.read()
    except OSError:
        return False
    return int(fields[1]) == os.getpid() and fields[0] != "Z" and cmd.startswith(b"sleep\x0030")


def test_concurrent_start_of_the_same_device_gives_one_lease(sup):
    """Two clicks at once: one job wins the device, the other is refused."""
    from sdrbox.leases import DeviceBusy

    results = []
    barrier = threading.Barrier(8)

    def go(i):
        barrier.wait()
        try:
            sup.start(f"j{i}", "dev", None)
            results.append(i)
        except DeviceBusy:
            pass

    ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(results) == 1
