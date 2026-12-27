"""Station check-up: what it says about a measurement, and that it gives a radio back."""

import argparse
import io
import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.checkup import Checkup, CheckupError, Results, advise, changes, read_row
from sdrbox.commands import Settings
from sdrbox.config import DeviceSpec
from sdrbox.inventory import DEMO_DEVICES, Device, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from test_radioplan import BASE as PLANNED
from test_radioplan import MORNING, T0, Clock, on, planner

from sdrbox import checkup, origin
from sdrbox import config as cfg

CSRF = {"X-SDRBox": "1"}
COMB_NO = {"reference": 10e6, "looked_at": [1.08e9, 1.1e9], "found": [], "ppm": None,
           "chance": 1.0, "verdict": "no"}  # fmt: skip
COMB_YES = {"reference": 10e6, "looked_at": [1.08e9, 1.09e9, 1.1e9, 1.07e9],
            "found": [1079.928e6, 1089.927e6, 1099.926e6], "ppm": -67.0, "chance": 1e-6,
            "verdict": "yes"}  # fmt: skip


def line(freq, channel_db=5.0, noise_pct=1.0, where="outside", **more):
    return {"freq": freq, "from": where, "channel_db": channel_db, "noise_pct": noise_pct, **more}


def measured(*carriers, **more):
    return {
        "event": "steady", "freq": 1090e6, "rate": 2.4e6, "gain": 30.0, "floor_dbfs_hz": -110.0,
        "top_dbfs": -30.0, "clip_pct": 0.0, "adc_limited": False, "carriers": list(carriers),
        "lines": len(carriers), "span": [1088.7e6, 1090.8e6], "comb": dict(COMB_NO), **more,
    }  # fmt: skip


def said(row, clock="internal"):
    return " | ".join(f"{f['level']}: {f['text']}" for f in advise(row, clock))


# -- what it means -------------------------------------------------------------------


def test_a_quiet_place():
    text = said(measured())
    assert "ok: Around 1090 MHz nothing steady disturbs it" in text
    assert "No sign of a 10 MHz reference" in text
    assert "first check here" in text and "warn" not in text


@pytest.mark.parametrize(
    ("share", "level", "words"),
    [
        (1.0, "ok", "1 weak carrier from outside, too weak to matter"),
        (30.0, "warn", "with 30 % of the power of the noise"),
        (250.0, "warn", "loses a tenth to a quarter of the weak messages"),
    ],
)
def test_the_share_of_the_noise_decides(share, level, words):
    first = advise(measured(line(1089.5e6, noise_pct=share)))[0]
    assert first["level"] == level or level == "ok"
    assert f"{level}: " in said(measured(line(1089.5e6, noise_pct=share)))
    assert words in said(measured(line(1089.5e6, noise_pct=share)))


def test_several_weak_ones_add_up():
    text = said(measured(*(line(1089e6 + k * 1e5, noise_pct=4) for k in range(3))))
    assert "3 carriers that never stop, with 12 %" in text


def test_a_carrier_on_the_channel_itself():
    row = measured(line(145.0012e6, channel_db=9.4), freq=145e6)
    assert "warn: One stands on your frequency, at 145.0012 MHz, 9 dB over" in said(row)
    # Under the noise of the channel, or next to it: no harm.
    for c in (line(145.0012e6, channel_db=-3), line(145.0125e6, channel_db=20)):
        assert "on your frequency" not in said(measured(c, freq=145e6))


def test_the_comb():
    strong = measured(line(1089.927e6, noise_pct=120, multiple=109), comb=COMB_YES)
    text = said(strong)
    assert "warn: Carriers sit on the multiples of 10 MHz: 3 of 4 looked at" in text
    assert "off by -67 ppm" in text and "on a supply of its own" in text
    weak = said(measured(line(1089.927e6, multiple=109), comb=COMB_YES))
    assert "info: Carriers sit on" in weak and "It is weak here" in weak
    assert "It may be that carriers sit" in said(measured(comb={**COMB_YES, "verdict": "likely"}))


def test_a_radio_on_the_same_reference_proves_nothing():
    row = measured(line(1090e6, noise_pct=120), comb={**COMB_YES, "ppm": 0.01})
    text = said(row, clock="external")
    assert "Take the reference's cable off the radio" in text and "shielded" not in text
    # Off by more than a locked radio can be: it is not the radio's own.
    assert "shielded" in said({**row, "comb": COMB_YES}, clock="external")


