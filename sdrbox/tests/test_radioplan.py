"""One view of who gets which radio, bookings, and the questions before a start."""

import io
import json
import sys
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager, RadioKept
from sdrbox.radioplan import PlanError, RadioPlan, RadioPlanExtension, make_extension, usb_user
from sdrbox.scheduler import Scheduler, SchedulerExtension
from sdrbox.supervisor import Supervisor
from sdrbox.txguard import GuardConfig, TxGuard
from sdrbox.web import create_app

from sdrbox import config as cfg
from sdrbox import origin, plancli, radioplan

T0 = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)  # a Thursday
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
    },
}
MORNING = {"morning": {"station": "pagers", "at": "07:00", "duration": "30m"}}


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


def planner(manager, clock, schedules=None, state=None, **kw) -> RadioPlan:
    conf = cfg.parse({**BASE, "schedules": schedules or {}})
    manager.config = conf
    sch = Scheduler(conf, manager, clock=clock, tz=UTC, schedules=[])
    SchedulerExtension(sch).attach(manager)
    p = RadioPlan(manager, sch, state_file=state, open_outside=lambda r: "", **kw)
    p.attach()
    return p


def radio(p, name="rtl", hours=24):
    return next(r for r in p.view(hours)["radios"] if r["name"] == name)


# -- booking -------------------------------------------------------------------------


def test_a_booking_takes_the_radio_and_gives_it_back(manager, clock):
    p = planner(manager, clock)
    b = p.book("rtl", None, T0 + timedelta(minutes=30), note="airspy_rx by hand")
    assert on(manager) == "booked@rtl" and b["id"] == "1" and b["status"] == "running"
    now = radio(p)["now"]
    assert now["kind"] == "booking" and now["text"] == "airspy_rx by hand"
    assert now["back_to"] == "watch" and now["until"] == b["end"]
    p.scheduler.tick(clock.advance(minutes=30))
    assert on(manager) == "watch" and p.view()["bookings"] == []
    assert "booked@rtl" not in manager.quick


def test_a_later_booking_waits_and_leaves_out_what_was_planned(manager, clock):
    p = planner(manager, clock, MORNING)
    start = T0 + timedelta(minutes=50)
    preview = p.book("rtl", start, start + timedelta(minutes=20), check=True)
    assert [r["schedule"] for r in preview["leaves_out"]] == ["morning"]
    assert p.view()["bookings"] == []  # only looked
    p.book("rtl", start, start + timedelta(minutes=20), station="aprs", note="club")
    assert on(manager) == "watch"
    r = radio(p)
    assert [(x["title"], x["status"]) for x in r["runs"][:2]] == [
        ("club", "planned"),
        ("the schedule morning", "skipped"),
    ]
    assert r["runs"][1]["why"] == "a booking has the radio (club)"
    p.scheduler.tick(clock.advance(minutes=50))
    assert on(manager) == "aprs"


def test_what_cannot_be_booked_is_refused(manager, clock):
    p = planner(manager, clock, MORNING)
    soon = T0 + timedelta(minutes=10)
    end = T0 + timedelta(minutes=20)
    for kw, why in (
        ({"device": "nope"}, "no radio named nope"),
        ({"station": "hf"}, "hf does not use rtl"),
        ({"end": soon}, "ends before it begins"),
        ({"end": T0 + timedelta(days=8)}, "at most 7 days"),
        ({"start": T0 + timedelta(days=60), "end": T0 + timedelta(days=60, hours=1)}, "30 days"),
        ({"start": T0 - timedelta(hours=1)}, "in the past"),
    ):
        with pytest.raises(PlanError, match=why):
            p.book(**{"device": "rtl", "start": soon, "end": end, **kw})
    p.book("rtl", soon, end, note="first")
    with pytest.raises(PlanError, match="booked from 06:10 to 06:20 already"):
        p.book("rtl", soon + timedelta(minutes=5), end + timedelta(minutes=5))
    assert p.book("rtl", end, end + timedelta(minutes=5))["id"] == "2"  # right after it


