"""One page over several boxes (sdrbox/fleet.py, fleetnode.py, tlspin.py)."""

import contextlib
import io
import json
import os
import shutil
import socket
import ssl
import subprocess
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
import uvicorn
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st
from sdrbox.cli import main
from sdrbox.commands import Settings
from sdrbox.editor import EditError, StationsFile
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.remotes import Remote
from sdrbox.scheduler import Run
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import config as cfg
from sdrbox import (
    fleet,
    fleetdemo,
    fleetnode,
    health,
    kiosk,
    origin,
    remotes,
    tdoa,
    tdoa_node,
    tlspin,
)

TOKEN = "fleet-test-token"
KEY = "k" * 43
OTHER = "o" * 43
PIN = "ab" * 32

REPORT = {
    "format": 1,
    "host": "attic-pi",
    "version": "1.2.3",
    "time": 1000.0,
    "started": 10.0,
    "control": True,
    "board": {"key": "pi4", "model": "Raspberry Pi 4"},
    "system": {"temp_c": 50.5, "load": 0.5, "cpus": 4, "memory": {"total": 4, "available": 2}},
    "radios": [{"name": "rtl", "driver": "rtlsdr", "present": True, "active": "ism"}],
    "stations": [
        {"name": "ism", "device": "rtl", "what": "rtl_433", "state": "running", "hour": 7},
        {"name": "aprs", "device": "rtl", "what": "direwolf", "state": "stopped"},
    ],
    "health": {"PASS": 4, "WARN": 0, "FAIL": 0, "problems": []},
    "hour": 7,
    "decodes": [{"station": "ism", "received": 990.0, "kind": "ism", "ident": "71"}],
}


def answer(**more):
    return 200, json.dumps({**REPORT, **more}).encode()


def make_manager(example_config_path, tmp_path, **settings):
    return Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True, data_dir=tmp_path, **settings),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )


def make_app(example_config_path, tmp_path, found=(), make_asker=None, key_file=None):
    m = make_manager(example_config_path, tmp_path)
    key_file = key_file or tmp_path / "fleet.key"
    ext = fleet.FleetExtension(
        fleet.Fleet(list(found), fleetnode.Reporter(m), make_asker=make_asker or fleet.Asker),
        fleetnode.Grant(key_file),
    )
    m.config.sections["tdoa_node"] = {"device": next(iter(m.config.devices)), "name": "pi-far"}
    recorder = tdoa_node.make_extension(SimpleNamespace(fleet_key=str(key_file)), m.config, m)
    recorder.agent.runner = fake_recording
    app = create_app(
        m, autostart=False, health_interval=3600, extensions=[ext, recorder], token=TOKEN
    )
    app.state.recorder = recorder.agent
    return app, ext.fleet, m


def fake_recording(argv, timeout):
    """`chronyc tracking` and `sdrdsp tdoa record` without either."""
    if argv[0] == "chronyc":
        return 0, "0,ntp,2,1,-0.0002,0.0001,0.0004,1,0,0,0,0,64,Normal\n"
    folder, name = Path(argv[argv.index("record") + 2]), argv[argv.index("--node") + 1]
    folder.mkdir(parents=True)
    (folder / f"{name}.sigmf-meta").write_text("{}")
    (folder / f"{name}.sigmf-data").write_bytes(b"IQ" * 500)
    return 0, ""


# -- what another box may do here ------------------------------------------------------


def test_the_key_opens_the_report_and_nothing_else(example_config_path, tmp_path):
    app, _, m = make_app(example_config_path, tmp_path)
    key_file = tmp_path / "fleet.key"
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:

        def ask(method, path, key=KEY):
            return c.request(method, path, headers={"Authorization": f"Bearer {key}"}).status_code

        report, act = "/api/fleet/box", "/api/fleet/box/stations/explore/start"
        assert ask("GET", "/api/fleet/box/places") == 401
        assert ask("GET", report) == 401  # not shared yet
        key_file.write_text(f"control:{KEY}\n")
        assert ask("GET", report) == 200
        assert ask("GET", report, OTHER) == 401
        assert ask("GET", report, "") == 401
        for method, path in [
            ("GET", "/api/status"),
            ("GET", "/api/config"),
            ("GET", "/api/fleet"),
            ("GET", "/metrics"),
            ("GET", "/api/fleet/box/"),
            ("GET", "/api/fleet/box/stations/explore/start"),
            ("GET", "/api/fleet/box/../../status"),
            ("GET", "/api/fleet/box%2F..%2Fstatus"),
            ("POST", report),
            ("POST", "/api/fleet/box/places"),
            ("GET", "/api/fleet/box/places/"),
            ("GET", "/api/fleet/box/messages/"),
            ("GET", "/api/messages"),
            ("GET", "/api/messages/export.csv"),
            ("POST", "/api/fleet/boxes/x/messages/keep"),
            ("DELETE", report),
            ("POST", "/api/stations/explore/start"),
            ("POST", "/api/refresh"),
            ("POST", "/api/fleet/box/stations/explore/free"),
            ("POST", "/api/fleet/box/stations/a%2Fb/start"),
            ("POST", "/api/fleet/boxes/x/stations/explore/start"),
            ("POST", "/api/tx/arm"),
        ]:
            assert ask(method, path) == 401, (method, path)
        assert ask("GET", "/api/fleet/box/places") == 200
        # The role is the file's, as it is now.
        assert ask("POST", act) == 200
        assert m.snapshot()["stations"] and {
            s["name"]: s["state"] for s in m.snapshot()["stations"]
        }["explore"] in ("held", "running")
        key_file.write_text(f"view:{KEY}")
        r = c.post(act.replace("start", "stop"), headers={"Authorization": f"Bearer {KEY}"})
        assert r.status_code == 403 and "--control" in r.json()["detail"]
        assert ask("POST", act, TOKEN) == 200  # the dashboard's own login may
        unknown = c.post(
            act.replace("explore", "nope"), headers={"Authorization": f"Bearer {TOKEN}"}
        )
        assert unknown.status_code == 404
        # A page in a browser cannot send the key along by itself.
        c.headers.pop("X-Sdrbox")
        assert ask("POST", act) == 403
        key_file.unlink()
        assert ask("GET", report) == 401


RECORDING = "/api/tdoa-node/record"


def recording(rid="r1", **more):
    return {"id": rid, "freq": "1M", "seconds": 0.1, "start_at": time.time(), **more}


def test_a_record_key_opens_the_recordings_and_nothing_else(example_config_path, tmp_path):
    app, _, _ = make_app(example_config_path, tmp_path)
    key_file = tmp_path / "fleet.key"
    key_file.write_text(f"record:{KEY}\n")
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:

        def ask(method, path, key=KEY, **more):
            return c.request(method, path, headers={"Authorization": f"Bearer {key}"}, **more)

        assert ask("GET", "/api/tdoa-node").json()["node"] == "pi-far"
        assert ask("POST", RECORDING, json=recording()).status_code == 202
        end = time.time() + 10
        while (found := ask("GET", RECORDING + "/r1").json())["state"] != "done":
            assert time.time() < end, found
            time.sleep(0.01)
        data = ask("GET", f"{RECORDING}/r1/pi-far.sigmf-data")
        assert (data.status_code, data.content) == (200, b"IQ" * 500)
        assert ask("DELETE", RECORDING + "/r1").status_code == 200

        # Every address of this box, taken from the app itself, and a few made-up ones.
        opened = {("GET", "/api/tdoa-node"), ("POST", RECORDING)}
        opened |= {(m, RECORDING + "/{rid}") for m in ("GET", "DELETE")}
        opened.add(("GET", RECORDING + "/{rid}/{name}"))
        found = {(m, r.path) for r in app.routes for m in getattr(r, "methods", None) or ()}
        assert opened < found and len(found) > 40
        public = {"/api/auth", "/api/login", "/api/logout"}
        for method, path in sorted(found - opened):
            if path.startswith("/api") and path not in public:
                r = ask(method, path.replace("{name}", "explore").replace("{verb}", "start"))
                # The other box asks these two: they say why not, instead of "log in".
                known = path.startswith("/api/fleet/box") and "boxes" not in path
                assert r.status_code == (403 if known else 401), (method, path)
                assert not known or r.json() == {"detail": fleetnode.RECORD_ONLY}
        for method, path in [
            ("GET", RECORDING),
            ("PUT", RECORDING),
            ("POST", "/api/tdoa-node"),
            ("GET", "/api/tdoa-node/"),
            ("GET", "/api/tdoa-nodes"),
            ("GET", RECORDING + "/r1/a%2Fb"),
            ("GET", RECORDING + "/r1/a/b"),
            ("GET", RECORDING + "/" + "r" * 65),
            ("DELETE", RECORDING + "/r1/pi-far.sigmf-data"),
            ("GET", "/metrics"),
            ("GET", "/docs"),
            ("GET", "/tx"),
            ("POST", "/api/tx/arm"),
        ]:
            assert ask(method, path).status_code in (401, 404), (method, path)
        assert ask("GET", "/api/tdoa-node", OTHER).status_code == 401
        assert ask("GET", "/api/tdoa-node", "").status_code == 401
        # The dashboard's own login still works: nodes files from before this key.
        assert ask("GET", "/api/tdoa-node", TOKEN).status_code == 200
        c.headers.pop("X-Sdrbox")
        assert ask("POST", RECORDING, json=recording("r2")).status_code == 403
        c.headers["X-Sdrbox"] = "1"

        # A key for looking, or for the stations, does not record.
        for role, status in (("view", 401), ("control", 401), ("view+record", 200),
                             ("control+record", 200), ("record+view", 401)):  # fmt: skip
            key_file.write_text(f"{role}:{KEY}")
            assert ask("GET", "/api/tdoa-node").status_code == status, role
        # Shut out from the next request on, also in the middle of a run.
        key_file.write_text(f"record:{OTHER}")
        assert ask("GET", "/api/tdoa-node").status_code == 401
        assert ask("POST", RECORDING, json=recording("r3")).status_code == 401
        key_file.unlink()
        assert ask("GET", "/api/tdoa-node", OTHER).status_code == 401


