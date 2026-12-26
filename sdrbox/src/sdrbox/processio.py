"""Bounded binary readers for subprocess output.

Child processes are an input boundary: a faulty decoder or diagnostic tool can
write an unterminated line, fill both pipes, or print forever.  Text-mode
``readline`` and ``communicate`` retain that output without a ceiling.  These
helpers drain pipes concurrently, decode invalid UTF-8 predictably, and make
the caller decide how the whole process group is stopped on a limit breach.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import oscompat

READ_CHUNK = 64 * 1024
PIPE_POLL_SECONDS = 0.05
# A pipe holds a few kB on Windows, and a child that is busy fills it again at once.
# Waiting a full poll after each read would hold it to some 100 kB/s.
PIPE_REFILL_SECONDS = 0.002
PIPE_DRAIN_GRACE = 0.5
# A reader that detected overflow can already be stopping the tree on Windows.
PIPE_CANCEL_GRACE = PIPE_DRAIN_GRACE + (oscompat.TASKKILL_TIMEOUT if oscompat.WINDOWS else 0)
MAX_LINE_BYTES = 32 * 1024
CONTROL_STDOUT_MAX = 2 * 1024 * 1024
CONTROL_STDERR_MAX = 512 * 1024
CONTROL_SLOTS = 8
CONTROL_BUSY = "control command limit reached"
_control_slots = threading.BoundedSemaphore(CONTROL_SLOTS)
ADMIN_TIMEOUT = 600
PACKAGE_TIMEOUT = 3600


class OutputLineTooLong(RuntimeError):
    """A child emitted one line larger than the configured input budget."""


def _bytes(chunk: bytes | str) -> bytes:
    return chunk if isinstance(chunk, bytes) else chunk.encode("utf-8", "replace")


def _read(stream: Any, size: int) -> bytes | str:
    """Read available pipe bytes instead of waiting to fill a buffered read.

    ``BufferedReader.read(n)`` may wait for all ``n`` bytes while a child has
    already exceeded a smaller configured ceiling and gone to sleep. Reading
    its descriptor directly returns as soon as any pipe data is available.
    In-memory streams and test doubles fall back to their normal ``read``.
    """
    try:
        descriptor = stream.fileno()
    except (AttributeError, OSError, ValueError):
        return stream.read(size)
    return os.read(descriptor, size)


def _pipe_chunks(
    stream: Any,
    cancel: threading.Event,
    *,
    on_poll: Callable[[], None] | None = None,
    chunk_size: int = READ_CHUNK,
) -> Iterator[bytes]:
    """Read a single-owner pipe without blocking indefinitely in os.read.

    If a child exits and another process still owns the write end, closing
    the descriptor from a different thread need not interrupt a pending read.
    Wait for data or EOF in short, interruptible intervals instead.
    """
    try:
        fd = stream.fileno()
    except (AttributeError, OSError, ValueError):
        # In-memory streams used by test doubles.
        while not cancel.is_set() and (raw := stream.read(chunk_size)):
            if on_poll:
                on_poll()
            yield _bytes(raw)
        return

    if os.name == "nt":
        # Windows select() cannot wait on anonymous pipes. PeekNamedPipe
        # reports the unread count without consuming data (as in multiprocessing).
        import _winapi
        import msvcrt

        handle = msvcrt.get_osfhandle(fd)
        emptied = float("-inf")  # perf_counter: monotonic() ticks every 16 ms there
        while not cancel.is_set():
            if on_poll:
                on_poll()
            try:
                available = _winapi.PeekNamedPipe(handle)[0]
                if not available:
                    if time.perf_counter() - emptied < PIPE_REFILL_SECONDS:
                        time.sleep(0)
                    else:
                        cancel.wait(PIPE_POLL_SECONDS)
                    continue
                chunk = os.read(fd, min(available, chunk_size))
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
        if on_poll:
            on_poll()
        if poll.poll(round(PIPE_POLL_SECONDS * 1000)):
            chunk = os.read(fd, chunk_size)
            if not chunk:
                return
            yield chunk


def bounded_output_lines(
    stream: Any,
    maximum: int = MAX_LINE_BYTES,
    chunk_size: int = READ_CHUNK,
    *,
    on_poll: Callable[[], None] | None = None,
    marks: bytes = b"",
) -> Iterator[str]:
    """Yield newline-stripped UTF-8 lines without an unbounded ``readline``.

    Binary streams are preferred.  Accepting text chunks as well keeps the
    helper usable with small test doubles and third-party ``Popen`` wrappers.
    A final unterminated line is yielded; invalid UTF-8 is replaced.
    With on_poll the owner can check a deadline even on an idle pipe.
    With marks (streamloss.py) a line that holds nothing but these bytes, an
    "O" among them, is passed on once the pipe is empty: nobody ever ends it.
    """
    if maximum < 0 or chunk_size <= 0:
        raise ValueError("output limits must be positive")

    def decoded(line: bytearray) -> str:
        # Pipes are opened in binary mode so Windows CRLF remains visible.
        # A caller asking for newline-stripped lines should not have to carry
        # a platform-specific trailing CR through log matching and JSON
        # parsing. Preserve embedded carriage returns used by progress output.
        if line.endswith(b"\r"):
            line = line[:-1]
        return line.decode("utf-8", "replace")

    def chunks() -> Iterator[bytes]:
        if on_poll is None:
            while raw := _read(stream, chunk_size):
                yield _bytes(raw)
        else:
            yield from _pipe_chunks(
                stream, threading.Event(), on_poll=on_poll, chunk_size=chunk_size
            )

    pending = bytearray()
    for chunk in chunks():
        start = 0
        while True:
            newline = chunk.find(b"\n", start)
            end = len(chunk) if newline < 0 else newline
            part = chunk[start:end]
            if len(pending) + len(part) > maximum:
                raise OutputLineTooLong(f"child output line exceeded {maximum} bytes")
            pending.extend(part)
            if newline < 0:
                break
            yield decoded(pending)
            pending.clear()
            start = newline + 1
        if marks and len(chunk) < chunk_size and b"O" in pending and not pending.strip(marks):
            yield decoded(pending)
            pending.clear()
    if pending:
        yield decoded(pending)


@dataclass(frozen=True)
class ProcessOutput:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    error: str | None = None


def bounded_run(
    argv: Sequence[str],
    timeout: float | None,
    *,
    stdout_limit: int,
    stderr_limit: int,
    popen: Callable[..., Any] = subprocess.Popen,
    cwd: str | None = None,
    env: Mapping[str, str] | None = None,
    confirmation: str | None = None,
    supervised: bool = False,
    finish_on_overflow: bool = False,
    overflow_error: bool = True,
    stderr_tail: bool = False,
    status_only: bool = False,
    on_output: Callable[[str, bytes], None] | None = None,
    idle_timeout: float | None = None,
) -> ProcessOutput:
    """Run a command in a killable group, without inheriting terminal input.

    A prelaunch tuner stays in its supervisor's group so stopping the station
    reaches the tuner too. Only rtl_eeprom needs an explicit, two-byte reply.
    For operations such as firmware writes, discard excess diagnostics until
    completion or the original deadline instead of interrupting a write.
    """
    if confirmation not in (None, "y\n"):
        raise ValueError("unexpected control command input")
    if stdout_limit < 0 or stderr_limit < 0 or (timeout is not None and timeout < 0):
        raise ValueError("output limits and timeout must be non-negative")
    output = subprocess.DEVNULL if status_only else subprocess.PIPE
    command, env = oscompat.direct(argv, env)
    proc = popen(
        command,
        stdin=subprocess.DEVNULL if confirmation is None else subprocess.PIPE,
        stdout=output,
        stderr=output,
        bufsize=0,
        cwd=cwd,
        env=env,
        **({} if supervised else oscompat.GROUP),
    )

    def stop() -> None:
        if supervised:
            proc.kill()
        else:
            oscompat.signal_group(proc.pid, oscompat.SIGKILL, fallback=proc.kill)

    try:
        if confirmation is not None:
            # This is always smaller than an empty pipe's capacity.
            with proc.stdin, contextlib.suppress(BrokenPipeError):
                proc.stdin.write(confirmation.encode("ascii"))
        return bounded_communicate(
            proc,
            timeout,
            stdout_limit=stdout_limit,
            stderr_limit=stderr_limit,
            stop=stop,
            finish_on_overflow=finish_on_overflow,
            overflow_error=overflow_error,
            stderr_tail=stderr_tail,
            on_output=on_output,
            idle_timeout=idle_timeout,
        )
    except BaseException:
        with contextlib.suppress(OSError):
            stop()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)
        raise
    finally:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()


def run_control(
    argv: Sequence[str], timeout: float | None, **options: Any
) -> subprocess.CompletedProcess[str]:
    """Text adapter for local controls. Never parse partial output as success."""
    if not _control_slots.acquire(blocking=False):
        return subprocess.CompletedProcess(argv, 125, "", CONTROL_BUSY)
    try:
        result = bounded_run(
            argv,
            timeout,
            stdout_limit=CONTROL_STDOUT_MAX,
            stderr_limit=CONTROL_STDERR_MAX,
            **options,
        )
    finally:
        _control_slots.release()
    if result.timed_out:
        raise subprocess.TimeoutExpired(argv, timeout or options.get("idle_timeout") or 0)
    if result.error:
        return subprocess.CompletedProcess(argv, 125, "", result.error)
    return subprocess.CompletedProcess(argv, result.returncode, result.stdout, result.stderr)


def run_admin(cmd: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
    """Shared noninteractive maintenance runner for profiles, storage and cleanup."""
    # Package installation can legitimately print many MiB. Only its exit
    # status is inspected, so skip both pipes entirely.
    packages = cmd[:2] in (["apt-get", "update"], ["apt-get", "install"])
    try:
        return run_control(
            cmd,
            timeout=PACKAGE_TIMEOUT if packages else ADMIN_TIMEOUT,
            status_only=packages,
            finish_on_overflow=True,
            **options,
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]}: not installed")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"{cmd[0]}: timed out")


def bounded_communicate(
    proc: Any,
    timeout: float | None,
    *,
    stdout_limit: int,
    stderr_limit: int,
    stop: Callable[[], None] | None = None,
    finish_on_overflow: bool = False,
    overflow_error: bool = True,
    stderr_tail: bool = False,
    on_output: Callable[[str, bytes], None] | None = None,
    idle_timeout: float | None = None,
) -> ProcessOutput:
    """Drain both pipes with exact retained-byte ceilings.

    ``timeout`` is a total process wait (``None`` keeps the caller's existing
    lifetime policy).  ``idle_timeout`` ends a process that has written nothing
    for that long, however long it runs otherwise.  On timeout, fatal overflow or a pipe read failure, ``stop``
    is called once; it should terminate the complete process group when the
    child can launch descendants.  Output at or below each limit is retained
    in full, which preserves JSON-at-the-end protocols. With ``stderr_tail``,
    keep the newest diagnostic bytes, even while draining after overflow.
    This does not change which errors stop the process.

    ``overflow_error=False`` (only with ``finish_on_overflow``) is for a caller
    that judges the operation by its exit code and its results, not by parsing
    this output: the excess is dropped and the result carries no error.
    ``on_output`` gets every chunk (stream name, bytes) on the reader threads.
    It must return at once, since the child waits while a pipe is full.
    Its exceptions are ignored.
    """
    if not overflow_error and not finish_on_overflow:
        raise ValueError("overflow_error=False needs finish_on_overflow")
    if stdout_limit < 0 or stderr_limit < 0 or (timeout is not None and timeout < 0):
        raise ValueError("output limits and timeout must be non-negative")
    stopper = stop or proc.kill
    stopped = threading.Event()
    cancel = threading.Event()
    lock = threading.Lock()
    errors: list[str] = []
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    limits = {"stdout": stdout_limit, "stderr": stderr_limit}
    heard = time.monotonic()  # when the child last wrote something
    silent = False  # which limit ran out: idle_timeout, or the total timeout

    def stop_once() -> None:
        if stopped.is_set():
            return
        with lock:
            if stopped.is_set():
                return
            stopped.set()
        # A platform-specific group stopper may itself invoke an unavailable
        # helper (for example taskkill on a stripped-down Windows image). Fall
        # back to the leader so an overflow cannot leave ``wait`` blocked.
        try:
            stopper()
        except Exception:
            with contextlib.suppress(OSError, ProcessLookupError):
                proc.kill()

    def fail(message: str, *, terminate: bool = True) -> None:
        with lock:
            if not errors:
                errors.append(message)
        if terminate:
            stop_once()

    def wait() -> int:
        """The exit code. TimeoutExpired at the deadline, or after a silent idle_timeout."""
        nonlocal silent
        if idle_timeout is None:
            return proc.wait(timeout=timeout)
        while True:
            limit = min(deadline, heard + idle_timeout)
            try:
                return proc.wait(timeout=max(0.0, limit - time.monotonic()))
            except subprocess.TimeoutExpired:
                quiet_until = heard + idle_timeout
                if time.monotonic() >= min(deadline, quiet_until):
                    silent = quiet_until < deadline
                    raise

    def drain(name: str, stream: Any) -> None:
        nonlocal heard
        target, limit = buffers[name], limits[name]
        overflow = False
        try:
            for chunk in _pipe_chunks(stream, cancel):
                heard = time.monotonic()
                if on_output is not None:
                    with contextlib.suppress(Exception):
                        on_output(name, chunk)
                room = limit - len(target)
                if stderr_tail and name == "stderr" and len(chunk) > room:
                    # Drop older bytes before appending to stay within the budget.
                    del target[: len(chunk) - room]
                    target.extend(chunk[-limit:] if limit else b"")
                elif room:
                    target.extend(chunk[:room])
                if not overflow and len(chunk) > room:
                    overflow = True
                    if overflow_error:
                        fail(
                            f"child {name} exceeded {limit} bytes",
                            terminate=not finish_on_overflow,
                        )
        except (OSError, ValueError) as exc:
            fail(f"cannot read child {name}: {exc}")

    threads = []

    def join_readers(deadline: float) -> None:
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))

    timed_out = False
    deadline = time.monotonic() + timeout if timeout is not None else float("inf")
    try:
        for name in ("stdout", "stderr"):
            stream = getattr(proc, name, None)
            if stream is None:
                continue
            thread = threading.Thread(
                target=drain,
                args=(name, stream),
                name=f"child-{name}-{getattr(proc, 'pid', 'unknown')}",
                daemon=True,
            )
            thread.start()
            threads.append(thread)

        try:
            returncode = wait()
        except subprocess.TimeoutExpired:
            timed_out = True
            stop_once()
            try:
                returncode = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                # A caller may have supplied only a graceful stop callback.
                with contextlib.suppress(OSError, ProcessLookupError):
                    proc.kill()
                returncode = proc.wait(timeout=5)

        # Both readers share one grace period to consume the final pipe data.
        join_readers(min(deadline, time.monotonic() + PIPE_DRAIN_GRACE))
    finally:
        if any(thread.is_alive() for thread in threads):
            cancel.set()
            fail("child output pipe remained open after the process exited")
            join_readers(time.monotonic() + PIPE_CANCEL_GRACE)
            for name in ("stdout", "stderr"):
                stream = getattr(proc, name, None)
                if stream is not None:
                    with contextlib.suppress(OSError, ValueError):
                        stream.close()

    error = errors[0] if errors else None
    if timed_out:
        error = (
            f"child wrote nothing for {idle_timeout:g} seconds"
            if silent
            else f"child exceeded the {timeout:g}-second limit"
        )
    return ProcessOutput(
        returncode=returncode,
        stdout=buffers["stdout"].decode("utf-8", "replace"),
        stderr=buffers["stderr"].decode("utf-8", "replace"),
        timed_out=timed_out,
        error=error,
    )
