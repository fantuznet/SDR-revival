"""TX guard: pause the receive radios that a nearby transmission could hurt.

sdrbox never transmits. But the HackRF and the bladeRF sit in the same box
as four receivers, and a few milliwatts into an antenna a metre away can
overload, or with an amplifier destroy, a receiver's input stage. Before a
transmission `sdrdsp tx-test` asks sdrbox here; sdrbox stops every running
receive station tuned near the TX frequency (and the ones listed under
`pause`, and every HackRF whose receive amplifier is on), frees the transmitting radio if a station holds it, and starts
them all again when the transmission ends, or after `max_seconds` at the
latest if the transmitter never says it is done.

    tx_guard:
      guard: 20M           # pause stations whose band comes within 20 MHz of the TX frequency
      pause: [vhf-uhf]     # always pause these during any transmission
      max_seconds: 900     # resume by themselves after this long

API: POST /api/tx/begin {"freq": 145500000, "device": "hackrf", "seconds": 60}
(optional "low"/"high": the whole span on air, LO leak included), POST
/api/tx/end, GET /api/tx. Both POSTs answer 409 while the TX page transmits. Stations whose frequency sdrbox cannot
know (sdrdsp multi) are paused to be safe. Filters and attenuators are
still needed: see docs/rf-frontend.md.

The dashboard's TX page (sdrbox/txconsole.py, `serve --allow-tx`) lives here
too: it transmits through the same guard.
"""

from __future__ import annotations

import math
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any

from . import faults, origin, rxamp
from .config import Config, ConfigError, Station
from .extensions import Extension
from .leases import DeviceBusy
from .units import format_hz, parse_hz

RUNNING = ("starting", "running", "restarting", "held")
DEFAULT_RATE = 2_400_000


class GuardBusy(RuntimeError):
    """Another transmitter owns this session."""


@dataclass(frozen=True)
class GuardConfig:
    guard: int = 20_000_000
    pause: tuple[str, ...] = ()
    max_seconds: float = 900.0


def parse_section(raw: Any, stations: dict[str, Station] | None = None) -> GuardConfig:
    if raw is None:
        return GuardConfig()
    if not isinstance(raw, dict):
        raise ConfigError("tx_guard: expected a mapping")
    unknown = set(raw) - {"guard", "pause", "max_seconds"}
    if unknown:
        raise ConfigError(f"tx_guard: unknown keys {', '.join(sorted(unknown))}")
    try:
        guard = parse_hz(raw.get("guard", "20M"))
        max_seconds = float(raw.get("max_seconds", 900))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(f"tx_guard: {exc}") from None
    pause = tuple(str(p) for p in raw.get("pause") or ())
    if stations is not None:
        missing = [p for p in pause if p not in stations]
        if missing:
            raise ConfigError(f"tx_guard: pause names unknown station {', '.join(missing)}")
    if not math.isfinite(max_seconds) or max_seconds <= 0:
        raise ConfigError("tx_guard: max_seconds must be positive and finite")
    return GuardConfig(guard=guard, pause=pause, max_seconds=max_seconds)


