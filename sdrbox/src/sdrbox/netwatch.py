"""Networks across radios: several radios watch DMR, TETRA and TETRAPOL networks together.

The TETRA and DMR panels run one radio on one slice of a band. Here the box
divides the work: some radios stay on the control channels, the others follow
the channels those hand out, visit the neighbour cells and sites, and search
the rest of the bands (sdrbox/netplan.py). Every radio runs `sdrdsp netwatch`
as a quick station "netwatch@<radio>"; the results land in the message store,
and `networks.build` joins them into one view per network.

What the radios find changes the plan. Every few seconds the box looks whether
there is something new that no radio visits, and then restarts the radios whose
part changes, at most once in REPLAN_S. A radio leaves the watch when somebody
frees it, stops its job or starts another station on it, and nothing here takes
it back. It is counted again when its job runs again: the scheduler starts it
after a satellite pass, and a job that failed comes back with its radio. During a
transmission the TX guard has the radios and the plan waits.

TETRAPOL (Polycom, INPT) has no panel of one radio alone: it is read here only, and only
when its band is chosen.

A network found in the chosen bands is followed out of them, to its neighbour
cells and sites and their channels (`follow`). What was heard is kept per hour
for a year (sdrbox/nethistory.py).

Receive only: network and cell identity, layout, load and encryption flags. No
voice, no messages, no radio or talkgroup numbers, no decryption.

    GET  /api/netwatch?hours=24          networks, radios, bands, the running watch
         &box=attic, or &box=*           the networks as a paired box, or all, heard them
    GET  /api/netwatch/history?days=7    load and presence per site over time
    POST /api/netwatch/plan              {"radios": [...], "bands": [...], "dwell": 10,
                                          "follow": true}
    POST /api/netwatch/start             the same; an empty list means the defaults
    POST /api/netwatch/stop

    netwatch: {radios: [nesdr, hackrf], bands: [tetra-420, dmr-70cm], autostart: true}
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any

from . import (
    capabilities,
    dmr_heard,
    monitors,
    nethistory,
    netplan,
    networks,
    origin,
    tetra,
    tetrapol,
)
from .config import Station
from .extensions import Extension
from .leases import DeviceBusy
from .store import ALL_BOXES
from .txguard import automation_session
from .units import format_hz

log = logging.getLogger(__name__)

NAME = "netwatch"
READERS = {"tetra": tetra, "dmr": dmr_heard, "tetrapol": tetrapol}  # netplan.SYSTEMS
HOURS = 24.0  # what a plan is made from
TICK_S = 20.0
REPLAN_S = 180.0
BOOT_WAIT_S = 600.0  # a radio may appear on USB some time after the start
LIVE = ("starting", "running", "restarting", "stopping")
FEATURE = capabilities.Feature(
    NAME, "Networks across radios", "Listen", "sdrdsp", fields={"command": NAME}, sdrdsp=True
)


class NotNow(netplan.PlanError):
    """The ask is fine, the radios are not free for it."""


class OtherBox(Exception):
    """What a paired box heard cannot be shown."""

    def __init__(self, status: int, why: str):
        super().__init__(why)
        self.status = status


def station_name(device: str) -> str:
    return f"{NAME}@{device}"


def device_of(stations: dict[str, Station]) -> Callable[[str], str]:
    """The radio behind a stored result: its station, or what follows the @. That of a
    paired box ("attic/netwatch@airspy") has the name of the box in front."""

    def find(station: str) -> str:
        box, inner, theirs = station.partition("/")
        if inner:
            return f"{box} {theirs.rpartition('@')[2]}"
        st = stations.get(station)
        return st.device if st else station.rpartition("@")[2]

    return find


def _join(raw: dict[str, dict], device: Callable[[str], str], plans: Any) -> tuple:
    return networks.build(raw.get("tetra"), raw.get("dmr"), device, plans, raw.get("tetrapol"))


def whose(store: Any, asked: str | None) -> tuple[str | None, ...]:
    """The boxes to show the results of, None for this one."""
    if not asked:
        return (None,)
    kept = list(store.boxes()) if store is not None else []
    if asked == ALL_BOXES:
        return (None, *kept)
    if asked not in kept:
        raise OtherBox(404, f"no messages of a box named {asked} are kept here")
    return (asked,)


def _raw(manager: Any, store: Any, hours: float, now: float, boxes: tuple = (None,)) -> dict:
    """What the radios of these boxes heard, by system."""
    # All of them first: what one reads it shares with those that are there.
    readers = {n: [m.reader(manager, box) for box in boxes] for n, m in READERS.items()}
    return {
        name: of_boxes[0].together([r.raw(store, hours, now) for r in of_boxes])
        for name, of_boxes in readers.items()
    }


@contextmanager
def _of_others(boxes: tuple) -> Iterator[None]:
    """Another box may run another version, or send anything: that is not our failure."""
    try:
        yield
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        names = ", ".join(box for box in boxes if box)
        if not names:
            raise
        log.warning("the network results of %s cannot be read: %r", names, exc)
        raise OtherBox(502, f"the network results of {names} cannot be read here") from None


def _without_details(raw: dict[str, dict]) -> int:
    """Results of a paired box that say only how long they were. Each reader counts those
    of a network watch, since nothing says which system they are about."""
    return max((found["without_details"] for found in raw.values()), default=0)


def radio_of(name: str, spec: Any, driver: str = "") -> netplan.Radio:
    """What the planner needs to know about a configured radio."""
    driver = driver or spec.match.get("driver", "")
    if driver not in netplan.RATES:
        raise netplan.PlanError(f"{name}: sdrdsp has no source for {driver or 'this radio'}")
    # Without the converter: these bands reach the radio directly.
    ranges = tuple(capabilities.ranges(driver, dict(spec.options)))
    # An Airspy R2 and a Mini differ, and a HackRF runs faster than its slices: at a rate it is
    # told, strong stations beside a slice fold into it.
    own = driver in ("airspy", "hackrf")
    return netplan.Radio(name, ranges, netplan.RATES[driver], set_rate=not own)


def plan_view(plan: netplan.Plan, dwell: float) -> dict:
    """A plan as the dashboard and the command line show it."""
    radios: list[dict[str, Any]] = []
    for name, looks in plan.looks.items():
        search = len(plan.of(name, "search"))
        visits = len(looks) - search
        radios.append(
            {
                "device": name,
                "looks": [x.view() for x in looks],
                "round_s": (visits + bool(search)) * dwell,
                "search_s": search * (visits + 1) * dwell if search else None,
                "fields": plan.fields(name, dwell) if looks else None,
            }
        )
    missed = [{"label": t.label, "frequency_hz": t.hz} for t in plan.missed]
    spans = lambda parts: [{"low_hz": lo, "high_hz": hi} for lo, hi in parts]  # noqa: E731
    return {
        "radios": radios,
        "missed": missed,
        "unreached": spans(plan.unreached),
        "later": spans(plan.later),
        "dwell": dwell,
    }


@dataclass
class Watch:
    """Radios that watch together, and what each of them does."""

    asked: tuple[str, ...]
    bands: tuple[netplan.Band, ...]
    dwell: float
    started: float
    follow: bool = True
    plan: netplan.Plan | None = None
    planned: float = 0.0
    left: dict[str, str] = field(default_factory=dict)  # radio -> why it is not with us
    gone: set[str] = field(default_factory=set)  # refused or taken away: not asked again
    later: set[str] = field(default_factory=set)  # of `gone`: joins when a planned run ends


class Coordinator:
    """Starts the jobs of a watch and changes them when the networks show more."""

    def __init__(self, manager: Any, clock: Callable[[], float] = time.time):
        self.manager, self.clock = manager, clock
        self.watch: Watch | None = None
        self.over: Watch | None = None  # the last one, ended because its radios were taken
        self.waiting: set[str] = set()  # radios of an automatic start that are not there yet
        self._lock = threading.RLock()

    # -- what was heard -------------------------------------------------------------

    def heard(
        self, hours: float = HOURS, boxes: tuple = (None,)
    ) -> tuple[dict, networks.Looks, dict[str, dict]]:
        """(the combined view, where radios listened, the newest word of each station)"""
        store = getattr(self.manager, "message_store", None)
        raw = {} if store is None else _raw(self.manager, store, hours, self.clock(), boxes)
        view, looks = self._build(raw)
        view["without_details"] = _without_details(raw)
        latest: dict[str, dict] = {}
        for found in raw.values():
            for station, word in found["latest"].items():
                if word["time"] >= latest.get(station, {"time": 0})["time"]:
                    latest[station] = word
        return view, looks, latest

    def _build(self, raw: dict[str, dict]) -> tuple[dict, networks.Looks]:
        config = self.manager.config
        stations = {**config.stations, **self.manager.quick}
        plans = netplan.given_plans(config)
        return _join(raw, device_of(stations), plans)

    def hour(self, hour: int) -> tuple[dict, networks.Looks]:
        """The combined view of one finished clock hour, for the history."""
        store = self.manager.message_store
        readers = {name: module.reader(self.manager) for name, module in READERS.items()}
        return self._build({name: r.hour(store, hour) for name, r in readers.items()})

    # -- radios -----------------------------------------------------------------------

    def radio(self, name: str) -> netplan.Radio:
        """A radio that can take part now; PlanError with the reason when it cannot."""
        try:
            why = capabilities.why_not(self.manager, name, FEATURE)
        except ValueError as exc:
            raise netplan.PlanError(str(exc)) from None
        if why:
            raise netplan.PlanError(f"{name}: {why}")
        r = self.manager.resolved[name]
        return radio_of(name, r.spec, r.device.driver)

    def radios(self) -> list[dict]:
        out = []
        for name in self.manager.config.devices:
            row: dict[str, Any] = {"device": name, "ok": True, "now": self._runs(name)}
            try:
                row["width_hz"] = self.radio(name).width
            except netplan.PlanError as exc:
                row.update(ok=False, why=str(exc).removeprefix(f"{name}: "))
            out.append(row)
        return out

    def _runs(self, name: str) -> str | None:
        """The station that has the radio now."""
        r = self.manager.resolved.get(name)
        if r is None or r.device is None:
            return None
        jobs = self.manager.supervisor.active_on(r.device.key)
        return jobs[0].name if jobs else None

    def _choose(self, names: Any, bands: Any, dwell: Any) -> tuple:
        if not isinstance(names, list | tuple) or not all(isinstance(n, str) for n in names):
            raise netplan.PlanError("radios is a list of device names")
        if not names:
            raise netplan.PlanError("pick at least one radio")
        chosen = netplan.parse_bands(bands)
        radios = [self.radio(n) for n in dict.fromkeys(names)]
        for r in radios:
            if chosen and not any(r.reaches(b.low) or r.reaches(b.high) for b in chosen):
                raise netplan.PlanError(f"{r.name}: reaches none of the chosen bands")
        return radios, chosen, netplan.parse_dwell(dwell)

    # -- plan, start, stop ---------------------------------------------------------------

    def _plan(self, radios: list[netplan.Radio], bands: Iterable[netplan.Band], follow: bool):
        view, looks, _ = self.heard()
        targets = networks.targets(view, looks, bands, follow)
        return netplan.plan(radios, targets, bands, looks.last()), targets

    def preview(self, names: Any, bands: Any, dwell: Any, follow: Any = True) -> dict:
        radios, chosen, seconds = self._choose(names, bands, dwell)
        plan, _ = self._plan(radios, chosen, follow is not False)
        return plan_view(plan, seconds)

    def start(self, names: Any, bands: Any, dwell: Any, follow: Any = True) -> dict:
        """Start a watch, or change the running one to these radios and bands."""
        radios, chosen, seconds = self._choose(names, bands, dwell)
        plan, _ = self._plan(radios, chosen, follow is not False)
        with automation_session(self.manager) as tx, self._lock:
            if tx is not None:
                raise NotNow("a transmission has the radios: start again when it is over")
            asked = tuple(r.name for r in radios)
            if last := self.watch or self.over:
                for name in set(last.asked) - set(asked):
                    self._stop_job(name)
            self.over = None
            self.waiting = set()
            self.watch = Watch(asked, chosen, seconds, self.clock(), follow is not False)
            self._apply(plan)
            if not (self.watch.plan and self.watch.plan.looks) and not self.watch.later:
                reasons = "; ".join(f"{n}: {why}" for n, why in self.watch.left.items())
                self.watch = None
                raise NotNow(f"no radio started. {reasons}")
            return {"started": list(self.watch.plan.looks), "problems": dict(self.watch.left)}

    def stop(self) -> list[str]:
        with self._lock:
            self.waiting = set()
            last, self.watch, self.over = self.watch or self.over, None, None
            return [name for name in last.asked if self._stop_job(name)] if last else []

    def _stop_job(self, name: str) -> bool:
        m, station = self.manager, station_name(name)
        job = m.supervisor.get(station)
        if job is None or m.station(station) is None:
            return False
        if job.state not in LIVE:
            m.stopped.add(station)  # the scheduled run that has the radio must not start it again
            return False
        m.stop_station(station)
        return True

    def _station(self, name: str, plan: netplan.Plan, dwell: float) -> Station:
        radio = self.radio(name)
        return Station(
            station_name(name),
            name,
            "sdrdsp",
            rate=int(radio.rate) if radio.set_rate else None,
            autostart=False,
            extra=plan.fields(name, dwell),
        )

    def _apply(self, plan: netplan.Plan) -> None:
        """Start or restart the jobs whose part changed. A refused radio leaves the watch."""
        from .manager import RadioKept, StationError

        watch = self.watch
        watch.later = set()
        looks = {}
        for name, mine in plan.looks.items():
            if not mine:
                watch.left[name] = "nothing to do for it in the chosen bands"
                watch.gone.add(name)
                continue
            try:
                st = self._station(name, plan, watch.dwell)
                job = self.manager.supervisor.get(st.name)
                same = self.manager.quick.get(st.name) == st and job is not None
                if not (same and job.state in LIVE):
                    self._start_job(st)
            except RadioKept as kept:
                watch.left[name] = str(kept)
                watch.gone.add(name)
                if kept.info["later"]:
                    watch.later.add(name)
                continue
            except (StationError, DeviceBusy, ValueError) as exc:
                watch.left[name] = str(exc)
                watch.gone.add(name)
                continue
            looks[name] = mine
            watch.left.pop(name, None)
        watch.plan = replace(plan, looks=looks)
        watch.planned = self.clock()

    def _start_job(self, st: Station) -> None:
        """A radio with a planned run joins when that is over (docs/radio-plan.md): a
        recording is not worth less than a look at the networks."""
        run, who = self.manager.planned(st.device), origin.current()
        if run is None or run.station == st.name or who.radio == "take":
            self.manager.start_quick(st)
            return
        with origin.by(
            who.kind or "program", who.name, where=who.where, account=who.account, radio="after"
        ):
            self.manager.start_quick(st)

    # -- while it runs --------------------------------------------------------------------

    def _absent(self, name: str) -> str | None:
        """Why a radio of the watch is not listening for it, or None. Fills `gone`."""
        watch, m, station = self.watch, self.manager, station_name(name)
        if name in m.freed:
            why = "freed for another program"
        elif self._runs(name) not in (None, station) or station not in m.quick:
            why = f"runs {self._runs(name) or 'something else'} now"
        elif station in m.stopped:
            why = "stopped by hand"
        else:
            job = m.supervisor.get(station)
            if job is not None and job.state in LIVE:
                return None
            return "its job ended: see the station's log"  # recovery may bring it back
        watch.gone.add(name)
        return why

    def _returned(self) -> None:
        """Count a radio again whose job somebody started again, as the scheduler does
        after its run. A watch that had lost all its radios goes on with it."""
        watch, m = self.watch or self.over, self.manager
        if watch is None:
            return
        for name in list(watch.gone):
            station = station_name(name)
            if name in m.freed or station in m.stopped or station not in m.quick:
                continue
            if self._runs(name) == station:
                watch.gone.discard(name)
                watch.left.pop(name, None)
                self.watch, self.over = watch, None

    def _present(self) -> tuple[Watch, list[netplan.Radio]] | None:
        """The watch and its radios when it is time for a new plan."""
        with self._lock:
            self._returned()
            watch = self.watch
            if watch is None:
                return None
            for name in watch.asked:
                if name in watch.gone:
                    continue
                if why := self._absent(name):
                    watch.left[name] = why
                else:
                    watch.left.pop(name, None)
            here = [n for n in watch.asked if n not in watch.left]
            if not here:
                if set(watch.asked) <= watch.gone:
                    self.watch, self.over = None, watch
                return None
            changed = set(here) != set(watch.plan.looks)
            if not changed and self.clock() - watch.planned < REPLAN_S:
                return None
            try:
                return watch, [self.radio(n) for n in here]
            except netplan.PlanError:  # unplugged this moment: its job is about to end
                return None

    def tick(self) -> None:
        """One look at the radios and at what they found."""
        self._join_waiting()
        with automation_session(self.manager) as tx:
            found = self._present() if tx is None else None
        if found is None:
            return
        watch, radios = found
        # Reading the store takes a moment: a transmission need not wait for it.
        plan, targets = self._plan(radios, watch.bands, watch.follow)
        with automation_session(self.manager) as tx, self._lock:
            if tx is not None or self.watch is not watch:
                return
            if any(r.name not in watch.gone and self._absent(r.name) for r in radios):
                return  # somebody took a radio meanwhile: the next look sorts it out
            if watch.plan.looks.keys() != plan.looks.keys() or netplan.better(
                watch.plan, plan, targets
            ):
                self._apply(plan)

    def _join_waiting(self) -> None:
        """Radios of an automatic start join once they are there, if nothing else has them."""
        with self._lock:
            waiting = {n for n in self.waiting if n not in self.manager.freed}
            self.waiting = waiting
            with_us = (
                [n for n in self.watch.asked if n not in self.watch.gone] if self.watch else []
            )
        ready = [n for n in sorted(waiting) if self._idle(n)]
        if not ready:
            return
        m = self.manager
        conf = netplan.parse_conf(m.config.sections.get(NAME), m.config.devices)
        try:
            self.start([*with_us, *ready], [b.id for b in conf.bands], conf.dwell, conf.follow)
        except netplan.PlanError as exc:
            log.warning("the network watch did not start: %s", exc)
        else:
            self.waiting = waiting - set(ready)

    def _idle(self, name: str) -> bool:
        try:
            self.radio(name)
        except netplan.PlanError:
            return False
        return self._runs(name) is None

    # -- for the dashboard ------------------------------------------------------------------

    def view(self, latest: dict[str, dict]) -> dict | None:
        with self._lock:
            self._returned()
            watch = self.watch
            if watch is None:
                return None
            out = plan_view(watch.plan, watch.dwell)
            for row in out["radios"]:
                del row["fields"]
                job = self.manager.supervisor.get(station_name(row["device"]))
                row["station"] = station_name(row["device"])
                row["state"] = job.state if job else "stopped"
                word = latest.get(row["station"])  # an earlier watch had the same station
                row["latest"] = word if word and word["time"] >= watch.started else None
            return {
                **out,
                "asked": list(watch.asked),
                "bands": [b.id for b in watch.bands],
                "follow": watch.follow,
                "started": watch.started,
                "planned": watch.planned,
                "left": [
                    {"device": n, "why": self._left_why(n, why)} for n, why in watch.left.items()
                ],
            }

    def _left_why(self, name: str, why: str) -> str:
        """The reason as it is by now: what took the radio may have ended since."""
        if name in self.watch.gone and why.startswith("runs ") and self._runs(name) is None:
            return "another station took it. It is free again: start the watch again to use it"
        return why


def bands_view(chosen: Iterable[netplan.Band]) -> list[dict]:
    """The bands to pick from, the box's own ones included."""
    on = list(chosen)
    every = [*netplan.BANDS, *(b for b in on if b not in netplan.BANDS)]
    return [
        {"id": b.id, "label": b.label, "low_hz": b.low, "high_hz": b.high,
         "systems": list(b.systems), "on": b in on}
        for b in every
    ]  # fmt: skip


