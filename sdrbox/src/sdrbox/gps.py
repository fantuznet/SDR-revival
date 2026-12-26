"""GPS on the box: L1 snapshots whenever a radio is idle, clock error, position.

Any radio that reaches 1575.42 MHz (Airspy, HackRF, bladeRF, RTL-SDR) can
take a GPS snapshot when no station uses it. A snapshot is one second of
L1, recorded and read by `sdrdsp gps snap`:

    satellites heard, their C/N0 and Doppler, where they are in the sky
    the radio's clock error (ppm), from the Doppler every satellite shows
      against the Doppler the ephemeris predicts: a reference as good as a
      few parts per billion, without a 10 MHz input
    now and then a position fix (60 s, GNSS-SDR), which also brings the
      ephemeris the clock measurement needs (kept in <data dir>/gps/nav)

The panel shows the sky, each radio's measured clock next to its `ppm:`
and the latest fix. "Apply" writes the measured ppm to the stations file
with `sdrbox serve --allow-edit`. "Use as station location" follows the RF
map's location policy. Real ephemeris-based measurements also go into the
calibration log so `sdrbox calibrate log` shows each crystal's drift.

A snapshot borrows the radio like the live spectrum does (lease "gps
capture") and gives way at once when a station starts on it. Receive only.

    GET  /api/gps                    radios, sky, clocks, fix, history
    POST /api/gps/capture            {"device": "hackrf", "fix": false}
    POST /api/gps/capture            {"device": "hackrf", "fix": true, "immediate": true, "fix_seconds": 45}
    POST /api/gps/cancel             {"id": "<running.id>"} (omit body for legacy stop)
    POST /api/gps/apply-ppm          {"device": "hackrf", "receipt": "<apply_receipt>"}

Settings in the stations file (all optional):

    gps:
      radios: [hackrf, airspy]   # default: every radio that reaches L1
      every: 30m                 # snapshot per idle radio (0: only on demand)
      fix_every: 12h             # position fix when a radio hears 4+ satellites
      fix_seconds: 60
      bias_tee: [hackrf]         # radios with an ACTIVE GPS antenna to power
      keep_iq: false             # keep the recordings (data dir/recordings/gps)

Snapshots inherit a radio's bias_tee. A GPS list can request power for
additional radios. Explicit off on either side always wins.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import secrets
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from . import biastee, gpsplace, oscompat
from .config import Resolved
from .extensions import Extension
from .inventory import NOT_ANSWERING, SimulatedBackend
from .leases import DeviceBusy, Lease
from .processio import bounded_communicate

OWNER = "gps capture"
L1 = 1575.42e6
DRIVERS = ("airspy", "hackrf", "bladerf", "rtlsdr")  # sdrdsp.gnss.plan.PLANS
TICK_S = 20.0
# No automatic snapshot this soon after start: stations take their radios first.
START_DELAY_S = 120.0
DEFAULT_EVERY_S = 30 * 60.0
DEFAULT_FIX_EVERY_S = 12 * 3600.0
DEFAULT_FIX_S = 60.0
QUICK_FIX_SECONDS = (45, 60, 90)
# sdrdsp allows the recorder duration + 60 s, then GNSS-SDR 120 s + 3x
# duration. Allow one more minute for snapshot analysis and startup.
SNAPSHOT_TIMEOUT_S = 120
FIX_TIMEOUT_BASE_S = 240
DISK_RESERVE = 64 << 20
FIX_MIN_SATS = 4
KEEP_RESULTS = 2000
RESULTS_MAX_BYTES = KEEP_RESULTS * 4000
RESULTS_TARGET_BYTES = 6 << 20
RESULT_LINE_MAX = 64 << 10
LOCKED_PPM = 0.2  # clock: external radios must read within this
APPLY_SECONDS = 30 * 60
HISTORY = 50
GPS_STDOUT_MAX = 2 * 1024 * 1024
GPS_STDERR_MAX = 512 * 1024
# After giving way, leave a radio alone this long: the station that asked may
# still be stopping the previous job before it takes the lease itself.
YIELD_S = 60.0


class GpsError(ValueError):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


def _result_tail(path: Path, last: int = KEEP_RESULTS) -> list[bytes]:
    """Newest bounded JSONL records without loading an old log in full."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    fd = -1
    try:
        if stat.S_ISLNK(path.lstat().st_mode):
            return []
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return []
        size = os.lseek(fd, 0, os.SEEK_END)
        start = max(0, size - RESULTS_MAX_BYTES)
        os.lseek(fd, start, os.SEEK_SET)
        chunks = bytearray()
        while len(chunks) < RESULTS_MAX_BYTES:
            chunk = os.read(fd, min(64 << 10, RESULTS_MAX_BYTES - len(chunks)))
            if not chunk:
                break
            chunks.extend(chunk)
        data = bytes(chunks)
    except (OSError, ValueError):
        return []
    finally:
        if fd >= 0:
            os.close(fd)
    if start:
        _, separator, data = data.partition(b"\n")
        if not separator:
            return []
    lines = [line for line in data.splitlines() if 0 < len(line) <= RESULT_LINE_MAX]
    wanted = max(0, min(int(last), KEEP_RESULTS))
    return lines[-wanted:] if wanted else []


def _rotate_results(path: Path) -> None:
    kept: list[bytes] = []
    total = 0
    for line in reversed(_result_tail(path)):
        size = len(line) + 1
        if kept and total + size > RESULTS_TARGET_BYTES:
            break
        if size > RESULTS_TARGET_BYTES:
            continue
        kept.append(line)
        total += size
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fh:
            tmp = Path(fh.name)
            for line in reversed(kept):
                fh.write(line + b"\n")
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)
        tmp = None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _seconds(value: Any, default: float) -> float:
    if value in (None, ""):
        return default
    if value in (0, "0", False, "off", "never"):
        return 0.0
    from .scheduler import parse_duration

    return parse_duration(value).total_seconds()


