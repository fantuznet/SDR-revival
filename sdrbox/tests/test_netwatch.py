"""Several radios on one network: the watch, its plan while it learns, the combined view."""

import dataclasses
import io
import json
import time
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.commands import Settings, build
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.scheduler import Run, Scheduler, SchedulerExtension
from sdrbox.store import Store
from sdrbox.supervisor import Supervisor
from sdrbox.txguard import GuardConfig, TxGuard, station_ranges

from sdrbox import cli, gain, monitors, netdemo, nethistory, netplan, netwatch, tetra
from sdrbox import config as cfg

MAIN, FAR, NEXT, LOST = 420_112_500, 426_737_500, 424_012_500, 429_987_500
RADIOS = ["nesdr", "rtl-3", "hackrf"]


@pytest.fixture
def box(example_config_path, tmp_path):
    conf = cfg.load(example_config_path)
    m = Manager(
        conf,
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True, data_dir=tmp_path / "data"),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    m.message_store = Store(tmp_path / "messages.db")
    ext = netwatch.make_extension(None, conf, m)
    app = FastAPI()
    ext.routes(app)
    tetra.make_extension(None, conf, m).routes(app)
    now = [time.time()]
    ext.watch.clock = lambda: now[0]
    with TestClient(app) as c:
        c.manager, c.ext, c.now = m, ext, now
        yield c
        m.shutdown()


def listen(box, rounds=1):
    """Store what the running radios would report in the next rounds."""
    for name, st in box.manager.quick.items():
        slices = netplan.station_slices(st.extra)
        lines = netdemo.lines(st.device, {**st.extra, "rate": st.rate}, clock=lambda: box.now[0])
        blocks = rounds * 4 * len(slices)
        while blocks:
            line = next(lines)
            if line:
                box.manager.message_store.add(name, line, box.now[0])
            else:
                blocks -= 1
    box.now[0] += 1


def listen_together(box, seconds):
    """The same block by block, all radios at the same time."""
    jobs = []
    for name, st in box.manager.quick.items():
        given = {**st.extra, "rate": st.rate}
        jobs.append((name, netdemo.lines(st.device, given, clock=lambda: box.now[0])))
    for _ in range(int(seconds / netdemo.BLOCK_S)):
        box.now[0] += netdemo.BLOCK_S
        for name, lines in jobs:
            while line := next(lines):
                box.manager.message_store.add(name, line, line["t"])


def later(box, seconds=netwatch.REPLAN_S + 1):
    box.now[0] += seconds
    box.ext.watch.tick()


def slices(box, device):
    return box.manager.quick[f"netwatch@{device}"].extra.get("slices", [])


def test_radios_divide_the_networks_as_they_learn(box):
    r = box.post("/api/netwatch/start", json={"radios": RADIOS})
    assert r.status_code == 200, r.text
    assert r.json() == {"started": RADIOS, "problems": {}}
    # Nothing is known yet, so all of them search, each its own part.
    assert not any(slices(box, d) for d in RADIOS)
    search = [s for d in RADIOS for s in box.manager.quick[f"netwatch@{d}"].extra["search"]]
    assert len(search) == len(set(search)) >= 5
    listen(box, rounds=1)
    later(box)
    watch = box.get("/api/netwatch").json()["watch"]
    roles = {r["device"]: [x["role"] for x in r["looks"]] for r in watch["radios"]}
    assert sorted(roles["nesdr"] + roles["rtl-3"]) == ["stay", "stay"]
    assert "stay" not in roles["hackrf"]  # the wide radio is the one that roams
    stays = [x for r in watch["radios"] for x in r["looks"] if x["role"] == "stay"]
    for hz in (MAIN, 439_100_000):  # the two that hand out channels, one of each system
        assert any(x["low_hz"] <= hz <= x["high_hz"] for x in stays), hz
    follows = [x for r in watch["radios"] for x in r["looks"] if x["role"] == "follow"]
    for hz in (FAR, LOST):  # handed out by the control channel, and a cell it names
        assert any(x["low_hz"] <= hz <= x["high_hz"] for x in follows), hz
    # The next look finds nothing new: the jobs keep running.
    listen(box)
    before = {n: s for n, s in box.manager.quick.items()}
    later(box)
    assert all(box.manager.quick[n] is s for n, s in before.items())
    assert box.ext.status() == {"watching": RADIOS}
    assert sorted(box.post("/api/netwatch/stop").json()["stopped"]) == sorted(RADIOS)
    assert box.get("/api/netwatch").json()["watch"] is None and box.ext.status() is None


def test_a_new_watch_shows_nothing_of_the_one_before(box):
    """The last look of an earlier watch is stored under the same station."""
    ask = {"radios": ["nesdr"]}
    latest = lambda: box.get("/api/netwatch").json()["watch"]["radios"][0]["latest"]  # noqa: E731
    box.post("/api/netwatch/start", json=ask)
    assert latest() is None
    listen(box)
    before = latest()
    assert before["time"] < box.now[0]
    box.post("/api/netwatch/stop")
    box.post("/api/netwatch/start", json=ask)
    assert latest() is None
    listen(box)
    assert latest()["time"] > before["time"]


