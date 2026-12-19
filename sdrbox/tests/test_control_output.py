"""Synthetic control commands. No actual system changes, receivers or vendor tools."""

import os
import subprocess
import threading

import pytest
from helpers import PY, py, wait_for

from sdrbox import doctor, firmware, gain, gpu, oscompat, perf, processio, rtlserial, tune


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


@pytest.mark.fault
@pytest.mark.parametrize("supervised", [True, False])
def test_exited_leader_with_live_pipe_owner_releases_readers(tmp_path, small_budget, supervised):
    # The group of a supervised tuner also contains its supervisor. We cannot
    # kill that group to wake blocked readers when the tuner exits early.
    import time

    release = tmp_path / "release"
    pid_file = tmp_path / "leader"
    descendant = (
        "import pathlib,sys,time\n"
        "deadline = time.monotonic() + 15\n"
        "while time.monotonic() < deadline and not pathlib.Path(sys.argv[1]).exists():\n"
        "    time.sleep(0.02)\n"
    )
    leader = (
        "import os,pathlib,subprocess,sys; "
        "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); "
        "subprocess.Popen([sys.executable, '-c', sys.argv[2], sys.argv[3]], "
        "stdout=sys.stdout, stderr=sys.stderr)"
    )
    cmd = [PY, "-c", leader, str(pid_file), descendant, str(release)]
    started = time.monotonic()
    try:
        result = processio.run_control(cmd, 2, supervised=supervised)
        pid = pid_file.read_text()
        assert result.returncode == 125 and "pipe remained open" in result.stderr
        assert not any(
            t.name in {f"child-stdout-{pid}", f"child-stderr-{pid}"} for t in threading.enumerate()
        )
        assert time.monotonic() - started < 5
    finally:
        release.touch()


@pytest.mark.parametrize("failure", ["missing", "failed", "timeout"])
def test_taskkill_failure_uses_handle_to_stop_leader(monkeypatch, failure, small_budget):
    calls = []

    def taskkill(command, **kwargs):
        calls.append((command, kwargs["timeout"]))
        if failure == "missing":
            raise FileNotFoundError
        if failure == "timeout":
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setattr(oscompat.subprocess, "run", taskkill)
    cmd = py("import os,time; os.write(1,b'x'*65); time.sleep(10)")
    result = processio.run_control(cmd, 5)
    assert result.returncode == 125 and "exceeded" in result.stderr
    assert len(calls) == 1 and calls[0][1] == oscompat.TASKKILL_TIMEOUT


def test_fallback_reap_never_waits_indefinitely():
    class Stuck:
        def __init__(self):
            self.waits = []
            self.kills = 0

        def wait(self, timeout=None):
            self.waits.append(timeout)
            raise subprocess.TimeoutExpired("fixture", timeout)

        def kill(self):
            self.kills += 1

    proc = Stuck()
    with pytest.raises(subprocess.TimeoutExpired):
        processio.bounded_communicate(proc, 0.1, stdout_limit=10, stderr_limit=10)
    assert proc.waits == [0.1, 5, 5]
    assert proc.kills == 2


@pytest.mark.skipif(os.name != "posix", reason="the stand-in multimon-ng is a #! script")
def test_pager_mode_probe_is_bounded(tmp_path, small_budget, monkeypatch):
    from sdrbox import pagers

    def tool(name, body):
        path = tmp_path / name
        path.write_text(f"#!{PY}\n{body}\n")
        path.chmod(0o755)
        return str(path)

    ok = tool("ok", "import os; os.write(2, b'Available demodulators: FLEX \\xff\\n')")
    assert pagers.multimon_modes(binary=ok) == {"FLEX", "\ufffd"}
    flood = tool("flood", "import os\nwhile True: os.write(2, b'Available demodulators: X\\n')")
    assert pagers.multimon_modes(binary=flood) is None
    held = tool(
        "held",
        "import subprocess, sys\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "print('Available demodulators: FLEX')",
    )
    assert pagers.multimon_modes(binary=held) is None
    monkeypatch.setattr(pagers, "PROBE_TIMEOUT_S", 0.2)
    slow = tool("slow", "import time; time.sleep(30)")
    assert pagers.multimon_modes(binary=slow) is None


