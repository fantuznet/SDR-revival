import importlib.util
import io
import threading
import time
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.cli import main
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.paths import native
from sdrbox.scheduler import (
    CronRule,
    Run,
    ScheduleError,
    Scheduler,
    SchedulerExtension,
    make_extension,
    parse_duration,
    parse_schedules,
)
from sdrbox.supervisor import Supervisor
from sdrbox.txguard import GuardConfig, TxGuard
from sdrbox.web import create_app

from sdrbox import commands, satpass
from sdrbox import config as cfg

DATA = Path(__file__).parent / "data"
EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "stations.yaml"
T0 = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)  # a Thursday
needs_sgp4 = pytest.mark.skipif(
    importlib.util.find_spec("sgp4") is None, reason="needs sdrbox[sat]"
)


class Clock:
    def __init__(self, t: datetime):
        self.t = t

    def __call__(self) -> datetime:
        return self.t

    def advance(self, **kw) -> datetime:
        self.t += timedelta(**kw)
        return self.t


# -- parsing ----------------------------------------------------------------


def test_parse_duration():
    assert parse_duration(90) == timedelta(seconds=90)
    assert parse_duration("90") == timedelta(seconds=90)
    assert parse_duration("10m") == timedelta(minutes=10)
    assert parse_duration("1h30m") == timedelta(minutes=90)
    assert parse_duration("1h 15s") == timedelta(seconds=3615)
    for bad in ("", "soon", "10x", 0, "-5", True, "9" * 12 + "h", float("inf"), float("nan")):
        with pytest.raises(ScheduleError):
            parse_duration(bad)


def occ(rule: str, start=date(2026, 12, 7), end=date(2026, 12, 13)) -> list[str]:
    return [t.strftime("%a %H:%M") for t in CronRule.parse(rule).occurrences(start, end)]


def test_cron_rules():
    assert occ("06:30", end=date(2026, 12, 8)) == ["Mon 06:30", "Tue 06:30"]
    assert occ("daily 6:30,18:00", end=date(2026, 12, 7)) == ["Mon 06:30", "Mon 18:00"]
    assert len(occ("weekdays 07:00")) == 5 and "Sat 07:00" not in occ("weekdays 07:00")
    assert occ("weekends 09:15") == ["Sat 09:15", "Sun 09:15"]
    assert occ("mon,wed,friday 18:00") == ["Mon 18:00", "Wed 18:00", "Fri 18:00"]
    assert occ("fri-mon 12:00") == ["Mon 12:00", "Fri 12:00", "Sat 12:00", "Sun 12:00"]
    assert occ("tue-wed 12:00") == ["Tue 12:00", "Wed 12:00"]
    assert len(occ("every 30m", end=date(2026, 12, 7))) == 48
    assert occ("sun every 6h")[-4:] == ["Sun 00:00", "Sun 06:00", "Sun 12:00", "Sun 18:00"]
    assert occ("every 2 h", end=date(2026, 12, 7))[:2] == ["Mon 00:00", "Mon 02:00"]
    assert CronRule.parse(["06:00", "18:00"]).times == ((6, 0), (18, 0))
    for bad in ("", "weekdays", "someday 06:00", "25:00", "06:61", "every 0m", "every 5x",
                "mon-xyz 06:00"):  # fmt: skip
        with pytest.raises(ScheduleError):
            CronRule.parse(bad)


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


def conf_with(schedules: dict, **extra) -> cfg.Config:
    return cfg.parse({**BASE, "schedules": schedules, **extra})


def test_parse_schedules_and_errors():
    conf = conf_with(
        {
            "a": {"station": "pagers", "at": "07:00", "duration": "10m", "priority": 2},
            "b": {"station": "meteor", "satellite": "METEOR-M2-3"},
        }
    )
    a, b = parse_schedules(conf)
    assert a.kind == "cron" and a.device == "rtl" and a.priority == 2
    assert b.kind == "satellite" and b.satellites == ("METEOR-M2-3",)
    assert b.min_elevation == 10 and b.location == satpass.Location(47, 8, 400)
    bad = [
        ({"x": {"station": "nope", "at": "07:00", "duration": 5}}, "unknown station"),
        ({"x": {"station": "pagers", "duration": 5}}, "needs 'at'"),
        ({"x": {"station": "pagers", "at": "07:00"}}, "needs 'duration'"),
        ({"x": {"station": "meteor", "at": "07:00", "satellites": ["ISS"]}}, "either"),
        ({"x": "07:00"}, "mapping"),
        ({"x": {"station": "pagers", "at": "07:00", "duration": "x"}}, "bad duration"),
    ]
    for sched, msg in bad:
        with pytest.raises(ScheduleError, match=msg):
            parse_schedules(conf_with(sched))
    with pytest.raises(ScheduleError, match="location"):
        parse_schedules(
            cfg.parse(
                {
                    "devices": BASE["devices"],
                    "stations": BASE["stations"],
                    "schedules": {"x": {"station": "meteor", "satellites": ["ISS"]}},
                }
            )
        )
    with pytest.raises(ScheduleError):
        parse_schedules(conf_with([1]))  # type: ignore[arg-type]
    assert parse_schedules(cfg.parse({"devices": {}, "stations": {}})) == []