def station_ranges(st: Station, config: Config) -> list[tuple[int, int]] | None:
    """RF frequency ranges a station listens to; None when it cannot be known."""
    if st.run == "free":
        return []
    if st.run == "openwebrx":
        from . import openwebrx

        try:
            bridge = openwebrx.section_for(config)
        except ConfigError:
            return None
        spec = config.devices.get(st.device)
        try:
            # Groups and `all` count only the bands the radio really gets.
            reach = {p.id for p in openwebrx.reachable(st, spec, bridge)} if spec else None
        except openwebrx.RenderError:
            reach = None
        got = []
        for pid, named in openwebrx.expand(st.profiles, bridge.profiles):
            prof = bridge.profile(pid)
            if prof is None:
                return None
            # A band named on purpose counts even when the radio cannot tune
            # it: a transmitter there can still reach its input.
            if named or reach is None or pid in reach:
                got.append(prof)
        return [(prof.low, prof.high) for prof in got]
    # An edge IQ output rate describes its channel, not the radio's input.
    if st.manual_only or (st.run == "sdrdsp" and st.extra.get("command") == "multi"):
        return None
    if st.run == "sdrdsp" and st.extra.get("command") == "netwatch":
        from . import netplan

        half = int(st.rate or max(netplan.RATES.values())) // 2
        slices = netplan.station_slices(st.extra)
        return [(int(s.hz) - half, int(s.hz) + half) for s in slices]
    if st.run == "sdrdsp" and st.extra.get("command") == "occupancy":
        from .sdrdsp_jobs import occupancy_span

        half = int(st.rate or DEFAULT_RATE) // 2
        low, high = occupancy_span(st.extra)
        return [(low - half, high + half)]
    if st.run == "sdrdsp" and st.extra.get("command") == "calls":
        from . import callchannels, netplan

        half = int(st.rate or max(netplan.RATES.values()))  # it tunes anywhere among them
        channels = callchannels.frequencies(st.extra.get("channels"))
        return [(min(channels) - half, max(channels) + half)]
    center = st.freq
    rate = st.rate
    if st.run == "sdrdsp" and st.extra.get("command") == "invent" and center is None:
        from . import regions
        from .sdrdsp_jobs import INVENT_LIVE

        name = str(st.extra.get("name"))
        _, rate, _ = INVENT_LIVE.get(name, (None, 0, 0))
        hz = regions.experiment_hz(config, name) if name in INVENT_LIVE else None
        center = int(hz) if hz is not None else None
    if st.run == "sdrdsp" and "center" in st.extra:
        try:
            center = parse_hz(st.extra["center"])
        except ValueError:
            return None
    if center is None:
        return None
    half = int(rate or DEFAULT_RATE) // 2
    return [(center - half, center + half)]


def affected(
    config: Config, guard: GuardConfig, freq: int, span: tuple[int, int] | None = None
) -> dict[str, str]:
    """Stations a transmission on freq would pause, with the reason for each.

    `span` (low, high) is everything that goes on air, the LO leak included:
    a 20 MS/s playback reaches 10 MHz either side of its centre, and the
    guard distance counts from its edges, not from the centre.
    """
    low, high = span if span is not None else (freq, freq)
    low, high = min(low, freq), max(high, freq)
    out: dict[str, str] = {}
    for st in config.stations.values():
        if st.name in guard.pause:
            out[st.name] = "listed under tx_guard: pause"
            continue
        ranges = station_ranges(st, config)
        if ranges is None:
            out[st.name] = "its band is not known"
            continue
        for lo, hi in ranges:
            if lo - guard.guard <= high and low <= hi + guard.guard:
                out[st.name] = f"listens {format_hz(lo)}-{format_hz(hi)}"
                break
    return out


def at_risk(
    manager: Any, guard: GuardConfig, freq: int, span: tuple[int, int] | None = None
) -> dict[str, str]:
    """affected() for the box as it runs: with the stations started from a radio's menu, and
    with the HackRFs whose amplifier a transmission on any frequency can break."""
    config = manager.config
    if quick := getattr(manager, "quick", {}):
        config = replace(config, stations={**quick, **config.stations})
    return rxamp.listening(manager, config.stations.values()) | affected(config, guard, freq, span)


@dataclass
class Session:
    id: str
    freq: int
    device: str | None
    started: float
    until: float
    deadline: float  # monotonic, never exposed as a wall-clock timestamp
    # None for the CLI. Only the matching console launch can release its
    # session, including the interval before Popen returns a process handle.
    console_arm_id: str | None = None
    paused: dict[str, str] = field(default_factory=dict)  # station -> reason
    freed: list[str] = field(default_factory=list)
    # Jobs started from a panel or a radio's menu that freeing the radio
    # forgets (manager.free_device drops them): kept here to start again.
    quick: dict[str, Station] = field(default_factory=dict)
    # A timed run may expire while paused, or its previous station might
    # itself be unsafe to restore. At most one per running radio at begin.
    expired: dict[str, str | None] = field(default_factory=dict)

    def view(self) -> dict:
        return {
            "id": self.id,
            "freq": self.freq,
            "device": self.device,
            "started": self.started,
            "until": self.until,
            "paused": dict(self.paused),
            "freed": list(self.freed),
        }