def test_a_booking_does_not_cut_a_run_short_unless_told_to(manager, clock):
    p = planner(manager, clock, MORNING)
    p.scheduler.tick(clock.advance(minutes=60))
    end = clock.t + timedelta(minutes=10)
    with pytest.raises(RadioKept, match="runs the schedule morning until 07:30") as refused:
        p.book("rtl", None, end)
    assert refused.value.info["until"].startswith("2026-12-10T07:30")
    p.book("rtl", None, end, take=True, note="mine")
    assert on(manager) == "booked@rtl"
    cut = p.scheduler.finished["morning@20261210T070000Z"]
    assert cut.reason == "cut short after 0 min: rtl was booked (mine)"
    p.scheduler.tick(clock.advance(minutes=10))
    assert on(manager) == "watch"  # what ran before the run


def test_a_booking_can_end_early_or_get_more_time(manager, clock):
    p = planner(manager, clock, MORNING)
    b = p.book("rtl", None, T0 + timedelta(minutes=30))
    longer = p.move(b["id"], T0 + timedelta(minutes=70))
    assert [r["schedule"] for r in longer["leaves_out"]] == ["morning"]
    p.scheduler.tick(clock.advance(minutes=35))
    assert on(manager) == "booked@rtl"
    p.end(b["id"])
    assert on(manager) == "watch" and p.view()["bookings"] == []
    with pytest.raises(KeyError):
        p.end(b["id"])


def test_a_booking_for_what_runs_already_does_not_stop_it(manager, clock):
    p = planner(manager, clock)
    job = manager.supervisor.get("watch")
    b = p.book("rtl", None, T0 + timedelta(minutes=30), station="watch")
    p.end(b["id"])
    assert on(manager) == "watch" and manager.supervisor.get("watch") is job


def test_a_freed_radio_is_free_again_after_the_booking(manager, clock):
    p = planner(manager, clock)
    manager.free_device("rtl")
    p.book("rtl", None, T0 + timedelta(minutes=5))
    p.scheduler.tick(clock.advance(minutes=5))
    assert on(manager) is None and "rtl" in manager.freed


def test_bookings_survive_a_restart(manager, clock, tmp_path):
    state = tmp_path / "radioplan.json"
    p = planner(manager, clock, state=state)
    p.book("rtl", None, T0 + timedelta(minutes=30), note="club")
    p.book("airspy", T0 + timedelta(hours=1), T0 + timedelta(hours=2))
    p.save()
    manager.supervisor.stop_all()
    manager.quick.clear()
    clock.advance(minutes=5)
    again = planner(manager, clock, state=state)
    assert [b["device"] for b in again.view()["bookings"]] == ["rtl", "airspy"]
    again.scheduler.tick()
    assert on(manager) == "booked@rtl"
    assert again.book("rtl", T0 + timedelta(hours=3), T0 + timedelta(hours=4))["id"] == "3"
    clock.advance(days=1)
    assert planner(manager, clock, state=state).view()["bookings"] == []


@pytest.mark.parametrize("text", ["", "[]", '{"bookings": [{"id": 1}], "log": 3}', "\x00"])
def test_a_broken_state_file_is_not_the_end(manager, clock, tmp_path, text):
    state = tmp_path / "radioplan.json"
    state.write_text(text)
    assert planner(manager, clock, state=state).view()["bookings"] == []


# -- the view -------------------------------------------------------------------------


def test_each_radio_says_who_has_it_since_when_and_what_comes(manager, clock):
    p = planner(manager, clock, MORNING)
    with origin.by("person", where="192.0.2.5"):
        manager.start_station("aprs")
    r = radio(p)
    assert r["now"]["kind"] == "start" and r["now"]["station"] == "aprs"
    assert r["now"]["by"] == "the dashboard (192.0.2.5)" and r["now"]["since"]
    (run,) = r["runs"]
    assert run["status"] == "planned" and run["borrows_from"] == "aprs"
    assert run["back_to"] == "aprs" and run["title"] == "the schedule morning"
    assert radio(p, "airspy")["now"]["kind"] == "boot"
    assert [r["runs"] for r in p.view(0.5)["radios"]] == [[], []]


def test_missing_free_and_paused_radios_say_so(manager, clock):
    p = planner(manager, clock)
    manager.backend.unplug(manager.device_key("airspy"))
    manager.refresh()
    assert radio(p, "airspy")["now"]["kind"] == "missing"
    manager.free_device("rtl")
    assert radio(p)["now"]["kind"] == "freed"
    p.open_outside = lambda r: "a program"
    assert radio(p)["now"]["text"] == "open in a program that sdrbox does not run"
    manager.start_station("watch")
    guard = TxGuard(manager, GuardConfig(pause=("watch",)))
    guard.begin(145_000_000)
    now = radio(p)["now"]
    assert now["kind"] == "tx" and now["back_to"] == "watch" and now["until"]
    guard.end()


