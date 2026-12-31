"""Which passes are worth recording, and the schedule that tunes for each of them."""

import json
import re
import threading
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import amateur_sky, wait_for
from sdrbox.cli import main
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.satplan import Choices, PlanError, Planner, Reports, own_results, parse_reports, rate
from sdrbox.scheduler import ScheduleError, Scheduler, element_source, parse_schedules
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import pointing, satcatalog, satpass, satpictures, satplan

pytest.importorskip("sgp4")

T0 = datetime(2026, 12, 27, 16, 0, tzinfo=UTC)
DAY = timedelta(hours=24)
STATIONS = {
    "listen": {"device": "airspy", "run": "openwebrx", "profiles": ["40m"]},
    "amsat": {
        "device": "airspy", "run": "sdrdsp", "command": "record", "freq": "437.5M",
        "rate": "2.5M", "channel": "125k", "autostart": False,
    },
}  # fmt: skip


@pytest.fixture
def sky(tmp_path):
    return amateur_sky(tmp_path / "sky.json", T0)


def config(sky, schedules=None, stations=None, **satellites):
    return cfg.parse(
        {
            "devices": {"airspy": {"match": {"driver": "airspy"}}},
            "stations": {**STATIONS, **(stations or {})},
            "location": {"lat": 46.5, "lon": 7.0},
            "satellites": {"tle_file": str(sky), "cache_dir": str(sky.parent), **satellites},
            "schedules": schedules or {},
        }
    )


def amateur(**more):
    return {"amateur": {"station": "amsat", "satellites": "amateur", "min_elevation": 15, **more}}


def scheduler(conf, clock=lambda: T0, manager=None):
    return Scheduler(conf, manager, clock=clock, tz=UTC, elements=element_source(conf))


# -- the schedule ---------------------------------------------------------------------


def test_satellites_amateur_is_the_whole_list(sky):
    (s,) = parse_schedules(config(sky, amateur(range="435M-438M")))
    assert s.tune and s.per_day == 12 and s.horizon == 5 and s.span == (435e6, 438e6)
    assert len(s.satellites) == len(satcatalog.builtin().satellites)
    (s,) = parse_schedules(config(sky, amateur(per_day=3), skip=["ISS"]))
    assert "ISS" not in s.satellites and s.per_day == 3
    names = {"some": {"station": "amsat", "satellites": ["RS40S", "UmKA-1"], "tune": True}}
    (s,) = parse_schedules(config(sky, names))
    assert s.satellites == ("RS40S", "UmKA-1") and s.min_elevation == 10


@pytest.mark.parametrize(
    "more, why",
    [
        ({"station": "listen"}, "command: record"),
        ({"tune": False}, "needs tune: true"),
        ({"per_day": -1}, "0 to 200"),
        ({"range": "435M"}, "bad range"),
        ({"range": "438M-435M"}, "bad range"),
        ({"decode": {"pipeline": "x"}}, "unknown pipeline"),
        ({"decode": {"keep": "some"}}, "keep must be heard, full or none"),
        ({"satellites": ["NOSUCH"], "tune": True}, "NOSUCH is not in the list"),
        ({"satellites": ["RS40S"], "per_day": 3}, "per_day needs tune"),
    ],
)
def test_mistakes_in_the_schedule_are_named(sky, more, why):
    with pytest.raises(ScheduleError, match=why):
        parse_schedules(config(sky, amateur(**more)))


def test_nothing_is_recorded_unasked_with_per_day_0(sky):
    sch = scheduler(config(sky, amateur(per_day=0)))
    assert sch.plan(T0, DAY) == []
    left = sch.plan(T0, DAY, everything=True)
    assert {r.reason for r in left} == {"only passes chosen by hand"}
    asked = left[5]
    sch.chosen = lambda _s, p: True if p.aos == asked.start else None
    (run,) = sch.plan(T0, DAY)
    assert run.picked and run.satellite == asked.satellite


def most_in_a_day(runs):
    starts = [r.start for r in runs]
    return max(sum(a <= t < a + DAY for t in starts) for a in starts)


