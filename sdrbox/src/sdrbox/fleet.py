"""One page over several boxes: the main PC and its Raspberry Pi edge nodes.

The main box asks every machine in its stations file's `remotes:` that has a
fleet key for a small report (fleetnode.py) every few seconds, over the same
HTTPS dashboard address `sdrbox nodes` checks::

    remotes:
      attic:
        host: attic-pi.local
        dashboard_pin: 5f1c...                   # which machine it is (tlspin.py)
        key_file: /etc/sdrbox/fleet/attic.key    # what the attic lets us do
        radios: false                            # it does not lend its radios
        messages: true                           # keep a copy of its message log here

Two commands write that: `sudo sdrbox fleet share` on the other box prints a
pairing code (its addresses, the fingerprint of its certificate's key, its fleet
key), and `sudo sdrbox fleet join` on this one takes the code, checks the machine
against it before anything is sent, and adds the box.

Who trusts whom:

- This box knows the other by that fingerprint. Another machine at the same
  address gets no key.
- The other box lets this one read a report and, only if its owner said so,
  start and stop stations (`share --control`), have it record for a TDOA run
  (`share --record`, tdoa.py) or read its message log (`share --messages`,
  fleetlog.py). Never settings, other files or TX.
- A report is data from another machine: it is bounded and rebuilt field by
  field here (`tidy`), and the page shows it as text. The other box's own pages
  are never loaded into this one; "Open" is a plain link.

While somebody has a map open that shows the other boxes too (trafficmap.py),
each of them is also asked where the senders are that it heard in the last hour.
Those places are kept in memory only.

One thread per box, one question at a time, each with a time limit, so a box
that hangs costs nothing but its own row.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import hmac
import json
import math
import re
import secrets
import socket
import ssl
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml

from . import (
    __version__,
    access,
    faults,
    fleetcall,
    fleetlog,
    fleetnode,
    nearby,
    online,
    origin,
    remotes,
)
from .extensions import Extension
from .fleetnode import (
    BOX_PREFIX,
    MAX_ADVICE,
    MAX_DECODES,
    MAX_PROBLEMS,
    MAX_RADIOS,
    MAX_RUNS,
    MAX_STATIONS,
    REPORT_PATH,
    clip,
)
from .health import Result
from .paths import native, portable
from .positions import valid
from .remotes import Remote
from .tlspin import OTHER_KEY, PIN_RE, PinnedContext, pin_of_file

STORE = native("/etc/sdrbox/fleet")
MAX_BOXES = 32
INTERVAL = 10.0  # between two questions to a box that answers
RETRY = 30.0  # to one that has not answered for a while
TIMEOUT = 6.0
ACT_TIMEOUT = 25.0  # stopping one station and starting the next takes its time
SEARCH = 60.0  # between two looks on the network for boxes that are gone
LATE = 60.0  # no answer for this long: down, not late
CLOCK_LIMIT = 2.0  # seconds between two boxes' clocks worth a warning
MAX_HEARD = 60
MAP_WATCHED = 45.0  # a map asks every 10 s; without it for this long, nobody looks
CLOCK_SLACK = 5.0  # a place this far in the future is a clock a little off, not nonsense

STATION_STATES = {
    "running", "held", "starting", "restarting", "stopping", "stopped", "finished", "failed",
}  # fmt: skip

RUN_STATES = {"planned", "retrying", "running", "skipped"}


# -- a report from another box -------------------------------------------------------


def _number(value: Any, low: float = 0.0, high: float = 1e15) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if low <= value <= high else None  # False for NaN and infinity too


def _rows(value: Any, limit: int) -> list[dict]:
    return (
        [row for row in value[:limit] if isinstance(row, dict)] if isinstance(value, list) else []
    )


def _count(n: int, thing: str) -> str:
    return f"{n} {thing}" if n == 1 else f"{n} {thing}s"


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def tidy(raw: Any) -> dict:
    """A report as this box keeps it: known fields, right types, bounded lengths.
    Raises ValueError when it is not a report at all."""
    if not isinstance(raw, dict) or not isinstance(raw.get("format"), int):
        raise ValueError("not a fleet report")
    system, board, health = (
        _dict(raw.get("system")),
        _dict(raw.get("board")),
        _dict(raw.get("health")),
    )
    memory, disk = _dict(system.get("memory")), _dict(system.get("disk"))
    report = {
        "host": clip(raw.get("host"), 80),
        "version": clip(raw.get("version"), 40),
        "windows": raw.get("windows") is True,
        "time": _number(raw.get("time")),
        "started": _number(raw.get("started")),
        "control": raw.get("control") is True,
        "record": raw.get("record") is True,
        # None: its sdrbox does not know the question yet.
        "messages": raw["messages"] if isinstance(raw.get("messages"), bool) else None,
        "board": {"key": clip(board.get("key"), 20), "model": clip(board.get("model"), 80)},
        "system": {
            "temp_c": _number(system.get("temp_c"), -60, 200),
            "load": _number(system.get("load"), 0, 1e6),
            "cpus": _number(system.get("cpus"), 1, 1e4),
            "uptime_s": _number(system.get("uptime_s")),
            "memory": {k: _number(memory.get(k)) for k in ("total", "available")},
            "disk": {k: _number(disk.get(k)) for k in ("total", "free")},
        },
        "radios": [
            {
                "name": clip(r.get("name"), 80),
                "driver": clip(r.get("driver"), 40),
                "present": r.get("present") is True,
                "problem": clip(r.get("problem"), MAX_ADVICE),
                "silent": r.get("silent") is True,
                "trouble": clip(r.get("trouble"), MAX_ADVICE),
                "active": clip(r.get("active"), 80),
                "in_use": r.get("in_use") is True,
            }
            for r in _rows(raw.get("radios"), MAX_RADIOS)
        ],
        "unnamed": _number(raw.get("unnamed"), 0, 1000) or 0,
        "stations": [
            {
                "name": clip(s.get("name"), 80),
                "device": clip(s.get("device"), 80),
                "what": clip(s.get("what")),
                "state": clip(s.get("state"), 20),
                "autostart": s.get("autostart") is True,
                "restarts": _number(s.get("restarts"), 0, 1e9) or 0,
                "error": clip(s.get("error")),
                "hour": _number(s.get("hour"), 0, 1e9) or 0,
            }
            for s in _rows(raw.get("stations"), MAX_STATIONS)
        ],
        "health": {
            **{k: _number(health.get(k), 0, 1e6) or 0 for k in ("PASS", "WARN", "FAIL")},
            "problems": [
                {
                    "device": clip(p.get("device"), 80),
                    "check": clip(p.get("check"), 80),
                    "status": "FAIL" if p.get("status") == "FAIL" else "WARN",
                    "detail": clip(p.get("detail")),
                }
                for p in _rows(health.get("problems"), MAX_PROBLEMS)
            ],
        },
        "hour": _number(raw.get("hour"), 0, 1e9) or 0,
        # None: its sdrbox does not say it yet.
        "plan": [
            {
                "radio": clip(r.get("radio"), 80),
                "title": clip(r.get("title"), 80),
                "station": clip(r.get("station"), 80),
                "start": _number(r.get("start")),
                "end": _number(r.get("end")),
                "status": r["status"],
                "booked": r.get("booked") is True,
            }
            for r in _rows(raw["plan"], MAX_RUNS)
            if r.get("status") in RUN_STATES
            and None not in (_number(r.get("start")), _number(r.get("end")))
        ]
        if isinstance(raw.get("plan"), list)
        else None,
        "decodes": [
            {
                "station": clip(d.get("station"), 80),
                "received": _number(d.get("received")),
                "kind": clip(d.get("kind"), 20),
                "ident": clip(d.get("ident"), 80),
                "label": clip(d.get("label"), 80),
                "text": clip(d.get("text")),
            }
            for d in _rows(raw.get("decodes"), MAX_DECODES)
        ],
    }
    for s in report["stations"]:
        if s["state"] not in STATION_STATES:
            s["state"] = "unknown"
    return report


def tidy_places(raw: Any, now: float, offset: float) -> list[dict]:
    """Places from another box as rows for trafficmap.build_tracks: known fields,
    right types, bounded lengths and count. `offset`: its clock minus ours."""
    from .trafficmap import STORE_KINDS

    out = []
    for r in _rows(_dict(raw).get("places"), fleetnode.MAX_PLACES):
        lat, lon = _number(r.get("lat"), -90, 90), _number(r.get("lon"), -180, 180)
        when, ident = _number(r.get("time")), clip(r.get("ident"), 80)
        if when is None or r.get("kind") not in STORE_KINDS or not ident or not valid(lat, lon):
            continue
        when -= offset
        if not now - fleetnode.PLACE_AGE <= when <= now + CLOCK_SLACK:
            continue
        pos: dict[str, Any] = {"lat": lat, "lon": lon}
        for key, (low, high) in fleetnode.PLACE_NUMBERS.items():
            if (number := _number(r.get(key), low, high)) is not None:
                pos[key] = number
        for key, limit in fleetnode.PLACE_TEXTS.items():
            if isinstance(r.get(key), str) and (text := clip(r[key], limit)):
                pos["ident" if key == "owner" else key] = text
        pos.update({key: True for key in fleetnode.PLACE_FLAGS if r.get(key) is True})
        station = r.get("station")
        out.append(
            {
                "time": min(when, now),
                "station": clip(station, 80) if isinstance(station, str) else "",
                "kind": r["kind"],
                "ident": ident,
                "label": clip(r.get("label"), 120) or None,
                "data": {},
                "pos": pos,
            }
        )
    return out


VERSION_RE = re.compile(r"(\d{1,6}(?:\.\d{1,6}){1,3})(?:[-+~][A-Za-z0-9.+~-]*)?")


def other_version(there: str, here: str = __version__) -> str | None:
    """ "older" or "newer" when another box runs another release than this one."""

    def numbers(text: str) -> tuple[int, ...] | None:
        found = VERSION_RE.fullmatch(text)
        if not found:
            return None
        parts = [int(n) for n in found[1].split(".")]
        return tuple(parts + [0] * (4 - len(parts)))

    a, b = numbers(there), numbers(here)
    if a is None or b is None or a == b:
        return None
    return "older" if a < b else "newer"


# -- asking a box --------------------------------------------------------------------


class Asker:
    """HTTPS questions to one box: that machine only, with its key, in limited time."""

    def __init__(self, remote: Remote, key: str | None = None):
        self.remote = remote
        self.key = key  # else its key file is read for every question
        self._stamp: tuple | None = None
        self._context: ssl.SSLContext | None = None

    def _tls(self) -> ssl.SSLContext | None:
        if not self.remote.dashboard_tls:
            return None
        ca = self.remote.dashboard_ca
        info = Path(ca).stat() if ca else None
        stamp = (info.st_ino, info.st_mtime_ns, info.st_size) if info else ()
        if self._context is None or stamp != self._stamp:
            self._context, self._stamp = remotes.tls_context(self.remote), stamp
        return self._context

    def __call__(self, method: str, path: str, timeout: float) -> tuple[int, bytes]:
        """(HTTP status, body); status 0 and the reason when there is no answer.
        Raises OSError or ValueError when a file of ours cannot be read."""
        from . import tdoa

        key = self.key or read_key(self.remote.key_file or "")
        return tdoa.http(
            method,
            self.remote.dashboard_url + path,
            key,
            {} if method == "POST" else None,
            timeout,
            context=self._tls(),
        )


def read_key(path: str | Path) -> str:
    from .tdoa import _read_regular_file

    text = _read_regular_file(path, fleetnode.MAX_KEY_BYTES).decode("ascii").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", text):
        raise ValueError(f"{path} holds no fleet key")
    return text


def explain(status: int, body: bytes, remote: Remote) -> tuple[str, str]:
    """(state, message) of an answer that is not a report."""
    text = clip(body[:2000].decode("utf-8", "replace"))
    if status == 0:
        low = text.lower()
        if "certificate" in low and "verif" in low:
            if OTHER_KEY in text:
                why = "another machine than the paired one answers at this address, or it was set up again"
                return "certificate", f"{why} (then pair it again). Nothing was sent to it."
            return "certificate", f"{text}. Nothing was sent to it."
        return "down", text or "no answer"
    if status == 403 and fleetnode.RECORD_ONLY in text:
        return "records", "It records for TDOA runs and shows nothing else."
    if status in (401, 403):
        return "refused", "it does not accept our key: pair it again"
    if status == 404:
        return "old", "its sdrbox has no fleet report yet: update it"
    return "error", f"unexpected answer (HTTP {status})"


@dataclass
class Box:
    """What this box knows of another one."""

    remote: Remote
    state: str = "new"
    message: str = ""
    since: float = 0.0  # in this state since
    seen: float | None = None  # last report
    report: dict | None = None
    rtt_ms: int | None = None
    offset_s: float | None = None
    moved: str | None = None  # it answers at this address instead of the one in the file


class Watcher:
    """Asks one box again and again, in a thread of its own."""

    def __init__(
        self,
        remote: Remote,
        changed: Callable[[], None],
        ask=None,
        clock=time.time,
        watched: Callable[[], bool] = lambda: False,
        log: fleetlog.BoxLog | None = None,
    ):
        self.box = Box(remote, since=clock())
        self.log = log  # keeps its messages here when its `messages` says so
        self.watched = watched  # does somebody look at a map now?
        self.places: list[dict] = []  # replaced as a whole, never changed
        self.ask = ask or Asker(remote)
        self.changed = changed
        self.clock = clock
        self._lock = threading.Lock()  # the box's fields
        self._asking = threading.Lock()  # one question at a time
        self._stop = threading.Event()
        self._soon = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name=f"fleet-{self.box.remote.name}", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._soon.set()

    def look_soon(self) -> None:
        self._soon.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.look()
            except Exception as exc:  # whatever that box answered: its row says so
                self._failed("error", clip(f"cannot read its answer: {exc!r}"))
            pause = INTERVAL if self.view().state in ("up", "late", "new") else RETRY
            # Not all boxes in step: they would answer, and load a Pi, at once.
            self._soon.wait(pause * (0.9 + 0.2 * secrets.randbelow(100) / 100))
            self._soon.clear()

    def view(self) -> Box:
        with self._lock:
            return replace(self.box)

    def follow(self, remote: Remote) -> None:
        """Its line in the stations file changed, but not how to reach it."""
        with self._lock:
            self.box.remote = remote
        self._soon.set()

    def lost(self) -> str | None:
        """Its pin, when it is worth looking for on the network: it was down for a while."""
        box = self.view()
        gone = box.state == "down" and self.clock() - box.since > RETRY
        return box.remote.dashboard_pin if gone else None

    def found(self, there: nearby.Found) -> None:
        """Ask it at another address. The pin is checked there before anything is sent,
        so whoever pretends to be this box gets nothing."""
        box = self.view()
        if (there.host, there.port) == (box.moved or box.remote.host, box.remote.dashboard):
            return
        ask = Asker(replace(box.remote, host=there.host, dashboard=there.port))
        if ask("GET", REPORT_PATH, TIMEOUT)[0] != 200:
            return
        with self._asking:
            self.ask = ask
        with self._lock:
            self.box.moved = there.host
        self._soon.set()

    def look(self) -> None:
        self._ask_report()
        self._take_messages()

    def _ask_report(self) -> None:
        with self._asking:
            began, tick = self.clock(), time.monotonic()
            try:
                status, body = self.ask("GET", REPORT_PATH, TIMEOUT)
            except (OSError, ValueError) as exc:
                self._failed("setup", clip(f"cannot read a file of this pairing: {exc}"))
                return
            took = time.monotonic() - tick
            if status == 200:
                self._answered(body, began, took)
                self._ask_places()
            else:
                self._failed(*explain(status, body, self.box.remote))

    def _take_messages(self) -> None:
        """One page of its message log. What goes wrong here is said beside the box:
        its report was fine."""
        box, log = self.view(), self.log
        if log is None:
            return
        before = log.view
        if not box.remote.messages:
            log.off()
        elif box.state == "up" and box.report is not None:
            try:
                log.turn(self._question, box.report, box.offset_s)
            except (OSError, ValueError) as exc:  # its key file, as in _ask_report
                log.failed(f"cannot read a file of this pairing: {exc}")
            except Exception as exc:  # like _run: this box goes on asking
                log.failed(f"cannot keep its messages: {exc!r}")
        if log.view != before:
            self.changed()

    def _question(self, path: str) -> tuple[int, bytes]:
        with self._asking:  # not while the answer is stored: a click on Start may go first
            return self.ask("GET", path, TIMEOUT)

    def _ask_places(self) -> None:
        """What it heard, for the map. Whatever goes wrong here is no fault of the
        box: the report says how it is, and old places leave the map by themselves."""
        if not self.watched():
            self.places = []
            return
        if self.view().state != "up":
            return
        with contextlib.suppress(OSError, ValueError, RecursionError):
            status, body = self.ask("GET", fleetnode.PLACES_PATH, TIMEOUT)
            if status == 200:
                off = self.view().offset_s or 0.0
                off = off if abs(off) > CLOCK_LIMIT else 0.0
                self.places = tidy_places(json.loads(body), self.clock(), off)

    def _answered(self, body: bytes, began: float, took: float) -> None:
        try:
            report = tidy(json.loads(body))
        except (ValueError, RecursionError):
            self._failed("error", "its answer is not a fleet report")
            return
        now = self.clock()
        with self._lock:
            b = self.box
            if b.state != "up":
                b.state, b.since = "up", now
            b.message, b.seen, b.report = "", now, report
            b.rtt_ms = round(took * 1000)
            if report["time"] is None:
                b.offset_s = None
            else:
                off = round(report["time"] - (began + took / 2), 2)
                # When it looked at its clock is known to half the waiting time, so a slow
                # answer says nothing against what a fast one said before.
                if b.offset_s is None or abs(off - b.offset_s) > took / 2:
                    b.offset_s = off
        self.changed()

    def _failed(self, state: str, message: str) -> None:
        now = self.clock()
        with self._lock:
            b = self.box
            if state == "down" and b.seen is not None and now - b.seen < LATE:
                state = "late"
            if state != b.state:
                b.state, b.since = state, now
            b.message = message
        self.changed()

    def act(self, station: str, verb: str) -> tuple[int, str]:
        """Start or stop a station over there: (HTTP status, "" or what went wrong)."""
        # A report, the places and a page of messages may be ahead of it.
        if not self._asking.acquire(timeout=3 * TIMEOUT + 1):
            return 409, "still waiting for this box's last answer"
        try:
            path = f"{REPORT_PATH}/stations/{urllib.parse.quote(station, safe='')}/{verb}"
            asked = origin.current()
            if asked.radio:
                path += f"?radio={asked.radio}"
            began, tick = self.clock(), time.monotonic()
            try:
                status, body = self.ask("POST", path, ACT_TIMEOUT)
            except (OSError, ValueError) as exc:
                return 409, clip(f"cannot read a file of this pairing: {exc}")
            if status == 200:
                self._answered(body, began, time.monotonic() - tick)
                return 200, ""
            detail = ""
            with contextlib.suppress(ValueError, RecursionError):
                said = _dict(json.loads(body))
                detail = clip(said.get("detail"))
                if status == 409 and (kept := _dict(said.get("kept"))):
                    asked.kept = _question(kept)  # for the page here to ask (web.py)
            if status in (403, 404, 409) and detail:
                return status, detail
            return 502, explain(status, body, self.box.remote)[1]
        finally:
            self._asking.release()
            self._soon.set()


def for_viewers(page: dict) -> dict:
    """The page without pagers and calls, and without the last words of a decoder."""

    def quiet(report: dict | None) -> dict | None:
        if not report:
            return report
        return {**report, "stations": [{**s, "error": ""} for s in report.get("stations") or []]}

    return {
        **page,
        "boxes": [{**b, "report": quiet(b.get("report"))} for b in page["boxes"]],
        # decode_row() writes a call as "event=call  src=..."
        "heard": [
            d for d in page["heard"] if d["kind"] != "pager" and "event=call" not in d["text"]
        ],
    }


def _question(kept: dict) -> dict:
    """What another box says about a radio in use (manager.RadioKept), checked."""
    until = kept.get("until")
    return {
        "radio": clip(kept.get("radio"), 80),
        "until": clip(until, 40) if isinstance(until, str) else None,
        "after": kept.get("after") is True,
        "later": kept.get("later") is True,
    }


def read_remotes(path: str | Path) -> list[Remote]:
    """`remotes:` of the stations file as it is now."""
    data = yaml.safe_load(Path(path).read_text())
    return remotes.parse(_dict(data).get("remotes"))


class Fleet:
    """This box and every box it watches."""

    def __init__(
        self,
        found: list[Remote],
        reporter: fleetnode.Reporter,
        *,
        manager: Any = None,
        config_path: str | Path | None = None,
        instead: list[Remote] | None = None,
        make_asker: Callable[[Remote], Any] = Asker,
        clock: Callable[[], float] = time.time,
        stations: Any = None,
    ):
        self.reporter = reporter
        self.stations = stations  # editor.StationsFile, with --allow-edit only
        self.config_path = Path(config_path) if config_path else None
        self.instead = instead or []  # shown while the file has no boxes (the demo)
        self.make_asker = make_asker
        self.clock = clock
        self.revision = 0
        self._lock = threading.Lock()
        self._watchers: dict[str, Watcher] = {}
        self._remotes: list[Remote] = []
        self._running = False
        self._map_asked = -math.inf
        self._stop = threading.Event()
        self._stamp = self._file_stamp()
        self.post: fleetcall.Post | None = None  # the boxes that call this one
        self.use(found)

    # -- which boxes ---------------------------------------------------------------
    def use(self, found: list[Remote]) -> None:
        """Watch exactly these boxes from now on; unchanged ones go on as they are."""
        keyed = {r.name: r for r in found if r.key_file}
        with self._lock:
            wanted = dict(list(keyed.items())[:MAX_BOXES])
            for name, w in self._watchers.items():
                r, was = wanted.get(name), w.box.remote
                if r != was and r == replace(was, messages=not was.messages):
                    w.follow(r)
            gone = [n for n, w in self._watchers.items() if wanted.get(n) != w.box.remote]
            stopped = [self._watchers.pop(n) for n in gone]
            fresh = [
                Watcher(
                    r,
                    self._changed,
                    self.make_asker(r),
                    self.clock,
                    self.map_open,
                    fleetlog.BoxLog(n, self.store, self.clock),
                )
                for n, r in wanted.items()
                if n not in self._watchers
            ]
            self._watchers.update({w.box.remote.name: w for w in fresh})
            self._remotes = list(found)
            running = self._running
        for w in stopped:
            w.stop()
        if running:
            for w in fresh:
                w.start()
        self._changed()

    def store(self) -> Any:
        """This box's message store, or None (--no-store)."""
        return getattr(getattr(self.reporter, "manager", None), "message_store", None)

    def _changed(self) -> None:
        with self._lock:
            self.revision += 1

    def _file_stamp(self) -> tuple | None:
        try:
            info = self.config_path.stat() if self.config_path else None
        except OSError:
            return None
        return (info.st_ino, info.st_mtime_ns, info.st_size) if info else None

    def reread(self) -> None:
        """Pick up `sdrbox fleet join` and `leave` without a restart."""
        stamp = self._file_stamp()
        if stamp is None or stamp == self._stamp:
            return
        try:
            found = read_remotes(self.config_path) or self.instead
        except (OSError, ValueError, yaml.YAMLError):
            return  # half written, or a mistake `sdrbox check` explains: look again later
        self._stamp = stamp
        if found != self._remotes:
            self.use(found)

    def start(self) -> None:
        with self._lock:
            self._running = True
            watchers = list(self._watchers.values())
        for w in watchers:
            w.start()
        if self.config_path:
            threading.Thread(target=self._follow_file, name="fleet-file", daemon=True).start()

    def _follow_file(self) -> None:
        search = time.monotonic() + SEARCH
        while not self._stop.wait(2.0):
            with faults.guard(self.manager, "fleet file", "changes of the boxes are not seen"):
                self.reread()
            if time.monotonic() >= search:
                with faults.guard(self.manager, "fleet search", "moved boxes are not found again"):
                    self.search()
                search = time.monotonic() + SEARCH

    def search(self) -> None:
        """Look on this network for paired boxes that are gone from their address."""
        with self._lock:
            watchers = list(self._watchers.values())
        lost = {pin: w for w in watchers if (pin := w.lost())}
        if not lost:
            return
        with contextlib.suppress(OSError, ValueError):
            for there in nearby.look():
                if there.pin in lost:
                    lost[there.pin].found(there)

    def around(self) -> list[dict]:
        """The boxes that say they are on this network, for the page."""
        paired = {b.remote.dashboard_pin: b.remote.name for b in self.boxes() if b.remote.key_file}
        return [{**b._asdict(), "paired": paired.get(b.pin) if b.pin else None}
                for b in nearby.look()]  # fmt: skip

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            watchers = list(self._watchers.values())
        for w in watchers:
            w.stop()

    # -- what is known ---------------------------------------------------------------
    def boxes(self) -> list[Box]:
        with self._lock:
            found, watchers = list(self._remotes), dict(self._watchers)
        out = []
        for r in found:
            if r.name in watchers:
                out.append(watchers[r.name].view())
            elif r.key_file:
                out.append(Box(r, "limit", f"only {MAX_BOXES} boxes are watched"))
            else:
                out.append(Box(r, "unpaired", "in remotes: but not paired yet"))
        if self.post:
            out += [b for b in self.post.boxes() if b.remote.name not in watchers]
        return out

    def _calls(self, name: str) -> bool:
        return self.post is not None and name in self.post.keys and name not in self._watchers

    def others(self) -> bool:
        """Is there another box that may have something for the map?"""
        with self._lock:
            return bool(self._watchers)

    def map_open(self) -> bool:
        return self.clock() - self._map_asked < MAP_WATCHED

    def places(self) -> list[dict]:
        """What the other boxes heard in the last hour, for this box's map. Asking
        for it is what keeps them being asked."""
        fresh = not self.map_open()
        now = self._map_asked = self.clock()
        with self._lock:
            watchers = list(self._watchers.values())
        out = []
        for w in watchers:
            if fresh:
                w.look_soon()
            box = w.view()
            if box.state not in ("up", "late"):
                continue
            for row in w.places:
                if row["time"] >= now - fleetnode.PLACE_AGE:
                    name = box.remote.name
                    station = f"{name}: {row['station']}" if row["station"] else name
                    out.append({**row, "box": name, "station": station})
        return out

    def why_fixed(self) -> str | None:
        """Why the page cannot change which messages are kept, or None when it can."""
        if self.stations is None:
            return "changes from the dashboard are off (serve --allow-edit)"
        return self.stations.writable()

    def keep_messages(self, name: str, keep: bool) -> tuple[int, str]:
        """Keep another box's messages from now on, or stop: (HTTP status, problem)."""
        with self._lock:
            watcher = self._watchers.get(name)
        if watcher is None:
            return 404, f"no paired box named {clip(name, 80)}"
        if watcher.view().remote in self.instead:  # the demo's boxes are in no file
            self.instead = [replace(r, messages=keep if r.name == name else r.messages)
                            for r in self.instead]  # fmt: skip
            self.use(self.instead)
            return 200, ""
        if reason := self.why_fixed():
            return 409, reason
        try:
            self.stations.set_remote_messages(name, keep)
        except (OSError, ValueError, yaml.YAMLError) as exc:  # EditError too
            return 409, clip(exc)
        self.reread()
        return 200, ""

    def _log_of(self, box: Box, kept: dict[str, dict]) -> dict:
        with self._lock:
            watcher = self._watchers.get(box.remote.name)
        view = watcher.log.view if watcher and watcher.log else fleetlog.View()
        here = kept.get(box.remote.name, {})
        return {
            "keep": box.remote.messages,
            "state": view.state,
            "message": view.message,
            "behind": view.behind,
            "left_out": view.left_out,
            "count": here.get("count", 0),
            "last": here.get("last"),
        }

    def page(self) -> dict:
        """Everything the Fleet page shows."""
        with self._lock:
            made_up = bool(self.instead) and self._remotes == self.instead
        now, store = self.clock(), self.store()
        kept = store.boxes() if store is not None else {}
        here = {**self.reporter.report(), "control": True}
        # Known once somebody lets this box ask for it (online.py).
        latest = (online.release() or {}).get("version")

        def out(version: str) -> str | None:
            """The newest release, when a box with `version` has an older one."""
            return latest if latest and other_version(version, latest) == "older" else None

        callers = set(self.post.keys) - set(self._watchers) if self.post else set()
        rows = [
            {
                "name": here["host"],
                "here": True,
                "state": "up",
                "message": "",
                "since": here["started"],
                "seen": now,
                "version": None,
                "newest": out(__version__),
                "report": here,
            }
        ]
        for b in self.boxes():
            rows.append(
                {
                    "name": b.remote.name,
                    "here": False,
                    "state": b.state,
                    "message": b.message,
                    "since": b.since or None,
                    "seen": b.seen,
                    "url": b.remote.host
                    if b.remote.name in callers
                    else replace(b.remote, host=b.moved or b.remote.host).dashboard_url,
                    "moved": b.moved,
                    "calls": b.remote.name in callers,
                    "encrypted": b.remote.dashboard_tls,
                    "lends": b.remote.radios,
                    "rtt_ms": b.rtt_ms,
                    "offset_s": b.offset_s,
                    "version": other_version(b.report["version"]) if b.report else None,
                    "newest": out(b.report["version"]) if b.report else None,
                    "messages": self._log_of(b, kept),
                    "report": b.report,
                }
            )
        heard = []
        for row in rows:
            # A box whose clock is off would sort its decodes in the wrong place.
            off = row.get("offset_s") or 0.0
            off = off if abs(off) > CLOCK_LIMIT else 0.0
            for d in (row["report"] or {}).get("decodes", []):
                if d["received"] is not None:
                    heard.append({**d, "box": row["name"], "received": d["received"] - off})
        heard.sort(key=lambda d: -d["received"])
        for row in rows:
            row["report"] = {
                k: v for k, v in (row["report"] or {}).items() if k != "decodes"
            } or None
        return {
            "now": now,
            "clock_limit": CLOCK_LIMIT,
            "fixed": None if made_up else self.why_fixed(),
            "boxes": rows,
            "heard": heard[:MAX_HEARD],
        }

    def summary(self) -> dict:
        found = self.boxes()
        return {
            "boxes": len(found),
            "up": sum(b.state == "up" for b in found),
            "revision": self.revision,
        }

    def health(self) -> list[Result]:
        """One line per box for this box's health check, so its alerts cover them."""
        out = []
        for b in self.boxes():
            if b.state in ("new", "unpaired", "records"):
                continue
            name = f"{BOX_PREFIX}{b.remote.name}"
            if b.state == "late":
                out.append(Result(name, "fleet", "WARN", f"missed an answer: {b.message}"))
                continue
            if b.state != "up" or b.report is None:
                seen = (
                    time.strftime("last answer %Y-%m-%d %H:%M", time.localtime(b.seen))
                    if b.seen
                    else "never answered"
                )
                out.append(Result(name, "fleet", "FAIL", f"{b.message} ({seen})"))
                continue
            health = b.report["health"]
            problems = health["problems"]
            if problems:
                first = problems[0]
                more = health["WARN"] + health["FAIL"] - 1
                text = f"{first['device']} {first['check']}: {first['detail']}"
                text += f" (and {more} more)" if more > 0 else ""
                level = "FAIL" if health["FAIL"] else "WARN"
                out.append(Result(name, "fleet", level, text))
            else:
                busy = sum(s["state"] in ("running", "held") for s in b.report["stations"])
                detail = (
                    f"{_count(len(b.report['radios']), 'radio')}, {_count(busy, 'station')} running"
                )
                out.append(Result(name, "fleet", "PASS", detail))
            if b.offset_s is not None and abs(b.offset_s) > CLOCK_LIMIT:
                side = "ahead of" if b.offset_s > 0 else "behind"
                text = f"its clock is {abs(b.offset_s):.1f} s {side} this box's"
                out.append(Result(name, "clock", "WARN", text))
            with self._lock:
                watcher = self._watchers.get(b.remote.name)
            if b.remote.messages and watcher and watcher.log and watcher.log.view.problem:
                out.append(Result(name, "messages", "WARN", watcher.log.view.problem))
        return out

    def metrics(self, add: Callable[..., None]) -> None:
        for b in self.boxes():
            if b.state in ("unpaired", "records"):
                continue
            name = b.remote.name
            up = 1 if b.state == "up" else 0
            add("sdrbox_fleet_box_up", "gauge", "1 while the box answers", up, box=name)
            if b.report and up:
                running = sum(s["state"] in ("running", "held") for s in b.report["stations"])
                add(
                    "sdrbox_fleet_stations_running",
                    "gauge",
                    "stations running there",
                    running,
                    box=name,
                )
                for level in ("WARN", "FAIL"):
                    add(
                        "sdrbox_fleet_health_problems",
                        "gauge",
                        "health checks of the box that do not pass",
                        b.report["health"][level],
                        box=name,
                        level=level,
                    )

    def act(self, name: str, station: str, verb: str) -> tuple[int, str]:
        with self._lock:
            watcher = self._watchers.get(name)
        if watcher is None and self._calls(name):
            return (
                409,
                f"{clip(name, 80)} calls this box, so nothing can be started there from here",
            )
        if watcher is None:
            return 404, f"no paired box named {clip(name, 80)}"
        return watcher.act(station, verb)


