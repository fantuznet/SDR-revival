"""A station that moves: a car, a boat, a camper. Its place comes from GPS all the time.

Off until somebody switches it on (GPS panel, "This station moves"). Then the place in
use follows the GPS, in steps of at least 100 m, so that the noise of a GPS at rest
changes nothing. What stands still needs a place that stands still: the 3D reception
map, a survey and the comparison with online data count nothing while the box is under
way, and go on ten minutes after it stopped.

Where the place comes from: gpsd (`gpsd:` in the stations file), which reads nearly
every GPS receiver on USB, and the fixes that the GPS panel makes with a radio. Without
a fix the last place holds for a day, then the saved one (RF map, `location:`).

What it does not do. The rules for transmitting go on with the saved position, and a
fix in another country stops every transmission (gpsplace.py), as for a box that
stands still. No track is kept: the box remembers the last place alone, and that stays
on it. The weather is asked for with a place rounded to about 50 km.

    GET /api/moving     the place now, how sure, how old, and whether the box moves
    PUT /api/moving     {"on": true}: needs the right to change the position
"""

from __future__ import annotations

import contextlib
import json
import math
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import faults, fileio, gpsdo, gpsplace, location
from .coverage import distance_km

STEP_M = 100.0  # a smaller change is the noise of the GPS, or a turn in the harbour
UNSURE_M = 300.0  # a fix worse than this says nothing about a step of 100 m
PARKED_S = 600.0  # this long without a step: the box stands
FASTEST_MS = 120.0  # metres a second between two fixes; more is a wrong fix
POLL_S = 5.0
FRESH_S = 60.0  # a fix older than this is not "now"
HOLDS_S = 86400.0  # how long the last place counts without a fix
KEEP_S = 30.0  # between two writes of the last place
FIRST_S = 120.0  # how long the statistics wait for the first fix after the start
FAR_KM = 40.0  # a decoder with a place of its own starts again: ships and aircraft on the
# ground can be placed within 83 km (45 nautical miles) of the place that it knows
PLAN_KM = 10.0  # passes of satellites and the weather change with this much
COARSE_DEG = 0.5  # the place in a question to somebody outside: no track in those of a day
BUDGET_S = 3.0  # gpsd reports a place once a second


def file() -> Path:
    return location.path().with_name("moving.json")


def switched_on() -> bool:
    try:
        return fileio.read_json_object(file(), 4096)[0].get("on") is True
    except (OSError, ValueError, fileio.FileBoundaryError):
        return False


def switch(on: bool) -> None:
    where = file()
    if reason := location.writable(where):
        raise location.LocationError(reason)
    tmp = where.with_name(where.name + ".tmp")
    tmp.write_text(json.dumps({"on": bool(on)}) + "\n", encoding="utf-8")
    fileio.replace(tmp, where)


@dataclass(frozen=True)
class Fix:
    lat: float
    lon: float
    sure_m: float  # how far off it may be
    alt: float | None = None
    source: str = "gpsd"

    @property
    def at(self) -> tuple[float, float]:
        return self.lat, self.lon


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    return distance_km(*a, *b)


def _number(value: Any, most: float) -> float | None:
    if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > most:
        return None
    return float(value)


def from_tpv(msg: Any) -> Fix | None:
    """The place in one report of gpsd, None without a fix."""
    if not isinstance(msg, dict) or msg.get("class") != "TPV" or msg.get("mode") not in (2, 3):
        return None
    lat, lon = _number(msg.get("lat"), 90), _number(msg.get("lon"), 180)
    if lat is None or lon is None or (lat == 0 and lon == 0):
        return None
    sure = _number(msg.get("eph"), 1e6)
    if sure is None:
        parts = [_number(msg.get(k), 1e6) for k in ("epx", "epy")]
        sure = math.hypot(*parts) if None not in parts else (50.0 if msg["mode"] == 3 else 150.0)
    alt = _number(msg.get("altMSL", msg.get("alt")), 20_000) if msg["mode"] == 3 else None
    return Fix(lat, lon, abs(sure), alt)