def test_the_best_passes_of_a_day_are_taken(sky):
    sch = scheduler(config(sky, amateur()))
    sch.rate = lambda s, p: p.max_elevation / 90
    runs = sch.plan(T0, DAY)
    assert len(runs) == 12 and {r.status for r in runs} == {"planned"}
    everything = sch.plan(T0, DAY, everything=True)
    left = [r for r in everything if r.status == "left"]
    assert len(everything) > 60 and len(left) == len(everything) - 12
    assert any(r.reason == "12 better passes in 24 hours" for r in left)
    # No two at once, and a day is not all of one satellite.
    for a, b in pairwise(runs):
        assert a.end <= b.start
    assert len({r.satellite for r in runs}) >= 9
    # Two days still have 12 in any 24 hours.
    assert most_in_a_day(sch.plan(T0, 2 * DAY)) <= 12


def test_passes_already_recorded_count(sky):
    sch = scheduler(config(sky, amateur(per_day=4)))
    first = sch.plan(T0, DAY)
    assert len(first) == 4
    done = first[0]
    done.status = "done"
    sch.finished[done.id] = done
    later = sch.plan(done.end + timedelta(minutes=5), DAY)
    assert most_in_a_day([done, *later]) <= 4 and done.id not in {r.id for r in later}


def test_a_pass_nobody_needs_is_never_recorded(sky):
    sch = scheduler(config(sky, amateur(per_day=200)))
    sch.rate = lambda s, p: 0.05
    assert sch.plan(T0, DAY) == []
    assert {r.reason for r in sch.plan(T0, DAY, everything=True)} == {"hardly worth it"}


def test_what_people_choose_wins(sky):
    conf = config(sky, amateur())
    sch = scheduler(conf)
    everything = sch.plan(T0, DAY, everything=True)
    planned = [r for r in everything if r.status == "planned"]
    want, beside = next(
        (r, p) for r in everything for p in planned
        if r.status == "left" and p.start < r.end and r.start < p.end
    )  # fmt: skip
    drop = next(r for r in planned if r is not beside)
    chosen = {(want.satellite, want.start): True, (drop.satellite, drop.start): False}
    sch.chosen = lambda s, p: chosen.get((p.satellite, p.aos))
    after = {r.id: r for r in sch.plan(T0, DAY, everything=True)}
    assert after[want.id].status == "planned" and after[want.id].picked
    assert after[drop.id].status == "left" and after[drop.id].reason == "left out by hand"
    assert after[beside.id].reason == f"{want.satellite} at the same time"
    assert len([r for r in after.values() if r.status == "planned"]) == 12


def test_a_higher_priority_comes_first(sky):
    conf = config(
        sky, {**amateur(), "news": {"station": "listen", "at": "every 3h", "duration": "1h",
                                    "priority": 50}}
    )  # fmt: skip
    sch = scheduler(conf)
    runs = sch.plan(T0, DAY, everything=True)
    news = [r for r in runs if r.schedule == "news"]
    assert news and all(r.status == "planned" for r in news)
    for r in runs:
        if r.status == "planned" and r.satellite:
            assert not any(n.start < r.end and r.start < n.end for n in news)
    assert any(r.reason == "news at the same time" for r in runs)


def test_the_station_is_tuned_for_each_pass(sky, monkeypatch):
    conf = config(sky, amateur())
    m = Manager(
        conf, SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True), supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )  # fmt: skip
    calls = []
    real = m.start_station
    monkeypatch.setattr(m, "start_station", lambda n, **kw: calls.append((n, kw)) or real(n, **kw))
    try:
        sch = scheduler(conf, manager=m)
        ended = []
        m.subscribe("run_finished", lambda run: ended.append(run))
        run = sch.plan(T0, DAY)[0]
        sch.tick(run.start + timedelta(seconds=1))
        (name, kw) = calls[-1]
        sat = satcatalog.builtin().find(run.satellite)
        tuned = satcatalog.tuning(sat, run.start)
        assert name == "amsat" and kw["freq"] == round(tuned.freq)
        assert kw["extra"]["channel"] == tuned.channel and kw["label"] == run.file_label()
        assert f"{round(tuned.freq)}" in " ".join(m.supervisor.get("amsat").argv)
        sch.tick(run.end)
        assert [(r.satellite, r.status, r.freq) for r in ended] == [
            (run.satellite, "done", tuned.freq)
        ]
        # Run now: the best of those that are up, else a clear word.
        none_up = run.end + timedelta(seconds=1)
        while any(r.start <= none_up < r.end for r in sch.plan(none_up, DAY, everything=True)):
            none_up += timedelta(minutes=1)
        with pytest.raises(ScheduleError, match="no satellite"):
            sch.run_now("amateur", none_up)
    finally:
        m.shutdown()