# -- planning ---------------------------------------------------------------


def tle_source():
    return satpass.ElementSource(file=DATA / "sats.tle")


def make(schedules, clock=None, manager=None, **kw):
    conf = conf_with(schedules)
    return Scheduler(conf, manager, clock=clock or Clock(T0), tz=UTC, elements=tle_source(), **kw)


def test_cron_plan_and_priority():
    sch = make(
        {
            "morning": {"station": "pagers", "at": "07:00", "duration": "1h"},
            "vip": {"station": "aprs", "at": "07:30", "duration": "1h", "priority": 5},
            "late": {"station": "pagers", "at": "09:00", "duration": "30m"},
            "off": {"station": "pagers", "at": "10:00", "duration": "1m", "enabled": False},
        }
    )
    runs = sch.plan(window=timedelta(hours=6))
    got = [(r.schedule, r.start.strftime("%H:%M"), r.status) for r in runs]
    assert got == [
        ("morning", "07:00", "skipped"),
        ("vip", "07:30", "planned"),
        ("late", "09:00", "planned"),
    ]
    assert runs[0].reason == "overlaps vip on rtl (priority 5)"


def test_equal_priority_first_start_wins():
    sch = make(
        {
            "b": {"station": "pagers", "at": "07:00", "duration": "1h"},
            "a": {"station": "aprs", "at": "07:30", "duration": "1h"},
            "c": {"station": "hf", "at": "07:30", "duration": "1h"},  # other device
        }
    )
    status = {r.schedule: r.status for r in sch.plan(window=timedelta(hours=3))}
    assert status == {"b": "planned", "a": "skipped", "c": "planned"}


def test_run_in_progress_is_listed_from_before_now():
    sch = make({"m": {"station": "pagers", "at": "05:30", "duration": "1h"}})
    runs = sch.plan(window=timedelta(hours=1))
    assert [r.start.strftime("%H:%M") for r in runs] == ["05:30"]


def test_timezone_for_wall_clock_times():
    conf = conf_with({"m": {"station": "pagers", "at": "18:00", "duration": "1h"}})
    sch = Scheduler(conf, clock=Clock(T0), tz=ZoneInfo("Europe/Zurich"))
    first = sch.plan()[0]
    assert first.start == datetime(2026, 12, 10, 17, 0, tzinfo=UTC)  # CET = UTC+1
    local = Scheduler(conf, clock=Clock(T0))  # system zone
    assert local.plan()[0].start.astimezone().hour == 18


@needs_sgp4
def test_satellite_plan_and_conflict_with_cron():
    sch = make(
        {
            "meteor": {
                "station": "meteor",
                "satellites": ["METEOR-M2-3", "METEOR-M2-4"],
                "min_elevation": 20,
                "priority": 10,
            },
            "hf-net": {"station": "hf", "at": "10:30", "duration": "30m"},
        }
    )
    runs = sch.plan()
    sats = [r for r in runs if r.satellite]
    assert {r.satellite for r in sats} == {"METEOR-M2-3", "METEOR-M2-4"}
    assert all(r.max_elevation >= 20 for r in sats)
    first = sats[0]
    assert first.satellite == "METEOR-M2-3" and first.start.strftime("%H:%M") == "10:36"
    net = next(r for r in runs if r.schedule == "hf-net")
    assert net.status == "skipped" and "meteor" in net.reason
    assert sch.errors == []
    # passes are computed once and reused
    cache = dict(sch._pass_cache)
    sch.plan()
    assert sch._pass_cache == cache
    sch.reload_elements()
    assert sch._pass_cache == {}


@needs_sgp4
def test_missing_elements_are_reported():
    sch = make({"x": {"station": "meteor", "satellites": ["NOAA 19", "ISS"]}})
    runs = sch.plan()
    assert runs and all(r.satellite == "ISS" for r in runs)
    assert sch.errors == ["no orbital elements for NOAA 19"]
    view = sch.upcoming()
    assert view["errors"] == ["no orbital elements for NOAA 19"]


def test_element_source_failure_is_reported():
    class Broken:
        def __init__(self):
            self.errors = []

        def orbits(self, names):
            raise satpass.SatError("sgp4 missing")

    sch = make({"x": {"station": "meteor", "satellites": ["ISS"]}})
    sch.elements = Broken()
    assert sch.plan() == [] and "sgp4 missing" in sch.errors


