"""Opt-in cgroup v2 budgets for the children of sdrbox.service.

The supervisor prepares an empty leaf. A fresh interpreter joins that leaf
before exec, avoiding both preexec_fn in a threaded service and the window
for a decoder to fork before a parent could move it.
"""

from __future__ import annotations

import contextlib
import errno
import os
import socket
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

ROOT = Path("/sys/fs/cgroup/system.slice/sdrbox.service")
MEMBERSHIP = Path("/proc/self/cgroup")
MAX_SCOPES = 32
LIMIT_FAILURE = 125
BOUNDS = {
    "cpu_percent": (1, 6400),
    "memory_mb": (16, 262144),
    "io_weight": (1, 10000),
    "tasks_max": (1, 4096),
}


class LimitError(ValueError):
    """A requested budget could not be applied before starting the job."""


def parse(raw: object) -> dict[str, int]:
    if not isinstance(raw, dict) or not raw or len(raw) > len(BOUNDS):
        raise LimitError("limits must be a nonempty mapping of station resource settings")
    for key, value in raw.items():
        if key not in BOUNDS:
            raise LimitError(f"unknown station limit (choose from {', '.join(BOUNDS)})")
        low, high = BOUNDS[key]
        if type(value) is not int or not low <= value <= high:
            raise LimitError(f"limits.{key} must be an integer between {low} and {high}")
    return dict(raw)


def _settings(limits: dict[str, int]) -> dict[str, int | str]:
    settings: dict[str, int | str] = {"pids.max": limits.get("tasks_max", 512)}
    if "cpu_percent" in limits:
        settings["cpu.max"] = f"{limits['cpu_percent'] * 1000} 100000"
    if "memory_mb" in limits:
        settings["memory.max"] = limits["memory_mb"] * 1024**2
        settings["memory.oom.group"] = 1
    if "io_weight" in limits:
        settings["io.weight"] = limits["io_weight"]
    return settings


def _write(path: Path, value: int | str) -> None:
    data = str(value).encode("ascii")
    fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
    try:
        if os.write(fd, data) != len(data):
            raise OSError(errno.EIO, f"short write to {path.name}")
    finally:
        os.close(fd)


def _reserve(settings: dict[str, int | str]) -> Path:
    if (
        sys.platform != "linux"
        or MEMBERSHIP.read_text().strip() != f"0::/system.slice/{ROOT.name}/controller"
    ):
        raise LimitError(
            "station limits require the sdrbox.service delegation drop-in (docs/station-limits.md)"
        )
    controllers = sorted({k.split(".")[0] for k in settings})
    missing = set(controllers) - set((ROOT / "cgroup.controllers").read_text().split())
    if missing:
        raise LimitError(
            f"station limits require delegated controllers: {', '.join(sorted(missing))}"
        )
    _write(ROOT / "cgroup.subtree_control", " ".join("+" + c for c in controllers))
    for n in range(MAX_SCOPES):
        group = ROOT / f"station-{n}"
        try:
            group.mkdir()
        except FileExistsError:
            continue
        return group
    raise LimitError(f"all {MAX_SCOPES} station cgroups are occupied")


