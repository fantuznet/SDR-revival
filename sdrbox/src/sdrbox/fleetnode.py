"""What this box tells the others of its fleet, and what they may do here.

A main box shows several sdrbox machines on one page (fleet.py). It asks each
of them for one small report instead of logging in to its dashboard:

    GET  /api/fleet/box                              radios, stations, health, decodes
    GET  /api/fleet/box/places                       where the last things heard are, for the map
    GET  /api/fleet/box/messages                     only with a key that may read the message log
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
    view+messages:<random>     look, and read this box's message log a page at a time
                               (fleetlog.py); also behind control, view+record and
                               control+record

The role is read from this file only, so it changes here without pairing
again. Without the file the addresses answer to the dashboard's own login.
"""

from __future__ import annotations

import hmac
import json
import math
import os
import re
import shutil
import socket
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from . import __version__, origin, oscompat
from .paths import native
from .store import MAX_FOLLOWED_DATA as MAX_DATA_BYTES
from .units import format_hz

DEFAULT_KEY_FILE = native("/etc/sdrbox/fleet.key")
FORMAT = 1
REPORT_PATH = "/api/fleet/box"
PLACES_PATH = REPORT_PATH + "/places"
MESSAGES_PATH = REPORT_PATH + "/messages"
ACTION_RE = re.compile(r"/api/fleet/box/stations/([^/]{1,80})/(start|stop)")
# What the holder of a key may do, by the role in the key file.
ROLES = {
    "view": frozenset({"look"}),
    "control": frozenset({"look", "control"}),
    "record": frozenset({"record"}),
    "view+record": frozenset({"look", "record"}),
    "control+record": frozenset({"look", "control", "record"}),
}
ROLES |= {f"{r}+messages": may | {"messages"} for r, may in ROLES.items() if "look" in may}
KEY_RE = re.compile(rf"({'|'.join(map(re.escape, ROLES))}):([A-Za-z0-9_-]{{32,128}})")
RECORD_ONLY = "this box is shared for TDOA recordings only"
NO_MESSAGES = (
    "this box does not hand out its message log; "
    "allow it there with `sudo sdrbox fleet share --messages`"
)
MAX_KEY_BYTES = 4096

BOX_PREFIX = "box:"  # the health check's name for another box of the fleet

MAX_RADIOS = 32
MAX_STATIONS = 64
MAX_PROBLEMS = 20
MAX_DECODES = 20
MAX_RUNS = 40  # planned ones
PLAN_AHEAD = timedelta(hours=24)
PLAN_TTL = 20.0  # seconds; working out a day of passes takes longer than the rest
MAX_TEXT = 200
MAX_ADVICE = 600  # what is wrong with a radio, and what to do
# Several main boxes, or one that asks fast: the report is built this often at most.
REPORT_TTL = 2.0

# Places for another box's map: the newest one of each sender, about 150 bytes each.
MAX_PLACES_PER_KIND = 100
MAX_PLACES = 300
PLACE_AGE = 3600.0  # what was not heard for this long is not handed over
PLACE_ROWS = 2000  # newest decodes looked through for them
PLACES_TTL = 5.0
PLACE_NUMBERS = {
    "alt_m": (-500.0, 100_000.0),
    "course": (0.0, 360.0),
    "speed_kmh": (0.0, 100_000.0),
}
PLACE_TEXTS = {
    "symbol": 2, "comment": 120, "object": 20, "owner": 20, "locator": 8, "squawk": 4,
    "category": 4, "shiptype_text": 40, "destination": 40, "callsign": 20, "status_text": 60,
}  # fmt: skip
PLACE_FLAGS = ("ground", "digipeated")

# The message log for another box: one page of it per question.
MAX_PAGE_ROWS = 500
MAX_PAGE_BYTES = 512 << 10  # tdoa.http reads answers up to 1 MiB
MAX_DEPTH = 20  # lists and mappings inside one another in a message
MAX_LABEL = 200
MAX_ID = 2**63 - 1  # SQLite's largest row number
PAGE_WAIT = 2.0  # one page is built at a time; who waits longer than this asks again