def test_clipping_a_deaf_gain_and_the_radios_own_lines():
    text = said(
        measured(line(1089.5e6, where="radio", noise_pct=500), clip_pct=2.0, adc_limited=True)
    )
    assert text.startswith("warn: Samples clip at gain 30")
    assert "noise is that of the radio itself" in text
    assert "1 line comes from the radio itself" in text
    assert "never stop" not in text and "nothing steady disturbs it" in text


def test_beside_the_check_before():
    old = {**measured(line(1089.5e6), line(1090.4e6)), "time": 1e9}
    new = measured(line(1089.501e6), line(1088.9e6), floor_dbfs_hz=-104.0)
    new["before"] = changes(new, old)
    assert new["before"] == {"time": 1e9, "noise_db": 6.0, "new": [1088.9e6], "gone": [1090.4e6]}
    text = said(new)
    assert "warn: 6 dB more noise than on 2001-09-0" in text and "switched on" in text
    assert "New since then: 1088.9 MHz." in text and "Gone since then: 1090.4 MHz." in text
    assert "first check" not in text
    less = measured(floor_dbfs_hz=-114.0)
    less["before"] = changes(less, old)
    assert "4 dB less noise" in said(less) and "plugs" in said(less)
    same = measured(floor_dbfs_hz=-110.4)
    same["before"] = changes(same, old)
    assert "The noise is as on" in said(same)


# -- the row of sdrdsp ----------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "",
        "usb_open error -3",
        json.dumps({"event": "steady"}),
        json.dumps(measured()).replace("-110.0", "NaN"),
        json.dumps(measured(line(1e9, noise_pct="much"))),
        json.dumps(measured()) + "\n" + json.dumps(measured()),
        "[" * 5000,
    ],
)
def test_a_damaged_row_is_no_result(text):
    with pytest.raises(CheckupError, match="the measurement failed"):
        read_row(text)


def test_results_are_kept_and_a_bad_file_does_no_harm(tmp_path):
    keep = Results(tmp_path / "in" / "checkups.json")
    for k in range(checkup.KEEP + 5):
        assert keep.add({**measured(), "time": float(k), "device": "rtl"}) == ""
        if k == 3:  # the rest is written at once, for speed
            rows = [{**measured(), "time": float(x), "device": "rtl"} for x in range(checkup.KEEP)]
            keep.path.write_text(json.dumps(rows))
    assert len(keep.all()) == checkup.KEEP and keep.all()[-1]["time"] == checkup.KEEP + 4
    row = {**measured(), "device": "rtl"}
    assert keep.before(row)["time"] == checkup.KEEP + 4
    assert keep.before({**row, "gain": 20.0}) is None  # another gain says nothing
    keep.path.write_text('[1, {"time": 3}, {"time": "x"}]')
    assert keep.all() == []
    keep.path.write_text("{")
    assert keep.all() == [] and keep.add({**row, "time": 1.0}) == ""
    blocked = Results(keep.path / "no" / "checkups.json")
    assert "could not be kept" in blocked.add({**row, "time": 1.0})


# -- on the box -------------------------------------------------------------------------


def make(tmp_path, monkeypatch=None, runner=None, *, busy=(), demo=False, bias=False, **more):
    def radio(driver, serial, **spec):
        return SimpleNamespace(
            spec=DeviceSpec(driver, {"driver": driver}, **spec),
            device=Device(driver, serial), problem=None,
        )  # fmt: skip

    resolved = {"rtl": radio("rtlsdr", "0001"), "airspy": radio("airspy", "abcd", bias_tee=bias)}
    jobs = {k: [SimpleNamespace(name="aircraft")] for k in busy}
    log = []

    def stop(name):
        log.append(("stop", name))
        jobs.clear()

    manager = SimpleNamespace(
        log=log, resolved=resolved, stop_station=stop,
        kept=lambda name: None,
        planned=lambda name: None,
        put_back=lambda name, by: log.append(("start", name)),
        settings=SimpleNamespace(demo=demo, data_dir=tmp_path),
        config=SimpleNamespace(
            stations_for=lambda name: [SimpleNamespace(name="aircraft", freq=1090e6, extra={}, settings={})], devices={}, stations={"aircraft": 1}
        ),
        device_key=lambda name: name, leases=LeaseManager(),
        supervisor=SimpleNamespace(active_on=lambda key: jobs.get(key, [])), **more,
    )  # fmt: skip
    calls = []

    def run(argv, timeout):
        calls.append(argv)
        log.append(("run", manager.leases.holder("rtl") or manager.leases.holder("airspy")))
        return 0, "driver chatter\n" + json.dumps(measured(line(1089.9e6)))

    ext = Checkup(manager, Results(tmp_path / "checkups.json"), tmp_path, runner=runner or run,
                  clock=lambda: 1000.0)  # fmt: skip
    app = FastAPI()
    ext.routes(app)
    return SimpleNamespace(m=manager, ext=ext, c=TestClient(app), log=log, calls=calls)


