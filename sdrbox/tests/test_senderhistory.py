"""One sender over the whole message log: visits, hours, levels, who is found."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.config import Config
from sdrbox.store import Store

from sdrbox import senderhistory, tracks

T = 1_800_000_000 // 3600 * 3600.0  # a full hour
DAY = 86400.0


def plane(rssi, hex_="4b1805", flight="SWR123", **more):
    return {"hex": hex_, "flight": flight, "rssi": rssi, **more}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "m.db")
    yield s
    s.close()


def heard(store, *items):
    for ts, station, data in items:
        store.add(station, data, ts, "readsb")


def test_a_pause_of_half_an_hour_ends_a_visit(store):
    heard(
        store,
        (T, "a", plane(-20.0)),
        (T + 1800, "b", plane(-9.0)),  # the pause is just not too long
        (T + 1800 + 1801, "a", plane(-15.0)),
        (T + 100, "a", plane(-3.0, hex_="aaaaaa")),  # somebody else
    )
    got = senderhistory.history(store, "adsb", "4b1805", now=T + DAY)
    assert [(v["start"], v["end"], v["count"]) for v in got["visits"]] == [
        (T + 3601, T + 3601, 1),
        (T, T + 1800, 2),
    ]
    assert got["visits"][1]["stations"] == {
        "a": {"count": 1, "best": -20.0, "unit": "dBFS"},
        "b": {"count": 1, "best": -9.0, "unit": "dBFS"},
    }
    assert (got["count"], got["first"], got["last"]) == (3, T, T + 3601)
    assert got["hours"] == [(T // 3600, 2), (T // 3600 + 1, 1)]
    assert got["label"] == "SWR123"


def test_not_heard_and_nothing_received_stay_different(store):
    heard(
        store,
        (T, "a", plane(-20.0)),
        (T + 5 * 3600, "a", plane(-20.0, hex_="aaaaaa")),
    )
    got = senderhistory.history(store, "adsb", "4b1805", now=T + DAY)
    assert got["listened"] == [T // 3600, T // 3600 + 5]
    assert [h for h, _ in got["hours"]] == [T // 3600]


def test_the_distance_of_a_visit_is_from_nearest_to_farthest(store):
    heard(
        store,
        (T, "a", plane(-20.0, lat=47.0, lon=8.0)),
        (T + 60, "a", plane(-20.0, lat=48.0, lon=8.0)),
    )
    got = senderhistory.history(store, "adsb", "4b1805", here=(47.0, 8.0), now=T + DAY)
    near, far = got["visits"][0]["km"]
    assert near == 0 and far == pytest.approx(111.2, abs=0.5)
    without = senderhistory.history(store, "adsb", "4b1805", now=T + DAY)
    assert "km" not in without["visits"][0]


def test_levels_on_two_scales_are_not_mixed(store):
    heard(store, (T, "a", {"hex": "4b1805", "level": 40.0}), (T + 60, "a", plane(-20.0)))
    got = senderhistory.history(store, "adsb", "4b1805", now=T + DAY)
    assert got["visits"][0]["stations"]["a"] == {"count": 2, "best": -20.0, "unit": "dBFS"}
    assert got["levels"]["a"]["unit"] == "dBFS"
    assert [p[1:] for p in got["levels"]["a"]["points"]] == [[-20.0, -20.0]]


def test_messages_stored_late_still_stand_at_their_time(store):
    heard(store, (T + 7200, "a", plane(-20.0)), (T, "a", plane(-20.0)))
    got = senderhistory.history(store, "adsb", "4b1805", now=T + DAY)
    assert [v["start"] for v in got["visits"]] == [T + 7200, T]


def test_limits_hold(store, monkeypatch):
    heard(store, *((T + i * 7200, "a", plane(-20.0)) for i in range(12)))
    assert len(list(store.of_sender("adsb", "4b1805", 12, page=5))) == 12
    assert len(list(store.of_sender("adsb", "4b1805", 7, page=5))) == 7
    monkeypatch.setattr(senderhistory, "MOST_VISITS", 3)
    monkeypatch.setattr(senderhistory, "MOST_ROWS", 6)
    got = senderhistory.history(store, "adsb", "4b1805", now=T + DAY)
    assert got["capped"] and got["visits_total"] == 6 and len(got["visits"]) == 3
    assert got["first"] == T + 6 * 7200  # the newest six


def test_a_recording_played_again_is_no_visit(store):
    run = store.start_run("replay", "again", "a.sigmf-meta", {})
    store.add("again", plane(-20.0), T, "readsb", run_id=run)
    assert senderhistory.history(store, "adsb", "4b1805", now=T + DAY) is None
    assert senderhistory.find(store, "4b18")["senders"] == []


def test_find_by_number_call_or_flight(store):
    heard(store, (T, "a", plane(-20.0)), (T + 60, "b", plane(-9.0, "4b1899", "EZY77")))
    named = lambda q: [s["ident"] for s in senderhistory.find(store, q)["senders"]]  # noqa: E731
    assert named("4B18") == ["4b1899", "4b1805"]  # the one heard last first
    assert named("SWR1") == ["4b1805"]
    assert named("nobody") == []
    assert named("4") == [] and "two" in senderhistory.find(store, "4")["why"]
    assert senderhistory.find(store, "4b18", "ais")["senders"] == []
    assert senderhistory.find(store, "%_") == {"senders": [], "more": False, "tyres": 0}


def test_tyre_sensors_are_left_out(store):
    store.add("ism", {"model": "Toyota", "type": "TPMS", "id": "fb12ab"}, T, "rtl_433")
    ident = store.search()["items"][0]["ident"]
    assert senderhistory.find(store, ident) == {"senders": [], "more": False, "tyres": 1}
    got = senderhistory.history(store, "ism", ident, now=T + DAY)
    assert got == {"kind": "ism", "ident": ident, "tyre": True}


def test_the_addresses(store, tmp_path):
    class Manager:
        config = Config(devices={}, stations={})
        message_store = store

    heard(store, (T, "a", plane(-20.0)))
    app = FastAPI()
    tracks.make_extension(None, None, Manager()).routes(app)
    c = TestClient(app)
    assert c.get("/api/tracks/find?q=swr1").json()["senders"][0]["ident"] == "4b1805"
    got = c.get("/api/tracks/history?kind=adsb&ident=4b1805").json()
    assert got["visits_total"] == 1 and json.dumps(got)
    assert c.get("/api/tracks/history?kind=adsb&ident=ffffff").status_code == 404
    assert c.get("/api/tracks/history?kind=car&ident=x").status_code == 400
    assert c.get("/api/tracks/find?q=xx&kind=car").status_code == 400