def test_a_new_plan_reaches_the_running_radios(box):
    """The jobs whose part changed start again with it, the others keep running."""
    m = box.manager
    jobs = lambda: {d: m.supervisor.get(f"netwatch@{d}") for d in RADIOS}  # noqa: E731
    box.post("/api/netwatch/start", json={"radios": RADIOS})
    first, was = jobs(), {d: m.quick[f"netwatch@{d}"] for d in RADIOS}
    listen(box)
    later(box)
    second = jobs()
    changed = {d for d in RADIOS if m.quick[f"netwatch@{d}"] != was[d]}
    assert changed and changed == {d for d in RADIOS if second[d] is not first[d]}
    assert all(first[d].state == "stopped" for d in changed)
    assert all(j.state in netwatch.LIVE for j in second.values())
    listen(box)
    later(box)  # nothing new
    assert all(j is second[d] for d, j in jobs().items())


def test_one_view_joins_what_the_radios_heard(box):
    box.post("/api/netwatch/start", json={"radios": RADIOS})
    listen(box, rounds=3)
    later(box)
    listen(box)
    got = box.get("/api/netwatch").json()
    nets = {n["id"]: n for n in got["networks"]}
    assert set(nets) == {"901-9999", "901-8888", "31 (small)"}
    one = nets["901-9999"]
    assert [s["id"] for s in one["sites"]] == [MAIN, NEXT, LOST]
    assert [s["heard"] for s in one["sites"]] == [True, True, False]
    ch = {c["frequency_hz"]: c for c in one["channels"]}
    assert ch[MAIN]["role"] == "control" and ch[FAR]["role"] == "traffic"
    assert ch[FAR]["site"] == MAIN and ch[FAR]["handed_out"] > 0
    assert ch[MAIN]["state"] == "heard" and ch[MAIN]["radios"][0]["level_db"] > 10
    # Announced, a radio has been there, and it is not on the air here.
    assert ch[LOST]["state"] == "covered" and ch[LOST]["looked"]["device"] in RADIOS
    assert nets["901-8888"]["security"] == ["class 3 (changing keys)"]
    dmr = nets["31 (small)"]
    numbers = {c.get("number"): c for c in dmr["channels"]}
    assert numbers[206]["state"] == "heard" and numbers[206]["frequency_hz"] == 438_212_500
    assert numbers[91]["state"] == numbers[45]["state"] == "no frequency"
    # Site 6 was found by its own broadcast, so its number has a frequency now.
    assert numbers[44]["state"] == "heard" and numbers[44]["frequency_hz"] == 438_900_000
    assert numbers[44]["number_by"] == ["neighbour"] and numbers[206]["number_by"] == ["plan"]
    sites = {s["id"]: s for s in dmr["sites"]}
    assert sites[5]["names"] == [6, 7] and sites[6]["named_by"] == [5]
    assert [sites[n]["frequency_hz"] for n in (5, 6, 7)] == [439_100_000, 438_900_000, None]
    assert (sites[7]["number"], sites[7]["state"]) == (45, "no frequency")
    assert {12, 44, 45, 91, 206} <= numbers.keys()  # and 207, if a call began just then
    assert dmr["numbers"]["named"] in (5, 6) and dmr["numbers"]["disputed"] == []
    assert [c["frequency_hz"] for c in got["others"]] == [438_700_000]
    assert "ssi" not in json.dumps(got["networks"])
    assert {b["id"] for b in got["bands"] if b["on"]} == {"tetra-420", "dmr-70cm"}
    assert {x["device"] for x in got["looks"]} == set(RADIOS)


def test_the_chosen_bands_decide_where_the_radios_go(box):
    """After a TETRA watch, a DMR one is about DMR: what was heard before is in another band."""
    box.post("/api/netwatch/start", json={"radios": RADIOS})
    listen(box, rounds=3)
    box.post("/api/netwatch/stop")

    def planned(*bands, **more):
        r = box.post("/api/netwatch/plan", json={"radios": RADIOS, "bands": bands, **more})
        assert r.status_code == 200, r.text
        return [x for radio in r.json()["radios"] for x in radio["looks"]]

    def visited(looks, hz):
        return any(x["low_hz"] <= hz <= x["high_hz"] for x in looks if x["role"] != "search")

    dmr = planned("dmr-70cm")
    assert {s for x in dmr for s in x["systems"]} == {"dmr"}
    assert visited(dmr, 439_100_000)
    # A traffic channel is worth a visit wherever a control channel in the band sends radios.
    small = planned("tetra:419.5M-420.5M", follow=False)
    assert visited(small, MAIN) and visited(small, FAR)
    assert not visited(small, NEXT) and not visited(small, LOST)
    # Followed, the network leads the radios to its neighbour cells outside the band.
    led = planned("tetra:419.5M-420.5M")
    assert all(visited(led, hz) for hz in (MAIN, FAR, NEXT, LOST))
    assert {s for x in led for s in x["systems"]} == {"tetra"}


def _line(system, hz, **result):
    head = {"event": "invent", "name": system, "freq": hz, "rate": 2.4e6}
    return {**head, "result": {"carriers": [], "channels": [], **result}}


def test_a_channel_nobody_listens_to_is_a_gap_and_two_radios_on_one_are_compared(box):
    store, now = box.manager.message_store, box.now[0]
    main = {**netdemo.CARRIERS[0], "level_db": 12.0}
    store.add("invent-tetra@nesdr", _line("tetra", 420.4e6, carriers=[main]), now - 50)
    louder = {**main, "level_db": 25.5, "frequency_hz": MAIN + 300}
    store.add("netwatch@hackrf", _line("tetra", 420.4e6, carriers=[louder]), now - 60)
    (net,) = box.get("/api/netwatch").json()["networks"]
    ch = {c["frequency_hz"]: c for c in net["channels"]}
    assert [(r["device"], r["level_db"]) for r in ch[MAIN]["radios"]] == [
        ("hackrf", 25.5),
        ("nesdr", 12.0),
    ]
    assert ch[FAR]["state"] == "not covered" and net["gaps"] == 3
    assert ch[420_512_500]["state"] == "covered" and ch[420_512_500]["looks"] == 2


