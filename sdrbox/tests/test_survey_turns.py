"""The wide job of the antenna survey: one radio takes every source in turn (surveyturns.py),
and the result band by band (surveybands.py)."""

import io
import math
import re
import sys
import threading
import time
from itertools import pairwise
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.invent import PanelError
from sdrbox.reception import Reception
from test_survey import HOME, _wait, box  # noqa: F401

from sdrbox import coverage, survey, surveybands, surveyturns
from sdrbox import surveyturns as st

# What a survey does when nobody ticks more.
ROUND = [t for t in st.TURNS if set(t.sources) & set(st.USUAL)]

# ---------------------------------------------------------------- dividing the time


def test_a_quarter_of_an_hour_is_one_round_with_every_source():
    parts, late = st.divide(ROUND, 900)
    assert [t.id for t, _ in parts] == [t.id for t in ROUND] and not late
    assert sum(s for _, s in parts) == pytest.approx(900)
    assert max(parts, key=lambda p: p[1])[0].id == "aircraft"


@pytest.mark.parametrize("duration", [60, 100, 300, 420, 900, 1800, 3600, 7200])
def test_no_turn_is_too_short_and_the_time_is_used_up(duration):
    parts, late = st.divide(ROUND, duration)
    assert sum(s for _, s in parts) == pytest.approx(duration)
    assert all(s >= t.least - 1e-6 for t, s in parts)
    assert {t.id for t, _ in parts} | {t.id for t in late} == {t.id for t in ROUND}
    # With too little time the least telling ones are left out, never the aircraft.
    assert parts[0][0].id == "aircraft" and (not late or late[-1].id == "sonde")


def test_an_hour_is_several_short_rounds():
    parts, _ = st.divide(ROUND, 3600)
    assert sum(t.id == "aircraft" for t, _ in parts) == 3


def test_one_source_gets_all_the_time_even_when_it_is_little():
    assert st.divide([st.TURNS[1]], 20) == ([(st.TURNS[1], 20.0)], [])
    assert st.divide([], 20) == ([], [])


def test_slices_start_where_the_known_senders_are():
    middles = st.slices(87.5e6, 108e6, [100.1e6, 100.3e6, 90.1e6])
    assert abs(middles[0] - 100.2e6) < 1.1e6 and abs(middles[1] - 90.1e6) < 1.1e6
    ordered = sorted(middles)
    steps = [b - a for a, b in pairwise(ordered)]
    assert max(steps) <= st.SLICE_HZ and ordered[0] - st.SLICE_HZ / 2 <= 87.5e6
    assert ordered[-1] + st.SLICE_HZ / 2 >= 108e6 and len(set(middles)) == len(middles)
    # Without a list the first looks are far from each other.
    plain = st.slices(87.5e6, 108e6)
    assert min(abs(a - b) for a, b in pairwise(plain)) > 4e6


# ---------------------------------------------------------------- answers


def test_sources_of_a_radio_are_checked():
    rx = {"device": "airspy", "job": "all"}
    got = survey.parse_setup({"receivers": [rx]}, ["airspy"])["receivers"][0]
    assert got["sources"] == list(st.USUAL) and "tetrapol" not in got["sources"]
    asked = {**rx, "sources": ["tetrapol", "aircraft"]}
    got = survey.parse_setup({"receivers": [asked]}, ["airspy"])["receivers"][0]
    assert got["sources"] == ["aircraft", "tetrapol"]
    for bad, words in ((["polycom"], "unknown source"), ([], "at least one"), ("fm", "a list")):
        with pytest.raises(survey.SurveyError, match=words):
            survey.parse_setup({"receivers": [{**rx, "sources": bad}]}, ["airspy"])


def test_what_each_radio_can_take(box):  # noqa: F811
    _m, eng = box()
    radios = {r["device"]: r for r in eng.radios()}
    assert all(set(r["turns"]) == set(st.CHOICES) for r in radios.values())
    assert radios["airspy"]["can"]["all"]["ok"] and radios["airspy"]["turns"]["fm"]["ok"]
    assert radios["airspy"]["turns"]["tetrapol"]["ok"]
    for r in radios.values():
        assert all(t["ok"] or t["why"] for t in r["turns"].values()), r