class NetWatch(Extension):
    name = NAME
    script = "netwatch.js"
    page = "decode"

    def __init__(self, manager: Any, config: Any, autostart: bool = True):
        self.manager, self.config, self.autostart = manager, config, autostart
        self.conf = netplan.parse_conf(config.sections.get(NAME), config.devices)
        self.watch = Coordinator(manager)
        self.demo = bool(getattr(getattr(manager, "settings", None), "demo", False))
        self.history = nethistory.Keeper(self._history_path, self.watch.hour)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def attach(self, manager: Any) -> None:
        manager.subscribe("reloaded", self._reloaded)

    def _history_path(self) -> Any:
        """Beside the messages; None without a store. The demo makes its days up in memory."""
        store = getattr(self.manager, "message_store", None)
        if self.demo or store is None:
            return ":memory:" if self.demo else None
        return ":memory:" if store.path == ":memory:" else nethistory.path_beside(store.path)

    def past(self, days: float) -> dict:
        """The answer of /api/netwatch/history."""
        if self.demo and (history := self.history.history()).last_hour() is None:
            from .netdemo import fill_history

            fill_history(history, self.history.clock())
        found = self.history.answer(days)
        note = self.history.note
        return {"store": found is not None, **(found or {"networks": []}), "note": note}

    def _reloaded(self, config: Any) -> None:
        self.config = config
        self.conf = netplan.parse_conf(config.sections.get(NAME), config.devices)

    def start(self) -> None:
        if self.conf.autostart and self.autostart:
            self.watch.waiting = set(self.conf.radios)
        until = time.monotonic() + BOOT_WAIT_S

        def loop() -> None:
            while True:
                try:
                    self.watch.tick()
                    if time.monotonic() > until:
                        self.watch.waiting = set()
                except Exception:  # the next look may work; the reason belongs in the log
                    log.exception("the network watch could not look at its radios")
                if self._stop.wait(TICK_S):
                    return

        self._thread = threading.Thread(target=loop, name=NAME, daemon=True)
        self._thread.start()
        if not self.demo:
            self.history.start()

    def stop(self) -> None:
        self._stop.set()
        self.history.stop()
        if self._thread:
            self._thread.join(5)

    def state(self, hours: float, box: str | None = None) -> dict:
        """Everything the panel shows. `box`: the networks as a paired box heard them, or
        ALL_BOXES for every one together. The radios and their plan are always our own."""
        store = getattr(self.manager, "message_store", None)
        boxes = whose(store, box)
        view, looks, latest = self.watch.heard(hours)
        if boxes != (None,):
            with _of_others(boxes):
                view, looks, _ = self.watch.heard(hours, boxes)
        watch = self.watch.view(latest)
        bands = netplan.parse_bands(watch["bands"]) if watch else self.conf.bands
        return {
            "hours": hours,
            "box": box or None,
            "boxes": list(store.boxes()) if store is not None else [],
            "store": store is not None,
            **view,
            "looks": looks.view(),
            "bands": bands_view(bands),
            "radios": self.watch.radios(),
            "defaults": {
                "radios": list(self.conf.radios),
                "dwell": self.conf.dwell,
                "follow": self.conf.follow,
            },
            "watch": watch,
            "notes": tetra.region_notes(self.config),
        }

    def routes(self, app: Any) -> None:
        from fastapi import Body, HTTPException

        def asked(body: dict) -> tuple:
            return (
                body.get("radios") or list(self.conf.radios),
                body.get("bands") or [b.id for b in self.conf.bands],
                body.get("dwell") or self.conf.dwell,
                body.get("follow", self.conf.follow),
            )

        def answer(fn: Callable, body: dict) -> dict:
            try:
                return fn(*asked(body))
            except netplan.PlanError as exc:
                raise HTTPException(409 if isinstance(exc, NotNow) else 422, str(exc)) from None

        @app.get("/api/netwatch")
        def state(hours: float = HOURS, box: str | None = None):
            hours = max(0.1, min(hours, monitors.MAX_HOURS))
            try:
                return self.state(hours, box)
            except OtherBox as exc:
                raise HTTPException(exc.status, str(exc)) from None

        @app.get("/api/netwatch/history")
        def history(days: float = 7.0):
            return self.past(max(1.0, min(days, float(nethistory.MAX_DAYS))))

        @app.post("/api/netwatch/plan")
        def plan(body: dict = Body(default={})):  # noqa: B008
            return answer(self.watch.preview, body)

        @app.post("/api/netwatch/start")
        def start(body: dict = Body(default={})):  # noqa: B008
            return answer(self.watch.start, body)

        @app.post("/api/netwatch/stop")
        def stop():
            return {"stopped": self.watch.stop()}

    def status(self) -> dict | None:
        watch = self.watch.watch
        return {"watching": list(watch.plan.looks)} if watch and watch.plan else None


