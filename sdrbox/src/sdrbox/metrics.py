"""Live stream health and a Prometheus /metrics page.

What it watches while `sdrbox serve` runs:

- job output: what means dropped samples (the "O" of SoapySDR and UHD style
  drivers, "overflow", "lost N samples", ...) is counted per station, and the
  overflows of the live spectrum under "spectrum view";
- the kernel log (`journalctl -k -f`): USB resets, disconnects and xHCI
  errors, the usual sign of a weak hub, cable or power supply;
- per job CPU time and memory (the whole process group, pipelines included);
- free space where recordings go, and the hottest temperature sensor.

The health check turns new drops, new USB errors and a nearly full disk
into WARN/FAIL lines, and everything is served at GET /metrics in the
Prometheus text format (same login as the API: Prometheus sends the token
as a bearer token, see docs/monitoring.md).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import __version__, boxconf, oscompat, streamloss, wear
from .extensions import Extension
from .health import Result
from .processio import OutputLineTooLong, bounded_output_lines

OVERFLOW_RE = re.compile(
    r"^\s*[OD]+\s*$"  # SoapySDR/UHD print one O (overflow) or D (drop) per event
    r"|overflow|overrun|samples? lost|lost (at least )?\d+ (samples|bytes)"
    r"|dropped (\d+ )?samples|buffer (is )?full|async read.*fail",
    re.IGNORECASE,
)
USB_ERROR_RE = re.compile(
    r"usb \S+: (reset|USB disconnect|device descriptor read|device not accepting address"
    r"|unable to enumerate|cannot enable|can't set config)"
    r"|xhci_hcd.*(error|WARN|died|not responding)|over-current",
    re.IGNORECASE,
)
RESET_RE = re.compile(r"usb (\d+-[\d.]+): reset ")
PORT_RE = re.compile(r"usb (\d+-[\d.]+): (reset |USB disconnect)?")
KERNEL_CMD = ("journalctl", "-k", "-f", "-n", "0", "-o", "cat", "--no-pager")
RUNNING = ("starting", "running", "restarting", "held")


def _label(value: Any) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _labels(**kw: Any) -> str:
    if not kw:
        return ""
    return "{" + ",".join(f'{k}="{_label(v)}"' for k, v in kw.items()) + "}"


class Exposition:
    """Builds Prometheus text: HELP and TYPE once per metric, then the samples."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self._seen: set[str] = set()

    def add(self, name: str, kind: str, help_: str, value: float, **labels: Any) -> None:
        if name not in self._seen:
            self._seen.add(name)
            self.lines += [f"# HELP {name} {help_}", f"# TYPE {name} {kind}"]
        v = int(value) if float(value).is_integer() else round(float(value), 6)
        self.lines.append(f"{name}{_labels(**labels)} {v}")

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def process_group_usage(pgid: int, proc: Path = Path("/proc")) -> tuple[float, int]:
    """(CPU seconds, resident bytes) of every process in a process group."""
    tick = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    page = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
    cpu, rss = 0.0, 0
    try:
        entries = [p for p in proc.iterdir() if p.name.isdigit()]
    except OSError:
        return 0.0, 0
    for p in entries:
        try:
            stat = (p / "stat").read_text()
        except OSError:
            continue
        rest = stat[stat.rfind(")") + 2 :].split()
        if len(rest) < 22 or int(rest[2]) != pgid:
            continue
        cpu += (int(rest[11]) + int(rest[12])) / tick
        rss += int(rest[21]) * page
    return cpu, rss


def max_temperature(sys_class: Path = Path("/sys/class")) -> float | None:
    """Hottest sensor in degrees C (thermal zones and hwmon), None if there are none."""
    temps = []
    for pattern in ("thermal/thermal_zone*/temp", "hwmon/hwmon*/temp*_input"):
        for f in sys_class.glob(pattern):
            try:
                milli = int(f.read_text().strip())
            except (OSError, ValueError):
                continue
            if -40_000 < milli < 150_000:
                temps.append(milli / 1000)
    return max(temps) if temps else None


