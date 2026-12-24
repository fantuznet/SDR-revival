"""Run one vendor-tool step that reads or writes a radio's flash.

A flash step differs from a probe in two ways. Its output is a log to look at,
not data to parse, and stopping it halfway can leave a radio that does not
boot. bladeRF-cli logs a line for each 256-byte page, about 1.2 MB for one x115
FPGA region, so the log must neither stop the tool nor decide the result.

`run_step` prints that log while the tool runs, with the per-page lines cut
down to one line for each 10 %, and keeps only the newest part for the caller.
"""

from __future__ import annotations

import contextlib
import queue
import re
import shutil
import subprocess
import threading
from collections.abc import Callable, Sequence
from typing import Any

from .processio import MAX_LINE_BYTES, run_control

Runner = Callable[[Sequence[str], float], tuple[int, str]]

# libbladeRF, backend/usb/usb.c: "Reading page 1025 (0%)...", "Erasing block 4 (0%)..."
PROGRESS = re.compile(r"\b(Erasing|Reading|Writing) (?:page|block) \d+ \((\d{1,3})%\)")
PROGRESS_STEP = 10
# More than hackrf_spiflash's one line per 256 bytes for a whole 1 MB flash.
QUEUE_LINES = 10_000


class StepLog:
    """Print a tool's output live, without ever making the tool wait.

    The tool blocks when its pipe is full, and a terminal can stop taking
    output for minutes (Ctrl-S, a stalled SSH link). A separate thread
    does the printing from a bounded queue; lines that do not fit are counted.
    """

    def __init__(self, out: Any, lines: int = QUEUE_LINES):
        self._out = out
        self._queue: queue.Queue[str | None] = queue.Queue(maxsize=lines)
        self._pending = {"stdout": b"", "stderr": b""}
        self._progress = ("", -1)
        self._lock = threading.Lock()
        self.dropped = 0
        self._printer = threading.Thread(target=self._print, name="flash-log", daemon=True)
        self._printer.start()

    def feed(self, stream: str, chunk: bytes) -> None:
        *lines, rest = re.split(rb"[\r\n]", self._pending[stream] + chunk)
        if len(rest) > MAX_LINE_BYTES:
            lines.append(rest)
            rest = b""
        self._pending[stream] = rest
        for line in lines:
            self._line(line)

    def _line(self, raw: bytes) -> None:
        text = raw.decode("utf-8", "replace").rstrip()
        if not text:
            return
        with self._lock:
            if m := PROGRESS.search(text):
                what, percent = m.group(1), int(m.group(2))
                now = (what, percent // PROGRESS_STEP)
                # A one-page step starts at 100 %: its own log lines say enough.
                if now == self._progress or (percent == 100 and what != self._progress[0]):
                    return
                self._progress = now
                text = f"  {what.lower()} flash: {now[1] * PROGRESS_STEP}%"
            try:
                self._queue.put_nowait(text)
            except queue.Full:
                self.dropped += 1

    def _print(self) -> None:
        while (line := self._queue.get()) is not None:
            # A closed terminal must not end this thread: the tool still runs.
            with contextlib.suppress(OSError, ValueError):
                self._out.write(line + "\n")
                self._out.flush()

    def close(self) -> None:
        """After the tool has ended: print what is left."""
        for stream, rest in self._pending.items():
            self._pending[stream] = b""
            self._line(rest)
        self._queue.put(None)
        self._printer.join()
        if self.dropped:
            self._out.write(f"({self.dropped} log lines not shown)\n")


def run_live(argv: Sequence[str], timeout: float, out: Any) -> tuple[int, str]:
    """(exit code, newest stdout+stderr) of a step whose log goes to `out` as it comes."""
    if shutil.which(argv[0]) is None:
        text = f"({argv[0]} is not installed)"
        out.write(text + "\n")
        return 127, text
    log = StepLog(out)
    try:
        p = run_control(
            argv,
            timeout,
            finish_on_overflow=True,
            overflow_error=False,
            stderr_tail=True,
            on_output=log.feed,
        )
    except subprocess.TimeoutExpired:
        code, text = 124, f"({argv[0]} timed out after {timeout:.0f} s)"
    else:
        code, text = p.returncode, (p.stdout + p.stderr).strip()
    finally:
        log.close()
    if code in (124, 125) and text:  # sdrbox's own words, so not in the live log
        out.write(text + "\n")
    return code, text


def run_step(runner: Runner, argv: Sequence[str], timeout: float, out: Any) -> tuple[int, str]:
    """Run a flash step and show its output. A runner without `live` is a test double."""
    if live := getattr(runner, "live", None):
        return live(argv, timeout, out)
    code, text = runner(argv, timeout)
    if text:
        out.write(text + "\n")
    return code, text
