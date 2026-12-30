"""TDOA node agent: record on this machine at an agreed time, hand the file over.

When a TDOA node is far away (another house, reached over WireGuard), live
streaming its radio to the PC with SoapyRemote needs ~10 MB/s per node for
the whole run, more than most uplinks give. Instead, the node records the
second or so that a fix needs on its own disk, starting at a time the PC
picks for every node, and the PC downloads the file afterwards (~4.8 MB per
second of 2.4 MS/s in ci8, twice that in ci16). The clocks of the nodes
(chrony, NTP or GPS) only need to agree to within tens of milliseconds:
`sdrdsp tdoa locate --max-offset` lines the recordings up on the reference
transmitter, which also cancels what is left, so the fix stays as good as
with one PC.

On the node (an edge node or any sdrbox), the stations file says which radio
records::

    tdoa_node:
      device: rtl-tdoa        # a name from devices:
      name: pi-north          # this node's name in the PC's nodes file
      max_seconds: 10         # longest recording the PC may ask for
      format: ci16            # ci8 (smallest), ci16 or cf32
      max_record_bytes: 2GiB  # hard ceiling for one IQ file
      max_records: 16         # retained and in-progress recordings
      max_spool_bytes: 8GiB   # aggregate retained/reserved disk budget
      min_free_bytes: 1GiB    # disk space left after a reservation

and `sdrbox serve` then answers the PC (`Authorization: Bearer ...` plus the
X-Sdrbox header):

    GET    /api/tdoa-node                    node name, radio, clock (chrony)
    POST   /api/tdoa-node/record             {id, freq, rate, seconds, start_at, gain}
    GET    /api/tdoa-node/record/{id}        waiting | recording | done | failed
    GET    /api/tdoa-node/record/{id}/{file} <name>.sigmf-meta / .sigmf-data
    DELETE /api/tdoa-node/record/{id}        drop the files once fetched

The PC sends this box's fleet key with the right to record (`sudo sdrbox fleet
share --record`, or `--record-only`; fleetnode.py). That key opens the
addresses above, not the dashboard. The dashboard's own token works too, as in
nodes files from before there was such a key, but it opens everything.

The radio is leased for the recording like a station takes it, so a busy
radio answers 409 instead of being shared. Recordings nobody fetched are
removed after an hour. Nothing is transmitted.
"""

from __future__ import annotations

import math
import re
import shutil
import socket
import stat
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import bench, faults, sdrdsp_jobs
from . import config as cfg
from .leases import DeviceBusy, Lease
from .units import parse_hz

OWNER = "tdoa-node"
FORMATS = ("ci8", "ci16", "cf32")
FORMAT_BYTES = {"ci8": 2, "ci16": 4, "cf32": 8}
ID_RE = re.compile(r"^(?!\.{1,2}$)[A-Za-z0-9._-]{1,64}$")
MAX_LEAD = 300.0  # a start time further ahead than this is refused
# What a key that may record opens; a POST or DELETE elsewhere stays shut.
API = "/api/tdoa-node"
_RID = r"(?!\.{1,2}(?:/|$))[A-Za-z0-9._-]{1,64}"
GRANTED = {
    "GET": re.compile(rf"{API}(?:/record/{_RID}(?:/{_RID}\.sigmf-(?:meta|data))?)?"),
    "POST": re.compile(rf"{API}/record"),
    "DELETE": re.compile(rf"{API}/record/{_RID}"),
}
KEEP = 3600.0  # unfetched recordings are dropped after this
SIGMF_META_MAX = 1 << 20
RECORD_SLACK = 64 << 10
DEFAULT_MAX_RECORD_BYTES = 2 << 30
DEFAULT_MAX_RECORDS = 16
DEFAULT_MAX_SPOOL_BYTES = 8 << 30
DEFAULT_MIN_FREE_BYTES = 1 << 30
MAX_RECORD_BYTES = 64 << 30
MAX_SPOOL_BYTES = 256 << 30
MAX_RECORDS = 256
MAX_MIN_FREE_BYTES = 1 << 40
TOMBSTONE_MAX = 256
CLEANUP_INTERVAL = 60.0
ERROR_MAX = 4096