# -- the rating -------------------------------------------------------------------------


def test_reports_of_radio_amateurs():
    rows = [
        {"name": "RS40S_[SSTV]", "report": "Heard", "report_count": 7},
        {"name": "RS40S_[TLM]", "report": "Telemetry Only", "report_count": 2},
        {"name": "RS40S_[SSTV]", "report": "Not Heard", "report_count": 1},
        {"name": "ISS_[SSTV]", "report": "Not Heard", "report_count": 11},
        {"name": "Odd", "report": "Heard", "report_count": "many"},
        {"name": "Odd", "report": "Heard", "report_count": -4},
        "odd",
    ]
    got = parse_reports(json.dumps({"data": rows}))
    assert got == {"RS40S": (9, 10), "ISS": (0, 11)}
    assert parse_reports('{"data": null}') == {}


def test_reports_are_asked_for_seldom():
    now, asked, answer = [1000.0], [], ['{"data": [{"name": "ISS_[FM]", "report": "Heard", "report_count": 5}]}']  # fmt: skip

    def fetch():
        asked.append(now[0])
        if isinstance(answer[0], Exception):
            raise answer[0]
        return answer[0]

    reports = Reports(True, fetch, lambda: now[0])
    iss = satcatalog.builtin().find("ISS")
    assert reports.of(iss) is None
    reports.refresh()
    reports.refresh()
    assert len(asked) == 1 and reports.of(iss) == (5, 5) and reports.error is None
    answer[0] = OSError("no network")
    now[0] += satplan.AMSAT_EVERY
    reports.refresh()
    assert reports.of(iss) == (5, 5) and "no network" in reports.error  # the old ones, for a day
    now[0] += satplan.AMSAT_EVERY
    reports.refresh()
    assert len(asked) == 2  # after an error it waits longer
    now[0] += satplan.AMSAT_OLD
    assert reports.of(iss) is None
    off = Reports(False, fetch, lambda: now[0])
    off.refresh()
    assert len(asked) == 2


def test_what_makes_a_pass_worth_recording():
    iss = satcatalog.builtin().find("ISS")
    pictures, aprs = iss.downlinks
    event = rate(iss, (pictures, aprs), 60, (0, 11))
    packets = rate(iss, (aprs,), 60, (0, 11))
    assert event.stars == 3 and event.worth > 4 * packets.worth
    assert event.reasons[0].startswith("event until 07 January: ARISS")
    assert "heard in 0 of 11 reports to AMSAT in 3 days" in packets.reasons
    # Higher is better, and so is a satellite that others hear.
    sat = satcatalog.builtin().find("RS40S")
    assert rate(sat, sat.downlinks, 80).worth > rate(sat, sat.downlinks, 20).worth
    assert (
        rate(sat, sat.downlinks, 60, (1, 20)).worth < rate(sat, sat.downlinks, 60, (20, 20)).worth
    )
    # Two reports say little: then the SatNOGS stations count.
    assert "SatNOGS" in rate(sat, sat.downlinks, 60, (0, 2)).reasons[0]
    # What this box got out of its own recordings counts more and more.
    chances = [rate(sat, sat.downlinks, 60, (9, 10), (0, n)).chance for n in (0, 1, 4)]
    assert chances[0] > chances[1] > chances[2] and chances[2] < 0.35


def test_own_results_count_for_three_weeks():
    def note(state, days, **more):
        at = (T0 - timedelta(days=days)).isoformat()
        return {"kind": "signals", "satellite": "RS40S", "state": state, "time": at, **more}

    notes = [
        note("done", 1), note("empty", 2), note("failed", 2), note("done", 40),
        note("done", 1, kind=None), {"kind": "signals", "state": "done"},
    ]  # fmt: skip
    assert own_results(notes, T0) == {"RS40S": (1, 2)}


