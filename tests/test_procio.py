"""Bounded short-lived children in sdrdsp (issue #135).

Synthetic commands only: no radios, drivers or vendor tools are run.
"""

import os
import subprocess
import sys
import threading
import time

import numpy as np
import pytest

from sdrdsp import hostcaps, procio, sigmf_io, volk
from sdrdsp.gnss import receiver
from sdrdsp.inventions import wspr

POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="stand-ins are #! scripts")
# A child that exits at once while a grandchild keeps both pipes open.
INHERIT = (
    "import subprocess, sys; "
    "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])"
)
INHERIT_SCRIPT = INHERIT.replace("sys; ", "sys\n")


def py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(procio, "STDOUT_MAX", 64)
    monkeypatch.setattr(procio, "STDERR_MAX", 64)
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(procio, "_slots", slots)
    yield
    assert slots.acquire(blocking=False), "child process slot leaked"


def script(tmp_path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text(f"#!{sys.executable}\n{body}\n")
    path.chmod(0o755)
    return str(path)


# -- the helper itself ---------------------------------------------------------


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="requires Linux pidfds")
def test_wait_uses_child_exit_notification_and_closes_fd(monkeypatch):
    opened = []
    real_open = os.pidfd_open

    def record(pid):
        try:
            fd = real_open(pid)
        except OSError:
            pytest.skip("kernel or sandbox does not support pidfds")
        opened.append(fd)
        return fd

    monkeypatch.setattr(os, "pidfd_open", record)
    proc = subprocess.Popen(py("import time; time.sleep(0.05)"))
    try:
        assert procio._wait(proc, 5) == 0
        assert len(opened) == 1
        with pytest.raises(OSError):
            os.fstat(opened[0])
    finally:
        proc.wait(timeout=5)


def test_child_wait_without_pidfd_support(monkeypatch):
    def unsupported(pid):
        raise PermissionError("restricted kernel")

    monkeypatch.setattr(os, "pidfd_open", unsupported, raising=False)
    assert procio.run_bounded(py("print('ok')"), timeout=5).stdout == "ok\n"
    with pytest.raises(subprocess.TimeoutExpired):
        procio.run_bounded(py("import time; time.sleep(10)"), timeout=0.1)


def test_output_at_the_limit_is_kept_and_decoded_like_text_mode(small):
    r = procio.run_bounded(py("import os; os.write(1, b'a'*60 + b'\\r\\n\\xff\\r')"), timeout=5)
    assert r.returncode == 0 and r.stdout == "a" * 60 + "\n\ufffd\n" and r.stderr == ""
    r = procio.run_bounded(py("import sys; sys.exit(3)"), timeout=5)
    assert r.returncode == 3


@pytest.mark.parametrize("fd", [1, 2])
def test_overflow_stops_the_child_and_never_returns_partial_output(small, fd):
    t0 = time.monotonic()
    r = procio.run_bounded(
        py(f"import os, time; os.write(1, b'ok'); os.write({fd}, b'x'*65); time.sleep(30)"),
        timeout=20,
    )
    name = "stdout" if fd == 1 else "stderr"
    assert (r.returncode, r.stdout, r.stderr) == (125, "", f"child {name} exceeded 64 bytes")
    assert time.monotonic() - t0 < 10


def test_flood_is_bounded_in_memory(small):
    r = procio.run_bounded(py("import os\nwhile True: os.write(1, b'y'*65536)"), timeout=20)
    assert r.returncode == 125 and r.stdout == ""


def test_timeout_kills_the_group_and_raises(small, tmp_path):
    marker = tmp_path / "late"
    code = (
        "import subprocess, sys, time; "
        "subprocess.Popen([sys.executable, '-c', "
        "'import sys, time, pathlib; time.sleep(1.5); pathlib.Path(sys.argv[1]).touch()', "
        "sys.argv[1]]); time.sleep(30)"
    )
    with pytest.raises(subprocess.TimeoutExpired):
        procio.run_bounded([*py(code), str(marker)], timeout=0.5)
    if os.name == "posix":
        time.sleep(2)
        assert not marker.exists(), "the grandchild outlived the timeout"