def test_dashboard_status_never_waits_for_orbital_elements():
    # A slow CelesTrak (up to 30 s per request) once held the scheduler lock
    # inside every dashboard status poll, so the page stayed "connecting".
    release = threading.Event()

    class Slow:
        def __init__(self):
            self.errors = []
            self.inner = tle_source()

        def orbits(self, names):
            release.wait(10)
            return self.inner.orbits(names)

    sch = make(
        {
            "pass": {"station": "meteor", "satellites": ["ISS"]},
            "morning": {"station": "pagers", "at": "07:00", "duration": "1h"},
        }
    )
    sch.elements = Slow()
    ext = SchedulerExtension(sch)
    started = time.monotonic()
    status = ext.status()
    assert time.monotonic() - started < 2
    assert status["next"]["schedule"] == "morning"  # passes not known yet
    release.set()
    assert wait_for(lambda: sch._orbits is not None)
    assert any(r.satellite == "ISS" for r in sch.plan(wait=False))


def test_run_labels():
    r = Run("s", "meteor", "airspy", T0, T0 + timedelta(minutes=10), satellite="METEOR-M2 3")
    assert r.file_label() == "meteor-m2-3"
    assert r.id == "s@20261210T060000Z"
    assert Run("Evening Net", "x", "d", T0, T0).file_label() == "evening-net"
    assert r.to_dict()["seconds"] == 600


# -- running ----------------------------------------------------------------


