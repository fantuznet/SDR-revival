"""What this box tells the others of its fleet, and what they may do here.

A main box shows several sdrbox machines on one page (fleet.py). It asks each
of them for one small report instead of logging in to its dashboard:

    GET  /api/fleet/box                              radios, stations, health, decodes
    POST /api/fleet/box/stations/{name}/start|stop   only with a key that may control
    ...  /api/tdoa-node...                           only with a key that may record

The caller sends this box's *fleet key* (`Authorization: Bearer ...`). The key
opens these addresses and nothing else: no settings, no files, no
transmitting, and of the recordings only those that a direction-finding run
asked for (tdoa_node.py). `sudo sdrbox fleet share` makes it, in
/etc/sdrbox/fleet.key::

    view:<random>              the others may look
    control:<random>           they may also start and stop this box's stations
    record:<random>            they may only have this box record for TDOA
    view+record:<random>       both, and control+record:<random>

The role is read from this file only, so it changes here without pairing
again. Without the file the addresses answer to the dashboard's own login.
"""

from __future__ import annotations

import hmac
import os
import re
import shutil
import socket
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import __version__
from .paths import native
from .units import format_hz

DEFAULT_KEY_FILE = native("/etc/sdrbox/fleet.key")
FORMAT = 1
REPORT_PATH = "/api/fleet/box"
ACTION_RE = re.compile(r"/api/fleet/box/stations/([^/]{1,80})/(start|stop)")
# What the holder of a key may do, by the role in the key file.
ROLES = {
    "view": frozenset({"look"}),
    "control": frozenset({"look", "control"}),
    "record": frozenset({"record"}),
    "view+record": frozenset({"look", "record"}),
    "control+record": frozenset({"look", "control", "record"}),
}
KEY_RE = re.compile(rf"({'|'.join(map(re.escape, ROLES))}):([A-Za-z0-9_-]{{32,128}})")
RECORD_ONLY = "this box is shared for TDOA recordings only"
MAX_KEY_BYTES = 4096

BOX_PREFIX = "box:"  # the health check's name for another box of the fleet

MAX_RADIOS = 32
MAX_STATIONS = 64
MAX_PROBLEMS = 20
MAX_DECODES = 20
MAX_TEXT = 200
# Several main boxes, or one that asks fast: the report is built this often at most.
REPORT_TTL = 2.0


def clip(value: Any, limit: int = MAX_TEXT) -> str:
    """One line of plain text: no control characters, at most `limit` long."""
    text = "".join(c if c.isprintable() else " " for c in str(value if value is not None else ""))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Grant:
    """The fleet key of this box, read again whenever its file changes."""

    def __init__(self, path: str | Path = DEFAULT_KEY_FILE):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._stamp: tuple | None = None
        self._value: tuple[str, str] | None = None

    def current(self) -> tuple[str, str] | None:
        """(role, key), or None when this box is not shared."""
        try:
            info = os.lstat(self.path)
            stamp = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        except OSError:
            stamp = None
        with self._lock:
            if stamp is None or stamp != self._stamp:
                self._value = self._read() if stamp else None
                self._stamp = stamp
            return self._value

    def _read(self) -> tuple[str, str] | None:
        from .tdoa import _read_regular_file

        try:
            text = _read_regular_file(self.path, MAX_KEY_BYTES).decode("ascii").strip()
        except (OSError, ValueError):
            return None
        match = KEY_RE.fullmatch(text)
        return (match[1], match[2]) if match else None

    def role(self, bearer: str) -> str | None:
        """The role of the holder of `bearer` (a key of ROLES), or None."""
        now = self.current()
        if not now or not bearer:
            return None
        same = hmac.compare_digest(bearer.encode("utf-8", "surrogatepass"), now[1].encode())
        return now[0] if same else None

    def may(self, bearer: str, what: str) -> bool:
        """Does the key `bearer` allow this: "look", "control" or "record"?"""
        return what in ROLES.get(self.role(bearer) or "", ())


def bearer_of(request: Any) -> str:
    value = request.headers.get("authorization", "")
    return value[7:].strip() if value[:7].lower() == "bearer " else ""