# ---------------------------------------------------------------- a run


ALL = {
    "duration_s": 900,
    "noise": False,
    "terrain": False,
    "receivers": [
        {"device": "airspy", "job": "all", "antenna": {"type": "discone", "height_m": 8}}
    ],
}


def _run(eng, step=5.0, until=None):
    """Let a survey run through on a clock of its own."""
    base = time.time()
    clock = [base]
    eng.clock = lambda: clock[0]

    def wait(seconds):
        clock[0] += max(0.5, min(seconds, step))
        return bool(until and clock[0] - base >= until)

    eng._wake = SimpleNamespace(wait=wait, clear=lambda: None, set=lambda: None)
    return clock


def test_every_source_has_its_turn_and_the_radio_is_free_again(box):  # noqa: F811
    m, eng = box()
    _run(eng)
    eng.start(ALL)
    _wait(eng)
    run = eng.run
    seen = {s for t in run["turns"] for job, _ in t["what"] for s in job.split("+")}
    assert seen == set(st.USUAL)
    assert all(t["until"] and t["until"] > t["from"] for t in run["turns"])
    spent = sum(t["until"] - t["from"] for t in run["turns"])
    assert 850 <= spent <= 901
    # One after the other, never two on one radio.
    order = sorted((t["from"], t["until"]) for t in run["turns"])
    assert all(a[1] <= b[0] + 1e-6 for a, b in pairwise(order))
    assert (
        not run["started_here"] or m.supervisor.jobs()[run["started_here"][-1]].state == "stopped"
    )
    assert not [n for n in m.quick if n.endswith("@airspy")]
    # 380 to 400 MHz is not listened to when nobody ticked it.
    assert not any(380e6 <= hz < 400e6 for t in run["turns"] for _, hz in t["what"])
    # The classic picture is of one kind only, the sky view comes with it.
    assert set(run["result"]["receivers"][0]["kinds"]) == {"adsb"}
    assert run["result"]["sky"][0]["device"] == "airspy"


def test_a_short_survey_says_what_it_left_out(box):  # noqa: F811
    _m, eng = box()
    _run(eng)
    eng.start({**ALL, "duration_s": 60})
    _wait(eng)
    assert any("too little time for" in n and "weather balloons" in n for n in eng.run["notes"])


def test_a_station_somebody_starts_meanwhile_keeps_the_radio(box):  # noqa: F811
    _m, eng = box()
    clock = _run(eng, step=1.0)
    eng.start(ALL)
    took = []

    def ran(device):
        # From the second turn on the radio is somebody else's for five minutes.
        busy = 280 < clock[0] - eng.run["started"] < 580
        took.append(busy)
        return [{"station": "somebody", "kind": None, "state": "running"}] if busy else []

    eng._running_on = ran
    _wait(eng)
    run = eng.run
    assert any(took) and any("while somebody ran on the radio" in n for n in run["notes"])
    begun = [t["from"] - run["started"] for t in run["turns"]]
    assert not [b for b in begun if 281 < b < 580] and [b for b in begun if b >= 580]


def test_a_source_that_cannot_start_gives_its_time_to_the_others(box, monkeypatch):  # noqa: F811
    _m, eng = box()
    _run(eng)
    real = surveyturns.station

    def station(manager, device, step):
        if step["turn"] == "aprs":
            raise ValueError("direwolf is not installed")
        return real(manager, device, step)

    monkeypatch.setattr(surveyturns, "station", station)
    eng.start(ALL)
    _wait(eng)
    run = eng.run
    assert any("no turn for APRS: direwolf is not installed" in n for n in run["notes"])
    assert sum(t["until"] - t["from"] for t in run["turns"]) > 850


def test_the_tetrapol_turn_only_when_it_is_ticked(box):  # noqa: F811
    m, _eng = box()
    step = {"turn": "networks", "sources": ["dmr", "tetra", "tetrapol"], "seconds": 60}
    fields = st.station(m, "airspy", step).extra
    slices = [*fields.get("slices", []), *fields.get("search", [])]
    assert any("tetrapol" in s for s in slices) and any("dmr" in s for s in slices)
    step["sources"] = ["dmr", "tetra"]
    fields = st.station(m, "airspy", step).extra
    assert not any("tetrapol" in s for s in [*fields.get("slices", []), *fields.get("search", [])])


