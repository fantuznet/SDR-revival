"""Calls and names with a slash in an address: /api/callsigns/F/HB9XYZ.

The server decodes %2F before it looks for a route, and some proxies on the way
do so too. So every address that carries a call, or a name a person wrote in the
stations file, answers the same for `F/HB9XYZ` and `F%2FHB9XYZ`.
"""

import re
import time
from types import SimpleNamespace
from typing import ClassVar

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.commands import Settings
from sdrbox.editor import StationsFile
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.remotes import Remote
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import autopilot, callsigns, capabilities, fleet, fleetnode, power, scheduler
from sdrbox import config as cfg

SPELLED = ("/", "%2F", "%2f")


def spot(call):
    return {
        "time": time.time() - 60,
        "snr": -12,
        "mhz": 14.0971,
        "tx_call": call,
        "tx_loc": "JN47",
        "dbm": 37,
        "band": "20m",
    }


@pytest.fixture
def calls(tmp_path, monkeypatch):
    heard = ("F/HB9XYZ", "HB9XYZ/P", "W6/HB9XYZ", "HB9XYZ")
    monkeypatch.setattr(callsigns.WsprLog, "spots", lambda self: [spot(c) for c in heard])
    args = SimpleNamespace(
        callsign_notes=str(tmp_path / "notes.json"), wspr_log=str(tmp_path / "wspr.txt")
    )
    app = FastAPI()
    callsigns.make_extension(args, None, None).routes(app)
    with TestClient(app) as c:
        yield c


@pytest.mark.parametrize("slash", SPELLED)
@pytest.mark.parametrize(
    ("call", "place"),
    [("F/HB9XYZ", "FR"), ("HB9XYZ/P", "CH"), ("W6/HB9XYZ", "US"), ("f/hb9xyz", "FR")],
)
def test_a_call_with_a_slash_has_its_own_address(calls, call, place, slash):
    r = calls.get(f"/api/callsigns/{call.replace('/', slash)}?window=7d")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["call"] == call.upper() and d["iso"] == place and d["licensed_in"] == "CH"
    assert [i["call"] for i in d["items"]] == [call.upper()]  # not those of HB9XYZ


def test_a_call_has_the_limits_of_its_note(calls):
    longest = "F/" + "A" * (callsigns.MAX_CALL - 2)
    assert calls.get(f"/api/callsigns/{longest}").json()["call"] == longest
    assert calls.post("/api/callsigns/note", json={"call": longest}).status_code == 200
    for bad in (longest + "A", "A" * 5000, "F/" * 500, " "):
        assert calls.get(f"/api/callsigns/{bad}").status_code == 400, bad[:40]
        assert calls.post("/api/callsigns/note", json={"call": bad}).status_code == 400, bad[:40]


def test_the_other_addresses_under_callsigns_still_answer(calls):
    assert calls.get("/api/callsigns/export.csv").headers["content-type"].startswith("text/csv")
    assert len(calls.get("/api/callsigns").json()["calls"]) == 4


# Half a day away: at 07:00 this test failed for the five minutes of its own schedule.
LATER = time.strftime("%H:%M", time.localtime(time.time() + 12 * 3600))
STATIONS = {
    "devices": {
        "roof/rtl": {
            "match": {"driver": "rtlsdr", "serial": "00000001"},
            "power": {"hub": "1-1", "port": 2},
        }
    },
    "stations": {
        "roof/watch": {"device": "roof/rtl", "run": "free", "autostart": False},
        "roof/old": {"device": "roof/rtl", "run": "free", "autostart": False},
    },
    "schedules": {"day/one": {"station": "roof/watch", "at": LATER, "duration": "5m"}},
}


