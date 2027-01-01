"""A beacon: one armed signal, sent again at set minutes until its time is up.

It starts like every transmission of the TX page (txconsole.py): a request is
armed, checked against the licence and confirmed with the callsign. The beacon
then repeats that request, and nothing else. Off until the stations file says

    tx_console:
      beacon:
        hours: 2          # longest run while you are at the station (0.5 to 4)
        unattended: "OFCOM notification of 20 January 2027"   # see below

Before every transmission the whole request is checked again as if it were
new: TX switch, token, callsign, band limits, gain ceiling, the radio. A
recording, a scheduled run or another transmission goes first; that slot is
left out and not made up. With `listen`, a receiver of this box checks the
channel first, and the beacon waits for a free one. The beacon ends when its time is up, with Stop, when
sdrbox stops, when a check refuses it, or after GIVE_UP failures in a row. It
is never started again by itself, not after a restart either.

Nobody answers for a beacon at the moment it sends, so it keeps off the calling
and emergency frequencies of the country the box stands in (`sdrdsp tx-bands`
names them). That too is checked when arming and before every transmission, and
without the list there is no beacon.

An unattended station needs a notification or a permit in most countries, in
Switzerland a notification to OFCOM, before it goes on air. sdrbox cannot know whether that was done, so `unattended:` holds what
the owner writes about it, and it goes into the audit log with each such run.
Only then may a beacon run without `present`, for days and with daily hours.
"""

from __future__ import annotations

import math
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .config import ConfigError

EVERY = (2, 5, 10, 15, 20, 30, 60, 120, 180, 360, 720, 1440)  # minutes; each divides a day
SHORTEST = {"cw": 2, "aprs": 10}  # the modes a beacon can send, with their shortest period
DUTY = 0.25  # most of the time a beacon may be on air
HOURS = (0.5, 4.0)  # what `hours:` may be
MAX_DAYS = 30.0
LATE = 30.0  # seconds after its minute that a transmission may still start
GIVE_UP = 3  # failures in a row
POLL = 0.5

CHANNELS_MAX = 1024  # rows of `sdrdsp tx-bands` channels: two or three countries at a border
KINDS = {  # sdrdsp/countries: amateur radio's own, and those of other services
    "calling": "a calling frequency",
    "emergency": "an emergency frequency",
    "distress": "a distress frequency of another service",
}

monotonic = time.monotonic


def local(t: float) -> datetime:
    return datetime.fromtimestamp(t)


@dataclass(frozen=True)
class BeaconConfig:
    hours: float = 2.0
    unattended: str = ""


def parse_section(raw: Any) -> BeaconConfig | None:
    """tx_console: beacon. None is off."""
    if raw is None or raw is False:
        return None
    if raw is True:
        return BeaconConfig()
    if not isinstance(raw, dict):
        raise ConfigError("tx_console: beacon: expected a mapping (hours, unattended)")
    if unknown := set(raw) - {"hours", "unattended"}:
        raise ConfigError(
            f"tx_console: beacon: unknown keys {', '.join(sorted(map(str, unknown)))}"
        )
    hours = _number(raw.get("hours", 2.0))
    if hours is None or not HOURS[0] <= hours <= HOURS[1]:
        raise ConfigError(f"tx_console: beacon: hours must be {HOURS[0]:g}..{HOURS[1]:g}")
    note = raw.get("unattended")
    if note is None or note is False:
        return BeaconConfig(hours)
    text = "" if note is True else str(note).strip()
    if not text or len(text) > 200 or not text.isprintable():
        raise ConfigError(
            "tx_console: beacon: unattended takes the reference or the date of your "
            "notification to the regulator (OFCOM in Switzerland), one line of text"
        )
    return BeaconConfig(hours, text)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


# -- the minutes ----------------------------------------------------------------


def next_slot(
    now: float,
    every: int,
    minute: int,
    window: tuple[int, int] | None,
    at: Callable[[float], datetime],
) -> float | None:
    """The first slot from now on: every N minutes counted from midnight UTC, as
    stations that take turns count them. `window` is in minutes of the local day."""
    period, offset = every * 60, minute * 60
    slot = math.ceil((now - offset) / period) * period + offset
    if window is None:
        return float(slot)
    begin, end = window
    for _ in range(2 * 1440 // every + 2):
        when = at(slot)
        m = when.hour * 60 + when.minute
        if (begin <= m < end) if begin < end else (m >= begin or m < end):
            return float(slot)
        slot += period
    return None


@dataclass(frozen=True)
class Plan:
    every: int
    minute: int
    seconds: float  # how long the whole run may last
    window: tuple[int, int] | None = None
    unattended: str = ""
    listen: str = ""  # the radio that checks the channel first


class Refused(ValueError):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def _clock_minutes(value: Any) -> int:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(value).strip())
    if not m:
        raise Refused("daily hours: write HH:MM, for example 08:00")
    return int(m[1]) * 60 + int(m[2])