def make_extension(args, config, manager) -> NetWatch:
    return NetWatch(manager, config, autostart=not getattr(args, "no_autostart", False))


# -- CLI ------------------------------------------------------------------------------------


def add_commands(sub) -> None:
    p = sub.add_parser(
        NAME, help="DMR, TETRA and TETRAPOL networks heard by several radios together"
    )
    nsub = p.add_subparsers(dest="netwatch_command", required=True)
    show = nsub.add_parser("show", help="one view per network from the stored results")
    plan = nsub.add_parser("plan", help="which radio would watch what (starts nothing)")
    summary = nsub.add_parser(
        "summary", help="how complete the view is, without names and frequencies"
    )
    for q in (show, plan, summary):
        q.add_argument("--hours", type=float, default=HOURS, help="results of the last hours")
        q.add_argument("--json", action="store_true")
        q.add_argument(
            "--db", help="message database (default: the stations file's, else the box's)"
        )
    for q in (show, summary):
        boxes = q.add_mutually_exclusive_group()
        boxes.add_argument("--box", help="what this paired box heard (docs/fleet.md)")
        boxes.add_argument(
            "--all-boxes",
            dest="box",
            action="store_const",
            const=ALL_BOXES,
            help="this box and every paired one together",
        )
    show.set_defaults(func=cmd_show)
    plan.add_argument("--radio", action="append", help="a device of the stations file, repeat it")
    plan.add_argument("--band", action="append", help="an id from `netwatch bands`, repeat it")
    plan.add_argument("--dwell", type=float, help="seconds per slice (default 10)")
    plan.add_argument(
        "--no-follow", action="store_true", help="stay in the bands, wherever a network leads"
    )
    plan.set_defaults(func=cmd_plan)
    summary.set_defaults(func=cmd_summary)
    past = nsub.add_parser("history", help="sites and their load over days")
    past.add_argument("--days", type=float, default=7.0, help="how far back (default 7)")
    past.add_argument("--json", action="store_true")
    past.add_argument("--db", help="message database; the history lies beside it")
    past.set_defaults(func=cmd_history)
    nsub.add_parser("bands", help="the bands to choose from").set_defaults(func=cmd_bands)