def test_a_cell_stays_a_cell_when_the_last_look_missed_its_message(box):
    store, now = box.manager.message_store, box.now[0]
    main = {**netdemo.CARRIERS[0], "level_db": 12.0, "granted": [], "neighbours": []}
    mute = {**main, "location_area": None, "main_carrier": False, "cell_hz": None}
    store.add("a", _line("tetra", 420.4e6, carriers=[main]), now - 60)
    store.add("a", _line("tetra", 420.4e6, carriers=[mute]), now - 5)
    (net,) = box.get("/api/netwatch").json()["networks"]
    assert [(c["frequency_hz"], c["role"]) for c in net["channels"]] == [(MAIN, "control")]
    assert [(s["id"], s["heard"]) for s in net["sites"]] == [(MAIN, True)]


def test_a_neighbour_out_of_reach_is_given_up_but_stays_in_the_view(box):
    store, now = box.manager.message_store, box.now[0]
    main = {**netdemo.CARRIERS[0], "level_db": 12.0, "granted": []}
    store.add("a", _line("tetra", 420.4e6, carriers=[main]), now - 500)
    view, looks, _ = box.ext.watch.heard()
    assert {t.hz for t in netwatch.networks.targets(view, looks)} == {MAIN, NEXT, LOST}
    for k in range(netwatch.networks.VAIN_LOOKS):
        store.add("a", _line("tetra", 429.9e6), now + k)
    box.now[0] = now + 60
    view, looks, _ = box.ext.watch.heard()
    assert {t.hz for t in netwatch.networks.targets(view, looks)} == {MAIN, NEXT}
    assert LOST in {c["frequency_hz"] for c in view["networks"][0]["channels"]}


def test_a_radio_that_cannot_hear_a_control_channel_hands_it_over(box):
    """Another antenna, another view: nesdr is told to stay and hears nothing."""
    store = box.manager.message_store
    main = {**netdemo.CARRIERS[0], "level_db": 20.0, "granted": [], "neighbours": []}
    ask = {"radios": ["nesdr", "hackrf"], "bands": ["tetra-420"]}
    store.add("netwatch@hackrf", _line("tetra", 420.4e6, carriers=[main]), box.now[0] - 5)
    box.post("/api/netwatch/start", json=ask)
    (hz,) = [s.hz for s in netplan.parse_slices("", slices(box, "nesdr"))]
    assert abs(hz - MAIN) < 100e3 and not slices(box, "hackrf")
    for k in range(netwatch.networks.DEAF_LOOKS):
        store.add("netwatch@nesdr", _line("tetra", hz), box.now[0] + k)
    later(box)
    assert box.ext.watch.watch.plan.looks["hackrf"][0].role == "stay"
    assert not slices(box, "nesdr")


def test_a_radio_taken_away_is_not_taken_back(box):
    m = box.manager
    box.post("/api/netwatch/start", json={"radios": RADIOS})
    m.start_station("watch-2m")  # somebody wants the nesdr
    later(box, 1)
    watch = box.get("/api/netwatch").json()["watch"]
    assert watch["left"] == [{"device": "nesdr", "why": "runs watch-2m now"}]
    assert [r["device"] for r in watch["radios"]] == ["rtl-3", "hackrf"]
    # The two that are left search all of it.
    spans = [x for r in watch["radios"] for x in r["looks"]]
    for hz in (420.1e6, 425e6, 430.9e6, 438.3e6):
        assert any(x["low_hz"] <= hz <= x["high_hz"] for x in spans), hz
    m.stop_station("watch-2m")  # free again: the watch says so, and how to use it
    later(box, 1)
    (left,) = box.get("/api/netwatch").json()["watch"]["left"]
    assert "free again" in left["why"] and "now" not in left["why"]
    assert m.supervisor.get("netwatch@nesdr").state == "stopped"
    m.start_station("watch-2m")
    m.stop_station("netwatch@rtl-3")
    later(box, 1)
    m.free_device("hackrf")
    later(box, 1)
    later(box)
    assert box.ext.watch.watch is None
    assert m.supervisor.get("watch-2m").state in ("starting", "running")
    assert m.supervisor.get("netwatch@rtl-3").state == "stopped" and "hackrf" in m.freed


@pytest.mark.parametrize("radios", [["nesdr", "hackrf"], ["nesdr"]])
def test_a_radio_comes_back_from_a_scheduled_run(box, radios):
    """A satellite pass takes a radio for minutes, then its job is started again."""
    m = box.manager
    box.post("/api/netwatch/start", json={"radios": radios, "bands": ["tetra-420"]})
    asked = box.ext.watch.watch.started
    m.start_station("watch-2m")  # as the scheduler does
    later(box, 1)
    watch = box.get("/api/netwatch").json()["watch"]
    if len(radios) > 1:
        assert watch["left"] == [{"device": "nesdr", "why": "runs watch-2m now"}]
    else:
        assert watch is None
    m.finish_timed("watch-2m", "nesdr", "netwatch@nesdr")
    later(box, 1)
    watch = box.get("/api/netwatch").json()["watch"]
    assert watch["left"] == [] and {r["device"] for r in watch["radios"]} == set(radios)
    assert watch["started"] == asked and watch["bands"] == ["tetra-420"]
    assert m.supervisor.get("netwatch@nesdr").state in netwatch.LIVE
    assert sorted(box.post("/api/netwatch/stop").json()["stopped"]) == sorted(radios)