def parse_plan(body: Any, conf: BeaconConfig | None, request: dict, seconds: float) -> Plan:
    """The repeat of an armed request that takes `seconds` to send."""
    if conf is None:
        raise Refused(
            "beacons are off: tx_console: beacon: in the stations file allows them (docs/transmit.md)",
            403,
        )
    if not isinstance(body, dict):
        raise Refused('beacon: expected {"every": minutes, ...}', 400)
    mode = request["mode"]
    if mode not in SHORTEST:
        raise Refused(f"a beacon sends {', '.join(SHORTEST)}, not {mode}")
    if request.get("amp"):
        raise Refused("the HackRF amplifier stays off in a beacon")
    every, minute = body.get("every"), body.get("minute", 0)
    if type(every) is not int or every not in EVERY:
        raise Refused(f"every: one of {', '.join(map(str, EVERY))} minutes")
    if every < SHORTEST[mode]:
        raise Refused(f"{mode}: every {SHORTEST[mode]} minutes at most, the channel is shared")
    if type(minute) is not int or not 0 <= minute < every:
        raise Refused(f"minute: 0 to {every - 1}")
    if seconds > DUTY * every * 60:
        raise Refused(
            f"it takes {seconds:.0f} s to send: a beacon may be on air a quarter of the time "
            "at most, so send it less often or make it shorter"
        )
    listen = body.get("listen") or ""
    if not isinstance(listen, str):
        raise Refused(f"{listen!r} is not a receiver of this box")
    if body.get("unattended") is True:
        if not conf.unattended:
            raise Refused(
                "unattended: do what your regulator asks for first (in Switzerland a notification "
                "to OFCOM), then write the reference into tx_console: beacon: unattended "
                "(docs/transmit.md)",
                403,
            )
        days = _number(body.get("days", 1))
        if days is None or not 0 < days <= MAX_DAYS:
            raise Refused(f"days: up to {MAX_DAYS:g} days")
        begin, end, window = body.get("from"), body.get("to"), None
        if begin or end:
            if not (begin and end):
                raise Refused("daily hours: give both, from and to")
            window = (_clock_minutes(begin), _clock_minutes(end))
            if window[0] == window[1]:
                raise Refused("daily hours: from and to must differ")
        return Plan(every, minute, days * 86400, window, conf.unattended, listen)
    if body.get("present") is not True:
        raise Refused("confirm that you stay at the station while the beacon runs")
    hours = _number(body.get("hours", conf.hours))
    if hours is None or not 0 < hours <= conf.hours:
        raise Refused(f"hours: up to {conf.hours:g} hours for each confirmation")
    return Plan(every, minute, hours * 3600, listen=listen)


# -- calling and emergency frequencies -------------------------------------------


def parse_channels(rows: Any) -> list[dict] | None:
    """The channels that `sdrdsp tx-bands` names; None when one of them is not
    sound or there are none: a beacon must not take that for "all clear"."""
    if not isinstance(rows, list) or not 1 <= len(rows) <= CHANNELS_MAX:
        return None
    for row in rows:
        if not isinstance(row, dict) or str(row.get("kind")) not in KINDS:
            return None
        low, freq, high = (row.get(k) for k in ("low", "freq", "high"))
        if any(type(x) is not int for x in (low, freq, high)) or not 0 < low <= freq <= high:
            return None
        for text in (row.get("name"), row.get("country")):
            if not isinstance(text, str) or not text.isprintable() or not 0 < len(text) <= 200:
                return None
    return rows


def on_channel(
    channels: list[dict], kinds: tuple[str, ...], freq: float, width: float, lo: float | None
) -> str | None:
    """Which channel a signal falls on, in words, of the first of these kinds that
    has one. The radio's own carrier (LO) leaks, so it counts too."""
    rows = [r for kind in kinds for r in channels if r["kind"] == kind]
    for r in rows:
        if freq - width / 2 < r["high"] and r["low"] < freq + width / 2:
            return _words(r)
    for r in rows:
        if lo is not None and r["low"] <= lo <= r["high"]:
            return f"the radio's own carrier (LO) at {_mhz(lo)} would go out there: {_words(r)}"
    return None


def _mhz(hz: float) -> str:
    return f"{hz / 1e6:.10g} MHz"


def _words(row: dict) -> str:
    return f"{_mhz(row['freq'])} is {KINDS[row['kind']]} in {row['country']} ({row['name']})"


# -- the run --------------------------------------------------------------------