def run(box, **body):
    ids = {r["device"]: r["receiver_id"] for r in box.c.get("/api/checkup").json()["radios"]}
    body = {"device": "rtl", "freq": 1090e6, "receiver_id": ids[body.get("device", "rtl")], **body}
    r = box.c.post("/api/checkup/run", json=body, headers=CSRF)
    if r.status_code == 200:
        box.ext._thread.join(20)
    return r


def test_one_check(tmp_path):
    box = make(tmp_path)
    view = box.c.get("/api/checkup").json()
    rtl = next(r for r in view["radios"] if r["device"] == "rtl")
    assert rtl["frequencies"][0] == {"label": "aircraft, 1090 MHz", "freq": 1090e6}
    assert {f["label"] for f in rtl["frequencies"]} >= {"2 m, 145 MHz", "70 cm, 433.5 MHz"}
    assert not any(f["label"].startswith("Aircraft") for f in rtl["frequencies"])  # not twice
    assert view["results"] == [] and view["running"] is None and view["coverage"] == []
    assert run(box).status_code == 200
    (argv,) = box.calls
    assert argv[argv.index("steady") + 1] == "rtlsdr:serial=0001"
    assert (
        argv[argv.index("--freq") + 1] == "1090000000" and argv[argv.index("--comb") + 1] == "10M"
    )
    assert box.log == [("run", "station check-up")]  # with the radio held
    assert box.m.leases.holder("rtl") is None  # and given back
    view = box.c.get("/api/checkup").json()
    (row,) = view["results"]
    assert view["problem"] == "" and row["device"] == "rtl" and row["time"] == 1000.0
    assert any("first check" in f["text"] for f in row["findings"])
    run(box)
    (row,) = box.c.get("/api/checkup").json()["results"]  # the newest of each place
    assert row["before"]["noise_db"] == 0 and len(box.ext.results.all()) == 2


def test_a_busy_radio_is_only_taken_when_asked_and_goes_on(tmp_path):
    box = make(tmp_path, busy=["rtl"])
    r = run(box)
    assert r.status_code == 409 and "busy with aircraft" in r.json()["detail"] and box.log == []
    assert run(box, take_over=True).status_code == 200
    assert box.log == [("stop", "aircraft"), ("run", "station check-up"), ("start", "aircraft")]


def test_what_was_started_by_hand_only_is_not_paused(tmp_path):
    box = make(tmp_path, busy=["rtl"])
    box.m.config.stations = {}  # started by hand, not in the stations file
    r = run(box, take_over=True)
    assert r.status_code == 409 and "busy with aircraft: stop it first" in r.json()["detail"]
    assert box.log == []


# With the real manager and its schedule: who has the radio during and after a check.


@pytest.fixture
def real(tmp_path):
    """A box with the station "watch" on its radio, and a check that listens until `go`."""
    m = Manager(
        cfg.parse(PLANNED), SimulatedBackend(DEMO_DEVICES), Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )  # fmt: skip
    m.autostart()
    clock = Clock(T0)
    listens, go = threading.Event(), threading.Event()

    def slow(argv, timeout):
        listens.set()
        go.wait(10)
        return 0, json.dumps(measured())

    ext = Checkup(m, Results(tmp_path / "checkups.json"), tmp_path, runner=slow)
    ext.attach(m)

    def begin():
        ext.begin({"device": "rtl", "freq": 1090e6, "take_over": True})
        assert listens.wait(10) and on(m) is None

    def end():
        go.set()
        ext._thread.join(15)
        assert not ext._thread.is_alive()

    yield SimpleNamespace(m=m, ext=ext, clock=clock, begin=begin, end=end)
    go.set()
    m.shutdown()


def test_the_station_is_back_after_a_check(real):
    planner(real.m, real.clock)
    real.begin()
    real.end()
    assert on(real.m) == "watch" and real.ext.problem == ""
    assert real.m.started_by["watch"].kind == "boot"  # it only came back
    assert len(real.ext.results.all()) == 1