def test_a_run_that_waits_says_for_whom(manager, clock):
    p = planner(manager, clock, MORNING)
    guard = TxGuard(manager, GuardConfig(pause=("watch",)))
    clock.advance(minutes=60)
    guard.begin(145_000_000)
    p.scheduler.tick()
    (run,) = radio(p, hours=1)["runs"]
    assert run["status"] == "retrying" and "transmission" in run["why"]
    guard.end()


def test_conflicts_are_named_ahead_of_time(manager, clock):
    p = planner(
        manager,
        clock,
        {
            **MORNING,
            "vip": {"station": "aprs", "at": "07:15", "duration": "30m", "priority": 5},
        },
    )
    (w,) = p.view()["warnings"]
    assert w["radio"] == "rtl" and w["at"] == "2026-12-10T07:00:00+00:00"
    assert w["text"] == (
        "the schedule morning (07:00 to 07:30) is left out: "
        "the schedule vip has the higher priority (5 against 0)"
    )


def test_warnings_for_radios_that_are_not_ready(manager, clock):
    p = planner(manager, clock, MORNING)
    manager.free_device("rtl")
    (w,) = p.view()["warnings"]
    assert "was freed by hand" in w["text"] and "Book it" in w["text"]
    p.open_outside = lambda r: "airspy_rx (pid 12)" if r.spec.name == "rtl" else ""
    (w,) = p.view()["warnings"]
    assert "rtl is open in airspy_rx (pid 12), and the schedule morning" in w["text"]
    manager.backend.unplug(manager.device_key("rtl"))
    manager.refresh()
    (w,) = p.view()["warnings"]
    assert "not plugged in" in w["text"] and "07:00" in w["text"]


def test_many_conflicts_stay_a_short_list(manager, clock):
    p = planner(
        manager,
        clock,
        {
            "a": {"station": "pagers", "at": "every 10m", "duration": "5m"},
            "b": {"station": "aprs", "at": "every 10m", "duration": "5m", "priority": 1},
        },
    )
    seen = p.view(24)
    assert len(seen["warnings"]) == 1 and "143 more" in seen["warnings"][0]["text"]
    assert len(seen["radios"][0]["runs"]) == radioplan.MAX_RUNS and seen["radios"][0]["more"]
    assert len(json.dumps(seen)) < 40_000


# -- the log of hand-overs ---------------------------------------------------------------


def test_every_hand_over_is_noted_with_who_did_it(manager, clock):
    p = planner(manager, clock, MORNING)
    with origin.by("program", where="192.0.2.9"):
        manager.start_station("aprs")
    p.scheduler.tick(clock.advance(minutes=60))
    p.scheduler.tick(clock.advance(minutes=30))
    with origin.by("person", where="192.0.2.5"):
        manager.stop_station("aprs")
    log = p.view()["log"]
    assert [(e["radio"], e["from"], e["to"], e["by"]) for e in log] == [
        ("rtl", "watch", "aprs", "a program (192.0.2.9)"),
        ("rtl", "aprs", "pagers", "schedule morning"),
        ("rtl", "pagers", "aprs", "given back after morning"),
        ("rtl", "aprs", None, "the dashboard (192.0.2.5)"),
    ]


def test_the_log_is_kept_and_bounded(manager, clock, tmp_path):
    state = tmp_path / "radioplan.json"
    p = planner(manager, clock, state=state)
    for _ in range(radioplan.MAX_LOG):
        manager.start_station("aprs")
        manager.start_station("pagers")
    p.save()
    log = planner(manager, clock, state=state).view()["log"]
    assert len(log) == radioplan.LOG_SHOWN and log[-1]["to"] == "pagers"
    assert len(json.loads(state.read_text())["log"]) == radioplan.MAX_LOG


# -- open in another program -----------------------------------------------------------------


def test_usb_user_says_nothing_without_a_usb_bus_to_read(manager, tmp_path):
    assert usb_user(manager.resolved["airspy"], tmp_path / "nothing") == ""  # Windows, a container