class Settings:
    def __init__(self, sections: dict | None):
        raw = (sections or {}).get("gps")
        raw = raw if isinstance(raw, dict) else {}
        self.enabled = bool(raw.get("enabled", True))
        radios = raw.get("radios", "all")
        self.radios: list[str] | None = None if radios in (None, "all") else list(radios)
        self.every = _seconds(raw.get("every"), DEFAULT_EVERY_S)
        self.fix_every = _seconds(raw.get("fix_every"), DEFAULT_FIX_EVERY_S)
        try:
            self.fix_seconds = float(raw.get("fix_seconds") or DEFAULT_FIX_S)
        except (ValueError, TypeError, OverflowError):
            self.fix_seconds = 0.0
        if not math.isfinite(self.fix_seconds) or self.fix_seconds < 0:
            self.fix_seconds = 0.0
        bias = raw.get("bias_tee", [])
        if isinstance(bias, bool):
            self.bias: bool | set[str] = bias
        elif isinstance(bias, str):
            self.bias = {bias}
        else:
            self.bias = {str(b) for b in bias or []}
        self.keep_iq = bool(raw.get("keep_iq", False))

    def bias_for(self, device: str) -> bool:
        return self.bias if isinstance(self.bias, bool) else device in self.bias

    def antenna(self, radio: Resolved, driver: str) -> tuple[bool, str]:
        """Effective GPS power and any safety warning, shared by status and capture."""
        requested = self.bias_for(radio.spec.name)
        default = radio.spec.bias_tee
        if requested and default is False:
            return False, "GPS requests power but this radio disables it. Bias tee stays off."
        if default and self.bias is False:
            return False, "GPS disables this radio's default antenna power. Bias tee stays off."
        if driver == "bladerf" and (requested or default):
            return False, "The GPS capture profile needs external antenna power for bladeRF."
        if (
            driver == "rtlsdr"
            and requested
            and not biastee.controllable(driver, radio.device, radio.spec)
        ):
            # GPS membership alone says nothing about this stick's GPIO.
            return False, "No known RTL bias tee. Use external power or verify the radio setting."
        return bool(requested or default), ""

    def as_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "radios": self.radios or "all",
            "every_s": self.every,
            "fix_every_s": self.fix_every,
            "fix_seconds": self.fix_seconds,
            "bias_tee": self.bias if isinstance(self.bias, bool) else sorted(self.bias),
            "keep_iq": self.keep_iq,
        }


def _position(entry: dict) -> dict | None:
    """Keep invalid or simulated coordinates out of the station location."""
    fix = entry.get("fix")
    if not isinstance(fix, dict) or fix.get("ok") is not True:
        return None
    point = fix.get("position")
    if not isinstance(point, dict):
        return None
    lat, lon, alt, sats = (point.get(k) for k in ("lat", "lon", "alt", "sats"))
    if not all(type(v) in (float, int) for v in (lat, lon, alt)) or type(sats) is not int:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180 and 4 <= sats <= 32):
        return None
    if not math.isfinite(alt):
        return None
    view = {**point, "time": entry.get("time"), "device": entry.get("device")}
    if entry.get("simulated") or fix.get("simulated"):
        view["simulated"] = True
    return view


def compact(res: dict, device: str, driver: str) -> dict:
    """What the results log keeps of one `sdrdsp gps snap` result."""
    snap = res.get("snapshot") or {}
    out: dict[str, Any] = {
        "time": round(time.time(), 1),
        "device": device,
        "driver": driver,
        "simulated": bool(res.get("simulated")),
    }
    if "error" in res:
        out["error"] = res["error"]
    if "error" in snap:
        out["error"] = snap["error"]
    if snap and "error" not in snap:
        out["heard"] = snap.get("heard", 0)
        out["clock"] = snap.get("clock")
        if type(out["heard"]) is not int or not 0 <= out["heard"] <= 32:
            raise ValueError("invalid GPS satellite count")
        if out["clock"] is not None:
            ppm = out["clock"].get("ppm")
            if ppm is not None and type(ppm) not in (int, float):
                raise ValueError("invalid GPS clock")
        out["satellites"] = [
            {
                k: (round(v, 2) if isinstance(v, float) else v)
                for k, v in s.items()
                if k in ("prn", "cn0_dbhz", "doppler_hz", "elevation", "azimuth", "weak")
            }
            for s in snap.get("satellites", [])
        ]
        out["sky"] = snap.get("sky", [])
        out["ephemeris"] = snap.get("ephemeris")
    fix = res.get("fix")
    if fix:
        out["fix"] = {
            k: fix.get(k)
            for k in ("ok", "position", "tracked", "satellites", "why", "simulated")
            if k in fix
        }
        if out["fix"].get("ok") and not _position(out):
            out["fix"] = {"ok": False, "why": "invalid GPS coordinates or satellite count"}
    if res.get("recording"):
        out["recording"] = res["recording"]
    return out


@dataclass(frozen=True)
class _Reading:
    """One live calibration candidate. Never reconstructed from the results log."""

    radio: Resolved
    ppm: float
    when: float
    receipt: str


def _precise_clock(entry: dict) -> bool:
    """The decoder needs at least two consistent ephemeris matches for a clock."""
    clock = entry.get("clock")
    fix = entry.get("fix") or {}
    if (
        "error" in entry
        or entry.get("simulated")
        or fix.get("simulated")
        or fix.get("ok") is False
        or not isinstance(clock, dict)
        or clock.get("method") != "ephemeris"
    ):
        return False
    ppm, sigma, count = (clock.get(k) for k in ("ppm", "sigma_ppm", "satellites"))
    return (
        type(ppm) in (int, float)
        and -200 <= ppm <= 200
        and type(sigma) in (int, float)
        and 0 <= sigma <= 0.05
        and type(count) is int
        and 2 <= count <= 32
    )