NOTHING = "No DMR, TETRA or TETRAPOL network heard in this period.\n"
TOO_LONG = "they were too long to hand over. Up to 0.24.0 a box hands over 8 kB, since then 32 kB."


def _stored(args) -> tuple[Any, dict, networks.Looks]:
    """The configuration and the combined view of the stored results."""
    from . import config as cfg
    from .store import default_path, open_to_read

    conf = cfg.load(args.config)
    raw, asked = {}, getattr(args, "box", None)
    store = open_to_read(default_path(conf, args.db))
    try:
        boxes = whose(store, asked)
        with _of_others(boxes):
            if store is not None:
                raw = _raw(SimpleNamespace(), store, max(0.1, args.hours), time.time(), boxes)
            view, looks = _join(raw, device_of(conf.stations), netplan.given_plans(conf))
    finally:
        if store is not None:
            store.close()
    return conf, {**view, "without_details": _without_details(raw)}, looks


def _note_missing(view: dict, out) -> None:
    if n := view["without_details"]:
        out.write(f"{n} results of other boxes came without their details: {TOO_LONG}\n")


def _state(ch: dict) -> str:
    if ch["state"] == networks.HEARD:
        return ", ".join(
            r["device"] + (f" {r['level_db']:g} dB" if r["level_db"] is not None else "")
            for r in ch["radios"]
        )
    if ch.get("given_up"):
        return f"not heard in {ch['looks']} looks, given up"
    if ch["state"] == networks.COVERED:
        return f"not heard ({ch['looked']['device']} looked)"
    return "no radio covers it" if ch["state"] == networks.NOT_COVERED else "frequency not known"