def test_a_gps_turn_ends_with_its_snapshot(box):  # noqa: F811
    """A snapshot takes some seconds: the rest of the turn goes to the next source."""
    m, eng = box(demo=False)

    class Gps:
        capture, queue, results = None, [], "/nowhere"

        def plan(self, name, fix):
            return "key", []

        def request(self, name, fix=False):
            self.queue.append((name, fix))

    m.gps = Gps()
    run = {"rota": {"airspy": {"steps": [{"turn": "gps", "sources": ["gps"], "seconds": 75}],
                               "next": 0, "until": None, "began": 0.0, "now": None,
                               "gps": False}},
           "turns": [], "notes": [], "demo": False, "ends": 1e12, "started_here": [],
           "stations": {}}  # fmt: skip
    eng._running_on = lambda device: []
    rota = st.Rota(eng, run, "airspy")
    eng.clock = lambda: 1000.0
    rota.step(1000.0)
    assert m.gps.queue == [("airspy", False)] and rota.due(1020.0) == 55.0
    m.gps.queue.clear()
    assert rota.due(1020.0) == 0.0
    eng.clock = lambda: 1020.0
    rota.step(1020.0)
    assert run["turns"][0]["until"] == 1020.0
    rota.leave()
    assert m.gps.queue == []


# ---------------------------------------------------------------- the result band by band


def _adsb(m, ts, brg, km, k, station="adsb@airspy"):
    lat, lon = coverage.destination(*HOME, brg, km)
    m.message_store.add(
        station,
        {"hex": f"a{k:05x}", "lat": lat, "lon": lon, "alt_baro": 34000, "rssi": -20.0},
        ts,
        "readsb",
    )


def _scan(m, ts, name, hz, result):
    """A block of the network watch, as the box stores it."""
    m.message_store.add(
        "netwatch@airspy",
        {"event": "invent", "name": name, "freq": hz, "rate": 2.4e6, "seconds": 2.5,
         "result": result},
        ts,
        "sdrdsp",
    )  # fmt: skip


def _networks(m, ts, level, n=6):
    channels = [
        {"frequency_hz": 438_300_000 + 25_000 * k, "level_db": level + k, "type": "repeater",
         "colour_code": 1} for k in range(n)
    ]  # fmt: skip
    _scan(m, ts, "dmr", 438.8e6, {"channels": channels})


def _finished(eng, started, minutes=10, name="roof", level=20.0):
    m, until = eng.manager, started + minutes * 60
    turns = [
        {"device": "airspy", "station": "adsb@airspy", "what": [["aircraft", 1090e6]],
         "from": started, "until": started + 300, "gain": "15 dB"},
        {"device": "airspy", "station": "netwatch@airspy",
         "what": [["dmr", 438.8e6], ["tetra", 420.9e6]], "from": started + 300, "until": until,
         "gain": "12 dB"},
    ]  # fmt: skip
    for k in range(240):
        _adsb(m, started + k, k * 7 % 360, 60 + k % 90, k % 40)
    _networks(m, started + 400, level)
    run = {
        "id": time.strftime("%Y%m%d-%H%M%S", time.localtime(started)), "name": name,
        "state": "analysing", "demo": False, "home": list(HOME), "started": started,
        "listened_until": until, "ends": until, "stations": {"adsb@airspy": "airspy"},
        "started_here": [], "replaced": [], "noise": {}, "notes": [], "turns": turns,
        "rota": {"airspy": {}}, "gps": [],
        "setup": survey.parse_setup({**ALL, "receivers": [ALL["receivers"][0]]}, ["airspy"]),
    }  # fmt: skip
    return run


def _panel(argv, timeout):
    if argv[0] == "reception-fixed":
        return {"senders": [], "points": []}
    raise PanelError("no terrain here")