# -- pairing ---------------------------------------------------------------------------

CODE_PREFIX = "sdrbox-fleet:"
MAX_CODE = 4096


class PairingError(ValueError):
    pass


@dataclass(frozen=True)
class Pairing:
    host: str
    addresses: tuple[str, ...]
    port: int
    pin: str  # of its certificate's key (tlspin.py)
    key: str

    def code(self, prefix: str = CODE_PREFIX) -> str:
        data = {
            "n": self.host,
            "a": list(self.addresses),
            "p": self.port,
            "f": self.pin,
            "k": self.key,
        }
        raw = json.dumps(data, separators=(",", ":")).encode()
        # A short check so a code cut off while copying says so.
        raw += hashlib.sha256(raw).digest()[:4]
        return prefix + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _address(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 253
        and re.fullmatch(r"[A-Za-z0-9.:_-]+", value) is not None
        and not value.startswith("-")
    )


def read_code(text: str, prefix: str = CODE_PREFIX) -> Pairing:
    text = "".join(text.split())
    if len(text) > MAX_CODE or not text.startswith(prefix):
        raise PairingError(f"a code for this starts with {prefix}")
    body = text[len(prefix) :]
    try:
        raw = base64.b64decode(body + "=" * (-len(body) % 4), altchars=b"-_", validate=True)
        data, check = raw[:-4], raw[-4:]
        if not hmac.compare_digest(hashlib.sha256(data).digest()[:4], check):
            raise PairingError("the pairing code is incomplete: copy all of it")
        d = json.loads(data)
        found = Pairing(d["n"], tuple(d["a"]), d["p"], d["f"], d["k"])
    except PairingError:
        raise
    except (binascii.Error, ValueError, KeyError, TypeError, RecursionError):
        raise PairingError("the pairing code is incomplete: copy all of it") from None
    if (
        not _address(found.host)
        or not 1 <= len(found.addresses) <= 16
        or not all(_address(a) for a in found.addresses)
        or type(found.port) is not int
        or not 0 < found.port < 65536
        or not PIN_RE.fullmatch(str(found.pin))
        or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", str(found.key))
    ):
        raise PairingError("this pairing code holds something unexpected")
    return found