def read_gpsd(
    target: gpsdo.GpsdTarget,
    connect: Callable[..., Any] = socket.create_connection,
    clock: Callable[[], float] = time.monotonic,
    budget: float = BUDGET_S,
) -> tuple[Fix | None, str]:
    """(the place, "") or (None, why not). One short exchange, never raises."""
    if not target.enabled:
        return None, "gpsd is off (`gpsd: false` in the stations file)"
    until = clock() + budget
    heard = False
    try:
        with connect((target.host, target.port), timeout=gpsdo.CONNECT_TIMEOUT) as sock:
            sock.sendall(gpsdo.WATCH)
            buf = b""
            total = 0
            while (left := until - clock()) > 0 and total < gpsdo.MAX_BYTES:
                sock.settimeout(left)
                chunk = sock.recv(4096)
                if not chunk:
                    break
                total += len(chunk)
                *lines, buf = (buf + chunk).split(b"\n")
                buf = buf[-gpsdo.MAX_LINE :]
                for line in lines:
                    try:
                        msg = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if fix := from_tpv(msg):
                        return fix, ""
                    heard = heard or (isinstance(msg, dict) and msg.get("class") == "TPV")
    except TimeoutError:
        pass
    except OSError as exc:
        return None, f"no gpsd on {target.describe()}: {exc.strerror or exc}"
    if heard:
        return None, "the GPS receiver has no fix yet: it needs a view of the sky"
    return None, f"gpsd on {target.describe()} reports no place: is a GPS receiver connected?"


class Track:
    """Which place counts, from one fix after another. No clock and no file of its own."""

    def __init__(self, saved: tuple[float, float] | None, place: tuple[float, float] | None = None):
        self.saved = saved
        self.place = place or saved
        self.settled = self.place  # where it stood last: what the statistics belong to
        self.moving = False
        self.fix: Fix | None = None
        self.fixed_at = -math.inf
        self.stepped_at = -math.inf
        self._far: tuple[Fix, float] | None = None  # one fix elsewhere may be a wrong one

    def _rest(self) -> None:
        # Back at the saved position: that one exactly, not a new place next to it.
        if self.saved and self.place and _km(self.saved, self.place) * 1000 < STEP_M:
            self.place = self.saved
        self.moving, self.settled = False, self.place

    def feed(self, fix: Fix | None, now: float) -> bool:
        """Take a fix (None: there is none). True when the place in use changed."""
        before = self.place
        if fix is not None and fix.sure_m <= UNSURE_M:
            self.fix, self.fixed_at = fix, now
            away = math.inf if self.place is None else _km(self.place, fix.at) * 1000
            if away < max(STEP_M, 2 * fix.sure_m):
                self._far = None
            else:
                last, self._far = self._far, (fix, now)
                if last is not None:
                    gone = _km(last[0].at, fix.at) * 1000 - last[0].sure_m - fix.sure_m
                    if gone <= FASTEST_MS * max(1.0, now - last[1]):
                        self.place, self.moving = fix.at, True
                        self.stepped_at, self._far = now, None
        # Without a fix nobody knows whether it stopped: a tunnel, a garage.
        if self.moving and self.fixed_at == now and now - self.stepped_at >= PARKED_S:
            self.place = self.fix.at  # the last step may lie 100 m behind
            self._rest()
        if fix is None and self.place != self.saved and now - self.fixed_at > HOLDS_S:
            self.place = self.saved
            self._rest()
        return self.place != before


