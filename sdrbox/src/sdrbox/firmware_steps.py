"""Run one vendor-tool step that reads or writes a radio's flash.

A flash step differs from a probe in two ways. Its output is a log to look at,
not data to parse, and stopping it halfway can leave a radio that does not
boot. bladeRF-cli logs a line for each 256-byte page, about 1.2 MB for one x115
FPGA region, so the log must neither stop the tool nor decide the result.

`run_step` prints that log while the tool runs, with the per-page lines cut
down to one line for each 10 %, and keeps only the newest part for the caller.
While a step writes, Ctrl-C, `kill` and a closed terminal wait until the tool
has ended. A step may take as long as it needs, as long as it writes a log
line now and then.
"""

from __future__ import annotations

import contextlib
import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from itertools import pairwise
from typing import Any

from .processio import MAX_LINE_BYTES, run_control

Runner = Callable[[Sequence[str], float], tuple[int, str]]

# libbladeRF, backend/usb/usb.c: "Reading page 1025 (0%)...", "Erasing block 4 (0%)..."
PROGRESS = re.compile(r"\b(Erasing|Reading|Writing) (?:page|block) \d+ \((\d{1,3})%\)")
PROGRESS_STEP = 10
# More than hackrf_spiflash's one line per 256 bytes for a whole 1 MB flash.
QUEUE_LINES = 10_000
LONG_STEP = 10.0  # seconds; longer steps say how long they took

# What makes a vendor tool write to a radio's flash. bladeRF-cli's lower case
# -l only loads the FPGA's RAM.
WRITE_OPTIONS = {
    "bladeRF-cli": ("-f", "-L"),
    "hackrf_spiflash": ("-w",),
    "airspy_spiflash": ("-w",),
}
WRITE_COMMANDS = ("flash_restore ",)  # bladeRF-cli -e "..."
HELD = [
    getattr(signal, n) for n in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, n)
]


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

    def say(self, text: str) -> None:
        """A line of sdrbox's own, from a signal handler: it must not wait either."""
        with contextlib.suppress(queue.Full):
            self._queue.put_nowait(text)

    def close(self) -> None:
        """After the tool has ended: print what is left."""
        for stream, rest in self._pending.items():
            self._pending[stream] = b""
            self._line(rest)
        self._queue.put(None)
        self._printer.join()
        if self.dropped:
            self._out.write(f"({self.dropped} log lines not shown)\n")


def writes_flash(argv: Sequence[str]) -> bool:
    """Would stopping this step halfway leave a half-written radio?"""
    options = WRITE_OPTIONS.get(os.path.basename(argv[0]).removesuffix(".exe"), ())
    for before, arg in pairwise(argv):
        if arg in options or (before == "-e" and arg.startswith(WRITE_COMMANDS)):
            return True
    return False


@contextlib.contextmanager
def hold_signals(say: Callable[[str], None]) -> Iterator[list[int]]:
    """Note Ctrl-C, SIGTERM and a closed terminal instead of acting on them.

    The caller acts on the first one after the tool has ended. The tool has a
    process group (on Windows a console group) of its own, so the terminal's
    Ctrl-C does not reach it directly. SIGKILL can't be held.
    """
    held: list[int] = []

    def note(signum: int, _frame: Any) -> None:
        held.append(signum)
        say(
            "The radio's flash is being written: not stopping before the tool has ended. "
            "Leave the radio plugged in."
        )

    old = {}
    if threading.current_thread() is threading.main_thread():
        for signum in HELD:
            if signal.getsignal(signum) is not signal.SIG_IGN:  # nohup stays nohup
                old[signum] = signal.signal(signum, note)
    try:
        yield held
    finally:
        for signum, handler in old.items():
            signal.signal(signum, signal.SIG_DFL if handler is None else handler)


def _took(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes} min {rest} s" if minutes else f"{rest} s"


def run_live(argv: Sequence[str], timeout: float, out: Any) -> tuple[int, str]:
    """(exit code, newest stdout+stderr) of a step whose log goes to `out` as it comes.

    `timeout` is the longest silence allowed, not the longest run: no real
    write times are known for every board, and the xA9's FPGA region is 3.6
    times the x115's.
    """
    if shutil.which(argv[0]) is None:
        text = f"({argv[0]} is not installed)"
        out.write(text + "\n")
        return 127, text
    log = StepLog(out)
    begin = time.monotonic()
    with hold_signals(log.say) if writes_flash(argv) else contextlib.nullcontext([]) as held:
        try:
            p = run_control(
                argv,
                None,
                idle_timeout=timeout,
                finish_on_overflow=True,
                overflow_error=False,
                stderr_tail=True,
                on_output=log.feed,
            )
        except subprocess.TimeoutExpired:
            code, text = 124, f"({argv[0]} timed out: no output for {timeout:.0f} s)"
        else:
            code, text = p.returncode, (p.stdout + p.stderr).strip()
        finally:
            log.close()
    took = time.monotonic() - begin
    with contextlib.suppress(OSError, ValueError) if held else contextlib.nullcontext():
        if code in (124, 125) and text:  # sdrbox's own words, so not in the live log
            out.write(text + "\n")
        if took >= LONG_STEP:
            out.write(f"  took {_took(took)}\n")
        if held:
            tool = os.path.basename(argv[0])
            advice = (
                "Readback unverified. Keep the receiver connected and contact Airspy "
                "before disconnecting or retrying."
                if tool.removesuffix(".exe") == "airspy_spiflash"
                else "Replug the radio, then run: sdrbox firmware status"
            )
            out.write(f"{tool} has ended (exit {code}). Stopping now. {advice}\n")
            out.flush()
    if held:
        signal.raise_signal(held[0])
    return code, text


def run_step(runner: Runner, argv: Sequence[str], timeout: float, out: Any) -> tuple[int, str]:
    """Run a flash step and show its output. `timeout` is the longest silence. A runner without `live` is a test double."""
    if live := getattr(runner, "live", None):
        return live(argv, timeout, out)
    code, text = runner(argv, timeout)
    if text:
        out.write(text + "\n")
    return code, text