def cmd_show(args, out) -> int:
    from . import config as cfg
    from .cli import _table

    try:
        _, view, looks = _stored(args)
    except (cfg.ConfigError, OtherBox) as exc:
        out.write(f"error: {exc}\n")
        return 2
    if args.json:
        out.write(json.dumps({**view, "looks": looks.view()}) + "\n")
        return 0
    if not view["networks"] and not view["others"]:
        out.write(NOTHING)
        _note_missing(view, out)
        return 1
    for net in view["networks"]:
        about = [f"{len(net['sites'])} sites", f"{net['heard']} channels heard"]
        if net["gaps"]:
            about.append(f"{net['gaps']} announced that no radio covers")
        out.write(f"{net['system'].upper()} {net['id']}: {', '.join(about)}\n")
        rows = [["  MHZ", "ROLE", "HANDED OUT", "ENCRYPTION", "HEARD BY"]]
        for ch in net["channels"]:
            hz = ch["frequency_hz"]
            number = f" ({ch['number']}, {_known_from(ch)})" if hz and ch.get("number") else ""
            mhz = f"  {hz / 1e6:.5f}{number}" if hz else f"  channel {ch.get('number') or '?'}"
            times = str(ch["handed_out"] or "")
            rows.append([mhz, ch["role"], times, ch["encryption"] or "", _state(ch)])
        _table(rows, out)
    if view["others"]:
        out.write("Channels that name no network:\n")
        rows = [["  MHZ", "SYSTEM", "ENCRYPTION", "HEARD BY"]]
        for ch in view["others"]:
            mhz = f"  {ch['frequency_hz'] / 1e6:.5f}"
            rows.append([mhz, ch["system"].upper(), ch["encryption"] or "", _state(ch)])
        _table(rows, out)
    _note_missing(view, out)
    return 0