def answers(host: str, port: int, pin: str, timeout: float = 5.0) -> str | None:
    """None when the machine with this pin answers there, else why not. Nothing
    but the TLS handshake is sent."""
    try:
        with (
            socket.create_connection((host, port), timeout=timeout) as raw,
            PinnedContext(pin).wrap_socket(raw, server_hostname=host),
        ):
            return None
    except (OSError, ValueError) as exc:
        return "another machine" if OTHER_KEY in str(exc) else clip(exc, 120)


def share_addresses(first: str | None = None) -> list[str]:
    """How another machine may reach this one, best first: names outlive the
    addresses a router hands out."""
    import ipaddress

    from .certificates import certificate_names

    _, dns, ips = certificate_names()
    names = [n for n in dns if n != "localhost"]
    names.sort(key=lambda n: not n.endswith(".local"))
    found = [ipaddress.ip_address(i) for i in ips]
    addresses = [str(i) for i in found if not (i.is_loopback or i.is_link_local)]
    return list(dict.fromkeys([*([first] if first else []), *names, *addresses]))[:16]


def cmd_share(args, out) -> int:
    from . import cli

    path = Path(args.key_file)
    if args.off:
        try:
            path.unlink()
        except FileNotFoundError:
            out.write("This box was not shared.\n")
            return 0
        except OSError as exc:
            out.write(f"error: cannot remove {path}: {exc}\n")
            return 2
        out.write("Not shared any more: every box that watched this one is shut out now.\n")
        return 0
    if args.record and args.record_only:
        out.write("error: --record adds to looking, --record-only stands alone: give one\n")
        return 2
    if args.messages and args.record_only:
        out.write("error: --messages adds to looking, --record-only stands alone: give one\n")
        return 2
    now = fleetnode.Grant(path).current()
    if args.record_only:
        role = "record"
    elif args.control or args.view or args.record or args.messages:  # exactly what was asked for
        role = "control" if args.control else "view"
        role += ("+record" if args.record else "") + ("+messages" if args.messages else "")
    else:
        role = now[0] if now else "view"
    key = now[1] if now and not args.new else secrets.token_urlsafe(32)
    try:
        pin = pin_of_file(args.cert_file)
    except (OSError, ValueError) as exc:
        out.write(f"error: cannot read this box's certificate {args.cert_file}: {exc}\n")
        out.write("The fleet needs the HTTPS dashboard of the sdrbox service (docs/fleet.md).\n")
        return 2
    if args.host and not _address(args.host):
        out.write(f"error: {args.host!r} is not a host name or address\n")
        return 2
    if now != (role, key):
        code = cli.write_secret(path, f"{role}:{key}", out)
        if code:
            return code
    pairing = Pairing(
        fleetnode.clip(socket.gethostname(), 80) or "sdrbox",
        tuple(share_addresses(args.host)),
        args.port,
        pin,
        key,
    )
    out.write(
        f"Whoever holds this code may {may(role)}.\n"
        "It never opens settings, other files or transmitting. Keep it like a password.\n\n"
        f"{pairing.code()}\n\n"
        "On the main box run `sudo sdrbox fleet join` and paste it there.\n"
    )
    if now and args.new:
        out.write(
            "\nBoxes that were paired before are shut out now: run `sudo sdrbox fleet join` on\n"
            "each of them with this code. To change only what they may do, leave --new out:\n"
            "then the code stays, and nobody has to pair again.\n"
        )
    if "record" in fleetnode.ROLES[role] and not _records(args.config):
        out.write(
            "Its stations file has no tdoa_node: section yet, so it cannot record "
            "(docs/wireguard.md).\n"
        )
    return 0


