"""A run that would be left out: another radio, a shorter time, no short return (issue 452)."""

from dataclasses import replace
from datetime import UTC, timedelta

import pytest
from sdrbox.radioplan import RadioPlan
from sdrbox.scheduler import ScheduleError, Scheduler, SchedulerExtension, parse_schedules
from test_radioplan import BASE, T0, clock, manager, on  # noqa: F401  (fixtures)

from sdrbox import config as cfg

# ruff: noqa: F811

TWO = {
    **BASE,
    "stations": {
        **BASE["stations"],
        "ism": {"device": "rtl", "run": "free", "autostart": False},
        "ism-air": {"device": "airspy", "run": "free", "autostart": False},
        "wide": {"device": "airspy", "run": "free", "autostart": False},
    },
}


def scheduler(schedules, manager=None, clock=None):
    conf = cfg.parse({**TWO, "schedules": schedules})
    if manager is not None:
        manager.config = conf
    sch = Scheduler(conf, manager, clock=clock or (lambda: T0), tz=UTC)
    if manager is not None:
        SchedulerExtension(sch).attach(manager)
    return sch


def planned(sch, hours=24):
    return {
        r.schedule: (r.status, r.device, f"{r.start:%H:%M}", f"{r.end:%H:%M}")
        for r in sch.plan(window=timedelta(hours=hours))
    }


LONG = {"station": ["ism-air", "ism"], "at": "07:00", "duration": "1h"}
VIP = {"station": "wide", "at": "07:50", "duration": "20m", "priority": 5}


def test_a_run_moves_to_another_radio_that_is_free():
    sch = scheduler({"long": LONG, "vip": VIP})
    assert planned(sch)["long"] == ("planned", "rtl", "07:00", "08:00")
    other = {"station": "watch", "at": "07:30", "duration": "5m", "priority": 5}
    got = planned(scheduler({"long": LONG, "vip": VIP, "other": other}))
    assert got["long"][:2] == ("skipped", "airspy")  # both are taken: as with one station
    assert planned(scheduler({"long": LONG}))["long"][1] == "airspy"  # the first one is free


def test_a_radio_that_is_not_plugged_in_comes_last(manager):
    sch = scheduler({"long": LONG}, manager)
    assert planned(sch)["long"][1] == "airspy"
    manager.resolved["airspy"] = replace(manager.resolved["airspy"], device=None)
    assert planned(sch)["long"][1] == "rtl"


def test_it_runs_there_and_can_be_started_there_by_hand(manager, clock):
    sch = scheduler({"long": LONG, "vip": VIP}, manager, clock)
    sch.tick(clock.advance(hours=1))
    assert on(manager) == "ism"
    sch.tick(clock.advance(hours=1))
    assert on(manager) == "watch" and sch.finished
    (done,) = [r for r in sch.finished.values() if r.schedule == "long"]
    assert done.status == "done" and done.id == "long@20261210T070000Z"
    sch.tick(clock.advance(hours=1))
    first = sch.run_now("long")
    assert first.device == "airspy"
    second = sch.run_now("long", clock.advance(seconds=1))
    assert second.device == "rtl"
    with pytest.raises(ScheduleError, match="busy"):
        sch.run_now("long", clock.advance(seconds=1))


@pytest.mark.parametrize(
    "vip, at_least, want",
    [
        (("07:50", "20m"), "30m", ("planned", "airspy", "07:00", "07:50")),  # its end is missing
        (("06:50", "20m"), "30m", ("planned", "airspy", "07:10", "08:00")),  # its beginning
        (("07:20", "10m"), "20m", ("planned", "airspy", "07:30", "08:00")),  # the longer part
        (("07:20", "10m"), "40m", ("skipped", "airspy", "07:00", "08:00")),  # too short for it
        (("07:50", "20m"), None, ("skipped", "airspy", "07:00", "08:00")),  # as it was
    ],
)
def test_a_run_is_shortened_when_its_schedule_allows_it(vip, at_least, want):
    long = {"station": "ism-air", "at": "07:00", "duration": "1h"}
    if at_least:
        long["at_least"] = at_least
    first = {"station": "wide", "at": vip[0], "duration": vip[1], "priority": 5}
    sch = scheduler({"long": long, "vip": first})
    assert planned(sch)["long"] == want
    run = next(r for r in sch.plan() if r.schedule == "long")
    assert run.id == "long@20261210T070000Z"  # the same run, whatever is left of it
    if want[0] == "planned":
        assert run.reason.startswith("shortened, the schedule vip has airspy")