@pytest.mark.skipif(sys.platform == "win32", reason="sysfs names use ':'")
def test_usb_user_reads_who_has_the_interface(tmp_path):
    dev = tmp_path / "1-4"
    (dev / "1-4:1.0").mkdir(parents=True)
    for name, value in (("idVendor", "1d50"), ("idProduct", "60a1"), ("serial", "AIRSPY SN:ABCD")):
        (dev / name).write_text(value + "\n")
    m = Manager(
        cfg.parse(BASE),
        SimulatedBackend([{"driver": "airspy", "serial": "abcd"}]),
        Settings(demo=True),
    )
    r = m.resolved["airspy"]
    assert usb_user(r, tmp_path) == ""
    drivers = tmp_path / "drivers" / "usbfs"
    drivers.mkdir(parents=True)
    (dev / "1-4:1.0" / "driver").symlink_to(drivers)
    assert usb_user(r, tmp_path) == "a program"
    assert usb_user(m.resolved["rtl"], tmp_path) == ""


# -- over HTTP ---------------------------------------------------------------------------------


@pytest.fixture
def client(manager, clock):
    p = planner(manager, clock, MORNING)
    app = create_app(manager, autostart=False, extensions=[RadioPlanExtension(p)])
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        c.plan = p
        yield c


def test_the_api_books_moves_and_ends(client, manager):
    r = client.post(
        "/api/radioplan/book",
        json={"radio": "rtl", "minutes": 30, "note": "club"},
    )
    assert r.status_code == 200 and on(manager) == "booked@rtl"
    ident = r.json()["id"]
    view = client.get("/api/radioplan").json()
    assert view["bookings"][0]["by"] == "a program (testclient)"
    assert view["rules"] and view["hours"] == 24
    r = client.post(f"/api/radioplan/book/{ident}", json={"minutes": 45})
    assert r.json()["end"] == "2026-12-10T06:45:00+00:00"
    assert client.delete(f"/api/radioplan/book/{ident}").status_code == 200
    assert client.delete(f"/api/radioplan/book/{ident}").status_code == 404
    assert on(manager) == "watch"
    for bad in ({}, {"radio": "rtl"}, {"radio": "rtl", "minutes": "x"}, {"radio": 3, "minutes": 1},
                {"radio": "rtl", "minutes": 5, "start": "soon"}, [1],
                {"radio": "rtl", "minutes": float("1e9")}):  # fmt: skip
        assert client.post("/api/radioplan/book", json=bad).status_code == 422, bad
    late = {"radio": "rtl", "start": "2026-12-10T06:50:00+00:00", "end": "2026-12-10T07:10:00Z"}
    assert client.post("/api/radioplan/book", json={**late, "check": True}).json()["leaves_out"]
    assert client.get("/api/radioplan").json()["bookings"] == []


def test_a_start_during_a_run_is_a_question_first(client, manager, clock):
    client.plan.scheduler.tick(clock.advance(minutes=60))
    r = client.post("/api/stations/aprs/start")
    assert r.status_code == 409 and "until 07:30" in r.json()["detail"]
    asked = json.loads(r.headers["x-sdrbox-kept"])
    assert asked["radio"] == "rtl" and asked["after"] is True
    r = client.post("/api/stations/aprs/start", headers={"X-Sdrbox-Radio": "after"})
    assert r.status_code == 409 and json.loads(r.headers["x-sdrbox-kept"])["later"] is True
    r = client.post("/api/stations/aprs/start", headers={"X-Sdrbox-Radio": "take"})
    assert r.status_code == 200 and "x-sdrbox-kept" not in r.headers
    assert manager.started_by["aprs"].text() == "a program (testclient)"


def test_a_browser_is_a_person(client, manager):
    client.post("/api/stations/aprs/start", headers={"Sec-Fetch-Site": "same-origin"})
    assert manager.started_by["aprs"].kind == "person"


def test_a_booking_over_a_run_is_a_question_too(client, clock):
    client.plan.scheduler.tick(clock.advance(minutes=60))
    r = client.post("/api/radioplan/book", json={"radio": "rtl", "minutes": 5})
    assert r.status_code == 409 and json.loads(r.headers["x-sdrbox-kept"])["after"] is False
    r = client.post(
        "/api/radioplan/book",
        json={"radio": "rtl", "minutes": 5},
        headers={"X-Sdrbox-Radio": "take"},
    )
    assert r.status_code == 200


# -- without a `schedules:` section ----------------------------------------------------------


class Args:
    tle_file = None
    radioplan_file = None