def test_the_result_holds_the_time_of_the_survey_only(box):  # noqa: F811
    m, eng = box(demo=False, panel=_panel)
    now = time.time() - 4000
    _adsb(m, now - 50, 90, 350, 999)  # before it
    _adsb(m, now + 700, 90, 350, 998)  # after it
    _adsb(m, now + 100, 90, 350, 997, "adsb@hackrf")  # another radio
    run = _finished(eng, now)
    out = surveybands.result(m, run, run["listened_until"], None, _panel)
    rows = {r["band"]: r for r in out["rows"]}
    air = rows["1090"]["sources"][0]
    assert air["id"] == "aircraft" and air["n"] == 240 and air["km"] < 200 and air["who"] >= 35
    assert rows["1090"]["seconds"] == 300 and rows["1090"]["gains"][0]["gain"] == "15 dB"
    assert rows["1090"]["antenna"]["type"] == "discone" and rows["1090"]["device"] == "airspy"
    dmr = next(s for s in rows["70cm"]["sources"] if s["id"] == "dmr")
    assert dmr["unplaced"] == 6 and dmr["km"] is None
    # What was listened to and brought nothing is said, what nobody asked for is not.
    assert [s["id"] for s in out["idle"]] == ["tetra"]
    assert not out["demo"] and out["rows"][0]["change"] is None


def test_steady_senders_tell_what_a_new_antenna_changed(box):  # noqa: F811
    m, eng = box(demo=False, panel=_panel)
    now = time.time() - 9000
    old = _finished(eng, now, name="old whip", level=20.0)
    new = _finished(eng, now + 5000, name="discone", level=23.5)
    out = surveybands.result(m, new, new["listened_until"], old, _panel)
    change = next(r["change"] for r in out["rows"] if r["band"] == "70cm")
    assert change["db"] == 3.5 and change["than"] == "old whip" and change["n"] == 6
    assert change["other_gain"] is False
    assert any(f["kind"] == "change" for f in out["findings"])
    new_ant = new["setup"]["receivers"][0]["antenna"]
    new_ant["receive_path"] = {"filter": "70 cm"}
    out = surveybands.result(m, new, new["listened_until"], old, _panel)
    assert out["rows"] and all(r["change"] is None for r in out["rows"])
    assert not any(f["kind"] == "change" for f in out["findings"])
    del new_ant["receive_path"]
    # One of another place says nothing about this antenna.
    old["home"] = [HOME[0] + 0.1, HOME[1]]
    out = surveybands.result(m, new, new["listened_until"], old, _panel)
    assert all(r["change"] is None for r in out["rows"])


def test_an_analysed_survey_carries_its_bands_and_a_fault_there_costs_only_them(
    box,  # noqa: F811
    monkeypatch,
):
    _m, eng = box(demo=False, panel=_panel)
    run = _finished(eng, time.time() - 4000)
    res = _analysed(eng, run)
    assert [r["band"] for r in res["bands"]["rows"]] == ["1090", "70cm", "uhf"]
    assert res["receivers"][0]["decodes"] == 240
    monkeypatch.setattr(surveybands, "result", lambda *a: 1 / 0)
    res = _analysed(eng, run)
    assert res["bands"] is None and res["receivers"][0]["decodes"] == 240
    assert any("No result band by band" in n for n in run["notes"])


def _analysed(eng, run):
    run["result"], run["state"] = eng.analyse(run), "done"
    eng.folder.save(run)
    eng.add_bands(run)
    return eng.folder.load(run["id"])["result"]


def test_a_survey_does_not_wait_for_its_bands(box, monkeypatch):  # noqa: F811
    """The sums for them take seconds, on a small computer many: the coverage is there before,
    the radios are back at their stations and the next survey can start."""
    m, eng = box()
    m.reception = None
    go, begun = threading.Event(), threading.Event()

    def slow(*a):
        begun.set()
        assert go.wait(20)
        return {"rows": []}

    monkeypatch.setattr(surveybands, "result", slow)
    app = FastAPI()
    ext = survey.make_extension(SimpleNamespace(survey_dir=eng.folder.path), None, m)
    ext.engine = eng
    ext.routes(app)
    with TestClient(app) as c:
        eng.start(ALL)
        first = eng.run["id"]
        eng.finish()
        assert begun.wait(20)
        assert eng.run["state"] == "done"
        assert not eng._running_on("airspy")  # the radio is free
        now = c.get(f"/api/survey/{first}").json()
        assert now["state"] == "done" and now["bands_due"] is True
        assert now["result"]["receivers"] and now["result"]["bands"] is None
        worker = eng._thread
        eng.start({**ALL, "name": "the next one"})
        go.set()
        worker.join(20)
        then = c.get(f"/api/survey/{first}").json()
        assert then["bands_due"] is False and then["result"]["bands"] == {"rows": []}
        eng.finish()
        _wait(eng)