def test_a_shortened_run_ends_in_time_and_is_not_done_twice(manager, clock):
    long = {"station": "ism-air", "at": "07:00", "duration": "1h", "at_least": "30m"}
    sch = scheduler({"long": long, "vip": VIP}, manager, clock)
    sch.tick(clock.advance(hours=1))
    assert on(manager, "airspy") == "ism-air"
    sch.tick(clock.advance(minutes=50))
    assert on(manager, "airspy") == "wide"
    sch.tick(clock.advance(minutes=20))
    assert on(manager, "airspy") == "hf"
    sch.tick(clock.advance(minutes=1))
    states = {r.schedule: r.status for r in sch.finished.values()}
    assert states == {"long": "done", "vip": "done"} and on(manager, "airspy") == "hf"


def test_another_radio_comes_before_a_shorter_time():
    sch = scheduler({"long": {**LONG, "at_least": "10m"}, "vip": VIP})
    assert planned(sch)["long"] == ("planned", "rtl", "07:00", "08:00")


PAIR = {
    "one": {"station": "ism", "at": "07:00", "duration": "10m"},
    "two": {"station": "pagers", "at": "07:11", "duration": "10m"},
}


def test_the_station_does_not_come_back_for_a_minute(manager, clock):
    sch = scheduler(PAIR, manager, clock)
    sch.tick(clock.advance(hours=1))
    assert on(manager) == "ism"
    sch.tick(clock.advance(minutes=10))
    assert on(manager) is None  # and not "watch", which would be cut off again
    now = RadioPlan(manager, sch, open_outside=lambda r: "").view()["radios"][0]["now"]
    assert now["text"] == "kept for the schedule two at 07:11" and now["back_to"] == "watch"
    sch.tick(clock.advance(minutes=1))
    assert on(manager) == "pagers" and sch.active["rtl"].previous == "watch"
    sch.tick(clock.advance(minutes=10))
    assert on(manager) == "watch" and not sch.between


def test_a_longer_break_is_worth_a_return(manager, clock):
    later = {**PAIR, "two": {**PAIR["two"], "at": "07:13"}}
    sch = scheduler(later, manager, clock)
    sch.tick(clock.advance(hours=1))
    sch.tick(clock.advance(minutes=10))
    assert on(manager) == "watch"


def test_the_radio_goes_back_when_the_next_run_does_not_come(manager, clock):
    sch = scheduler(PAIR, manager, clock)
    sch.tick(clock.advance(hours=1))
    sch.tick(clock.advance(minutes=10))
    sch.schedules = [s for s in sch.schedules if s.name != "two"]  # taken out of the file
    sch.tick(clock.advance(seconds=5))
    assert on(manager) == "watch" and not sch.between


def test_somebody_who_takes_the_radio_in_between_keeps_it(manager, clock):
    sch = scheduler(PAIR, manager, clock)
    sch.tick(clock.advance(hours=1))
    sch.tick(clock.advance(minutes=10))
    sch.schedules = [s for s in sch.schedules if s.name != "two"]
    manager.start_station("aprs")
    sch.tick(clock.advance(seconds=5))
    assert on(manager) == "aprs" and not sch.between


@pytest.mark.parametrize(
    "entry, message",
    [
        ({"station": ["ism", "nope"]}, "unknown station 'nope'"),
        ({"station": ["ism", "pagers"]}, "uses rtl too"),
        ({"station": []}, "one name, or a list"),
        ({"station": ["ism"] * 9}, "one name, or a list"),
        ({"station": [["ism"]]}, "unknown station"),
        ({"station": "ism", "at_least": "soon"}, "bad duration"),
    ],
)
def test_what_a_schedule_may_not_say(entry, message):
    conf = cfg.parse({**TWO, "schedules": {"x": {"at": "07:00", "duration": "5m", **entry}}})
    with pytest.raises(ScheduleError, match=message):
        parse_schedules(conf)