def test_a_run_that_begins_during_a_check_gets_the_radio_and_gives_it_back(real):
    p = planner(real.m, real.clock, MORNING)  # pagers from 07:00 to 07:30
    real.begin()
    p.scheduler.tick(real.clock.advance(minutes=60))
    assert on(real.m) == "pagers"
    real.end()
    assert on(real.m) == "pagers" and "station pagers started" in real.ext.problem
    assert real.ext.results.all() == []
    with pytest.raises(CheckupError, match="it runs the schedule morning until 07:30"):
        real.ext.begin({"device": "rtl", "freq": 1090e6, "take_over": True})
    p.scheduler.tick(real.clock.advance(minutes=30))
    assert on(real.m) == "watch"


@pytest.mark.parametrize("what", ["start", "free"])
def test_what_a_person_does_meanwhile_stays(real, what):
    planner(real.m, real.clock)
    real.begin()
    with origin.by("person"):
        real.m.start_station("aprs") if what == "start" else real.m.free_device("rtl")
    real.end()
    assert on(real.m) == ("aprs" if what == "start" else None)
    assert real.ext.results.all() == []


def test_a_station_goes_on_when_the_measurement_failed(tmp_path):
    box = make(tmp_path, busy=["rtl"], runner=lambda argv, t: (2, "error: samples were lost"))
    run(box, take_over=True)
    view = box.c.get("/api/checkup").json()
    assert "samples were lost" in view["problem"] and view["results"] == []
    assert box.log[-1] == ("start", "aircraft") and view["running"] is None
    assert box.m.leases.holder("rtl") is None


def test_antenna_power_needs_a_yes_for_this_very_radio(tmp_path):
    box = make(tmp_path, bias=True)
    r = run(box, device="airspy")
    assert r.status_code == 422 and "DC power" in r.json()["detail"]
    r = run(box, device="airspy", confirm_dc=True, receiver_id="old")
    assert r.status_code == 409 and "changed" in r.json()["detail"]
    assert run(box, device="airspy", confirm_dc=True).status_code == 200
    assert "biastee=true" in box.calls[-1]
    # A radio without it is told to switch it off: a program before may have left it on.
    off = make(tmp_path)
    run(off, device="airspy")
    assert "biastee=false" in off.calls[-1]


def test_what_is_refused(tmp_path):
    box = make(tmp_path)
    assert run(box, freq="x").status_code == 422 and run(box, freq=10e9).status_code == 422
    assert run(box, freq=5e9).status_code == 409  # not with this radio
    assert box.c.post("/api/checkup/run", json=[1], headers=CSRF).status_code == 422
    r = box.c.post("/api/checkup/run", json={"device": "no", "freq": 145e6}, headers=CSRF)
    assert r.status_code == 404
    box.m.tx_guard = SimpleNamespace(session=object())
    assert "transmission" in run(box).json()["detail"]
    box.m.tx_guard.session = None
    box.m.silent = {"rtl": 5.0}
    assert "does not answer on USB" in run(box).json()["detail"]
    row = box.c.get("/api/checkup").json()["radios"][0]
    assert not row["ok"] and row["why"] == "does not answer on USB"
    assert box.calls == []


def test_one_at_a_time_and_cancel(tmp_path):
    go = threading.Event()

    def slow(argv, timeout):
        go.wait(10)
        return 0, json.dumps(measured())

    box = make(tmp_path, runner=slow, busy=["rtl"])
    ids = {r["device"]: r["receiver_id"] for r in box.ext.radios()}
    body = {"device": "rtl", "freq": 1090e6, "receiver_id": ids["rtl"], "take_over": True}
    view = box.c.post("/api/checkup/run", json=body, headers=CSRF).json()
    assert view["running"]["paused"] == ["aircraft"]
    r = box.c.post("/api/checkup/run", json={**body, "device": "airspy",
                                             "receiver_id": ids["airspy"]}, headers=CSRF)  # fmt: skip
    assert r.status_code == 409 and "running already" in r.json()["detail"]
    box.c.post("/api/checkup/cancel", headers=CSRF)
    go.set()
    box.ext._thread.join(10)
    view = box.c.get("/api/checkup").json()
    assert view["problem"] == "cancelled" and view["results"] == []
    assert box.log[-1] == ("start", "aircraft")


