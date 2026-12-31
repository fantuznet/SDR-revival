"""Autopilot: keep the stations on the air and react to what they hear.

Two jobs that let a box run for weeks with nobody at the dashboard.

**Recovery.** The supervisor restarts a decoder that dies, but gives up after
a few quick tries (a radio that dropped off USB fails every try). Recovery
picks up from there: a station that *failed* is started again after a wait
that grows (1 min, 5 min, 15 min, then every hour), and the start-at-boot
station of a radio that was missing at boot is started once the radio shows
up. It leaves alone what a person did on purpose: a station stopped with
Stop, a radio freed with Free (for SDR++ or GNU Radio), a program that is not
installed, and one-shot jobs such as timed recordings.

After `tries` starts that did not last (10, about seven hours) it gives up, says so
and leaves the station to a person: Try now, or Start, begins the count again. So
does a run of half an hour, but nothing shorter, or a radio that comes and goes
would be started for ever. A look at a radio that is not there, does not answer, or
is open in another program (refwatch.py) starts nothing and is not counted.

**Rules.** A `rules:` section in the stations file reacts to decodes, the way
rtl_433 users wire Home Assistant automations::

    rules:
      emergency-squawk:
        kind: adsb                  # decode kind: adsb ais aprs pager acars sensor ...
        match: {squawk: "7[567]00"} # field: regular expression (whole value)
        alert: "Squawk {data.squawk} from {ident}"
      friend-is-back:
        kind: aprs
        ident: [HB9XYZ-*]           # sender, wildcards allowed
        back_after: 2h              # only when heard again after this gap (>= 30 min)
        alert: "{ident} is back on {station}"
      record-the-net:
        station: pagers             # which station decoded it (wildcards allowed)
        match: {text: "(?i).*net starts.*"}
        start: net-recorder         # start this station for a while ...
        for: 30m                    # ... then put back what ran before
        cooldown: 2h

Alerts go to the targets of the `alerts:` section (ntfy, webhook, e-mail).
A rule fires at most once per `cooldown` (5 min by default) for each sender.
`start` only takes a radio that is idle or running its start-at-boot station,
unless `preempt: true`, and never one that a schedule is using. Stations
receive only: no rule can make the box transmit.

Both parts can be switched off and on from the dashboard (Overview,
Automation panel) or in the stations file::

    autopilot:
      recover: true                 # default
      retry: [1m, 5m, 15m, 1h]      # waits between recovery tries (last repeats)
      tries: 10                     # then it gives up
      usb_reset: false              # reset the USB of a radio that does not answer:
                                    # a number of tries, or true for 3 (refwatch.py)
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import queue
import re
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import clocks, faults, fileio, origin
from .extensions import Extension
from .paths import native
from .txguard import automation_session

STATE_FILE = "/var/lib/sdrbox/autopilot.json"
RETRY = (60.0, 300.0, 900.0, 3600.0)
# A restarted station that has run this long counts as recovered.
RECOVERED_AFTER = 300.0
# One that fails again sooner than this goes on with the tries it had left.
WELL_AFTER = 1800.0
TRIES = 10
MAX_TRIES = 100
# After it gave up, a radio plugged in again gets one more try, this often.
EXTRA_TRIES = 3
# A radio that comes back starts its station at once, but not at every return.
BACK_EVERY = 900.0
USB_RESETS = 3  # `usb_reset: true`
MAX_USB_RESETS = 10
TICK = 5.0

MAX_RULES = 50
MAX_PATTERN = 200
MAX_TEMPLATE = 500
MAX_VALUE_CHARS = 1000  # field values are cut to this before matching
MAX_FIELD_CHARS = 200  # each value put into an alert text
DEFAULT_COOLDOWN = 300.0
DEFAULT_RUN = 600.0
MAX_COOLDOWN_KEYS = 2000  # (rule, sender) pairs remembered for cooldowns
MAX_PENDING_STARTS = 16
MAX_QUEUED_ALERTS = 20
ALERTS_PER_HOUR = 30
MAX_LOG = 200

_FIELD = re.compile(r"\{([a-z_]+(?:\.[\w-]+)*)\}")
_NAME = re.compile(r"[\w .:-]{1,64}")


class RuleError(ValueError):
    pass


# -- configuration ------------------------------------------------------------


def _duration(value: Any, where: str) -> float:
    from .scheduler import ScheduleError, parse_duration

    try:
        return parse_duration(value).total_seconds()
    except ScheduleError as exc:
        raise RuleError(f"{where}: {exc}") from None


def _strings(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    items = [value] if isinstance(value, str | int) else value
    if not isinstance(items, list | tuple) or not items:
        raise RuleError(f"{where}: a name or a list of names")
    out = tuple(str(x) for x in items)
    if any(not x or len(x) > MAX_PATTERN for x in out):
        raise RuleError(f"{where}: names of 1 to {MAX_PATTERN} characters")
    return out


def _regex(value: Any, where: str) -> re.Pattern:
    text = str(value)
    if len(text) > MAX_PATTERN:
        raise RuleError(f"{where}: at most {MAX_PATTERN} characters")
    try:
        return re.compile(text)
    except re.error as exc:
        raise RuleError(f"{where}: bad regular expression: {exc}") from None


@dataclass
class Rule:
    name: str
    stations: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    idents: tuple[str, ...] = ()
    match: dict[str, re.Pattern] = field(default_factory=dict)
    back_after: float = 0.0
    cooldown: float = DEFAULT_COOLDOWN
    alert: str | None = None
    start: str | None = None
    run_for: float = DEFAULT_RUN
    preempt: bool = False
    enabled: bool = True

    def actions(self) -> list[str]:
        out = []
        if self.alert:
            out.append("alert")
        if self.start:
            out.append(f"start {self.start} for {self.run_for / 60:g} min")
        return out or ["log"]

    def matches(self, item: dict) -> bool:
        meta = item.get("meta") or {}
        data = item.get("data") or {}
        if self.stations and not _glob(item.get("station", ""), self.stations):
            return False
        kind = meta.get("kind") or data.get("kind") or ""
        if self.kinds and kind not in self.kinds:
            return False
        if self.idents and not _glob(str(meta.get("ident") or ""), self.idents):
            return False
        if self.back_after and (meta.get("back_after_s") or 0) < self.back_after:
            return False
        for path, pattern in self.match.items():
            value = _lookup(data, path)
            if value is None or isinstance(value, dict | list):
                return False
            if not pattern.fullmatch(str(value)[:MAX_VALUE_CHARS]):
                return False
        return True


RULE_KEYS = {
    "station", "kind", "ident", "match", "back_after", "cooldown",
    "alert", "start", "for", "preempt", "enabled",
}  # fmt: skip


def parse_rules(raw: Any, stations: dict | None = None) -> list[Rule]:
    """The `rules:` section. `stations`: names `start:` may use (checked if given)."""
    if not raw:
        return []
    if not isinstance(raw, dict):
        raise RuleError("rules: a mapping of rule name -> rule")
    if len(raw) > MAX_RULES:
        raise RuleError(f"rules: at most {MAX_RULES}")
    out = []
    for name, e in raw.items():
        name = str(name)
        where = f"rules.{name}"
        if not _NAME.fullmatch(name):
            raise RuleError(f"{where}: names of letters, digits, space, '.', ':' and '-'")
        if not isinstance(e, dict):
            raise RuleError(f"{where}: a mapping")
        unknown = sorted(set(e) - RULE_KEYS)
        if unknown:
            raise RuleError(f"{where}: unknown key(s) {', '.join(unknown)}")
        match = e.get("match") or {}
        if not isinstance(match, dict):
            raise RuleError(f"{where}.match: a mapping of field -> regular expression")
        r = Rule(
            name=name,
            stations=_strings(e.get("station"), f"{where}.station"),
            kinds=_strings(e.get("kind"), f"{where}.kind"),
            idents=_strings(e.get("ident"), f"{where}.ident"),
            match={str(k): _regex(v, f"{where}.match.{k}") for k, v in match.items()},
            preempt=bool(e.get("preempt", False)),
            enabled=bool(e.get("enabled", True)),
        )
        if not (r.stations or r.kinds or r.idents or r.match):
            raise RuleError(f"{where}: give at least one of station, kind, ident, match")
        if e.get("back_after") is not None:
            r.back_after = _duration(e["back_after"], f"{where}.back_after")
        if e.get("cooldown") is not None:
            r.cooldown = (
                0.0 if e["cooldown"] in (0, "0") else _duration(e["cooldown"], f"{where}.cooldown")
            )
        alert = e.get("alert")
        if alert is True:
            alert = "{rule}: {station} heard {ident}"
        if alert:
            if not isinstance(alert, str) or len(alert) > MAX_TEMPLATE:
                raise RuleError(f"{where}.alert: a text of at most {MAX_TEMPLATE} characters")
            r.alert = alert
        if e.get("start") is not None:
            r.start = str(e["start"])
            if stations is not None and r.start not in stations:
                raise RuleError(f"{where}.start: no station {r.start!r} in the stations file")
            if stations is not None and getattr(stations[r.start], "manual_only", False):
                raise RuleError(f"{where}.start: station {r.start!r} requires a manual start")
            if e.get("for") is not None:
                r.run_for = _duration(e["for"], f"{where}.for")
        elif e.get("for") is not None:
            raise RuleError(f"{where}.for: only with start")
        out.append(r)
    return out


@dataclass
class Settings:
    recover: bool = True
    retry: tuple[float, ...] = RETRY
    tries: int = TRIES
    usb_reset: int = 0  # tries, 0 = off


def _count(value: Any, where: str, least: int, most: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not least <= value <= most:
        raise RuleError(f"{where}: a number from {least} to {most}")
    return value


def parse_settings(raw: Any) -> Settings:
    s = Settings()
    if raw is None:
        return s
    if not isinstance(raw, dict):
        raise RuleError("autopilot: a mapping")
    unknown = sorted(set(raw) - {"recover", "retry", "tries", "usb_reset"})
    if unknown:
        raise RuleError(f"autopilot: unknown key(s) {', '.join(unknown)}")
    s.recover = bool(raw.get("recover", True))
    if raw.get("retry") is not None:
        items = raw["retry"] if isinstance(raw["retry"], list) else [raw["retry"]]
        if not items or len(items) > 10:
            raise RuleError("autopilot.retry: one to ten waits, e.g. [1m, 5m, 15m, 1h]")
        s.retry = tuple(max(10.0, _duration(x, "autopilot.retry")) for x in items)
    if raw.get("tries") is not None:
        s.tries = _count(raw["tries"], "autopilot.tries", 1, MAX_TRIES)
    resets = raw.get("usb_reset")
    if isinstance(resets, bool):
        s.usb_reset = USB_RESETS if resets else 0
    elif resets is not None:
        s.usb_reset = _count(resets, "autopilot.usb_reset", 0, MAX_USB_RESETS)
    return s


def check(sections: dict, stations: dict) -> None:
    """Validate `autopilot:` and `rules:` (config.parse calls this)."""
    parse_settings(sections.get("autopilot"))
    parse_rules(sections.get("rules"), stations)


# -- helpers ------------------------------------------------------------------


def _glob(value: str, patterns: tuple[str, ...]) -> bool:
    v = value.lower()
    return any(fnmatch.fnmatchcase(v, p.lower()) for p in patterns)


def _lookup(data: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(data, dict) or part not in data:
            return None
        data = data[part]
    return data


def render(template: str, rule: str, item: dict) -> str:
    """Fill {station} {kind} {ident} {label} {rule} {data.field} in an alert text.

    Not str.format: a template must not reach attributes of Python objects."""
    meta = item.get("meta") or {}
    top = {
        "rule": rule,
        "station": item.get("station"),
        "kind": meta.get("kind"),
        "ident": meta.get("ident") or "?",
        "label": meta.get("label") or meta.get("ident") or "",
    }

    def one(m: re.Match) -> str:
        path = m.group(1)
        if path.startswith("data."):
            value = _lookup(item.get("data") or {}, path[5:])
        else:
            value = top.get(path, m.group(0))
        if value is None:
            return "?"
        if isinstance(value, dict | list):
            value = json.dumps(value, separators=(",", ":"))
        return str(value)[:MAX_FIELD_CHARS]

    return _FIELD.sub(one, template)


@dataclass
class Recovery:
    station: str
    device: str
    reason: str
    attempts: int = 0
    next_at: float = 0.0
    last_error: str | None = None
    restarted_at: float | None = None
    starts: int = 0  # attempts that found the radio: these are limited
    extra: int = 0
    gave_up: bool = False

    def to_dict(self) -> dict:
        return {
            "station": self.station,
            "device": self.device,
            "reason": self.reason,
            "attempts": self.attempts,
            "next_at": None if self.restarted_at or self.gave_up else self.next_at,
            "gave_up": self.gave_up,
            "last_error": self.last_error,
            "restarted_at": self.restarted_at,
        }


@dataclass
class RuleRun:
    rule: str
    station: str
    device: str
    until: float
    previous: str | None

    def to_dict(self) -> dict:
        return dict(self.__dict__)


# -- the engine ---------------------------------------------------------------


class Autopilot:
    def __init__(
        self,
        manager: Any,
        settings: Settings | None = None,
        rules: list[Rule] | None = None,
        alerts: Any = None,
        state_file: Path | None = None,
        clock: Callable[[], float] = time.time,
        sender: Callable[..., dict] | None = None,
    ):
        self.manager = manager
        self.settings = settings or Settings()
        self.rules = {r.name: r for r in rules or []}
        self.alerts = alerts  # alerts.Settings or None
        self.state_file = state_file
        self.clock = clock
        self._set = clocks.Shift(clock)
        self.sender = sender
        self.recover_on = self.settings.recover
        self.rules_on = True
        self.usb_reset_on: bool | None = None  # None: as the stations file says
        self.recovering: dict[str, Recovery] = {}
        self._spent: dict[str, Recovery] = {}  # recovered, but not for long yet
        self._back: dict[str, float] = {}  # device -> when its return was last used
        self.runs: dict[str, RuleRun] = {}  # device -> rule run
        self.fires: dict[str, dict] = {r: {"count": 0, "last": None, "result": None}
                                       for r in self.rules}  # fmt: skip
        self.log: deque = deque(maxlen=MAX_LOG)
        self._cool: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._pending: deque = deque(maxlen=MAX_PENDING_STARTS)
        self._alerts_q: queue.Queue = queue.Queue(MAX_QUEUED_ALERTS)
        self._sent: deque = deque()  # times of alerts sent in the last hour
        self.dropped_alerts = 0
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._load_state()

    # -- state that survives a restart -------------------------------------
    def _load_state(self) -> None:
        if not self.state_file:
            return
        try:
            saved = json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return
        if not isinstance(saved, dict):
            return
        if isinstance(saved.get("recover"), bool):
            self.recover_on = saved["recover"]
        if isinstance(saved.get("rules"), bool):
            self.rules_on = saved["rules"]
        if isinstance(saved.get("usb_reset"), bool):
            self.usb_reset_on = saved["usb_reset"]
        for name in saved.get("off") or []:
            if name in self.rules:
                self.rules[name].enabled = False

    def _save_state(self) -> None:
        if not self.state_file:
            return
        state = {
            "recover": self.recover_on,
            "rules": self.rules_on,
            "off": sorted(n for n, r in self.rules.items() if not r.enabled),
        }
        if self.usb_reset_on is not None:
            state["usb_reset"] = self.usb_reset_on
        what = "the switches are not saved, a restart brings the old ones back"
        with faults.guard(self.manager, "autopilot switches", what):
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(state))
            fileio.replace(tmp, self.state_file)

    def _note(self, text: str, **extra) -> None:
        self.log.append({"time": self.clock(), "event": text, **extra})

    # -- controls ------------------------------------------------------------
    @property
    def usb_resets(self) -> int:
        """How often a radio's USB may be reset without a person, 0 = never."""
        if self.usb_reset_on is None:
            return self.settings.usb_reset
        return (self.settings.usb_reset or USB_RESETS) if self.usb_reset_on else 0

    def set(
        self,
        recover: bool | None = None,
        rules: bool | None = None,
        usb_reset: bool | None = None,
    ) -> None:
        with self._lock:
            if usb_reset is not None and usb_reset != bool(self.usb_resets):
                self.usb_reset_on = usb_reset
                self._note(f"USB resets switched {'on' if usb_reset else 'off'}")
            if recover is not None and recover != self.recover_on:
                self.recover_on = recover
                self._note(f"recovery switched {'on' if recover else 'off'}")
                if not recover:
                    self.recovering.clear()
                    self._spent.clear()
            if rules is not None and rules != self.rules_on:
                self.rules_on = rules
                self._note(f"rules switched {'on' if rules else 'off'}")
            self._save_state()
        self._wake.set()

    def enable_rule(self, name: str, enabled: bool) -> None:
        with self._lock:
            rule = self.rules[name]  # KeyError: unknown
            if rule.enabled != enabled:
                rule.enabled = enabled
                self._note(f"rule {name} {'enabled' if enabled else 'disabled'}")
                self._save_state()

    def retry_now(self, station: str) -> None:
        with self._lock:
            rec = self.recovering[station]  # KeyError: not recovering
            rec.next_at = 0.0
            rec.starts = rec.extra = 0  # a person acted: all tries again
            rec.gave_up = False
        self._wake.set()

    def radio_back(self, device: str) -> None:
        """A radio was plugged in again, or answers again: do not wait for the next try."""
        now = self.clock()
        with self._lock:
            waiting = [
                r for r in self.recovering.values() if r.device == device and r.restarted_at is None
            ]
            last = self._back.get(device)
            if not waiting or (last is not None and now - last < BACK_EVERY):
                return  # it comes and goes: the growing waits stand
            self._back[device] = now
            for rec in waiting:
                if rec.gave_up:
                    if rec.extra >= EXTRA_TRIES:
                        continue
                    rec.extra += 1
                    rec.gave_up = False
                rec.next_at = now
        self._wake.set()

    # -- recovery ------------------------------------------------------------
    def _scheduled_devices(self) -> set[str]:
        sch = getattr(self.manager, "scheduler", None)
        if sch is None:
            return set()
        return {r.device for r in sch.held()}

    def _candidates(self) -> dict[str, tuple[str, str]]:
        """station -> (device, why) for every station recovery should start."""
        m = self.manager
        jobs = m.supervisor.jobs()
        busy = {j.device for j in jobs.values()
                if j.state in ("starting", "running", "restarting", "held", "stopping")}  # fmt: skip
        out: dict[str, tuple[str, str]] = {}
        stopped = getattr(m, "stopped", set())
        freed = getattr(m, "freed", set())
        scheduled = self._scheduled_devices()
        for name, job in jobs.items():
            st = m.station(name)
            if (
                st is None
                or st.manual_only
                or job.state != "failed"
                or not job.restart
                or job.missing
            ):
                continue
            if name in stopped or st.device in freed or job.device in busy:
                continue
            if st.device in scheduled:
                continue  # its run tries again, or gives the radio back
            tail = list(job.log)[-1:] or ["no output"]
            out[name] = (st.device, f"failed: {tail[0]}")
        claimed = {d for d, _ in out.values()} | set(self.runs) | scheduled

        def free(name: str, dev: str) -> bool:
            r = m.resolved.get(dev)
            runs = r is not None and r.device is not None and r.device.key in busy
            return not (name in stopped or dev in freed or dev in claimed or runs)

        for name in sorted(getattr(m, "owed", ())):
            st = m.station(name)
            if st is not None and not st.manual_only and free(name, st.device):
                out[name] = (st.device, "made room, and its radio was away afterwards")
                claimed.add(st.device)
        for dev in m.config.devices:
            st = m.config.autostart_station(dev)
            if st is None or st.name not in m.boot_stations:
                continue
            if st.name in jobs or not free(st.name, dev):
                continue
            out[st.name] = (dev, "start at boot: not running (radio missing at boot?)")
        return out

    def recover(self) -> list[str]:
        """One recovery pass; returns the stations started."""
        now = self.clock()
        with self._lock:
            if not self.recover_on:
                return []
            cands = self._candidates()
            # A station on the air long enough is recovered; one no longer
            # wanted (stopped by hand, removed) is forgotten.
            for name, rec in list(self.recovering.items()):
                if name in cands:
                    if rec.restarted_at is not None:  # it failed again
                        rec.restarted_at = None
                        rec.reason = cands[name][1]
                        self._next(rec)
                    continue
                job = self.manager.supervisor.get(name)
                ok = job is not None and job.state in ("running", "held")
                if ok and rec.restarted_at is not None and now - rec.restarted_at < RECOVERED_AFTER:
                    continue
                del self.recovering[name]
                if ok:
                    if rec.restarted_at is not None:
                        self._spent[name] = rec
                    self._note(f"{name} recovered after {rec.attempts} tries", station=name)
                    self.manager.publish(
                        "sdrbox", {"event": "recovered", "station": name, "tries": rec.attempts}
                    )
            for name, (dev, why) in cands.items():
                if name in self.recovering:
                    continue
                rec = Recovery(name, dev, why, next_at=now + self.settings.retry[0])
                self.recovering[name] = rec
                before = self._spent.pop(name, None)
                if before and now - (before.restarted_at or 0) < WELL_AFTER:
                    rec.attempts, rec.starts = before.attempts, before.starts
                    rec.extra = before.extra
                    self._note(f"{name} {why}; it ran for less than {WELL_AFTER / 60:g} min")
                    self._next(rec)
                    continue
                self._note(f"{name} {why}; first try in {self.settings.retry[0]:g} s")
            closed = self._closed()  # a try would be wasted there
            due = [r for r in self.recovering.values()
                   if r.restarted_at is None and not r.gave_up and r.next_at <= now
                   and r.device not in closed]  # fmt: skip
        if not due:
            return []
        with automation_session(self.manager) as tx:
            if tx is not None:
                return []  # no USB probes, starts or backoff changes during TX
            return self._retry_due(due)

    def _retry_due(self, due: list[Recovery]) -> list[str]:
        started: list[str] = []
        # Look at the bus only when something is due (issue 117: probing opens radios).
        with contextlib.suppress(Exception):
            self.manager.refresh()
        for rec in due:
            with self._lock:
                if self.recovering.get(rec.station) is not rec or not self.recover_on:
                    continue
                if rec.station not in self._candidates():
                    continue
                rec.attempts += 1
            try:
                with origin.by("recovery"):
                    started_it = self.manager.recover_station(rec.station, rec.device)
                if not started_it:
                    with self._lock:
                        if self.recovering.get(rec.station) is rec:
                            del self.recovering[rec.station]
                    continue
            except Exception as exc:
                self._note(f"{rec.station}: try {rec.attempts} failed: {exc}", station=rec.station)
                there = self.manager.resolved.get(rec.device)
                with self._lock:
                    rec.last_error = str(exc)
                    if there is not None and there.device is not None:
                        rec.starts += 1
                    self._next(rec)
                continue
            with self._lock:
                rec.starts += 1
                rec.restarted_at = self.clock()
                rec.last_error = None
            started.append(rec.station)
            self._note(f"{rec.station} started again (try {rec.attempts})", station=rec.station)
        return started

    def _closed(self) -> set[str]:
        """Radios that do not answer, or that another program has open (refwatch.py)."""
        return {*getattr(self.manager, "silent", ()), *getattr(self.manager, "holders", ())}

    def _next(self, rec: Recovery) -> None:
        """After a try that did not last: when the next one is, or that there is none."""
        if rec.starts < self.settings.tries + rec.extra:
            rec.next_at = self.clock() + self._wait(rec.attempts)
            return
        rec.gave_up = True
        self._note(f"{rec.station}: gave up after {rec.starts} tries", station=rec.station)
        self.manager.publish(
            "sdrbox", {"event": "recovery-gave-up", "station": rec.station, "tries": rec.starts}
        )
        due = getattr(self.manager, "health_due", None)
        if due is not None:
            due.set()  # one alert, now

    def _wait(self, attempts: int) -> float:
        retry = self.settings.retry
        return retry[min(attempts, len(retry) - 1)]

    def health(self) -> list:
        from .health import Result

        closed = self._closed()  # their own row says what is wrong
        with self._lock:
            recs = [
                r
                for r in self.recovering.values()
                if r.attempts and r.restarted_at is None and (r.gave_up or r.device not in closed)
            ]
        out = []
        for r in recs:
            why = r.last_error or r.reason
            if r.gave_up:
                text = f"{r.station}: gave up after {r.starts} tries, Try now or Start begins again"
                out.append(Result(r.device, "recovery", "FAIL", f"{text}: {why}"))
                continue
            wait = max(0, round(r.next_at - self.clock()))
            out.append(
                Result(
                    r.device,
                    "recovery",
                    "WARN",
                    f"{r.station}: {r.attempts} tries failed, next in {wait} s: {why}",
                )
            )
        return out

    # -- rules ---------------------------------------------------------------
    def on_decoded(self, item: dict) -> None:
        """Called for every decode (the supervisor's reader thread): be quick."""
        if not self.rules_on or not self.rules or item.get("station") == "sdrbox":
            return
        for rule in list(self.rules.values()):
            if not rule.enabled:
                continue
            try:
                hit = rule.matches(item)
            except Exception:
                hit = False
            if not hit:
                continue
            who = str((item.get("meta") or {}).get("ident") or item.get("station"))
            key = (rule.name, who)
            with self._lock:
                # Readers can finish matching in a different order than they started.
                # Timestamp the decision under the same lock as the cooldown update.
                now = self.clock()
                last = self._cool.get(key)
                if rule.cooldown > 0 and last is not None and now - last < rule.cooldown:
                    continue
                self._cool[key] = now
                self._cool.move_to_end(key)
                while len(self._cool) > MAX_COOLDOWN_KEYS:
                    self._cool.popitem(last=False)
                self._fire(rule, item, now)

    def _fire(self, rule: Rule, item: dict, now: float) -> None:
        f = self.fires.setdefault(rule.name, {"count": 0, "last": None, "result": None})
        f["count"] += 1
        f["last"] = now
        results = []
        who = (item.get("meta") or {}).get("ident") or "?"
        text = render(rule.alert, rule.name, item) if rule.alert else ""
        if emit := getattr(self.manager, "emit", None):
            emit("rule", rule=rule.name, station=item.get("station"), ident=who, text=text)
        if rule.alert:
            results.append(self._queue_alert(rule, text))
        if rule.start:
            if len(self._pending) == self._pending.maxlen:
                results.append("start dropped: too many waiting")
            else:
                self._pending.append((rule, item.get("station")))
                results.append(f"start {rule.start} queued")
                self._wake.set()
        f["result"] = "; ".join(results) or "logged"
        self._note(f"rule {rule.name}: {item.get('station')} heard {who}: {f['result']}",
                   rule=rule.name)  # fmt: skip

    def _queue_alert(self, rule: Rule, text: str) -> str:
        if self.alerts is None:
            return "alert not sent: no alerts: section"
        if getattr(getattr(self.manager, "settings", None), "demo", False):
            return "alert not sent (demo)"
        try:
            self._alerts_q.put_nowait((rule.name, text))
        except queue.Full:
            self.dropped_alerts += 1
            return "alert dropped: queue full"
        return "alert queued"

    def _send_alerts(self) -> None:
        from . import alerts as alerts_mod

        send = self.sender or alerts_mod.send
        outbox = alerts_mod.Outbox(self.alerts, send)
        while not self._stop.is_set():
            try:
                name, text = self._alerts_q.get(timeout=1.0)
            except queue.Empty:
                outbox.again()
                continue
            now = self.clock()
            while self._sent and now - self._sent[0] > 3600:
                self._sent.popleft()
            if len(self._sent) >= ALERTS_PER_HOUR:
                self.dropped_alerts += 1
                self._note(f"rule {name}: alert dropped, {ALERTS_PER_HOUR} per hour sent")
                continue
            self._sent.append(now)
            try:
                res = outbox.send(f"sdrbox rule {name}", text, "high")
            except Exception as exc:  # never let one bad target stop the sender
                res = {"error": str(exc)}
            bad = {k: v for k, v in res.items() if v != "ok"}
            with self._lock:
                f = self.fires.get(name)
                if f is not None:
                    f["result"] = f"alert: {bad}" if bad else "alert sent"

    def _run_starts(self) -> None:
        while self._pending:
            try:
                rule, heard_on = self._pending.popleft()
            except IndexError:
                return
            self._start_for(rule, heard_on)

    def _active(self, device: str) -> str | None:
        m = self.manager
        try:
            jobs = m.supervisor.active_on(m.device_key(device))
        except Exception:
            return None
        return jobs[0].name if jobs else None

    def _start_for(self, rule: Rule, heard_on: str | None) -> None:
        with automation_session(self.manager) as tx:
            if tx is not None:
                self.fires.get(rule.name, {})["result"] = "TX guard active, start skipped"
                return
            self._start_rule(rule, heard_on)

    def _start_rule(self, rule: Rule, heard_on: str | None) -> None:
        m = self.manager
        st = m.config.stations.get(rule.start or "")
        f = self.fires.get(rule.name, {})
        if st is None:
            f["result"] = f"no station {rule.start!r}"
            return
        now = self.clock()
        with self._lock:
            run = self.runs.get(st.device)
        if run is not None:
            if run.station == st.name:
                run.until = max(run.until, now + rule.run_for)
                f["result"] = (
                    f"{st.name} kept on until {time.strftime('%H:%M', time.localtime(run.until))}"
                )
                return
            f["result"] = f"{st.device} busy with rule {run.rule}"
            return
        if st.device in self._scheduled_devices():
            f["result"] = f"{st.device} busy with a schedule"
            return
        current = self._active(st.device)
        auto = m.config.autostart_station(st.device)
        if current == st.name:
            f["result"] = f"{st.name} already running"
            return
        if current and not rule.preempt and (auto is None or current != auto.name):
            f["result"] = f"{st.device} busy with {current} (set preempt: true to take it)"
            return
        if heard_on == current and heard_on is not None and not rule.preempt:
            f["result"] = f"{st.device} is the radio that heard it (set preempt: true)"
            return
        try:
            with origin.by("rule", rule.name):
                m.start_station(st.name)
        except Exception as exc:
            f["result"] = f"could not start {st.name}: {exc}"
            self._note(f"rule {rule.name}: could not start {st.name}: {exc}", rule=rule.name)
            return
        with self._lock:
            self.runs[st.device] = RuleRun(rule.name, st.name, st.device, now + rule.run_for,
                                           current)  # fmt: skip
        f["result"] = f"started {st.name} for {rule.run_for / 60:g} min"
        pre = f", pausing {current}" if current else ""
        self._note(f"rule {rule.name}: started {st.name} on {st.device}{pre}", rule=rule.name)

    def finish_runs(self) -> None:
        now = self.clock()
        with self._lock:
            ended = [r for r in self.runs.values() if r.until <= now]
            for r in ended:
                del self.runs[r.device]
        for r in ended:
            sch = getattr(self.manager, "scheduler", None)
            if sch is not None and sch.hand_over(r.device, r.station, r.previous):
                self._note(f"rule {r.rule}: its time ended while a planned run has {r.device}")
                continue
            result = self.manager.finish_timed(r.station, r.device, r.previous)
            self._note(f"rule {r.rule}: {result}")

    # -- loop ------------------------------------------------------------------
    def clock_was_set(self) -> None:
        """Move what waits along when somebody or a time server set the clock, so that
        "in five minutes" stays five minutes (clocks.py)."""
        with self._lock:
            by = self._set.moved()
            if not by:
                return
            for rec in (*self.recovering.values(), *self._spent.values()):
                rec.next_at += by
                if rec.restarted_at is not None:
                    rec.restarted_at += by
            for run in self.runs.values():
                run.until += by
            for times in (self._cool, self._back):
                for key in times:
                    times[key] += by
            self._sent = deque(t + by for t in self._sent)
            self._note(f"the clock was set by {by:+.0f} s, waiting times move along")

    def tick(self) -> None:
        self.clock_was_set()
        self._run_starts()
        self.finish_runs()
        self.recover()

    def _loop(self) -> None:
        while not self._stop.is_set():
            # One step that fails does not stand in the way of the next one.
            for step in (self.clock_was_set, self._run_starts, self.finish_runs, self.recover):
                with faults.guard(self.manager, f"autopilot {step.__name__.strip('_')}"):
                    step()
            self._wake.wait(TICK)
            self._wake.clear()

    def start(self) -> None:
        if self._threads:
            return
        for target, name in ((self._loop, "autopilot"), (self._send_alerts, "autopilot-alerts")):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        for t in self._threads:
            t.join(3)

    # -- views -----------------------------------------------------------------
    def status(self) -> dict:
        closed = self._closed()
        with self._lock:
            return {
                "recover": self.recover_on,
                "tries": self.settings.tries,
                "usb_reset": self.usb_resets,
                "rules_on": self.rules_on,
                "recovering": [
                    {**r.to_dict(), "waits": r.device in closed} for r in self.recovering.values()
                ],
                "runs": [r.to_dict() for r in self.runs.values()],
                "rules": [
                    {
                        "name": r.name,
                        "enabled": r.enabled,
                        "actions": r.actions(),
                        **self.fires.get(r.name, {}),
                    }
                    for r in self.rules.values()
                ],
                "alerts": self.alerts is not None,
                "dropped_alerts": self.dropped_alerts,
            }

    def view(self) -> dict:
        with self._lock:
            log = list(self.log)[-50:]
        return {**self.status(), "log": log}