@pytest.mark.parametrize("radios", [["nesdr", "hackrf"], ["nesdr"]])
def test_a_watch_waits_for_the_radio_of_a_run_in_progress(box, radios):
    """A pass that is being recorded is not cut short: its radio joins afterwards."""
    m = box.manager
    # Reproduce the weekday handoff at 18:08. Only the pass below should
    # reserve the NESDR, even when the example airband schedule overlaps.
    now = datetime(2026, 12, 31, 17, 58).astimezone()
    config = dataclasses.replace(m.config, sections={**m.config.sections, "schedules": {}})
    sch = Scheduler(config, m, clock=lambda: now)
    SchedulerExtension(sch).attach(m)
    run = Run("pass", "watch-2m", "nesdr", now, now + timedelta(minutes=10))
    sch._begin(run, now)
    r = box.post("/api/netwatch/start", json={"radios": radios, "bands": ["tetra-420"]})
    assert r.status_code == 200 and r.json()["started"] == [n for n in radios if n != "nesdr"]
    until = f"{run.end.astimezone():%H:%M}"
    assert r.json()["problems"]["nesdr"].endswith(f"starts at {until}, when the schedule pass ends")
    (device,) = [d for d in m.snapshot()["devices"] if d["name"] == "nesdr"]
    assert device["active"] == "watch-2m"
    later(box, 1)
    sch._finish(run, now + timedelta(minutes=10))
    later(box, 1)
    watch = box.get("/api/netwatch").json()["watch"]
    assert watch["left"] == [] and {r["device"] for r in watch["radios"]} == set(radios)
    assert m.supervisor.get("netwatch@nesdr").state in netwatch.LIVE


def test_stop_also_ends_a_job_that_just_came_back(box):
    m = box.manager
    box.post("/api/netwatch/start", json={"radios": ["nesdr"]})
    m.start_station("watch-2m")
    later(box, 1)
    m.finish_timed("watch-2m", "nesdr", "netwatch@nesdr")
    assert box.post("/api/netwatch/stop").json()["stopped"] == ["nesdr"]
    assert m.supervisor.get("netwatch@nesdr").state == "stopped"
    later(box, 1)
    assert box.ext.watch.watch is None


def test_a_watch_stopped_during_a_scheduled_run_stays_stopped(box):
    m = box.manager
    box.post("/api/netwatch/start", json={"radios": ["nesdr", "hackrf"]})
    m.start_station("watch-2m")
    later(box, 1)
    assert box.post("/api/netwatch/stop").json()["stopped"] == ["hackrf"]
    said = m.finish_timed("watch-2m", "nesdr", "netwatch@nesdr")
    assert "netwatch@nesdr was stopped meanwhile" in said
    assert m.supervisor.get("netwatch@nesdr").state == "stopped"
    later(box, 1)
    assert box.ext.watch.watch is None


def test_a_job_that_failed_leaves_the_plan_and_comes_back(box):
    box.post("/api/netwatch/start", json={"radios": RADIOS})
    job = box.manager.supervisor.get("netwatch@nesdr")
    # Its own thread writes "running" once it has started, over what stands there.
    assert wait_for(lambda: job.state == "running", timeout=20)
    job.state = "failed"
    later(box, 1)
    watch = box.get("/api/netwatch").json()["watch"]
    assert "its job ended" in watch["left"][0]["why"] and len(watch["radios"]) == 2
    job.state = "running"
    later(box, 1)
    watch = box.get("/api/netwatch").json()["watch"]
    assert watch["left"] == [] and len(watch["radios"]) == 3


def test_nothing_changes_during_a_transmission(box):
    m = box.manager
    guard = TxGuard(m, GuardConfig(guard=20_000_000))
    m.tx_guard = guard
    box.post("/api/netwatch/start", json={"radios": RADIOS})
    listen(box)
    guard.begin(430_000_000)  # 20 MHz around it: all of them pause
    assert {m.supervisor.get(f"netwatch@{d}").state for d in RADIOS} == {"stopped"}
    later(box)
    r = box.post("/api/netwatch/start", json={"radios": RADIOS})
    assert r.status_code == 409 and "transmission" in r.json()["detail"]
    guard.end()
    assert box.ext.watch.watch.left == {}
    later(box)
    assert box.ext.watch.watch.left == {} and set(box.ext.watch.watch.plan.looks) == set(RADIOS)
    assert all(m.supervisor.get(f"netwatch@{d}").state in netwatch.LIVE for d in RADIOS)


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ({}, "pick at least one radio"),
        ({"radios": "nesdr"}, "list of device names"),
        ({"radios": ["nope"]}, "unknown device"),
        ({"radios": ["nesdr"], "bands": ["fm"]}, "unknown band"),
        ({"radios": ["nesdr"], "dwell": 1}, "2.5 to 3600"),
    ],
)
def test_what_cannot_run_is_refused(box, body, why):
    for path in ("plan", "start"):
        r = box.post(f"/api/netwatch/{path}", json=body)
        assert r.status_code == 422 and why in r.json()["detail"], r.text
    assert box.ext.watch.watch is None


def test_a_plan_starts_nothing(box):
    got = box.post("/api/netwatch/plan", json={"radios": ["nesdr"], "bands": ["dmr-446"]}).json()
    (radio,) = got["radios"]
    assert radio["fields"]["search"] == ["dmr:446.1M"] and radio["round_s"] == 10
    assert not box.manager.quick