@contextmanager
def automation_session(manager: Any) -> Iterator[Session | None]:
    """Serialize automatic radio changes with TX begin and end.

    Hold the lock from checking the session through starting the receiver.
    Otherwise TX can take its snapshot between those two operations.
    """
    guard = getattr(manager, "tx_guard", None)
    if guard is None:
        yield None
    else:
        with guard._lock:
            yield guard.session


class TxGuard(Extension):
    name = "tx_guard"
    required = True

    def __init__(
        self,
        manager: Any,
        guard: GuardConfig,
        clock: Callable[[], float] = time.time,
        check_every: float = 1.0,
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.manager = manager
        self.guard = guard
        self.clock = clock
        self.monotonic = monotonic
        self.check_every = check_every
        self.session: Session | None = None
        self.history: list[dict] = []
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.console: Any = None  # txconsole.TxConsole, set by make_extension
        manager.tx_guard = self

    # -- the two calls --------------------------------------------------
    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def _tx_device(self, device: str | None) -> str | None:
        """A configured device name from a name or a driver (hackrf, bladerf)."""
        if not device:
            return None
        if device in self.manager.config.devices:
            return device
        for name, r in self.manager.resolved.items():
            driver = r.spec.match.get("driver") or (r.device.driver if r.device else "")
            if driver == device and r.device is not None:
                return name
        return None

    def begin(
        self,
        freq: int,
        device: str | None = None,
        seconds: float | None = None,
        span: tuple[int, int] | None = None,
        *,
        console_arm_id: str | None = None,
    ) -> dict:
        if seconds is not None and (not math.isfinite(seconds) or seconds <= 0):
            raise ValueError("seconds must be positive and finite")
        seconds = min(seconds or self.guard.max_seconds, self.guard.max_seconds)
        with self._lock:
            if self.stopping:
                raise GuardBusy("the TX guard is shutting down")
            if self.session is not None:
                if self.session.console_arm_id is not None:
                    raise GuardBusy("the TX page is on air, stop it with /api/tx/stop")
                if console_arm_id is not None:
                    raise GuardBusy("another transmission (sdrdsp tx-test) holds the TX guard")
            if trial := getattr(self.manager, "amp_on_trial", None):
                raise GuardBusy(
                    f"{trial} receives with its amplifier on for a test, which a transmission "
                    "can break. Try again in a few seconds"
                )
            running = set()
            for name, job in self.manager.supervisor.jobs().items():
                # A stuck receiver may still be listening even if its old
                # station has been removed or retuned in the configuration.
                state = job.state
                if state == "stopping":
                    raise DeviceBusy(job.device, job.name)
                if state in RUNNING:
                    running.add(name)
            first = self.session is None
            if first:
                now = self.clock()
                self.session = Session(
                    secrets.token_hex(8),
                    freq,
                    device,
                    now,
                    now + seconds,
                    self.monotonic() + seconds,
                    console_arm_id=console_arm_id,
                )
            s = self.session
            try:
                with origin.by("tx"):
                    self._pause(s, running, freq, device, span)
            except Exception:
                # Only undo a new session. A previous transmitter may still
                # be on air and needs its receivers to stay paused.
                if first:
                    self.end("could not pause receivers", console_arm_id=console_arm_id)
                raise
            # Transmission can only start after the last receiver has stopped.
            # Slow USB shutdown or lock contention must not eat the guard window.
            # Renew by elapsed time only. Reproject the deadline onto wall
            # time for the API, even if NTP stepped the clock during a pause.
            ready = self.monotonic()
            s.deadline = max(s.deadline, ready + seconds)
            s.until = self.clock() + (s.deadline - ready)
            view = s.view()
        self.manager.publish(
            "sdrbox",
            {"event": "tx-guard", "state": "begin", "freq": freq, "paused": sorted(view["paused"])},
        )
        return view

    def _pause(
        self,
        s: Session,
        running: set[str],
        freq: int,
        device: str | None,
        span: tuple[int, int] | None,
    ) -> None:
        name = self._tx_device(device)
        if name is not None:
            for n, q in getattr(self.manager, "quick", {}).items():
                # An earlier begin may have paused this receiver for its
                # frequency before this radio was chosen for transmission.
                if q.device == name and (n in running or n in s.paused):
                    s.quick.setdefault(n, q)
            for st in self.manager.free_device(name):
                s.freed.append(st)
                s.paused.setdefault(st, "holds the transmitting radio")
        for st, reason in at_risk(self.manager, self.guard, freq, span).items():
            if st in running and st not in s.paused:
                self.manager.stop_station(st)
                s.paused[st] = reason

    def end(self, reason: str = "transmitter done", *, console_arm_id: str | None = None) -> dict:
        with self._lock:
            s = self.session
            if s is None:
                return {"resumed": [], "errors": {}}
            if s.console_arm_id != console_arm_id:
                raise GuardBusy("the TX page is on air, stop it with /api/tx/stop")
            self.session = None
            with origin.by("guard"):
                return self._resume(s, reason)

    def _resume(self, s: Session, reason: str) -> dict:
        resumed, errors, left = [], {}, {}
        # Keep the original pause list in the audit record. Timed jobs
        # that ended during TX yield their place to the previous station.
        targets = {st: False for st in s.paused if st not in s.expired}
        for previous in s.expired.values():
            if previous:
                targets[previous] = True
        jobs = self.manager.supervisor.jobs().values()
        busy = {job.device: job.name for job in jobs if job.state in RUNNING}
        for st, deferred in targets.items():
            if self.stopping:
                break  # a late TX exit must not restart jobs during service shutdown
            try:
                station = self.manager.station(st)
                known = station or s.quick.get(st)
                if known is None:
                    continue
                key = self.manager.device_key(known.device)
                if busy.get(key, st) != st:
                    left[st] = busy[key]  # the operator uses this radio for something else by now
                    continue
                if deferred and (now := self.manager.supervisor.active_on(key)):
                    if now[0].name != st:
                        left[st] = now[0].name
                    continue
                if station is not None:
                    self.manager.start_station(st)
                else:  # freed with the radio: started again as it was
                    self.manager.start_quick(known)
                resumed.append(st)
            except Exception as exc:  # reported; recovery or a person starts it later
                errors[st] = str(exc)
                self.manager.owe(st)
        done = {"resumed": resumed, "errors": errors, "left": left, "reason": reason, **s.view()}
        self.history = [*self.history[-19:], done]
        event = {"event": "tx-guard", "state": "end", "reason": reason, "resumed": resumed}
        if errors:
            event["errors"] = errors  # a station left stopped must not go unnoticed
        if left:
            event["left"] = left  # station -> what runs on its radio instead
        self.manager.publish("sdrbox", event)
        return done

    def expire(self) -> dict | None:
        with self._lock:
            # CLI clients can disappear without sending end. The console
            # owns a local watchdog and can observe the actual child exit.
            s = self.session
            if s is not None and s.console_arm_id is None and self.monotonic() >= s.deadline:
                # Keep a new begin() from renewing the session between check and end.
                return self.end("max_seconds passed")
            return None

    # -- extension --------------------------------------------------------
    def _loop(self) -> None:
        while not self._stop.wait(self.check_every):
            with faults.guard(self.manager, "tx_guard", "a transmission may not end by itself"):
                self.expire()

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="txguard", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self.console is not None:
            self.console.shutdown()
        with self._lock:
            if self.session is not None and self.session.console_arm_id is None:
                self.end("sdrbox stopping")

    def routes(self, app) -> None:
        from fastapi import Body, HTTPException

        @app.get("/api/tx")
        def tx_state():
            return {
                "active": self.session.view() if self.session else None,
                "guard": {
                    "guard": self.guard.guard,
                    "pause": list(self.guard.pause),
                    "max_seconds": self.guard.max_seconds,
                },
                "history": self.history[-5:],
                # The pages' Transmit tab (static/nav.js) shows only with the console.
                "console": self.console.summary() if self.console is not None else None,
            }

        @app.post("/api/tx/begin")
        def tx_begin(body: Any = Body(None)):  # noqa: B008
            if not isinstance(body, dict) or "freq" not in body:
                raise HTTPException(400, 'body must be {"freq": <Hz>, "device": .., "seconds": ..}')
            try:
                freq = parse_hz(body["freq"])
                seconds = float(body["seconds"]) if body.get("seconds") is not None else None
                span = None
                if body.get("low") is not None or body.get("high") is not None:
                    span = (parse_hz(body.get("low", freq)), parse_hz(body.get("high", freq)))
                    if not span[0] <= freq <= span[1]:
                        raise ValueError("low <= freq <= high")
                return self.begin(freq, body.get("device"), seconds, span)
            except (TypeError, ValueError, OverflowError) as exc:
                raise HTTPException(400, str(exc)) from None
            except (DeviceBusy, GuardBusy) as exc:
                raise HTTPException(409, str(exc)) from None

        @app.post("/api/tx/end")
        def tx_end():
            try:
                return self.end()
            except GuardBusy as exc:
                raise HTTPException(409, str(exc)) from None

        if self.console is not None:
            self.console.routes(app)

    def status(self) -> dict:
        out: dict = {"active": self.session.view() if self.session else None}
        if self.console is not None:
            out["console"] = self.console.summary()
        return out


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--allow-tx",
        action="store_true",
        help="turn on the dashboard's TX page (needs a token and licence: callsign; "
        "HackRF/bladeRF, TX band allowlist only)",
    )