class Capture:
    """One running `sdrdsp gps snap`."""

    def __init__(
        self,
        radio: Resolved,
        fix_seconds: float,
        argv: list[str],
        popen,
        on_exit,
        lease: Lease | None,
        bias_warning: str,
    ):
        self.id = secrets.token_hex(16)
        self.radio = deepcopy(radio)
        self.device = radio.spec.name
        self.key = radio.device.key
        self.lease = lease
        self.bias_warning = bias_warning
        self.fix = fix_seconds > 0
        self.fix_seconds = fix_seconds
        self.argv = argv
        self.started = time.time()
        self.started_mono = time.monotonic()
        self.stopping: str | None = None
        self.on_exit = on_exit
        # Start the interpreter directly, including on Windows. The PID now
        # identifies the same .snap-<pid> folder that sdrdsp cleans on exit.
        self.proc = popen(
            argv[2:],
            env={**os.environ, "PYTHONPATH": argv[1].removeprefix("PYTHONPATH=")},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            # Its own process group: stopping it stops `sdrdsp record` (and
            # GNSS-SDR) under it too, so the radio is closed at once.
            **oscompat.GROUP,
        )
        self.thread = threading.Thread(target=self._wait, name=f"gps {self.device}", daemon=True)
        try:
            self.thread.start()
        except RuntimeError:
            self._kill()
            self.proc.wait(timeout=5)
            self._cleanup()
            raise

    def _kill(self) -> None:
        with contextlib.suppress(OSError):
            oscompat.signal_group(self.proc.pid, oscompat.SIGKILL)
        if self.proc.poll() is None:
            with contextlib.suppress(OSError):
                self.proc.kill()

    def _cleanup(self) -> None:
        # A hard stop bypasses the decoder's finally block. Leave retained
        # recordings, other processes' folders and the navigation cache alone.
        root = Path(self.argv[self.argv.index("--out") + 1])
        shutil.rmtree(root / f".snap-{self.proc.pid}", ignore_errors=True)

    def _wait(self) -> None:
        try:
            res = self._result()
        except (
            OSError,
            RuntimeError,
            ValueError,
            OverflowError,
            subprocess.SubprocessError,
        ) as exc:
            self._kill()
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                self.proc.wait(timeout=5)
            res = {"error": f"GPS capture failed: {exc}"}
        if self.stopping or "error" in res:
            self._cleanup()
        self.on_exit(self, res)

    def _result(self) -> dict:
        result = bounded_communicate(
            self.proc,
            FIX_TIMEOUT_BASE_S + 4 * self.fix_seconds if self.fix else SNAPSHOT_TIMEOUT_S,
            stdout_limit=GPS_STDOUT_MAX,
            stderr_limit=GPS_STDERR_MAX,
            stop=self._kill,
        )
        out, err = result.stdout, result.stderr
        res: dict[str, Any] | None = None
        if result.error:
            res = {"error": result.error}
        else:
            for line in reversed((out or "").splitlines()):
                try:
                    obj = json.loads(line)
                    if not isinstance(obj, dict):
                        continue
                    res = obj
                    break
                except ValueError:
                    continue
        if self.stopping:
            res = {"error": f"stopped: {self.stopping}"}
        elif res is None or (result.returncode and "error" not in res):
            tail = (err or out or "").strip().splitlines()[-1:] or [
                f"sdrdsp exited with {result.returncode}"
            ]
            res = {"error": tail[0][:300]}
        return res

    def stop(self, why: str) -> None:
        """Stop the whole capture; returns once the radio's lease is given back."""
        if not self.stopping and self.proc.poll() is None:
            self.stopping = why
            with contextlib.suppress(OSError):
                oscompat.signal_group(self.proc.pid, oscompat.SIGTERM)
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._kill()
        # Even when it had just ended: _done (which releases the lease) may
        # still be on its way.
        if threading.current_thread() is not self.thread:
            self.thread.join(timeout=10)

    def view(self) -> dict:
        return {
            "id": self.id,
            "device": self.device,
            "fix": self.fix,
            "fix_seconds": self.fix_seconds,
            "since": self.started,
            "seconds": round(time.monotonic() - self.started_mono, 1),
        }