class Follower:
    """Keeps the place of a running sdrbox in step with the GPS."""

    def __init__(
        self,
        manager: Any,
        target: Callable[[], gpsdo.GpsdTarget],
        read: Callable[[gpsdo.GpsdTarget], tuple[Fix | None, str]] = read_gpsd,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.manager, self.target, self.read, self.clock = manager, target, read, clock
        self.on = False
        self.why = ""  # no place from the GPS, and why
        self.track = Track(None)
        self.since = -math.inf  # when it was switched on
        self.away: list[list[float | None]] = []  # [from, to] by the clock on the wall
        self._written = -math.inf
        self._heard_radio: float | None = None  # time of the GPS panel's last fix used
        self._planned: tuple[float, float] | None = None
        self._lock = threading.RLock()  # the switch and a round do not mix
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    # -- what others ask --------------------------------------------------------
    @property
    def waiting(self) -> bool:
        """Just switched on, and no fix yet: it may be under way."""
        return self.track.fix is None and self.clock() - self.since < FIRST_S

    def described(self) -> dict:
        t = self.track
        out = {"on": self.on, "gpsd": self.target().describe(), "why": self.why if self.on else ""}
        if not self.on:
            return out
        age = self.clock() - t.fixed_at
        out |= {
            "lat": t.place[0] if t.place else None,
            "lon": t.place[1] if t.place else None,
            "moving": t.moving,
            "sure_m": round(t.fix.sure_m) if t.fix else None,
            "age_s": round(age) if t.fix else None,
            "fresh": age <= FRESH_S,
            "source": t.fix.source
            if t.fix
            else ("saved" if t.place and t.place == t.saved else "last"),
        }
        return out

    # -- on and off --------------------------------------------------------------
    def begin(self) -> None:
        with self._lock:
            saved = self.manager.saved_place()
            self.track = Track(saved, self._last())
            self.since, self.on, self.why = self.clock(), True, "looking for the GPS"
            self._heard_radio, self._planned = None, saved
            self.manager.ask_gpsd(_address(self.target()))
            if self.track.place != saved:
                self._apply()
        self._wake.set()

    def end(self) -> None:
        with self._lock:
            if not self.on:
                return
            self.on = False
            self._note_away(False)
            self.manager.ask_gpsd("")
            self.manager.follow(None)
            self._replan(self.manager.settings.location)

    @staticmethod
    def _last() -> tuple[float, float] | None:
        """Where the box was when it was switched off, if that is less than a day ago."""
        fix = gpsplace.fix() or {}
        lat, lon = _number(fix.get("lat"), 90), _number(fix.get("lon"), 180)
        at = _number(fix.get("time"), 1e11)
        if lat is None or lon is None or at is None or not 0 <= time.time() - at < HOLDS_S:
            return None
        return lat, lon

    # -- one round ---------------------------------------------------------------
    def _radio_fix(self) -> Fix | None:
        """A new fix that the GPS panel made with a radio."""
        fix = getattr(getattr(self.manager, "gps", None), "last_fix", None)
        if (
            not isinstance(fix, dict)
            or fix.get("simulated")
            or fix.get("time") == self._heard_radio
        ):
            return None
        age = time.time() - (_number(fix.get("time"), 1e11) or 0)
        lat, lon = _number(fix.get("lat"), 90), _number(fix.get("lon"), 180)
        if not 0 <= age < FRESH_S or lat is None or lon is None:
            return None
        self._heard_radio = fix["time"]
        return Fix(lat, lon, max(20.0, _number(fix.get("spread_m"), 1e6) or 0.0), None, "radio")

    def step(self) -> None:
        self.track.saved = self.manager.saved_place()
        fix, self.why = self.read(self.target())
        now = self.clock()
        radio = self._radio_fix() if fix is None else None
        with self._lock:
            if not self.on:  # switched off meanwhile
                return
            before = self.track.place
            if radio is not None:
                fix, self.why = radio, ""
                self.track.feed(radio, now)  # the middle of many readings: no second one needed
            self.track.feed(fix, now)
            if fix is not None:
                self._keep(fix, now)
            self._note_away(self.track.moving)
            if self.track.place != before:
                self._apply()

    def _keep(self, fix: Fix, now: float) -> None:
        """For the transmit check, which refuses in another country, and for the next start."""
        if fix.source != "gpsd" or now - self._written < KEEP_S or fix.sure_m > UNSURE_M:
            return
        self._written = now
        entry = {"lat": fix.lat, "lon": fix.lon, "time": time.time(), "device": "gpsd",
                 "spread_m": fix.sure_m, "alt": fix.alt}  # fmt: skip
        try:
            gpsplace.record(entry, gpsplace.uptime())
        except (OSError, ValueError) as exc:
            self.why = f"the place cannot be kept: {exc}"
            return
        console = getattr(getattr(self.manager, "tx_guard", None), "console", None)
        if console is not None:
            console.fix_arrived()

    def _note_away(self, moving: bool) -> None:
        under_way = bool(self.away) and self.away[-1][1] is None
        if moving and not under_way:
            self.away = [*self.away[-49:], [time.time(), None]]
        elif under_way and not moving:
            self.away[-1][1] = time.time()

    def _apply(self) -> None:
        here = self.track.place
        self.manager.follow(here)
        if here is not None:
            self._restart_far(here)
        self._replan(here)

    def _replan(self, here: tuple[float, float] | None) -> None:
        if here and self._planned and _km(here, self._planned) < PLAN_KM:
            return
        self._planned = here
        self.manager.emit("moved", config=self.manager.config)

    def _restart_far(self, here: tuple[float, float]) -> None:
        for name, job in self.manager.supervisor.jobs().items():
            if job.state != "running" or self.manager.station(name) is None:
                continue
            began = place_in(job.argv or [])
            if began and _km(began, here) >= FAR_KM:
                with contextlib.suppress(Exception):  # tried again at the next step
                    self.manager.restart_station(name)

    # -- the thread ---------------------------------------------------------------
    def _loop(self) -> None:
        while not self._stop.is_set():
            if self.on:
                with faults.guard(self.manager, "moving", "the place does not follow the GPS"):
                    self.step()
            self._wake.wait(POLL_S if self.on else None)
            self._wake.clear()

    def start(self) -> None:
        if switched_on():
            self.begin()
        self._thread = threading.Thread(target=self._loop, name="moving", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(5)


def place_in(argv: list[str]) -> tuple[float, float] | None:
    """The place that a decoder was started with. None for one that asks gpsd itself."""
    if any(",gpsd_in" in a for a in argv):
        return None
    try:
        if "--lat" in argv and "--lon" in argv:
            return float(argv[argv.index("--lat") + 1]), float(argv[argv.index("--lon") + 1])
        if "-Z" in argv:
            at = argv.index("-Z")
            return float(argv[at + 1]), float(argv[at + 2])
    except (IndexError, ValueError):
        pass
    return None


def _address(target: gpsdo.GpsdTarget) -> str:
    """How readsb is told where gpsd is; it takes no IPv6 address here."""
    ok = target.enabled and ":" not in target.host
    return f"{target.host},{target.port}" if ok else ""


# ---------------------------------------------------------------- for the statistics


def _of(manager: Any) -> Follower | None:
    found = getattr(manager, "follower", None)
    return found if isinstance(found, Follower) and found.on else None


def under_way(manager: Any) -> str | None:
    """Why nothing that belongs to one place is counted now; None when it is."""
    f = _of(manager)
    if f is None:
        return None
    if f.track.moving:
        return (
            f"The station is under way. Counting goes on when it has stood still for "
            f"{PARKED_S / 60:.0f} minutes."
        )
    return "Waiting for the GPS to say where the station is." if f.waiting else None


def standing(manager: Any) -> tuple[float, float] | None:
    """The place that statistics belong to: where the box stands or stood last."""
    f = _of(manager)
    if f is not None:
        return f.track.settled
    return getattr(getattr(manager, "settings", None), "location", None)


def trips(manager: Any) -> list[list[float | None]]:
    """[from, to] of the times under way since the start; to is None on the way."""
    found = getattr(manager, "follower", None)
    return found.away if isinstance(found, Follower) else []


def follows(manager: Any) -> bool:
    """Whether the place follows the GPS, under way or not."""
    return _of(manager) is not None


def make_extension(args, config, manager):
    from .extensions import Extension

    if not hasattr(manager, "follow"):
        return None

    def target() -> gpsdo.GpsdTarget:
        try:
            return gpsdo.parse((manager.config.sections or {}).get("gpsd"))
        except ValueError:
            return gpsdo.GpsdTarget(enabled=False)

    follower = Follower(manager, target)
    manager.follower = follower
    locked = bool(getattr(args, "lock_location", False))

    def reason() -> str | None:
        if locked:
            return "the position is locked (sdrbox serve --lock-location)"
        if getattr(manager.settings, "demo", False):
            return "the radios are simulated"
        return location.writable(file())

    class Moving(Extension):
        name = "moving"

        def start(self):
            if not getattr(manager.settings, "demo", False):
                follower.start()

        def stop(self):
            follower.stop()

        def routes(self, app):
            from fastapi import Body, HTTPException

            def view() -> dict:
                why = reason()
                return {**follower.described(), "editable": why is None, "reason": why}

            @app.get("/api/moving")
            def moving_now():
                return view()

            @app.put("/api/moving")
            def switch_moving(body: dict = Body(...)):  # noqa: B008 - FastAPI idiom
                if set(body) != {"on"} or not isinstance(body["on"], bool):
                    raise HTTPException(400, 'body must be {"on": true} or {"on": false}')
                if why := reason():
                    raise HTTPException(403, why)
                try:
                    switch(body["on"])
                except (OSError, location.LocationError) as exc:
                    raise HTTPException(422, str(exc)) from None
                if body["on"] and not follower.on:
                    follower.begin()
                elif not body["on"]:
                    follower.end()
                return view()

    return Moving()