class Scope:
    """One process lifetime, including any children of a decoder pipeline."""

    def __init__(self, limits: dict[str, int] | None, station: str = ""):
        self.station = station
        self.limits = limits
        self._group: Path | None = None
        self.pending: Path | None = None
        self._lock = threading.Lock()

    def _journal(self, event: str) -> None:
        """One nonblocking datagram per transition. Never forward decoder data."""
        if sys.platform != "linux" or not self.station or not isinstance(self.station, str):
            return
        key = quote(self.station[:64], safe="", errors="replace")
        data = f"MESSAGE=sdrbox: limited station {key}: {event}\nSDRBOX_STATION={key}\n"
        with (
            contextlib.suppress(OSError),
            socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock,
        ):
            sock.setblocking(False)
            sock.sendto(data.encode("ascii"), "/run/systemd/journal/socket")

    def wrap(self, argv: list[str]) -> list[str]:
        if self.limits is None:
            return argv
        settings = _settings(parse(self.limits))
        try:
            group = _reserve(settings)
            self._group = group
            # Require whole-tree teardown before launching any decoder.
            _write(group / "cgroup.kill", 1)
            for name, value in settings.items():
                _write(group / name, value)
        except OSError as exc:
            raise LimitError(
                f"cannot apply station limits: {exc} (docs/station-limits.md)"
            ) from exc
        self._journal(f"prepared {group.name}")
        return [sys.executable, "-I", "-S", __file__, str(group / "cgroup.procs"), *argv]

    def kill(self) -> None:
        with self._lock:
            if self._group is not None:
                # The process group is signalled too. close checks for leftovers.
                with contextlib.suppress(OSError):
                    _write(self._group / "cgroup.kill", 1)

    def close(self, log: Callable[[str], None], code: int | None = None) -> bool:
        with self._lock:
            group, self._group = self._group, None
        if group is None:
            if self.limits is not None and code == LIMIT_FAILURE:
                self._journal("setup failed")
            return True
        try:
            # Include shell pipelines and children in other process groups.
            # An empty leaf can still be removed after a partial setup failure.
            with contextlib.suppress(OSError):
                _write(group / "cgroup.kill", 1)
            hit = _exhausted(group)
            if hit:
                log(f"station {hit} budget exhausted")
            # A signalled helper may still be exiting. Never reuse a busy leaf.
            for attempt in range(21):
                try:
                    group.rmdir()
                    self._journal(
                        f"retired {group.name}, exit {code}" + (f", exhausted {hit}" if hit else "")
                    )
                    return not hit
                except OSError as exc:
                    if exc.errno != errno.EBUSY or attempt == 20:
                        raise
                    time.sleep(0.025)
        except OSError as exc:
            self._journal(f"could not retire {group.name}")
            log(f"cannot clean up station limits: {exc}")
            if exc.errno == errno.EBUSY:
                with contextlib.suppress(OSError):
                    if _populated(group):
                        self.pending = group
        return False

    def wait_empty(self, log: Callable[[str], None]) -> None:
        """The bounded worker already holding the radio waits for a stuck helper.

        The caller's Stop deadline still applies. Do not start extra workers or
        retry a failing filesystem. The leaf stays reserved until it is empty.
        """
        group = self.pending
        if group is None:
            return
        log("station cgroup still populated after SIGKILL, holding radio until exit")
        try:
            while _populated(group):
                time.sleep(1)
            group.rmdir()
            self._journal(f"retired {group.name} after late exit")
        except OSError as exc:
            log(f"cannot check late station exit: {exc}")
        finally:
            self.pending = None


def _populated(group: Path) -> bool:
    return "populated 1" in (group / "cgroup.events").read_text().splitlines()


def _exhausted(group: Path) -> str | None:
    """Distinguish local resource failures from receiver failures."""
    for name, event in (("memory", "oom_kill"), ("pids", "max")):
        with contextlib.suppress(OSError):
            for line in (group / f"{name}.events").read_text().splitlines():
                key, _, count = line.partition(" ")
                if key == event and count.isdigit() and int(count):
                    return name
    return None


def _join_and_exec(procs: Path, argv: list[str]) -> int:
    try:
        _write(procs, 0)  # cgroup v2 moves the writing process
    except OSError as exc:
        print(f"cannot join station cgroup: {exc}", file=sys.stderr)
        return LIMIT_FAILURE
    try:
        os.execvp(argv[0], argv)
    except OSError as exc:
        print(f"cannot start decoder: {exc}", file=sys.stderr)
        return 127 if isinstance(exc, FileNotFoundError) else 126


if __name__ == "__main__":
    sys.exit(_join_and_exec(Path(sys.argv[1]), sys.argv[2:]))