class GpsExtension(Extension):
    name = "gps"
    script = "gps.js"
    home_script = "gnss.js"
    page = "track"

    def __init__(
        self,
        manager: Any,
        data_dir: Path | None = None,
        stations_file: Any = None,
        calibration_log: Path | None = None,
        popen=subprocess.Popen,
        simulate: bool | None = None,
        tick: float = TICK_S,
    ):
        self.manager = manager
        self.dir = Path(data_dir or Path(manager.settings.data_dir) / "gps")
        self.results = self.dir / "results.jsonl"
        self.nav = self.dir / "nav"
        self.stations_file = stations_file
        self.calibration_log = calibration_log
        self.popen = popen
        self._simulate = simulate
        self.tick_s = tick
        self.queue: deque[tuple[str, bool]] = deque()
        self.capture: Capture | None = None
        self.latest: dict[str, dict] = {}  # device -> last snapshot
        self._pending: dict[str, _Reading] = {}
        self.last_fix: dict | None = None
        self._fix_run: dict = {}  # gpsplace.uptime() when this run took last_fix
        self.fix_failure: dict | None = None
        self.place_error: str | None = None  # why the last fix is not where sdrdsp looks
        self.last_try: dict[str, float] = {}
        self.last_fix_try: dict[str, float] = {}
        self.yielded: dict[str, float] = {}  # device key -> when a station asked for it
        self.history: deque = deque(maxlen=400)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.started_at = 0.0
        self._load()

    # -- wiring ------------------------------------------------------------
    @property
    def settings(self) -> Settings:
        return Settings(getattr(self.manager.config, "sections", None))

    @property
    def simulated(self) -> bool:
        if self._simulate is not None:
            return self._simulate
        return bool(self.manager.settings.demo) or isinstance(
            self.manager.backend, SimulatedBackend
        )

    def attach(self, manager: Any) -> None:
        self.manager = manager
        # The antenna survey asks for snapshots and reads their sky (survey.py).
        manager.gps = self
        preempt = getattr(manager, "preempt", None)
        if preempt is not None:
            preempt.append(self.give_way)

    def start(self) -> None:
        if self._thread is None:
            # Run folders of snapshots killed hard (power cut, kill -9).
            for stale in (self.dir / "tmp").glob(".snap-*"):
                shutil.rmtree(stale, ignore_errors=True)
            self.started_at = time.time()
            self._keep_place(only_newer=True)
            self._thread = threading.Thread(target=self._loop, name="gps", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            cap = self.capture
        if cap is not None:
            cap.stop("sdrbox stopped")

    def _loop(self) -> None:
        while not self._stop.wait(self.tick_s):
            try:
                self.tick()
            except Exception as exc:  # pragma: no cover - keep the loop alive
                self.manager.feed.append(
                    {"station": "gps", "received": time.time(), "data": {"error": str(exc)}}
                )

    def give_way(self, device_key: str, why: str = "") -> None:
        with self._lock:
            self.yielded[device_key] = time.time()
            cap = self.capture
        if cap is not None and cap.key == device_key and not self.simulated:
            cap.stop(why or "a station started on this radio")

    # -- the results log -------------------------------------------------------
    def _load(self) -> None:
        for line in _result_tail(self.results):
            try:
                self._remember(json.loads(line))
            except (UnicodeDecodeError, ValueError, TypeError, AttributeError, OverflowError):
                continue

    def _remember(self, entry: dict) -> None:
        dev = entry.get("device")
        if not dev:
            return
        if "heard" in entry or "error" in entry:
            self.latest[dev] = entry
            self._pending.pop(dev, None)
        clk = entry.get("clock") or {}
        if clk.get("ppm") is not None:
            self.history.append(
                {
                    "time": entry["time"],
                    "device": dev,
                    "ppm": clk["ppm"],
                    "method": clk.get("method"),
                    "sigma_ppm": clk.get("sigma_ppm"),
                }
            )
        fix = entry.get("fix")
        if isinstance(fix, dict):
            if position := _position(entry):
                self.last_fix = position
                self.fix_failure = None
            else:
                self.fix_failure = {
                    "time": entry.get("time"),
                    "device": dev,
                    "why": fix.get("why") or "invalid GPS coordinates or satellite count",
                }
        self.last_try[dev] = max(self.last_try.get(dev, 0), entry.get("time", 0))
        if "fix" in entry:
            self.last_fix_try[dev] = max(self.last_fix_try.get(dev, 0), entry.get("time", 0))

    def _keep_place(self, *, only_newer: bool = False) -> bool:
        """Put the last real fix where the transmit check looks (gpsplace.py).
        While that fails the Transmit page refuses.

        only_newer: at the start the results log may be behind the file. Later the
        last fix is the newest, whatever a clock that was set back says.
        """
        new = self.last_fix
        if new is None or new.get("simulated") or self.simulated:
            return False
        try:
            old = (gpsplace.fix() or {}).get("time") if only_newer else None
            if type(old) in (int, float) and old >= new["time"]:
                return False
            gpsplace.record(new, self._fix_run)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.place_error = str(exc)[:200] or type(exc).__name__
        else:
            self.place_error = None
        return True

    def _place_changed(self) -> None:
        """What is armed or on the air was checked without the new fix."""
        console = getattr(getattr(self.manager, "tx_guard", None), "console", None)
        if console is not None:
            console.fix_arrived()

    def _append(self, entry: dict) -> None:
        try:
            line = json.dumps(entry, sort_keys=True, separators=(",", ":")).encode()
            if len(line) > RESULT_LINE_MAX:
                return
            self.dir.mkdir(parents=True, exist_ok=True)
            with self._lock:
                flags = (
                    os.O_WRONLY
                    | os.O_APPEND
                    | os.O_CREAT
                    | getattr(os, "O_CLOEXEC", 0)
                    | getattr(os, "O_NOFOLLOW", 0)
                    | getattr(os, "O_NONBLOCK", 0)
                )
                if self.results.exists() and stat.S_ISLNK(self.results.lstat().st_mode):
                    return
                fd = os.open(self.results, flags, 0o600)
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        return
                    os.write(fd, line + b"\n")
                finally:
                    os.close(fd)
                if self.results.stat().st_size > RESULTS_MAX_BYTES:
                    _rotate_results(self.results)
        except (OSError, TypeError, ValueError):
            pass

    def _log_clock(self, entry: dict) -> None:
        clk = entry.get("clock") or {}
        if clk.get("method") != "ephemeris" or self.calibration_log is None:
            return
        from . import calibration

        calibration.append(
            Path(self.calibration_log),
            {
                "kind": "ppm",
                "time": entry["time"],
                "device": entry["device"],
                "driver": entry["driver"],
                "method": "gps",
                "reference": f"GPS L1, {clk.get('satellites')} satellites",
                "ppm": clk["ppm"],
                "detail": {
                    k: clk.get(k) for k in ("sigma_ppm", "residual_ppm", "spread_hz", "applied_ppm")
                },
            },
        )

    # -- radios ----------------------------------------------------------------
    def _reading(self, radio: Resolved) -> _Reading | None:
        """A receiver's name alone cannot identify it across hot swaps and edits."""
        sample = self._pending.get(radio.spec.name)
        if (
            not sample
            or time.monotonic() - sample.when > APPLY_SECONDS
            or not radio.device
            or not radio.device.serial
            or radio.device.key != sample.radio.device.key
            or radio.device.remote != sample.radio.device.remote
            or radio.spec != sample.radio.spec
        ):
            return None
        return sample

    def _bias_setting(self, radio: Resolved, driver: str, power: bool) -> str | None:
        """Extra Soapy setting shared by the dashboard preview and capture."""
        if power:
            return "biastee=true" if driver == "rtlsdr" else None
        # Omitting a power request may leave an earlier supply enabled.
        # Only ask a known switch to turn off.
        if biastee.controllable(driver, radio.device, radio.spec, self.manager.config):
            return f"{biastee.SOAPY_KEY[driver]}=false"
        return None

    def _power_problem(self, radio: Resolved, power: bool) -> str | None:
        """Both switching on and forcing off must address the intended receiver."""
        dev = radio.device
        if (
            dev
            and not self.simulated
            and not dev.selectable_by_serial
            and (power or biastee.controllable(dev.driver, dev, radio.spec, self.manager.config))
        ):
            return "GPS needs a reported serial number to switch antenna power safely."
        return None

    def radios(self) -> list[dict]:
        """Every radio and whether it can take a GPS snapshot now."""
        s = self.settings
        sim = self.simulated
        out = []
        for name, r in self.manager.resolved.items():
            dev = r.device
            driver = r.spec.match.get("driver") or (dev.driver if dev else "")
            if driver not in DRIVERS:
                continue
            power, warning = s.antenna(r, driver)
            item: dict[str, Any] = {
                "name": name,
                "driver": driver,
                "present": dev is not None,
                "listed": s.radios is None or name in s.radios,
                "bias_tee": power,
                "bias_warning": warning,
                "bias_setting": self._bias_setting(r, driver, power),
                "radio_bias_tee": getattr(r.spec, "bias_tee", None),
                "ppm": getattr(r.spec, "ppm", 0.0),
                "clock": getattr(r.spec, "clock", "internal"),
            }
            why = self._power_problem(r, power)
            if dev is None:
                why = r.problem or "not connected"
            elif not sim and not why:
                jobs = self.manager.supervisor.active_on(dev.key)
                holder = self.manager.leases.holder(dev.key)
                if jobs:
                    why = f"in use by station {jobs[0].name}"
                elif holder and holder != OWNER:
                    why = f"held by {holder}"
                elif dev.get("in_use"):
                    why = NOT_ANSWERING
                elif time.time() - self.yielded.get(dev.key, 0) < YIELD_S:
                    why = "a station is taking it over"
            item["why"] = why
            item["idle"] = why is None
            with self._lock:
                last = self.latest.get(name)
                reading = self._reading(r)
                if (
                    reading
                    and not sim
                    and not why
                    and not (self.capture and self.capture.key == dev.key)
                ):
                    item["apply_receipt"] = reading.receipt
            if last:
                item["last"] = last
                clk = last.get("clock") or {}
                if clk.get("ppm") is not None:
                    item["measured_ppm"] = clk["ppm"]
                    item["sigma_ppm"] = clk.get("sigma_ppm")
                    item["method"] = clk.get("method")
                    if item["clock"] == "external" and clk.get("method") == "ephemeris":
                        item["locked"] = abs(clk["ppm"]) <= LOCKED_PPM
            out.append(item)
        return out

    def _due(self, now: float) -> tuple[str, bool] | None:
        s = self.settings
        if not s.enabled or s.every <= 0 or now - self.started_at < START_DELAY_S:
            return None
        best = None
        for item in self.radios():
            if not (item["idle"] and item["listed"]):
                continue
            name = item["name"]
            heard = (item.get("last") or {}).get("heard", 0)
            fix_due = (
                s.fix_every > 0
                and heard >= FIX_MIN_SATS
                and now - self.last_fix_try.get(name, 0) >= s.fix_every
                and self._gnss_sdr()
            )
            if fix_due:
                return name, True
            waited = now - self.last_try.get(name, 0)
            if waited >= s.every and (best is None or waited > best[1]):
                best = (name, waited)
        return (best[0], False) if best else None

    def _gnss_sdr(self) -> bool:
        return self.simulated or shutil.which("gnss-sdr") is not None

    # -- running ---------------------------------------------------------------
    def _location(self) -> tuple[float, float, float] | None:
        sections = getattr(self.manager.config, "sections", None) or {}
        loc = sections.get("location") if isinstance(sections.get("location"), dict) else {}
        here = getattr(self.manager.settings, "location", None)
        if here:
            try:
                alt = float(loc.get("alt") or 0.0)
            except (TypeError, ValueError):
                alt = 0.0
            return here[0], here[1], alt
        if self.last_fix and not self.last_fix.get("simulated"):
            return self.last_fix["lat"], self.last_fix["lon"], self.last_fix.get("alt") or 0.0
        return None

    def plan(self, name: str, fix: bool) -> tuple[str, list[str]]:
        """(device key, argv) for a snapshot on radio `name`."""
        r, argv, _, _ = self._plan(name, fix)
        return r.device.key, argv

    def _plan(
        self, name: str, fix: bool, fix_seconds: int | None = None
    ) -> tuple[Resolved, list[str], float, str]:
        r = self.manager.resolved.get(name)
        if r is None:
            raise GpsError(f"unknown device {name!r}", 404)
        dev = r.device
        if dev is None:
            raise GpsError(f"{name}: {r.problem or 'not connected'}", 409)
        driver = dev.driver
        if driver not in DRIVERS:
            raise GpsError(f"{name} ({driver}) cannot receive GPS L1 (1575.42 MHz)", 409)
        st = self.manager.settings
        s = self.settings
        rec = Path(st.data_dir) / "recordings" / "gps" if s.keep_iq else self.dir / "tmp"
        argv = [
            "env",
            f"PYTHONPATH={st.sdrdsp_dir}",
            st.sdrdsp_python,
            "-m",
            "sdrdsp",
            "gps",
            "snap",
        ]
        args = [f"serial={dev.serial}"] if dev.serial else []
        if dev.remote:
            args.append(f"remote={dev.remote}")
        argv.append(f"{driver}:{','.join(args)}" if args else driver)
        argv += ["--out", str(rec), "--nav", str(self.nav), "--station", f"gps@{name}"]
        loc = self._location()
        if loc:
            argv += ["--lat", f"{loc[0]:.6f}", "--lon", f"{loc[1]:.6f}", "--alt", f"{loc[2]:.1f}"]
        ppm = float(getattr(r.spec, "ppm", 0.0) or 0.0)
        if ppm:
            argv += ["--ppm", f"{ppm:g}"]
        duration = 0.0
        if fix:
            if not s.fix_seconds:
                raise GpsError("Check gps.fix_seconds in the stations file.", 409)
            if fix_seconds is not None and fix_seconds > s.fix_seconds:
                raise GpsError(f"Configured fix duration is at most {s.fix_seconds:g} s.", 422)
            duration = s.fix_seconds if fix_seconds is None else fix_seconds
            argv += ["--fix-seconds", f"{duration:g}"]
        power, warning = s.antenna(r, driver)
        if problem := self._power_problem(r, power):
            raise GpsError(problem, 409)
        if not power:
            argv.append("--no-bias-tee")
        if setting := self._bias_setting(r, driver, power):
            argv += ["--setting", setting]
        for k, v in biastee.strip_settings(r.spec.options).items():
            if k == "upconverter":
                continue
            argv += ["--setting", f"{k}={str(v).lower() if isinstance(v, bool) else v}"]
        if s.keep_iq:
            argv.append("--keep-iq")
        if self.simulated:
            # A radio on the 10 MHz reference reads (nearly) 0 in the demo too.
            off = 0.01 if getattr(r.spec, "clock", "") == "external" else 3.1
            argv += ["--simulate", "--simulate-ppm", f"{off:g}"]
        return r, argv, duration, warning

    def request(
        self,
        name: str,
        fix: bool = False,
        *,
        immediate: bool = False,
        fix_seconds: int | None = None,
    ) -> dict:
        """An immediate run must start now. Other callers keep the shared queue."""
        if not isinstance(name, str) or not name.strip():
            raise GpsError("Choose a GPS radio.", 422)
        if type(fix) is not bool or type(immediate) is not bool:
            raise GpsError("fix and immediate must be booleans.", 422)
        if fix_seconds is not None and not (
            immediate and fix and type(fix_seconds) is int and fix_seconds in QUICK_FIX_SECONDS
        ):
            raise GpsError("Only immediate fixes accept fix_seconds (45, 60 or 90).", 422)
        with self._lock:
            if self._stop.is_set():
                raise GpsError("GPS is shutting down.", 503)
            if immediate and (self.capture or self.queue):
                raise GpsError("A GPS capture is already running or queued.", 409)
            radio, argv, duration, warning = self._plan(name, fix, fix_seconds)
            item = next((i for i in self.radios() if i["name"] == name), None)
            if item and not item["idle"]:
                raise GpsError(f"{name} is busy ({item['why']}); free it first", 409)
            if fix and not self._gnss_sdr():
                raise GpsError(
                    "a position fix needs GNSS-SDR: sudo sdrbox extras install more-decoders", 409
                )
            if immediate:
                cap = self._launch(radio, argv, duration, time.time(), warning)
                return {"queued": None, "fix": fix, "running": cap.view()}
            if (name, fix) not in self.queue:
                self.queue.append((name, fix))
            self.tick()
            return {
                "queued": name,
                "fix": fix,
                "running": self.capture.view() if self.capture else None,
            }

    def _launch(
        self, radio: Resolved, argv: list[str], duration: float, now: float, warning: str
    ) -> Capture:
        """Called under the scheduler lock, only when no other capture is active."""
        name, key = radio.spec.name, radio.device.key
        lease = None
        if not self.simulated:
            if (
                now - self.yielded.get(key, 0) < YIELD_S
                or self.manager.supervisor.active_on(key)
                or radio.device.get("in_use")
            ):
                raise GpsError(f"{name} is busy. Free it first.", 409)
            # ci16_le records four bytes per sample at the GPS plan's output
            # rate. Check the actual destination, including retained-IQ mode.
            root = Path(argv[argv.index("--out") + 1])
            rate = 2_048_000 if radio.device.driver == "rtlsdr" else 2_500_000
            required = 4 * rate * max(1, duration) + DISK_RESERVE
            try:
                root.mkdir(parents=True, exist_ok=True)
                if shutil.disk_usage(root).free < required:
                    raise GpsError(
                        f"GPS needs {required / (1 << 20):.0f} MiB free. Check storage.", 507
                    )
            except OSError as exc:
                raise GpsError(f"Cannot prepare GPS storage: {exc}", 507) from None
            try:
                lease = self.manager.leases.acquire(key, OWNER)
            except DeviceBusy:
                raise GpsError(f"{name} is busy. Free it first.", 409) from None
        try:
            self.last_try[name] = now
            if duration:
                self.last_fix_try[name] = now
            self._pending.pop(name, None)
            self.capture = Capture(radio, duration, argv, self.popen, self._done, lease, warning)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            raise GpsError(f"cannot run sdrdsp: {exc}", 503) from None
        finally:
            # The scheduler lock keeps _done from clearing a started capture here.
            if lease is not None and self.capture is None:
                self.manager.leases.release(key, OWNER, lease)
        return self.capture

    def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        if self.place_error:
            self._keep_place()
        with self._lock:
            if self.capture is not None or self._stop.is_set():
                return
            job = self.queue.popleft() if self.queue else self._due(now)
            if job is None:
                return
            name, fix = job
            try:
                radio, argv, duration, warning = self._plan(name, fix)
                self._launch(radio, argv, duration, now, warning)
            except GpsError as exc:
                self._pending.pop(name, None)
                self.latest[name] = {"time": now, "device": name, "error": str(exc)}
                self.last_try[name] = now  # else it is "due" again on every tick

    def _done(self, cap: Capture, res: dict) -> None:
        if cap.lease is not None:
            self.manager.leases.release(cap.key, OWNER, cap.lease)
        driver = cap.radio.device.driver
        if self.simulated:
            res = {**res, "simulated": True}
        # Write everything (results file, calibration log, feed) before clearing
        # the capture: anything that waits for the capture to end (tests,
        # `sdrbox gps status` right after) reads it all.
        place_changed = False
        try:
            try:
                entry = compact(res, cap.device, driver)
                json.dumps(entry, allow_nan=False)
            except (AttributeError, TypeError, ValueError, OverflowError, RecursionError):
                entry = compact({"error": "invalid GPS decoder output"}, cap.device, driver)
            if "heard" not in entry and "error" not in entry:
                entry["error"] = "GPS decoder returned no snapshot"
            if cap.fix and "fix" not in entry:
                entry["fix"] = {"ok": False, "why": entry.get("error") or "No GPS fix returned"}
            if cap.bias_warning:
                entry["bias_warning"] = cap.bias_warning
            entry["run_id"] = cap.id
            entry["seconds"] = round(time.monotonic() - cap.started_mono, 1)
            self._append(entry)
            precise = _precise_clock(entry)
            with self._lock:
                self._remember(entry)
                if _position(entry):
                    self._fix_run = gpsplace.uptime()
                    place_changed = self._keep_place()
                if precise and cap.radio.spec.clock != "external" and cap.radio.device.serial:
                    self._pending[cap.device] = _Reading(
                        cap.radio, entry["clock"]["ppm"], time.monotonic(), secrets.token_hex(16)
                    )
            if precise:
                self._log_clock(entry)
            self.manager.feed.append(
                {"station": f"gps@{cap.device}", "received": time.time(), "data": _feed_line(entry)}
            )
        finally:
            with self._lock:
                self.capture = None
            if place_changed:
                self._place_changed()

    def cancel(self, run_id: str | None = None) -> bool:
        with self._lock:
            cap = self.capture
            if run_id is not None and (not cap or cap.id != run_id):
                raise GpsError("This GPS run has already ended.", 409)
        # Never hold the lock while joining a capture: _done needs it.
        if cap is None:
            return False
        cap.stop("cancelled")
        return True

    def apply_ppm(self, name: str, receipt: str | None = None) -> dict:
        from .editor import EditError

        with self._lock:
            if self.simulated or self.latest.get(name, {}).get("simulated"):
                raise GpsError(f"the measurement on {name} is simulated; nothing to apply", 409)
            if self.stations_file is None:
                raise GpsError("changing the stations file needs sdrbox serve --allow-edit", 403)
            if reason := self.stations_file.writable():
                raise GpsError(reason, 403)
            radio = self.manager.resolved.get(name)
            if radio and radio.spec.clock == "external":
                raise GpsError(f"{name} uses an external clock. Its ppm stays zero.", 422)
            sample = self._reading(radio) if radio else None
            # Device-only API clients request the latest eligible reading. The
            # panel also sends a receipt to refuse a click on a replaced result.
            if not sample or (receipt is not None and receipt != sample.receipt):
                raise GpsError(
                    f"No current precise measurement for {name}. Measure the clock again "
                    "with a recent ephemeris on the same connected radio.",
                    409,
                )
            key = radio.device.key
            if self.manager.supervisor.active_on(key) or self.manager.leases.holder(key):
                raise GpsError(f"{name} is busy. Free the radio before applying.", 409)
            owner = "gps apply"
            try:
                lease = self.manager.leases.acquire(key, owner)
            except DeviceBusy:
                raise GpsError(f"{name} is busy. Free the radio before applying.", 409) from None
        try:
            # Check for an unplug between inventory updates. Never call manager
            # refresh/reload under the capture lock: a station may be preempting us.
            try:
                self.manager.refresh()
            except (OSError, RuntimeError) as exc:
                raise GpsError(f"Could not verify the radio: {exc}", 409) from None
            with self._lock:
                radio = self.manager.resolved.get(name)
                if not radio or self._reading(radio) is not sample:
                    raise GpsError("Radio or measurement changed. Measure the clock again.", 409)
                if (
                    radio.device.get("in_use")
                    or self.manager.supervisor.active_on(key)
                    or time.time() - self.yielded.get(key, 0) < YIELD_S
                    or (self.capture and self.capture.key == key)
                ):
                    raise GpsError(f"{name} is busy. Free the radio before applying.", 409)
                saved = self.stations_file.set_device_ppm(
                    name, sample.ppm, expected_spec=sample.radio.spec
                )
                del self._pending[name]
            if hasattr(self.manager, "reload"):
                self.manager.reload(saved.config)
        except (EditError, yaml.YAMLError, OSError) as exc:
            raise GpsError(str(exc), 422) from None
        finally:
            self.manager.leases.release(key, owner, lease)
        return {
            "device": name,
            "ppm": saved.config.devices[name].ppm,
            "backup": str(saved.backup) if saved.backup else None,
        }

    # -- views -----------------------------------------------------------------
    def view(self) -> dict:
        with self._lock:
            radios = self.radios()
            running = self.capture.view() if self.capture else None
            queued = [{"device": n, "fix": f} for n, f in self.queue]
        newest = max(
            (i["last"] for i in radios if i.get("last") and i["last"].get("sky")),
            key=lambda e: e.get("time", 0),
            default=None,
        )
        loc = self._location()
        navs = sorted(self.nav.glob("*")) if self.nav.is_dir() else []
        return {
            "settings": self.settings.as_dict(),
            "simulated": self.simulated,
            "gnss_sdr": self._gnss_sdr(),
            "radios": radios,
            "running": running,
            "queue": queued,
            "sky": newest.get("sky") if newest else [],
            "sky_time": newest.get("time") if newest else None,
            "sky_device": newest.get("device") if newest else None,
            "fix": self.last_fix,
            "fix_failure": self.fix_failure,
            "location": {"lat": loc[0], "lon": loc[1], "alt": loc[2]} if loc else None,
            "location_from_fix": bool(loc and not getattr(self.manager.settings, "location", None)),
            "editable": self.stations_file is not None and self.stations_file.writable() is None,
            "nav_files": len(navs),
            "nav_newest": max((p.stat().st_mtime for p in navs), default=None),
            "history": list(self.history)[-HISTORY * 4 :],
        }

    def status(self) -> dict | None:
        # Small on purpose: live status goes to every page each second.
        cap = self.capture
        return {"running": cap.view()} if cap else None

    def routes(self, app: Any) -> None:
        from fastapi import Body, HTTPException, Request
        from starlette.concurrency import run_in_threadpool

        @app.get("/api/gps")
        def gps_view():
            return self.view()

        @app.post("/api/gps/capture")
        def gps_capture(body: dict = Body(...)):  # noqa: B008 - FastAPI idiom
            if set(body) - {"device", "fix", "immediate", "fix_seconds"}:
                raise HTTPException(422, "Unexpected GPS capture option.")
            if "fix_seconds" in body and body["fix_seconds"] is None:
                raise HTTPException(422, "Omit fix_seconds to use the station default.")
            try:
                return self.request(
                    body.get("device", ""),
                    body.get("fix", False),
                    immediate=body.get("immediate", False),
                    fix_seconds=body.get("fix_seconds"),
                )
            except GpsError as exc:
                raise HTTPException(exc.status, str(exc)) from None

        async def gps_cancel(request: Request, body: dict | None = Body(None)):  # noqa: B008
            # A bodyless request and {} are the original global Stop. An
            # explicit null or malformed ID must never become a global stop.
            if body is None and await request.body():
                raise HTTPException(422, "Provide the GPS run ID or omit the body.")
            if body and (
                set(body) != {"id"} or not isinstance(body["id"], str) or not body["id"].strip()
            ):
                raise HTTPException(422, "Provide a GPS run ID.")
            try:
                return {
                    "cancelled": await run_in_threadpool(self.cancel, body["id"] if body else None)
                }
            except GpsError as exc:
                raise HTTPException(exc.status, str(exc)) from None

        gps_cancel.__annotations__["request"] = Request
        app.post("/api/gps/cancel")(gps_cancel)

        @app.post("/api/gps/apply-ppm")
        def gps_apply(body: dict = Body(...)):  # noqa: B008 - FastAPI idiom
            try:
                return self.apply_ppm(str(body.get("device", "")), body.get("receipt"))
            except GpsError as exc:
                raise HTTPException(exc.status, str(exc)) from None


def _feed_line(entry: dict) -> dict:
    if "error" in entry:
        return {"gps": "error", "error": entry["error"]}
    out: dict[str, Any] = {"gps": "snapshot", "satellites": entry.get("heard", 0)}
    clk = entry.get("clock") or {}
    if clk.get("ppm") is not None:
        out["ppm"] = clk["ppm"]
    fix = entry.get("fix") or {}
    if fix.get("ok"):
        out["fix"] = {k: fix["position"][k] for k in ("lat", "lon", "alt")}
    elif fix:
        out["fix"] = fix.get("why")
    return out


# ------------------------------------------------------------------ wiring


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--no-gps", action="store_true", help="no GPS snapshots on idle radios, no GPS panel"
    )