class MetricsExtension(Extension):
    name = "metrics"

    def __init__(
        self,
        manager: Any,
        data_dir: Path | None = None,
        kernel_cmd: Sequence[str] | None = KERNEL_CMD,
        min_free_gb: float | None = None,
        sys_class: Path = Path("/sys/class"),
        sysfs_usb: Path = Path("/sys/bus/usb/devices"),
        proc: Path = Path("/proc"),
        gpu: Any = None,
    ):
        self.manager = manager
        self.data_dir = data_dir if data_dir is not None else boxconf.data_dir()
        self.kernel_cmd = list(kernel_cmd) if kernel_cmd else None
        self.min_free_gb = min_free_gb
        self.sys_class = sys_class
        self.sysfs_usb = sysfs_usb
        self.proc = proc
        # What the system runs from (SD card, live, disk): asked once, for the
        # "attach a USB disk" hint. Tests set it.
        self.media: str | None = None
        self.overflows: dict[str, int] = {}
        self.messages: dict[str, int] = {}
        self.usb_errors = 0
        self.usb_recent: deque = deque(maxlen=20)
        # (radio, what) -> how often, for the radio history; "" is no radio of this box.
        self._by_radio: dict[tuple[str, str], int] = {}
        self._seen_overflows: dict[str, int] = {}
        # sdrdsp names its overflows since the start; the marks it follows are
        # counted already. Per station: the last number, and the marks since.
        self._said: dict[str, int] = {}
        self._marks: dict[str, int] = {}
        # The network watch throws samples away while it changes slices. Its lines tell what
        # its blocks lost, and the marks of the driver say more than that.
        self._own_count: dict[str, int] = {}
        self._seen_usb = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._watching_kernel = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        # Some sensors (disk and NVMe hwmon) answer slowly: read them at most every 30 s.
        self._temp: tuple[float, float | None] = (-1e9, None)
        # NVIDIA GPU (nvidia-smi, cached 15 s); silent without one.
        if gpu is None:
            from .gpu import Telemetry

            gpu = Telemetry()
        self.gpu = gpu

    # -- counting -----------------------------------------------------------
    def attach(self, manager: Any) -> None:
        manager.metrics = self
        manager.subscribe("line", self._on_line)
        manager.subscribe("lost", self._on_lost)
        manager.subscribe("message", self._on_message)
        manager.health_checks.append(self.health)

    def lost(self, owner: str, count: int, radio: str | None = None) -> None:
        """The radio of `owner`, a station or a view, reported so many overflows.
        `radio` names it where `owner` is no station."""
        if count > 0:
            if radio is None:
                find = getattr(self.manager, "station", None)
                station = find(owner) if find is not None else None
                radio = station.device if station is not None else None
            with self._lock:
                self.overflows[owner] = self.overflows.get(owner, 0) + count
                if radio:
                    self._add(radio, "lost", count)

    def _add(self, radio: str, what: str, count: int = 1) -> None:
        self._by_radio[radio, what] = self._by_radio.get((radio, what), 0) + count

    def by_radio(self) -> dict[tuple[str, str], int]:
        """What was counted since the start: (radio, what) -> how often."""
        with self._lock:
            return dict(self._by_radio)

    def _usb_of(self, line: str) -> tuple[list[str], str]:
        """The radios on the port that a line of the kernel names, also behind a hub there,
        and what happened."""
        m = PORT_RE.search(line)
        if m is None:
            return [""], "usb-error"
        what = {"reset ": "usb-reset", "USB disconnect": "usb-gone"}.get(m[2], "usb-error")
        ports = getattr(getattr(self.manager, "radio_watch", None), "ports", {})
        found = [n for n, p in dict(ports).items() if p == m[1] or p.startswith(f"{m[1]}.")]
        return found or [""], what

    def _on_lost(self, station: str, count: int) -> None:
        with self._lock:
            if station in self._own_count:
                return
            self._marks[station] = self._marks.get(station, 0) + count
        self.lost(station, count)

    def _on_line(self, station: str, received: float, line: str) -> None:
        said = streamloss.said(line)
        if said:
            with self._lock:
                if station in self._own_count:
                    return
                before, self._said[station] = self._said.get(station, 0), said
                new = said - before if said >= before else said  # it was started again
                new -= self._marks.pop(station, 0)
            self.lost(station, new)
        elif said == 0 or OVERFLOW_RE.search(line):
            self.lost(station, 1)

    def _on_message(self, station: str, received: float, data: dict) -> None:
        with self._lock:
            self.messages[station] = self.messages.get(station, 0) + 1
        if isinstance(data.get("watch"), dict) and type(data.get("overflows")) is int:
            self._on_watch(station, data["overflows"])

    def _on_watch(self, station: str, count: int) -> None:
        """A line of the network watch, with the overflows inside its blocks since its start."""
        with self._lock:
            before = self._own_count.get(station)
            if before is None:  # what was counted before its first line
                before = min(count, self._said.pop(station, 0) + self._marks.pop(station, 0))
            self._own_count[station] = count
        self.lost(station, count - before if count >= before else count)

    def _opened_bladerf(self, line: str) -> bool:
        """libbladeRF resets its board whenever a program opens it: no USB error."""
        from .firmware_bladerf import USB_BLADERF

        m = RESET_RE.search(line)
        if m is None:
            return False
        port = self.sysfs_usb / m[1]
        try:
            ids = tuple((port / f).read_text().strip() for f in ("idVendor", "idProduct"))
        except (OSError, UnicodeDecodeError):
            return False
        return ids in USB_BLADERF

    def kernel_line(self, line: str) -> bool:
        if not USB_ERROR_RE.search(line) or self._opened_bladerf(line):
            return False
        radios, what = self._usb_of(line)
        with self._lock:
            self.usb_errors += 1
            for radio in radios:
                self._add(radio, what)
            self.usb_recent.append({"time": time.time(), "line": line.strip()[:300]})
        return True

    @property
    def monitored_usb_errors(self) -> int | None:
        """A zero is meaningful only while the kernel log reader is running."""
        return (
            self.usb_errors if self._watching_kernel.is_set() and not self._stop.is_set() else None
        )

    def _watch_kernel(self) -> None:
        assert self.kernel_cmd
        try:
            self._proc = subprocess.Popen(
                self.kernel_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                **oscompat.GROUP,
            )
        except OSError as exc:
            self.usb_recent.append({"time": time.time(), "line": f"kernel log unavailable: {exc}"})
            return
        self._watching_kernel.set()
        try:
            for line in bounded_output_lines(self._proc.stdout):
                if self._stop.is_set():
                    break
                self.kernel_line(line)
        except (OutputLineTooLong, OSError) as exc:
            self.usb_recent.append(
                {"time": time.time(), "line": f"kernel log output refused: {exc}"}
            )
            oscompat.signal_group(self._proc.pid, oscompat.SIGKILL)
        finally:
            self._watching_kernel.clear()

    # -- extension ----------------------------------------------------------
    def start(self) -> None:
        if self.kernel_cmd and self._thread is None:
            self._thread = threading.Thread(target=self._watch_kernel, name="kmsg", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._proc and self._proc.poll() is None:
            oscompat.signal_group(self._proc.pid, oscompat.SIGTERM)
            try:
                self._proc.wait(2)
            except subprocess.TimeoutExpired:
                oscompat.signal_group(self._proc.pid, oscompat.SIGKILL)
                self._proc.wait()

    def temperature(self, max_age: float = 30.0) -> float | None:
        now = time.monotonic()
        if now - self._temp[0] >= max_age:
            self._temp = (now, max_temperature(self.sys_class))
        return self._temp[1]

    def disk(self) -> tuple[int, int] | None:
        try:
            usage = shutil.disk_usage(self.data_dir)
        except OSError:
            return None
        return usage.free, usage.total

    def min_free_bytes(self, total: int) -> int:
        """Free space the disk check asks for: --min-free-gb when given, else
        what `sdrbox clean` frees up to (MIN_FREE_GB, at most 15 % of a small
        disk), so the WARN clears once clean has run."""
        if self.min_free_gb is not None:
            return int(self.min_free_gb * 1e9)
        from . import clean

        return clean.min_free_bytes(total)

    def health(self) -> list[Result]:
        out: list[Result] = []
        with self._lock:
            for station, n in sorted(self.overflows.items()):
                new = n - self._seen_overflows.get(station, 0)
                if new > 0:
                    out.append(Result(station, "dropped samples", "WARN", f"{new} new overflows"))
                self._seen_overflows[station] = n
            new_usb = self.usb_errors - self._seen_usb
            self._seen_usb = self.usb_errors
            last = self.usb_recent[-1]["line"] if self.usb_recent else ""
        if new_usb > 0:
            out.append(Result("usb", "kernel errors", "WARN", f"{new_usb} new: {last}"))
        disk = self.disk()
        if disk is not None:
            free_gb = disk[0] / 1e9
            want_gb = self.min_free_bytes(disk[1]) / 1e9
            if free_gb < want_gb / 4:
                out.append(
                    Result(
                        "disk", "free space", "FAIL", f"{free_gb:.1f} GB left (sudo sdrbox clean)"
                    )
                )
            elif free_gb < want_gb:
                out.append(
                    Result(
                        "disk", "free space", "WARN", f"{free_gb:.1f} GB left (sudo sdrbox clean)"
                    )
                )
        out += [Result(*r) for r in self.gpu.health()]
        if self.media is None:
            self.media = wear.system_media()
        for check, advice in wear.hint(self.media):
            out.append(Result("storage", check, "WARN", advice))
        return out

    def render(self) -> str:
        e = Exposition()
        e.add("sdrbox_info", "gauge", "sdrbox version", 1, version=__version__)
        snap = self.manager.snapshot()
        for d in snap["devices"]:
            e.add(
                "sdrbox_device_present",
                "gauge",
                "1 when the configured radio is plugged in",
                1 if d["present"] else 0,
                device=d["name"],
                driver=d["driver"],
            )
        jobs = self.manager.supervisor.jobs()
        with self._lock:
            overflows, messages = dict(self.overflows), dict(self.messages)
            usb = self.usb_errors
        names = {st["name"] for st in snap["stations"]}
        for owner in [*sorted(names), *sorted(overflows.keys() - names)]:
            e.add(
                "sdrbox_stream_overflows_total",
                "counter",
                "times the radio's driver reported lost samples",
                overflows.get(owner, 0),
                station=owner,
            )
        for st in snap["stations"]:
            name = st["name"]
            e.add(
                "sdrbox_station_up",
                "gauge",
                "1 while the station runs or holds its radio",
                1 if st["state"] in RUNNING else 0,
                station=name,
                device=st["device"],
                run=st["run"],
            )
            job = jobs.get(name)
            e.add(
                "sdrbox_station_restarts_total",
                "counter",
                "times the supervisor restarted the job",
                job.restarts if job else 0,
                station=name,
            )
            e.add(
                "sdrbox_messages_total",
                "counter",
                "decoded messages received from the job",
                messages.get(name, 0),
                station=name,
            )
            if job and job.pid:
                cpu, rss = process_group_usage(job.pid, self.proc)
                e.add(
                    "sdrbox_job_cpu_seconds_total",
                    "counter",
                    "CPU time of the job's processes",
                    cpu,
                    station=name,
                )
                e.add(
                    "sdrbox_job_memory_bytes",
                    "gauge",
                    "resident memory of the job's processes",
                    rss,
                    station=name,
                )
        if self.kernel_cmd:
            e.add("sdrbox_usb_errors_total", "counter", "USB errors in the kernel log", usb)
        disk = self.disk()
        if disk:
            e.add(
                "sdrbox_disk_free_bytes",
                "gauge",
                "free space for recordings",
                disk[0],
                path=self.data_dir,
            )
            e.add(
                "sdrbox_disk_size_bytes", "gauge", "size of that disk", disk[1], path=self.data_dir
            )
        temp = self.temperature()
        if temp is not None:
            e.add("sdrbox_temperature_celsius", "gauge", "hottest temperature sensor", temp)
        self.gpu.metrics(e.add)
        fleet = getattr(self.manager, "fleet", None)  # the other boxes (fleet.py)
        if fleet is not None:
            fleet.metrics(e.add)
        return e.text()

    def routes(self, app) -> None:
        from fastapi.responses import PlainTextResponse

        @app.get("/metrics", response_class=PlainTextResponse)
        def metrics():
            return PlainTextResponse(self.render(), media_type="text/plain; version=0.0.4")

    def status(self) -> dict:
        disk = self.disk()
        with self._lock:
            return {
                "overflows": dict(self.overflows),
                # Without a kernel log to read (Windows) nobody counts them.
                "usb_errors": self.usb_errors if self.kernel_cmd else None,
                "usb_recent": list(self.usb_recent)[-5:],
                "disk_free_gb": round(disk[0] / 1e9, 1) if disk else None,
                "temperature_c": self.temperature(),
            }


def make_extension(args, config, manager) -> MetricsExtension | None:
    if getattr(args, "no_metrics", False):
        return None
    data_dir = getattr(args, "data_dir", None)
    settings = getattr(manager, "settings", None)
    if data_dir:
        data_dir = Path(data_dir)
    elif settings is not None and getattr(settings, "data_dir", None):
        data_dir = Path(settings.data_dir)
    else:
        data_dir = boxconf.data_dir()
    cmd = getattr(args, "kernel_log_cmd", None)
    # Windows has no kernel log to follow, so nothing is counted there.
    usual = None if oscompat.WINDOWS else KERNEL_CMD
    kernel = None if cmd == "" else (cmd.split() if cmd else usual)
    return MetricsExtension(
        manager,
        data_dir=data_dir,
        kernel_cmd=kernel,
        min_free_gb=getattr(args, "min_free_gb", None),
    )


def add_serve_args(parser) -> None:
    parser.add_argument("--no-metrics", action="store_true", help="no /metrics, no drop counting")
    parser.add_argument(
        "--kernel-log-cmd",
        default=None,
        help="command that follows the kernel log for USB errors ('' turns it off)",
    )
    parser.add_argument(
        "--min-free-gb",
        type=float,
        default=None,
        help="warn below this much free disk, fail below a quarter of it (default: what "
        "`sdrbox clean` keeps free: MIN_FREE_GB, at most 15%% of a small disk)",
    )