def test_a_plan_says_what_stays_unsearched(box, monkeypatch):
    monkeypatch.setattr(netplan, "MAX_SLICES", 2)
    ask = {"radios": ["nesdr"], "bands": ["dmr:430M-440M"]}
    got = box.post("/api/netwatch/plan", json=ask).json()
    (later,) = got["later"]
    assert 430e6 < later["low_hz"] < later["high_hz"] == 440e6 and got["unreached"] == []
    box.post("/api/netwatch/start", json=ask)
    assert box.get("/api/netwatch").json()["watch"]["later"] == got["later"]


def test_changing_the_radios_stops_the_ones_left_out(box):
    m = box.manager
    box.post("/api/netwatch/start", json={"radios": RADIOS})
    box.post("/api/netwatch/start", json={"radios": ["hackrf"], "bands": ["tetra-460"]})
    assert m.supervisor.get("netwatch@nesdr").state == "stopped"
    assert m.quick["netwatch@hackrf"].extra["search"]
    assert box.get("/api/netwatch").json()["watch"]["bands"] == ["tetra-460"]


def test_the_panels_of_one_system_show_the_shared_job(box):
    box.post("/api/netwatch/start", json={"radios": ["hackrf"]})
    (row,) = box.get("/api/tetra").json()["running"]
    assert row["station"] == "netwatch@hackrf" and row["watch"]
    assert monitors.running(box.manager, "dmr", 0)[0]["watch"]


def test_start_with_the_box_waits_for_a_radio(box):
    m, watch = box.manager, box.ext.watch
    conf = {"radios": ["nesdr", "rtl-3", "hackrf"], "bands": ["tetra-420"], "autostart": True}
    m.config = dataclasses.replace(m.config, sections={**m.config.sections, "netwatch": conf})
    watch.waiting = set(conf["radios"])
    m.start_station("aprs")  # rtl-3 has a job of its own
    nesdr = m.resolved["nesdr"]
    m.resolved["nesdr"] = dataclasses.replace(nesdr, device=None)
    watch.tick()
    assert set(watch.watch.plan.looks) == {"hackrf"} and watch.waiting == {"nesdr", "rtl-3"}
    m.resolved["nesdr"] = nesdr
    watch.tick()
    assert set(watch.watch.plan.looks) == {"hackrf", "nesdr"} and watch.waiting == {"rtl-3"}
    assert m.supervisor.get("aprs").state in ("starting", "running")


def test_the_job_on_a_real_radio(box):
    m = box.manager
    raw = {
        "device": "hackrf", "run": "sdrdsp", "command": "netwatch", "gain": 30,
        "slices": ["tetra:420M", "dmr:438.8M"], "search": ["tetra+dmr:460M"], "dwell": 5,
    }  # fmt: skip
    base = {"devices": {"hackrf": {"match": {"driver": "hackrf"}}}}
    conf = cfg.parse({**base, "stations": {"nets": raw}})
    st = conf.stations["nets"]
    real = dataclasses.replace(m.settings, demo=False)
    argv = " ".join(build(st, m.resolved["hackrf"].device, conf.devices["hackrf"], real))
    assert "sdrdsp netwatch hackrf" in argv and "--leased" in argv
    assert "--slice tetra:420M --slice dmr:438.8M --search tetra+dmr:460M --dwell 5" in argv
    assert "--gain 30" in argv and "--rate" not in argv
    box.post("/api/netwatch/start", json={"radios": ["hackrf", "airspy"]})
    # An R2 and a Mini differ, and a HackRF has to run faster than its slices (#444).
    assert m.quick["netwatch@hackrf"].rate is None and m.quick["netwatch@airspy"].rate is None
    assert station_ranges(st, conf)[1] == (436_300_000, 441_300_000)
    assert gain.station_freq(st) == 420e6
    for bad in ({"freq": "420M"}, {"source": "file:a.sigmf-meta"}, {"slices": ["fm:98M"]}):
        with pytest.raises(cfg.ConfigError):
            cfg.parse({**base, "stations": {"nets": {**raw, **bad}}})
    with pytest.raises(cfg.ConfigError, match="netwatch"):
        cfg.parse({**base, "netwatch": {"radios": ["x"]}})


def test_the_demo_job_reports_like_the_real_one(box):
    seen = []
    box.manager.subscribe("message", lambda station, received, data: seen.append((station, data)))
    box.post("/api/netwatch/start", json={"radios": ["hackrf"]})
    assert wait_for(lambda: seen, timeout=20)
    station, line = seen[0]
    assert station == "netwatch@hackrf" and line["event"] == "invent" and line["watch"]["search"]


def test_a_busy_hour_is_read_whole(box, monkeypatch):
    """Several radios store more results in an hour than one read may return."""
    store, now = box.manager.message_store, 1_800_000_000.0
    box.now[0] = now
    monkeypatch.setattr(monitors, "MAX_EVENTS", 20)
    for k in range(60):
        carrier = {**netdemo.CARRIERS[0], "frequency_hz": 420e6 + 25e3 * k, "level_db": 9.0}
        store.add(
            "netwatch@hackrf", _line("tetra", 420.4e6, carriers=[carrier]), now - 7100 + 59 * k
        )
    got = box.get("/api/netwatch").json()
    assert got["scans"] == 60 and not got["capped"]
    calls = []
    search = store.search
    monkeypatch.setattr(store, "search", lambda **k: calls.append(k) or search(**k))
    assert box.get("/api/netwatch").json()["scans"] == 60
    assert len(calls) == 6  # for each system: the hour that runs, and one that just ended