def may(role: str) -> str:
    """What the holder of a key with this role may do, in words."""
    allowed = fleetnode.ROLES[role]
    if "look" not in allowed:
        return "have this box record for TDOA, and nothing else"
    more = {
        "control": "start and stop this box's stations",
        "record": "have this box record for TDOA",
        "messages": "read this box's message log",
    }
    said = [text for right, text in more.items() if right in allowed]
    if not said:
        return (
            "look (--control allows starting and stopping stations, --record recording "
            "for TDOA, --messages reading this box's message log)"
        )
    return ", ".join(["look", *said[:-1], f"and {said[-1]}"])


def _records(config: str | Path) -> bool:
    """Has this box a radio for TDOA recordings? Yes too when nobody can tell."""
    try:
        return "tdoa_node" in _dict(yaml.safe_load(Path(config).read_text()))
    except (OSError, ValueError, yaml.YAMLError):
        return True


def _join_name(pairing: Pairing, wanted: str | None) -> str:
    from .editor import NAME_RE

    name = wanted or pairing.host.split(".")[0]
    if not NAME_RE.fullmatch(name):
        raise PairingError(f"{name!r} cannot be a box's name here: give one with --name")
    return name


def _find(pairing: Pairing, addresses: list[str]) -> str:
    """The first address where the paired machine answers."""
    tried = []
    for address in dict.fromkeys(addresses):
        why = answers(address, pairing.port, pairing.pin)
        if why is None:
            return address
        tried.append(f"{address}: {why}")
    raise PairingError(
        "cannot reach that box:\n  "
        + "\n  ".join(tried)
        + "\nGive its address with --host (a WireGuard address works too: docs/wireguard.md)."
    )