@pytest.mark.parametrize("dsp", [False, pytest.param(True, marks=pytest.mark.checkout)])
def test_bounded_runners_on_this_platform(monkeypatch, small_budget, dsp):
    """Same fault matrix for both independent readers on Linux and Windows."""
    if dsp:
        from pathlib import Path

        monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
        from sdrdsp import procio

        monkeypatch.setattr(procio, "STDOUT_MAX", 64)
        monkeypatch.setattr(procio, "STDERR_MAX", 64)
        run = procio.run_bounded
    else:
        run = processio.run_control

    r = run(py("import os; os.write(1, b'a'*61 + b'\\r\\n\\xff')"), timeout=10)
    assert (r.returncode, r.stdout) == (0, "a" * 61 + ("\n" if dsp else "\r\n") + "\ufffd")
    for fd, stream in [(1, "stdout"), (2, "stderr")]:
        r = run(py(f"import os, time; os.write({fd}, b'!'*65); time.sleep(30)"), timeout=20)
        assert (r.returncode, r.stdout, r.stderr) == (125, "", f"child {stream} exceeded 64 bytes")
    with pytest.raises(subprocess.TimeoutExpired):
        run(py("import time; time.sleep(30)"), timeout=0.2)
    inherit = (
        "import subprocess, sys; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)'], "
        "stdout=sys.stdout, stderr=sys.stderr)"
    )
    r = run(py(inherit), timeout=20)
    assert r.returncode == 125 and r.stdout == ""
    assert "pipe remained open" in r.stderr


@pytest.mark.fault
@pytest.mark.parametrize("panel", [False, True], ids=["waterfall", "invent"])
def test_panel_workers_refuse_output_from_held_pipes(monkeypatch, tmp_path, panel):
    from sdrbox import invent, workbench

    script = tmp_path / "sdrdsp" / "panel.py"
    script.parent.mkdir()
    (script.parent / "__init__.py").write_text("")
    script.write_text(
        "import os, pathlib, subprocess, sys\n"
        "pathlib.Path(__file__).with_suffix('.pid').write_text(str(os.getpid()))\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(6)'], "
        "stdout=sys.stdout, stderr=sys.stderr)\n"
        "print('{}')\n"
    )
    if panel:
        monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(tmp_path))
        monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", PY)
        slot = invent.Slot()
        with pytest.raises(invent.PanelError, match="pipe remained open"):
            invent.sdrdsp_json(["test"], timeout=10, slot=slot)
        assert not slot.busy()
    else:
        code, out, err = workbench._run([PY, str(script)], 10)
        assert code != 0 and not out and "pipe remained open" in err
    pid = script.with_suffix(".pid").read_text()
    assert not any(
        t.name in {f"child-stdout-{pid}", f"child-stderr-{pid}"} for t in threading.enumerate()
    )


@pytest.mark.fault
@pytest.mark.skipif(os.name != "posix", reason="checks an advisory lock held by a descendant")
def test_panel_cancel_releases_descendant_lock(tmp_path):
    import fcntl

    from sdrbox.invent import Slot

    # The child holds a file lock until exit. Killing only the leader leaves
    # that lock held even after all of our output-reader threads have gone.
    marker = tmp_path / "ready"
    child = (
        "import fcntl, sys, time; "
        "f=open(sys.argv[1], 'w'); fcntl.flock(f, fcntl.LOCK_EX); "
        "f.write('locked'); f.flush(); time.sleep(15)"
    )
    leader = (
        "import subprocess, sys, time; "
        "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]]); "
        "time.sleep(15)"
    )
    slot = Slot()
    proc = slot.start([*py(leader), child, str(marker)], "demo", False)
    try:
        assert wait_for(lambda: marker.exists() and marker.read_text() == "locked")
        assert slot.cancel()
        proc.wait(timeout=5)
        assert slot.done(proc)

        def can_lock():
            with marker.open() as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return False
                return True

        assert wait_for(can_lock, timeout=2)
    finally:
        if slot.cancel():
            proc.wait(timeout=5)


@pytest.mark.parametrize("limit", [0, 4, 65537])
def test_stderr_tail_stays_bounded_across_multiple_reads(limit):
    result = processio.bounded_run(
        py("import sys; sys.stderr.buffer.write(b'x'*200000 + b'end!')"),
        timeout=10,
        stderr_tail=True,
        finish_on_overflow=True,
        stderr_limit=limit,
        stdout_limit=16,
    )
    assert result.error == f"child stderr exceeded {limit} bytes"
    assert result.stderr == ("x" * (limit - 4) + "end!" if limit else "")


def test_pager_mode_probe_retries_after_saturation(monkeypatch, small_budget):
    from types import SimpleNamespace

    from sdrbox import pagers

    ext = pagers.make_extension(None, None, SimpleNamespace())
    with processio._control_slots:
        assert ext.available_modes() is None
    calls = []

    def probe(argv, timeout):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1, "", "Available demodulators: FLEX")

    monkeypatch.setattr(pagers, "run_control", probe)
    assert ext.available_modes() == ext.available_modes() == {"FLEX"}
    assert calls == [["multimon-ng", "-h"]]