def _byte_size(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError(f"not a byte size: {value!r}")
    if isinstance(value, int):
        number, scale = value, 1
    else:
        text = str(value).strip().replace(" ", "").lower()
        scale = 1
        for suffix, multiplier in (
            ("tib", 2**40),
            ("tb", 10**12),
            ("gib", 2**30),
            ("gb", 10**9),
            ("mib", 2**20),
            ("mb", 10**6),
            ("kib", 2**10),
            ("kb", 10**3),
            ("b", 1),
        ):
            if text.endswith(suffix):
                text, scale = text[: -len(suffix)], multiplier
                break
        number = float(text)
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"not a byte size: {value!r}")
    return int(number * scale)


@dataclass
class NodeConfig:
    device: str
    name: str
    max_seconds: float = 10.0
    max_rate: float = 20e6
    format: str = "ci16"
    max_record_bytes: int = DEFAULT_MAX_RECORD_BYTES
    max_records: int = DEFAULT_MAX_RECORDS
    max_spool_bytes: int = DEFAULT_MAX_SPOOL_BYTES
    min_free_bytes: int = DEFAULT_MIN_FREE_BYTES


def parse(section: Any) -> NodeConfig | None:
    if section is None:
        return None
    if not isinstance(section, dict) or not section.get("device"):
        raise cfg.ConfigError("tdoa_node: needs device (a name from devices:)")
    unknown = set(section) - {
        "device",
        "name",
        "max_seconds",
        "max_rate",
        "format",
        "max_record_bytes",
        "max_records",
        "max_spool_bytes",
        "min_free_bytes",
    }
    if unknown:
        raise cfg.ConfigError(f"tdoa_node: unknown key(s) {', '.join(sorted(unknown))}")
    try:
        nc = NodeConfig(
            device=str(section["device"]),
            name=str(section.get("name") or socket.gethostname()),
            max_seconds=float(section.get("max_seconds", 10.0)),
            max_rate=parse_hz(section.get("max_rate", "20M")),
            format=str(section.get("format", "ci16")),
            max_record_bytes=_byte_size(section.get("max_record_bytes", DEFAULT_MAX_RECORD_BYTES)),
            max_records=int(section.get("max_records", DEFAULT_MAX_RECORDS)),
            max_spool_bytes=_byte_size(section.get("max_spool_bytes", DEFAULT_MAX_SPOOL_BYTES)),
            min_free_bytes=_byte_size(section.get("min_free_bytes", DEFAULT_MIN_FREE_BYTES)),
        )
    except (TypeError, ValueError) as exc:
        raise cfg.ConfigError(f"tdoa_node: {exc}") from None
    if nc.format not in FORMATS:
        raise cfg.ConfigError(f"tdoa_node: format must be one of {', '.join(FORMATS)}")
    if not ID_RE.fullmatch(nc.name):
        raise cfg.ConfigError("tdoa_node: name may use letters, digits, '.', '_' and '-'")
    if not 0.05 <= nc.max_seconds <= 60:
        raise cfg.ConfigError("tdoa_node: max_seconds must be between 0.05 and 60")
    if not math.isfinite(nc.max_rate) or not 0 < nc.max_rate <= 100e6:
        raise cfg.ConfigError("tdoa_node: max_rate must be positive and at most 100M")
    if not 1 << 20 <= nc.max_record_bytes <= MAX_RECORD_BYTES:
        raise cfg.ConfigError("tdoa_node: max_record_bytes must be between 1 MiB and 64 GiB")
    if not 1 <= nc.max_records <= MAX_RECORDS:
        raise cfg.ConfigError(f"tdoa_node: max_records must be between 1 and {MAX_RECORDS}")
    if not 1 << 20 <= nc.max_spool_bytes <= MAX_SPOOL_BYTES:
        raise cfg.ConfigError("tdoa_node: max_spool_bytes must be between 1 MiB and 256 GiB")
    if nc.max_spool_bytes < nc.max_record_bytes:
        raise cfg.ConfigError("tdoa_node: max_spool_bytes must be at least max_record_bytes")
    if not 0 <= nc.min_free_bytes <= MAX_MIN_FREE_BYTES:
        raise cfg.ConfigError("tdoa_node: min_free_bytes must be between 0 and 1 TiB")
    return nc


def check(config: cfg.Config) -> NodeConfig | None:
    """Parse the section and check its device exists (for `sdrbox check`)."""
    nc = parse(config.sections.get("tdoa_node"))
    if nc is not None and nc.device not in config.devices:
        raise cfg.ConfigError(f"tdoa_node: no device named {nc.device!r} in devices:")
    return nc


# ------------------------------------------------------------------- clock