def _off(manager, exc: ConfigError) -> str:
    if hasattr(manager, "faults"):
        manager.faults.add("transmitting", "it is off, the guard uses its defaults", exc, "FAIL")
    return str(exc)


def make_extension(args, config: Config, manager) -> TxGuard:
    from .txconsole import TxConsole
    from .txconsole import parse_section as console_section

    # A mistake in these sections must not keep the receivers silent: the guard goes on
    # with its defaults then, and nothing here transmits until the mistake is corrected.
    off = str(getattr(args, "tx_off", "") or "")
    try:
        conf = parse_section(config.sections.get("tx_guard"), config.stations)
    except ConfigError as exc:
        conf, off = GuardConfig(), _off(manager, exc)
    try:
        page = console_section(config.sections.get("tx_console"))
    except ConfigError as exc:
        page, off = console_section(None), _off(manager, exc)
    guard = TxGuard(manager, conf)
    guard.console = TxConsole(
        manager,
        guard,
        page,
        allow_tx=bool(getattr(args, "allow_tx", False)),
        token_set=bool(getattr(args, "token_set", False)),
        off=off,
        accounts=getattr(args, "accounts", None),
    )
    return guard


# -- `sdrbox tx`: the administrator's switch for the TX page ---------------------


def _gps(config: Config) -> tuple[tuple[float, float] | None, dict | None]:
    """The saved position, and what sdrdsp says about the last GPS fix (gpsplace.py)."""
    from . import gpsplace, location
    from .invent import sdrdsp_json

    place = location.standing(config)
    if not gpsplace.fix_file().exists():
        return place, None
    where = [f"--lat={place[0]}", f"--lon={place[1]}", "--gps"] if place else []
    return place, sdrdsp_json(["country", *where], timeout=30.0).get("gps")


