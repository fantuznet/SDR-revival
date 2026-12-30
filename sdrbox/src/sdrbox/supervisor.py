"""Start jobs, restart them when they die, stop them cleanly.

Every job holds a lease on its device while it runs. Jobs without a
command ("held") just keep the lease, for a device given to OpenWebRX+ or
kept free for SDR++ and GNU Radio.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from . import flowhealth, oscompat, safejson, stationlimits, streamloss, wintree
from .leases import DeviceBusy, Lease, LeaseManager
from .processio import (
    READ_CHUNK,
    OutputLineTooLong,
    bounded_output_lines,
)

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
log = logging.getLogger(__name__)
# What a start can lack for a moment: tried again like a program that ended with an error,
# not given up like one that is not installed.
PASSING = {errno.ENOMEM, errno.EAGAIN, errno.EMFILE, errno.ENFILE, errno.EIO, errno.ENOSPC}
SHORT_OF_SOMETHING = 75
# A radio just handed over from another job (or from OpenWebRX+, which lets
# go only when the bridge restarts it) can still be open for a few seconds.
# A job that exits during this window is retried every HANDOVER_RETRY
# seconds without counting towards giving up.
HANDOVER = 45.0
HANDOVER_RETRY = 2.0
# After SIGKILL, wait at most this long for the process to go. One stuck in an
# uninterruptible USB call never goes; it must not hold up stop or shutdown.
KILL_WAIT = 2.0
# Decoder output is an input boundary: a broken child can otherwise write one
# unterminated line until TextIOWrapper.readline() consumes all available RAM.
# Most decoder events are a few hundred bytes. One look of the network watch is a line
# too, and holds every channel of a slice with its neighbours: 40 kB for 16 TETRA cells.
MAX_OUTPUT_LINE_BYTES = 256 * 1024
OUTPUT_READ_CHUNK = READ_CHUNK
MAX_LOG_LINE_CHARS = 8 * 1024
MAX_CACHED_MESSAGES = 100
MAX_CACHED_MESSAGE_BYTES = 1024 * 1024
MAX_SHARED_CAPTURES = 8
MAX_EDGE_IQ = 1


@dataclass
class Job:
    name: str
    device: str
    argv: list[str] | None
    restart: bool = True
    state: str = "starting"  # starting running restarting held stopping finished failed stopped
    restarts: int = 0  # all restarts since the job was started
    streak: int = 0  # restarts since the last healthy run
    pid: int | None = None
    exit_code: int | None = None
    started_at: float = field(default_factory=time.time)
    handover_until: float = 0.0  # time.monotonic() until which exits are free retries
    log: deque = field(default_factory=lambda: deque(maxlen=200))
    messages: deque = field(default_factory=lambda: deque(maxlen=MAX_CACHED_MESSAGES))
    _message_sizes: deque = field(default_factory=deque, repr=False)
    _message_bytes: int = field(default=0, repr=False)
    missing: str | None = None  # a program the job needs that is not installed
    # This job's own hold on the device: giving it back cannot free a lease a
    # newer job of the same name took meanwhile.
    lease: Lease | None = field(default=None, repr=False, compare=False)
    _on_late_stop: Callable[[Job], None] | None = field(default=None, repr=False, compare=False)
    flow_watch: flowhealth.Watch | None = None
    stalls: int = 0
    stall_error: bool = False
    limits: dict[str, int] | None = None
    limit_error: bool = False
    shared_capture: bool = False
    edge_iq: bool = False
    _scope: stationlimits.Scope | None = field(default=None, repr=False, compare=False)
    _tree: wintree.Tree | None = field(default=None, repr=False, compare=False)  # Windows

    def cache_message(self, message: dict, encoded_bytes: int) -> None:
        """Keep a small recent sample without retaining an input-sized history."""
        if encoded_bytes > MAX_CACHED_MESSAGE_BYTES:
            return
        while self.messages and (
            len(self.messages) >= MAX_CACHED_MESSAGES
            or self._message_bytes + encoded_bytes > MAX_CACHED_MESSAGE_BYTES
        ):
            self.messages.popleft()
            self._message_bytes -= self._message_sizes.popleft()
        self.messages.append(message)
        self._message_sizes.append(encoded_bytes)
        self._message_bytes += encoded_bytes

    def summary(self) -> dict:
        return {
            "name": self.name,
            "device": self.device,
            "state": self.state,
            "command": self.argv,
            "restarts": self.restarts,
            "stall_timeout": self.flow_watch.timeout if self.flow_watch else None,
            "stalls": self.stalls,
            "stall_error": self.stall_error,
            "limit_error": self.limit_error,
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
        kill_wait: float = KILL_WAIT,
    ):
        self.leases = leases
        self.kill_wait = kill_wait
        self.handover_retry = handover_retry
        self.max_restarts = max_restarts
        self.stable_after = stable_after
        self.backoff = backoff
        self.on_message = on_message
        self.on_line: Callable[[Job, str], None] | None = None  # lines that are not JSON
        # Overflows the job's radio reported (streamloss.py), as they come.
        self.on_lost: Callable[[Job, int], None] | None = None
        self._jobs: dict[str, Job] = {}
        self._procs: dict[str, subprocess.Popen] = {}
        self._stops: dict[str, threading.Event] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

    # -- public -----------------------------------------------------------
    def check_capacity(
        self,
        name: str,
        device: str,
        flow_watch: flowhealth.Watch | None = None,
        shared_capture: bool = False,
        edge_iq: bool = False,
        limits: dict[str, int] | None = None,
    ) -> None:
        """Preflight a handover before the manager stops the old receiver."""
        with self._lock:
            old = self._jobs.get(name)
            if old and old.state == "stopping":
                raise DeviceBusy(old.device, name)
            self._check_slots(flow_watch, shared_capture, edge_iq, limits, replacing=device)

    def _check_slots(self, flow_watch, shared_capture, edge_iq, limits, replacing=None):
        # Called under _lock. Include retries and delayed stops until the
        # supervising thread relinquishes its slot. No queued work.
        for key, requested, label, cap in (
            ("flow_watch", flow_watch, "station health monitor", flowhealth.MAX_WATCHES),
            ("shared_capture", shared_capture, "shared capture", MAX_SHARED_CAPTURES),
            ("edge_iq", edge_iq, "edge IQ", MAX_EDGE_IQ),
            ("limits", limits, "station limits", stationlimits.MAX_SCOPES),
        ):
            if not requested:
                continue
            used = sum(
                1
                for n in self._threads
                if self._jobs[n].device != replacing and getattr(self._jobs[n], key)
            )
            if used >= cap:
                raise DeviceBusy(label, f"{cap} active radio job{'s' if cap != 1 else ''}")

    def start(
        self,
        name: str,
        device: str,
        argv: list[str] | None,
        restart: bool = True,
        handover: float = 0.0,
        flow_watch: flowhealth.Watch | None = None,
        limits: dict[str, int] | None = None,
        shared_capture: bool = False,
        edge_iq: bool = False,
    ) -> Job:
        """Start a job. `handover` > 0: the radio was just taken from someone
        else, so exits in the first `handover` seconds are retried quickly and
        do not count towards giving up (the radio is likely still busy)."""
        with self._lock:
            old = self._jobs.get(name)
            if old and old.state == "stopping":
                # The same owner can normally acquire a second hold. A child
                # that has not exited yet must keep this name to itself.
                raise DeviceBusy(old.device, name)
            if old and old.state in ("starting", "running", "restarting", "held"):
                return old
            self._check_slots(flow_watch, shared_capture, edge_iq, limits)
            lease = self.leases.acquire(device, name)  # raises DeviceBusy
            job = Job(
                name=name,
                device=device,
                argv=argv,
                restart=restart and not edge_iq,
                lease=lease,
                flow_watch=flow_watch,
                limits=limits,
                shared_capture=shared_capture,
                edge_iq=edge_iq,
            )
            if handover > 0 and not edge_iq:
                job.handover_until = time.monotonic() + handover
            self._jobs[name] = job
            if argv is None:
                job.state = "held"
                return job
            stop = threading.Event()
            thread = threading.Thread(
                target=self._run, args=(job, stop), name=f"job-{name}", daemon=True
            )
            self._stops[name] = stop
            self._threads[name] = thread
            try:
                thread.start()
            except RuntimeError:
                del self._threads[name], self._stops[name]
                job.state = "failed"
                self.leases.release(device, name, lease)
                raise
        return job

    def stop(
        self,
        name: str,
        timeout: float = 5.0,
        *,
        on_late_stop: Callable[[Job], None] | None = None,
    ) -> Job | None:
        """With a listener, report a pending stop as DeviceBusy and notify
        the listener when the worker actually gives the radio back."""
        job = self._stop_many([name], timeout).get(name)
        if job is not None and on_late_stop is not None:
            with self._lock:
                if job.state == "stopping":
                    job._on_late_stop = on_late_stop
                    raise DeviceBusy(job.device, name)
        return job

    def stop_all(self, timeout: float = 5.0) -> None:
        """Stop every job: signal all of them first, then wait once.

        Stopping them one after another took up to ~11 s each, which several
        radios turn into more than sdrbox.service's TimeoutStopSec."""
        self._stop_many(list(self.jobs()), timeout)

    def _stop_many(self, names: list[str], timeout: float) -> dict[str, Job]:
        """SIGTERM every job, wait up to ``timeout`` for all, SIGKILL what is
        left and wait at most ``kill_wait`` more: a process stuck in the kernel
        (D state on a wedged USB device) stays leased to its worker until it
        exits. The caller, which may hold Manager's lock, can still return."""
        pending = []
        out = {}
        for name in names:
            with self._lock:
                job = self._jobs.get(name)
                if job is None:
                    continue
                out[name] = job
                if job.state == "stopping":
                    continue  # already signalled and waiting for a late exit
                stop = self._stops.get(name)
                thread = self._threads.get(name)
                if stop:
                    stop.set()  # under the lock: _run sees it or we see its process
                proc = self._procs.get(name)
            if proc and proc.poll() is None:
                _signal_group(proc, signal.SIGTERM)
            pending.append((name, job, proc, thread))
        deadline = time.monotonic() + timeout
        killed = []
        for _name, job, proc, _thread in pending:
            if proc is None or proc.poll() is not None:
                continue
            try:
                proc.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                _force_stop(job, proc)
                killed.append((job, proc))
        kill_deadline = time.monotonic() + self.kill_wait
        for job, proc in killed:
            try:
                proc.wait(max(0.0, kill_deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                job.log.append(
                    f"pid {proc.pid} did not exit {self.kill_wait:g}s after SIGKILL "
                    "(stuck in the kernel, e.g. a wedged USB device); holding radio until exit"
                )
        # On Windows the first process can go and leave the one that has the radio.
        wintree.end(job._tree for _name, job, _proc, _thread in pending)
        join_deadline = max(deadline, kill_deadline, time.monotonic()) + 1.0
        for name, job, proc, thread in pending:
            if thread and (proc is None or proc.poll() is not None):
                # A helper outside the leader's process group may still hold
                # stdout. Retire it via the scope before waiting for pipe EOF.
                if proc is not None:
                    _kill_scope(job)
                thread.join(max(0.0, join_deadline - time.monotonic()))
            with self._lock:
                # A delayed Popen can still publish a child after the join
                # deadline. Its original worker owns cleanup in either case.
                if thread and self._threads.get(name) is thread and thread.is_alive():
                    job.state = "stopping"
                    continue
                if proc and self._procs.get(name) is proc and proc.poll() is None:
                    job.state = "stopping"
                    continue
                if job.state not in ("finished", "failed"):
                    job.state = "stopped"
            self.leases.release(job.device, name, job.lease)
        return out

    def get(self, name: str) -> Job | None:
        return self._jobs.get(name)

    def jobs(self) -> dict[str, Job]:
        with self._lock:
            return dict(self._jobs)

    def active_on(self, device: str) -> list[Job]:
        return [
            j
            for j in self.jobs().values()
            if j.device == device
            and j.state in ("starting", "running", "restarting", "held", "stopping")
        ]

    # -- internals --------------------------------------------------------
    def _run(self, job: Job, stop: threading.Event) -> None:
        try:
            self._keep_running(job, stop)
        except Exception as exc:
            # Its thread ends here. The radio must be free, and the job is one that failed,
            # which recovery starts again; not one that runs for ever on paper.
            log.exception("%s: the supervision of the station failed", job.name)
            job.log.append(f"sdrbox could not go on with it: {exc}")
            proc = self._procs.get(job.name)
            if proc is not None:
                _force_stop(job, proc)
                proc.wait()  # as long as it lives, it has the radio
                with self._lock:
                    if self._procs.get(job.name) is proc:
                        del self._procs[job.name]
            job.pid, job.state = None, "failed"
        self._over(job, stop)

    def _keep_running(self, job: Job, stop: threading.Event) -> None:
        while not stop.is_set():
            job.missing = None
            job.stall_error = False
            scope = stationlimits.Scope(job.limits, job.name)
            job._scope = scope
            code = None
            try:
                argv, options = oscompat.station_process(scope.wrap(job.argv))
                proc = subprocess.Popen(
                    argv,
                    # Not the window sdrbox runs in: on Windows a station's shell
                    # switches its Ctrl-C off, and a stop ends it before it can
                    # switch it on again.
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    # Read bounded binary chunks below. Text readline() grows
                    # without limit when a broken decoder never writes '\n'.
                    bufsize=0,
                    **options,
                )
            except stationlimits.LimitError as exc:
                job.log.append(str(exc))
                code = stationlimits.LIMIT_FAILURE
            except ValueError as exc:
                job.log.append(f"invalid station command: {exc}")
                job.restart = False
                job.handover_until = 0.0
                code = 126
            except OSError as exc:
                job.log.append(f"cannot start: {exc}")
                code = SHORT_OF_SOMETHING if exc.errno in PASSING else 127
                if isinstance(exc, FileNotFoundError) and job.argv:
                    job.missing = os.path.basename(job.argv[0])
            else:
                job._tree = wintree.around(proc)
                with self._lock:
                    self._procs[job.name] = proc
                    job.pid = proc.pid
                    cancelled = stop.is_set()
                    if not cancelled:
                        job.state = "running"
                if cancelled:  # Popen returned after stop missed this process
                    _force_stop(job, proc)
                began = time.monotonic()
                progress = flowhealth.Progress(job.flow_watch) if job.flow_watch else None
                output_error = False
                try:
                    for line in bounded_output_lines(
                        proc.stdout,
                        MAX_OUTPUT_LINE_BYTES,
                        on_poll=progress.check if progress else None,
                        marks=streamloss.MARK_BYTES,
                    ):
                        if (line := self._without_marks(job, line)) is None:
                            continue
                        if progress and progress.heartbeat(line):
                            continue
                        self._line(job, line)
                    # A process can close its own output descriptors and hang.
                    while progress and not stop.is_set() and proc.poll() is None:
                        progress.check()
                        try:
                            proc.wait(timeout=flowhealth.POLL_SECONDS)
                        except subprocess.TimeoutExpired:
                            continue
                except flowhealth.Stalled as exc:
                    if not stop.is_set():
                        job.stall_error = True
                        job.stalls += 1
                        output_error = True
                        job.log.append(f"{exc}; stalled decoder stopped")
                    if not stop.is_set() or proc.poll() is None:
                        _force_stop(job, proc)
                except OutputLineTooLong as exc:
                    output_error = True
                    job.log.append(f"{exc}; decoder stopped")
                    _force_stop(job, proc)
                except Exception as exc:  # whatever it is, nobody reads the pipe any more
                    output_error = True
                    job.log.append(f"cannot read decoder output: {exc}; decoder stopped")
                    if not isinstance(exc, OSError):
                        log.exception("%s: its output could not be used", job.name)
                    _force_stop(job, proc)
                code = proc.wait()
                if output_error and code == 0:
                    # The child may have exited between the oversized write and
                    # our signal. It still violated the output contract.
                    code = 1
                with self._lock:
                    if self._procs.get(job.name) is proc:
                        del self._procs[job.name]
                # Time spent stalled cannot replenish the restart budget.
                healthy_until = progress.last if progress else time.monotonic()
                if healthy_until - began >= self.stable_after:
                    job.streak = 0
            finally:
                if job._tree is not None:
                    job._tree.close()
                    job._tree = None
                cleaned = scope.close(job.log.append, code)
                if scope.pending:
                    # The leader is gone but a scoped helper still owns the
                    # receiver. Keep the lease and slot until the kernel
                    # reports an empty cgroup, without blocking the manager.
                    with self._lock:
                        job.pid = None
                        job.state = "stopping"
                    scope.wait_empty(job.log.append)
                job._scope = None
            job.exit_code, job.pid = code, None
            if not cleaned or (job.limits is not None and code == stationlimits.LIMIT_FAILURE):
                job.limit_error = True
                job.restart = False
                job.state = "failed"
                break
            if stop.is_set():
                break
            if code != 0 and (job.missing or code == 127):
                job.state = "failed"
                what = job.missing or (os.path.basename(job.argv[0]) if job.argv else "?")
                job.missing = what
                job.log.append(
                    f"{what} is not installed: not restarting "
                    "(see `sdrbox extras` for what to install)"
                )
                break
            if code != 0 and not job.stall_error and time.monotonic() < job.handover_until:
                job.restarts += 1
                job.state = "restarting"
                job.log.append(
                    f"exited with {code} right after taking over the radio "
                    f"(still busy?); retry in {self.handover_retry:g}s"
                )
                if stop.wait(self.handover_retry):
                    break
                continue
            if not job.restart:
                job.state = "finished" if code == 0 else "failed"
                break
            if job.streak >= self.max_restarts:
                if job.stall_error:
                    # Autopilot must not hand a stalled job another full budget.
                    job.restart = False
                job.state = "failed"
                job.log.append(f"gave up after {job.streak} restarts")
                break
            delay = self.backoff[min(job.streak, len(self.backoff) - 1)]
            job.restarts += 1
            job.streak += 1
            job.state = "restarting"
            job.log.append(f"exited with {code}; restart {job.restarts} in {delay:g}s")
            if stop.wait(delay):
                break

    def _over(self, job: Job, stop: threading.Event) -> None:
        with self._lock:
            if self._stops.get(job.name) is stop:
                del self._stops[job.name], self._threads[job.name]
            if stop.is_set() and job.state not in ("finished", "failed"):
                job.state = "stopped"
            notify, job._on_late_stop = job._on_late_stop, None
        self.leases.release(job.device, job.name, job.lease)
        if notify is not None:
            notify(job)

    def _without_marks(self, job: Job, line: str) -> str | None:
        """Count the overflow marks a radio's driver left in front of a line;
        the rest of it, None when nothing else is there."""
        lost, rest = streamloss.split(line)
        if not lost:
            return line
        if self.on_lost:
            self.on_lost(job, lost)
        if rest:
            return rest
        if not job.log or not streamloss.split(job.log[-1])[0]:
            # Once: a long run would push everything else out.
            job.log.append(line[:MAX_LOG_LINE_CHARS])
        return None

    def _line(self, job: Job, line: str) -> None:
        if len(line) > MAX_LOG_LINE_CHARS:
            removed = len(line) - MAX_LOG_LINE_CHARS
            job.log.append(f"{line[:MAX_LOG_LINE_CHARS]}... [{removed} chars truncated]")
        else:
            job.log.append(line)
        if "found" in line or "No such file" in line:
            m = NOT_FOUND.match(line.strip())
            if m:
                job.missing = os.path.basename(m.group(1))
        if line.startswith("{"):
            try:
                msg = safejson.loads(line)
            except (ValueError, RecursionError):
                msg = None
            if isinstance(msg, dict):
                job.cache_message(msg, len(line.encode("utf-8")))
                if self.on_message:
                    self.on_message(job, msg)
                return
        if self.on_line:
            self.on_line(job, line)


def _signal_group(proc: subprocess.Popen, sig: int) -> None:
    oscompat.signal_group(proc.pid, sig)


def _force_stop(job: Job, proc: subprocess.Popen) -> None:
    tree = job._tree
    if tree is None or not tree.kill():
        _signal_group(proc, oscompat.SIGKILL)
    _kill_scope(job)


def _kill_scope(job: Job) -> None:
    scope = job._scope
    if scope is not None:
        scope.kill()