# -- the list for people --------------------------------------------------------------------


def planner(conf, state=None, real=True, **more):
    schedules = parse_schedules(conf)
    sch = scheduler(conf) if real and schedules else None
    return Planner(
        conf, sch, Reports(False), state, elements=element_source(conf), clock=lambda: T0, **more
    )


def test_the_list_without_a_schedule(sky):
    plan = planner(config(sky))
    asked, read = threading.Event(), plan.elements.orbits
    plan.elements.orbits = lambda names: asked.wait(10) and read(names)
    assert plan.rows()["loading"]  # orbits are read in the background
    asked.set()
    assert wait_for(lambda: not plan.rows()["loading"])
    got = plan.rows()
    best = [p for p in got["passes"] if p["status"] == "best"]
    assert got["schedules"] == [] and len(best) == 12 and len(got["passes"]) > 60
    for p in best:
        assert p["reasons"] and p["downlinks"][0]["what"] and p["stars"] in (1, 2, 3)
        assert p["max_elevation"] == pytest.approx(max(up for _, _, up in p["track"]), abs=6)
        assert p["track"][0][2] == pytest.approx(5, abs=0.3)
    with pytest.raises(PlanError, match="no schedule"):
        plan.choose(best[0]["satellite"], best[0]["start"], True)
    assert set(plan.orbits()) == {s.name for s in satcatalog.builtin().satellites}


def test_the_list_of_a_schedule_and_choices_that_stay(sky, tmp_path):
    state = tmp_path / "state" / "satplan.json"
    conf = config(sky, amateur())
    plan = planner(conf, state)
    got = plan.rows(wait=True)
    assert got["schedules"] == ["amateur"]
    left = next(p for p in got["passes"] if p["status"] == "left")
    kept = next(p for p in got["passes"] if p["status"] == "planned")
    plan.choose(left["satellite"], left["start"], True)
    plan.choose(kept["satellite"], kept["start"], False)

    def now(planner_):
        return {(p["satellite"], p["start"]): p for p in planner_.rows(wait=True)["passes"]}

    for p in (plan, planner(conf, state)):  # also after a restart
        rows = now(p)
        assert rows[left["satellite"], left["start"]]["picked"]
        assert rows[left["satellite"], left["start"]]["status"] == "planned"
        assert rows[kept["satellite"], kept["start"]]["why"] == "left out by hand"
    plan.choose(kept["satellite"], kept["start"], None)
    assert now(plan)[kept["satellite"], kept["start"]]["status"] in ("planned", "left")
    assert now(plan)[kept["satellite"], kept["start"]]["why"] != "left out by hand"


def test_choices_are_checked(sky, tmp_path):
    plan = planner(config(sky, amateur()), tmp_path / "s.json")
    at = (T0 + timedelta(hours=1)).isoformat()
    for bad in (("NOSUCH", at), ("ISS", "soon"), ("ISS", "2026-12-27T17:00:00"),
                ("ISS", (T0 + timedelta(days=9)).isoformat())):  # fmt: skip
        with pytest.raises(PlanError):
            plan.choose(*bad, True)
    (tmp_path / "bad.json").write_text('{"choices": [{"satellite": "ISS"}, 3]}')
    assert Choices(tmp_path / "bad.json", lambda: T0).items == []
    (tmp_path / "bad.json").write_text("[")
    assert Choices(tmp_path / "bad.json", lambda: T0).items == []
    # Old ones go, and there is an end to their number.
    choices = Choices(None, lambda: T0)
    choices.set("ISS", T0 - timedelta(days=2), True)
    choices.set("ISS", T0, True)
    assert len(choices.items) == 1 and choices.get("ISS", T0 + timedelta(seconds=40)) is True
    choices.items = choices.items * satplan.MAX_CHOICES
    with pytest.raises(PlanError, match="too many"):
        choices.set("ISS", T0 + timedelta(hours=5), True)