def test_paths_a_record_key_opens_are_whole_names():
    """The path as the server hands it over: clients tidy up `..` before sending."""
    for method, rest, opened in [
        ("GET", "", True),
        ("GET", "/record/a.b-c_1", True),
        ("GET", "/record/r1/pi.north.sigmf-meta", True),
        ("GET", "/record/..", False),
        ("GET", "/record/../../status", False),
        ("GET", "/record/r1/../x.sigmf-data", False),
        ("GET", "/record/r1/x.sigmf-data\n", False),
        ("GET", "/record/r1/stations.yaml", False),
        ("GET", "\n", False),
        ("DELETE", "/record/.", False),
        ("DELETE", "/record", False),
        ("POST", "/record/r1", False),
    ]:
        known = tdoa_node.GRANTED[method].fullmatch("/api/tdoa-node" + rest)
        assert bool(known) is opened, (method, rest)
    assert set(tdoa_node.GRANTED) == {"GET", "POST", "DELETE"}


def test_a_key_that_ends_between_the_door_and_the_answer_is_not_a_login(
    example_config_path, tmp_path, monkeypatch
):
    app, _, _ = make_app(example_config_path, tmp_path)
    (tmp_path / "fleet.key").write_text(f"view:{KEY}")
    monkeypatch.setattr(fleet.fleetnode, "granted", lambda *a: True)
    with TestClient(app, headers={"X-Sdrbox": "1", "Authorization": f"Bearer {OTHER}"}) as c:
        assert c.get("/api/fleet/box").status_code == 403
        assert c.post("/api/fleet/box/stations/explore/start").status_code == 403


@pytest.mark.parametrize(
    ("text", "role"),
    [
        (f"view:{KEY}\n", "view"),
        (f"control:{KEY}", "control"),
        (f"record:{KEY}", "record"),
        (f"view+record:{KEY}", "view+record"),
        (f"control+record:{KEY}", "control+record"),
        (f"view+messages:{KEY}", "view+messages"),
        (f"control+record+messages:{KEY}", "control+record+messages"),
        (f"messages:{KEY}", None),
        (f"record+messages:{KEY}", None),
        (f"view+control:{KEY}", None),
        (f"record+record:{KEY}", None),
        (KEY, None),
        (f"admin:{KEY}", None),
        ("view:short", None),
        (f"view:{KEY}\nview:{OTHER}", None),
        ("", None),
        ("view:" + "k" * 5000, None),
        ("view:é" + KEY, None),
    ],
)
def test_key_file(tmp_path, text, role):
    path = tmp_path / "fleet.key"
    path.write_text(text, encoding="utf-8")
    assert fleetnode.Grant(path).role(KEY) == role


def test_key_file_is_read_again_when_it_changes(tmp_path):
    path = tmp_path / "fleet.key"
    grant = fleetnode.Grant(path)
    assert grant.role(KEY) is None
    path.write_text(f"view:{KEY}")
    assert (grant.role(KEY), grant.role(OTHER), grant.role("")) == ("view", None, None)
    path.write_text(f"control:{OTHER}")
    assert (grant.role(KEY), grant.role(OTHER)) == (None, "control")
    path.unlink()
    assert grant.role(OTHER) is None


@pytest.mark.skipif(os.name == "nt", reason="making links needs rights on Windows")
def test_key_file_is_not_followed_elsewhere(tmp_path):
    (tmp_path / "real").write_text(f"view:{KEY}")
    (tmp_path / "fleet.key").symlink_to(tmp_path / "real")
    assert fleetnode.Grant(tmp_path / "fleet.key").role(KEY) is None


def test_report_of_a_box(example_config_path, tmp_path):
    m = make_manager(example_config_path, tmp_path)
    r = fleetnode.Reporter(m, host=lambda: {"temp_c": 40.0})
    r.attach(m)
    m.emit("message", station="ism", received=5.0, data={"model": "Acurite", "id": 7})
    for state in ("start", "done"):  # nothing was decoded
        m.emit("message", station="ism", received=6.0, data={"event": "recording", "state": state})
    m.emit(
        "health",
        results=[
            {"device": "rtl", "check": "present", "status": "PASS", "detail": ""},
            {"device": "disk", "check": "space", "status": "WARN", "detail": "low"},
            {"device": "rtl2", "check": "present", "status": "FAIL", "detail": "x" * 900},
            {"device": "box:garden", "check": "fleet", "status": "FAIL", "detail": "down"},
        ],
    )
    got = r.report()
    assert fleet.tidy(json.loads(json.dumps(got)))["host"] == got["host"]
    assert {s["name"]: s["hour"] for s in got["stations"]}["ism"] == 1 == got["hour"]
    # Its own problems, the worst first; what it watches itself is not passed on.
    assert [p["device"] for p in got["health"]["problems"]] == ["rtl2", "disk"]
    assert got["health"]["FAIL"] == 1 and len(got["health"]["problems"][0]["detail"]) == 200
    assert got["radios"] and all(set(x) >= {"name", "present", "problem"} for x in got["radios"])


def test_the_plan_of_a_box(example_config_path, tmp_path, monkeypatch):
    m = make_manager(example_config_path, tmp_path)
    assert fleetnode.planned(m) == []  # nothing makes plans here
    begin = datetime(2027, 1, 5, 18, tzinfo=UTC)
    runs = [
        Run("evening", "airband", "airspy", begin, begin + timedelta(hours=2), 0),
        Run("meteor", "sat", "airspy", begin, begin + timedelta(minutes=9), 5, satellite="M2 4"),
        Run("booking", "", "rtl", begin, begin, 100, booking="for my neighbour"),
    ]
    runs[1].status = "skipped"
    asked = []
    m.scheduler = SimpleNamespace(plan=lambda **k: asked.append(k) or runs)
    r = fleetnode.Reporter(m, host=dict)
    got = r.report()["plan"]
    assert asked[0]["wait"] is False  # no report waits for the orbits of satellites
    assert [(x["title"], x["station"], x["status"]) for x in got] == [
        ("evening", "airband", "planned"),
        ("M2 4", "sat", "skipped"),
        ("a booking", "", "planned"),
    ]
    assert "neighbour" not in json.dumps(got)  # what a person wrote stays on the box
    assert got[0]["start"] == begin.timestamp() and got[0]["end"] - got[0]["start"] == 7200
    r._cached = None
    r.report()
    assert len(asked) == 1  # worked out every 20 seconds at most
    raw = {**REPORT, "plan": [*got, {**got[0], "status": "x"}, {**got[0], "end": None}, 5]}
    assert fleet.tidy(raw)["plan"] == got
    assert fleet.tidy(REPORT)["plan"] is None  # an older box does not say it
    assert len(fleet.tidy({**REPORT, "plan": got * 99})["plan"]) == fleetnode.MAX_RUNS