def test_it_shares_the_scheduler_or_brings_the_only_one(manager):
    ext = make_extension(Args(), cfg.parse(BASE), manager)
    assert manager.scheduler is ext.plan.scheduler and ext.plan.scheduler.schedules == []
    b = ext.plan.book("rtl", None, ext.plan.scheduler.now() + timedelta(minutes=5))
    assert on(manager) == "booked@rtl"
    ext.plan.end(b["id"])
    sch = manager.scheduler
    assert make_extension(Args(), cfg.parse(BASE), manager).plan.scheduler is sch
    assert ext.own is not None  # it starts and stops the one it made


def test_a_pass_is_recorded_with_the_planner_there_as_without(clock):
    """The planner only shows and warns: the plan and the runs stay the same."""

    def night(with_planner):
        t = Clock(T0)
        m = Manager(
            cfg.parse({**BASE, "schedules": MORNING}),
            SimulatedBackend(DEMO_DEVICES),
            Settings(demo=True),
            supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
        )
        m.autostart()
        sch = Scheduler(m.config, m, clock=t, tz=UTC)
        SchedulerExtension(sch).attach(m)
        p = RadioPlan(m, sch, open_outside=lambda r: "a program")
        if with_planner:
            p.attach()
        seen = []
        for _ in range(130):
            sch.tick(t.advance(minutes=1))
            if with_planner:
                p.view()
            seen.append((on(m), [(r.id, r.status) for r in sch.finished.values()]))
        m.shutdown()
        return seen

    assert night(True) == night(False)


def test_the_command_shows_books_and_runs_a_program(client, monkeypatch, capfd):
    from sdrbox.cli import main

    def ask(method, path, body=None, radio=""):
        headers = {"X-Sdrbox-Radio": radio} if radio else {}
        r = client.request(method, path, json=body, headers=headers)
        return r.status_code, r.json(), json.loads(r.headers.get("x-sdrbox-kept", "null"))

    monkeypatch.setattr(plancli, "ask_box", ask)

    def run(*argv):
        out = io.StringIO()
        return main(["plan", *argv], out=out), out.getvalue()

    code, text = run()
    assert code == 0 and "rtl" in text and "watch" in text and "morning" in text
    code, text = run("book", "rtl", "--for", "20m", "--note", "club")
    assert code == 0 and "until" in text
    assert "club" in run()[1]
    assert run("end", "1")[0] == 0
    assert run("end", "1")[0] == 1
    code, text = run("with", "rtl", "--for", "1m", "--", "sh", "-c", "echo recorded; exit 3")
    assert code == 3 and "recorded" in capfd.readouterr().out
    assert client.get("/api/radioplan").json()["bookings"] == []
    assert run("book", "nope", "--for", "20m")[0] == 1


@pytest.mark.parametrize("act", ["start", "stop", "free"])
def test_a_booking_somebody_ends_is_over_at_once(manager, clock, act):
    p = planner(manager, clock)
    p.scheduler.interval = 60  # nobody waits for the next round of the scheduler
    ext = SchedulerExtension(p.scheduler)
    ext.attach(manager)
    ext.start()
    try:
        time.sleep(0.1)
        p.book("rtl", None, T0 + timedelta(hours=1), None, "SDR++")
        with origin.by("person", "Kitchen", where="10.0.0.9", radio="take"):
            if act == "start":
                manager.start_station("aprs")
            elif act == "stop":
                manager.stop_station(p.scheduler.holds("rtl").station)
            else:
                manager.free_device("rtl")
        deadline = time.monotonic() + 5
        while p.bookings and time.monotonic() < deadline:
            time.sleep(0.02)
        assert p.bookings == {}
        assert on(manager) == ("aprs" if act == "start" else None)
    finally:
        ext.stop()


def test_a_time_on_the_command_line_is_the_wall_clock(monkeypatch):
    """Also when the clocks change before it: 8 in the morning stays 8."""
    if not hasattr(time, "tzset"):
        pytest.skip("the zone of the process cannot be changed here")

    class Evening(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 3, 27, 21, 0)

    monkeypatch.setenv("TZ", "Europe/Zurich")
    time.tzset()
    try:
        monkeypatch.setattr(plancli, "datetime", Evening)
        assert plancli._begin("08:00").isoformat() == "2027-03-28T08:00:00+02:00"
        assert plancli._begin("22:00").isoformat() == "2027-03-27T22:00:00+01:00"
        with pytest.raises(plancli.ScheduleError):
            plancli._begin("25:00")
    finally:
        monkeypatch.undo()
        time.tzset()