def _joined(known: dict, name: str, pairing: Pairing, args) -> dict:
    """The entry for `remotes:` after the box has answered with this pairing."""
    old = known.get(name)
    entry = {"host": old} if isinstance(old, str) else dict(old or {})
    for other, found in known.items():
        if other != name and _dict(found).get("dashboard_pin") == pairing.pin:
            raise PairingError(f"this box is paired already, as {other}")
    if entry.get("key_file") and not args.replace and entry.get("dashboard_pin") != pairing.pin:
        raise PairingError(
            f"another box is paired already as {name}.\n"
            "Give this one its own name with --name, or --replace the other."
        )
    if fleetnode.Grant(fleetnode.DEFAULT_KEY_FILE).role(pairing.key):
        raise PairingError("this code is from this very box: run join on the main one")
    before = [str(entry["host"])] if entry.get("host") else []
    entry["host"] = _find(pairing, [args.host] if args.host else [*before, *pairing.addresses])
    for key in ("dashboard", "dashboard_tls", "dashboard_ca"):
        entry.pop(key, None)
    if pairing.port != remotes.DASHBOARD_PORT:
        entry["dashboard"] = pairing.port
    entry["dashboard_pin"] = pairing.pin
    entry["key_file"] = portable(Path(args.store) / f"{name}.key")
    if args.radios:
        entry.pop("radios", None)
    elif old is None:
        entry["radios"] = False  # watched, not lending its radios (SoapyRemote)
    return entry


