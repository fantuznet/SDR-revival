"""Weather balloons as a test of the antenna (reachballoon.py). Made-up flights
around a made-up place, counted by hand."""

import itertools
import json
import math

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.reach3d import KR_KM
from sdrbox.reachparts import Decode
from sdrbox.store import Store
from test_reception import DAY, HOME, Terrain, box

from sdrbox import coverage, reachballoon, reception

NOW = 1_780_000_000.0
START = NOW - 5 * 3600


def line(ts, km, alt, az=200.0, serial="S1234567", heard=None, sent=None, **more):
    """One line of the decoder, as the message store keeps it."""
    lat, lon = coverage.destination(*HOME, az, km)
    return ts, {
        "event": "radiosonde", "type": "radiosonde", "serial": serial, "make": "Vaisala",
        "model": "RS41-SG", "lat": lat, "lon": lon, "alt": alt, "freq": 402.7e6,
        "frames_heard": heard, "frames_possible": sent, **more,
    }  # fmt: skip


def climb(minutes, km=20.0, start=START, share=lambda alt: 1.0, every=10.0, low=1000.0, **more):
    """A sonde that goes straight up at 5 m/s, one frame each second."""
    out, heard, sent = [], 0, 0
    for k in range(int(minutes * 60 / every) + 1):
        alt = low + 5 * every * k
        got = round(every * share(alt))
        heard, sent = heard + got, sent + int(every)
        if got:
            out.append(line(start + every * k, km, alt, heard=heard, sent=sent, **more))
    return out


def fill(store, lines, station="aprs"):
    for ts, data in lines:
        store.add(station, data, ts)


def engine(store, path=None, lines=None, now=NOW):
    terrain = Terrain(lines=lines) if lines else Terrain()
    return reception.Reception(box(store), path, panel=terrain, clock=lambda: now)


def part(eng):
    return next(p for p in eng.parts if p.name == "balloon")


def told(eng, days=30, **more):
    eng.catch_up(HOME)
    assert eng.parts.faults() == []
    return part(eng).flights(days, more.get("setup"), more.get("device"))


# ---------------------------------------------------------------- one flight


def test_every_frame_of_a_flight_is_counted_once():
    f = reachballoon.Flight(START)
    for ts, data in climb(30):
        f.add(ts, data)
    # 181 lines of 10 frames; the first one is where the count starts.
    assert sum(p[reachballoon.SENT] for p in f.points) == 1800
    assert sum(p[reachballoon.GOT] for p in f.points) == 1800
    assert len(f.points) == 31  # one a minute
    assert f.points[-1][reachballoon.ALT] == 1000 + 1800 * 5


def test_a_silence_has_a_point_on_both_sides():
    f = reachballoon.Flight(START)
    for ts, data in climb(20, share=lambda alt: 0.0 if 3000 < alt <= 4500 else 1.0):
        f.add(ts, data)
    at = [p[reachballoon.T] for p in f.points]
    k = next(i for i, (a, b) in enumerate(itertools.pairwise(at)) if b - a > 200)
    assert (at[k], at[k + 1]) == (400, 710)  # 3000 m, and the first line above 4500 m
    lost = f.points[k + 1]
    assert (lost[reachballoon.GOT], lost[reachballoon.SENT]) == (10, 310)


def test_a_decoder_that_started_again_counts_from_there():
    f = reachballoon.Flight(START)
    for ts, data in climb(5):
        f.add(ts, data)
    for ts, data in climb(5, start=START + 330, low=2650):  # its count begins at 10 again
        f.add(ts, data)
    assert sum(p[reachballoon.SENT] for p in f.points) == 600
    assert min(p[reachballoon.GOT] for p in f.points) >= 0


def test_a_long_flight_keeps_its_sums_in_fewer_points():
    f = reachballoon.Flight(START)
    for ts, data in climb(600, every=30.0, share=lambda alt: 0.5):
        f.add(ts, data)
    assert 100 < len(f.points) <= reachballoon.MAX_POINTS
    assert sum(p[reachballoon.SENT] for p in f.points) == 600 * 60
    assert sum(p[reachballoon.GOT] for p in f.points) == 600 * 30
    assert f.points[0][reachballoon.T] == 0 and f.points[-1][reachballoon.T] == 36_000
    assert len(f.kept()) < 15_000


def test_a_sonde_on_the_ground_does_not_outweigh_its_flight():
    """It goes on sending for hours where it landed."""
    f = reachballoon.Flight(START)
    for k in range(1000):
        ts, data = line(START + 10 * k, 5, 600, heard=10 * k, sent=10 * k)
        f.add(ts, data)
    assert len(f.points) == 2
    store = Store(":memory:")
    fill(store, [line(START + 10 * k, 5, 600, heard=10 * k, sent=10 * k) for k in range(300)])
    eng = engine(store)
    out = told(eng)
    assert out["flights"][0]["sent"] == 2990 and out["elevation"] == []
    eng.close()