def make_extension(args, config, manager) -> GpsExtension | None:
    if getattr(args, "no_gps", False):
        return None
    stations_file = None
    if getattr(args, "allow_edit", False) and getattr(args, "config", None):
        from .editor import StationsFile

        backups = getattr(args, "backup_dir", None)
        stations_file = StationsFile(Path(args.config), Path(backups) if backups else None)
    log = getattr(args, "calibration_log", None)
    if log is None:
        from .calibration import DEFAULT_LOG

        log = DEFAULT_LOG
    return GpsExtension(manager, stations_file=stations_file, calibration_log=Path(log))


def add_commands(sub) -> None:
    p = sub.add_parser("gps", help="GPS snapshots: satellites, radio clock (ppm), position")
    gsub = p.add_subparsers(dest="gps_cmd", required=True)
    st = gsub.add_parser("status", help="latest snapshot per radio and the latest fix")
    st.add_argument("--json", action="store_true")
    st.add_argument("--data-dir", help="data folder (default SDR_DATA from /etc/sdr-box.conf)")
    st.set_defaults(func=cmd_gps)


def cmd_gps(args, out) -> int:
    from .commands import Settings as CmdSettings

    data = Path(args.data_dir) if args.data_dir else Path(CmdSettings().data_dir)
    path = data / "gps" / "results.jsonl"
    entries = []
    for line in _result_tail(path):
        with contextlib.suppress(UnicodeDecodeError, ValueError):
            value = json.loads(line)
            if isinstance(value, dict):
                entries.append(value)
    latest: dict[str, dict] = {}
    fix = None
    for e in entries:
        latest[e.get("device", "?")] = e
        if position := _position(e):
            fix = position
    if args.json:
        out.write(json.dumps({"latest": latest, "fix": fix}, indent=2) + "\n")
        return 0
    if not entries:
        out.write(f"No GPS snapshots yet ({path}). They run on idle radios under sdrbox serve.\n")
        return 1
    lines = [
        "| Radio | When | Satellites | Clock (ppm) | Method |",
        "| --- | --- | --- | --- | --- |",
    ]
    for dev, e in sorted(latest.items()):
        clk = e.get("clock") or {}
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(e.get("time", 0)))
        ppm = f"{clk['ppm']:+.3f}" if clk.get("ppm") is not None else "-"
        lines.append(
            f"| {dev} | {when} | {e.get('heard', e.get('error', '-'))} | {ppm} | "
            f"{clk.get('method') or '-'} |"
        )
    out.write("\n".join(lines) + "\n")
    if fix:
        label = "Latest simulated fix" if fix.get("simulated") else "Latest fix"
        out.write(
            f"{label}: {fix['lat']:.6f}, {fix['lon']:.6f}, {fix.get('alt', 0):.0f} m "
            f"({fix.get('sats')} satellites, spread {fix.get('spread_m')} m, {fix['device']})\n"
        )
    return 0