def chrony_tracking(runner=None) -> dict:
    """What chrony says about this clock: offset, RMS, stratum, leap status.

    `ok` is true when chrony is synchronised and the clock is within 10 ms,
    which is what coordinated starts need (locate --max-offset defaults to
    50 ms).
    """
    code, out = (runner or bench.run)(["chronyc", "-c", "tracking"], 5)
    if code != 0:
        # This result goes to remote nodes. A command error can include local paths.
        message = {
            124: "chronyc timed out",
            125: "chronyc output unavailable",
            126: "cannot start chronyc",
        }.get(code, "Cannot talk to chrony")
        return {"ok": False, "source": "chrony", "error": message}
    invalid = {"ok": False, "source": "chrony", "error": "unexpected chronyc output"}
    parts = out.strip().rsplit("\n", 1)[-1].split(",", 14)
    if len(parts) != 14:
        return invalid
    try:
        offset = float(parts[4])
        rms = float(parts[6])
        stratum = int(parts[2])
    except ValueError:
        return invalid
    if not math.isfinite(offset) or not math.isfinite(rms) or rms < 0:
        return invalid
    leap = parts[13].strip()
    return {
        "ok": leap == "Normal" and abs(offset) < 0.01 and 1 <= stratum < 16,
        "source": "chrony",
        "reference": parts[1],
        "stratum": stratum,
        "offset_s": offset,
        "rms_offset_s": rms,
        "leap": leap,
    }


# -------------------------------------------------------------- recordings


@dataclass
class Recording:
    id: str
    folder: Path
    start_at: float
    seconds: float
    state: str = "waiting"  # waiting -> recording -> done | failed
    error: str | None = None
    created: float = field(default_factory=time.time)
    files: list[str] = field(default_factory=list)
    late_s: float | None = None
    discard: bool = False
    reserved_bytes: int = 0
    data_limit: int = 0
    expires_at: float | None = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "state": self.state,
            "start_at": self.start_at,
            "seconds": self.seconds,
            "error": self.error,
            "files": self.files,
            "late_s": self.late_s,
        }


