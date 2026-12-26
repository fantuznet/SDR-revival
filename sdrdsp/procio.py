"""Bounded short-lived child processes for sdrdsp's probes and tool runs.

``subprocess.run(capture_output=True)`` keeps everything a child prints until
it exits; only the timeout limits it. A faulty driver probe, a replaced
decoder or a GNSS receiver stuck in a print loop could therefore fill memory
before its deadline. :func:`run_bounded` is the drop-in used instead: both
pipes are drained concurrently into byte ceilings, the child runs in its own
process group (a Windows console group ended with ``taskkill /T /F``), and
standard input is the null device.

sdrdsp is a standalone package and does not import the sdrbox controller, so
this mirrors ``sdrbox.processio.bounded_run`` rather than sharing it. The
classification of every capture is in ``docs/security-review.md`` ("Local
command output").

Result contract (same as ``subprocess.run(..., text=True)`` apart from the
bound):

* a missing executable raises :class:`OSError`; a deadline kills the group and
  raises :class:`subprocess.TimeoutExpired`;
* output is decoded as UTF-8 with invalid bytes replaced, and ``\\r\\n`` / ``\\r``
  become ``\\n`` as in text mode;
* a stream over its ceiling kills the group and returns code 125 with empty
  stdout and the reason in stderr, so a caller never parses a partial result.
  ``truncate=True`` keeps the stdout prefix, stderr tail and real exit code.
  Use it only for diagnostics that never decide success;
* when :data:`SLOTS` captures are already running, the call returns code 125
  at once ("child process limit reached") without starting anything;
* a pipe still held open by a descendant after the child exited is closed
  after a short grace and reported the same way as an overflow.
"""

from __future__ import annotations

import contextlib
import math
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

WINDOWS = sys.platform == "win32"
READ_CHUNK = 64 * 1024
PIPE_POLL_SECONDS = 0.05
# A pipe holds a few kB on Windows, and a child that is busy fills it again at once.
# Waiting a full poll after each read would hold it to some 100 kB/s.
PIPE_REFILL_SECONDS = 0.002
PIPE_DRAIN_GRACE = 0.5
TASKKILL_TIMEOUT = 2
# Ceilings for ordinary probes: far above any version string, CSV row set or
# JSON report they print, far below memory pressure.
STDOUT_MAX = 2 * 1024 * 1024
STDERR_MAX = 512 * 1024
OVERFLOW_CODE = 125
DEFAULT: Any = object()  # "use the module ceiling", distinct from None (discard)
# Aggregate budget: at most this many captures at once per process, so the
# retained output stays under SLOTS * (STDOUT_MAX + STDERR_MAX) = 20 MiB.
SLOTS = 8
_slots = threading.BoundedSemaphore(SLOTS)

if WINDOWS:
    GROUP: dict = {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)}
else:
    GROUP = {"start_new_session": True}


def kill_group(proc: Any) -> None:
    """End the child and everything it started; fall back to the leader."""
    try:
        if WINDOWS:
            result = subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=TASKKILL_TIMEOUT,
            )
            if result.returncode == 0:
                return
        else:
            os.killpg(proc.pid, getattr(signal, "SIGKILL", 9))
            return
    except (OSError, subprocess.SubprocessError):
        pass
    with contextlib.suppress(OSError):
        proc.kill()


def _chunks(stream: Any, cancel: threading.Event) -> Iterator[bytes]:
    """Pipe data as it arrives, in waits short enough to notice ``cancel``."""
    fd = stream.fileno()
    if WINDOWS:
        # select() cannot wait on anonymous pipes; PeekNamedPipe reports the
        # unread byte count without consuming it.
        import _winapi
        import msvcrt

        handle = msvcrt.get_osfhandle(fd)
        emptied = float("-inf")  # perf_counter: monotonic() ticks every 16 ms there
        while not cancel.is_set():
            try:
                available = _winapi.PeekNamedPipe(handle)[0]
                if not available:
                    if time.perf_counter() - emptied < PIPE_REFILL_SECONDS:
                        time.sleep(0)
                    else:
                        cancel.wait(PIPE_POLL_SECONDS)
                    continue
                chunk = os.read(fd, min(available, READ_CHUNK))
            except BrokenPipeError:
                return
            if not chunk:
                return
            yield chunk
            emptied = time.perf_counter()
        return

    import select

    poll = select.poll()
    poll.register(fd, select.POLLIN)
    while not cancel.is_set():
        if poll.poll(round(PIPE_POLL_SECONDS * 1000)):
            chunk = os.read(fd, READ_CHUNK)
            if not chunk:
                return
            yield chunk


def _text(data: bytearray) -> str:
    return data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")