def test_cancel_ends_the_program(tmp_path):
    box = make(tmp_path)
    got = []
    argv = [sys.executable, "-c", "import time; time.sleep(60)"]
    t = threading.Thread(target=lambda: got.append(box.ext._run(argv, 60)))
    start = time.monotonic()
    t.start()
    while box.ext._child is None and time.monotonic() - start < 10:
        time.sleep(0.01)
    box.ext.cancel()
    t.join(15)
    assert got and got[0][0] != 0 and time.monotonic() - start < 15
    with pytest.raises(CheckupError, match="cancelled"):
        box.ext._run(argv, 60)


def test_the_demo_measures_a_made_up_radio(tmp_path, monkeypatch):
    # sdrdsp runs with the interpreter of the tests, which has numpy.
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    box = make(tmp_path, demo=True)
    box.ext.runner = box.ext._run
    assert run(box).status_code == 200
    box.ext._thread.join(60)
    view = box.c.get("/api/checkup").json()
    assert view["problem"] == "" and view["results"][0]["simulated"]
    assert view["results"][0]["comb"]["verdict"] == "yes"
    # Made-up results are never shown on a real box, nor set beside real ones.
    box.m.settings.demo = False
    assert box.c.get("/api/checkup").json()["results"] == []


# -- directions ------------------------------------------------------------------------


def test_directions_come_from_the_survey_and_the_online_comparison(tmp_path):
    gaps = [{"from_deg": 90, "to_deg": 150}]
    run_ = {"result": {"finished": 5.0, "receivers": [
        {"device": "rtl", "gaps": gaps, "advice": ["a", "b", "c"]}, {"device": "airspy", "gaps": []},
    ]}}  # fmt: skip
    manager = SimpleNamespace(antenna_survey=SimpleNamespace(latest_coverage=lambda: run_))
    first, second = checkup.coverage(manager, tmp_path)
    assert first["text"] == "Little or nothing heard from 090 to 150 degrees."
    assert first["gaps"] == 1 and first["advice"] == ["a", "b"] and first["time"] == 5.0
    assert second["text"] == "No direction without reception." and second["gaps"] == 0
    sectors = [{"from": k, "to": k + 30, "share": 0.1 if k == 180 else 0.8} for k in (0, 30, 180)]
    (tmp_path / "adsb-online.json").write_text(
        json.dumps([{"to": 9.0, "total": {"share": 0.41}, "sectors": sectors, "distances": []}])
    )
    (online,) = checkup.coverage(SimpleNamespace(), tmp_path)
    assert online["text"] == "It heard 41 % of the aircraft that an online service knew."
    assert online["gaps"] == 1 and "Little is heard from 180 to 210" in online["advice"][0]
    (tmp_path / "adsb-online.json").write_text("[]")
    assert checkup.coverage(SimpleNamespace(), tmp_path) == []


# -- on the command line -----------------------------------------------------------------

STATIONS = """
devices:
  v3: {match: {driver: rtlsdr, serial: "00000001"}}
stations: {}
"""


def cli(tmp_path, *argv, runner=None, simulate="demo"):
    p = argparse.ArgumentParser()
    checkup.add_commands(p.add_subparsers(dest="cmd"))
    args = p.parse_args(["checkup", *argv, "--data-dir", str(tmp_path)])
    args.config, args.simulate = str(tmp_path / "stations.yaml"), simulate
    (tmp_path / "stations.yaml").write_text(STATIONS)
    out = io.StringIO()
    code = checkup.cmd_checkup(args, out, runner)
    return code, out.getvalue()


def test_the_command(tmp_path):
    calls = []

    def runner(argv, timeout):
        calls.append(argv)
        return 0, json.dumps(measured(line(1089.927e6, multiple=109), comb=COMB_YES))

    assert cli(tmp_path, "--last") == (1, "no check so far\n")
    code, text = cli(tmp_path, "v3", "--freq", "145", "--gain", "20", runner=runner)
    assert code == 0 and "109 x 10 MHz" in text and "v3 around 1090 MHz" in text
    assert calls[0][calls[0].index("--freq") + 1] == "145000000"  # plain numbers are MHz
    assert calls[0][calls[0].index("--gain") + 1] == "20"
    code, text = cli(tmp_path, "v3", "--last", "--json")
    assert code == 0 and json.loads(text)[0]["device"] == "v3"
    assert cli(tmp_path, "nope")[0] == 2 and cli(tmp_path, "v3", "--freq", "x")[0] == 2
    code, text = cli(tmp_path, "v3", runner=lambda a, t: (1, "usb_claim_interface error -6"))
    assert code == 1 and "error -6" in text and "Stop it first" in text