def cmd_join(args, out) -> int:
    from . import cli
    from .editor import StationsFile

    text = args.code
    if not text:
        out.write("Paste the pairing code from `sudo sdrbox fleet share` on the other box:\n")
        if hasattr(out, "flush"):
            out.flush()
        text = sys.stdin.readline(2 * MAX_CODE)
    try:
        pairing = read_code(text)
        name = _join_name(pairing, args.name)
        backups = Path(args.backup_dir)
        stations = StationsFile(
            Path(args.config), backups if backups.is_dir() else Path(args.config).parent
        )
        if reason := stations.writable():
            raise PairingError(reason)
        known = _dict(stations.raw().get("remotes"))
        entry = _joined(known, name, pairing, args)
        # The real question, before anything is kept.
        remote = remotes.parse({name: entry})[0]
        status, body = Asker(remote, pairing.key)("GET", REPORT_PATH, TIMEOUT)
        state, why = ("up", "") if status == 200 else explain(status, body, remote)
        if state not in ("up", "records"):
            raise PairingError(f"{remote.host} answers, but {why}")
        report = tidy(json.loads(body)) if state == "up" else None
        code = cli.write_secret(remote.key_file, pairing.key, out)
        if code:
            return code
        try:
            stations.set_remote(name, entry)
        except (OSError, ValueError):
            if name not in known:
                Path(remote.key_file).unlink(missing_ok=True)
            raise
    except (OSError, ValueError, RecursionError) as exc:  # PairingError, EditError too
        out.write(f"error: {exc}\n")
        return 2
    if report is None:
        out.write(
            f"Paired {name} at {remote.host} for TDOA recordings. "
            "It shows no radios or stations on the Fleet page.\n"
        )
    else:
        may = "look, start and stop stations" if report["control"] else "look only"
        out.write(
            f"Paired {name} at {remote.host}: sdrbox {report['version']}, "
            f"{_count(len(report['radios']), 'radio')}, "
            f"{_count(len(report['stations']), 'station')} ({may}).\n"
            "It shows on the dashboard's Fleet page in a few seconds.\n"
        )
    if report is None or report["record"]:
        out.write(
            f'To locate transmitters with it, put box = "{name}" and its position in the '
            "TDOA nodes file (docs/wireguard.md).\n"
        )
    if report is not None and report["messages"]:
        out.write(
            "To keep a copy of its message log here: messages: true in its line of the "
            "stations file, or the button on the Fleet page.\n"
        )
    if args.radios:
        out.write(
            "To use its radios here too: allow this box there (docs/raspberry-pi.md), "
            "then sudo systemctl restart sdrbox.\n"
        )
    return 0