def clip(value: Any, limit: int = MAX_TEXT) -> str:
    """One line of plain text: no control characters, at most `limit` long."""
    text = "".join(c if c.isprintable() else " " for c in str(value if value is not None else ""))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def plain(value: Any) -> bool:
    """Can this be written as JSON in UTF-8, and be read back by anyone? Python's own
    JSON also takes NaN, half a character and any depth."""

    def flat(value: Any, left: int) -> bool:
        inner = value.values() if isinstance(value, dict) else value
        if not isinstance(value, dict | list):
            return True
        return left > 0 and all(flat(v, left - 1) for v in inner)

    try:
        json.dumps(value, allow_nan=False, ensure_ascii=False).encode()
    except (TypeError, ValueError, RecursionError):
        return False
    return flat(value, MAX_DEPTH)


def sendable(raw: str | None, size: int) -> dict:
    """A stored message's details as they go to another box (Store.follow)."""
    if raw is None:
        return {"left_out": f"{size} bytes, too long to hand over"}
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        data = None
    return data if isinstance(data, dict) and plain(data) else {"left_out": "not readable"}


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
        """Does the key `bearer` allow this: "look", "control", "record" or "messages"?"""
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


FOUND = ("channels", "carriers", "networks")  # what a network watch counts


def _experiment(data: dict) -> str:
    """A block of an experiment or a network watch in short: "DMR at 461.675 MHz: 2 channels".
    Empty for what has no such short form."""
    if data.get("event") != "invent" or not isinstance(data.get("freq"), int | float):
        return ""
    result, said = data.get("result"), data.get("error") or data.get("why")
    if not said and isinstance(result, dict):
        found = {k: len(v) for k, v in result.items() if k in FOUND and isinstance(v, list)}
        said = ", ".join(f"{n} {k.removesuffix('s') if n == 1 else k}" for k, n in found.items())
    name = str(data.get("name"))
    name = name.upper() if name in ("dmr", "tetra", "tetrapol") else name
    return f"{name} at {format_hz(data['freq'])}: {said}" if said else ""


def decode_row(item: dict) -> dict:
    """A decode of the live feed as plain words: who sent it and what it said."""
    meta = item.get("meta") or {}
    data = item.get("data") or {}
    facts = [f"{k} {v}" for k, v in meta.get("facts") or []]
    own = data.get("text")  # what a decoder or job says in its own words
    own = own if isinstance(own, str) and own else _experiment(data)
    text = " · ".join(facts) or own or "  ".join(f"{k}={v}" for k, v in data.items())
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

    load = kiosk.loadavg()
    disk: dict[str, int] = {}
    for folder in (data_dir, Path(Path.cwd().anchor or "/")):
        if folder is not None and folder.exists():
            usage = shutil.disk_usage(folder)
            disk = {"free": usage.free, "total": usage.total}
            break
    return {
        "temp_c": kiosk.cpu_temp(),
        "load": round(load[0], 2) if load else None,
        "cpus": os.cpu_count(),
        "memory": kiosk.meminfo() or {},
        "uptime_s": kiosk.uptime(),
        "disk": disk,
    }