class HourCount:
    """Messages per station in the last hour, in one-minute steps."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._minutes: deque[tuple[int, dict[str, int]]] = deque(maxlen=61)

    def add(self, station: str) -> None:
        minute = int(self.clock() // 60)
        with self._lock:
            if not self._minutes or self._minutes[-1][0] != minute:
                self._minutes.append((minute, {}))
            row = self._minutes[-1][1]
            if station in row or len(row) < 4 * MAX_STATIONS:
                row[station] = row.get(station, 0) + 1

    def counts(self) -> dict[str, int]:
        oldest = int(self.clock() // 60) - 60
        out: dict[str, int] = {}
        with self._lock:
            for minute, row in self._minutes:
                if minute > oldest:
                    for station, n in row.items():
                        out[station] = out.get(station, 0) + n
        return out


def what(st: dict) -> str:
    """A station's job in a few words, from its entry in Manager.snapshot()."""
    run, extra = st["run"], st.get("extra") or {}
    if run == "free":
        return "free for SDR++ / GNU Radio"
    if run == "openwebrx":
        return "OpenWebRX+: " + ", ".join(st.get("profiles") or [])
    if run == "recorder":
        job = "recording"
    elif run == "sdrdsp":
        job = " ".join(["sdrdsp", *(str(extra[k]) for k in ("command", "mode") if extra.get(k))])
    else:
        job = st.get("decoder") or run
    return f"{job} @ {format_hz(st['freq'])}" if st.get("freq") else job


def decode_row(item: dict) -> dict:
    """A decode of the live feed as plain words: who sent it and what it said."""
    meta = item.get("meta") or {}
    data = item.get("data") or {}
    facts = [f"{k} {v}" for k, v in meta.get("facts") or []]
    own = data.get("text")  # what a decoder or job says in its own words
    text = own if isinstance(own, str) and own else "  ".join(f"{k}={v}" for k, v in data.items())
    text = " · ".join(facts) or text
    return {
        "station": clip(item.get("station"), 80),
        "received": item.get("received"),
        "kind": clip(meta.get("kind") or "", 20),
        "ident": clip(meta.get("ident") or "", 80),
        "label": clip(meta.get("label") or "", 80),
        "text": clip(text),
    }


def host_facts(data_dir: Path | None) -> dict[str, Any]:
    from . import kiosk

    try:
        load = round(os.getloadavg()[0], 2)
    except (OSError, AttributeError):  # Windows has no load average
        load = None
    disk = None
    for folder in (data_dir, Path(Path.cwd().anchor or "/")):
        if folder is not None and folder.exists():
            usage = shutil.disk_usage(folder)
            disk = {"free": usage.free, "total": usage.total}
            break
    return {
        "temp_c": kiosk.cpu_temp(),
        "load": load,
        "cpus": os.cpu_count(),
        "memory": kiosk.meminfo(),
        "uptime_s": kiosk.uptime(),
        "disk": disk,
    }


