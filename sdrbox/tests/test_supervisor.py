import pytest
from helpers import py, wait_for
from sdrbox.leases import DeviceBusy, LeaseManager
from sdrbox.supervisor import Supervisor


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