def test_decodes_become_plain_words():
    row = fleetnode.decode_row(
        {"station": "ism", "received": 1.0, "data": {"a": 1}, "meta": {"facts": [["temp", "4 °C"]]}}
    )
    assert row["text"] == "temp 4 °C" and row["ident"] == ""
    fix = {"station": "tdoa", "data": {"text": "TDOA fix", "lat": 1.0}, "meta": {}}
    assert fleetnode.decode_row(fix)["text"] == "TDOA fix"
    assert fleetnode.decode_row({"station": "x", "data": {"t": "a\nb\u202ec"}})["text"] == "t=a b c"


def test_a_block_of_a_network_watch_becomes_one_short_line():
    def said(**data):
        head = {"event": "invent", "block": 0, "name": "dmr", "t": 1.0, "freq": 461675000}
        return fleetnode.decode_row({"station": "w", "data": {**head, **data}})["text"]

    found = {"channels": [{}, {}], "networks": [{}], "candidates": 5, "capped": False}
    watch = {"slice": "461.675M", "search": False}
    assert said(watch=watch, result=found) == "DMR at 461.675 MHz: 2 channels, 1 network"
    assert said(name="tetra", result={"carriers": []}) == "TETRA at 461.675 MHz: 0 carriers"
    assert said(error="too short") == "DMR at 461.675 MHz: too short"
    assert said(state="paused", why="transmitting") == "DMR at 461.675 MHz: transmitting"
    # Other experiments have results of their own, and a wrong line must not end the report.
    assert "score" in said(name="echo", result={"score": 3})
    assert said(name="dmr", freq="x", result=None).startswith("event=invent")


def test_messages_of_the_last_hour():
    now = [0.0]
    c = fleetnode.HourCount(clock=lambda: now[0])
    c.add("a")
    now[0] = 1800
    c.add("a")
    c.add("b")
    assert c.counts() == {"a": 2, "b": 1}
    now[0] = 3700
    assert c.counts() == {"a": 1, "b": 1}
    for i in range(5000):  # names from a decoder never fill the memory
        c.add(f"s{i}")
    assert len(c.counts()) <= 4 * fleetnode.MAX_STATIONS + 2


# -- a report from elsewhere is data -----------------------------------------------------

JSON = st.recursive(
    st.none()
    | st.booleans()
    | st.integers(-(10**400), 10**400)
    | st.floats()
    | st.text(max_size=20),
    lambda inner: (
        st.lists(inner, max_size=4)
        | st.dictionaries(
            st.sampled_from([*REPORT, "name", "state", "total", "problems", "status", "received"]),
            inner,
            max_size=6,
        )
    ),
    max_leaves=30,
)


@given(st.dictionaries(st.sampled_from(sorted(REPORT)), JSON, max_size=12))
def test_any_answer_becomes_a_report_or_an_error(raw):
    raw["format"] = 1
    got = fleet.tidy(raw)
    assert set(got) == set(fleet.tidy(REPORT))
    json.dumps(got, allow_nan=False)
    w = fleet.Watcher(
        Remote("x", "h"), lambda: None, ask=lambda *a: (200, json.dumps(raw).encode())
    )
    w.look()
    assert w.view().state == "up"
    fleet.Fleet([], SimpleNamespace()).health()


def test_a_huge_report_is_cut():
    row = {
        "name": "n" * 9999,
        "state": ["running"],
        "present": 1,
        "status": "OK",
        "detail": "d" * 9999,
    }
    got = fleet.tidy({**REPORT, "radios": [row] * 999, "stations": [row, 5, None] * 999,
                      "decodes": [row] * 999, "health": {"problems": [row] * 999, "FAIL": -3},
                      "control": "yes", "time": float("nan")})  # fmt: skip
    assert len(got["radios"]) == fleetnode.MAX_RADIOS and len(got["radios"][0]["name"]) == 80
    assert len(got["stations"]) <= fleetnode.MAX_STATIONS
    assert got["stations"][0]["state"] == "unknown" and not got["radios"][0]["present"]
    assert len(got["decodes"]) == fleetnode.MAX_DECODES
    assert len(got["health"]["problems"]) == fleetnode.MAX_PROBLEMS and got["health"]["FAIL"] == 0
    assert got["control"] is False and got["time"] is None
    assert len(json.dumps(got)) < 60_000
    for bad in (None, [], "x", {}, {"format": "1"}):
        with pytest.raises(ValueError, match="report"):
            fleet.tidy(bad)


# -- watching a box ------------------------------------------------------------------------


def watch(answers, now, remote=None):
    news = []
    w = fleet.Watcher(
        remote or Remote("attic", "h", key_file="/k"),
        lambda: news.append(1),
        ask=lambda method, path, timeout: answers[-1]() if callable(answers[-1]) else answers[-1],
        clock=lambda: now[0],
    )
    return w, news


def test_a_slow_answer_is_no_clock_that_is_off():
    w, _ = watch([answer()], [1000.0])
    w._answered(answer(time=1000.03)[1], 1000.0, 0.02)
    assert w.view().offset_s == 0.02
    # The box took a second to answer and looked at its clock at the end of it.
    w._answered(answer(time=1001.0)[1], 1000.0, 1.0)
    assert w.view().offset_s == 0.02
    w._answered(answer(time=1004.0)[1], 1000.0, 1.0)  # more than the waiting explains
    assert w.view().offset_s == 3.5
    w._answered(answer(time=1000.0)[1], 1000.0, 0.02)
    assert w.view().offset_s == -0.01


def test_states_of_a_box():
    now, answers = [1000.0], [answer()]
    w, news = watch(answers, now)
    assert w.view().state == "new"
    w.look()
    b = w.view()
    assert (b.state, b.seen, b.offset_s, b.since) == ("up", 1000.0, 0.0, 1000.0)
    assert news == [1]
    answers.append((0, b"timed out"))
    now[0] += 20
    w.look()
    assert (w.view().state, w.view().message) == ("late", "timed out")
    now[0] += fleet.LATE
    w.look()
    b = w.view()
    assert (b.state, b.since, b.report["host"]) == ("down", now[0], "attic-pi")  # still known
    for said, state in [
        ((401, b"{}"), "refused"),
        ((404, b"{}"), "old"),
        ((500, b"oops"), "error"),
        ((200, b"<html>"), "error"),
        ((200, b"[" * 100_000), "error"),
        ((0, tlspin.OTHER_KEY.encode()), "certificate"),
        ((0, b"[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"), "certificate"),
    ]:
        answers.append(said)
        w.look()
        assert w.view().state == state, said
        assert w.view().message
    answers.append(lambda: read_missing())
    w.look()
    assert w.view().state == "setup"
    answers.append(answer(time=now[0] + 7))
    w.look()
    assert (w.view().state, w.view().offset_s, w.view().message) == ("up", 7.0, "")


def read_missing():
    raise FileNotFoundError(2, "No such file", "/etc/sdrbox/fleet/attic.key")


def test_a_watcher_survives_a_bug():
    def broken():
        raise KeyError("surprise")

    w, _ = watch([broken], [0.0])
    w.start()
    end = time.time() + 10
    while w.view().state == "new" and time.time() < end:
        time.sleep(0.01)
    assert w.view().state == "error" and "surprise" in w.view().message
    assert w._thread.is_alive()
    w.stop()
    w._thread.join(10)
    assert not w._thread.is_alive()


def test_start_and_stop_over_there():
    asked = []

    def ask(method, path, timeout):
        asked.append((method, path))
        return said[0]

    said = [answer()]
    w = fleet.Watcher(Remote("a", "h"), lambda: None, ask=ask)
    assert w.act("a b/c", "stop") == (200, "")
    assert asked == [("POST", "/api/fleet/box/stations/a%20b%2Fc/stop")]
    assert w.view().state == "up"
    said[0] = (409, b'{"detail": "radio is busy"}')
    assert w.act("x", "start") == (409, "radio is busy")
    said[0] = (403, b'{"detail": "look only"}')
    assert w.act("x", "start") == (403, "look only")
    said[0] = (0, b"timed out")
    assert w.act("x", "start") == (502, "timed out")
    said[0] = (401, b'{"detail": "no"}')
    assert w.act("x", "start")[0] == 502  # not our own login: the page must not ask for it


