"""Who gets which radio, and when: one view, bookings, and what is in the way.

The scheduler (scheduler.py) decides who gets a radio. This module lets people
book one ("for airspy_rx by hand, 21:00 to 21:30"), hands the bookings to the
scheduler as runs above all others, and puts together what the dashboard's panel
and `sdrbox plan` show: who has each radio, what is planned, what is left out and
by which rule, and what will go wrong if nobody does something. docs/radio-plan.md
has the rules in words.

The view only shows and warns. It opens no radio: whether another program has one
open comes from what the USB bus says (`usb_user`).
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
import time
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import doctor, faults, fileio, firmware, origin
from .extensions import Extension
from .inventory import SYSFS_USB
from .manager import RadioKept, StationError
from .paths import native
from .scheduler import BOOKED, Run, Scheduler, SchedulerExtension
from .txguard import automation_session

STATE_FILE = "/var/lib/sdrbox/radioplan.json"
MAX_BOOKINGS = 50
LONGEST = timedelta(days=7)  # of one booking
FARTHEST = timedelta(days=30)  # from now to its start
LOOK_AHEAD = timedelta(hours=72)  # what a booking leaves out is looked up this far
MAX_NOTE = 80
MAX_RUNS = 40  # of one radio in the view
MAX_LOG = 200
LOG_SHOWN = 50
MERGE = 5.0  # seconds between a stop and the start that caused it
LIVE = ("starting", "running", "restarting", "held", "stopping")
LENT = "booked@"  # the station that keeps a radio for a program outside

RULES = (
    "A transmission comes first: it pauses what would hear it, and nothing starts until it ends.",
    "Then what a person booked.",
    "Then a satellite pass that somebody chose by hand.",
    "Then planned runs: the higher priority wins, and with the same priority the one that "
    "starts first. A run that has begun is not interrupted by a later one.",
    "Then rules that start a station when something is heard. They take a radio only when it is "
    "idle or runs its start-at-boot station, unless the rule says preempt.",
    "Everything else lends its radio to those above, and gets it back afterwards.",
)

# USB ids of the radios, by SoapySDR driver.
USB_IDS = {
    **{ids: "rtlsdr" for ids, (name, _) in doctor.SDR_USB.items() if name == "RTL-SDR"},
    **firmware.USB_IDS,
    ("03eb", "800c"): "airspyhf",
    **{ids: "sdrplay" for ids in doctor.SDR_USB if ids[0] == "1df7"},
}


class PlanError(ValueError):
    """A booking that cannot be: the message says why."""


def usb_user(r: Any, root: Path = SYSFS_USB) -> str:
    """The program that has a radio open, as far as the USB bus tells ('' for none).

    Linux only, and without opening the radio. The name of the program needs the
    right to look at it: without that it is "a program"."""
    if r is None or r.device is None or r.device.remote:
        return ""
    found = []
    with contextlib.suppress(OSError):
        for d in sorted(root.iterdir()):
            try:
                ids = (d / "idVendor").read_text().strip(), (d / "idProduct").read_text().strip()
            except OSError:
                continue
            if USB_IDS.get(ids) == r.device.driver:
                found.append(d)
    serial = r.device.serial.lower()
    mine = [d for d in found if serial and serial in firmware._read(d / "serial").lower()]
    if len(mine or found) != 1:
        return ""  # none, or several that look alike
    (dev,) = mine or found
    if doctor.usb_holder(dev) != "usbfs":
        return ""
    names = firmware.holders(firmware._read(dev / "busnum"), firmware._read(dev / "devnum"))
    return names[0] if names else "a program"


@dataclass
class Booking:
    id: str
    device: str
    start: datetime
    end: datetime
    station: str | None = None  # None: for a program that sdrbox does not run
    note: str = ""
    by: str = ""

    def run(self) -> Run:
        """The booking as the scheduler plans it."""
        station = self.station or LENT + self.device
        return Run(
            f"booking-{self.id}", station, self.device, self.start, self.end, BOOKED,
            booking=self.id, note=self.note or None,
        )  # fmt: skip

    def to_dict(self) -> dict:
        times = {k: getattr(self, k).isoformat(timespec="seconds") for k in ("start", "end")}
        return {**asdict(self), **times}

    @classmethod
    def from_dict(cls, d: dict) -> Booking:
        times = {k: datetime.fromisoformat(d[k]) for k in ("start", "end")}
        texts = {k: str(d.get(k) or "") for k in ("note", "by")}
        if any(t.tzinfo is None for t in times.values()):
            raise ValueError("time without a zone")
        station = d.get("station")
        return cls(id=str(int(d["id"])), device=str(d["device"]), station=station, **times, **texts)


class HandOvers:
    """The last times a radio changed hands: when, from whom to whom, and who did it."""

    def __init__(self, changed: Callable[[], None], clock: Callable[[], float] = time.time):
        self.changed = changed
        self.clock = clock
        self.rows: deque[dict] = deque(maxlen=MAX_LOG)
        self._on: dict[str, str] = {}  # radio -> its station
        # Its own: listeners are called with the manager's lock held.
        self._lock = threading.Lock()

    def begin(self, on: dict[str, str]) -> None:
        with self._lock:
            self._on = dict(on)

    def started(self, radio: str, station: str) -> None:
        who, now = origin.current().text(), self.clock()
        with self._lock:
            before = self._on.get(radio)
            if before == station:
                return
            self._on[radio] = station
            last = next((r for r in reversed(self.rows) if r["radio"] == radio), None)
            if last and last["to"] is None and now - last["time"] < MERGE:
                self.rows.remove(last)  # it was stopped for this
                before = last["from"]
            if before != station:
                self._add(now, radio, before, station, who)
        self.changed()

    def stopped(self, radio: str | None, station: str) -> None:
        who = origin.current().text()
        with self._lock:
            # A station from a radio's menu is forgotten before it is reported.
            radio = radio or next((r for r, s in self._on.items() if s == station), None)
            if radio is None or self._on.get(radio) != station:
                return
            del self._on[radio]
            self._add(self.clock(), radio, station, None, who)
        self.changed()

    def _add(self, now: float, radio: str, before: str | None, after: str | None, by: str) -> None:
        self.rows.append({"time": now, "radio": radio, "from": before, "to": after, "by": by})

    def last(self, n: int = MAX_LOG) -> list[dict]:
        with self._lock:
            return [dict(r) for r in list(self.rows)[-n:]]


class RadioPlan:
    def __init__(
        self,
        manager: Any,
        scheduler: Scheduler,
        state_file: Path | None = None,
        open_outside: Callable[[Any], str] = usb_user,
    ):
        self.manager = manager
        self.scheduler = scheduler
        self.state_file = state_file
        self.open_outside = open_outside
        self.bookings: dict[str, Booking] = {}
        self._next = 1
        self.dirty = threading.Event()  # the log has news for the state file
        self.log = HandOvers(self.dirty.set)
        self._load()

    def attach(self) -> None:
        m = self.manager
        self.scheduler.booked = self.booked
        self.log.begin(
            {name: job.name for name in m.config.devices if (job := self._job(name)) is not None}
        )
        m.subscribe("started", self._started)
        m.subscribe("stopped", self._stopped)
        m.subscribe("run_finished", self._ended)

    def _started(self, station: str, job: Any) -> None:
        st = self.manager.station(station)
        if st is not None:
            self.log.started(st.device, station)

    def _stopped(self, station: str) -> None:
        st = self.manager.station(station)
        self.log.stopped(st.device if st else None, station)

    def _ended(self, run: Run) -> None:
        """The scheduler ended a run, and holds its lock."""
        if run.booking and self.bookings.pop(run.booking, None) is not None:
            self.save()

    # -- what is kept ------------------------------------------------------
    def _load(self) -> None:
        if self.state_file is None:
            return
        try:
            saved = json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return
        if not isinstance(saved, dict):
            return
        rows = saved.get("bookings")
        for row in rows if isinstance(rows, list) else []:
            with contextlib.suppress(KeyError, TypeError, ValueError):
                b = Booking.from_dict(row)
                self.bookings[b.id] = b
                self._next = max(self._next, int(b.id) + 1)
        if isinstance(saved.get("next"), int):
            self._next = max(self._next, saved["next"])
        rows = saved.get("log")
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and {"time", "radio", "from", "to", "by"} <= row.keys():
                self.log.rows.append(row)

    def save(self) -> None:
        self.dirty.clear()
        if self.state_file is None:
            return
        with self.scheduler._lock:
            state = {
                "bookings": [b.to_dict() for b in self.bookings.values()],
                "next": self._next,
                "log": self.log.last(),
            }
            with faults.guard(self.manager, "radio plan", "bookings are not saved"):
                self.state_file.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.state_file.with_suffix(".tmp")
                tmp.write_text(json.dumps(state))
                fileio.replace(tmp, self.state_file)

    # -- bookings ------------------------------------------------------------
    def booked(self) -> list[Run]:
        """Every booking as a run, for the scheduler (which holds its lock)."""
        now = self.scheduler.now()
        for ident, b in list(self.bookings.items()):
            if b.end <= now and not any(r.booking == ident for r in self.scheduler.held()):
                del self.bookings[ident]  # over, or its radio never came
        return [b.run() for b in self.bookings.values()]

    def book(
        self,
        device: str,
        start: datetime | None,
        end: datetime,
        station: str | None = None,
        note: str = "",
        take: bool = False,
        check: bool = False,
    ) -> dict:
        """Keep a radio for a station or a program outside from `start` (None: now).

        `take` cuts short what has the radio now. `check` only says what it would do."""
        sch, m = self.scheduler, self.manager
        with sch._lock:
            now = sch.now()
            begins = start is None or start <= now
            if start is not None and start < now - timedelta(minutes=1):
                raise PlanError("a booking cannot begin in the past")
            start = now if begins else start
            self._check(device, start, end, now)
            if station is not None:
                st = m.config.stations.get(station)
                if st is None or st.device != device:
                    raise PlanError(f"{station} does not use {device}")
                if st.manual_only:
                    raise PlanError(f"{station} can only be started by hand")
            note = re.sub(r"\s+", " ", note).strip()[:MAX_NOTE]
            who = origin.current()
            b = Booking(str(self._next), device, start, end, station, note, who.text())
            run = b.run()
            self._no_overlap(b)
            has = sch.holds(device)
            if has is not None and has.end > start and not (take and begins):
                self._refuse(run, has, begins)
            if begins and not take:
                m.ask_first(device, run.station)
            if len(self.bookings) >= MAX_BOOKINGS:
                raise PlanError(f"at most {MAX_BOOKINGS} bookings")
            before = self._planned(device, end, now)
            self.bookings[b.id] = b
            leaves = self._lost(before, self._planned(device, end, now))
            if check:
                del self.bookings[b.id]
                return {**self._view_of(b), "leaves_out": leaves}
            self._next += 1
            if begins:
                if has is not None:
                    why = f"{device} was booked" + (f" ({note})" if note else "")
                    sch.cut(has, now, why, back=False)
                    run.previous, run.was_free = has.previous, has.was_free
                sch._begin(run, now)
            self.save()
            return {**self._view_of(b), "leaves_out": leaves}

    def _check(self, device: str, start: datetime, end: datetime, now: datetime) -> None:
        if device not in self.manager.config.devices:
            raise PlanError(f"no radio named {device}")
        if end <= start:
            raise PlanError("the booking ends before it begins")
        if end - start > LONGEST:
            raise PlanError(f"a booking lasts at most {LONGEST.days} days")
        if start - now > FARTHEST:
            raise PlanError(f"a booking begins within the next {FARTHEST.days} days")

    def _no_overlap(self, b: Booking) -> None:
        for other in self.bookings.values():
            if (
                other.id != b.id
                and other.device == b.device
                and other.start < b.end
                and b.start < other.end
            ):
                at = self.scheduler.hhmm
                what = f" ({other.note})" if other.note else ""
                raise PlanError(
                    f"{b.device} is booked from {at(other.start)} to {at(other.end)} already{what}"
                )

    def _refuse(self, run: Run, has: Run, begins: bool) -> None:
        until = self.scheduler.hhmm(has.end)
        if not begins:
            raise PlanError(f"{run.device} is taken by {has.title} until {until}")
        doing = "records" if has.label else "runs"
        raise RadioKept(
            f"{run.device} {doing} {has.title} until {until}",
            radio=run.device,
            until=has.end.isoformat(timespec="seconds"),
        )

    def _planned(self, device: str, until: datetime, now: datetime) -> dict[str, Run]:
        """What will run on a radio as things stand, by run id."""
        ahead = min(until, now + LOOK_AHEAD) - now
        runs = self.scheduler.plan(now, ahead, wait=False)
        return {
            r.id: r for r in runs
            if r.device == device and not r.booking and r.status in ("planned", "retrying")
        }  # fmt: skip

    def _lost(self, before: dict[str, Run], after: dict[str, Run]) -> list[dict]:
        """The planned runs that lost their place to a booking."""
        lost = [r for ident, r in before.items() if ident not in after][:MAX_RUNS]
        return [
            {
                "schedule": r.schedule,
                "title": r.title,
                "start": self._iso(r.start),
                "end": self._iso(r.end),
            }
            for r in lost
        ]

    def _find(self, ident: str) -> tuple[Booking, Run | None]:
        b = self.bookings[ident]  # KeyError: over, or never there
        return b, next((r for r in self.scheduler.held() if r.booking == ident), None)

    def move(self, ident: str, end: datetime) -> dict:
        """Give a booking another end."""
        with self.scheduler._lock:
            now = self.scheduler.now()
            b, run = self._find(ident)
            if end <= now:
                raise PlanError("the new end is in the past")
            self._check(b.device, b.start, end, now)
            self._no_overlap(replace(b, end=end))
            before = self._planned(b.device, end, now)
            b.end = end
            if run is not None:
                run.end = end
            leaves = self._lost(before, self._planned(b.device, end, now))
            self.save()
            return {**self._view_of(b), "leaves_out": leaves}

    def end(self, ident: str) -> dict:
        """End a booking now, or call off one that is still to come."""
        with self.scheduler._lock:
            b, run = self._find(ident)
            self.bookings.pop(ident)
            if run is not None:
                self.scheduler._finish(run, self.scheduler.now())
            else:
                self.scheduler.retrying.pop(b.run().id, None)
            self.save()
            return b.to_dict()

    def _view_of(self, b: Booking) -> dict:
        run = next((r for r in self.scheduler.held() if r.booking == b.id), None)
        if run is None:
            run = next((r for r, _ in self.scheduler.retrying.values() if r.booking == b.id), None)
        status, reason = (run.status, run.reason) if run else ("planned", None)
        times = {"start": self._iso(b.start), "end": self._iso(b.end)}
        return {**b.to_dict(), **times, "status": status, "reason": reason}

    # -- the view ----------------------------------------------------------------
    def _iso(self, t: datetime) -> str:
        """In the time zone of the box, whatever the time came in (passes: UTC)."""
        return t.astimezone(self.scheduler.tz).isoformat(timespec="seconds")

    def _job(self, name: str) -> Any:
        """The job that has a radio now, or None."""
        r = self.manager.resolved.get(name)
        if r is None or r.device is None:
            return None
        jobs = self.manager.supervisor.active_on(r.device.key)
        return jobs[0] if jobs else None

    def _rule_runs(self) -> dict[str, Any]:
        """Stations that rules started, by radio (autopilot.py)."""
        ext = getattr(self.manager, "extensions", {}).get("autopilot")
        return dict(ext.pilot.runs) if ext is not None else {}

    def _now(self, name: str, run: Run | None, tx: Any) -> dict:
        """Who has a radio now, in the words of the panel."""
        m = self.manager
        out: dict[str, Any] = dict.fromkeys(
            ("station", "since", "until", "by", "back_to", "detail"), None
        )
        r, job = m.resolved.get(name), self._job(name)
        if run is not None:
            out |= {"until": self._iso(run.end), "back_to": run.previous}
        if r is None or r.device is None:
            return {**out, "kind": "missing", "text": r.problem if r else "unknown"}
        if tx is not None and job is None:
            paused = [st for st in tx.paused if (s := m.station(st) or tx.quick.get(st)) is not None
                      and s.device == name]  # fmt: skip
            if paused:
                until = datetime.fromtimestamp(tx.until, UTC)
                return {
                    **out, "kind": "tx", "text": "paused for a transmission",
                    "until": self._iso(until), "back_to": paused[0],
                }  # fmt: skip
        if run is not None and job is None:
            return {
                **out,
                "kind": "waiting",
                "text": f"waits for {run.title}",
                "detail": run.reason,
            }
        if job is None:
            if (why := getattr(m, "silent", {}).get(name)) is not None:
                return {**out, "kind": "silent", "text": "does not answer", "detail": str(why)}
            if (lease := m.leases.all().get(r.device.key)) is not None:
                return {**out, "kind": "view", "text": lease.owner, "since": lease.since}
            if program := self.open_outside(r):
                return {**out, "kind": "outside", "text": f"open in {_outside(program)}"}
            if (gap := self.scheduler.between.get(name)) is not None:
                run, nxt = gap
                text = f"kept for {nxt.title} at {self.scheduler.hhmm(nxt.start)}"
                return {**out, "kind": "waiting", "text": text, "back_to": run.previous}
            if name in m.freed:
                return {**out, "kind": "freed", "text": "freed by hand, for another program"}
            return {**out, "kind": "idle", "text": "nobody", "detail": self._gave_up(r.device.key)}
        out |= {"station": job.name, "since": job.started_at, "state": job.state}
        who = m.started_by.get(job.name)
        out["by"] = who.text() if who is not None and who.text() else None
        if run is not None:
            kind = "booking" if run.booking else "run"
            return {**out, "kind": kind, "text": run.title, "back_to": run.previous}
        rule = self._rule_runs().get(name)
        if rule is not None and rule.station == job.name:
            until = datetime.fromtimestamp(rule.until, UTC)
            return {**out, "kind": "rule", "text": f"rule {rule.rule}", "until": self._iso(until),
                    "back_to": rule.previous}  # fmt: skip
        boot = m.config.autostart_station(name)
        if job.name.startswith("netwatch@"):
            return {**out, "kind": "watch", "text": "network watch"}
        if boot is not None and boot.name == job.name and (who is None or who.kind in ("", "boot")):
            return {**out, "kind": "boot", "text": job.name}
        return {**out, "kind": "start", "text": job.name}

    def _gave_up(self, key: str) -> str | None:
        """The station that should be on this radio, but whose program ended."""
        for job in self.manager.supervisor.jobs().values():
            if job.device == key and job.state == "failed" and job.name not in self.manager.stopped:
                tail = (list(job.log) or [""])[-1].strip()
                return f"{job.name} ended: {tail}" if tail else f"{job.name} ended"
        return None

    def _why(self, run: Run, runs: dict[str, Run]) -> str:
        """Why a run waits or is left out, by the rule that says so."""
        winner = runs.get(run.lost_to or "")
        if winner is None:
            return run.reason or ""
        return {
            "booked": f"a booking has the radio{f' ({winner.note})' if winner.note else ''}",
            "running": f"{winner.title} has the radio already",
            "picked": f"{winner.title} was chosen by hand",
            "priority": f"{winner.title} has the higher priority "
            f"({winner.priority} against {run.priority})",
            "first": f"{winner.title} starts first, with the same priority",
        }.get(run.rule or "", run.reason or "")

    def view(self, hours: float = 24) -> dict:
        """What the panel shows: a few kB, however much is planned."""
        sch, m = self.scheduler, self.manager
        now = sch.now()
        with sch._lock:
            runs = sch.plan(now, timedelta(hours=hours), wait=False)
            bookings = [self._view_of(b) for b in sorted(self.bookings.values(), key=_begins)]
            held = {r.device: r for r in sch.held() if sch.holds(r.device) is r}
        with automation_session(m) as tx:
            session = tx
        by_id = {r.id: r for r in runs}
        radios, warnings = [], []
        for name in m.config.devices:
            mine = [r for r in runs if r.device == name]
            state = self._now(name, held.get(name), session)
            rows = [self._row(r, state, by_id) for r in mine[:MAX_RUNS]]
            warnings += self._warn(name, state, mine, by_id, hours)
            label = m.resolved[name].device.label if m.resolved.get(name) and (
                m.resolved[name].device) else ""  # fmt: skip
            radios.append(
                {"name": name, "label": label, "now": state, "runs": rows,
                 "more": max(0, len(mine) - MAX_RUNS)}
            )  # fmt: skip
        return {
            "now": now.isoformat(timespec="seconds"),
            "hours": hours,
            "radios": radios,
            "warnings": sorted(warnings, key=lambda w: w["at"]),
            "bookings": bookings,
            "stations": {
                name: [s.name for s in m.config.stations_for(name) if not s.manual_only]
                for name in m.config.devices
            },
            "log": self.log.last(LOG_SHOWN),
            "rules": list(RULES),
            # Passes come when the orbits are known: the plan is not complete before.
            "loading": sch._orbits is None and any(s.satellites for s in sch.schedules),
        }

    def _row(self, run: Run, now: dict, runs: dict[str, Run]) -> dict:
        base = now["back_to"] if now["until"] else now["station"]
        out = {
            "id": run.id,
            "title": run.title,
            "schedule": None if run.booking else run.schedule,
            "booking": run.booking,
            "satellite": run.satellite,
            "station": None if run.station.startswith(LENT) else run.station,
            "start": self._iso(run.start),
            "end": self._iso(run.end),
            "priority": run.priority,
            "status": run.status,
            "why": self._why(run, runs) if run.status != "running" else None,
        }
        if run.status in ("planned", "retrying"):
            out["borrows_from"] = base if base != run.station else None
            out["back_to"] = run.previous if run.began else base
        elif run.status == "running":
            out["back_to"] = run.previous
        return {k: v for k, v in out.items() if v is not None}

    def _uses(self, name: str, now: dict) -> str:
        """The program that uses a radio which sdrbox does not have open itself."""
        free = now.get("state") == "held" and self.manager.station(now["station"])
        if now["kind"] == "outside" or (free and free.run == "free" and now["kind"] != "booking"):
            return self.open_outside(self.manager.resolved.get(name))
        return ""

    def _warn(
        self, name: str, now: dict, mine: list[Run], runs: dict[str, Run], hours: float
    ) -> list[dict]:
        """What will go wrong on one radio, soonest first, each kind once."""
        at = self.scheduler.hhmm
        out = []
        nxt = next((r for r in mine if r.status in ("planned", "retrying")), None)
        if nxt is not None:
            wants = f"{nxt.title} needs it at {at(nxt.start)}"
            text = None
            if now["kind"] == "missing":
                text = f"{name}: {now['text']}, and {wants}."
            elif now["kind"] == "silent":
                text = f"{name} does not answer, and {wants}."
            elif not nxt.station.startswith(LENT):
                program = self._uses(name, now)
                if program:
                    text = (
                        f"{name} is open in {_outside(program)}, and {wants}. "
                        "It cannot start before that program lets go."
                    )
                elif now["kind"] == "freed":
                    text = f"{name} was freed by hand, but {wants}. Book it if you need it longer."
            if text:
                out.append({"radio": name, "at": self._iso(nxt.start), "text": text, "run": nxt.id})
        left = [r for r in mine if r.status == "skipped"]
        pairs = Counter((r.schedule, _schedule_of(r.lost_to), r.rule) for r in left)
        seen = set()
        for r in left:
            pair = (r.schedule, _schedule_of(r.lost_to), r.rule)
            if pair in seen:
                continue
            seen.add(pair)
            why = self._why(r, runs)
            text = f"{r.title} ({at(r.start)} to {at(r.end)}) is left out: {why}"
            if (more := pairs[pair] - 1) > 0:
                text += f", and {more} more in the next {hours:g} hours"
            out.append({"radio": name, "at": self._iso(r.start), "text": text, "run": r.id})
        return out


def _outside(program: str) -> str:
    return "a program that sdrbox does not run" if program == "a program" else program


def _begins(b: Booking) -> datetime:
    return b.start


def _schedule_of(run_id: str | None) -> str:
    return (run_id or "").rpartition("@")[0]


class RadioPlanExtension(Extension):
    name = "radioplan"
    script = "radioplan.js"

    def __init__(self, plan: RadioPlan, own: SchedulerExtension | None = None):
        self.plan = plan
        self.own = own  # the scheduler, when no `schedules:` made one
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def attach(self, manager: Any) -> None:
        self.plan.attach()

    def start(self) -> None:
        if self.own is not None:
            self.own.start()
        self._thread = threading.Thread(target=self._keep, name="radioplan", daemon=True)
        self._thread.start()

    def _keep(self) -> None:
        """Write the hand-overs down, a moment after the last one."""
        while not self._stop.is_set():
            if self.plan.dirty.wait(1.0) and not self._stop.wait(2.0):
                self.plan.save()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(5)
        if self.own is not None:
            self.own.stop()
        self.plan.save()

    def routes(self, app: Any) -> None:
        from fastapi import Body, HTTPException, Query

        plan = self.plan

        def answer(fn: Callable, *args, **kw) -> dict:
            try:
                return fn(*args, **kw)
            except KeyError:
                raise HTTPException(404, "no such booking: it is over") from None
            except (PlanError, StationError) as exc:
                raise HTTPException(409, str(exc)) from None

        @app.get("/api/radioplan")
        def view(hours: float = Query(24, allow_inf_nan=False)):
            return plan.view(min(max(hours, 1), 24 * 7))

        @app.post("/api/radioplan/book")
        def book(data: Any = Body(default=None)):  # noqa: B008
            data = data if isinstance(data, dict) else {}
            radio, station, note = (data.get(k) for k in ("radio", "station", "note"))
            for value in (radio, station, note):
                if value is not None and not isinstance(value, str):
                    raise HTTPException(422, "radio, station and note must be text")
            if not radio:
                raise HTTPException(422, "which radio?")
            start = _time(data, "start")
            end = _end(data, start or plan.scheduler.now())
            return answer(
                plan.book, radio, start, end, station or None, note or "",
                take=origin.current().radio == "take", check=data.get("check") is True,
            )  # fmt: skip

        @app.post("/api/radioplan/book/{ident}")
        def move(ident: str, data: Any = Body(default=None)):  # noqa: B008
            data = data if isinstance(data, dict) else {}
            if ident not in plan.bookings:
                raise HTTPException(404, "no such booking: it is over")
            return answer(plan.move, ident, _end(data, plan.bookings[ident].start))

        @app.delete("/api/radioplan/book/{ident}")
        def end(ident: str):
            return answer(plan.end, ident)


def _time(data: dict, key: str) -> datetime | None:
    from fastapi import HTTPException

    value = data.get(key)
    if value is None:
        return None
    try:
        t = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise HTTPException(422, f"{key} must be a time such as 2026-12-31T21:00+01:00") from None
    return t if t.tzinfo else t.astimezone()


def _end(data: dict, start: datetime) -> datetime:
    """The end of a booking: a time, or its length in minutes."""
    from fastapi import HTTPException

    if (end := _time(data, "end")) is not None:
        return end
    minutes = data.get("minutes")
    if isinstance(minutes, bool) or not isinstance(minutes, int | float) or not (
        0 < minutes <= LONGEST.total_seconds() / 60
    ):  # fmt: skip
        raise HTTPException(422, "until when? `minutes` (at most 7 days) or `end`")
    return start + timedelta(minutes=minutes)


def make_extension(args, config, manager) -> RadioPlanExtension:
    scheduler, own = getattr(manager, "scheduler", None), None
    if scheduler is None:
        # Nothing is planned in the stations file. Bookings need the scheduler all the same.
        scheduler = Scheduler(config, manager)
        own = SchedulerExtension(scheduler)
        own.attach(manager)
    state = getattr(args, "radioplan_file", None)
    if state is None and not getattr(getattr(manager, "settings", None), "demo", False):
        state = STATE_FILE
    return RadioPlanExtension(RadioPlan(manager, scheduler, native(state) if state else None), own)


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--radioplan-file", help=f"where bookings and hand-overs are kept (default {STATE_FILE})"
    )


def add_commands(sub) -> None:
    from .plancli import add_commands as add

    add(sub)