KNOWN_FROM = {
    "plan": "sent by the site",
    "given": "your list",
    "neighbour": "a neighbour names it",
    "own": "named by the site",
    "timing": "calls begin when it is handed out",
    "rule": "guessed from the others",
}


def _known_from(ch: dict) -> str:
    return KNOWN_FROM[ch["number_by"][0]]


def cmd_summary(args, out) -> int:
    """Counts only: what a test on a real network found, fit for an issue."""
    from . import config as cfg

    try:
        _, view, _ = _stored(args)
    except (cfg.ConfigError, OtherBox) as exc:
        out.write(f"error: {exc}\n")
        return 2
    found = [networks.summary(net) for net in view["networks"]]
    if args.json:
        out.write(json.dumps({"hours": args.hours, "networks": found}) + "\n")
        return 0 if found else 1
    if not found:
        out.write(NOTHING)
        _note_missing(view, out)
        return 1
    for k, n in enumerate(found, 1):
        unit = "sites" if n["system"] == "dmr" else "cells"
        out.write(f"Network {k}, {n['system'].upper()}\n")
        out.write(f"  {unit}: {n['sites']} known, {n['sites_heard']} heard\n")
        a = n["announced"]
        out.write(
            f"  announced as neighbours: {a['all']}, of which {a['heard']} heard, "
            f"{a['in_vain']} looked for in vain, {a['not_looked']} not looked for yet, "
            f"{a['no_frequency']} without a frequency\n"
        )
        out.write(f"  channels: {n['channels_heard']} heard, {n['handed_out']} handed out\n")
        if n["system"] == "tetra":
            same = {0: "not said", 1: "the same on all cells"}.get(n["security"], "different")
            out.write(f"  security class: {same}\n")
        elif n["numbers"]:
            x = n["numbers"]
            how = ", ".join(f"{times} {KNOWN_FROM[by]}" for by, times in x["by"].items())
            out.write(
                f"  channel numbers: {x['named']} named, {x['placed']} with a frequency"
                f"{f' ({how})' if how else ''}, {x['confirmed']} heard there, "
                f"{x['disputed']} contradicted\n"
            )
    _note_missing(view, out)
    return 0