def test_a_question_from_over_there_comes_with_its_answer():
    """The box says what a start would cut short; the page asks and sends the answer on."""
    asked = []
    kept = {"radio": "rtl", "until": "2026-12-26T21:30:00+01:00", "after": True, "x": "y" * 999}
    body = json.dumps({"detail": "rtl records a pass", "kept": kept}).encode()

    def ask(method, path, timeout):
        asked.append(path)
        return 409, body

    w = fleet.Watcher(Remote("a", "h"), lambda: None, ask=ask)
    with origin.by("person") as who:
        assert w.act("x", "start") == (409, "rtl records a pass")
    assert who.kept == {
        "radio": "rtl", "until": "2026-12-26T21:30:00+01:00", "after": True, "later": False,
    }  # fmt: skip
    with origin.by("person", radio="after"):
        w.act("x", "start")
    assert asked[-1] == "/api/fleet/box/stations/x/start?radio=after"


def test_another_box_is_asked_before_it_takes_a_radio(example_config_path, tmp_path):
    app, _, m = make_app(example_config_path, tmp_path)
    (tmp_path / "fleet.key").write_text(f"control:{KEY}\n")
    path = "/api/fleet/box/stations/explore/start"
    device = m.config.stations["explore"].device
    other = next(s.name for s in m.config.stations_for(device) if s.name != "explore")
    boot = m.config.autostart_station(device)
    assert boot is None or boot.name != other
    with TestClient(app, headers={"X-Sdrbox": "1", "Authorization": f"Bearer {KEY}"}) as c:
        m.start_station(other)
        r = c.post(path)
        assert r.status_code == 409 and f"{device} runs {other} since" in r.json()["detail"]
        assert r.json()["kept"]["radio"] == device and r.json()["kept"]["after"] is False
        assert c.post(path + "?radio=nonsense").status_code == 409
        assert c.post(path + "?radio=take").status_code == 200
        assert m.started_by["explore"].kind == "box"


class Fake:
    """Stands in for fleet.Asker: one fixed answer per box."""

    answers: ClassVar[dict] = {}

    def __init__(self, remote):
        self.remote = remote

    def __call__(self, method, path, timeout):
        return self.answers.get(self.remote.name, (0, b"no route to host"))


@pytest.fixture
def three(example_config_path, tmp_path, monkeypatch):
    """This box, attic (up), garden (behind, with a problem) and shed (down)."""
    bad = {"PASS": 1, "WARN": 1, "FAIL": 1, "problems": [
        {"device": "rtl", "check": "present", "status": "FAIL", "detail": "gone"}]}  # fmt: skip
    now = 1005.0
    late = [{"station": "aprs", "received": 1000.0 - 300, "ident": "N0CALL"}]
    monkeypatch.setattr(Fake, "answers", {
        "attic": answer(time=now), "garden": answer(time=now - 300, health=bad, decodes=late)})  # fmt: skip
    found = [Remote(n, n, key_file="/k") for n in ("attic", "garden", "shed")]
    found.append(Remote("lender", "lender"))
    app, f, m = make_app(example_config_path, tmp_path, found, Fake)
    f.clock = lambda: now
    for w in f._watchers.values():
        w.clock = f.clock
        w.look()
    return app, f, m


def test_the_page(three):
    app, f, _ = three
    page = f.page()
    assert [(b["name"], b["state"]) for b in page["boxes"]][1:] == [
        ("attic", "up"), ("garden", "up"), ("shed", "down"), ("lender", "unpaired")]  # fmt: skip
    here = page["boxes"][0]
    assert here["here"] and here["report"]["control"] and "decodes" not in here["report"]
    # garden's clock is 5 minutes behind; its decode is sorted by ours.
    assert [(d["box"], d["received"]) for d in page["heard"]] == [
        ("garden", 1000.0),
        ("attic", 990.0),
    ]
    assert page["boxes"][2]["offset_s"] == -300
    assert "key" not in json.dumps(page["boxes"][1]).replace('"key": "pi4"', "")
    c = TestClient(app, headers={"X-Sdrbox": "1", "Authorization": f"Bearer {TOKEN}"})
    assert c.get("/api/fleet").json()["boxes"][1]["report"]["host"] == "attic-pi"
    status = c.get("/api/status").json()
    assert status["fleet"] == {"boxes": 4, "up": 2, "revision": f.revision}
    assert status["panel_pages"]["/static/fleet.js"] == "fleet"
    assert c.get("/fleet").status_code == 200
    ok = c.post("/api/fleet/boxes/attic/stations/ism/stop")
    assert (ok.status_code, ok.json()) == (200, {"ok": True})
    assert c.post("/api/fleet/boxes/attic/stations/ism/reboot").status_code == 404
    assert c.post("/api/fleet/boxes/nope/stations/ism/stop").status_code == 404
    assert c.post("/api/fleet/boxes/shed/stations/ism/stop").status_code == 502


def test_health_and_metrics_cover_the_other_boxes(three, monkeypatch):
    _, f, m = three
    rows = {(r.device, r.check): (r.status, r.detail) for r in f.health()}
    assert rows["box:attic", "fleet"] == ("PASS", "1 radio, 1 station running")
    assert rows["box:garden", "fleet"] == ("FAIL", "rtl present: gone (and 1 more)")
    assert (
        rows["box:garden", "clock"][0] == "WARN"
        and "300.0 s behind" in rows["box:garden", "clock"][1]
    )
    assert rows["box:shed", "fleet"] == ("FAIL", "no route to host (never answered)")
    assert not any("lender" in device for device, _ in rows)
    fleet.FleetExtension(f, fleetnode.Grant()).attach(m)
    assert any(r.device == "box:shed" for r in health.check(m))
    got = []
    f.metrics(lambda name, kind, text, value, **labels: got.append((name, value, labels)))
    assert ("sdrbox_fleet_box_up", 0, {"box": "shed"}) in got
    assert ("sdrbox_fleet_stations_running", 1, {"box": "attic"}) in got
    assert ("sdrbox_fleet_health_problems", 1, {"box": "garden", "level": "FAIL"}) in got


def test_boxes_come_and_go_with_the_stations_file(tmp_path):
    path = tmp_path / "s.yaml"
    path.write_text("remotes: {a: {host: a, key_file: /k}, b: {host: b, key_file: /k}}\n")
    if os.name == "nt":
        path.write_text(path.read_text().replace("/k", "'C:/k'"))
    f = fleet.Fleet(fleet.read_remotes(path), SimpleNamespace(), config_path=path, make_asker=Fake)
    kept = f._watchers["b"]
    path.write_text("remotes: {b: ")  # half written
    f.reread()
    assert len(f.boxes()) == 2
    path.write_text(
        "remotes: {b: {host: b, key_file: /k}, c: c}\n".replace("/k", kept.box.remote.key_file)
    )
    f.reread()
    assert [(b.remote.name, b.state) for b in f.boxes()] == [("b", "new"), ("c", "unpaired")]
    assert f._watchers["b"] is kept
    path.write_text("devices: {}\n")
    f.reread()
    assert f.boxes() == []


def test_only_so_many_boxes(tmp_path):
    many = [Remote(f"b{i}", "h", key_file="/k") for i in range(fleet.MAX_BOXES + 1)]
    f = fleet.Fleet(many, SimpleNamespace(), make_asker=Fake)
    assert len(f._watchers) == fleet.MAX_BOXES
    assert f.boxes()[-1].state == "limit"


def test_demo_fleet(example_config_path, tmp_path):
    m = make_manager(example_config_path, tmp_path)
    args = SimpleNamespace(
        simulate="demo", config=str(example_config_path), fleet_key=str(tmp_path / "k")
    )
    ext = fleet.make_extension(args, cfg.load(example_config_path), m)
    for w in ext.fleet._watchers.values():
        w.look()
    page = ext.fleet.page()
    assert [b["state"] for b in page["boxes"]] == ["up", "up", "up", "down"]
    assert {d["box"] for d in page["heard"]} == {"attic", "garden"}
    assert ext.fleet.act("attic", "sensors", "stop") == (200, "")
    assert ext.fleet.act("attic", "nope", "stop")[0] == 404
    assert ext.fleet.act("garden", "aprs", "stop")[0] == 403
    assert isinstance(fleetdemo.asker(Remote("real", "h")), fleet.Asker)