def _from(store, name, *found, at=None, source="its log"):
    """Results of a paired box, as the main box keeps them: (time, station, data)."""
    rows = [
        {"time": t, "station": st, "kind": "other", "ident": None, "label": None, "data": data}
        for t, st, data in found
    ]
    after = store.box_cursor(name)[1] + len(rows)
    store.add_from_box(name, rows, source, after, at or max(r["time"] for r in rows))


def _carrier(hz, main=MAIN, **more):
    return {**netdemo.CARRIERS[0 if hz == main else 1], "frequency_hz": hz, "level_db": 9.0, **more}


def _two_boxes(box):
    """This box hears a cell and one of its carriers, the attic the cell and another carrier."""
    store, now = box.manager.message_store, box.now[0]
    own = _line("tetra", 420.4e6, carriers=[_carrier(MAIN), _carrier(420_512_500)])
    theirs = _line("tetra", 420.4e6, carriers=[_carrier(MAIN), _carrier(420_787_500)])
    store.add("netwatch@nesdr", own, now - 60)
    _from(store, "attic", (now - 30, "netwatch@airspy", theirs))
    return store, now


def _hears(got):
    """Heard channels in MHz, and which radios hear each."""
    return {
        c["frequency_hz"] / 1e6: [r["device"] for r in c["radios"]]
        for n in got["networks"]
        for c in n["channels"]
        if c["state"] == "heard"
    }


def test_what_a_paired_box_heard_is_shown_when_asked_for(box):
    _two_boxes(box)
    get = lambda **ask: box.get("/api/netwatch", params=ask)  # noqa: E731
    own = get().json()
    assert _hears(own) == {420.1125: ["nesdr"], 420.5125: ["nesdr"]}
    assert own["boxes"] == ["attic"] and own["box"] is None
    theirs = get(box="attic").json()
    assert _hears(theirs) == {420.1125: ["attic airspy"], 420.7875: ["attic airspy"]}
    assert [x["device"] for x in theirs["looks"]] == ["attic airspy"]
    both = get(box="*").json()
    assert [n["id"] for n in both["networks"]] == ["901-9999"]  # one network, once
    heard = _hears(both)
    assert sorted(heard) == [420.1125, 420.5125, 420.7875]
    assert sorted(heard[420.1125]) == ["attic airspy", "nesdr"]
    # A station of the attic's own is not one of ours with the same name.
    assert "nesdr" not in {d for radios in _hears(theirs).values() for d in radios}
    r = get(box="cellar")
    assert r.status_code == 404 and "cellar" in r.json()["detail"]


def test_the_plan_is_made_from_what_this_box_heard(box):
    _two_boxes(box)
    named = lambda: {  # noqa: E731
        label
        for r in box.post("/api/netwatch/plan", json={"radios": ["nesdr"]}).json()["radios"]
        for x in r["looks"]
        for label in x["labels"]
    }
    before = named()
    assert before and not any("420.7875" in label for label in before)
    box.get("/api/netwatch", params={"box": "*"})
    assert named() == before
    # The running watch is ours too, whichever box the networks below are of.
    box.post("/api/netwatch/start", json={"radios": ["nesdr"]})
    listen(box)
    watch = box.get("/api/netwatch", params={"box": "attic"}).json()["watch"]
    assert watch["radios"][0]["latest"]["time"] > 0


def test_an_hour_of_another_box_counts_as_read_when_its_log_is_past_it(box):
    """After an absence its messages arrive in pieces, the oldest first."""
    store, now = box.manager.message_store, 1_800_000_000.0 + 1800
    box.now[0] = now
    line = lambda hz: _line("tetra", 420.4e6, carriers=[_carrier(hz, main=hz)])  # noqa: E731
    get = lambda: _hears(box.get("/api/netwatch", params={"box": "attic"}).json())  # noqa: E731
    early = now - 3 * 3600
    _from(store, "attic", (early, "netwatch@airspy", line(420_112_500)))
    assert sorted(get()) == [420.1125]
    _from(store, "attic", (early + 60, "netwatch@airspy", line(420_512_500)))
    assert sorted(get()) == [420.1125, 420.5125]  # the same hour, not kept half read
    _from(store, "attic", (now - 10, "netwatch@airspy", line(420_787_500)))
    assert len(get()) == 3
    calls, search = [], store.search
    store.search = lambda **k: calls.append(k) or search(**k)
    assert len(get()) == 3 and len(calls) <= 3 * 7  # the running half hour, for each system
    # A new database there begins again, a week back.
    _from(store, "attic", (early + 90, "netwatch@airspy", line(421_012_500)), at=now, source="new")
    assert len(get()) == 4


def test_an_hour_is_read_once_for_all_systems(box):
    """Three readers, one per system, and the same results: most of the time goes into reading."""
    store, now = box.manager.message_store, 1_800_000_000.0
    box.now[0] = now
    line = _line("tetra", 420.4e6, carriers=[_carrier(MAIN)])
    dmr = _line("dmr", 438.8e6)
    for h in range(1, 20):
        store.add("netwatch@nesdr", line, now - h * 3600 + 60)
        store.add("netwatch@nesdr", dmr, now - h * 3600 + 90)
        _from(store, "attic", (now - (20 - h) * 3600 + 60, "netwatch@airspy", line))
    _from(store, "attic", (now, "netwatch@airspy", line))
    calls, search = [], store.search
    store.search = lambda **k: calls.append((k["since"], k["until"], k.get("box"))) or search(**k)
    got = box.get("/api/netwatch", params={"box": "*"}).json()
    assert got["scans"] == 19 * 2 + 20
    whole = [c for c in calls if c[1] - c[0] == 3600]
    assert len(whole) == len(set(whole)) >= 2 * 18
    assert _hears(got)[420.1125] and {x["system"] for x in got["looks"]} == {"tetra", "dmr"}
    # What one reader handed to the others is what they would have read themselves.
    alone = tetra.new_reader().raw(store, 24, now)
    assert alone["rows"] == tetra.reader(box.manager).raw(store, 24, now)["rows"]


