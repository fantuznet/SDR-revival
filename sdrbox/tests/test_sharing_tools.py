"""A whole satellite pass while the measuring tools want its radio.

A survey, a gain tuning and a noise measurement stop a station for a while and start
it again. Whenever they begin and end, the pass is recorded and the radio goes back
to the station that runs all day."""

import contextlib
import threading
import types
from datetime import timedelta

import pytest
from sdrbox.gain import GainError
from sdrbox.rfmeasure import MeasureError, Measurer
from test_sharing import booking, clock, die, manager, on, planned  # noqa: F401

from sdrbox import gain, origin, survey

PASS = {"pass": {"station": "meteor", "satellites": ["METEOR-M2-4"], "min_elevation": 20}}
STEP = timedelta(seconds=10)


class Night:
    """The scheduler of one box, a pass that comes soon, and three tools."""

    def __init__(self, manager, clock, tmp_path):  # noqa: F811
        self.m, self.clock = manager, clock
        self.sch = planned(manager, PASS, clock)
        self.run = next(r for r in self.sch.plan() if r.satellite)
        self.gain = gain.make_extension(
            types.SimpleNamespace(simulate="demo"), manager.config, manager
        )
        self.gain._run_slot = self.tuning
        self.noise = Measurer(manager, runner=lambda argv, timeout: self.work())
        self.noise.clock = lambda: clock().timestamp()
        self.survey = survey.Survey(
            manager, survey.Folder(tmp_path), runner=lambda *a, **k: (1, "")
        )
        self.until = None
        self.seen = []  # (when, what runs on airspy, since when the pass is recorded)

    def tick(self):
        # The scheduler is a thread of its own: nothing of a request reaches it.
        t = threading.Thread(target=self.sch.tick)
        t.start()
        t.join(10)
        assert not t.is_alive()

    def go(self, until):
        while self.clock.t < until:
            self.clock.t = min(until, self.clock.t + STEP)
            self.tick()
            self.seen.append((self.clock.t, on(self.m, "airspy"), self.began()))

    def work(self):
        """What a tool does while it has the radio: time passes."""
        self.go(self.until)
        return 1, "broke off"

    def tuning(self, argv, timeout):
        self.work()
        raise GainError("cancelled")

    def use(self, tool, until):
        self.until = until
        with origin.by("person", where="192.0.2.5"):
            if tool == "gain":
                self.gain.tune_now("airspy", "137.9M", pause=True)
            elif tool == "noise":
                self.noise.measure("airspy", 137.9e6, {"lat": 47.0, "lon": 8.0, "take_over": True})
            else:
                rx = {"device": "airspy", "job": "adsb", "take_over": True}
                run = self.survey.start({"duration_s": 3600, "noise": False, "receivers": [rx]})
                self.go(until)
                self.survey.finish()
                self.survey.join(20)
                return run

    def began(self):
        job = self.m.supervisor.get("meteor")
        return job.started_at if job is not None else None


@pytest.fixture
def night(manager, clock, tmp_path):  # noqa: F811
    return Night(manager, clock, tmp_path)


TOOLS = pytest.mark.parametrize("tool", ["survey", "gain", "noise"])


@TOOLS
@pytest.mark.parametrize("end", ["before", "at its start", "during", "at its end", "after"])
def test_a_pass_that_comes_while_a_tool_has_the_radio(night, tool, end):
    run, m = night.run, night.m
    night.go(run.start - timedelta(minutes=2))
    assert on(m, "airspy") == "hf"
    until = {
        "before": run.start - timedelta(minutes=1),
        "at its start": run.start,
        "during": run.start + timedelta(minutes=3),
        "at its end": run.end,
        "after": run.end + timedelta(minutes=1),
    }[end]
    with contextlib.suppress(GainError, MeasureError):  # `work` breaks off
        night.use(tool, until)
    night.go(run.end + timedelta(minutes=2))
    during = [(what, began) for when, what, began in night.seen if run.start <= when < run.end]
    assert {what for what, _ in during} == {"meteor"}  # the tool had to go: all of it is there
    assert len({began for _, began in during}) == 1  # in one piece
    (done,) = night.sch.finished.values()
    assert (done.status, done.reason) == ("done", None)
    assert on(m, "airspy") == "hf" and m.started_by["hf"].kind == "boot"  # still its own


