"""Start jobs, restart them when they die, stop them cleanly.

Every job holds a lease on its device while it runs. Jobs without a
command ("held") just keep the lease, for a device given to OpenWebRX+ or
kept free for SDR++ and GNU Radio.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from . import oscompat
from .leases import LeaseManager

BACKOFF = (1, 2, 5, 10, 30)
# A run at least this long counts as healthy: the crash streak starts again,
# so a decoder that dies once a day is restarted every time, while one that
# dies on start is given up after max_restarts.
STABLE_AFTER = 300.0
# How a shell (or env, or a decoder pipeline) says a program is not there.
# Restarting cannot help, so the job fails at once and says what to install.
NOT_FOUND = re.compile(
    r"^(?:\S*/)?(?:bash|sh|dash|env|exec|nice|ionice|stdbuf|timeout)"
    r"(?:: line \d+)?:(?: \d+:)? [\u2018'\"]?((?:\S*/)?[\w.+-]+)[\u2019'\"]?: "
    r"(?:command not found|not found|No such file or directory)$"
)
# A radio just handed over from another job (or from OpenWebRX+, which lets
# go only when the bridge restarts it) can still be open for a few seconds.
# A job that exits during this window is retried every HANDOVER_RETRY
# seconds without counting towards giving up.
HANDOVER = 45.0
HANDOVER_RETRY = 2.0


@dataclass
class Job:
    name: str
    device: str
    argv: list[str] | None
    restart: bool = True
    state: str = "starting"  # starting running restarting held finished failed stopped
    restarts: int = 0  # all restarts since the job was started
    streak: int = 0  # restarts since the last healthy run
    pid: int | None = None
    exit_code: int | None = None
    started_at: float = field(default_factory=time.time)
    handover_until: float = 0.0  # time.monotonic() until which exits are free retries
    log: deque = field(default_factory=lambda: deque(maxlen=200))
    messages: deque = field(default_factory=lambda: deque(maxlen=500))
    missing: str | None = None  # a program the job needs that is not installed

    def summary(self) -> dict:
        return {
            "name": self.name,
            "device": self.device,
            "state": self.state,
            "command": self.argv,
            "restarts": self.restarts,
            "pid": self.pid,
            "exit_code": self.exit_code,
            "started_at": self.started_at,
            "log_tail": list(self.log)[-20:],
            "missing": self.missing,
        }


class Supervisor:
    def __init__(
        self,
        leases: LeaseManager,
        max_restarts: int = 5,
        backoff: tuple[float, ...] = BACKOFF,
        on_message: Callable[[Job, dict], None] | None = None,
        stable_after: float = STABLE_AFTER,
        handover_retry: float = HANDOVER_RETRY,
    ):
        self.leases = leases
        self.handover_retry = handover_retry
        self.max_restarts = max_restarts
        self.stable_after = stable_after
        self.backoff = backoff
        self.on_message = on_message
        self.on_line: Callable[[Job, str], None] | None = None  # lines that are not JSON
        self._jobs: dict[str, Job] = {}
        self._procs: dict[str, subprocess.Popen] = {}
        self._stops: dict[str, threading.Event] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

    # -- public -----------------------------------------------------------
    def start(
        self,
        name: str,
        device: str,
        argv: list[str] | None,
        restart: bool = True,
        handover: float = 0.0,
    ) -> Job:
        """Start a job. `handover` > 0: the radio was just taken from someone
        else, so exits in the first `handover` seconds are retried quickly and
        do not count towards giving up (the radio is likely still busy)."""
        with self._lock:
            old = self._jobs.get(name)
            if old and old.state in ("starting", "running", "restarting", "held"):
                return old
        self.leases.acquire(device, name)  # raises DeviceBusy
        job = Job(name=name, device=device, argv=argv, restart=restart)
        if handover > 0:
            job.handover_until = time.monotonic() + handover
        with self._lock:
            self._jobs[name] = job
        if argv is None:
            job.state = "held"
            return job
        stop = threading.Event()
        thread = threading.Thread(
            target=self._run, args=(job, stop), name=f"job-{name}", daemon=True
        )
        with self._lock:
            self._stops[name] = stop
            self._threads[name] = thread
        thread.start()
        return job

    def stop(self, name: str, timeout: float = 5.0) -> Job | None:
        with self._lock:
            job = self._jobs.get(name)
            stop = self._stops.pop(name, None)
            thread = self._threads.pop(name, None)
            if stop:
                stop.set()  # under the lock: _run sees it or we see its process
            proc = self._procs.get(name)
        if job is None:
            return None
        if proc and proc.poll() is None:
            _signal_group(proc, signal.SIGTERM)
            try:
                proc.wait(timeout)
            except subprocess.TimeoutExpired:
                _signal_group(proc, oscompat.SIGKILL)
                proc.wait()
        if thread:
            thread.join(timeout + 1)
        if job.state not in ("finished", "failed"):
            job.state = "stopped"
        self.leases.release(job.device, name)
        return job

    def stop_all(self) -> None:
        for name in list(self._jobs):
            self.stop(name)

    def get(self, name: str) -> Job | None:
        return self._jobs.get(name)

    def jobs(self) -> dict[str, Job]:
        with self._lock:
            return dict(self._jobs)

    def active_on(self, device: str) -> list[Job]:
        return [
            j
            for j in self.jobs().values()
            if j.device == device and j.state in ("starting", "running", "restarting", "held")
        ]

    # -- internals --------------------------------------------------------
    def _run(self, job: Job, stop: threading.Event) -> None:
        while not stop.is_set():
            job.missing = None
            try:
                proc = subprocess.Popen(
                    job.argv,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    # Decoders print raw bytes now and then (a corrupt frame,
                    # a Latin-1 name): a strict decoder would kill this reader
                    # and leave the job "running" with nobody reading its pipe.
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    **oscompat.GROUP,
                )
            except OSError as exc:
                job.log.append(f"cannot start: {exc}")
                if isinstance(exc, FileNotFoundError) and job.argv:
                    job.missing = os.path.basename(job.argv[0])
                code = 127
            else:
                with self._lock:
                    self._procs[job.name] = proc
                    if stop.is_set():  # stopped while starting
                        _signal_group(proc, signal.SIGTERM)
                job.pid, job.state = proc.pid, "running"
                began = time.monotonic()
                for line in proc.stdout:  # type: ignore[union-attr]
                    self._line(job, line.rstrip("\n"))
                code = proc.wait()
                with self._lock:
                    self._procs.pop(job.name, None)
                if time.monotonic() - began >= self.stable_after:
                    job.streak = 0
            job.exit_code, job.pid = code, None
            if stop.is_set():
                return
            if code != 0 and (job.missing or code == 127):
                job.state = "failed"
                what = job.missing or (os.path.basename(job.argv[0]) if job.argv else "?")
                job.missing = what
                job.log.append(
                    f"{what} is not installed: not restarting "
                    "(see `sdrbox extras` for what to install)"
                )
                break
            if code != 0 and time.monotonic() < job.handover_until:
                job.restarts += 1
                job.state = "restarting"
                job.log.append(
                    f"exited with {code} right after taking over the radio "
                    f"(still busy?); retry in {self.handover_retry:g}s"
                )
                if stop.wait(self.handover_retry):
                    return
                continue
            if not job.restart:
                job.state = "finished" if code == 0 else "failed"
                break
            if job.streak >= self.max_restarts:
                job.state = "failed"
                job.log.append(f"gave up after {job.streak} restarts")
                break
            delay = self.backoff[min(job.streak, len(self.backoff) - 1)]
            job.restarts += 1
            job.streak += 1
            job.state = "restarting"
            job.log.append(f"exited with {code}; restart {job.restarts} in {delay:g}s")
            if stop.wait(delay):
                return
        self.leases.release(job.device, job.name)

    def _line(self, job: Job, line: str) -> None:
        job.log.append(line)
        if "found" in line or "No such file" in line:
            m = NOT_FOUND.match(line.strip())
            if m:
                job.missing = os.path.basename(m.group(1))
        if line.startswith("{"):
            try:
                msg = json.loads(line)
            except ValueError:
                msg = None
            if isinstance(msg, dict):
                job.messages.append(msg)
                if self.on_message:
                    self.on_message(job, msg)
                return
        if self.on_line:
            self.on_line(job, line)


def _signal_group(proc: subprocess.Popen, sig: int) -> None:
    oscompat.signal_group(proc.pid, sig)