# ---------------------------------------------------------------- the flights together


def test_the_store_is_read_once_and_a_flight_goes_on_after_a_restart(tmp_path):
    store, lines = Store(":memory:"), climb(60)
    fill(store, lines[:200])
    store.add("aprs", {"type": "radiosonde", "serial": "X", "lat": None, "lon": None}, START)
    store.add("aprs", {"event": "invent", "name": "radiosonde", "result": {}}, START)
    eng = engine(store, tmp_path / "r.db")
    assert told(eng)["flights"][0]["sent"] == 1990
    assert told(eng)["flights"][0]["sent"] == 1990
    eng.close()
    fill(store, lines[200:])
    eng = engine(store, tmp_path / "r.db")
    out = told(eng)
    assert [f["sent"] for f in out["flights"]] == [3600]
    assert out["flights"][0]["last"] - out["flights"][0]["first"] == 3600
    eng.restart()  # "Read the stored decodes again"
    assert [f["sent"] for f in told(eng)["flights"]] == [3600]
    # The same number four hours later is another flight.
    fill(store, climb(10, start=START + 8 * 3600))
    assert [f["sent"] for f in told(eng)["flights"]] == [600, 3600]
    eng.close()


def test_two_flights_in_one_step_are_both_kept():
    store = Store(":memory:")
    fill(store, climb(10, start=START - 2 * DAY) + climb(10))
    eng = engine(store)
    assert [f["sent"] for f in told(eng)["flights"]] == [600, 600]
    eng.close()


def test_elevation_and_distance_by_hand():
    store = Store(":memory:")
    # 20 km away, from 1000 m to 21,000 m; the antenna 5 m above a ground of 500 m.
    fill(store, climb(20_000 / 300))
    eng = engine(store)
    out = told(eng)
    [f] = out["flights"]
    drop = 20 * 20 / (2 * KR_KM)
    assert f["up"]["deg"] == pytest.approx(math.degrees(math.atan((0.495 - drop) / 20)), abs=0.01)
    assert f["steepest"] == pytest.approx(math.degrees(math.atan((20.495 - drop) / 20)), abs=0.1)
    assert f["far"]["km"] == pytest.approx(20.0, abs=0.1) and f["top_m"] == 21_000
    assert f["down"] is None and f["burst"] is False and f["model"] == "RS41-SG"
    assert [(r["from"], r["to"]) for r in out["distance"]] == [(0, 25)]
    # Between 20 and 30 degrees it is 7280 to 11,547 m over the antenna, 5 m each second.
    bins = {(r["from"], r["to"]): r["sent"] for r in out["elevation"]}
    assert bins[20, 30] == pytest.approx((11_547 - 7_280) / 5, abs=61)
    assert sum(bins.values()) == f["sent"] == 4000
    eng.close()


def test_what_the_land_hides_is_told_apart():
    store = Store(":memory:")
    # Terrain(): a hill of 5 degrees, 10 km away, between 60 and 120 degrees.
    fill(store, climb(30, az=90.0) + climb(30, az=200.0, serial="T0000001"))
    eng = engine(store)
    out = told(eng)
    low = [r for r in out["elevation"] if r["to"] <= 5]
    assert low and all(r["sent"] and r["hidden_sent"] for r in low)
    high = [r for r in out["elevation"] if r["from"] >= 10]
    assert high and all(r["hidden_sent"] == 0 for r in high)
    behind = next(f for f in out["flights"] if f["serial"] == "S1234567")
    assert behind["up"]["skyline"] == 5.0
    way = part(eng).flight(behind["id"])
    assert way["points"][0]["path"] in ("edge", "beyond")
    # The line of sight over that hill: 20 km x tan 5 degrees, the curve and the antenna.
    clear = 505 + 20_000 * math.tan(math.radians(5)) + 1000 * 400 / (2 * KR_KM)
    assert way["points"][0]["clear_m"] == pytest.approx(clear, abs=2)
    eng.close()


def test_burst_and_the_way_down():
    up = climb(60)
    _, top = up[-1]
    down = [
        line(START + 3600 + 10 * k, 20 + k / 20, top["alt"] - 150 * k, heard=3610 + 10 * k,
             sent=3610 + 10 * k)
        for k in range(1, 120)
    ]  # fmt: skip
    store = Store(":memory:")
    fill(store, up + down)
    eng = engine(store)
    [f] = told(eng)["flights"]
    assert f["burst"] and f["top_m"] == 19_000
    assert f["down"]["alt"] == 19_000 - 150 * 119 and f["down"]["km"] == pytest.approx(26, abs=0.2)
    eng.close()