def test_the_web_side(sky, tmp_path):
    conf = config(sky, amateur())
    sch = scheduler(conf, clock=lambda: datetime.now(UTC))
    sch.orbits()
    heard = {}
    manager = SimpleNamespace(
        scheduler=sch, settings=SimpleNamespace(data_dir=tmp_path, demo=False),
        subscribe=lambda event, fn: heard.setdefault(event, fn),
    )  # fmt: skip
    ext = satplan.make_extension(SimpleNamespace(satplan_file=str(tmp_path / "p")), conf, manager)
    ext.planner.reports.enabled = False
    ext.attach(manager)
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as web:
        got = web.get("/api/satplan").json()
        assert got["passes"] and got["pointing"] is False and got["reports"]["on"] is False
        one = next(p for p in got["passes"] if p["status"] == "left")
        body = {"satellite": one["satellite"], "start": one["start"], "record": True}
        assert web.post("/api/satplan/choose", json=body).json() == {"ok": True}
        assert web.post("/api/satplan/choose", json={**body, "satellite": "X"}).status_code == 409
        assert web.post("/api/satplan/choose", json={**body, "record": "x"}).status_code == 422
        rows = web.get("/api/satplan?hours=9999").json()
        assert rows["hours"] == 48 and any(p["picked"] for p in rows["passes"])
        # What Python says about a number that is none stays in the log.
        got = web.get("/api/satplan?hours=nan").json()
        assert got == {"error": satplan.NO_LIST, "passes": []}
        broken = satpass.SatError("cannot safely read element file /home/somebody/tle.txt")
        for error, said in ((broken, satplan.NO_LIST), (satpass.NoSgp4("x"), satpass.NEEDS_SGP4)):
            with pytest.MonkeyPatch.context() as m:
                m.setattr(ext.planner, "rows", Mock(side_effect=error))
                assert web.get("/api/satplan").json() == {"error": said, "passes": []}
    assert set(manager.satellite_orbits()) == set(sch.orbits())
    # A changed stations file counts at once.
    conf2 = config(sky, amateur(), skip=["ISS"])
    heard["reloaded"](conf2)
    assert ext.planner.catalog.find("ISS") is None
    ext.start()
    ext.stop()


def test_pass_details_keep_the_catalogue_downlinks_when_the_orbit_name_differs(sky):
    rows = json.loads(sky.read_text())
    iss = next(row for row in rows if row["NORAD_CAT_ID"] == 25544)
    iss["OBJECT_NAME"] = "ISS (ZARYA)"
    sky.write_text(json.dumps(rows))
    plan = planner(config(sky))
    listed = next(p for p in plan.rows(24, wait=True)["passes"] if p["satellite"] == "ISS")
    details = plan.one("ISS", listed["start"])
    assert listed["downlinks"]
    assert [d["freq"] for d in details["downlinks"]] == [d["freq"] for d in listed["downlinks"]]


def test_one_pass_second_by_second(sky, tmp_path):
    conf = config(sky, amateur())
    ext = satplan.make_extension(
        SimpleNamespace(satplan_file=str(tmp_path / "p")), conf, SimpleNamespace(
            scheduler=scheduler(conf), settings=SimpleNamespace(data_dir=tmp_path, demo=False),
            subscribe=lambda event, fn: None),
    )  # fmt: skip
    planner = ext.planner
    planner.clock, planner.reports.enabled = lambda: T0, False
    listed = planner.rows(24, wait=True)["passes"][0]
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as web:
        ask = {"satellite": listed["satellite"], "start": listed["start"]}
        got = web.get("/api/satplan/pass", params=ask).json()
        for bad in ({"start": "x"}, {"start": "2020-01-01T00:00:00+00:00"}, {"satellite": "X"}):
            assert web.get("/api/satplan/pass", params={**ask, **bad}).status_code == 404
        late = (datetime.fromisoformat(listed["start"]) + timedelta(minutes=40)).isoformat()
        assert web.get("/api/satplan/pass", params={**ask, "start": late}).status_code == 404
    rows = [dict(zip(got["columns"], r, strict=True)) for r in got["rows"]]
    assert 40 < len(rows) <= satplan.MAX_STEPS + 1
    assert got["downlinks"][0]["freq"] > 1e8
    top = max(rows, key=lambda r: r["elevation"])
    assert top["elevation"] == pytest.approx(listed["max_elevation"], abs=0.6)
    # Nearest where it is highest, and there the shift goes from plus to minus.
    near = min(rows, key=lambda r: r["km"])
    assert abs(near["s"] - top["s"]) < 20 and abs(near["share"]) < 2e-6
    assert rows[0]["share"] > 1.5e-5 and rows[-1]["share"] < -1.5e-5
    assert rows[0]["elevation"] == pytest.approx(0, abs=0.5)
    assert all(300 < r["height_km"] < 1600 for r in rows)
    assert 7 < got["speed_kms"] < 7.8 and 88 < got["period_min"] < 120