@pytest.mark.parametrize(
    ("there", "here", "expected"),
    [
        ("0.22.9", "0.23.0", "older"),
        ("0.23", "0.23.0", None),
        ("0.23.0", "0.23.0", None),
        ("0.23.0-1~deb13", "0.23.0", None),
        ("0.100.0", "0.23.0", "newer"),
        ("1.0", "0.23.0", "newer"),
        ("", "0.23.0", None),
        ("unknown", "0.23.0", None),
        ("0." + "9" * 39, "0.23.0", None),
        ("0.22.0<b>", "0.23.0", None),
    ],
)
def test_a_box_with_another_version(there, here, expected):
    assert fleet.other_version(there, here) == expected


def test_the_page_says_which_box_runs_an_older_version(three, tmp_path):
    _, f, _ = three
    said = {b["name"]: b["version"] for b in f.page()["boxes"]}
    assert said[f.page()["boxes"][0]["name"]] is None  # this box itself
    assert said["attic"] == "newer" and said["shed"] is None  # 1.2.3; never answered
    # Not a fault: no alert at night because of it.
    assert all("version" not in r.check for r in f.health())


NOW = 1_800_000_000.0


def place(**more):
    return {"kind": "aprs", "ident": "N0CALL-9", "time": NOW - 60, "lat": 47.1, "lon": 8.1, **more}


def test_positions_of_a_box(example_config_path, tmp_path, monkeypatch):
    """What this box gives another one's map: the newest place of each sender."""
    from sdrbox.store import Store

    m = make_manager(example_config_path, tmp_path)
    m.message_store = store = Store(tmp_path / "messages.db")
    aprs = {"src": "N0CALL-9", "dst": "APRS", "path": ["WIDE1-1*"]}
    store.add("vhf", {**aprs, "info": "!4700.00N/00800.00E>090/030hi"}, NOW - 90, "direwolf")
    store.add("vhf", {**aprs, "info": "!4701.00N/00800.00E>090/030hi"}, NOW - 60, "direwolf")
    store.add("vhf", {**aprs, "info": ">no place"}, NOW - 30, "direwolf")
    store.add(
        "sea", {"mmsi": 269000001, "lat": 46.4, "lon": 6.5}, NOW - 5000, "ais-catcher"
    )  # too old
    store.add("ism", {"model": "Sensor", "id": 1}, NOW - 10, "rtl_433")  # no place
    monkeypatch.setattr(fleetnode, "MAX_PLACES_PER_KIND", 3)
    for i in range(5):
        store.add(
            "sea", {"mmsi": 269000010 + i, "lat": 46.4, "lon": 6.5}, NOW - 50 + i, "ais-catcher"
        )
    live = tmp_path / "aircraft.json"
    live.write_text(json.dumps({"now": NOW, "aircraft": [
        {"hex": "4b1805", "flight": "TEST1", "lat": 47.3, "lon": 8.4, "seen_pos": 1, "alt_baro": 1000}]}))  # fmt: skip
    monkeypatch.setattr("sdrbox.trafficmap.adsb_paths", lambda manager: {"adsb": live})
    rows = fleetnode.Reporter(m).places(NOW)
    by = {r["ident"]: r for r in rows}
    assert set(by) == {"N0CALL-9", "269000014", "269000013", "269000012", "4b1805"}
    car = by["N0CALL-9"]
    assert (car["time"], round(car["lat"], 3), car["course"]) == (NOW - 60, 47.017, 90)
    assert car["digipeated"] is True and car["station"] == "vhf" and car["comment"] == "hi"
    assert by["4b1805"]["alt_m"] == 305 and by["4b1805"]["label"] == "TEST1"
    m.message_store = None
    assert [r["ident"] for r in fleetnode.Reporter(m).places(NOW)] == ["4b1805"]
    # It comes back whole on the other side.
    tidy = fleet.tidy_places({"places": rows}, NOW, 0.0)
    assert {r["ident"]: r["pos"]["lat"] for r in tidy} == {r["ident"]: r["lat"] for r in rows}
    json.dumps(rows, allow_nan=False)


def test_messages_without_a_place_push_no_sender_off_the_map(
    example_config_path, tmp_path, monkeypatch
):
    """A network watch stores hundreds of looks an hour, and only so many messages are read."""
    from sdrbox.store import Store

    m = make_manager(example_config_path, tmp_path)
    m.message_store = store = Store(tmp_path / "messages.db")
    monkeypatch.setattr("sdrbox.trafficmap.adsb_paths", lambda manager: {})
    monkeypatch.setattr(fleetnode, "PLACE_ROWS", 3)
    store.add("sea", {"mmsi": 269000001, "lat": 46.4, "lon": 6.5}, NOW - 900, "ais-catcher")
    for i in range(5):
        store.add("netwatch@hackrf", {"type": "dmr-look", "freq": 438.8e6}, NOW - 60 + i)
    assert [r["ident"] for r in fleetnode.Reporter(m).places(NOW)] == ["269000001"]


@pytest.mark.parametrize(
    "bad",
    [
        {"lat": "47"}, {"lat": 91}, {"lon": None}, {"lat": 0, "lon": 0}, {"lat": float("nan")},
        {"kind": "rfmap"}, {"kind": ["aprs"]}, {"time": "x"}, {"time": NOW - 4000},
        {"time": NOW + 60}, {"ident": ""}, {"ident": None},
    ],
)  # fmt: skip
def test_a_place_that_is_none(bad):
    assert fleet.tidy_places({"places": [place(**bad)]}, NOW, 0.0) == []


def test_places_from_another_box_are_bounded_text_and_numbers():
    huge = place(
        ident="x" * 500, label="y\n" * 500, station={"a": 1}, comment="z" * 9000, course=1e9,
        alt_m="high", speed_kmh=-5, symbol="/>extra", digipeated="yes", ground=True,
        html="<script>", points=[[1, 2, 3]], landing={"lat": 1}, object="o" * 99,
    )  # fmt: skip
    (row,) = fleet.tidy_places({"places": [huge]}, NOW, 0.0)
    assert len(row["ident"]) == 80 and len(row["label"]) <= 120 and "\n" not in row["label"]
    pos = row["pos"]
    assert set(pos) <= {"lat", "lon", "comment", "symbol", "ground", "object"}
    assert len(pos["comment"]) <= 120 and len(pos["object"]) <= 20 and pos["ground"] is True
    many = [place(ident=str(i)) for i in range(5000)]
    assert len(fleet.tidy_places({"places": many}, NOW, 0.0)) == fleetnode.MAX_PLACES
    for nothing in (None, [], {"places": None}, {"places": [1, None, "x"]}, {"places": {}}):
        assert fleet.tidy_places(nothing, NOW, 0.0) == []
    # A box whose clock is 5 minutes behind: its time counted by ours.
    (row,) = fleet.tidy_places({"places": [place(time=NOW - 360)]}, NOW, -300.0)
    assert row["time"] == NOW - 60


def test_places_are_asked_only_while_somebody_looks_at_a_map():
    asked, now = [], [NOW]

    def ask(method, path, timeout):
        asked.append(path)
        if path == fleetnode.PLACES_PATH:
            return said[0]
        return answer(time=now[0])

    said = [(200, json.dumps({"places": [place()]}).encode())]
    f = fleet.Fleet(
        [Remote("attic", "h", key_file="/k")], SimpleNamespace(), make_asker=lambda r: ask,
        clock=lambda: now[0],
    )  # fmt: skip
    w = f._watchers["attic"]
    w.look()
    assert asked == [fleet.REPORT_PATH]
    assert f.places() == [] and w._soon.is_set()  # asked for now: do not wait for the next turn
    w.look()
    assert asked[1:] == [fleet.REPORT_PATH, fleetnode.PLACES_PATH]
    (row,) = f.places()
    assert (row["box"], row["station"], row["ident"]) == ("attic", "attic", "N0CALL-9")
    # Another answer than a list: the last one stays until it is too old.
    for other in ((500, b"x"), (200, b"[" * 5000), (0, b"timed out")):
        said[0] = other
        w.look()
        assert len(f.places()) == 1 and w.view().state == "up"
    now[0] += 3600
    assert f.places() == []
    # A box that does not accept our key any more shows nothing.
    said[0] = (200, json.dumps({"places": [place(time=now[0])]}).encode())
    w.look()
    assert len(f.places()) == 1
    w._failed("refused", "no")
    assert f.places() == []
    # Nobody looks: no more questions, and nothing kept.
    now[0] += fleet.MAP_WATCHED + 1
    asked.clear()
    w.look()
    assert asked == [fleet.REPORT_PATH] and w.places == []