class Agent:
    def __init__(
        self,
        nc: NodeConfig,
        *,
        manager: Any,
        data_dir: Path,
        runner=None,
        sdrdsp_dir: Path | None = None,
        python: str | None = None,
        clock=time.time,
    ):
        self.nc = nc
        self.manager = manager
        self.root = Path(data_dir) / "tdoa-node"
        self.runner = runner or bench.run
        self.clock = clock
        self.prefix = [
            "env",
            f"PYTHONPATH={sdrdsp_dir or sdrdsp_jobs.default_repo_dir()}",
            python or sdrdsp_jobs.default_python(),
            "-m",
            "sdrdsp",
            "tdoa",
            "record",
        ]
        self.recordings: dict[str, Recording] = {}
        self._lock = threading.Lock()
        self._cancelled: OrderedDict[str, float] = OrderedDict()
        self._cleanup_stop = threading.Event()
        self._cleanup_thread: threading.Thread | None = None
        self._startup_cleanup()

    def _startup_cleanup(self) -> None:
        """Drop inaccessible leftovers from a previous service process."""
        self.root.mkdir(parents=True, exist_ok=True)
        for entry in self.root.iterdir():
            if entry.is_dir() and ID_RE.fullmatch(entry.name):
                shutil.rmtree(entry, ignore_errors=True)

    def start_cleanup(self) -> None:
        if self._cleanup_thread is not None and self._cleanup_thread.is_alive():
            return
        self._cleanup_stop.clear()

        def loop() -> None:
            while not self._cleanup_stop.wait(CLEANUP_INTERVAL):
                with faults.guard(None, "tdoa node", "old captures stay"):
                    self.cleanup()

        self._cleanup_thread = threading.Thread(target=loop, name="tdoa-node-cleanup", daemon=True)
        self._cleanup_thread.start()

    def stop_cleanup(self) -> None:
        self._cleanup_stop.set()
        thread = self._cleanup_thread
        if thread is not None:
            thread.join(2)
        self._cleanup_thread = None

    # -- the radio ------------------------------------------------------------
    def radio(self) -> tuple[str | None, str | None, str | None]:
        """(lease key, sdrdsp device spec, problem)."""
        r = self.manager.resolved.get(self.nc.device)
        if r is None:
            return None, None, f"no device named {self.nc.device!r}"
        if r.device is None:
            return None, None, f"{self.nc.device}: {r.problem}"
        d = r.device
        return d.key, d.soapy_args(), None

    def status(self, runner=None) -> dict:
        began = time.perf_counter()
        self.cleanup()
        key, spec, problem = self.radio()
        holder = self.manager.leases.holder(key) if key else None
        clock = chrony_tracking(runner or self.runner)  # a program: before the time is read
        with self._lock:
            retained = self._retained_bytes_locked()
            count = len(self.recordings)
        return {
            "node": self.nc.name,
            "time": self.clock(),
            "took": round(time.perf_counter() - began, 4),  # s, from the question to `time`
            "device": self.nc.device,
            "radio": spec,
            "problem": problem,
            "busy": holder,
            "format": self.nc.format,
            "max_seconds": self.nc.max_seconds,
            "clock": clock,
            "recordings": count,
            "retained_bytes": retained,
            "max_record_bytes": self.nc.max_record_bytes,
            "max_records": self.nc.max_records,
            "max_spool_bytes": self.nc.max_spool_bytes,
            "min_free_bytes": self.nc.min_free_bytes,
        }

    @staticmethod
    def _file_size(path: Path) -> int:
        try:
            info = path.stat(follow_symlinks=False)
        except FileNotFoundError:
            return 0
        return info.st_size if stat.S_ISREG(info.st_mode) else 0

    def _actual_bytes(self, rec: Recording) -> int:
        return sum(self._file_size(rec.folder / name) for name in rec.files)

    def _retained_bytes_locked(self) -> int:
        return sum(
            rec.reserved_bytes if rec.state in ("waiting", "recording") else self._actual_bytes(rec)
            for rec in self.recordings.values()
        )

    def _prune_cancelled_locked(self, now: float) -> None:
        while self._cancelled:
            rid, expiry = next(iter(self._cancelled.items()))
            if expiry > now and len(self._cancelled) <= TOMBSTONE_MAX:
                break
            self._cancelled.pop(rid, None)

    def _cancel_locked(self, rid: str, now: float) -> None:
        self._cancelled.pop(rid, None)
        self._cancelled[rid] = now + KEEP
        self._prune_cancelled_locked(now)

    # -- requests -------------------------------------------------------------
    def request(self, body: dict) -> Recording:
        """Validate a record request, lease the radio, start the job. ValueError
        means a bad request, DeviceBusy a busy radio, RuntimeError no radio."""
        self.cleanup()
        rid = str(body.get("id", ""))
        if not ID_RE.fullmatch(rid):
            raise ValueError("id: 1-64 letters, digits, '.', '_' or '-'")
        try:
            freq = parse_hz(body["freq"])
            rate = parse_hz(body.get("rate", "2.4M"))
            seconds = float(body.get("seconds", 1.0))
            start_at = float(body["start_at"])
            gain = None if body.get("gain") is None else float(body["gain"])
            expires_at = None if body.get("expires_at") is None else float(body.get("expires_at"))
        except KeyError as exc:
            raise ValueError(f"missing {exc.args[0]}") from None
        except (TypeError, ValueError) as exc:
            raise ValueError(str(exc)) from None
        fmt = str(body.get("format") or self.nc.format)
        if fmt not in FORMATS:
            raise ValueError(f"format must be one of {', '.join(FORMATS)}")
        if not 0.05 <= seconds <= self.nc.max_seconds:
            raise ValueError(f"seconds must be between 0.05 and {self.nc.max_seconds:g}")
        if not 0 < rate <= self.nc.max_rate:
            raise ValueError(f"rate must be at most {self.nc.max_rate:g}")
        if not all(math.isfinite(value) for value in (freq, rate, seconds, start_at)):
            raise ValueError("freq, rate, seconds and start_at must be finite")
        if freq <= 0:
            raise ValueError("freq must be positive")
        if gain is not None and not math.isfinite(gain):
            raise ValueError("gain must be finite")
        now = self.clock()
        if start_at < now - 0.5:
            raise ValueError(
                f"start_at is {now - start_at:.1f} s in the past: compare the clocks (chronyc)"
            )
        if start_at > now + MAX_LEAD:
            raise ValueError(f"start_at is more than {MAX_LEAD:g} s ahead")
        if expires_at is not None:
            if not math.isfinite(expires_at):
                raise ValueError("expires_at must be finite")
            if expires_at < start_at + seconds:
                raise ValueError("expires_at must cover the complete recording")
            if expires_at > start_at + seconds + KEEP:
                raise ValueError("expires_at is too far after the recording")
            if now >= expires_at:
                raise ValueError("recording request has expired")
        expected = math.ceil(rate * seconds) * FORMAT_BYTES[fmt]
        if expected > self.nc.max_record_bytes:
            raise ValueError(
                f"recording needs {expected} bytes; max_record_bytes is {self.nc.max_record_bytes}"
            )
        data_limit = min(self.nc.max_record_bytes, expected + max(RECORD_SLACK, expected // 100))
        reserved = data_limit + SIGMF_META_MAX
        key, spec, problem = self.radio()
        if problem:
            raise RuntimeError(problem)
        with self._lock:
            self._prune_cancelled_locked(now)
            if rid in self._cancelled:
                raise ValueError(f"recording {rid} was cancelled")
            if rid in self.recordings:
                raise ValueError(f"recording {rid} exists already")
            if len(self.recordings) >= self.nc.max_records:
                raise ValueError(f"node retains at most {self.nc.max_records} recordings")
            retained = self._retained_bytes_locked()
            if retained + reserved > self.nc.max_spool_bytes:
                raise ValueError(
                    f"recording would exceed max_spool_bytes ({self.nc.max_spool_bytes})"
                )
            self.root.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(self.root).free
            if free - reserved < self.nc.min_free_bytes:
                raise ValueError(
                    f"recording would leave less than {self.nc.min_free_bytes} free bytes"
                )
            # LeaseManager permits same-owner reentry, but this node has one radio.
            if any(r.state in ("waiting", "recording") for r in self.recordings.values()):
                raise DeviceBusy(key, OWNER)
            lease = self.manager.leases.acquire(key, OWNER)  # DeviceBusy propagates
            rec = Recording(
                rid,
                self.root / rid,
                start_at,
                seconds,
                created=now,
                reserved_bytes=reserved,
                data_limit=data_limit,
                expires_at=expires_at,
            )
            self.recordings[rid] = rec
        cmd = [
            *self.prefix,
            spec,
            str(rec.folder),
            f"{freq:.0f}",
            "--node",
            self.nc.name,
            "--rate",
            f"{rate:.0f}",
            "--seconds",
            f"{seconds:g}",
            "--start-at",
            f"{start_at:.6f}",
            "--format",
            fmt,
        ]
        if gain is not None:
            cmd += ["--gain", f"{gain:g}"]
        thread = threading.Thread(
            target=self._record, args=(rec, lease, cmd), name=f"tdoa-node-{rid}", daemon=True
        )
        try:
            thread.start()
        except BaseException:
            with self._lock:
                self.recordings.pop(rid, None)
            self.manager.leases.release(key, OWNER, lease)
            raise
        return rec

    def _record(self, rec: Recording, lease: Lease, cmd: list[str]) -> None:
        files = []
        late_s = None
        error = None
        try:
            rec.state = "recording"
            code, out = self.runner(cmd, max(0.0, rec.start_at - self.clock()) + rec.seconds + 60)
            names = [f"{self.nc.name}.sigmf-meta", f"{self.nc.name}.sigmf-data"]
            if code == 0 and all((rec.folder / n).is_file() for n in names):
                produced = []
                for entry in rec.folder.iterdir():
                    produced.append(entry.name)
                    if len(produced) > len(names):
                        break
                meta, data = (rec.folder / names[0]), (rec.folder / names[1])
                meta_size, data_size = self._file_size(meta), self._file_size(data)
                if set(produced) != set(names) or len(produced) != len(names):
                    error = "recording produced unexpected files"
                elif not meta_size or meta_size > SIGMF_META_MAX:
                    error = f"metadata exceeds {SIGMF_META_MAX} bytes or is not a regular file"
                elif not data_size or data_size > rec.data_limit:
                    error = f"recording produced {data_size} bytes; limit is {rec.data_limit}"
                elif meta_size + data_size > rec.reserved_bytes:
                    error = "recording exceeded its reserved spool bytes"
                else:
                    late_s = _late(out)
                    files = names
            else:
                error = _error_tail(out, f"recording failed (exit {code})")
        except Exception as exc:
            error = (str(exc) or type(exc).__name__)[-ERROR_MAX:]
        finally:
            self.manager.leases.release(lease.device, OWNER, lease)

        # Readers poll state without the lock. Publish it last, after releasing
        # the radio and finishing any cleanup. Keep the ID and bytes reserved
        # while deleting files, without blocking status or cancellation.
        with self._lock:
            if files and not rec.discard:
                rec.files = files
                rec.late_s = late_s
                rec.state = "done"
                return
        shutil.rmtree(rec.folder, ignore_errors=True)
        with self._lock:
            if rec.discard:
                del self.recordings[rec.id]
            rec.error = error or "recording cancelled"
            rec.state = "failed"

    def file(self, rid: str, name: str) -> Path:
        rec = self.recordings.get(rid)
        if rec is None or rec.discard or rec.state != "done":
            raise KeyError(rid)
        if name not in rec.files:
            raise KeyError(name)
        return rec.folder / name

    def delete(self, rid: str) -> bool:
        if not ID_RE.fullmatch(rid):
            return False
        now = self.clock()
        with self._lock:
            self._cancel_locked(rid, now)
            rec = self.recordings.get(rid)
            if rec is None or rec.discard:
                return True
            rec.discard = True
            if rec.state in ("waiting", "recording"):
                return True  # The worker owns cleanup until it publishes a final state.
        self._remove(rec)
        return True

    def _remove(self, rec: Recording) -> None:
        # Keep the ID occupied until the old worker's path is gone.
        shutil.rmtree(rec.folder, ignore_errors=True)
        with self._lock:
            del self.recordings[rec.id]

    def cleanup(self) -> None:
        now = self.clock()
        expired: list[Recording] = []
        with self._lock:
            self._prune_cancelled_locked(now)
            for rec in self.recordings.values():
                if not rec.discard and rec.state in ("done", "failed") and now - rec.created > KEEP:
                    rec.discard = True
                    expired.append(rec)
        for rec in expired:
            self._remove(rec)


def _late(output: str) -> float | None:
    import json

    for line in reversed(output.splitlines()):
        if line.startswith("{"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("event") == "tdoa_record":
                return d.get("late_s")
    return None


def _error_tail(output: str, fallback: str) -> str:
    """One bounded diagnostic line, regardless of a worker's output size."""
    tail = output[-(ERROR_MAX * 2) :]
    lines = [line.strip() for line in tail.splitlines() if line.strip()]
    return (lines[-1] if lines else fallback)[-ERROR_MAX:]


# --------------------------------------------------------------- dashboard


def make_extension(args, config, manager):
    from fastapi import Body, HTTPException
    from fastapi.responses import FileResponse

    from . import fleetnode
    from .extensions import Extension

    nc = parse(config.sections.get("tdoa_node"))
    if nc is None:
        return None
    grant = fleetnode.Grant(getattr(args, "fleet_key", None) or fleetnode.DEFAULT_KEY_FILE)
    st = manager.settings
    agent = Agent(
        nc,
        manager=manager,
        data_dir=st.data_dir,
        sdrdsp_dir=getattr(st, "sdrdsp_dir", None),
        python=getattr(st, "sdrdsp_python", None),
    )

    class TdoaNode(Extension):
        name = "tdoa_node"

        def __init__(self):
            self.agent = agent

        def start(self):
            agent.start_cleanup()

        def stop(self):
            agent.stop_cleanup()

        def grants(self, method, path, bearer):
            known = GRANTED.get(method)
            return bool(known and known.fullmatch(path) and grant.may(bearer, "record"))

        def routes(self, app):
            @app.get("/api/tdoa-node")
            def node():
                return agent.status()

            @app.post("/api/tdoa-node/record", status_code=202)
            def record(body: Any = Body(None)):  # noqa: B008
                if not isinstance(body, dict):
                    raise HTTPException(400, "send a JSON object")
                try:
                    return agent.request(body).to_dict()
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from None
                except DeviceBusy as exc:
                    raise HTTPException(409, str(exc)) from None
                except RuntimeError as exc:
                    raise HTTPException(503, str(exc)) from None

            @app.get("/api/tdoa-node/record/{rid}")
            def state(rid: str):
                rec = agent.recordings.get(rid)
                if rec is None:
                    raise HTTPException(404, f"no recording {rid}")
                return rec.to_dict()

            @app.get("/api/tdoa-node/record/{rid}/{name}")
            def download(rid: str, name: str):
                try:
                    return FileResponse(agent.file(rid, name))
                except KeyError:
                    raise HTTPException(404, "no such file") from None

            @app.delete("/api/tdoa-node/record/{rid}")
            def drop(rid: str):
                if not agent.delete(rid):
                    raise HTTPException(400, f"invalid recording id {rid!r}")
                return {"deleted": rid}

        def status(self):
            return {"node": nc.name, "recordings": len(agent.recordings)}

    return TdoaNode()
