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

and `sdrbox serve` then answers the PC (same token as the dashboard,
`Authorization: Bearer ...`, plus the X-Sdrbox header):

    GET    /api/tdoa-node                    node name, radio, clock (chrony)
    POST   /api/tdoa-node/record             {id, freq, rate, seconds, start_at, gain}
    GET    /api/tdoa-node/record/{id}        waiting | recording | done | failed
    GET    /api/tdoa-node/record/{id}/{file} <name>.sigmf-meta / .sigmf-data
    DELETE /api/tdoa-node/record/{id}        drop the files once fetched

The radio is leased for the recording like a station takes it, so a busy
radio answers 409 instead of being shared. Recordings nobody fetched are
removed after an hour. Nothing is transmitted.
"""

from __future__ import annotations

import re
import shutil
import socket
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import bench, sdrdsp_jobs
from . import config as cfg
from .leases import DeviceBusy
from .units import parse_hz

OWNER = "tdoa-node"
FORMATS = ("ci8", "ci16", "cf32")
ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
MAX_LEAD = 300.0  # a start time further ahead than this is refused
KEEP = 3600.0  # unfetched recordings are dropped after this


@dataclass
class NodeConfig:
    device: str
    name: str
    max_seconds: float = 10.0
    max_rate: float = 20e6
    format: str = "ci16"


def parse(section: Any) -> NodeConfig | None:
    if section is None:
        return None
    if not isinstance(section, dict) or not section.get("device"):
        raise cfg.ConfigError("tdoa_node: needs device (a name from devices:)")
    unknown = set(section) - {"device", "name", "max_seconds", "max_rate", "format"}
    if unknown:
        raise cfg.ConfigError(f"tdoa_node: unknown key(s) {', '.join(sorted(unknown))}")
    try:
        nc = NodeConfig(
            device=str(section["device"]),
            name=str(section.get("name") or socket.gethostname()),
            max_seconds=float(section.get("max_seconds", 10.0)),
            max_rate=parse_hz(section.get("max_rate", "20M")),
            format=str(section.get("format", "ci16")),
        )
    except (TypeError, ValueError) as exc:
        raise cfg.ConfigError(f"tdoa_node: {exc}") from None
    if nc.format not in FORMATS:
        raise cfg.ConfigError(f"tdoa_node: format must be one of {', '.join(FORMATS)}")
    if not ID_RE.match(nc.name):
        raise cfg.ConfigError("tdoa_node: name may use letters, digits, '.', '_' and '-'")
    if not 0.05 <= nc.max_seconds <= 60:
        raise cfg.ConfigError("tdoa_node: max_seconds must be between 0.05 and 60")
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
        return {"ok": False, "source": "chrony", "error": out.strip() or f"exit {code}"}
    parts = out.strip().splitlines()[-1].split(",") if out.strip() else []
    if len(parts) < 14:
        return {"ok": False, "source": "chrony", "error": f"unexpected output: {out.strip()!r}"}
    try:
        offset = float(parts[4])
        rms = float(parts[6])
        stratum = int(parts[2])
    except ValueError:
        return {"ok": False, "source": "chrony", "error": f"unexpected output: {out.strip()!r}"}
    leap = parts[13].strip()
    return {
        "ok": leap == "Normal" and abs(offset) < 0.01 and stratum < 16,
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
        key, spec, problem = self.radio()
        holder = self.manager.leases.holder(key) if key else None
        return {
            "node": self.nc.name,
            "time": self.clock(),
            "device": self.nc.device,
            "radio": spec,
            "problem": problem,
            "busy": holder,
            "format": self.nc.format,
            "max_seconds": self.nc.max_seconds,
            "clock": chrony_tracking(runner or self.runner),
            "recordings": len(self.recordings),
        }

    # -- requests -------------------------------------------------------------
    def request(self, body: dict) -> Recording:
        """Validate a record request, lease the radio, start the job. ValueError
        means a bad request, DeviceBusy a busy radio, RuntimeError no radio."""
        self.cleanup()
        rid = str(body.get("id", ""))
        if not ID_RE.match(rid):
            raise ValueError("id: 1-64 letters, digits, '.', '_' or '-'")
        try:
            freq = parse_hz(body["freq"])
            rate = parse_hz(body.get("rate", "2.4M"))
            seconds = float(body.get("seconds", 1.0))
            start_at = float(body["start_at"])
            gain = None if body.get("gain") is None else float(body["gain"])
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
        now = self.clock()
        if start_at < now - 0.5:
            raise ValueError(
                f"start_at is {now - start_at:.1f} s in the past: compare the clocks (chronyc)"
            )
        if start_at > now + MAX_LEAD:
            raise ValueError(f"start_at is more than {MAX_LEAD:g} s ahead")
        key, spec, problem = self.radio()
        if problem:
            raise RuntimeError(problem)
        with self._lock:
            if rid in self.recordings:
                raise ValueError(f"recording {rid} exists already")
            self.manager.leases.acquire(key, OWNER)  # DeviceBusy propagates
            rec = Recording(rid, self.root / rid, start_at, seconds)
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
        threading.Thread(
            target=self._record, args=(rec, key, cmd), name=f"tdoa-node-{rid}", daemon=True
        ).start()
        return rec

    def _record(self, rec: Recording, key: str, cmd: list[str]) -> None:
        try:
            rec.state = "recording"
            code, out = self.runner(cmd, max(0.0, rec.start_at - self.clock()) + rec.seconds + 60)
            names = [f"{self.nc.name}.sigmf-meta", f"{self.nc.name}.sigmf-data"]
            if code == 0 and all((rec.folder / n).is_file() for n in names):
                rec.files = names
                rec.late_s = _late(out)
                rec.state = "done"
            else:
                lines = [ln for ln in out.strip().splitlines() if ln.strip()]
                rec.error = lines[-1] if lines else f"recording failed (exit {code})"
                rec.state = "failed"
        finally:
            self.manager.leases.release(key, OWNER)

    def file(self, rid: str, name: str) -> Path:
        rec = self.recordings.get(rid)
        if rec is None:
            raise KeyError(rid)
        if name not in rec.files:
            raise KeyError(name)
        return rec.folder / name

    def delete(self, rid: str) -> bool:
        with self._lock:
            rec = self.recordings.get(rid)
            if rec is None or rec.state in ("waiting", "recording"):
                return False
            del self.recordings[rid]
        shutil.rmtree(rec.folder, ignore_errors=True)
        return True

    def cleanup(self) -> None:
        now = self.clock()
        for rid, rec in list(self.recordings.items()):
            if rec.state in ("done", "failed") and now - rec.created > KEEP:
                self.delete(rid)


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


# --------------------------------------------------------------- dashboard


def make_extension(args, config, manager):
    from fastapi import Body, HTTPException
    from fastapi.responses import FileResponse

    from .extensions import Extension

    nc = parse(config.sections.get("tdoa_node"))
    if nc is None:
        return None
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
                    raise HTTPException(409, f"recording {rid} is unknown or still running")
                return {"deleted": rid}

        def status(self):
            return {"node": nc.name, "recordings": len(agent.recordings)}

    return TdoaNode()