def test_the_point_page_leads_through_a_pass_of_the_plan(sky, tmp_path):
    """The panel's link "Point at it" opens /point?sat=NAME&freq=HZ."""
    conf = config(sky, amateur())
    manager = Manager(conf, SimulatedBackend(DEMO_DEVICES), Settings(data_dir=tmp_path))
    args = SimpleNamespace(satplan_file=str(tmp_path / "p"))
    app = FastAPI()
    for module in (satplan, pointing):
        ext = module.make_extension(args, conf, manager)
        ext.attach(manager)
        ext.routes(app)
        if module is satplan:
            ext.planner.reports.enabled = False
    with TestClient(app) as web:
        assert wait_for(lambda: not web.get("/api/satplan").json()["loading"])
        got = web.get("/api/satplan").json()
        assert got["pointing"] is True
        here = {"lat": 47.0, "lon": 8.0}
        for name in {p["satellite"] for p in got["passes"]}:
            one = web.get("/api/point/pass", params={"sat": name, **here})
            assert one.status_code == 200 and one.json()["name"] == name


def test_no_position_is_said(sky):
    conf = cfg.parse({"satellites": {"tle_file": str(sky)}})
    ext = satplan.make_extension(None, conf, SimpleNamespace(subscribe=lambda *a: None))
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as web:
        got = web.get("/api/satplan").json()
    assert got["passes"] == [] and "position" in got["error"]


def test_a_page_does_not_name_the_file_with_the_orbits(sky, tmp_path, caplog):
    """The log does: the page is for everybody who may look at the dashboard."""
    broken = tmp_path / "private" / "orbits.txt"
    broken.parent.mkdir()
    broken.write_bytes(b"\xff" * 80)
    sch = scheduler(config(broken, amateur()), clock=lambda: datetime.now(UTC))
    assert sch.orbits() == {}
    said = "the file with the orbits cannot be read: the log of the dashboard says why"
    assert sch.errors[0] == said and str(broken) in caplog.text
    caplog.clear()

    conf = config(sky, amateur())
    manager = SimpleNamespace(
        scheduler=None, settings=SimpleNamespace(data_dir=tmp_path, demo=False),
        subscribe=lambda *a: None,
    )  # fmt: skip
    ext = satplan.make_extension(None, conf, manager)

    def fails(*args):
        raise satpass.SatError(f"cannot safely read element file {broken}", said)

    ext.planner.rows = ext.planner.one = fails
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as web:
        assert web.get("/api/satplan").json() == {"error": satplan.NO_LIST, "passes": []}
        one = web.get("/api/satplan/pass", params={"satellite": "ISS", "start": "x"})
        assert one.status_code == 404 and one.json()["detail"] == said
    assert caplog.text.count(str(broken)) == 2


def test_of_equally_promising_passes_the_higher_one_is_taken(sky):
    # Above 55 degrees the rating of a satellite's passes is the same number.
    sch = scheduler(config(sky, amateur(per_day=1)))
    sch.rate = lambda s, p: 0.5
    (run,) = sch.plan(T0, DAY)
    everything = sch.plan(T0, DAY, everything=True)
    assert run.max_elevation == max(r.max_elevation for r in everything)


def test_the_same_passes_are_planned_however_far_one_looks(sky):
    """The planner asks for 12 hours, `schedule list` for 48 and the box itself for 24."""
    sch = scheduler(config(sky, amateur(per_day=3)))

    def planned(hours, until):
        runs = sch.plan(T0, timedelta(hours=hours))
        assert all(r.start < T0 + timedelta(hours=hours) for r in runs)
        return [r.id for r in runs if r.start < T0 + timedelta(hours=until)]

    day = planned(24, 24)
    assert len(day) == 3
    for hours in (1, 2, 6, 12):
        assert planned(hours, hours) == planned(24, hours)
    for hours in (36, 48):
        assert planned(hours, 24) == day