@TOOLS
def test_a_tool_leaves_a_pass_alone(night, tool):
    run, m = night.run, night.m
    night.go(run.start + timedelta(minutes=2))
    job, began = m.supervisor.get("meteor"), night.began()
    if tool == "survey":
        night.use(tool, run.start + timedelta(minutes=4))
        assert any(
            "airspy: left alone, it records METEOR-M2-4" in n for n in night.survey.run["notes"]
        )
    else:
        with pytest.raises(
            (GainError, MeasureError), match=r"airspy.* it records METEOR-M2-4 .* until"
        ):
            night.use(tool, run.start + timedelta(minutes=4))
    assert m.supervisor.get("meteor") is job and night.began() == began
    night.go(run.end + timedelta(minutes=1))
    (done,) = night.sch.finished.values()
    assert (done.status, done.reason) == ("done", None)
    assert on(m, "airspy") == "hf"


def test_a_calibration_leaves_a_planned_run_alone(manager, clock):  # noqa: F811
    sch = planned(manager, {"p": {"station": "pagers", "at": "06:00", "duration": "20m"}}, clock)
    sch.tick()
    ext = gain.make_extension(types.SimpleNamespace(simulate="demo"), manager.config, manager)
    with (
        pytest.raises(GainError, match="rtl is busy: it runs the schedule p until"),
        ext._calibration_lease("rtl", manager.resolved["rtl"], True),
    ):
        pass
    assert on(manager) == "pagers"


def test_a_survey_may_take_over_what_somebody_else_started(night):
    """Ticking "take it over" is the answer, but only the station is meant, not a run."""
    with origin.by("person", where="192.0.2.9"):
        night.m.start_station("aprs")
    rx = {"device": "rtl", "job": "ais", "take_over": True}
    with origin.by("person", where="192.0.2.5"):
        run = night.survey.start({"duration_s": 600, "noise": False, "receivers": [rx]})
    assert run["replaced"] == ["aprs"] and on(night.m) == "ais@rtl"
    night.survey.finish()
    night.survey.join(20)
    assert on(night.m) == "aprs"


@TOOLS
def test_a_tool_leaves_the_radio_of_a_run_that_tries_again(night, tool):
    """Its program broke off, so nothing runs there, but the pass still needs the radio."""
    run, m = night.run, night.m
    night.go(run.start + timedelta(minutes=2))
    die(m, "meteor")
    night.go(night.clock.t + timedelta(seconds=10))
    assert on(m, "airspy") is None and night.sch.holds("airspy").status == "retrying"
    tried_at = night.clock.t
    refused = contextlib.nullcontext()
    if tool != "survey":
        refused = pytest.raises((GainError, MeasureError), match=r"airspy.* it records METEOR-M2-4")
    with refused:
        survey_run = night.use(tool, tried_at)
        assert not survey_run["stations"]
    assert night.clock.t == tried_at and on(m, "airspy") is None
    night.go(tried_at + timedelta(seconds=40))
    assert on(m, "airspy") == "meteor"


def test_a_survey_leaves_a_booked_radio_alone(night):
    night.sch.booked = lambda: [booking(night.clock.t, 30, station="lent-rtl")]
    night.tick()
    with origin.by("person", where="192.0.2.5"):
        rx = {"device": "rtl", "job": "ais", "take_over": True}
        run = night.survey.start({"duration_s": 600, "noise": False, "receivers": [rx]})
    assert on(night.m) == "lent-rtl" and not run["stations"]
    assert any("rtl: left alone, it is kept for" in note for note in run["notes"])


def test_a_tool_that_ends_while_the_pass_is_starting(night):
    """The run takes the radio from the tool, which gives it back at that very moment."""
    run, m = night.run, night.m
    night.go(run.start - timedelta(minutes=1))
    m.stop_station("hf")
    m.subscribe("started", lambda station, job: station == "meteor" and m.put_back("hf", "a tool"))
    night.go(run.start + timedelta(seconds=10))
    assert on(m, "airspy") == "meteor"
    night.go(run.end + timedelta(minutes=1))
    assert on(m, "airspy") == "hf"
