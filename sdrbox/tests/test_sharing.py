"""Who gets a radio when two want it: planned runs, bookings, people and programs."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sdrbox.autopilot import Autopilot, parse_rules
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import DeviceBusy, LeaseManager
from sdrbox.manager import Manager, RadioKept, StationError
from sdrbox.scheduler import BOOKED, Run, Scheduler, SchedulerExtension
from sdrbox.supervisor import Supervisor
from sdrbox.txguard import GuardConfig, TxGuard

from sdrbox import config as cfg
from sdrbox import origin, satpass

T0 = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)  # a Thursday
DATA = Path(__file__).parent / "data"
BASE = {
    "devices": {
        "rtl": {"match": {"driver": "rtlsdr", "serial": "00000001"}},
        "airspy": {"match": {"driver": "airspy"}},
    },
    "stations": {
        "watch": {"device": "rtl", "run": "free"},
        "pagers": {"device": "rtl", "run": "free", "autostart": False},
        "aprs": {"device": "rtl", "run": "free", "autostart": False},
        "hf": {"device": "airspy", "run": "openwebrx", "profiles": ["40m"]},
        "meteor": {
            "device": "airspy",
            "run": "recorder",
            "freq": "137.9M",
            "rate": "2.5M",
            "autostart": False,
        },
    },
    "location": {"lat": 47.0, "lon": 8.0, "alt": 400},
}
PAGERS = {"p": {"station": "pagers", "at": "06:00", "duration": "20m"}}


class Clock:
    def __init__(self, t: datetime):
        self.t = t

    def __call__(self) -> datetime:
        return self.t

    def advance(self, **kw) -> datetime:
        self.t += timedelta(**kw)
        return self.t


@pytest.fixture
def clock():
    return Clock(T0)


@pytest.fixture
def manager():
    m = Manager(
        cfg.parse(BASE),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    m.autostart()
    yield m
    m.shutdown()


def on(m, device="rtl"):
    return {d["name"]: d["active"] for d in m.snapshot()["devices"]}[device]


def planned(manager, schedules, clock, **sections) -> Scheduler:
    conf = cfg.parse({**BASE, "schedules": schedules, **sections})
    manager.config = conf
    sch = Scheduler(
        conf,
        manager,
        clock=clock,
        tz=UTC,
        elements=satpass.ElementSource(file=DATA / "sats.tle"),
    )
    SchedulerExtension(sch).attach(manager)
    return sch


def die(manager, name, code=1, line="Unable to open AirSpy device"):
    """The program of a station gave up, as the supervisor leaves it."""
    manager.supervisor.stop(name)
    job = manager.supervisor.get(name)
    job.state, job.exit_code = "failed", code
    job.log.append(line)
    return job


# -- a run whose program dies ------------------------------------------------------


def test_a_run_whose_program_died_is_tried_again_in_its_window(manager, clock):
    sch = planned(manager, PAGERS, clock)
    sch.tick()
    die(manager, "pagers")
    sch.tick(clock.advance(seconds=5))
    (run,) = [r for r in sch.plan() if r.start == T0]
    assert run.status == "retrying" and "Unable to open AirSpy device" in run.reason
    assert on(manager) is None and "pagers ended" in sch.log[-1]["event"]
    sch.tick(clock.advance(seconds=10))
    assert on(manager) is None  # not before START_RETRY
    sch.tick(clock.advance(seconds=25))
    assert on(manager) == "pagers"
    assert sch.active["rtl"].previous == "watch"  # still known after the second start
    sch.tick(clock.advance(minutes=20))
    assert on(manager) == "watch" and sch.finished["p@20261210T060000Z"].status == "done"


def test_the_tries_of_a_dead_run_are_counted_and_the_radio_goes_back(manager, clock, monkeypatch):
    sch = planned(manager, PAGERS, clock)
    sch.tick()
    starts = []
    real = manager.start_station

    def spy(name, **kw):
        starts.append(name)
        return real(name, **kw)

    monkeypatch.setattr(manager, "start_station", spy)
    for _ in range(300):  # 25 minutes
        if on(manager) == "pagers":
            die(manager, "pagers")
        sch.tick(clock.advance(seconds=5))
        if sch.finished:
            break
    run = sch.finished["p@20261210T060000Z"]
    assert run.status == "failed" and "gave up after 20 more tries" in run.reason
    assert starts == ["pagers"] * 20 + ["watch"]
    assert on(manager) == "watch" and not sch.retrying


def test_a_last_try_that_fails_gives_the_radio_back(manager, clock, monkeypatch):
    sch = planned(manager, PAGERS, clock)
    sch.tick()
    clock.advance(minutes=19, seconds=20)
    die(manager, "pagers")
    sch.tick()
    real = manager.start_station

    def broken(name, **kw):
        if name == "pagers":
            raise StationError("rtl is busy")
        return real(name, **kw)

    monkeypatch.setattr(manager, "start_station", broken)
    sch.tick(clock.advance(seconds=30))  # ten seconds before the end
    run = sch.finished["p@20261210T060000Z"]
    assert run.status == "failed" and "rtl is busy" in run.reason
    assert on(manager) == "watch"


def test_a_program_that_is_not_installed_is_not_tried_again(manager, clock):
    sch = planned(manager, PAGERS, clock)
    sch.tick()
    die(manager, "pagers").missing = "multimon-ng"
    sch.tick(clock.advance(seconds=5))
    run = sch.finished["p@20261210T060000Z"]
    assert run.status == "failed" and "multimon-ng" in run.reason
    assert on(manager) == "watch"


def test_a_dead_run_is_not_tried_during_a_transmission(manager, clock):
    sch = planned(manager, PAGERS, clock)
    sch.tick()
    guard = TxGuard(manager, GuardConfig(pause=("watch",)))
    die(manager, "pagers")
    sch.tick(clock.advance(seconds=5))
    guard.begin(145_000_000)
    for _ in range(5):
        sch.tick(clock.advance(seconds=31))
        assert on(manager) is None
    (run,) = [r for r in sch.plan() if r.start == T0]
    assert run.status == "retrying" and "transmission" in run.reason
    guard.end()
    sch.tick(clock.advance(seconds=31))
    assert on(manager) == "pagers"


def test_a_run_paused_by_a_transmission_is_not_cut_short(manager, clock):
    sch = planned(manager, PAGERS, clock)
    sch.tick()
    guard = TxGuard(manager, GuardConfig(pause=("pagers",)))
    guard.begin(145_000_000)
    sch.tick(clock.advance(seconds=5))
    assert "rtl" in sch.active and not sch.finished
    guard.end()
    sch.tick(clock.advance(seconds=5))
    assert on(manager) == "pagers" and "rtl" in sch.active


@pytest.mark.parametrize("how", ["started", "freed"])
def test_a_dead_run_leaves_a_radio_that_somebody_took(manager, clock, how):
    sch = planned(manager, PAGERS, clock)
    sch.tick()
    die(manager, "pagers")
    sch.tick(clock.advance(seconds=5))
    if how == "started":
        manager.start_station("aprs")
    else:
        manager.free_device("rtl")
    sch.tick(clock.advance(seconds=31))
    run = sch.finished["p@20261210T060000Z"]
    assert run.status == "failed" and run.reason.startswith("cut short")
    assert on(manager) == ("aprs" if how == "started" else None)
    sch.tick(clock.advance(minutes=30))
    assert on(manager) == ("aprs" if how == "started" else None)


def test_a_start_that_fails_half_way_gives_the_radio_back(manager, clock, monkeypatch):
    """What ran is stopped already when the radio turns out to be held by somebody."""
    sch = planned(manager, PAGERS, clock)
    real = manager.supervisor.start

    def busy(name, device, *args, **kw):
        if name == "pagers":
            raise DeviceBusy(device, "spectrum")
        return real(name, device, *args, **kw)

    monkeypatch.setattr(manager.supervisor, "start", busy)
    sch.tick()
    assert on(manager) is None
    sch.tick(clock.advance(seconds=31))
    sch.tick(clock.advance(minutes=20))
    assert sch.finished["p@20261210T060000Z"].status == "failed"
    assert on(manager) == "watch"


# -- a run that somebody ends -------------------------------------------------------


@pytest.mark.parametrize(
    ("act", "why", "after"),
    [
        (lambda m: m.start_station("aprs"), "aprs was started on rtl", "aprs"),
        (lambda m: m.stop_station("pagers"), "pagers was stopped by hand", None),
        (lambda m: m.free_device("rtl"), "rtl was freed", None),
    ],
)
def test_a_run_that_somebody_ends_is_not_called_done(manager, clock, act, why, after):
    ended = []
    manager.subscribe("run_finished", lambda run: ended.append(run))
    sch = planned(manager, PAGERS, clock)
    sch.tick()
    act(manager)
    sch.tick(clock.advance(minutes=4))
    run = sch.finished["p@20261210T060000Z"]
    assert run.status == "failed" and run.reason == f"cut short after 4 min: {why}"
    assert not sch.active and ended == [run]
    assert run.end == T0 + timedelta(minutes=20)  # the plan, not the cut
    sch.tick(clock.advance(minutes=30))
    assert on(manager) == after


def test_a_run_cut_by_somebody_at_its_very_end_says_so_too(manager, clock):
    sch = planned(manager, PAGERS, clock)
    sch.tick()
    manager.start_station("aprs")
    sch.tick(clock.advance(minutes=20))
    assert sch.finished["p@20261210T060000Z"].status == "failed"
    assert on(manager) == "aprs"


def test_a_station_that_ran_already_goes_on_after_the_run(manager, clock):
    sch = planned(manager, {"w": {"station": "watch", "at": "06:00", "duration": "5m"}}, clock)
    job = manager.supervisor.get("watch")
    sch.tick()
    assert sch.active["rtl"].previous is None
    sch.tick(clock.advance(minutes=5))
    assert sch.finished["w@20261210T060000Z"].status == "done"
    assert on(manager) == "watch" and manager.supervisor.get("watch") is job


def test_a_radio_that_was_freed_is_free_again_after_a_run(manager, clock):
    sch = planned(manager, PAGERS, clock)
    manager.free_device("rtl")
    sch.tick()
    assert on(manager) == "pagers"
    sch.tick(clock.advance(minutes=20))
    assert on(manager) is None and "rtl" in manager.freed


# -- rules and recovery beside a run -------------------------------------------------


def pilot_with(manager, clock, rules=None):
    return Autopilot(
        manager,
        rules=parse_rules(rules or {}, manager.config.stations),
        clock=lambda: clock().timestamp(),
    )


def test_a_rule_that_ends_during_a_run_does_not_leave_its_station_on(manager, clock):
    sch = planned(manager, {"p": {"station": "pagers", "at": "06:10", "duration": "20m"}}, clock)
    pilot = pilot_with(manager, clock, {"net": {"kind": "aprs", "start": "aprs", "for": "15m"}})
    pilot._start_for(pilot.rules["net"], None)
    assert on(manager) == "aprs" and pilot.runs["rtl"].previous == "watch"
    sch.tick(clock.advance(minutes=10))
    assert on(manager) == "pagers" and sch.active["rtl"].previous == "aprs"
    clock.advance(minutes=6)
    pilot.tick()  # the rule's time is over, while the planned run has the radio
    sch.tick(clock.advance(minutes=14))
    assert on(manager) == "watch"


def test_recovery_leaves_the_station_of_a_run_to_the_schedule(manager, clock):
    sch = planned(manager, PAGERS, clock)
    pilot = pilot_with(manager, clock)
    sch.tick()
    die(manager, "pagers")
    sch.tick(clock.advance(seconds=5))
    pilot.tick()
    assert not pilot.recovering
    assert manager.recover_station("pagers", "rtl") is False


def test_a_schedule_can_be_told_to_wait_for_an_idle_radio(manager, clock):
    sch = planned(manager, {"p": {**PAGERS["p"], "preempt": False}}, clock)
    manager.start_station("aprs")
    sch.tick()
    assert on(manager) == "aprs"
    (run,) = [r for r in sch.plan() if r.start == T0]
    assert run.status == "retrying" and "runs aprs" in run.reason
    manager.stop_station("aprs")
    sch.tick(clock.advance(seconds=31))
    assert on(manager) == "pagers"


def test_a_schedule_told_to_wait_still_takes_the_start_at_boot_station(manager, clock):
    sch = planned(manager, {"p": {**PAGERS["p"], "preempt": False}}, clock)
    sch.tick()
    assert on(manager) == "pagers" and sch.active["rtl"].previous == "watch"


# -- bookings in the plan ---------------------------------------------------------------


def booking(start, minutes, station="pagers", device="rtl", ident="1", note="test"):
    return Run(
        f"booking-{ident}", station, device, start, start + timedelta(minutes=minutes),
        BOOKED, booking=ident, note=note,
    )  # fmt: skip


def test_a_booking_wins_over_every_planned_run(manager, clock):
    sch = planned(
        manager,
        {"vip": {"station": "aprs", "at": "06:10", "duration": "20m", "priority": 999}},
        clock,
    )
    sch.booked = lambda: [booking(T0, 15)]
    (mine, vip) = sorted(sch.plan(window=timedelta(hours=1)), key=lambda r: r.start)
    assert mine.booking == "1" and mine.status == "planned"
    assert vip.status == "skipped" and vip.reason == "rtl is booked (test)"
    assert vip.lost_to == mine.id and vip.rule == "booked"
    sch.tick()
    assert on(manager) == "pagers"
    sch.tick(clock.advance(minutes=10))  # vip's time: left out once and for all
    sch.tick(clock.advance(minutes=5))
    assert on(manager) == "watch"


@pytest.mark.parametrize(
    ("a", "b", "rule"),
    [({}, {}, "first"), ({"priority": 3}, {}, "priority"), ({}, {"priority": 3}, "priority")],
)
def test_a_skipped_run_names_the_winner_and_the_rule(manager, clock, a, b, rule):
    sch = planned(
        manager,
        {
            "a": {"station": "pagers", "at": "06:10", "duration": "20m", **a},
            "b": {"station": "aprs", "at": "06:20", "duration": "20m", **b},
        },
        clock,
    )
    runs = {r.schedule: r for r in sch.plan(window=timedelta(hours=1))}
    (lost,) = [r for r in runs.values() if r.status == "skipped"]
    (won,) = [r for r in runs.values() if r.status == "planned"]
    assert lost.lost_to == won.id and lost.rule == rule


def test_run_now_ends_when_the_booking_begins(manager, clock):
    sch = planned(manager, {"p": {"station": "aprs", "at": "23:00", "duration": "1h"}}, clock)
    sch.booked = lambda: [booking(T0 + timedelta(minutes=10), 5)]
    run = sch.run_now("p")
    assert run.end == T0 + timedelta(minutes=10)
    sch.tick(clock.advance(minutes=10))
    assert on(manager) == "pagers"
    sch.tick(clock.advance(minutes=5))
    assert on(manager) == "watch"


# -- somebody presses Start ---------------------------------------------------------------


def asked(where="192.0.2.5", kind="person", radio=""):
    return origin.by(kind, "the dashboard", where=where, radio=radio)


def test_a_person_is_asked_before_a_run_is_cut_short(manager, clock):
    sch = planned(manager, PAGERS, clock)
    sch.tick()
    with asked() as who, pytest.raises(RadioKept, match="rtl runs the schedule p until 06:20"):
        manager.start_station("aprs")
    assert on(manager) == "pagers"
    assert who.kept["radio"] == "rtl" and who.kept["until"] == "2026-12-10T06:20:00+00:00"
    assert who.kept["after"] is True
    with asked(radio="take"):
        manager.start_station("aprs")
    assert on(manager) == "aprs"


def test_free_and_quick_starts_ask_too(manager, clock):
    sch = planned(manager, PAGERS, clock)
    sch.tick()
    quick = cfg.Station(name="spectrum@rtl", device="rtl", run="free")
    with asked(), pytest.raises(RadioKept):
        manager.start_quick(quick)
    assert "spectrum@rtl" not in manager.quick
    with asked(), pytest.raises(RadioKept):
        manager.free_device("rtl")
    assert on(manager) == "pagers"


def test_what_the_box_does_itself_is_not_asked(manager, clock):
    sch = planned(manager, PAGERS, clock)
    sch.tick()
    manager.start_station("aprs")
    assert on(manager) == "aprs"


def test_a_start_can_wait_until_the_run_is_over(manager, clock):
    sch = planned(manager, PAGERS, clock)
    sch.tick()
    with asked(radio="after") as who, pytest.raises(RadioKept, match="starts at 06:20"):
        manager.start_station("aprs")
    assert who.kept["later"] is True and on(manager) == "pagers"
    sch.tick(clock.advance(minutes=20))
    assert on(manager) == "aprs"


def test_a_quick_station_can_wait_too(manager, clock):
    sch = planned(manager, PAGERS, clock)
    sch.tick()
    quick = cfg.Station(name="listen@rtl", device="rtl", run="free")
    with asked(radio="after"), pytest.raises(RadioKept):
        manager.start_quick(quick)
    sch.tick(clock.advance(minutes=20))
    assert on(manager) == "listen@rtl"


def test_what_somebody_started_elsewhere_is_not_taken_without_a_question(manager):
    with asked("192.0.2.5"):
        manager.start_station("pagers")
        manager.start_station("aprs")  # the same person changes their mind
    with asked("192.0.2.9") as who, pytest.raises(RadioKept, match=r"started from 192\.0\.2\.5"):
        manager.start_station("pagers")
    assert who.kept["after"] is False
    with asked("192.0.2.9", radio="take"):
        manager.start_station("pagers")
    assert on(manager) == "pagers"


def test_who_started_a_station_is_known_after_a_run(manager, clock):
    sch = planned(manager, {"p": {"station": "pagers", "at": "06:10", "duration": "5m"}}, clock)
    with asked("192.0.2.5"):
        manager.start_station("aprs")
    sch.tick(clock.advance(minutes=10))
    sch.tick(clock.advance(minutes=5))
    assert on(manager) == "aprs" and manager.started_by["aprs"].where == "192.0.2.5"


def test_another_box_takes_only_a_radio_with_its_start_at_boot_station(manager):
    with asked(kind="box"):
        manager.start_station("pagers")
        assert on(manager) == "pagers"
    manager.start_station("aprs")
    with asked(kind="box"), pytest.raises(RadioKept, match="rtl runs aprs"):
        manager.start_station("pagers")


def test_a_radio_can_be_lent_to_a_program_outside(manager):
    quick = cfg.Station(name="listen@rtl", device="rtl", run="free")
    manager.start_quick(quick)
    job = manager.lend("rtl", "booked@rtl")
    assert job.state == "held" and on(manager) == "booked@rtl"
    assert "listen@rtl" in manager.quick  # it gets the radio back
    assert not manager.quick["booked@rtl"].autostart  # the dashboard would mark it "auto"
    with pytest.raises(StationError, match="unknown device"):
        manager.lend("nope", "booked@nope")