def test_results_that_came_without_their_details_are_counted(box):
    store, now = _two_boxes(box)
    bare = {"left_out": "10002 bytes, too long to hand over"}
    rows = [(now - 20 + k, "netwatch@airspy", bare) for k in range(3)]
    _from(store, "attic", *rows, (now - 5, "wifi", bare))  # the last one is of something else
    ask = lambda **k: box.get("/api/netwatch", params=k).json()["without_details"]  # noqa: E731
    assert ask() == 0 and ask(box="attic") == 3 and ask(box="*") == 3


def test_a_box_that_sends_nonsense_does_not_break_the_view(box):
    store, now = _two_boxes(box)
    odd = _carrier(MAIN, network=["901"], neighbours=[{"main_carrier_hz": "x", "load": {}}])
    _from(store, "attic", (now - 9, "netwatch@airspy", _line("tetra", 420.4e6, carriers=[odd])))
    r = box.get("/api/netwatch", params={"box": "*"})
    assert r.status_code == 502 and "attic" in r.json()["detail"]
    assert box.get("/api/netwatch").status_code == 200


def test_commands_for_paired_boxes(box, example_config_path, tmp_path):
    def show(*argv):
        out = io.StringIO()
        db = ["--db", str(tmp_path / "messages.db")]
        argv = ["--config", str(example_config_path), "netwatch", *argv, *db]
        return cli.main(argv, out=out), out.getvalue()

    _two_boxes(box)
    code, text = show("show")
    assert code == 0 and "attic" not in text and "420.78750" not in text
    code, text = show("show", "--box", "attic")
    assert code == 0 and "attic airspy 9 dB" in text and "nesdr" not in text
    code, text = show("show", "--all-boxes")
    row = next(line for line in text.splitlines() if "420.11250" in line)
    assert code == 0 and "attic airspy 9 dB" in row and "nesdr 9 dB" in row
    code, text = show("summary", "--all-boxes")
    assert code == 0 and "attic" not in text  # counts only
    code, text = show("show", "--box", "cellar")
    assert code == 2 and "cellar" in text


def test_commands(box, example_config_path, tmp_path, monkeypatch):
    def run(*argv):
        out = io.StringIO()
        code = cli.main(["--config", str(example_config_path), *argv], out=out)
        return code, out.getvalue()

    db = ["--db", str(tmp_path / "messages.db")]
    code, text = run("netwatch", "show", *db)
    assert code == 1 and "No DMR, TETRA or TETRAPOL network" in text
    box.post("/api/netwatch/start", json={"radios": RADIOS})
    listen(box, rounds=3)
    code, text = run("netwatch", "show", *db)
    assert code == 0 and "TETRA 901-9999: 3 sites" in text and "channel 91" in text
    code, text = run("netwatch", "show", "--json", *db)
    assert len(json.loads(text)["networks"]) == 3
    code, text = run("netwatch", "plan", "--radio", "nesdr", "--radio", "hackrf", *db)
    assert code == 0 and "stay" in text and "nets-nesdr: {" in text
    code, text = run("netwatch", "plan", *db)
    assert code == 2 and "--radio" in text
    code, text = run("netwatch", "plan", "--radio", "nope", *db)
    assert code == 2 and "unknown device" in text
    code, text = run("netwatch", "bands")
    assert code == 0 and "tetra-420" in text


def test_the_view_says_how_a_number_got_its_frequency(box, example_config_path, tmp_path):
    def run(*argv):
        out = io.StringIO()
        argv = ["--config", str(example_config_path), "netwatch", *argv]
        return cli.main([*argv, "--db", str(tmp_path / "messages.db")], out=out), out.getvalue()

    assert run("summary")[0] == 1
    box.now[0] -= 1000
    box.post("/api/netwatch/start", json={"radios": RADIOS})
    listen(box, rounds=3)
    later(box)
    listen_together(box, 600)
    view = box.get("/api/netwatch").json()
    (dmr,) = [n for n in view["networks"] if n["system"] == "dmr"]
    by = {c["number"]: c.get("number_by") for c in dmr["channels"] if c.get("number")}
    assert by == {
        12: ["own"], 44: ["neighbour"], 45: None, 91: None, 206: ["plan"], 207: ["timing"],
    }  # fmt: skip
    assert [c["listened_s"] > 0 for c in dmr["channels"] if c["state"] == "heard"] == [True] * 4
    busy = {c.get("number"): c["load"] for c in dmr["channels"] if c["state"] == "heard"}
    assert 0.05 < busy[207] < 0.3  # a call of 1.5 s every 5 s on one of two slots
    code, text = run("show")
    assert code == 0 and "438.50000 (207, calls begin when it is handed out)" in text
    # Counts, fit for an issue: no name, no number and no frequency of a network.
    code, text = run("summary")
    assert code == 0 and "channel numbers: 6 named, 4 with a frequency" in text
    assert "1 calls begin when it is handed out" in text and "3 known, 2 heard" in text
    for name in ("901", "9999", "31 (small)", "206", "438", "420."):
        assert name not in text
    code, text = run("summary", "--json")
    (counts,) = [n for n in json.loads(text)["networks"] if n["system"] == "dmr"]
    assert counts["numbers"]["by"] == {"own": 1, "neighbour": 1, "timing": 1, "plan": 1}
    assert counts["announced"] == {
        "all": 2, "heard": 1, "in_vain": 0, "not_looked": 0, "no_frequency": 1,
    }  # fmt: skip