def cmd_leave(args, out) -> int:
    from .editor import EditError, StationsFile

    backups = Path(args.backup_dir)
    stations = StationsFile(
        Path(args.config), backups if backups.is_dir() else Path(args.config).parent
    )
    try:
        known = _dict(stations.raw().get("remotes")).get(args.name)
        entry = dict(known) if isinstance(known, dict) else {}
        if known is not None and not entry.get("key_file"):
            out.write(f"error: {args.name} is not paired; edit remotes: in {args.config}\n")
            return 2
        key_file = native(str(entry.pop("key_file", "")))
        entry.pop("messages", None)  # what is kept here goes when it is too old
        # A node that lends its radios stays in the file for that.
        keep = entry if known is not None and entry.get("radios", True) else None
        stations.set_remote(args.name, keep)
    except EditError as exc:
        out.write(f"error: {exc}\n")
        return 2
    if key_file.parent == Path(args.store):  # one that join wrote
        with contextlib.suppress(OSError):
            key_file.unlink()
    out.write(
        f"{args.name} left the fleet. Its key still works for whoever has it: "
        "run `sudo sdrbox fleet share --new` or `--off` there to end that.\n"
    )
    return 0


def cmd_status(args, out) -> int:
    from . import config as cfg

    try:
        found = remotes.of(cfg.load(args.config))
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    paired = [r for r in found if r.key_file]
    if not paired:
        out.write(
            "No paired boxes. On another box: sudo sdrbox fleet share\nHere: sudo sdrbox fleet join\n"
        )
        return 0
    watchers = [Watcher(r, lambda: None) for r in paired[:MAX_BOXES]]
    threads = [threading.Thread(target=w.look, daemon=True) for w in watchers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(2 * TIMEOUT)
    bad = 0
    latest = (online.release() or {}).get("version")
    for w in watchers:
        b = w.view()
        if b.state != "up" or b.report is None:
            bad += b.state != "records"
            out.write(f"{b.remote.name:<14} {b.state.upper():<12} {b.message or 'no answer'}\n")
            continue
        r = b.report
        health = r["health"]
        running = sum(s["state"] in ("running", "held") for s in r["stations"])
        bad += health["FAIL"] > 0
        other = other_version(r["version"])
        note = f" ({other} than this box's {__version__})" if other else ""
        if latest and other_version(r["version"], latest) == "older":
            note += f" ({latest} is out)"
        out.write(
            f"{b.remote.name:<14} {'up':<12} sdrbox {r['version']}{note}, {running} of "
            f"{len(r['stations'])} stations running, {r['hour']} decodes in the last hour, "
            f"{health['FAIL']} failed checks, {health['WARN']} warnings\n"
        )
        for p in health["problems"]:
            out.write(f"  {p['status']} {p['device']} {p['check']}: {p['detail']}\n")
    return 1 if bad else 0


def cmd_announce(args, out) -> int:
    try:
        nearby.announce(args.choice == "on")
    except OSError as exc:
        out.write(f"error: {exc} (sudo?)\n")
        return 2
    if args.choice == "on":
        out.write(
            "This box answers now when another one on the same network looks for boxes. It says\n"
            "its name, port, version and fingerprint. Pairing still needs the code of\n"
            "`sudo sdrbox fleet share`.\n"
        )
    else:
        out.write("This box says nothing any more when somebody looks for boxes.\n")
    return 0


def cmd_nearby(args, out) -> int:
    try:
        found = nearby.look(3.0)
    except OSError as exc:
        out.write(f"error: cannot ask this network: {exc}\n")
        return 2
    for b in found:
        out.write(f"{b.name:<20} {b.host}:{b.port}  sdrbox {b.version or '?'}  {b.pin[:16]}\n")
    if not found:
        out.write("No box answers. On the other one: sudo sdrbox fleet announce on\n")
    return 0


def add_commands(sub) -> None:
    from .cli import DEFAULT_TLS_CERT_FILE

    fleet = sub.add_parser("fleet", help="show several boxes on one dashboard page")
    parts = fleet.add_subparsers(dest="fleet_command", required=True)
    p = parts.add_parser("status", help="ask every paired box how it is")
    p.set_defaults(func=cmd_status)

    p = parts.add_parser("share", help="on the other box: print the code that pairs it")
    may = p.add_mutually_exclusive_group()
    may.add_argument("--control", action="store_true", help="also allow start and stop of stations")
    may.add_argument("--view", action="store_true", help="allow looking only (the default)")
    may.add_argument(
        "--record-only", action="store_true", help="allow TDOA recordings and nothing else"
    )
    p.add_argument(
        "--record", action="store_true", help="also allow TDOA recordings (docs/wireguard.md)"
    )
    p.add_argument(
        "--messages",
        action="store_true",
        help="also hand out this box's message log (docs/fleet.md)",
    )
    p.add_argument(
        "--new",
        action="store_true",
        help="a new code: boxes paired before are shut out until they join with it",
    )
    p.add_argument("--off", action="store_true", help="stop sharing this box")
    p.add_argument("--host", help="address the main box should try first, e.g. a WireGuard one")
    p.add_argument("--port", type=int, default=remotes.DASHBOARD_PORT, help="dashboard port")
    p.add_argument("--key-file", default=str(fleetnode.DEFAULT_KEY_FILE), help="where the key is")
    p.add_argument("--cert-file", default=str(DEFAULT_TLS_CERT_FILE), help="this box's certificate")
    p.set_defaults(func=cmd_share)

    backups = str(native("/var/lib/sdrbox/backups"))
    p = parts.add_parser("join", help="on the main box: add the box a pairing code is from")
    p.add_argument("code", nargs="?", help="the pairing code (asked for when left out)")
    p.add_argument("--name", help="its name here (default: its host name)")
    p.add_argument("--host", help="its address, when none in the code can be reached")
    p.add_argument("--radios", action="store_true", help="it also lends its radios (SoapyRemote)")
    p.add_argument("--replace", action="store_true", help="replace the box paired under that name")
    p.add_argument("--store", default=str(STORE), help="folder for its key")
    p.add_argument("--backup-dir", default=backups, help="where the old stations file is kept")
    p.set_defaults(func=cmd_join)

    p = parts.add_parser("invite", help="on the main box: let a box without an address call it")
    p.add_argument("name", nargs="?", help="its name here; without one: who is invited")
    p.add_argument("--host", help="address of this box as the other one sees it")
    p.add_argument("--port", type=int, help=f"port for reports (default: {fleetcall.PORT})")
    p.add_argument("--off", action="store_true", help="shut this box out again")
    p.add_argument("--file", default=str(fleetcall.INVITED), help="where the invitations are")
    p.add_argument("--cert-file", default=str(DEFAULT_TLS_CERT_FILE), help="this box's certificate")
    p.set_defaults(func=fleetcall.cmd_invite)
    p = parts.add_parser("call", help="on a box without an address: report to the main box")
    p.add_argument("code", nargs="?", help="the code of `fleet invite` (asked for when left out)")
    p.add_argument("--off", action="store_true", help="call nobody any more")
    p.add_argument("--file", default=str(fleetcall.CALL), help="where the code is kept")
    p.set_defaults(func=fleetcall.cmd_call)

    p = parts.add_parser("nearby", help="look for other boxes on this network")
    p.set_defaults(func=cmd_nearby)
    p = parts.add_parser("announce", help="may other boxes on this network find this one?")
    p.add_argument("choice", choices=["on", "off"], help="off is the default")
    p.set_defaults(func=cmd_announce)

    p = parts.add_parser("leave", help="on the main box: stop watching a box")
    p.add_argument("name", help="its name on the Fleet page")
    p.add_argument("--store", default=str(STORE), help="folder of its key")
    p.add_argument("--backup-dir", default=backups, help="where the old stations file is kept")
    p.set_defaults(func=cmd_leave)


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--fleet-key",
        default=str(fleetnode.DEFAULT_KEY_FILE),
        help="this box's fleet key, made by `sdrbox fleet share`",
    )


