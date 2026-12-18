"""Synthetic control commands. No actual system changes, receivers or vendor tools."""

import os
import subprocess
import threading

import pytest
from helpers import PY, py

from sdrbox import doctor, firmware, gain, gpu, perf, processio, rtlserial, tune


@pytest.fixture
def small_budget(monkeypatch):
    monkeypatch.setattr(processio, "CONTROL_STDOUT_MAX", 64)
    monkeypatch.setattr(processio, "CONTROL_STDERR_MAX", 64)
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(processio, "_control_slots", slots)
    yield
    assert slots.acquire(blocking=False), "control command reservation leaked"


@pytest.mark.parametrize(
    "runner", [doctor.run, firmware.run, gpu._run, tune._run, rtlserial.run, perf._run]
)
def test_probe_never_returns_partial_output(runner, small_budget):
    code, *text = runner(py("import os; os.write(1,b'a'*63+b'\\xff')"), 5)
    assert code == 0 and "".join(text) == "a" * 63 + "\ufffd"
    code, *text = runner(py("import os; os.write(1,b'secret prefix'); os.write(2,b'!'*65)"), 5)
    assert code == 125 and "".join(text) == "child stderr exceeded 64 bytes"
    assert runner(py("import time; time.sleep(10)"), 0.1)[0] != 0


def test_admin_and_eeprom_finish_without_retaining_excess(tmp_path, small_budget):
    marker = tmp_path / "done"
    cmd = py(
        "import os, sys, pathlib; reply=sys.stdin.buffer.read(); "
        "os.write(2,b'x'*131072); pathlib.Path(sys.argv[1]).write_bytes(reply)"
    )
    cmd.append(str(marker))
    result = processio.run_admin(cmd)
    assert result.returncode == 125 and result.stdout == ""
    assert marker.read_bytes() == b""
    assert rtlserial.run(cmd, 5, "y\n") == (125, "child stderr exceeded 64 bytes")
    assert marker.read_bytes() == b"y\n"
    with pytest.raises(ValueError, match="unexpected"):
        rtlserial.run(cmd, 5, "y\n" * 2)


def test_admin_timeout_and_status_only(monkeypatch, small_budget):
    assert processio.run_admin(py("import os; os.write(1,b'\\xff')")).stdout == "\ufffd"
    monkeypatch.setattr(processio, "ADMIN_TIMEOUT", 0.1)
    assert processio.run_admin(py("import time; time.sleep(10)")).returncode == 124
    result = processio.run_control(py("import os; os.write(1,b'x'*5000)"), 5, status_only=True)
    assert result.returncode == 0 and result.stdout == result.stderr == ""


@pytest.mark.parametrize("supervised", [False, True])
def test_gain_declines_truncated_json_and_preserves_parent_group(
    tmp_path, small_budget, supervised
):
    cmd = py(
        "import os, json; print(json.dumps(dict(event='autotune', "
        "group=getattr(os, 'getpgrp', lambda: 0)())))"
    )
    result = gain.run_tune(cmd, tmp_path, 5, supervised=supervised)
    if os.name == "posix":
        assert (result["group"] == os.getpgrp()) is supervised
    # Keep a non-UTF-8 driver warning separate from the final JSON record.
    cmd[-1] += "; os.write(2,b'\\xff')"
    assert gain.run_tune(cmd, tmp_path, 5, supervised=supervised)["event"] == "autotune"
    cmd[-1] += "; print('x' * 65)"
    with pytest.raises(gain.GainError, match="exceeded 64 bytes"):
        gain.run_tune(cmd, tmp_path, 5, supervised=supervised)
    with pytest.raises(gain.GainError, match="longer than"):
        gain.run_tune(py("import time; time.sleep(10)"), tmp_path, 0.1, supervised=supervised)


def test_capacity_checked_before_spawn_and_released_on_missing_command(tmp_path, small_budget):
    slots = processio._control_slots
    with slots:
        assert processio.run_admin([str(tmp_path / "absent")]).returncode == 125
    assert processio.run_admin([str(tmp_path / "absent")]).returncode == 127


@pytest.mark.fault
@pytest.mark.parametrize("drain", [False, True])
def test_inherited_pipes_closed_on_group_kill(tmp_path, small_budget, drain):
    # A real Python child inherits both output pipes and outlives its parent
    # unless group termination reaches it (taskkill /T on the Windows runner).
    pid_file = tmp_path / "leader"
    code = (
        "import os,subprocess,sys,pathlib,time; "
        "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); "
        "subprocess.Popen([sys.executable, '-c', "
        "\"import os,time; os.write(2,b'x'*65); time.sleep(20)\"], stdout=sys.stdout, stderr=sys.stderr); "
        "time.sleep(20)"
    )
    cmd = [PY, "-c", code, str(pid_file)]
    if drain:
        with pytest.raises(subprocess.TimeoutExpired):
            processio.run_control(cmd, 3, finish_on_overflow=True)
    else:
        assert processio.run_control(cmd, 10).returncode == 125
    pid = pid_file.read_text()
    assert not any(
        t.name in {f"child-stdout-{pid}", f"child-stderr-{pid}"} for t in threading.enumerate()
    )