# -- pairing ---------------------------------------------------------------------------------

PAIRING = fleet.Pairing("attic-pi", ("attic-pi.local", "192.0.2.7", "2001:db8::7"), 8080, PIN, KEY)


def test_pairing_code():
    code = PAIRING.code()
    assert fleet.read_code(code) == PAIRING
    assert fleet.read_code(f"  {code[:40]}\n {code[40:]}\n") == PAIRING  # wrapped by a terminal
    for bad, why in [
        (code[:-6], "incomplete"),
        (code[:40] + "A" + code[41:], "incomplete"),
        ("hello", "starts with"),
        ("sdrbox-fleet:", "incomplete"),
        ("sdrbox-fleet:" + "A" * 9000, "starts with"),
        (fleet.Pairing("h", ("-oProxy",), 8080, PIN, KEY).code(), "unexpected"),
        (fleet.Pairing("h", ("h",), 0, PIN, KEY).code(), "unexpected"),
        (fleet.Pairing("h", ("h",), 8080, "xyz", KEY).code(), "unexpected"),
        (fleet.Pairing("h", ("h",), 8080, PIN, "short").code(), "unexpected"),
        (fleet.Pairing("h", (), 8080, PIN, KEY).code(), "unexpected"),
    ]:
        with pytest.raises(fleet.PairingError, match=why):
            fleet.read_code(bad)


STATIONS = """\
# The box in the hall.
devices:
  rtl: {match: {driver: rtlsdr}}  # by the window

remotes:
    # up on the roof
    roof: {host: roof.local}   # lends its radios

stations: {}
"""


@pytest.fixture
def stations(tmp_path):
    path = tmp_path / "stations.yaml"
    path.write_text(STATIONS)
    return StationsFile(path, tmp_path)


def test_adding_a_box_keeps_the_rest_of_the_file(stations):
    entry = {"host": "attic.local", "dashboard_pin": PIN, "radios": False}
    stations.set_remote("attic", entry)
    text = stations.path.read_text()
    assert stations.raw()["remotes"] == {"roof": {"host": "roof.local"}, "attic": entry}
    added = [ln for ln in text.splitlines() if "attic" in ln]
    assert len(added) == 1 and text.replace(added[0] + "\n", "") == STATIONS
    stations.set_remote("attic", {"host": "192.0.2.4"})
    assert stations.raw()["remotes"]["attic"] == {"host": "192.0.2.4"}
    stations.set_remote("attic", None)
    assert stations.path.read_text() == STATIONS
    with pytest.raises(EditError, match="unknown remote"):
        stations.set_remote("attic", None)
    stations.set_remote("roof", None)
    assert "remotes" not in stations.raw() and "by the window" in stations.path.read_text()


def test_a_first_box_and_an_unusual_layout(stations):
    stations.path.write_text("devices: {}  # none\n")
    stations.set_remote("attic", {"host": "a"})
    assert stations.path.read_text() == "devices: {}  # none\n\nremotes:\n  attic: {host: a}\n"
    stations.path.write_text("remotes:\n  attic:\n    host: a\n  x: b\n# end\ndevices: {}\n")
    stations.set_remote("attic", {"host": "c"})
    assert stations.path.read_text() == (
        "remotes:\n  attic:\n    host: c\n  x: b\n# end\ndevices: {}\n"
    )
    stations.path.write_text("remotes: {x: b}\n")
    stations.set_remote("attic", {"host": "c"})
    assert stations.raw()["remotes"] == {"x": "b", "attic": {"host": "c"}}


# -- with a real HTTPS dashboard ----------------------------------------------------------------


def openssl(*args):
    if not shutil.which("openssl"):
        pytest.skip("no openssl program")
    return subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True).stdout


def new_certificate(folder, name="server", key=None, san=None):
    cert, own = folder / f"{name}.crt", folder / f"{name}.key"
    new = ("-key", key) if key else ("-newkey", "rsa:2048", "-nodes", "-keyout", own)
    if san:
        new += ("-addext", f"subjectAltName={san}")
    openssl("req", "-x509", *new, "-out", cert, "-days", 2, "-subj", "/CN=not-its-address")
    return cert, key or own


class Running:
    """A dashboard over HTTPS in a thread."""

    def __init__(self, app, cert, key, port=0):
        self.server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, ssl_certfile=str(cert),
                           ssl_keyfile=str(key), log_level="warning")
        )  # fmt: skip
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        end = time.time() + 20
        while not self.server.started:
            assert self.thread.is_alive() and time.time() < end
            time.sleep(0.01)
        self.port = self.server.servers[0].sockets[0].getsockname()[1]

    def stop(self):
        self.server.should_exit = True
        self.thread.join(20)


@pytest.fixture
def node(example_config_path, tmp_path):
    folder = tmp_path / "node"
    folder.mkdir()
    cert, key = new_certificate(folder)
    app, _, _ = make_app(example_config_path, folder)
    box = Running(app, cert, key)
    box.folder, box.app, box.cert, box.key = folder, app, cert, key
    yield box
    box.stop()


def run(*args):
    out = io.StringIO()
    return main([str(a) for a in args], out), out.getvalue()


def share(node, *more):
    code, text = run("fleet", "share", "--key-file", node.folder / "fleet.key", "--cert-file",
                     node.cert, "--port", node.port, "--host", "127.0.0.1", *more)  # fmt: skip
    assert code == 0, text
    return next((w for w in text.split() if w.startswith(fleet.CODE_PREFIX)), text)


def test_pin(tmp_path):
    cert, key = new_certificate(tmp_path)
    public = tmp_path / "public.der"
    openssl("pkey", "-in", key, "-pubout", "-outform", "DER", "-out", public)
    import hashlib

    pin = tlspin.pin_of_file(cert)
    assert pin == hashlib.sha256(public.read_bytes()).hexdigest()
    renewed, _ = new_certificate(tmp_path, "renewed", key)
    assert renewed.read_bytes() != cert.read_bytes()
    assert tlspin.pin_of_file(renewed) == pin
    other, _ = new_certificate(tmp_path, "other")
    assert tlspin.pin_of_file(other) != pin
    chain = tmp_path / "chain.crt"
    chain.write_text(cert.read_text() + other.read_text())
    assert tlspin.pin_of_file(chain) == pin
    chain.write_text("nothing here")
    with pytest.raises(ValueError, match="no certificate"):
        tlspin.pin_of_file(chain)
    with pytest.raises(ValueError, match="64"):
        tlspin.PinnedContext("abc")


@given(st.binary(max_size=60))
def test_pin_of_garbage(data):
    try:
        assert len(tlspin.pin_of(data)) == 64
    except ValueError as exc:
        assert "not a certificate" in str(exc)