def test_radios_follow_a_tetrapol_network_by_its_channel_numbers(box):
    """One band to search. The cell names channels by number: the box works out where they
    are, and hears a cell that lies in a part it had not searched yet."""
    box.now[0] -= 1000
    given = {"radios": ["rtl-3", "hackrf"], "bands": ["tetrapol-390"]}
    assert box.post("/api/netwatch/start", json=given).status_code == 200
    for _ in range(3):
        listen(box, rounds=2)
        later(box)
    view = box.get("/api/netwatch").json()
    (net,) = view["networks"]
    assert (net["system"], net["id"]) == ("tetrapol", "99-1") and net["numbers"]["placed"] == 7
    assert {c["state"] for c in net["channels"]} == {"heard", "covered"}
    stays = [x for r in view["watch"]["radios"] for x in r["looks"] if x["role"] == "stay"]
    assert len(stays) == 1 and stays[0]["systems"] == ["tetrapol"]
    assert any(x["low_hz"] <= netdemo.POL_CELL <= x["high_hz"] for x in stays)


def test_your_own_channel_list_places_a_number(box, monkeypatch):
    store, now = box.manager.message_store, box.now[0]
    five = {**netdemo.CHANNELS[1], "level_db": 12.0, "neighbours": []}
    store.add("a", _line("dmr", 438.8e6, channels=[five]), now - 50)

    def number_91():
        (net,) = box.get("/api/netwatch").json()["networks"]
        return next(c for c in net["channels"] if c.get("number") == 91)

    assert number_91()["state"] == "no frequency"
    monkeypatch.setitem(
        box.manager.config.sections, "netwatch", {"plans": {"31 (small)": {91: "439.9375M"}}}
    )
    assert number_91()["frequency_hz"] == 439_937_500 and number_91()["number_by"] == ["given"]
    # Now a radio can be sent there.
    r = box.post("/api/netwatch/plan", json={"radios": RADIOS, "bands": ["dmr-70cm"]}).json()
    looks = [x for radio in r["radios"] for x in radio["looks"] if x["role"] != "search"]
    assert any(x["low_hz"] <= 439_937_500 <= x["high_hz"] for x in looks)


def test_history_over_the_api_and_the_command(box, example_config_path, tmp_path):
    got = box.get("/api/netwatch/history?days=30").json()  # the demo has a past
    assert got["store"] and got["step_h"] == 24 and got["note"] is None
    assert {n["id"] for n in got["networks"]} == {
        "901-9999", "901-8888", "31 (small)", "99-1", "",
    }  # fmt: skip
    assert box.get("/api/netwatch/history?days=0").json()["days"] == 1
    assert box.get("/api/netwatch/history?days=9999").json()["days"] == nethistory.MAX_DAYS
    assert box.get("/api/netwatch/history?days=x").status_code == 422

    def run(*argv):
        out = io.StringIO()
        argv = ["--config", str(example_config_path), "netwatch", "history", *argv]
        return cli.main([*argv, "--db", str(tmp_path / "messages.db")], out=out), out.getvalue()

    code, text = run()
    assert code == 1 and "No history yet" in text
    kept = nethistory.History(tmp_path / "networks.db")
    code, text = run()
    assert code == 1 and "No DMR, TETRA or TETRAPOL network" in text
    netdemo.fill_history(kept, time.time())
    kept.close()
    code, text = run("--days", "30")
    assert code == 0 and "TETRA 901-9999: 3 cells, busiest from 1" in text
    assert "silent" in text and "new" in text and "438.70000" in text
    code, text = run("--json")
    assert code == 0 and json.loads(text)["step_h"] == 3


def test_the_box_writes_its_history(example_config_path, tmp_path):
    """Not in the demo: the hours of the message store go into a file beside it."""
    conf = cfg.load(example_config_path)
    m = Manager(conf, SimulatedBackend(DEMO_DEVICES), Settings(data_dir=tmp_path / "data"))
    m.message_store = store = Store(tmp_path / "messages.db")
    ext = netwatch.make_extension(None, conf, m)
    now = 1_800_001_800.0
    ext.history.clock = ext.watch.clock = lambda: now
    main = {**netdemo.CARRIERS[0], "level_db": 12.0}
    store.add("a", _line("tetra", 420.4e6, carriers=[main]), now - 3600)
    assert ext.past(7)["networks"] == []
    ext.history.catch_up()
    (net,) = ext.past(7)["networks"]
    assert net["id"] == "901-9999" and net["sites"][0]["load"][-1] == pytest.approx(0.3, abs=0.3)
    assert (tmp_path / "networks.db").exists()
    ext.stop()
    m.message_store = None
    fresh = netwatch.make_extension(None, conf, m)
    assert fresh.past(7) == {"store": False, "networks": [], "note": None}
    m.shutdown()
    store.close()


def test_the_box_names_no_rate_for_a_hackrf(box):
    """A HackRF that is told a rate runs no faster than that, and strong stations fold into the
    slice (#444). Without one its reader takes 8 MS/s and halves them."""
    assert box.post("/api/netwatch/start", json={"radios": RADIOS}).status_code == 200
    rates = {d: box.manager.quick[f"netwatch@{d}"].rate for d in RADIOS}
    assert rates == {"nesdr": 2_400_000, "rtl-3": 2_400_000, "hackrf": None}