def test_inherited_pipe_is_closed_and_reported(small):
    t0 = time.monotonic()
    r = procio.run_bounded(py(INHERIT), timeout=20)
    assert r.returncode == 125 and r.stdout == ""
    assert r.stderr == "child output pipe remained open after the process exited"
    assert time.monotonic() - t0 < 10


def test_truncate_discards_excess_and_keeps_the_exit_code(small):
    r = procio.run_bounded(
        py("import os, sys; os.write(2, b'e'*200); sys.exit(4)"), timeout=5, truncate=True
    )
    assert r.returncode == 4 and r.stderr == "e" * 64


@pytest.mark.parametrize("limit", [0, 4, 65537])
def test_truncate_keeps_the_stdout_prefix_and_stderr_tail(small, limit):
    r = procio.run_bounded(
        py(
            "import sys; sys.stdout.buffer.write(b'prefix' + b'x'*100000); "
            "sys.stderr.buffer.write(b'x'*200000 + b'end!'); sys.exit(2)"
        ),
        timeout=10,
        truncate=True,
        stderr_limit=limit,
    )
    assert r.returncode == 2
    assert r.stdout == "prefix" + "x" * 58
    assert r.stderr == ("x" * (limit - 4) + "end!" if limit else "")


def test_none_discards_a_stream(small):
    r = procio.run_bounded(
        py("import os; os.write(1, b'z'*5000); os.write(2, b'kept')"), timeout=5, stdout_limit=None
    )
    assert r.returncode == 0 and r.stdout == "" and r.stderr == "kept"


def test_capacity_is_checked_before_spawning_and_released(small, tmp_path):
    procio._slots.acquire()
    try:
        r = procio.run_bounded(py("raise SystemExit(0)"), timeout=5)
        assert (r.returncode, r.stderr) == (125, "child process limit reached")
    finally:
        procio._slots.release()
    with pytest.raises(OSError):
        procio.run_bounded([str(tmp_path / "missing")], timeout=5)
    with pytest.raises(ValueError):
        procio.run_bounded(py(""), timeout=-1)
    with pytest.raises(ValueError):
        procio.run_bounded(py(""), timeout=5, stdout_limit=-1)


def test_stdin_is_the_null_device(small):
    r = procio.run_bounded(py("import sys; print(repr(sys.stdin.read()))"), timeout=5)
    assert r.stdout == "''\n"


# -- probes: host capability, VOLK, Vulkan -------------------------------------


def test_probe_child_refuses_overflow_timeout_and_inherited_pipes(small):
    assert hostcaps._child("print('{\"available\": true}')") == {"available": True}
    bad = hostcaps._child('import os; os.write(1, b\'{"name": "\\xff"}\\n\')')
    assert bad == {"name": "\ufffd"}
    flood = hostcaps._child("print('{\"available\": true, \"x\": \"' + 'a'*100 + '\"}')")
    assert flood == {"available": False, "error": "probe crashed: child stdout exceeded 64 bytes"}
    hung = hostcaps._child("import time; time.sleep(30)", timeout=0.3)
    assert not hung["available"] and "did not finish in 0.3 s" in hung["error"]
    inherited = hostcaps._child(INHERIT)
    assert inherited["error"] == (
        "probe crashed: child output pipe remained open after the process exited"
    )


def test_volk_info_probe_returns_nothing_on_overflow_or_timeout(small):
    assert volk._run(py("import os; os.write(1, b' gen\\xff\\n')")) == "gen\ufffd"
    assert volk._run(py("print('m' * 100)")) == ""
    assert volk._run(py("import time; time.sleep(30)"), timeout=0.3) == ""
    assert volk._run(py(INHERIT)) == ""