def test_pair_watch_control_and_leave(node, stations, tmp_path):
    store = tmp_path / "etc"
    here = ("--config", stations.path, "fleet")
    kept = ("--store", store, "--backup-dir", tmp_path)
    code, text = run(*here, "join", share(node), "--name", "attic", *kept)
    assert code == 0 and "look only" in text, text
    entry = stations.raw()["remotes"]["attic"]
    assert entry == {
        "host": "127.0.0.1",
        "dashboard": node.port,
        "dashboard_pin": tlspin.pin_of_file(node.cert),
        "key_file": str(store / "attic.key"),
        "radios": False,
    }
    if os.name != "nt":
        assert (store / "attic.key").stat().st_mode & 0o777 == 0o640
        assert (node.folder / "fleet.key").stat().st_mode & 0o777 == 0o640
    assert "up on the roof" in stations.path.read_text()

    f = fleet.Fleet(fleet.read_remotes(stations.path), SimpleNamespace())
    w = f._watchers["attic"]
    w.look()
    assert w.view().state == "up" and not w.view().report["control"]
    assert f.act("attic", "explore", "start")[0] == 403
    share(node, "--control")  # no pairing again
    assert f.act("attic", "explore", "start") == (200, "")
    states = {s["name"]: s["state"] for s in w.view().report["stations"]}
    assert states["explore"] in ("held", "running")

    code, text = run(*here, "status")
    assert "attic" in text and " up " in text
    assert run(*here, "join", share(node), "--name", "twice", *kept)[1] == (
        "error: this box is paired already, as attic\n"
    )
    # A new key shuts the old one out until the boxes are paired again.
    code_new = share(node, "--new")
    w.look()
    assert w.view().state == "refused"
    assert run(*here, "join", code_new, "--name", "attic", *kept)[0] == 0
    w.look()
    assert w.view().state == "up" and w.view().report["control"]

    assert "Not shared any more" in share(node, "--off")
    w.look()
    assert w.view().state == "refused"
    code, text = run(*here, "leave", "attic", "--store", store, "--backup-dir", tmp_path)
    assert code == 0 and not (store / "attic.key").exists()
    assert stations.path.read_text() == STATIONS
    assert run(*here, "leave", "roof", "--store", store, "--backup-dir", tmp_path)[0] == 2


def test_the_message_log_over_https(node, stations, tmp_path):
    """Pair, allow the log there, want it here, and it comes."""
    from sdrbox.store import Store

    there = Store(tmp_path / "node" / "messages.db")
    there.add_many([("ism", {"model": "S", "id": i}, time.time() - i, None) for i in range(620)])
    node.app.state.recorder.manager.message_store = there
    kept = ("--store", tmp_path / "etc", "--backup-dir", tmp_path)
    here = ("--config", stations.path, "fleet")
    assert run(*here, "join", share(node), "--name", "attic", *kept)[0] == 0
    with contextlib.closing(Store(tmp_path / "here.db")) as store:
        manager = SimpleNamespace(message_store=store)
        f = fleet.Fleet(
            fleet.read_remotes(stations.path), SimpleNamespace(manager=manager),
            config_path=stations.path, stations=stations,
        )  # fmt: skip
        w = f._watchers["attic"]
        w.look()
        assert w.view().report["messages"] is False and store.boxes() == {}
        assert f.keep_messages("attic", True) == (200, "")
        assert w.view().remote.messages is True
        w.look()
        assert "share --messages" in w.log.view.message
        code, text = run("fleet", "share", "--key-file", node.folder / "fleet.key", "--cert-file",
                         node.cert, "--port", node.port, "--messages")  # fmt: skip
        assert code == 0 and "may look, and read this box's message log" in text
        assert (node.folder / "fleet.key").read_text().startswith("view+messages:")
        w.look()
        assert (w.log.view.state, w.log.view.behind) == ("behind", 120)
        w.look()
        assert w.log.view.state == "on" and store.boxes()["attic"]["count"] == 620
        # Pairing again keeps the wish; leaving ends it, and what is here stays.
        code, text = run(*here, "join", share(node), "--name", "attic", *kept)
        assert code == 0 and "messages: true" in text
        assert stations.raw()["remotes"]["attic"]["messages"] is True
        assert run(*here, "leave", "attic", *kept)[0] == 0
        f.reread()
        assert f.boxes()[0].remote.name == "roof" and len(store.boxes()) == 1
    there.close()


@pytest.mark.parametrize(
    ("asked", "role"),
    [
        ([], "view"),
        (["--messages"], "view+messages"),
        (["--control", "--messages"], "control+messages"),
        (["--record", "--messages"], "view+record+messages"),
        (["--control", "--record", "--messages"], "control+record+messages"),
        (["--record-only", "--messages"], None),
    ],
)
def test_what_share_allows(tmp_path, monkeypatch, asked, role):
    monkeypatch.setattr(fleet, "pin_of_file", lambda path: PIN)
    monkeypatch.setattr(fleet, "share_addresses", lambda host: ["192.0.2.1"])
    key_file = tmp_path / "fleet.key"
    code, text = run("fleet", "share", "--key-file", key_file, *asked)
    if role is None:
        assert code == 2 and "stands alone" in text and not key_file.exists()
        return
    assert code == 0 and key_file.read_text().startswith(role + ":")
    first = text.split("\n")[0]
    assert ("read this box's message log" in first) is ("--messages" in asked)
    assert ("--messages" in first) is (role == "view")  # what else there is


def test_a_new_code_says_who_is_shut_out(tmp_path, monkeypatch):
    monkeypatch.setattr(fleet, "pin_of_file", lambda path: PIN)
    monkeypatch.setattr(fleet, "share_addresses", lambda host: ["192.0.2.1"])
    share = ("fleet", "share", "--key-file", tmp_path / "fleet.key")
    first = run(*share, "--new")[1]  # nobody was paired before
    assert "shut out" not in first
    code_of = fleet.CODE_PREFIX
    kept = run(*share, "--control")[1]
    assert "shut out" not in kept
    changed = run(*share, "--control", "--messages", "--new")[1]
    assert "paired before are shut out now" in changed and "leave --new out" in changed
    codes = [next(w for w in t.split() if w.startswith(code_of)) for t in (first, kept, changed)]
    assert codes[0] == codes[1] != codes[2]


NODES = """
[nodes.attic]
lat = 47.0
lon = 8.0
{how}
"""


def hunter(tmp_path, stations, how, **more):
    """The PC's side with this one entry in its nodes file."""
    nodes = tmp_path / "nodes.toml"
    nodes.write_text(NODES.format(how=how))
    hc = tdoa.HuntConfig(nodes=nodes, freq=1e6, rate=1e6, seconds=0.1, every=10, lead=0.5)
    return tdoa.Hunter(
        hc, data_dir=tmp_path / "pc", fixes=tmp_path / "fixes.jsonl", stations=stations.path,
        runner=lambda argv, timeout: (0, '{"event": "tdoa", "lat": 47.0, "lon": 8.0}'), **more,
    )  # fmt: skip


def test_a_paired_box_records_for_tdoa(node, stations, tmp_path, monkeypatch):
    store = tmp_path / "etc"
    join = ("--config", stations.path, "fleet", "join")
    kept = ("--store", store, "--backup-dir", tmp_path)
    assert run(*join, share(node), "--name", "attic", *kept)[0] == 0
    h = hunter(tmp_path, stations, 'box = "attic"')
    row = h.nodes_health()[0]
    assert (row["mode"], row["ok"]) == ("agent", False)
    assert "sudo sdrbox fleet share --record" in row["error"]
    assert "--record" in h.run()["error"]

    share(node, "--record")  # no pairing again
    row = h.nodes_health()[0]
    assert row["ok"], row["error"]
    f = fleet.Fleet(fleet.read_remotes(stations.path), SimpleNamespace())
    w = f._watchers["attic"]
    w.look()
    report = w.view().report
    assert report["record"] and not report["control"]
    h.hc.keep_recordings = True
    fix = h.run()
    assert "error" not in fix, fix
    assert (tmp_path / "pc/tdoa" / fix["run"] / "attic.sigmf-data").read_bytes() == b"IQ" * 500
    assert node.app.state.recorder.recordings == {}  # fetched and dropped

    # The key and the pin by hand, without the Fleet page.
    by_hand = (
        f'agent = "https://127.0.0.1:{node.port}"\ntoken_file = "{(store / "attic.key").as_posix()}"\n'
        f'cert_pin = "{tlspin.pin_of_file(node.cert)}"'
    )
    row = hunter(tmp_path, stations, by_hand).nodes_health()[0]
    assert row["ok"], row["error"]
    # A nodes file from before: the login of the node and its certificate.
    (tmp_path / "token").write_text(TOKEN)
    cert, key = new_certificate(tmp_path, "named", san="IP:127.0.0.1")
    named = Running(node.app, cert, key)
    try:
        old = (
            f'agent = "https://127.0.0.1:{named.port}"\n'
            f'token_file = "{(tmp_path / "token").as_posix()}"\nca_cert = "{cert.as_posix()}"'
        )
        row = hunter(tmp_path, stations, old).nodes_health()[0]
        assert row["ok"], row["error"]

        # Slow certificates or TLS (Windows reads its whole store) are no wrong clock.
        make = ssl.create_default_context
        monkeypatch.setattr(
            tdoa.ssl, "create_default_context", lambda *a, **k: time.sleep(0.3) or make(*a, **k)
        )
        row = hunter(tmp_path, stations, old).nodes_health()[0]
        assert row["ok"] and row["rtt_ms"] < 250, (row["error"], row)
    finally:
        named.stop()

    h = hunter(tmp_path, stations, 'box = "attic"')
    share(node, "--view")
    assert "--record" in h.run()["error"]
    share(node, "--record", "--new")
    assert "--record" in h.run()["error"]  # that key is not ours any more
    share(node, "--off")
    assert not h.nodes_health()[0]["ok"]