def run_bounded(
    argv: Sequence[str],
    timeout: float | None,
    *,
    stdout_limit: Any = DEFAULT,
    stderr_limit: Any = DEFAULT,
    truncate: bool = False,
    cwd: str | os.PathLike | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``argv`` to completion with output ceilings (see the module docstring).

    A limit of ``None`` sends that stream to the null device; the default is
    :data:`STDOUT_MAX` / :data:`STDERR_MAX`, read at call time.
    """
    stdout_limit = STDOUT_MAX if stdout_limit is DEFAULT else stdout_limit
    stderr_limit = STDERR_MAX if stderr_limit is DEFAULT else stderr_limit
    if timeout is not None and timeout < 0:
        raise ValueError("timeout must be non-negative")
    limits = {"stdout": stdout_limit, "stderr": stderr_limit}
    if any(v is not None and v < 0 for v in limits.values()):
        raise ValueError("output limits must be non-negative")
    if not _slots.acquire(blocking=False):
        return subprocess.CompletedProcess(
            list(argv), OVERFLOW_CODE, "", "child process limit reached"
        )
    try:
        return _run(argv, timeout, limits, truncate, cwd, env)
    finally:
        _slots.release()


def _wait(proc: subprocess.Popen, timeout: float | None) -> int:
    """Wake on child exit, even when a descendant holds the output pipes open.

    On POSIX a timed Popen.wait() can sleep in exponentially longer steps
    (up to 50 ms). For a short decoder that can cost as much as decoding.
    A Linux pidfd becomes readable on exit. Popen still reaps the child and
    enforces the original deadline on systems without pidfd support.
    """
    if timeout is None or timeout <= 0 or WINDOWS or not hasattr(os, "pidfd_open"):
        return proc.wait(timeout=timeout)

    import select

    deadline = time.monotonic() + timeout
    try:
        fd = os.pidfd_open(proc.pid)
    except OSError:
        pass  # older kernel, sandbox, or child already reaped
    else:
        try:
            poll = select.poll()
            poll.register(fd, select.POLLIN)
            if proc.poll() is None:
                poll.poll(max(0, math.ceil((deadline - time.monotonic()) * 1000)))
        finally:
            os.close(fd)
    return proc.wait(timeout=max(0.0, deadline - time.monotonic()))


def _run(argv, timeout, limits, truncate, cwd, env) -> subprocess.CompletedProcess[str]:
    stdout_limit, stderr_limit = limits["stdout"], limits["stderr"]
    proc = subprocess.Popen(
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL if stdout_limit is None else subprocess.PIPE,
        stderr=subprocess.DEVNULL if stderr_limit is None else subprocess.PIPE,
        bufsize=0,
        cwd=cwd,
        env=None if env is None else dict(env),
        **GROUP,
    )
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    errors: list[str] = []
    lock = threading.Lock()
    cancel = threading.Event()
    killed = threading.Event()

    def stop() -> None:
        with lock:
            if killed.is_set():
                return
            killed.set()
        kill_group(proc)

    def fail(message: str) -> None:
        with lock:
            if not errors:
                errors.append(message)
        stop()

    def drain(name: str, stream: Any) -> None:
        target, limit = buffers[name], limits[name]
        over = False
        try:
            for chunk in _chunks(stream, cancel):
                room = limit - len(target)
                if truncate and name == "stderr" and len(chunk) > room:
                    del target[: len(chunk) - room]
                    target.extend(chunk[-limit:] if limit else b"")
                elif room:
                    target.extend(chunk[:room])
                if not over and len(chunk) > room:
                    over = True
                    if not truncate:
                        fail(f"child {name} exceeded {limit} bytes")
        except (OSError, ValueError) as exc:
            fail(f"cannot read child {name}: {exc}")

    threads = []
    try:
        for name in ("stdout", "stderr"):
            stream = getattr(proc, name)
            if stream is not None:
                thread = threading.Thread(
                    target=drain, args=(name, stream), name=f"sdrdsp-{name}", daemon=True
                )
                thread.start()
                threads.append(thread)
        timed_out = False
        try:
            returncode = _wait(proc, timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            stop()
            try:
                returncode = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    proc.kill()
                returncode = proc.wait(timeout=5)
        deadline = time.monotonic() + PIPE_DRAIN_GRACE
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        if any(thread.is_alive() for thread in threads):
            # A descendant inherited the pipe and outlived the child.
            cancel.set()
            fail("child output pipe remained open after the process exited")
            for thread in threads:
                thread.join(PIPE_DRAIN_GRACE + (TASKKILL_TIMEOUT if WINDOWS else 0))
    except BaseException:
        cancel.set()
        stop()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)
        raise
    finally:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
    if timed_out:
        raise subprocess.TimeoutExpired(list(argv), timeout)
    if errors:
        return subprocess.CompletedProcess(list(argv), OVERFLOW_CODE, "", errors[0])
    return subprocess.CompletedProcess(
        list(argv), returncode, _text(buffers["stdout"]), _text(buffers["stderr"])
    )