def test_schedule_list_shows_the_passes_that_the_box_records(sky, tmp_path, capsys, monkeypatch):
    import yaml

    amateur_sky(sky, datetime.now(UTC))
    monkeypatch.setenv("SDR_DATA", str(tmp_path))
    monkeypatch.setattr(satplan, "STATE", str(tmp_path / "satplan.json"))
    path = tmp_path / "stations.yaml"
    doc = {
        "devices": {"airspy": {"match": {"driver": "airspy"}}}, "stations": STATIONS,
        "satellites": {"tle_file": str(sky), "amsat_reports": False},
        "location": {"lat": 46.5, "lon": 7.0}, "schedules": amateur(),
    }  # fmt: skip
    path.write_text(yaml.safe_dump(doc))

    def planned(*command):
        assert main(["--config", str(path), *command, "--utc"]) == 0
        rows = [r for r in capsys.readouterr().out.splitlines() if "planned" in r]
        name = r"(\S+) max " if command[0] == "schedule" else r"^\S+ [\d:]+ +[\d:]+ +(\S+)"
        return sorted(re.search(name, r)[1] for r in rows)

    listed = planned("schedule", "list")
    assert len(listed) > 5 and listed == planned("satplan")
    # A pass chosen by hand is in both, too.
    left = [(p["start"], p["satellite"]) for p in rows_left(path)]
    start, satellite = min(p for p in left if p[1] not in listed)
    choices = satplan.Choices(tmp_path / "satplan.json", lambda: datetime.now(UTC))
    choices.set(satellite, datetime.fromisoformat(start), True)
    again = planned("schedule", "list")
    assert satellite in again and again == planned("satplan")


def rows_left(path):
    """The passes that the plan leaves out and that do not clash with a planned one."""
    conf = cfg.load(path)
    source = element_source(conf, None)
    sch = Scheduler(conf, schedules=parse_schedules(conf), elements=source)
    got = satplan.Planner(conf, sch, elements=source).rows(24, wait=True)
    return [p for p in got["passes"] if p["why"] and "better passes" in p["why"]]


def test_command_line(sky, tmp_path, capsys, monkeypatch):
    import yaml

    now = datetime.now(UTC)
    amateur_sky(sky, now)
    monkeypatch.setenv("SDR_DATA", str(tmp_path))
    monkeypatch.setattr(satplan, "STATE", str(tmp_path / "satplan.json"))
    path = tmp_path / "stations.yaml"

    def write(**more):
        doc = {
            "devices": {"airspy": {"match": {"driver": "airspy"}}}, "stations": STATIONS,
            "satellites": {"tle_file": str(sky), "amsat_reports": False}, **more,
        }  # fmt: skip
        path.write_text(yaml.safe_dump(doc))

    write(location={"lat": 46.5, "lon": 7.0})
    assert main(["--config", str(path), "satplan", "--utc"]) == 0
    out = capsys.readouterr().out
    assert "WORTH" in out and "MHZ" in out and "No schedule records them yet" in out
    assert len(out.splitlines()) - 2 in (12, 13)  # one more where a pass is going on now
    write(location={"lat": 46.5, "lon": 7.0}, schedules=amateur())
    assert main(["--config", str(path), "satplan", "--all"]) == 0
    out = capsys.readouterr().out
    assert "planned" in out and "better passes" in out and "No schedule" not in out
    write()
    assert main(["--config", str(path), "satplan"]) == 2
    assert "position" in capsys.readouterr().out


def test_satellites_that_only_gr_satellites_reads(sky, monkeypatch):
    plan = planner(config(sky))
    ao73 = satpass.Pass(
        "AO-73", T0, T0 + timedelta(minutes=10), 60.0, T0 + timedelta(minutes=5), True
    )
    monkeypatch.setattr(satpictures, "gr_satellites", lambda: None)
    assert plan.rating(ao73).worth == 0 and "not installed" in plan.rating(ao73).reasons[0]
    monkeypatch.setattr(satpictures, "gr_satellites", lambda: "/usr/bin/gr_satellites")
    assert plan.rating(ao73).worth > 0.1