def test_join_for_recordings_only(node, stations, tmp_path):
    here = ("--config", stations.path, "fleet")
    kept = ("--store", tmp_path / "etc", "--backup-dir", tmp_path)
    code = share(node, "--record-only")
    got, text = run(*here, "join", code, "--name", "attic", *kept)
    assert got == 0 and 'box = "attic"' in text and "for TDOA recordings" in text, text
    assert hunter(tmp_path, stations, 'box = "attic"').nodes_health()[0]["ok"]
    f = fleet.Fleet(fleet.read_remotes(stations.path), SimpleNamespace())
    w = f._watchers["attic"]
    w.look()
    assert (w.view().state, w.view().report) == ("records", None)
    assert f.health() == []  # nothing is wrong with it
    rows = []
    f.metrics(lambda *a, **k: rows.append(a))
    assert rows == []
    got, text = run(*here, "status")
    assert got == 0 and "RECORDS" in text
    got, text = run(
        *here, "share", "--record", "--key-file", tmp_path / "own", "--cert-file", node.cert
    )
    assert got == 0 and "no tdoa_node: section yet" in text
    share(node, "--view")
    w.look()
    assert w.view().state == "up"
    got, text = run("fleet", "share", "--record", "--record-only", "--key-file", tmp_path / "k")
    assert got == 2 and "--record-only" in text and not (tmp_path / "k").exists()


def test_recordings_are_asked_only_of_the_paired_machine(node, stations, tmp_path):
    kept = ("--store", tmp_path / "etc", "--backup-dir", tmp_path)
    code = share(node, "--record")
    assert run("--config", stations.path, "fleet", "join", code, "--name", "attic", *kept)[0] == 0
    asked = []

    async def thief(scope, receive, send):
        if scope["type"] == "http":
            asked.append(scope["path"])

    by_hand = (
        f'agent = "https://127.0.0.1:{node.port}"\n'
        f'token_file = "{(tmp_path / "etc/attic.key").as_posix()}"\n'
        f'cert_pin = "{tlspin.pin_of_file(node.cert)}"'
    )
    node.stop()
    other = Running(thief, *new_certificate(tmp_path, "other"), node.port)
    try:
        for how in ('box = "attic"', by_hand):
            h = hunter(tmp_path, stations, how)
            assert "another key than the paired one" in h.nodes_health()[0]["error"]
            assert "another key than the paired one" in h.run()["error"]
            status, why = tdoa.download(
                f"https://127.0.0.1:{node.port}/x", KEY, tmp_path / "x", 5, 100,
                pin=tlspin.pin_of_file(node.cert),
            )  # fmt: skip
            assert status == 0 and b"another key" in why and not (tmp_path / "x").exists()
    finally:
        other.stop()
    assert asked == []


@pytest.mark.parametrize(
    ("how", "problem"),
    [
        ('box = "roof"', "not paired"),
        ('box = "nobody"', "no box named nobody"),
        ('box = "attic"\nagent = "https://h"', "box stands alone"),
        ('agent = "http://h:1"\ncert_pin = "' + PIN + '"', "https"),
        ('agent = "https://h:1"\ncert_pin = "abc"', "64 hexadecimal"),
        ('agent = "https://h:1"\nca_cert = "/x"\ncert_pin = "' + PIN + '"', "ca_cert"),
    ],
)
def test_a_node_that_cannot_be_asked_says_why(stations, tmp_path, how, problem):
    asked = []
    h = hunter(tmp_path, stations, how, http=lambda *a: asked.append(a) or (200, b"{}"))
    row = h.nodes_health()[0]
    assert not row["ok"] and problem in row["error"], row
    assert problem in h.run()["error"]
    assert asked == []
    # The map still gets every position.
    assert tdoa.read_nodes(h.hc.nodes)["nodes"][0]["lat"] == 47.0


def test_only_the_paired_machine_gets_the_key(node, stations, tmp_path):
    code = share(node)
    pin, port = tlspin.pin_of_file(node.cert), node.port
    asked = []

    async def thief(scope, receive, send):
        if scope["type"] == "http":
            asked.append(scope["path"])

    remote = Remote("attic", "127.0.0.1", dashboard=port, dashboard_pin=pin)
    ask = fleet.Asker(remote, KEY)
    node.stop()
    other = Running(thief, *new_certificate(tmp_path, "other"), port)
    try:
        status, body = ask("GET", fleet.REPORT_PATH, 5)
        assert (status, fleet.explain(status, body, remote)[0]) == (0, "certificate")
        got, text = run("--config", stations.path, "fleet", "join", code, "--store",
                        tmp_path / "etc", "--backup-dir", tmp_path)  # fmt: skip
        assert got == 2 and "127.0.0.1: another machine" in text
        assert remotes.dashboard_state(remote).startswith("no dashboard")
    finally:
        other.stop()
    assert asked == [] and stations.path.read_text() == STATIONS
    assert not (tmp_path / "etc").exists()
    # The same box with a renewed certificate, which has the same key.
    back = Running(node.app, *new_certificate(tmp_path, "renewed", node.key), port)
    try:
        assert remotes.dashboard_state(remote) == "dashboard up (HTTP 200)"
        assert ask("GET", fleet.REPORT_PATH, 5)[0] == 401  # that key is not its own
    finally:
        back.stop()


def test_join_explains_what_is_wrong(stations, tmp_path, monkeypatch):
    here = ("--config", stations.path, "fleet", "join")
    kept = ("--store", tmp_path / "etc", "--backup-dir", tmp_path)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
    code = fleet.Pairing("attic", ("127.0.0.1",), closed, PIN, KEY).code()
    got, text = run(*here, code, *kept)
    assert got == 2 and "cannot reach that box" in text and "--host" in text
    assert "incomplete" in run(*here, code[:50], *kept)[1]
    assert "--name" in run(*here, code, "--name", "bad name", *kept)[1]
    monkeypatch.setattr("sys.stdin", io.StringIO(code + "\n"))
    assert "cannot reach" in run(*here, *kept)[1]
    own = tmp_path / "own.key"
    own.write_text(f"view:{KEY}")
    monkeypatch.setattr(fleetnode, "DEFAULT_KEY_FILE", own)
    assert "this very box" in run(*here, code, *kept)[1]
    got, text = run("fleet", "share", "--key-file", tmp_path / "k", "--cert-file", tmp_path / "no")
    assert got == 2 and "certificate" in text and not (tmp_path / "k").exists()
    got, text = run("--config", stations.path, "fleet", "status")
    assert got == 0 and "fleet share" in text


def test_addresses_offered_in_a_code(monkeypatch):
    from sdrbox import certificates

    monkeypatch.setattr(certificates, "certificate_names", lambda: (
        "pi", ("localhost", "pi", "pi.local"), ("127.0.0.1", "::1", "192.0.2.7", "fe80::1")))  # fmt: skip
    assert fleet.share_addresses() == ["pi.local", "pi", "192.0.2.7"]
    assert fleet.share_addresses("10.8.0.4")[0] == "10.8.0.4"


def test_the_facts_about_this_computer(monkeypatch, tmp_path):
    """The page draws them: an empty group, never None (Windows had no memory there)."""
    facts = fleetnode.host_facts(tmp_path)
    assert 0 < facts["memory"]["available"] <= facts["memory"]["total"]
    assert facts["disk"]["total"] and facts["uptime_s"] > 0
    monkeypatch.delattr(os, "getloadavg", raising=False)
    monkeypatch.setattr(kiosk, "meminfo", lambda: None)
    facts = fleetnode.host_facts(tmp_path)
    assert facts["load"] is None and facts["memory"] == {}
    assert kiosk.system(tmp_path)["load"] is None