def test_a_survey_deleted_meanwhile_stays_away(box, monkeypatch):  # noqa: F811
    _m, eng = box(demo=False, panel=_panel)
    run = _finished(eng, time.time() - 4000)
    run["result"], run["state"] = eng.analyse(run), "done"
    eng.folder.save(run)

    def deleted(*a):
        eng.folder.delete(run["id"])
        return {"rows": []}

    monkeypatch.setattr(surveybands, "result", deleted)
    eng.add_bands(run)
    assert eng.folder.all() == [] and not eng.adding


def test_after_a_restart_the_bands_are_worked_out_too(box):  # noqa: F811
    _m, eng = box(demo=False, panel=_panel)
    run = _finished(eng, time.time() - 4000)
    run["state"] = "listening"
    eng.folder.save(run)
    eng.recover()
    run = eng.folder.load(run["id"])
    assert run["state"] == "done" and run["result"]["bands"]["rows"]


def test_a_survey_from_before_the_turns_still_opens(box):  # noqa: F811
    _m, eng = box(demo=False, panel=_panel)
    run = _finished(eng, time.time() - 4000)
    del run["turns"], run["rota"], run["gps"]
    run["setup"]["receivers"][0].pop("sources")
    assert _analysed(eng, run)["bands"] is None


def test_nothing_of_380_to_400_mhz_but_a_count_and_a_level(box):  # noqa: F811
    m, eng = box(demo=False, panel=_panel)
    run = _finished(eng, time.time() - 4000)
    run["turns"][1]["what"].append(["tetrapol", 399e6])
    carriers = [{"frequency_hz": 399_000_000 + 10_000 * k, "level_db": 12.0} for k in range(5)]
    _scan(m, run["started"] + 500, "tetrapol", 399e6, {"carriers": carriers})
    out = surveybands.result(m, run, run["listened_until"], None, _panel)
    row = next(r for r in out["rows"] if r["band"] == "gov")
    assert row["sources"][0]["id"] == "tetrapol" and row["sources"][0]["who"] == 5
    told = re.sub(r"'last': [\d.]+", "", str(row["sources"]))  # a time may hold any digits
    assert "399" not in told and not math.isnan(row["sources"][0]["level"])


def test_the_command_line_tells_the_bands_too(box):  # noqa: F811
    m, eng = box(demo=False, panel=_panel)
    old = _finished(eng, time.time() - 9000, name="old whip")
    run = _finished(eng, time.time() - 4000, level=24.0)
    out = io.StringIO()
    res = eng.analyse(run)
    res["bands"] = surveybands.result(m, run, run["listened_until"], old, _panel)
    survey._print(res, out)
    text = out.getvalue()
    assert (
        "Aircraft, 1090 MHz on airspy: Discone (wideband), 8 m, listened 5 min, gain 15 dB" in text
    )
    assert "6 repeaters, 6 of them somewhere, typically 26 dB over the noise" in text
    assert "4 dB stronger than with “old whip”" in text
    assert "Listened, and heard none" not in text  # five minutes are too short to say so


def test_the_demo_shows_made_up_bands(box, monkeypatch):  # noqa: F811
    pytest.importorskip("numpy")
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    m, eng = box()
    m.reception = Reception(m, panel=_demo_panel())
    _run(eng)
    eng.start(ALL)
    _wait(eng)
    out = eng.run["result"]["bands"]
    assert out["demo"] and {r["device"] for r in out["rows"]} == {"airspy"}
    got = {s["id"] for r in out["rows"] for s in r["sources"]}
    assert {"aircraft", "aprs", "fm", "dmr"} <= got <= {*st.USUAL, "digi", "base"}


def _demo_panel():
    from sdrbox.invent import sdrdsp_json

    return sdrdsp_json