def test_lines_of_an_older_version_have_no_share():
    store = Store(":memory:")
    fill(store, [(ts, {k: v for k, v in d.items() if "frames" not in k}) for ts, d in climb(20)])
    eng = engine(store)
    out = told(eng)
    assert out["uncounted"] == 1 and out["elevation"] == []
    assert out["verdict"]["sent"] == 0 and out["verdict"]["sure"] is None
    assert len(part(eng).flight(out["flights"][0]["id"])["points"]) == 21
    eng.close()


def test_nothing_heard_and_a_flight_that_is_gone():
    eng = engine(Store(":memory:"))
    out = told(eng)
    assert out["flights"] == [] and out["elevation"] == [] and out["verdict"]["up"] is None
    with pytest.raises(reception.ReceptionError, match="no longer kept"):
        part(eng).flight(3)
    eng.close()


def test_period_radio_and_number_of_flights(monkeypatch):
    store = Store(":memory:")
    fill(store, climb(10, start=START - 20 * DAY, serial="OLD") + climb(10))
    fill(store, climb(10, serial="S1234567"), station="adsb")  # another radio
    eng = engine(store)
    assert len(told(eng)["flights"]) == 3 and len(told(eng, 7)["flights"]) == 2
    assert [f["device"] for f in told(eng, 7, device="nesdr")["flights"]] == ["nesdr"]
    monkeypatch.setattr(reachballoon, "MAX_FLIGHTS", 2)
    eng.history().save(lambda db: part(eng).compact(db, int(NOW // DAY)))
    assert {f["serial"] for f in told(eng)["flights"]} == {"S1234567"}
    eng.close()


# ---------------------------------------------------------------- the words


def bins(**shares):
    """{from: (heard, sent)} as the sums by elevation."""
    out = [[0, 0, 0, 0] for _ in reachballoon.EL_EDGES[1:]]
    for name, (heard, sent) in shares.items():
        out[reachballoon.EL_EDGES.index(int(name[1:]))][:2] = [heard, sent]
    return out


def test_from_where_to_where_it_hears_surely():
    v = reachballoon.verdict(
        bins(_1=(50, 100), _2=(95, 100), _3=(190, 200), _5=(500, 500), _10=(980, 1000),
             _45=(300, 400), _75=(50, 100))
    )  # fmt: skip
    assert v["sure"] == {"from": 2, "to": 20, "share": pytest.approx(1765 / 1800)}
    assert v["weak"] == {"from": 1, "to": 2, "share": 0.5}
    # Above 45 degrees 350 of 500; from 5 to 45 degrees 1480 of 1500.
    assert v["overhead"]["share"] == pytest.approx(0.7) and v["overhead"]["weak"] is True


def test_too_few_frames_say_nothing():
    v = reachballoon.verdict(bins(_10=(99, 99), _60=(20, 90)))
    assert v["sure"] is None and v["best"] is None and v["overhead"]["share"] is None
    v = reachballoon.verdict(bins(_10=(300, 500), _20=(400, 500)))
    assert v["sure"] is None and v["best"] == {"from": 20, "to": 30, "share": 0.8}
    assert reachballoon.verdict(bins())["sent"] == 0


# ---------------------------------------------------------------- the demo


@pytest.fixture(scope="module")
def demo():
    eng = reception.Reception(box(demo=True), clock=lambda: NOW)
    yield eng
    eng.close()


def test_the_demo_has_flights_with_gaps(demo):
    app = FastAPI()

    async def ask(work, *a):
        return work(*a)

    part(demo).routes(app, ask)
    c = TestClient(app)
    r = c.get("/api/reception/balloons?days=30")
    out = r.json()
    assert len(r.content) < 20_000 and len(out["flights"]) == 12 and out["demo"]
    # An upright antenna: sure at middle heights, weak overhead.
    assert out["verdict"]["sure"]["share"] > 0.95 and out["verdict"]["overhead"]["weak"]
    first = next(s["id"] for s in demo.history().setups())
    assert len(c.get(f"/api/reception/balloons?days=0&setup={first}").json()["flights"]) == 16
    r = c.get(f"/api/reception/balloon?id={out['flights'][0]['id']}")
    way = r.json()
    assert len(r.content) < 60_000 and way["burst"]
    assert 25_000 < way["top_m"] < 32_000
    shares = [p["heard"] / p["sent"] for p in way["points"][1:] if p["sent"]]
    assert min(shares) < 0.7 and max(shares) == 1.0
    assert c.get("/api/reception/balloon?id=0").status_code == 422
    json.dumps(out)


def test_a_line_from_an_earlier_place_or_without_a_number_is_left_out(demo):
    p = reachballoon.Balloons(demo)
    ts, data = line(START, 10, 2000)
    p.read([Decode(ts, "s", "rtl", "other", "S1", data)], lambda ts: None)
    p.read([Decode(ts, "s", "rtl", "other", "", data)], lambda ts: 1)
    assert not p._changed