class Attic:
    """Another box that is off (instead of fleet.Asker). `acts`: what it was told to do."""

    acts: ClassVar[list] = []

    def __init__(self, remote):
        self.remote = remote

    def __call__(self, method, path, timeout):
        if method == "POST":
            self.acts.append(path)
        return 0, b"no route to host"


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A dashboard over a hand-written file whose names all have a slash."""
    path = tmp_path / "stations.yaml"
    path.write_text(yaml.safe_dump(STATIONS))
    monkeypatch.setattr(Attic, "acts", [])
    m = Manager(
        cfg.load(path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True, data_dir=tmp_path),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    pilot = autopilot.Autopilot(m, state_file=tmp_path / "autopilot.json")
    pilot.recovering["roof/watch"] = autopilot.Recovery(
        "roof/watch", "roof/rtl", "failed", next_at=1.0
    )
    others = fleet.Fleet(
        [Remote("attic/2", "h", key_file="/k")], fleetnode.Reporter(m), make_asker=Attic
    )
    extensions = [
        capabilities.FeaturesExtension(m),
        power.PowerExtension(m, runner=lambda argv, timeout: (0, "done")),
        scheduler.SchedulerExtension(scheduler.Scheduler(m.config, m)),
        fleet.FleetExtension(others, fleetnode.Grant(tmp_path / "fleet.key")),
    ]
    app = create_app(
        m,
        autostart=False,
        health_interval=3600,
        extensions=extensions,
        stations_file=StationsFile(path, tmp_path),
    )
    routes = FastAPI()
    autopilot.AutopilotExtension(pilot).routes(routes)
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c, TestClient(routes) as p:
        c.pilot, c.recovering, c.file = p, pilot.recovering, path
        yield c
    m.shutdown()


@pytest.mark.parametrize("slash", SPELLED)
def test_names_with_a_slash_reach_their_station(box, slash):
    def at(address):
        return re.sub(r"(roof|day|attic)/", lambda m: m[1] + slash, address)

    def ok(method, address, **more):
        r = box.request(method, at(address), **more)
        assert r.status_code == 200, (address, r.text)
        return r.json()

    assert ok("POST", "/api/stations/roof/watch/start")["name"] == "roof/watch"
    assert ok("GET", "/api/stations/roof/watch/log")["name"] == "roof/watch"
    assert ok("POST", "/api/stations/roof/watch/stop")["name"] == "roof/watch"
    ok("POST", "/api/devices/roof/rtl/free")
    assert ok("POST", "/api/devices/roof/rtl/power-cycle")["ok"]
    started = ok("POST", "/api/devices/roof/rtl/features/adsb/start")
    assert started["name"] == "adsb@roof/rtl"
    assert ok("POST", "/api/schedule/day/one/run-now")["schedule"] == "day/one"
    ok("DELETE", "/api/stations/roof/old")
    assert list(yaml.safe_load(box.file.read_text())["stations"]) == ["roof/watch"]
    # New names have no slash: the answer is that rule, not "Not Found".
    entry = {"station": {"device": "roof/rtl", "run": "free"}}
    r = box.put(at("/api/stations/roof/new"), json=entry)
    assert r.status_code == 422 and "station name" in r.json()["detail"]
    assert box.pilot.post(at("/api/autopilot/recover/roof/watch")).status_code == 200
    assert box.recovering["roof/watch"].next_at == 0.0


@pytest.mark.parametrize("slash", SPELLED)
def test_a_box_with_a_slash_in_its_name(box, slash):
    """The box is found. A station with a slash is refused here, with the reason:
    the key of the other box does not open that address."""
    r = box.post(f"/api/fleet/boxes/attic{slash}2/stations/ism/stop")
    assert r.status_code == 502 and Attic.acts == ["/api/fleet/box/stations/ism/stop"]
    r = box.post(f"/api/fleet/boxes/attic{slash}2/stations/roof{slash}watch/stop")
    assert r.status_code == 409 and "own dashboard" in r.json()["detail"]
    assert len(Attic.acts) == 1
    # The button to keep its messages, too: found, and refused because the demo has no file.
    r = box.post(f"/api/fleet/boxes/attic{slash}2/messages/keep")
    assert r.status_code == 409, r.text


def test_unknown_names_are_still_unknown(box):
    for method, address in [
        ("POST", "/api/stations/roof/start"),
        ("POST", "/api/stations/nope/x/start"),
        ("POST", "/api/stations//start"),
        ("GET", "/api/stations/roof/log"),
        ("DELETE", "/api/stations/roof/watch/start"),
        ("POST", "/api/devices/roof/free"),
        ("POST", "/api/schedule/day/run-now"),
        ("POST", "/api/fleet/boxes/attic/stations/ism/stop"),
    ]:
        r = box.request(method, address)
        assert r.status_code == 404 and r.json()["detail"] != "Not Found", (address, r.text)
