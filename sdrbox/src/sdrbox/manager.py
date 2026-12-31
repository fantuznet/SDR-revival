"""Ties it together: stations file + devices on the bus + running jobs."""

from __future__ import annotations

import contextlib
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from . import biastee, commands, flowhealth, location, origin, regions
from .config import Config, Resolved, Station, edge_iq, resolve, unconfigured
from .faults import Faults
from .inventory import Backend, discover_radios, not_in_use
from .leases import DeviceBusy, LeaseManager
from .supervisor import HANDOVER, Job, Supervisor
from .txguard import automation_session


class StationError(RuntimeError):
    pass


class RadioKept(StationError):
    """The radio has work that the one who asked may not know of (origin.ASKS).

    `info` is what a dashboard needs to ask: the radio, until when it is taken
    (None: no end is known), whether the start can wait for that, and `later`
    when it does."""

    def __init__(self, text: str, **info):
        super().__init__(text)
        self.text = text
        self.info = {"until": None, "after": False, "later": False, **info}
        origin.current().kept = self.info


class Manager:
    def __init__(
        self,
        config: Config,
        backend: Backend,
        settings: commands.Settings | None = None,
        supervisor: Supervisor | None = None,
    ):
        self.config = config = regions.settled(config)
        self.backend = backend
        self.settings = replace(settings or commands.Settings(), **regions.receiving(config))
        self.leases = supervisor.leases if supervisor else LeaseManager()
        self.supervisor = supervisor or Supervisor(self.leases)
        self.supervisor.on_message = self._on_message
        self.supervisor.on_line = self._on_line
        self.supervisor.on_lost = self._on_lost
        self.feed: deque = deque(maxlen=1000)
        # Lines with this "event" go to one feature only: no feed, no message log.
        self.takers: dict[str, Callable[[str, dict], None]] = {}
        # Functions (station, received, data) -> dict that describe a decode
        # for the live feed (tracks.py: kind, sender, level, n-th time heard).
        self.annotators: list[Callable[[str, float, dict], dict]] = []
        # Stations started from a radio's feature menu, not in the stations
        # file ("<feature>@<device>"): one per radio, gone when it is freed.
        self.quick: dict[str, Station] = {}
        # Radios freed by hand (Free, for SDR++ or GNU Radio): automation
        # (autopilot.py) leaves them alone until a station starts on them.
        self.freed: set[str] = set()
        # Stations stopped by hand (Stop): not restarted by automation until
        # they are started again, even if the radio was missing at boot
        # and there is no job to mark as stopped.
        self.stopped: set[str] = set()
        # Recovery may retry an unavailable station we tried to start at
        # boot. With serve --no-autostart this remains empty.
        self.boot_stations: set[str] = set()
        # Stations that made room for a run, a transmission or a check, and could not
        # get their radio back because it was away: recovery starts them when it is there.
        self.owed: set[str] = set()
        # Radios that are on USB and answer nothing: name -> why and what to do.
        # And who has a radio that stations gave up on: name -> program (refwatch.py).
        self.silent: dict[str, str] = {}
        self.holders: dict[str, str] = {}
        self.health_due = threading.Event()  # set: check now, not at the next round
        # Who started a station last (origin.py), by its name.
        self.started_by: dict[str, origin.Origin] = {}
        self._lock = threading.RLock()
        self.resolved: dict[str, Resolved] = {}
        self._listeners: dict[str, list[Callable[..., None]]] = {}
        # Extra health checks from features: each returns a list of health.Result.
        self.health_checks: list[Callable[[], list]] = []
        self.faults = Faults()  # parts that failed; the others go on
        # Called with (device key, reason) before a station takes a radio or
        # Free is pressed: views that borrowed the radio (the live spectrum)
        # let go, so stations always win.
        self.preempt: list[Callable[[str, str], None]] = []
        # Called with (station, resolved device, argv) once the command is
        # built; each returns the argv to run (the gain launcher wraps it).
        self.launch_hooks: list[Callable[..., list[str] | None]] = []
        # A station that moves (moving.py): the saved place, while another one counts.
        self._saved: tuple[Any] | None = None  # (the `location:` section,)
        self.refresh()

    # -- events ----------------------------------------------------------
    # "message"  (station: str, received: float, data: dict)
    # "started"  (station: str, job: Job)
    # "stopped"  (station: str)
    # "line"     (station: str, received: float, line: str)  non-JSON output
    # "lost"     (station: str, count: int)  overflows of its radio (streamloss.py)
    # "reloaded" (config: Config)  the stations file changed (reload())
    # "moved"    (config: Config)  a station that moves is some km further (moving.py)
    # "health"   (results: list[dict])  after each health check (web.py)
    # "gains"    (device: str)  a band's gain was pinned, tuned or forgotten (gain.py)
    # "decoded"  (item: dict)  a feed item with the annotators' meta (kind,
    #            ident, back_after_s, ...), right after "message"
    # "rule"     (rule: str, station: str, ident: str, text: str)  a rule fired (autopilot.py)
    def subscribe(self, event: str, fn: Callable[..., None]) -> None:
        self._listeners.setdefault(event, []).append(fn)

    def emit(self, event: str, **kw) -> None:
        for fn in self._listeners.get(event, []):
            try:
                fn(**kw)
            except Exception as exc:  # a broken listener must not stop jobs
                self.feed.append(
                    {"station": "sdrbox", "received": time.time(), "data": {"error": str(exc)}}
                )

    # -- devices ---------------------------------------------------------
    def refresh(self) -> dict[str, Resolved]:
        # A radio sdrbox itself has open is not in another program. Left in, that
        # mark would outlive the station and block the radio until the next look.
        own = self._own_use()
        try:
            found = discover_radios(self.backend, self.config)
        except Exception as exc:  # a broken driver: what runs goes on, what was found stays
            self.faults.add("radios", "the list of radios cannot be read", exc, "FAIL")
            if self.resolved:
                return self.resolved
            found = []
        else:
            self.faults.over("radios")
        own |= self._own_use()
        found = [not_in_use(d) if d.key in own else d for d in found]
        with self._lock:
            self.resolved = resolve(self.config, found)
            self._unnamed = unconfigured(self.config, found)
        return self.resolved

    def _own_use(self) -> set[str]:
        """Radios that stations and views have open now. A held station only
        reserves its radio, for a program sdrbox does not run."""
        held = {j.device for j in self.supervisor.jobs().values() if j.state == "held"}
        return set(self.leases.all()) - held

    def device_key(self, device_name: str) -> str:
        r = self.resolved.get(device_name)
        if r is None:
            raise StationError(f"unknown device {device_name!r}")
        if r.device is None:
            raise StationError(f"device {device_name!r}: {self.silent.get(device_name, r.problem)}")
        return r.device.key

    # -- who may take a radio ----------------------------------------------
    def planned(self, device: str) -> Any:
        """The planned run or booking (scheduler.Run) that has this radio now."""
        scheduler = getattr(self, "scheduler", None)
        return scheduler.holds(device) if scheduler is not None else None

    def kept(self, device: str) -> str | None:
        """What a planned run or a booking does with this radio ("records ... until
        03:14"), or None. A tool that stops a station for a moment leaves it alone then."""
        run = self.planned(device)
        if run is None:
            return None
        doing = "is kept for" if run.booking else "records" if run.label else "runs"
        return f"{doing} {run.title} until {self.scheduler.hhmm(run.end)}"

    def ask_first(self, device: str, name: str | None = None) -> None:
        """Refuse, once, what would cut somebody else's work short (docs/radio-plan.md).

        Only for those who may not know of it: a person at a dashboard, another
        box, a program with the token. `name` is the station they want there."""
        asked = origin.current()
        if asked.kind not in origin.ASKS or asked.radio == "take":
            return
        run = self.planned(device)
        if run is not None and run.station != name:
            info = {"radio": device, "until": run.end.isoformat(timespec="seconds")}
            if name is not None and asked.radio == "after":
                run.previous = name
                self.stopped.discard(name)
                at = self.scheduler.hhmm(run.end)
                raise RadioKept(f"{name} starts at {at}, when {run.title} ends", later=True, **info)
            raise RadioKept(f"{device} {self.kept(device)}", after=name is not None, **info)
        r = self.resolved.get(device)
        jobs = self.supervisor.active_on(r.device.key) if r and r.device else []
        if not jobs or jobs[0].name == name:
            return
        runs, who = jobs[0], self.started_by.get(jobs[0].name)
        since = time.strftime("%H:%M", time.localtime(runs.started_at))
        boot = self.config.autostart_station(device)
        if asked.kind == "box":
            if boot is None or boot.name != runs.name:
                raise RadioKept(f"{device} runs {runs.name} since {since}", radio=device)
        elif who is not None and who.kind in origin.ASKS and who.who != asked.who:
            started = f"by {who.name}" if who.account else f"from {who.where or who.text()}"
            raise RadioKept(
                f"{device} runs {runs.name} since {since}, started {started}",
                radio=device,
            )

    # -- stations --------------------------------------------------------
    def station(self, name: str) -> Station | None:
        """A station from the stations file, or a quick station from a feature menu."""
        return self.config.stations.get(name) or self.quick.get(name)

    def start_station(
        self,
        name: str,
        *,
        label: str | None = None,
        extra: dict | None = None,
        freq: int | None = None,
        manual: bool = False,
    ) -> Job:
        """Start a station, first stopping whatever else runs on its device.

        label replaces the station name in output file names, extra is
        merged into the station's extra keys and freq tunes elsewhere, for
        this run only (the scheduler uses them for timed recordings). Only the explicit station
        Start endpoint sets manual. Resumes, schedules and rules leave it off.
        """
        # Only an edge offer needs this additional lock. Acquire the TX
        # guard before the manager, as in the scheduler. Recheck the station
        # below so a concurrent reload cannot substitute another offer.
        selected = self.station(name) if manual else None
        offer = selected if selected and selected.manual_only else None
        session = automation_session(self) if offer else contextlib.nullcontext()
        with session as tx, self._lock:
            st = self.station(name)
            if st is None:
                raise StationError(f"unknown station {name!r}")
            if (st.manual_only or offer is not None) and st is not offer:
                raise StationError("Use Start on the dashboard for a new edge-iq transfer")
            if st.manual_only and tx is not None:
                raise StationError("Wait for the TX guard to end before starting edge-iq")
            self.ask_first(st.device, name)
            run_as = st
            if label or extra or freq:
                if st.manual_only or (
                    extra and (edge_iq(extra) or {"limits", "stall_timeout"} & extra.keys())
                ):
                    raise StationError("Per-run overrides cannot change station policy or edge IQ")
                run_as = replace(
                    st,
                    name=label or st.name,
                    freq=freq or st.freq,
                    extra={**st.extra, **(extra or {})},
                )
            job = self._start(st, run_as)
        self.emit("started", station=name, job=job)
        return job

    def recover_station(self, name: str, device: str) -> bool:
        """Retry only while the selected station still needs its idle radio.

        Selection can be stale after a Stop, Free, config edit or manual
        start. Check again under the same lock used to start the receiver.
        """
        with self._lock:
            st = self.station(name)
            if st is None or st.device != device or name in self.stopped or device in self.freed:
                return False
            if st.manual_only:
                return False
            if self.planned(device) is not None:
                return False  # the schedule tries again itself (scheduler.py)
            old = self.supervisor.get(name)
            if name in self.owed:
                if old is not None and old.missing:
                    return False
            elif old is None:
                if name not in self.boot_stations:
                    return False
            elif old.state != "failed" or not old.restart or old.missing:
                return False
            if self.supervisor.active_on(self.device_key(device)):
                return False
            job = self._start(st, st)
        self.emit("started", station=name, job=job)
        return True

    def start_quick(self, st: Station) -> Job:
        """Start a job from a radio's feature menu (capabilities.station_for).

        One that runs with other settings, e.g. on another frequency, is
        stopped first: its program knows only what it was started with."""
        if st.manual_only:
            raise StationError("Configure edge-iq in the stations file on the receiver")
        with self._lock:
            if st.device not in self.config.devices:
                raise StationError(f"unknown device {st.device!r}")
            if st.name in self.config.stations:
                raise StationError(f"{st.name!r} is a station in the stations file; start that")
            try:
                self.ask_first(st.device, st.name)
            except RadioKept as kept:
                if kept.info["later"]:
                    self.quick[st.name] = st  # what the run gives the radio back to
                raise
            old = self.quick.get(st.name)
            self.quick[st.name] = st
            try:
                job = self._start(st, st, again=old is not None and old != st)
            except (StationError, DeviceBusy):
                # A refused start must not change the job the TX guard resumes.
                if old is None:
                    self.quick.pop(st.name, None)
                else:
                    self.quick[st.name] = old
                raise
            # One quick station per radio: the one it replaced is forgotten.
            for n, q in list(self.quick.items()):
                if q.device == st.device and n != st.name:
                    del self.quick[n]
        self.emit("started", station=st.name, job=job)
        return job

    def lend(self, device: str, name: str) -> Job:
        """Keep a radio for a program that sdrbox does not run (radioplan.py).

        What ran there stops, as for a station. A quick station that ran keeps
        its place: it gets the radio back."""
        with self._lock:
            if device not in self.config.devices:
                raise StationError(f"unknown device {device!r}")
            st = self.quick[name] = Station(name=name, device=device, run="free", autostart=False)
            try:
                job = self._start(st, st)
            except (StationError, DeviceBusy):
                del self.quick[name]
                raise
        self.emit("started", station=name, job=job)
        return job

    def put_back(self, name: str, by: str) -> Job | None:
        """Start a station again that a tool stopped for a while. A run or a booking that
        came to the radio meanwhile keeps it, and starts the station at its end (None)."""
        with self._lock:
            st = self.station(name)
            run = self.planned(st.device) if st is not None else None
            if run is not None and run.station != name:
                run.previous = name
                self.stopped.discard(name)
                return None
            with origin.by("back", by):
                return self.give_back(name)

    def restart_station(self, name: str) -> Job:
        """Stop a running station and start it again, e.g. with another gain.
        start_station leaves a running one alone."""
        with self._lock:
            st = self.station(name)
            if st is None:
                raise StationError(f"unknown station {name!r}")
            if st.manual_only:
                raise StationError("Use Start on the dashboard for a new edge-iq transfer")
            job = self._start(st, st, again=True)
        self.emit("started", station=name, job=job)
        return job

    def _start(self, st: Station, run_as: Station, again: bool = False) -> Job:
        key = self.device_key(st.device)
        r = self.resolved[st.device]
        try:
            run_as = commands.share_ship_map(run_as, self.running_stations())
            argv = commands.build(run_as, r.device, r.spec, self.settings)
            commands.check_ports(run_as, self.running_stations())
            commands.check_room(run_as, self.settings, r.device.driver)
            watch = flowhealth.for_station(run_as, self.settings)
        except ValueError as exc:
            raise StationError(str(exc)) from None
        options = {}
        if watch is not None:
            options["flow_watch"] = watch
        if "limits" in st.extra and not self.settings.demo:
            options["limits"] = st.extra["limits"]
        if (
            run_as.run == "sdrdsp"
            and run_as.extra.get("command") == "multi"
            and "channels" in run_as.extra
        ):
            options["shared_capture"] = True
        if run_as.manual_only:
            options["edge_iq"] = True
        if options:
            # Refuse a full budget before releasing another receiver. The
            # supervisor rechecks under its lock when it takes the lease.
            self.supervisor.check_capacity(st.name, key, **options)
        for hook in self.launch_hooks:
            try:
                argv = hook(run_as, r, argv)
            except ValueError as exc:
                raise StationError(str(exc)) from None
        borrowed = self.leases.holder(key)
        self._preempt(key, f"station {st.name} started on this radio")
        took_over = False
        for job in self.supervisor.active_on(key):
            if job.name != st.name or again:
                self._stop_job(job.name)
                self.emit("stopped", station=job.name)
                took_over = True
        # The radio may still be open for a moment: by the job just stopped,
        # a view that let go, or OpenWebRX+ until the bridge restarts it.
        busy = bool(r.device and r.device.get("in_use"))
        handover = HANDOVER if (took_over or busy or borrowed not in (None, st.name)) else 0.0
        if options.get("edge_iq"):
            handover = 0.0  # a one-shot IQ transfer must never reopen itself
        job = self.supervisor.start(
            st.name, key, argv, restart=commands.restarts(st), handover=handover, **options
        )
        # A busy or still-stopping radio must retain the operator's intent.
        self.freed.discard(st.device)
        self.stopped.discard(st.name)
        who = origin.current()
        self.owed.discard(st.name)
        if who.kind in origin.ASKS:
            self._forget_owed(st.device)  # somebody chose what runs here now
        if who.kind not in origin.PUTS_BACK or st.name not in self.started_by:
            self.started_by[st.name] = who
        return job

    def _forget_owed(self, device: str) -> None:
        for name in list(self.owed):
            st = self.station(name)
            if st is None or st.device == device:
                self.owed.discard(name)

    def owe(self, name: str) -> None:
        """Its radio is away: recovery starts the station when it is there again."""
        self.stopped.discard(name)  # whoever made it pause did not mean for good
        self.owed.add(name)

    def give_back(self, name: str) -> Job:
        """Start again what made room, now or when its radio is there again."""
        try:
            return self.start_station(name)
        except Exception:
            self.owe(name)
            raise

    def check_command(self, conf: Config, name: str) -> None:
        """Raise commands.CommandError (a ValueError) when station `name` of
        `conf` cannot run on its radio, e.g. a decoder the radio cannot feed.
        A radio that is not plugged in is checked when the station starts."""
        st = conf.stations.get(name)
        r = self.resolved.get(st.device) if st else None
        if st is None or r is None or r.device is None or st.device not in conf.devices:
            return
        commands.build(st, r.device, conf.devices[st.device], self.settings)
        commands.check_ports(st, conf.stations.values())

    def running_stations(self) -> list[Station]:
        ended = ("stopped", "finished", "failed")
        names = [n for n, job in self.supervisor.jobs().items() if job.state not in ended]
        return [st for st in map(self.station, names) if st is not None]

    def _stop_job(self, name: str) -> Job | None:
        # A stop timeout must refuse a handover, Free or TX guard request.
        # The worker will notify listeners after the child actually exits.
        return self.supervisor.stop(name, on_late_stop=self._late_stop)

    def _late_stop(self, job: Job) -> None:
        if self.supervisor.get(job.name) is job:
            self.emit("stopped", station=job.name)

    def stop_station(self, name: str) -> Job | None:
        with self._lock:
            if self.station(name) is None:
                raise StationError(f"unknown station {name!r}")
            self.stopped.add(name)
            self.owed.discard(name)
            job = self._stop_job(name)
            if job is not None and job.state == "failed":
                # Acknowledge the failure without losing the exit code or log.
                job.state = "stopped"
        if job is not None:
            self.emit("stopped", station=name)
        return job

    def timed_failure(self, name: str) -> str | None:
        """Why a run that is about to end did not do its work."""
        job = self.supervisor.get(name)
        if job is None or job.state != "failed":
            return None
        return f"{name} failed with exit code {job.exit_code} (see its log)"

    def finish_timed(self, name: str, device: str, previous: str | None) -> str:
        """End a scheduled or rule-triggered run without undoing a TX pause."""
        end = self.timed_failure(name) or "done"  # stop_station acknowledges a failure
        with automation_session(self) as tx:
            try:
                # An already paused job must expire even if the device was
                # unplugged while the transmitter was on air.
                if tx is None or name not in tx.paused:
                    job = self.supervisor.get(name)
                    if job is not None and job.state == "stopped":
                        return f"{name} was stopped by hand, nothing restored"
                    try:
                        active = self.supervisor.active_on(self.device_key(device))
                    except StationError:
                        active = []  # unplugged: nothing runs on it
                    if active and active[0].name != name:
                        return f"{device} now runs {active[0].name}, leaving it"
                    self.stop_station(name)
                if tx is not None:
                    tx.expired[name] = previous
                    if previous:
                        return f"{end}, waiting for the TX guard to restore {previous}"
                elif previous in self.stopped:
                    return f"{end}, {previous} was stopped meanwhile, {device} idle"
                elif previous:
                    with origin.by("back", origin.current().name or name):
                        try:
                            self.give_back(previous)
                        except Exception as exc:
                            return f"{end}, {previous} waits for {device}: {exc}"
                    return f"{end}, restored {previous} on {device}"
            except Exception as exc:
                return f"could not finish {name} on {device}: {exc}"
            return f"{end}, {device} idle"

    def free_device(self, device_name: str) -> list[str]:
        """Stop everything on a device so SDR++ or GNU Radio can open it."""
        with self._lock:
            key = self.device_key(device_name)
            self.ask_first(device_name)
            self._preempt(key, "the radio was freed")
            stopped = [j.name for j in self.supervisor.active_on(key)]
            for n in stopped:
                self._stop_job(n)
            for n, q in list(self.quick.items()):
                if q.device == device_name:
                    del self.quick[n]
            self.freed.add(device_name)
            self._forget_owed(device_name)
        for n in stopped:
            self.emit("stopped", station=n)
        return stopped

    def _preempt(self, key: str, why: str) -> None:
        for fn in self.preempt:
            try:
                fn(key, why)
            except Exception as exc:  # a broken view must not keep a station off the air
                self.feed.append(
                    {"station": "sdrbox", "received": time.time(), "data": {"error": str(exc)}}
                )

    def autostart(self) -> dict[str, str]:
        """Start each device's autostart station. Returns station -> result."""
        results = {}
        self.boot_stations.clear()
        for dev in self.config.devices:
            st = self.config.autostart_station(dev)
            if st is None:
                continue
            self.boot_stations.add(st.name)
            try:
                with origin.by("boot"):
                    self.start_station(st.name)
                results[st.name] = "started"
            except Exception as exc:
                results[st.name] = f"error: {exc}"
        return results

    def save_clock_expectation(
        self, name: str, expected: Resolved, clock: str, stations_file
    ) -> None:
        """Persist just this idle device's policy without rediscovery or station restarts."""
        owner = "clock expectation"
        with self._lock:
            if (
                not expected.device
                or self.resolved.get(name) != expected
                or self.config.devices.get(name) != expected.spec
            ):
                raise StationError("Radio changed. Probe it again.")
            key = expected.device.key
            if self.supervisor.active_on(key) or expected.device.get("in_use"):
                raise StationError("Radio busy. Stop reception first.")
            try:
                lease = self.leases.acquire(key, owner)
            except DeviceBusy as exc:
                raise StationError(str(exc)) from None
            try:
                saved = stations_file.set_clock(name, self.config, clock)
                spec = saved.config.devices[name]
                self.config = regions.settled(saved.config, self.config)
                self.resolved[name] = replace(expected, spec=spec)
            finally:
                self.leases.release(key, owner, lease)

    def reload(self, config: Config) -> dict[str, str]:
        """Switch to a changed stations file without restarting sdrbox.

        Stations that changed or were removed are stopped; changed ones that
        were running start again with their new settings. Everything else
        keeps running. Returns station -> "restarted" | "stopped" | "error: .."
        | "keeps ..": what a running station does not take before its next start.
        A new position does not change whose frequencies count (regions.settled).
        """
        results: dict[str, str] = {}
        restart: list[str] = []
        stopped: list[str] = []
        moved = False
        with self._lock:
            old = self.config
            if config.edit_order and config.edit_order < old.edit_order:
                # An older request finished writing first but reached reload
                # late. Applying it would roll back a newer accepted edit.
                return {}
            if not config.edit_order and old.edit_order:
                config = replace(config, edit_order=old.edit_order)
            for name, st in old.stations.items():
                job = self.supervisor.get(name)
                if job is None or job.state in ("finished", "failed", "stopped"):
                    continue
                new = config.stations.get(name)
                same_device = new is not None and old.devices.get(st.device) == config.devices.get(
                    new.device
                )
                if new == st and same_device:
                    continue
                try:
                    self._stop_job(name)
                except DeviceBusy as exc:
                    results[name] = f"error: {exc}"
                    continue
                stopped.append(name)
                if new is None or new.manual_only:
                    results[name] = "stopped"
                else:
                    restart.append(name)
            if config.source is None and old.source:
                config = replace(config, source=old.source)
            self.config = config = regions.settled(config, old)
            treble = self.settings.deemphasis_us
            self.settings = replace(self.settings, **regions.receiving(config))
            if self._saved is not None:  # under way: the GPS says where, not the file
                self._saved = (config.sections.get("location"),)
                self.config = config = self._placed(config, self.settings.location)
            here = commands.location_of(config.sections)
            if here != self.settings.location:
                self.settings, moved = replace(self.settings, location=here), True
            for n, q in list(self.quick.items()):
                if n in config.stations or q.device not in config.devices:
                    job = self.supervisor.get(n)
                    active = job is not None and job.state not in ("finished", "failed", "stopped")
                    try:
                        self._stop_job(n)
                    except DeviceBusy as exc:
                        results[n] = f"error: {exc}"
                    else:
                        if active:
                            stopped.append(n)
                    del self.quick[n]
            self.refresh()
        # After the lock, as the other stop paths do: listeners (the
        # OpenWebRX+ bridge, workbench, gain) may call back into the manager.
        for name in stopped:
            self.emit("stopped", station=name)
        for name in restart:
            try:
                self.start_station(name)
                results[name] = "restarted"
            except Exception as exc:
                results[name] = f"error: {exc}"
        if (now := self.settings.deemphasis_us) != treble:
            for st in self.running_stations():
                if st.name not in results and commands.countrys_treble(st):
                    results[st.name] = (
                        f"keeps the treble for {treble} µs until its next start, then {now} µs"
                    )
        if moved:
            for listener in location.listeners(self):
                listener(here)
        self.emit("reloaded", config=config)
        return results

    # -- a station that moves (moving.py) ---------------------------------
    @staticmethod
    def _placed(config: Config, here: tuple[float, float] | None) -> Config:
        rest = {k: v for k, v in config.sections.items() if k != "location"}
        if here is None:
            return replace(config, sections=rest)
        return replace(config, sections={**rest, "location": {"lat": here[0], "lon": here[1]}})

    def saved_place(self) -> tuple[float, float] | None:
        """The position that somebody saved, also while the GPS says another one."""
        with self._lock:
            section = (
                self.config.sections.get("location") if self._saved is None else self._saved[0]
            )
        return commands.location_of({"location": section})

    def follow(self, here: tuple[float, float] | None) -> None:
        """Use this place from now on, without a restart of anything. None: the saved one."""
        with self._lock:
            if here is None:
                if self._saved is None:
                    return
                section, self._saved = self._saved[0], None
                rest = {k: v for k, v in self.config.sections.items() if k != "location"}
                sections = rest if section is None else {**rest, "location": section}
                self.config = replace(self.config, sections=sections)
                here = commands.location_of(sections)
            else:
                if self._saved is None:
                    self._saved = (self.config.sections.get("location"),)
                self.config = self._placed(self.config, here)
            moved = here != self.settings.location
            self.settings = replace(self.settings, location=here)
        if moved:
            for listener in location.listeners(self):
                listener(here)

    def ask_gpsd(self, address: str) -> None:
        """Decoders started from now on ask gpsd there for the place ("": none does)."""
        with self._lock:
            self.settings = replace(self.settings, gpsd=address)

    def shutdown(self) -> None:
        self.supervisor.stop_all()

    # -- views -----------------------------------------------------------
    def _on_message(self, job: Job, msg: dict) -> None:
        if (take := self.takers.get(str(msg.get("event")))) is not None:
            take(job.name, msg)
            return
        self.publish(job.name, msg)

    def publish(self, station: str, data: dict, received: float | None = None) -> None:
        """Add a decoded message to the feed and tell "message" listeners."""
        received = time.time() if received is None else received
        item = {"station": station, "received": received, "data": data}
        for fn in self.annotators:
            with contextlib.suppress(Exception):  # a broken annotator must not lose the decode
                item.setdefault("meta", {}).update(fn(station, received, data) or {})
        self.feed.append(item)
        self.emit("message", station=station, received=received, data=data)
        if self._listeners.get("decoded"):
            self.emit("decoded", item=item)

    def _on_line(self, job: Job, line: str) -> None:
        if self._listeners.get("line"):
            self.emit("line", station=job.name, received=time.time(), line=line)

    def _on_lost(self, job: Job, count: int) -> None:
        self.emit("lost", station=job.name, count=count)

    def gave_up(self, device: str) -> str | None:
        """Which station has given up on a radio that nothing uses now, and why."""
        jobs = self.supervisor.jobs()
        for st in [*self.config.stations_for(device), *self.quick.values()]:
            job = jobs.get(st.name)
            if job is None or st.device != device or job.state != "failed":
                continue
            # The program's own last words, not the supervisor's count of tries.
            own = [x for x in job.log if not x.startswith(("gave up after", "exited with"))]
            why = f"{st.name} failed: {(own or list(job.log) or ['no output'])[-1]}"
            holder = self.holders.get(device)
            return f"{why}. {holder} has the radio open" if holder else why
        return None

    def snapshot(self) -> dict:
        jobs = self.supervisor.jobs()
        devices = []
        for name, r in self.resolved.items():
            key = r.device.key if r.device else None
            active = self.supervisor.active_on(key) if key else []
            devices.append(
                {
                    "name": name,
                    "key": key,
                    "label": r.device.label if r.device else "",
                    "driver": r.spec.match.get("driver") or (r.device.driver if r.device else ""),
                    "present": r.device is not None and name not in self.silent,
                    "serial_unverified": r.serial_unverified,
                    # On USB, but it answers nothing (then `problem` says why).
                    "silent": name in self.silent,
                    "trouble": None if active else self.gave_up(name),
                    # Open in some program, so SoapySDR could not list it;
                    # found on the USB bus instead (inventory.add_busy).
                    "in_use": bool(r.device and r.device.get("in_use")),
                    "problem": self.silent.get(name, r.problem),
                    "active": active[0].name if active else None,
                    "stations": [s.name for s in self.config.stations_for(name)],
                }
            )
        stations = []
        quick = [q for n, q in self.quick.items() if n not in self.config.stations]
        for st in [*self.config.stations.values(), *quick]:
            job = jobs.get(st.name)
            spec = self.config.devices.get(st.device)
            stations.append(
                {
                    "name": st.name,
                    "device": st.device,
                    "run": st.run,
                    "freq": st.freq,
                    "rate": st.rate,
                    "decoder": st.decoder,
                    "profiles": list(st.profiles),
                    "extra": st.extra,
                    "autostart": st.autostart,
                    # antenna port powered while it runs (station or radio bias_tee:)
                    "bias_tee": bool(spec and biastee.wanted(st, spec)),
                    "quick": st.name in self.quick and st.name not in self.config.stations,
                    "state": job.state if job else "stopped",
                    "job": job.summary() if job else None,
                }
            )
        return {
            "devices": devices,
            "stations": stations,
            "unnamed": [{"key": d.key, "label": d.label} for d in self._unnamed],
        }