@pytest.fixture
def manager():
    conf = conf_with({})
    m = Manager(
        conf,
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    m.autostart()
    yield m
    m.shutdown()


def active(m, device):
    return {d["name"]: d["active"] for d in m.snapshot()["devices"]}[device]


def runner(manager, schedules, clock, stations=None):
    conf = conf_with(schedules)
    if stations:
        conf = cfg.parse(
            {**BASE, "stations": {**BASE["stations"], **stations}, "schedules": schedules}
        )
    manager.config = conf  # same devices and stations, plus schedules
    return Scheduler(conf, manager, clock=clock, tz=UTC, elements=tle_source())


def test_cron_run_preempts_and_restores(manager):
    clock = Clock(T0)
    sch = runner(manager, {"p": {"station": "pagers", "at": "06:10", "duration": "5m"}}, clock)
    sch.tick()
    assert active(manager, "rtl") == "watch"
    sch.tick(clock.advance(minutes=10))
    assert active(manager, "rtl") == "pagers"
    run = sch.active["rtl"]
    assert run.previous == "watch" and run.status == "running"
    assert "preempting watch" in sch.log[-1]["event"]
    sch.tick(clock.advance(minutes=5))
    assert active(manager, "rtl") == "watch"
    assert sch.active == {}
    assert "restored watch" in sch.log[-1]["event"]
    assert sch.finished["p@20261210T061000Z"].status == "done"
    # the finished run is not offered again
    assert all(r.id != "p@20261210T061000Z" for r in sch.plan())


@needs_sgp4
def test_satellite_pass_records_with_label_and_length(manager, monkeypatch):
    calls = []
    real = manager.start_station

    def spy(name, **kw):
        calls.append((name, kw))
        return real(name, **kw)

    monkeypatch.setattr(manager, "start_station", spy)
    clock = Clock(datetime(2026, 12, 10, 10, 30, tzinfo=UTC))
    sch = runner(
        manager,
        {"m": {"station": "meteor", "satellites": ["METEOR-M2-3"], "min_elevation": 60}},
        clock,
    )
    run = sch.plan()[0]
    sch.tick(run.start + timedelta(seconds=1))
    assert active(manager, "airspy") == "meteor"
    name, kw = calls[-1]
    assert name == "meteor" and kw["label"] == "meteor-m2-3"
    assert abs(kw["extra"]["seconds"] - (run.end - run.start).total_seconds()) < 3
    sch.tick(run.end)
    assert active(manager, "airspy") == "hf"
    assert calls[-1] == ("hf", {})


def test_a_finished_pass_is_announced(manager):
    """satpictures.py decodes the recording when it hears of the end."""
    ended = []
    manager.subscribe("run_finished", lambda run: ended.append(run))
    clock = Clock(datetime(2026, 12, 10, 10, 30, tzinfo=UTC))
    entry = {"station": "meteor", "satellites": ["METEOR-M2-3"], "min_elevation": 60}
    sch = runner(manager, {"m": {**entry, "decode": {"keep": "reduced"}}}, clock)
    run = sch.plan()[0]
    sch.tick(run.start + timedelta(seconds=1))
    assert not ended
    sch.tick(run.end)
    assert [(r.id, r.status, r.label) for r in ended] == [(run.id, "done", "meteor-m2-3")]
    assert sch.by_name["m"].decode == {"keep": "reduced"}
    for bad in ("yes", {"keep": "all"}, {"pipeline": "../x"}):
        with pytest.raises(ScheduleError, match="schedule 'm': decode"):
            parse_schedules(conf_with({"m": {**entry, "decode": bad}}))


def test_timed_sdrdsp_recording_gets_the_run_length(manager, monkeypatch):
    calls = []
    real = manager.start_station

    def spy(name, **kw):
        calls.append((name, kw))
        return real(name, **kw)

    monkeypatch.setattr(manager, "start_station", spy)
    clock = Clock(T0)
    sch = runner(
        manager,
        {"r": {"station": "iq", "at": "06:10", "duration": "7m"}},
        clock,
        stations={"iq": {"device": "airspy", "run": "sdrdsp", "command": "record",
                         "freq": "137.9M", "seconds": 60, "autostart": False}},
    )  # fmt: skip
    sch.tick(clock.advance(minutes=10))
    name, kw = calls[-1]
    assert name == "iq" and kw["extra"]["seconds"] == 7 * 60 and kw["label"]


IQ = {"device": "airspy", "run": "sdrdsp", "command": "record", "freq": "137.9M", "seconds": 60}


def test_a_recording_starts_early_so_that_nothing_is_missing(manager, monkeypatch):
    """The radio needs 5 to 9 s from the start of a station to its first sample (#430)."""
    calls = []
    monkeypatch.setattr(manager, "start_station", lambda name, **kw: calls.append((name, kw)))
    clock = Clock(T0)
    schedules = {
        "r": {"station": "iq", "at": "06:10", "duration": "1m"},
        "p": {"station": "pagers", "at": "06:10", "duration": "1m"},
    }
    sch = runner(manager, schedules, clock, stations={"iq": {**IQ, "autostart": False}})
    sch.tick(clock.advance(minutes=9, seconds=51))
    assert not calls and sch.pause() == 1  # it wakes up in time, not up to 5 s late
    sch.tick(clock.advance(seconds=1))
    ((name, kw),) = calls  # the pagers have nothing to lose
    assert name == "iq" and kw["extra"]["seconds"] == 68
    run = sch.active["airspy"]
    assert run.id == "r@20261210T061000Z" and run.end - run.start == timedelta(minutes=1)
    sch.tick(clock.advance(seconds=8))
    assert [name for name, _ in calls] == ["iq", "pagers"]
    clock.advance(seconds=58)
    assert sch.pause() == 2  # and ends in time


def test_a_recording_does_not_cut_the_one_before(manager, monkeypatch):
    calls = []
    monkeypatch.setattr(manager, "start_station", lambda name, **kw: calls.append(sch.now()))
    clock = Clock(T0)
    schedules = {
        "a": {"station": "iq", "at": "06:10", "duration": "1m"},
        "b": {"station": "iq", "at": "06:11", "duration": "1m"},
    }
    sch = runner(manager, schedules, clock, stations={"iq": {**IQ, "autostart": False}})
    for _ in range(12 * 60):
        sch.tick(clock.advance(seconds=1))
    assert calls == [T0 + timedelta(minutes=9, seconds=52), T0 + timedelta(minutes=11)]


def test_an_early_start_that_fails_gets_a_try_in_time(manager, monkeypatch):
    calls = []

    def start(name, **kw):
        calls.append(sch.now())
        if len(calls) == 1:
            raise RuntimeError("something transmits")

    monkeypatch.setattr(manager, "start_station", start)
    clock = Clock(T0)
    schedules = {"r": {"station": "iq", "at": "06:10", "duration": "1m"}}
    sch = runner(manager, schedules, clock, stations={"iq": {**IQ, "autostart": False}})
    for _ in range(10 * 60 + 5):
        sch.tick(clock.advance(seconds=1))
    assert calls == [T0 + timedelta(minutes=9, seconds=52), T0 + timedelta(minutes=10)]


def test_restore_when_previous_idle_and_after_manual_stop(manager):
    clock = Clock(T0)
    manager.stop_station("watch")
    sch = runner(manager, {"p": {"station": "pagers", "at": "06:00", "duration": "5m"}}, clock)
    sch.tick()
    assert active(manager, "rtl") == "pagers" and sch.active["rtl"].previous is None
    sch.tick(clock.advance(minutes=5))
    assert active(manager, "rtl") is None and "idle" in sch.log[-1]["event"]

    sch2 = runner(manager, {"q": {"station": "aprs", "at": "07:00", "duration": "5m"}}, clock)
    manager.start_station("watch")
    sch2.tick(clock.advance(minutes=55))
    manager.stop_station("aprs")  # someone stops it by hand
    sch2.tick(clock.advance(minutes=5))
    assert active(manager, "rtl") is None and "by hand" in sch2.log[-1]["event"]


def test_a_run_whose_program_failed_is_not_called_done(manager):
    clock = Clock(T0)
    sch = runner(manager, {"p": {"station": "pagers", "at": "06:00", "duration": "5m"}}, clock)
    sch.tick()
    manager.supervisor.stop("pagers")  # leaves job state 'stopped' ...
    job = manager.supervisor.get("pagers")
    job.state, job.exit_code = "failed", 1  # ... pretend its program refused to run
    sch.tick(clock.advance(minutes=5))
    run = sch.finished["p@20261210T060000Z"]
    assert run.status == "failed" and "exit code 1" in run.reason
    assert "exit code 1" in sch.log[-1]["event"] and "restored watch" in sch.log[-1]["event"]
    assert "done" not in sch.log[-1]["event"]
    assert active(manager, "rtl") == "watch"


def test_device_taken_over_is_left_alone(manager):
    clock = Clock(T0)
    sch = runner(manager, {"p": {"station": "pagers", "at": "06:00", "duration": "5m"}}, clock)
    sch.tick()
    manager.supervisor.stop("pagers")  # leaves job state 'stopped' ...
    manager.supervisor.get("pagers").state = "finished"  # ... pretend it ended
    manager.start_station("aprs")
    sch.tick(clock.advance(minutes=5))
    assert active(manager, "rtl") == "aprs" and "leaving it" in sch.log[-1]["event"]


def test_skipped_run_is_logged_once(manager):
    clock = Clock(T0)
    sch = runner(
        manager,
        {
            "low": {"station": "pagers", "at": "06:00", "duration": "30m"},
            "high": {"station": "aprs", "at": "06:10", "duration": "10m", "priority": 1},
        },
        clock,
    )
    sch.tick()
    assert active(manager, "rtl") == "watch"
    assert "skipped" in sch.log[-1]["event"]
    n = len(sch.log)
    sch.tick(clock.advance(minutes=1))
    assert len(sch.log) == n
    sch.tick(clock.advance(minutes=9))
    assert active(manager, "rtl") == "aprs"


def test_failed_start_is_retried_until_the_window_closes(manager):
    clock = Clock(T0)
    sch = runner(manager, {"p": {"station": "pagers", "at": "06:00", "duration": "5m"}}, clock)
    key = manager.device_key("rtl")
    saved = list(manager.backend._devices)
    manager.backend.unplug(key)
    manager.refresh()
    sch.tick()
    assert "p@20261210T060000Z" not in sch.finished
    (run,) = [r for r in sch.plan() if r.schedule == "p"]
    assert run.status == "retrying" and "not plugged in" in run.reason
    assert "trying again every 30 s" in sch.log[-1]["event"]
    assert [r.check for r in sch.health()] == ["schedule"]
    n = len(sch.log)
    sch.tick(clock.advance(seconds=10))  # not yet due: no new attempt, no new log line
    sch.tick(clock.advance(seconds=25))  # due, still unplugged: still one log line
    assert len(sch.log) == n
    manager.backend._devices = saved  # the radio is back on the bus
    manager.refresh()
    sch.tick(clock.advance(seconds=35))
    assert active(manager, "rtl") == "pagers"
    assert "later try" in sch.log[-2]["event"] and sch.retrying == {}
    assert sch.health() == []


def test_failed_start_gives_up_when_the_window_closes(manager):
    clock = Clock(T0)
    sch = runner(manager, {"p": {"station": "pagers", "at": "06:00", "duration": "5m"}}, clock)
    manager.backend.unplug(manager.device_key("rtl"))
    manager.refresh()
    sch.tick()
    for _ in range(10):
        sch.tick(clock.advance(seconds=30))
    run = sch.finished["p@20261210T060000Z"]
    assert run.status == "failed" and "not plugged in" in run.reason
    assert "gave up" in sch.log[-1]["event"] and sch.retrying == {}
    sch.tick(clock.advance(minutes=1))
    assert sch.active == {}


def test_schedule_retry_waits_for_tx_guard(manager):
    clock = Clock(T0)
    sch = runner(manager, {"p": {"station": "pagers", "at": "06:00", "duration": "5m"}}, clock)
    guard = TxGuard(manager, GuardConfig(pause=("watch",)))
    guard.begin(145_000_000)
    sch.tick()
    sch.tick(clock.advance(seconds=31))
    assert active(manager, "rtl") is None and not sch.active
    assert "TX guard" in next(iter(sch.retrying.values()))[0].reason
    guard.end()
    sch.tick(clock.advance(seconds=31))
    assert active(manager, "rtl") == "pagers"
    assert sch.active["rtl"].previous == "watch"


@pytest.mark.parametrize("pause", [("pagers",), ("watch",)])
def test_schedule_expiring_under_guard_only_restores_previous_after_tx(manager, pause):
    clock = Clock(T0)
    sch = runner(manager, {"p": {"station": "pagers", "at": "06:00", "duration": "5m"}}, clock)
    sch.tick()
    assert active(manager, "rtl") == "pagers"
    guard = TxGuard(manager, GuardConfig(pause=pause))
    guard.begin(145_000_000)
    sch.tick(clock.advance(minutes=5))
    assert active(manager, "rtl") is None and not sch.active
    assert guard.end()["resumed"] == ["watch"]
    assert active(manager, "rtl") == "watch"


def test_deferred_restore_keeps_an_operator_replacement(manager):
    clock = Clock(T0)
    sch = runner(manager, {"p": {"station": "pagers", "at": "06:00", "duration": "5m"}}, clock)
    sch.tick()
    guard = TxGuard(manager, GuardConfig(pause=("pagers",)))
    guard.begin(950_000_000)
    sch.tick(clock.advance(minutes=5))
    manager.start_station("aprs")
    assert guard.end()["resumed"] == []
    assert active(manager, "rtl") == "aprs"


def test_orbital_elements_are_refreshed_and_a_pass_runs_once():
    calls = []

    class Counting:
        def __init__(self):
            self.errors = []
            self.inner = tle_source()

        def orbits(self, names):
            calls.append(names)
            return self.inner.orbits(names)

    clock = Clock(T0)
    sch = make({"x": {"station": "meteor", "satellites": ["ISS"]}}, clock=clock)
    sch.elements = Counting()
    first = sch.plan()
    assert len(calls) == 1 and sch.elements_age() == 0
    clock.advance(hours=6)
    sch.orbits()
    assert len(calls) == 1  # still fresh
    clock.advance(hours=7)
    sch.orbits()
    assert wait_for(lambda: len(calls) == 2)
    assert wait_for(lambda: sch.elements_age() == 0)
    assert sch._pass_cache == {}
    # A pass that already ran is not offered again under a slightly shifted id.
    done = first[0]
    done.status = "done"
    sch.finished[done.id] = done
    moved = Run(done.schedule, done.station, done.device, done.start + timedelta(seconds=4),
                done.end + timedelta(seconds=4), satellite=done.satellite)  # fmt: skip
    from sdrbox.scheduler import _same_run

    assert _same_run(moved, done)


def test_a_failed_refresh_keeps_the_old_elements():
    class Flaky:
        def __init__(self):
            self.errors = []
            self.inner = tle_source()
            self.fail = False

        def orbits(self, names):
            if self.fail:
                raise OSError("network down")
            return self.inner.orbits(names)

    clock = Clock(T0)
    sch = make({"x": {"station": "meteor", "satellites": ["ISS"]}}, clock=clock)
    sch.elements = Flaky()
    assert "ISS" in sch.orbits()
    sch.elements.fail = True
    clock.advance(hours=13)
    sch._refresh_orbits()
    assert "ISS" in sch.orbits() and sch.errors == ["network down", "no orbital elements for ISS"]
    assert [r.check for r in sch.health()] == ["orbital elements", "orbital elements"]


def test_run_now(manager):
    clock = Clock(T0)
    sch = runner(
        manager,
        {
            "p": {"station": "pagers", "at": "23:00", "duration": "5m"},
            "sat": {"station": "meteor", "satellites": ["ISS"]},
        },
        clock,
    )
    run = sch.run_now("p")
    assert run.manual and active(manager, "rtl") == "pagers"
    with pytest.raises(ScheduleError, match="busy"):
        sch.run_now("p")
    with pytest.raises(KeyError):
        sch.run_now("nope")
    sat = sch.run_now("sat")
    assert sat.end - sat.start == timedelta(minutes=15) and sat.satellite == "ISS"
    sch.tick(clock.advance(minutes=5))
    assert active(manager, "rtl") == "watch"
    manager.backend.unplug(manager.device_key("rtl"))
    manager.refresh()
    with pytest.raises(ScheduleError, match="not plugged in"):
        sch.run_now("p")


def test_old_history_is_forgotten(manager):
    clock = Clock(T0)
    sch = runner(manager, {"p": {"station": "pagers", "at": "06:00", "duration": "5m"}}, clock)
    sch.tick()
    sch.tick(clock.advance(minutes=5))
    assert sch.finished
    sch.tick(clock.advance(days=3))
    assert all(r.end > clock.t - timedelta(days=2) for r in sch.finished.values())


def test_manager_start_station_overrides(manager, monkeypatch):
    seen = []
    monkeypatch.setattr(
        commands, "build", lambda st, dev, spec, s: seen.append(st) or ["sleep", "30"]
    )
    manager.start_station("meteor", label="iss_20261210", extra={"seconds": 42})
    assert seen[-1].name == "iss_20261210" and seen[-1].extra["seconds"] == 42
    assert manager.supervisor.get("meteor") is not None  # job keeps the station name
    manager.stop_station("meteor")
    manager.start_station("meteor")
    assert seen[-1].name == "meteor" and "seconds" not in seen[-1].extra


# -- extension, API, CLI ----------------------------------------------------


@needs_sgp4
def test_extension_api(manager):
    clock = Clock(T0)
    sch = runner(
        manager,
        {
            "p": {"station": "pagers", "at": "07:00", "duration": "5m"},
            "m": {"station": "meteor", "satellites": ["METEOR-M2-3"], "min_elevation": 20},
        },
        clock,
    )
    ext = SchedulerExtension(sch)
    app = create_app(manager, autostart=False, health_interval=3600, extensions=[ext])
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        body = c.get("/api/schedule").json()
        assert body["runs"][0]["schedule"] == "p" and body["errors"] == []
        assert [x["name"] for x in body["schedules"]] == ["p", "m"]
        assert any(r["satellite"] == "METEOR-M2-3" for r in body["runs"])
        assert all(r["start"] < "2026-12-11T06:00:01" for r in body["runs"])
        s = c.get("/api/status").json()
        assert s["schedule"]["next"]["schedule"] == "p" and s["schedule"]["active"] == []
        assert "/static/schedule.js" in s["panels"]
        r = c.post("/api/schedule/p/run-now")
        assert r.status_code == 200 and r.json()["status"] == "running"
        assert c.post("/api/schedule/p/run-now").status_code == 409
        assert c.post("/api/schedule/zzz/run-now").status_code == 404
        assert c.get("/api/status").json()["schedule"]["active"][0]["schedule"] == "p"
        assert c.get("/static/schedule.js").status_code == 200


def test_extension_thread_ticks(manager):
    sch = runner(manager, {"p": {"station": "pagers", "at": "23:00", "duration": "5m"}}, Clock(T0))
    sch.interval = 0.01
    ticks = []
    sch.tick = lambda: ticks.append(1)
    ext = SchedulerExtension(sch)
    ext.start()
    assert wait_for(lambda: len(ticks) >= 3)
    ext.stop()


class Args:
    tle_file = None


def test_make_extension(manager):
    assert make_extension(Args(), conf_with({}), manager) is None
    ext = make_extension(Args(), cfg.load(EXAMPLE), manager)
    assert isinstance(ext, SchedulerExtension)
    assert ext.scheduler.elements.cache_dir == native("/var/lib/sdrbox/tle")
    with pytest.raises(SystemExit):
        make_extension(Args(), conf_with({"x": {"station": "nope"}}), manager)
    with pytest.raises(ScheduleError):
        from sdrbox.scheduler import element_source

        element_source(conf_with({}, satellites=[1]))


def run(*argv):
    out = io.StringIO()
    code = main(list(argv), out=out)
    return code, out.getvalue()


@needs_sgp4
def test_cli_schedule_list(tmp_path, monkeypatch):
    # A 48-hour window after Friday's airband run contains no weekday evenings.
    # Plan from the Thursday of the bundled TLE epoch in a fixed wall-clock zone.
    monkeypatch.setattr("sdrbox.scheduler.Scheduler", partial(Scheduler, clock=Clock(T0), tz=UTC))
    code, text = run(
        "--config", str(EXAMPLE), "--simulate", "demo", "schedule", "list",
        "--tle-file", str(DATA / "sats.tle"), "--hours", "48", "--utc",
    )  # fmt: skip
    assert code == 0, text
    assert "meteor-passes" in text and "METEOR-M2-" in text
    assert any(
        "2026-12-10 18:00:00" in row and "evening-airband" in row for row in text.splitlines()
    )
    plain = tmp_path / "s.yaml"
    plain.write_text("devices: {}\nstations: {}\n")
    assert run("--config", str(plain), "schedule", "list") == (
        0,
        "No schedules in the stations file.\n",
    )
    bad = tmp_path / "bad.yaml"
    bad.write_text("devices: {}\nstations: {}\nschedules: {x: {station: y}}\n")
    code, text = run("--config", str(bad), "schedule", "list")
    assert code == 2 and "unknown station" in text


def test_cli_schedule_list_warns_without_elements(tmp_path):
    conf = tmp_path / "s.yaml"
    conf.write_text(
        EXAMPLE.read_text().replace(
            "  cache_dir: /var/lib/sdrbox/tle",
            f"  cache_dir: {tmp_path}\n  tle_file: {tmp_path / 'empty.tle'}",
        )
    )
    (tmp_path / "empty.tle").write_text("")
    code, text = run("--config", str(conf), "schedule", "list", "--hours", "96")
    assert code == 0 and "warning: no orbital elements" in text and "evening-airband" in text


def test_features_are_wired_into_serve(tmp_path, manager):
    from sdrbox.cli import build_parser

    from sdrbox import extensions

    assert "sdrbox.store" in extensions.FEATURES and "sdrbox.scheduler" in extensions.FEATURES
    args = build_parser().parse_args(
        ["serve", "--db", str(tmp_path / "m.db"), "--tle-file", str(DATA / "sats.tle")]
    )
    exts = extensions.build(args, cfg.load(EXAMPLE), manager)
    by_name = {e.name: e for e in exts}
    assert {"store", "schedule"} <= set(by_name)
    assert by_name["schedule"].scheduler.elements.file == DATA / "sats.tle"
    by_name["store"].store.close()


def test_starting_a_pass_gives_only_scheduled_files_a_recovery_key(manager, monkeypatch, tmp_path):
    from sdrbox import satpictures

    sch = runner(
        manager, {"passes": {"station": "meteor", "satellites": ["METEOR-M2-3"]}}, Clock(T0)
    )
    manager.scheduler = sch
    calls = []
    monkeypatch.setattr(manager, "start_station", lambda name, **kw: calls.append(kw))
    monkeypatch.setattr(manager, "settings", Settings(data_dir=tmp_path))
    ext = satpictures.make_extension(None, sch.config, manager)
    ext.attach(manager)
    run = Run("passes", "meteor", "airspy", T0, T0 + timedelta(minutes=8), satellite="METEOR-M2-3")
    sch._begin(run, T0)
    token, name = calls[0]["label"].split("_", 1)
    assert name == "meteor-m2-3"
    ticket = tmp_path / "satellites" / ".pending" / token
    assert ticket.is_file() and not ext.worker.pending.previous
    sch._begin(run, T0 + timedelta(minutes=1))
    assert calls[0]["label"] == calls[1]["label"]
    ext.finished(run)
    ext.worker.do(*ext.worker.queue.popleft())
    assert not ticket.exists()


@needs_sgp4
def test_a_predicted_conflict_is_reported_only_when_actually_skipped(manager):
    ended = []
    manager.subscribe("run_unstarted", lambda run: ended.append((run.id, run.status, run.rule)))
    sch = runner(
        manager,
        {
            "passes": {"station": "meteor", "satellites": ["METEOR-M2-3"], "min_elevation": 20},
            "net": {"station": "hf", "at": "10:30", "duration": "30m", "priority": 10},
        },
        Clock(T0),
    )
    run = next(r for r in sch.plan() if r.satellite)
    assert run.status == "skipped" and ended == []
    sch.tick(run.start)
    sch.tick(run.start + timedelta(seconds=1))
    assert ended == [(run.id, "skipped", "priority")]


def test_satellite_start_failure_is_reported_only_after_retry_window(manager, monkeypatch):
    ended = []
    manager.subscribe("run_unstarted", lambda run: ended.append(run.status))
    sch = runner(manager, {"passes": {"station": "meteor", "satellite": "METEOR-M2-3"}}, Clock(T0))
    run = Run("passes", "meteor", "airspy", T0, T0 + timedelta(minutes=3), satellite="METEOR-M2-3")

    def busy(*args, **kwargs):
        raise RuntimeError("busy")

    monkeypatch.setattr(manager, "start_station", busy)
    monkeypatch.setattr(sch, "orbits", lambda: {})
    monkeypatch.setattr(sch, "plan", lambda now: [])
    sch._begin(run, T0)
    assert run.status == "retrying" and ended == []
    sch.tick(run.end)
    assert ended == ["failed"]


def test_satellite_overflows_are_a_delta_for_the_whole_run(manager, monkeypatch):
    from types import SimpleNamespace

    from sdrbox import satobservations

    sch = runner(manager, {"passes": {"station": "meteor", "satellite": "METEOR-M2-3"}}, Clock(T0))
    run = Run("passes", "meteor", "airspy", T0, T0 + timedelta(minutes=3), satellite="METEOR-M2-3")
    manager.metrics = SimpleNamespace(overflows={"meteor": 70})
    counters = manager.metrics.overflows

    def start(name, **kw):
        counters[name] += 2  # includes the first message before start returns
        counters["elsewhere"] = 1000

    def finish(name, *_):
        counters[name] += 1
        return "done"

    monkeypatch.setattr(manager, "start_station", start)
    monkeypatch.setattr(manager, "finish_timed", finish)
    sch._begin(run, T0)
    sch._begin(run, T0 + timedelta(seconds=10))  # recorder restarts within this run
    sch._finish(run, run.end)
    counters["meteor"] += 200  # another pass before the worker gets to the files
    assert run._overflow_base is None
    assert satobservations.capture(run)["run_overflows"] == 5
    assert satobservations.capture(run, recovered_s=90)["run_overflows"] is None


@pytest.mark.parametrize(
    "before, after, expected",
    [(None, 3, 3), (None, None, None), (9, 9, 0), (9, 3, None), (9, "replaced", None)],
)
def test_satellite_overflow_counter_availability(manager, monkeypatch, before, after, expected):
    from types import SimpleNamespace

    sch = runner(manager, {"passes": {"station": "meteor", "satellite": "METEOR-M2-3"}}, Clock(T0))
    run = Run("passes", "meteor", "airspy", T0, T0 + timedelta(minutes=3), satellite="METEOR-M2-3")
    manager.metrics = SimpleNamespace(overflows={} if before is None else {"meteor": before})
    monkeypatch.setattr(manager, "start_station", lambda *args, **kw: None)
    monkeypatch.setattr(manager, "finish_timed", lambda *args: "done")
    sch._begin(run, T0)
    if after == "replaced":
        manager.metrics.overflows = {"meteor": 500}
    elif after is not None:
        manager.metrics.overflows["meteor"] = after
    sch._finish(run, run.end)
    assert run.run_overflows == expected


def test_radio_conflict_forecast_uses_normal_horizon_and_never_borrows(manager):
    from sdrbox.alerts import upcoming_conflicts

    clock = Clock(T0)
    sch = runner(
        manager,
        {
            "low": {"station": "pagers", "at": "06:14", "duration": "30m"},
            "high": {"station": "aprs", "at": "06:20", "duration": "10m", "priority": 1},
        },
        clock,
    )
    [warning] = upcoming_conflicts(sch)
    assert warning["status"] == "WARN" and warning["device"] == "rtl"
    assert "low at" in warning["detail"] and "priority" in warning["detail"]
    assert active(manager, "rtl") == "watch" and not sch.finished
    assert upcoming_conflicts(sch) == [warning]
    clock.advance(minutes=15)
    assert not upcoming_conflicts(sch)