def cmd_history(args, out) -> int:
    from . import config as cfg
    from .cli import _table
    from .store import default_path

    try:
        conf = cfg.load(args.config)
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    path = nethistory.path_beside(default_path(conf, args.db))
    if not path.exists():
        out.write("No history yet: the running dashboard writes it, an hour at a time.\n")
        return 1
    history = nethistory.History(path, read_only=True)
    try:
        days = max(1.0, min(args.days, float(nethistory.MAX_DAYS)))
        found = nethistory.answer(history, days, time.time())
    finally:
        history.close()
    if args.json:
        out.write(json.dumps(found) + "\n")
        return 0
    if not found["networks"]:
        out.write(NOTHING)
        return 1
    for net in found["networks"]:
        name = f"{net['system'].upper()} {net['id'] or 'channels that name no network'}"
        unit = "channels" if not net["id"] else "sites" if net["system"] == "dmr" else "cells"
        busiest = max((x, h) for h, x in enumerate([x or 0 for x in net["by_hour"]]))
        about = f", busiest from {busiest[1]:02d}:00 to {(busiest[1] + 1) % 24:02d}:00"
        out.write(f"{name}: {len(net['sites'])} {unit}{about if busiest[0] else ''}\n")
        rows = [["  SITE", "MHZ", "CHANNELS", "LOAD", "HEARD", "FIRST", "LAST", ""]]
        for s in net["sites"]:
            heard = [x for x in s["heard"] if x is not None]
            rows.append(
                [
                    f"  {_site_name(net['system'], s)}",
                    f"{s['frequency_hz'] / 1e6:.5f}" if s["frequency_hz"] else "",
                    str(s["channels"]),
                    "" if s["mean_load"] is None else f"{s['mean_load'] * 100:.1f} %",
                    f"{sum(heard) / len(heard) * 100:.0f} %" if heard else "",
                    *(
                        time.strftime("%Y-%m-%d %H:%M", time.localtime(s[k]))
                        for k in ("first", "last")
                    ),
                    "" if s["state"] == "heard" else s["state"],
                ]
            )
        _table(rows, out)
    return 0