def planned(manager: Any) -> list[dict]:
    """The runs and bookings of the next day (scheduler.py), without what a person wrote."""
    sch = getattr(manager, "scheduler", None)
    if sch is None:
        return []
    return [
        {
            "radio": clip(r.device, 80),
            "title": "a booking" if r.booking else clip(r.satellite or r.schedule, 80),
            "station": "" if r.booking else clip(r.station, 80),
            "start": round(r.start.timestamp()),
            "end": round(r.end.timestamp()),
            "status": r.status,
            "booked": bool(r.booking),
        }
        for r in sch.plan(window=PLAN_AHEAD, wait=False)[:MAX_RUNS]
    ]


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
        self._places: tuple[float, list[dict]] | None = None
        self._plan: tuple[float, list[dict]] = (0.0, [])  # good until then
        self._paging = threading.Lock()

    def attach(self, manager: Any) -> None:
        manager.subscribe("message", self._message)
        manager.subscribe("health", self._health)

    def _message(self, station: str, received: float, data: dict) -> None:
        if data.get("event") != "recording":  # it began or ended: nothing was decoded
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

    def places(self, now: float | None = None) -> list[dict]:
        """Where the senders heard in the last hour are: the newest place of each."""
        with self._lock:
            tick = time.monotonic()
            if self._places is None or tick - self._places[0] >= PLACES_TTL:
                self._places = (tick, self._find_places(time.time() if now is None else now))
            return self._places[1]

    def _find_places(self, now: float) -> list[dict]:
        from . import places, trafficmap
        from .positions import position_of

        # Aircraft from the decoder's own list: the store has a row a minute of each.
        rows = trafficmap.live_aircraft(trafficmap.adsb_paths(self.manager), now)
        store = getattr(self.manager, "message_store", None)
        if store is not None:
            kinds = ",".join(k for k in trafficmap.STORE_KINDS if k != "adsb")
            since = now - PLACE_AGE
            # Those with a place, as the map does (trafficmap.py), once the index knows them.
            area = places.EVERYWHERE if store.places_known_from(since) is None else None
            rows += store.search(kind=kinds, since=since, limit=PLACE_ROWS, area=area)["items"]
        rows.sort(key=lambda r: -r["time"])
        out: list[dict] = []
        seen: set[tuple] = set()
        count: dict[str, int] = {}
        for row in rows:
            kind = row["kind"]
            pos = position_of(kind, row["data"])
            if pos is None or count.get(kind, 0) >= MAX_PLACES_PER_KIND:
                continue
            pos["owner"] = pos.pop("ident", None)
            who = (kind, pos.get("object") or pos["owner"] or row["ident"] or row["station"])
            if who in seen or pos.get("killed"):
                seen.add(who)
                continue
            seen.add(who)
            count[kind] = count.get(kind, 0) + 1
            out.append(
                {
                    "kind": kind,
                    "ident": clip(row["ident"] or who[1], 80),
                    "label": clip(row["label"], 120),
                    "station": clip(row["station"], 80),
                    "time": round(row["time"], 1),
                    "lat": round(pos["lat"], 5),
                    "lon": round(pos["lon"], 5),
                    **{k: pos[k] for k in PLACE_NUMBERS if pos.get(k) is not None},
                    **{k: clip(pos[k], n) for k, n in PLACE_TEXTS.items() if pos.get(k)},
                    **{k: True for k in PLACE_FLAGS if pos.get(k)},
                }
            )
            if len(out) >= MAX_PLACES:
                break
        return out

    def store(self) -> Any:
        return getattr(self.manager, "message_store", None)

    def messages(self, source: str, after: int, at: float | None, since: float, limit: int) -> dict:
        """One page of this box's own message log, oldest first, after the message where
        the asking box stopped (Store.follow). Raises TimeoutError when others ask too."""
        if not self._paging.acquire(timeout=PAGE_WAIT):
            raise TimeoutError("busy with another question for messages")
        try:
            page = self.store().follow(
                source, after, at, since, min(limit, MAX_PAGE_ROWS), MAX_DATA_BYTES
            )
        finally:
            self._paging.release()
        out, size = [], 0
        after, at = page["after"], page["at"]
        for r in page["rows"]:
            row = {
                "id": r["id"],
                "time": r["ts"],
                "station": clip(r["station"], 80),
                "kind": r["kind"],
                "ident": clip(r["ident"], 80),
                "label": clip(r["label"], MAX_LABEL),
                "data": sendable(r["data"], r["size"]),
            }
            size += len(json.dumps(row))
            if out and size > MAX_PAGE_BYTES:
                after, at = out[-1]["id"], out[-1]["time"]  # the rest is for the next page
                break
            out.append(row)
        return {
            "format": FORMAT,
            "source": page["source"],
            "anew": page["anew"],
            "messages": out,
            "after": after,
            "at": at,
            "newest": page["newest"],
        }

    def _planned(self) -> list[dict]:
        now = time.monotonic()
        if now >= self._plan[0]:
            self._plan = (now + PLAN_TTL, planned(self.manager))
        return self._plan[1]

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
            "windows": oscompat.WINDOWS,  # there the commands need no sudo
            "started": self.started,
            "board": self.board,
            "system": self._host(),
            "radios": [
                {
                    "name": clip(d["name"], 80),
                    "driver": clip(d["driver"], 40),
                    "present": bool(d["present"]),
                    "problem": clip(d["problem"] or "", MAX_ADVICE),
                    "silent": bool(d.get("silent")),
                    "trouble": clip(d.get("trouble") or "", MAX_ADVICE),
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
            "plan": self._planned(),
            "decodes": [decode_row(m) for m in reversed(feed[-MAX_DECODES:])],
        }


def add_routes(app: Any, reporter: Reporter, grant: Grant) -> None:
    from fastapi import HTTPException, Query, Request
    from fastapi.responses import JSONResponse

    from .leases import DeviceBusy
    from .manager import RadioKept, StationError

    def may(request: Request, what: str) -> bool:
        # Whoever got this far holds the dashboard's login or a key (web.py says
        # which). A key that ended since then is not a login.
        bearer = bearer_of(request)
        if grant.role(bearer) or getattr(request.state, "by_key", False):
            return grant.may(bearer, what)
        return True

    def rights(request: Request) -> dict:
        # "messages" is missing in the report of a box that is too old to hand them out.
        return {what: may(request, what) for what in ("control", "record", "messages")}

    def box(request: Request):
        """This box for the Fleet page of another one."""
        if not may(request, "look"):
            raise HTTPException(403, RECORD_ONLY)
        return {**reporter.report(), **rights(request)}

    def places(request: Request):
        """What this box heard, for the map of another one."""
        if not may(request, "look"):
            raise HTTPException(403, RECORD_ONLY)
        return {"format": FORMAT, "places": reporter.places()}

    def messages(
        request: Request,
        source: str = Query("", max_length=80),
        after: int = Query(0, ge=0, le=MAX_ID),
        at: float | None = None,
        since: float = 0.0,
        limit: int = Query(MAX_PAGE_ROWS, ge=1, le=MAX_PAGE_ROWS),
    ):
        """This box's message log, for a box that keeps a copy (fleetlog.py)."""
        if not may(request, "look"):
            raise HTTPException(403, RECORD_ONLY)
        if not may(request, "messages"):
            raise HTTPException(403, NO_MESSAGES)
        if not math.isfinite(since) or (at is not None and not math.isfinite(at)):
            raise HTTPException(422, "at and since must be times")
        if reporter.store() is None:
            raise HTTPException(409, "this box keeps no messages (--no-store)")
        try:
            return reporter.messages(source, after, at, since, limit)
        except TimeoutError as exc:
            raise HTTPException(503, str(exc)) from None

    def act(name: str, verb: str, request: Request, radio: str = ""):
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
        if radio in origin.CHOICES:  # what the person over there answered
            origin.current().radio = radio
        try:
            if verb == "start":
                manager.start_station(name, manual=True)
            else:
                manager.stop_station(name)
        except RadioKept as kept:
            return JSONResponse({"detail": kept.text, "kept": kept.info}, status_code=409)
        except StationError as exc:
            raise HTTPException(404 if "unknown" in str(exc) else 409, str(exc)) from None
        except DeviceBusy as exc:
            raise HTTPException(409, str(exc)) from None
        return {**reporter.report(fresh=True), **rights(request)}

    # `from __future__ import annotations` leaves "Request" a string that FastAPI
    # looks up in this module, where fastapi (an optional extra) is not imported.
    for handler in (box, places, messages, act):
        handler.__annotations__["request"] = Request
    app.get(REPORT_PATH)(box)
    app.get(PLACES_PATH)(places)
    app.get(MESSAGES_PATH)(messages)
    app.post(REPORT_PATH + "/stations/{name}/{verb}")(act)


def granted(grant: Grant, method: str, path: str, bearer: str) -> bool:
    """May the holder of `bearer` make this request without the dashboard's login?

    Exactly the report, the places, the message log and the two station actions;
    add_routes answers 403 to a key whose role is not enough. tdoa_node.py adds its own
    addresses."""
    if method == "GET":
        known = path in (REPORT_PATH, PLACES_PATH, MESSAGES_PATH)
    else:
        known = method == "POST" and ACTION_RE.fullmatch(path) is not None
    return known and grant.role(bearer) is not None