def _dismiss_gps(args, out) -> int:
    """The word of the person at the box that the GPS is wrong, without the page."""
    import getpass
    import os

    from . import config as cfg
    from . import gpsplace, location
    from .invent import PanelError

    try:
        place, gps = _gps(cfg.load(args.config))
        fix = gpsplace.fix()
        if not (gps and gps.get("refused") and fix):
            out.write("No GPS position stops the transmitting now: nothing to dismiss.\n")
            return 1
        if fix.get("time") != gps["time"]:
            out.write("A newer GPS position has come in: look at it with `sdrbox tx` first.\n")
            return 1
        user = os.environ.get("SUDO_USER") or getpass.getuser()
        gpsplace.dismiss(fix, place, f"command line, {user}")
    except (cfg.ConfigError, location.LocationError, PanelError, OSError, KeyError) as exc:
        out.write(f"error: the GPS position is not dismissed: {exc}\n")
        return 1
    out.write(
        f"Dismissed: {gps['refused'].split(': save the right')[0]}.\n"
        "The rules of the saved position count again. That ends when the GPS moves on, when\n"
        "the saved position changes, and for later GPS positions after a day.\n"
    )
    return 0


def _gps_row(config: Config) -> tuple[str, bool, str] | None:
    """A line for `sdrbox tx status`; None without a GPS position."""
    from .invent import PanelError
    from .location import LocationError

    try:
        _, gps = _gps(config)
    except (LocationError, PanelError, OSError) as exc:
        return "position", False, f"cannot be compared with the GPS: {exc}"
    if gps is None:
        return None
    if gps.get("refused"):
        return "position", False, gps["refused"]
    if gone := gps.get("dismissed"):
        return "position", True, f"the GPS says {gps['name']}, dismissed by {gone['who']}"
    if gps.get("elsewhere"):
        return "position", True, f"the GPS said {gps['name']}, too long ago to count"
    return "position", True, "agrees with the GPS"