class AutopilotExtension(Extension):
    name = "autopilot"
    script = "autopilot.js"
    page = "home"

    def __init__(self, pilot: Autopilot):
        self.pilot = pilot

    def attach(self, manager: Any) -> None:
        manager.autopilot = self.pilot
        manager.subscribe("decoded", self.pilot.on_decoded)
        manager.subscribe("reloaded", self._reloaded)
        checks = getattr(manager, "health_checks", None)
        if checks is not None:
            checks.append(self.pilot.health)

    def _reloaded(self, config: Any) -> None:
        # Station edits from the dashboard: rules may name other stations now.
        p = self.pilot
        try:
            rules = parse_rules(config.sections.get("rules"), config.stations)
            settings = parse_settings(config.sections.get("autopilot"))
        except RuleError as exc:
            p._note(f"rules not reloaded: {exc}")
            return
        with p._lock:
            off = {n for n, r in p.rules.items() if not r.enabled}
            for r in rules:
                if r.name in off:
                    r.enabled = False
            p.rules = {r.name: r for r in rules}
            p.fires = {r.name: p.fires.get(r.name, {"count": 0, "last": None, "result": None})
                       for r in rules}  # fmt: skip
            p.settings = settings

    def start(self) -> None:
        self.pilot.start()

    def stop(self) -> None:
        self.pilot.stop()

    def status(self) -> dict:
        return self.pilot.status()

    def routes(self, app: Any) -> None:
        from fastapi import Body, HTTPException

        p = self.pilot

        @app.get("/api/autopilot")
        def view():
            return p.view()

        def flag(data: Any, key: str) -> bool | None:
            if not isinstance(data, dict):
                raise HTTPException(400, "send a JSON object")
            v = data.get(key)
            if v is not None and not isinstance(v, bool):
                raise HTTPException(400, f"{key}: true or false")
            return v

        @app.post("/api/autopilot")
        def switch(data: Any = Body(default=None)):  # noqa: B008
            p.set(
                recover=flag(data, "recover"),
                rules=flag(data, "rules"),
                usb_reset=flag(data, "usb_reset"),
            )
            return p.status()

        @app.post("/api/autopilot/rules/{name}")
        def rule(name: str, data: Any = Body(default=None)):  # noqa: B008
            enabled = flag(data, "enabled")
            if enabled is None:
                raise HTTPException(400, "enabled: true or false")
            try:
                p.enable_rule(name, enabled)
            except KeyError:
                raise HTTPException(404, f"unknown rule {name!r}") from None
            return p.status()

        @app.post("/api/autopilot/recover/{station:path}")
        def retry(station: str):
            try:
                p.retry_now(station)
            except KeyError:
                raise HTTPException(404, f"{station!r} is not waiting for recovery") from None
            return p.status()


def make_extension(args, config, manager) -> AutopilotExtension:
    from . import alerts

    sections = getattr(config, "sections", None) or {}
    try:
        settings = parse_settings(sections.get("autopilot"))
        rules = parse_rules(sections.get("rules"), config.stations)
        alert_settings = alerts.parse(sections.get("alerts"))
        if alert_settings is not None and not alert_settings.targets:
            alert_settings = None  # a sign of life alone tells nobody anything
    except (RuleError, alerts.AlertError) as exc:
        raise SystemExit(f"error: {exc}") from None
    state = getattr(args, "autopilot_state", None)
    demo = getattr(getattr(manager, "settings", None), "demo", False)
    if state is None and not demo:
        state = STATE_FILE
    pilot = Autopilot(
        manager,
        settings,
        rules,
        alert_settings,
        state_file=native(state) if state else None,
    )
    return AutopilotExtension(pilot)


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--autopilot-state",
        help=f"where the dashboard's automation switches are kept (default {STATE_FILE})",
    )