@POSIX_ONLY
def test_volk_profile_keeps_a_chatty_successful_run(small, tmp_path, monkeypatch):
    monkeypatch.setenv("SDRDSP_VOLK_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(volk, "fingerprint", lambda *a, **k: "cpu123")
    tool = script(
        tmp_path,
        "volk_profile",
        "import os, pathlib, sys\n"
        "os.write(1, b'o' * 100000); os.write(2, b'\\xff' * 1000)\n"
        "out = pathlib.Path(sys.argv[sys.argv.index('-p') + 1]); out.mkdir(parents=True)\n"
        "(out / 'volk_config').write_text('volk_x u u\\n')",
    )
    monkeypatch.setattr(volk.shutil, "which", lambda name: tool if name == "volk_profile" else None)
    assert volk.profile(log=lambda m: None) == tmp_path / "state" / "cpu123"


@POSIX_ONLY
def test_volk_profile_reports_the_final_error_after_verbose_output(small, tmp_path, monkeypatch):
    monkeypatch.setenv("SDRDSP_VOLK_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(volk, "fingerprint", lambda *a, **k: "cpu123")
    tool = script(
        tmp_path,
        "volk_profile",
        "import sys; sys.stderr.write('x' * 100000 + '\\nfinal error\\n'); sys.exit(2)",
    )
    monkeypatch.setattr(volk.shutil, "which", lambda name: tool if name == "volk_profile" else None)
    with pytest.raises(RuntimeError, match="volk_profile failed: final error"):
        volk.profile(log=lambda m: None)


# -- receiver and decoder runs: GNSS-SDR, wsprd --------------------------------


def l1_recording(tmp_path):
    x = np.zeros(int(2.5e6 * 0.05), np.complex64)
    return sigmf_io.write_samples(tmp_path / "r", x, 2.5e6, 1575.42e6, datatype="ci16_le")


@POSIX_ONLY
def test_gnss_receiver_reports_no_fix_from_an_oversized_or_held_console(
    small, tmp_path, monkeypatch
):
    monkeypatch.setattr(receiver, "RECEIVER_STDOUT_MAX", 64)
    meta = l1_recording(tmp_path)
    flood = script(tmp_path, "flood", "import os\nwhile True: os.write(1, b'Position at x\\n')")
    res = receiver.fix(meta, tmp_path / "w1", binary=flood)
    assert not res["ok"]
    assert "child stdout exceeded 64" in (tmp_path / "w1" / "gnss-sdr.out").read_text()
    held = script(tmp_path, "held", INHERIT_SCRIPT)
    assert not receiver.fix(meta, tmp_path / "w2", binary=held)["ok"]
    bad = script(tmp_path, "bad", "import os; os.write(1, b'\\xff\\xfe tracking\\n')")
    assert "\ufffd" in str(receiver.fix(meta, tmp_path / "w3", binary=bad))
    slow = script(tmp_path, "slow", "import time; time.sleep(30)")
    with pytest.raises(receiver.ReceiverError, match="took longer"):
        receiver.fix(meta, tmp_path / "w4", binary=slow, timeout=0.5)


@POSIX_ONLY
def test_wsprd_overflow_inherited_pipe_and_invalid_utf8(small, tmp_path):
    x = np.zeros(12000 * 120, np.complex64)
    meta = str(sigmf_io.write_samples(tmp_path / "w", x, 12000.0, 14.0956e6))
    flood = script(tmp_path, "wsprd-flood", "import os\nwhile True: os.write(1, b'spot\\n')")
    with pytest.raises(RuntimeError, match="wsprd failed: child stdout exceeded 64 bytes"):
        wspr.decode_iq(meta, {}, wsprd=flood)
    held = script(tmp_path, "wsprd-held", INHERIT_SCRIPT)
    with pytest.raises(RuntimeError, match="pipe remained open"):
        wspr.decode_iq(meta, {}, wsprd=held)
    bad = script(tmp_path, "wsprd-bad", "import os, sys; os.write(2, b'bad \\xff'); sys.exit(2)")
    with pytest.raises(RuntimeError, match="wsprd failed: bad \ufffd"):
        wspr.decode_iq(meta, {}, wsprd=bad)