class FleetExtension(Extension):
    name = "fleet"
    script = "fleet.js"
    page = "fleet"

    def __init__(self, fleet: Fleet, grant: fleetnode.Grant, helpers: Iterable[Any] = ()):
        self.helpers = list(helpers)  # nearby.Announcer and fleetcall's two, start() and stop()
        self.fleet = fleet
        self.grant = grant

    def attach(self, manager: Any) -> None:
        manager.fleet = self.fleet
        self.fleet.manager = manager
        self.fleet.reporter.attach(manager)
        manager.health_checks.append(self.fleet.health)

    def start(self) -> None:
        self.fleet.start()
        for h in self.helpers:
            h.start()

    def stop(self) -> None:
        self.fleet.stop()
        for h in self.helpers:
            h.stop()

    def status(self) -> dict:
        return self.fleet.summary()

    def grants(self, method: str, path: str, bearer: str) -> bool:
        return fleetnode.granted(self.grant, method, path, bearer)

    def routes(self, app: Any) -> None:
        from fastapi import HTTPException

        fleetnode.add_routes(app, self.fleet.reporter, self.grant)

        @app.get("/api/fleet")
        def fleet():
            page = self.fleet.page()
            return page if access.sees_private() else for_viewers(page)

        @app.get("/api/fleet/nearby")
        def around():
            try:
                found = self.fleet.around()
            except OSError as exc:
                raise HTTPException(502, f"cannot ask this network: {exc.strerror}") from None
            return {"boxes": found, "announced": nearby.announced()}

        @app.post("/api/fleet/boxes/{name:path}/stations/{station:path}/{verb}")
        def act(name: str, station: str, verb: str):
            if verb not in ("start", "stop"):
                raise HTTPException(404, "start or stop")
            if "/" in station:  # not among the addresses a key opens (fleetnode.ACTION_RE)
                raise HTTPException(
                    409, f"{station!r} has a slash in its name: use that box's own dashboard"
                )
            status, problem = self.fleet.act(name, station, verb)
            if status != 200:
                raise HTTPException(status, problem)
            return {"ok": True}

        @app.post("/api/fleet/boxes/{name:path}/messages/{choice}")
        def messages(name: str, choice: str):
            if choice not in ("keep", "stop"):
                raise HTTPException(404, "keep or stop")
            status, problem = self.fleet.keep_messages(name, choice == "keep")
            if status != 200:
                raise HTTPException(status, problem)
            return {"ok": True}


def _announcer(args) -> nearby.Announcer | None:
    """None for a simulation, and for a dashboard that no other computer can open."""
    from .cli import loopback_bind

    port, host = getattr(args, "port", None), getattr(args, "host", None)
    if not port or getattr(args, "simulate", None) is not None or loopback_bind(host or ""):
        return None
    cert = getattr(args, "ssl_certfile", None)

    def pin() -> str:
        return pin_of_file(cert) if cert else ""

    return nearby.Announcer(fleetnode.clip(socket.gethostname(), 40) or "sdrbox", port, pin)


def make_extension(args, config, manager):
    instead: list[Remote] = []
    make_asker: Callable[[Remote], Any] = Asker
    if getattr(args, "simulate", None) == "demo":
        from . import fleetdemo

        instead, make_asker = fleetdemo.REMOTES, fleetdemo.asker
    stations = None
    if getattr(args, "allow_edit", False) and getattr(args, "config", None):
        from .editor import StationsFile

        backups = getattr(args, "backup_dir", None)
        stations = StationsFile(Path(args.config), Path(backups) if backups else None)
    fleet = Fleet(
        remotes.of(config) or instead,
        fleetnode.Reporter(manager),
        config_path=getattr(args, "config", None),
        instead=instead,
        make_asker=make_asker,
        stations=stations,
    )
    helpers: list[Any] = []
    if getattr(args, "simulate", None) is None:
        fleet.post = fleetcall.Post(fleetcall.INVITED, fleet._changed)
        helpers = [
            fleetcall.Reception(
                getattr(args, "host", None) or "0.0.0.0",
                getattr(args, "ssl_certfile", None),
                getattr(args, "ssl_keyfile", None),
                fleet.post,
            ),
            fleetcall.Caller(fleet.reporter.report, fleetcall.CALL),
        ]
        if announcer := _announcer(args):
            helpers.append(announcer)
    return FleetExtension(
        fleet,
        fleetnode.Grant(getattr(args, "fleet_key", None) or fleetnode.DEFAULT_KEY_FILE),
        helpers,
    )