class Beacon:
    """Repeats one request on a TxConsole, which does the sending and the checks."""

    def __init__(self, console: Any, request: dict, plan: Plan):
        self.console, self.request, self.plan = console, request, plan
        self.id = secrets.token_hex(8)
        self.started = console.clock()
        self.until = self.started + plan.seconds
        # The same limit on the monotonic clock: a wall clock that steps back
        # must not make the run longer.
        self.deadline = monotonic() + plan.seconds
        self.next = self._slot(self.started)
        if self.next is None or self.next >= self.until:
            raise Refused("no transmission falls into this run before it ends")
        self.on = True
        self.by: Any = None  # the person who answers for it (txconsole.Sender)
        self.ended_why = ""
        self.broken = False  # ended by a fault, not by a person or the clock
        self.sent = self.failed = self.skipped = 0
        self.last_skip = ""
        self._row = 0  # failures in a row
        self._tx: Any = None  # the last transmission, until its result is counted
        self._wake = threading.Event()

    def _slot(self, now: float) -> float | None:
        p = self.plan
        return next_slot(now, p.every, p.minute, p.window, local)

    def start(self) -> None:
        threading.Thread(target=self.run, name="tx-beacon", daemon=True).start()

    def run(self) -> None:
        while self.on:
            try:
                self.step()
            except Exception as exc:  # whatever it is, a beacon that is unsure stops
                self.end(f"stopped by an error: {exc}"[:300], broken=True)
            self._wake.wait(POLL)

    def step(self) -> None:
        """Send if it is time to. Called twice a second."""
        if not self.on:
            return
        self._count()
        now = self.console.clock()
        if self._tx is None and not self.console.still_may(self.by):
            self.end("who started it may not transmit any more")
            return
        if self._row >= GIVE_UP:
            self.end(f"the transmission failed {GIVE_UP} times in a row", broken=True)
        elif self._tx is not None:
            pass  # on air: the console ends it in time, and its result counts
        elif now >= self.until or monotonic() >= self.deadline:
            self.end("its time is up")
        elif self.next is not None and now >= self.next:
            due = self.next
            # Strictly later, also when the clock stepped back meanwhile.
            self.next = self._slot(max(now, due) + 1)
            if now - due > LATE:
                self._skip(f"{now - due:.0f} s late: the computer slept or was busy")
            else:
                self._send(due)
            if self.on and (self.next is None or self.next >= self.until) and self._tx is None:
                self.end("its time is up")

    def _count(self) -> None:
        with self.console._lock:  # Stop counts from another thread
            tx = self._tx
            if tx is None or tx.ended is None:
                return
            self._tx = None
            if tx.exit_code == 0 and not tx.stop_reason:
                self.sent, self._row = self.sent + 1, 0
            else:
                self.failed, self._row = self.failed + 1, self._row + 1

    def _send(self, due: float) -> None:
        from .txconsole import ConsoleError

        try:
            self._tx = self.console.beacon_fire(self, due)
        except ConsoleError as exc:
            if exc.status in (400, 403, 422):  # a check refuses it: the next one would too
                # 403: switched off on purpose, or the box is not where it was
                self.end(str(exc), broken=exc.status != 403 or bool(self.console.gps_refused))
            elif exc.status in (409, 429):  # something else goes first
                self._skip(str(exc))
            else:
                self.failed, self._row = self.failed + 1, self._row + 1
                self._skip(str(exc), count=False)

    def _skip(self, why: str, count: bool = True) -> None:
        self.skipped += count
        self.last_skip = why
        self.console.beacon_note("beacon-skipped", self, reason=why)

    def wait(self, due: float) -> bool:
        """Before listening once more for the turn of `due`: is there still time?"""
        self._wake.wait(POLL)
        now = self.console.clock()
        return self.on and now - due <= LATE and now < self.until

    def end(self, why: str, *, broken: bool = False) -> None:
        with self.console._lock:
            if not self.on:
                return
            self.on, self.ended_why, self.broken = False, why, broken
        self._wake.set()
        self._count()
        self.console.beacon_note(
            "beacon-ended", self, reason=why, sent=self.sent, failed=self.failed,
            skipped=self.skipped,
        )  # fmt: skip

    def view(self) -> dict:
        r, p = self.request, self.plan
        hhmm = [f"{m // 60:02d}:{m % 60:02d}" for m in p.window or ()]
        return {
            "on": self.on,
            "device": r["device"],
            "by": self.by.name if self.by else None,
            "freq": r["freq"],
            "mode": r["mode"],
            "every": p.every,
            "minute": p.minute,
            "window": hhmm or None,
            "unattended": p.unattended or None,
            "listen": p.listen or None,
            "started": self.started,
            "until": self.until,
            "next": self.next if self.on else None,
            "sent": self.sent,
            "failed": self.failed,
            "skipped": self.skipped,
            "last_skip": self.last_skip,
            "ended_why": self.ended_why,
        }

    def health(self) -> list:
        """For the health check and the alerts, until the next beacon starts."""
        from .health import Result

        if self.on or not self.broken:
            return []
        return [Result(self.request["device"], "beacon", "WARN", f"ended: {self.ended_why}")]


def rules(conf: BeaconConfig | None) -> dict:
    """What the page offers."""
    return {
        "on": conf is not None,
        "every": {m: [e for e in EVERY if e >= low] for m, low in SHORTEST.items()},
        "hours": conf.hours if conf else 0,
        "days": MAX_DAYS,
        "unattended": bool(conf and conf.unattended),
    }