def _site_name(system: str, site: dict) -> str:
    if site["id"] is None:
        return "-"
    return f"{site['id'] / 1e6:.4f}" if system == "tetra" else str(site["id"])


def cmd_plan(args, out) -> int:
    from . import config as cfg
    from .cli import _table

    try:
        conf, view, looks = _stored(args)
        section = netplan.parse_conf(conf.sections.get(NAME), conf.devices)
        names = args.radio or section.radios
        if not names:
            raise netplan.PlanError("name the radios with --radio, once for each")
        if unknown := [n for n in names if n not in conf.devices]:
            raise netplan.PlanError(f"unknown device {unknown[0]!r}")
        radios = [radio_of(n, conf.devices[n]) for n in dict.fromkeys(names)]
        bands = netplan.parse_bands(args.band) if args.band else section.bands
        dwell = netplan.parse_dwell(args.dwell) if args.dwell else section.dwell
        follow = section.follow and not args.no_follow
        targets = networks.targets(view, looks, bands, follow)
        plan = netplan.plan(radios, targets, bands, looks.last())
    except (cfg.ConfigError, netplan.PlanError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    shown = plan_view(plan, dwell)
    if args.json:
        out.write(json.dumps(shown) + "\n")
        return 0
    rows = [["RADIO", "DOES", "SLICE", "FROM", "TO", "FOR"]]
    for r in shown["radios"]:
        for x in r["looks"]:
            what = "+".join(x["systems"]) + " " + format_hz(int(x["freq"]))
            span = [f"{x['low_hz'] / 1e6:.3f}", f"{x['high_hz'] / 1e6:.3f}"]
            rows.append([r["device"], x["role"], what, *span, "; ".join(x["labels"])[:60]])
    _table(rows, out)
    for m in shown["missed"]:
        out.write(f"No radio reaches {m['label']}\n")
    for part in shown["unreached"]:
        out.write(f"Not searched: {_span(part)}. No free radio reaches it\n")
    for part in shown["later"]:
        out.write(
            f"Not searched: {_span(part)}. A radio takes {netplan.MAX_SLICES} slices; "
            "add one or choose fewer bands. The next start begins there\n"
        )
    out.write("\nAs stations, if you want to keep this plan:\n")
    for r in shown["radios"]:
        if r["fields"]:
            radio = next(x for x in radios if x.name == r["device"])
            rate = {"rate": int(radio.rate)} if radio.set_rate else {}
            fields = {"device": radio.name, "run": "sdrdsp", **r["fields"], **rate}
            fields["autostart"] = False
            out.write(f"  nets-{r['device']}: {json.dumps(fields)}\n")
    return 0


def _span(part: dict) -> str:
    return f"{part['low_hz'] / 1e6:.3f} to {part['high_hz'] / 1e6:.3f} MHz"


def cmd_bands(args, out) -> int:
    from .cli import _table

    rows = [["BAND", "WHAT", "DEFAULT"]]
    for b in netplan.BANDS:
        rows.append([b.id, b.label, "yes" if b.id in netplan.DEFAULT_BANDS else ""])
    _table(rows, out)
    out.write("Your own: tetra:423M-428M, dmr:438M-440M or tetra+dmr:460M-470M\n")
    return 0