class Reporter:
    """Builds this box's report from what the manager already knows."""

    def __init__(self, manager: Any, host: Callable[[], dict] | None = None):
        from . import board

        self.manager = manager
        self.started = time.time()
        self.counts = HourCount()
        self.health: list[dict] = []
        data_dir = getattr(getattr(manager, "settings", None), "data_dir", None)
        self._host = host or (lambda: host_facts(Path(data_dir) if data_dir else None))
        try:
            found = board.detect()
            self.board = {"key": found.key, "model": clip(found.model, 80)}
        except ValueError:
            self.board = {"key": "pc", "model": ""}
        self._lock = threading.Lock()
        self._cached: tuple[float, dict] | None = None

    def attach(self, manager: Any) -> None:
        manager.subscribe("message", self._message)
        manager.subscribe("health", self._health)

    def _message(self, station: str, received: float, data: dict) -> None:
        self.counts.add(station)

    def _health(self, results: list[dict]) -> None:
        # What this box says about others (Fleet.health) stays here: two boxes
        # that watch each other would hand one problem back and forth for ever.
        self.health = [r for r in results if not str(r["device"]).startswith(BOX_PREFIX)]

    def report(self, fresh: bool = False) -> dict:
        with self._lock:
            now = time.monotonic()
            if fresh or self._cached is None or now - self._cached[0] >= REPORT_TTL:
                self._cached = (now, self._build())
            return {**self._cached[1], "time": time.time()}

    def _build(self) -> dict:
        snap = self.manager.snapshot()
        hour = self.counts.counts()
        stations = []
        for st in snap["stations"][:MAX_STATIONS]:
            job = st.get("job") or {}
            tail = (job.get("log_tail") or [""])[-1] if st["state"] == "failed" else ""
            stations.append(
                {
                    "name": clip(st["name"], 80),
                    "device": clip(st["device"], 80),
                    "run": st["run"],
                    "what": clip(what(st)),
                    "state": st["state"],
                    "autostart": bool(st["autostart"]),
                    "restarts": int(job.get("restarts") or 0),
                    "error": clip(tail),
                    "hour": hour.get(st["name"], 0),
                }
            )
        levels = {"PASS": 0, "WARN": 0, "FAIL": 0}
        for row in self.health:
            levels[row["status"]] = levels.get(row["status"], 0) + 1
        bad = [r for r in self.health if r["status"] != "PASS"]
        bad.sort(key=lambda r: r["status"] != "FAIL")
        feed = [m for m in list(self.manager.feed)[-4 * MAX_DECODES :] if m["station"] != "sdrbox"]
        return {
            "format": FORMAT,
            "host": clip(socket.gethostname(), 80),
            "version": __version__,
            "started": self.started,
            "board": self.board,
            "system": self._host(),
            "radios": [
                {
                    "name": clip(d["name"], 80),
                    "driver": clip(d["driver"], 40),
                    "present": bool(d["present"]),
                    "problem": clip(d["problem"] or ""),
                    "active": clip(d["active"] or "", 80),
                    "in_use": bool(d.get("in_use")),
                }
                for d in snap["devices"][:MAX_RADIOS]
            ],
            "unnamed": len(snap["unnamed"]),
            "stations": stations,
            "health": {
                **levels,
                "problems": [
                    {
                        "device": clip(r["device"], 80),
                        "check": clip(r["check"], 80),
                        "status": r["status"],
                        "detail": clip(r["detail"]),
                    }
                    for r in bad[:MAX_PROBLEMS]
                ],
            },
            "hour": sum(hour.values()),
            "decodes": [decode_row(m) for m in reversed(feed[-MAX_DECODES:])],
        }


def add_routes(app: Any, reporter: Reporter, grant: Grant) -> None:
    from fastapi import HTTPException, Request

    from .leases import DeviceBusy
    from .manager import StationError

    def may(request: Request, what: str) -> bool:
        # Whoever got this far holds the dashboard's login or a key (web.py says
        # which). A key that ended since then is not a login.
        bearer = bearer_of(request)
        if grant.role(bearer) or getattr(request.state, "by_key", False):
            return grant.may(bearer, what)
        return True

    def box(request: Request):
        """This box for the Fleet page of another one."""
        if not may(request, "look"):
            raise HTTPException(403, RECORD_ONLY)
        return {
            **reporter.report(),
            "control": may(request, "control"),
            "record": may(request, "record"),
        }

    def act(name: str, verb: str, request: Request):
        if verb not in ("start", "stop"):
            raise HTTPException(404, "start or stop")
        if not may(request, "look"):
            raise HTTPException(403, RECORD_ONLY)
        if not may(request, "control"):
            raise HTTPException(
                403,
                "this box is shared for looking only; "
                "allow it there with `sudo sdrbox fleet share --control`",
            )
        manager = reporter.manager
        try:
            if verb == "start":
                manager.start_station(name, manual=True)
            else:
                manager.stop_station(name)
        except StationError as exc:
            raise HTTPException(404 if "unknown" in str(exc) else 409, str(exc)) from None
        except DeviceBusy as exc:
            raise HTTPException(409, str(exc)) from None
        return {
            **reporter.report(fresh=True),
            "control": True,
            "record": may(request, "record"),
        }

    # `from __future__ import annotations` leaves "Request" a string that FastAPI
    # looks up in this module, where fastapi (an optional extra) is not imported.
    for handler in (box, act):
        handler.__annotations__["request"] = Request
    app.get(REPORT_PATH)(box)
    app.post(REPORT_PATH + "/stations/{name}/{verb}")(act)


def granted(grant: Grant, method: str, path: str, bearer: str) -> bool:
    """May the holder of `bearer` make this request without the dashboard's login?

    Exactly the report and the two station actions; add_routes answers 403 to
    a key whose role is not enough. tdoa_node.py adds its own addresses."""
    if method == "GET":
        known = path == REPORT_PATH
    else:
        known = method == "POST" and ACTION_RE.fullmatch(path) is not None
    return known and grant.role(bearer) is not None