def cmd_tx(args, out) -> int:
    from pathlib import Path

    from . import config as cfg
    from .cli import DEFAULT_TOKEN_FILE
    from .txconsole import TX_SWITCH

    if args.action == "dismiss-gps":
        return _dismiss_gps(args, out)
    switch = Path(args.switch) if args.switch else TX_SWITCH
    if args.action in ("on", "off"):
        try:
            if args.action == "on":
                switch.parent.mkdir(parents=True, exist_ok=True)
                switch.write_text(
                    "TX page enabled by `sdrbox tx on`; `sudo sdrbox tx off` removes this file.\n"
                )
            else:
                switch.unlink(missing_ok=True)
        except OSError as exc:
            out.write(f"error: cannot change {switch}: {exc} (run it with sudo)\n")
            return 1
        out.write(f"TX page switched {args.action} ({switch}); no restart needed.\n")
        if args.action == "off":
            out.write(
                "What the page has on the air stops within a second, unless sdrbox runs with "
                "--allow-tx.\n"
            )
    token = Path(args.token_file or DEFAULT_TOKEN_FILE)
    from .regions import licence

    lic = conf = None
    try:
        conf = cfg.load(args.config)
        lic = licence(conf)
    except (cfg.ConfigError, OSError) as exc:
        out.write(f"warning: {exc}\n")
    call = (lic or {}).get("callsign")
    checks = [
        ("switch", switch.is_file(), f"{switch} (or serve --allow-tx)"),
        ("token", token.is_file(), f"{token} (sudo sdrbox token)"),
        (
            "callsign",
            bool(call),
            f"licence: callsign in {args.config}" + (f": {call}" if call else ""),
        ),
    ]
    if conf is not None and (row := _gps_row(conf)):
        checks.append(row)
    for name, ok, where in checks:
        out.write(f"  {'ok ' if ok else 'NO '} {name:9} {where}\n")
    ready = all(ok for _, ok, _ in checks[1:])
    on = checks[0][1]
    out.write(
        "The TX page can transmit.\n"
        if on and ready
        else "The TX page is off"
        + ("" if on else " (switch off; serve --allow-tx also turns it on)")
        + ("." if ready else "; it also needs every line above marked ok.")
        + "\n"
    )
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser("tx", help="turn the dashboard's TX page on or off, show what it needs")
    p.add_argument(
        "action",
        nargs="?",
        choices=["status", "on", "off", "dismiss-gps"],
        default="status",
        help="dismiss-gps: the last GPS position is wrong, transmit by the saved one",
    )
    p.add_argument("--switch", help="the switch file (default /etc/sdrbox/tx-enabled)")
    p.add_argument("--token-file", help="dashboard token file (default /etc/sdrbox/token)")
    p.set_defaults(func=cmd_tx)
