"""Traffic map: positions out of every kind of decode, tracks per layer, the
/map page and its API, satellites, WSPR squares and the demo traffic."""

import dataclasses
import json
import math
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.positions import (
    aprs,
    bearing_deg,
    distance_km,
    locator_of,
    maidenhead,
    position_of,
    valid,
)
from sdrbox.store import Store, parse_direwolf
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import extensions, tracks, trafficmap

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(__file__).resolve().parent / "data"


# -- positions ------------------------------------------------------------


def test_maidenhead_round_trip():
    sq = maidenhead("JN47")
    assert sq["lat"] == 47.5 and sq["lon"] == 9.0
    assert sq["width_deg"] == 2 and sq["height_deg"] == 1
    six = maidenhead("jn47gi")
    assert six["locator"] == "JN47gi"
    assert locator_of(six["lat"], six["lon"]) == "JN47gi"
    assert maidenhead("JN4") is None and maidenhead("ZZ99") is None and maidenhead("") is None
    eight = maidenhead("JN47gi12")
    assert eight["width_deg"] == pytest.approx(2 / 240)


def test_aprs_plain_with_course_speed_altitude():
    p = aprs(
        {
            "src": "X",
            "dst": "APRS",
            "path": ["WIDE1-1"],
            "info": "!4700.00N/00800.00E>090/030Hi /A=001000",
        }
    )
    assert (p["lat"], p["lon"], p["symbol"]) == (47.0, 8.0, "/>")
    assert p["course"] == 90 and p["speed_kmh"] == pytest.approx(55.6)
    assert p["alt_m"] == pytest.approx(304.8)
    assert p["comment"] == "Hi" and p["digipeated"] is False


def test_aprs_south_west_timestamp_and_digipeated():
    p = aprs(
        {"dst": "APRS", "path": ["RELAY*", "WIDE2-1"], "info": "@141200z3352.00S/15112.00W-QTH"}
    )
    assert p["lat"] == pytest.approx(-33.8667, abs=1e-4)
    assert p["lon"] == pytest.approx(-151.2, abs=1e-4)
    assert p["digipeated"] is True


def test_aprs_weather_station_keeps_wind_out_of_course():
    p = aprs({"dst": "APRS", "info": "!4631.08N/00650.59E_220/004g010t041"})
    assert "course" not in p and "comment" not in p and p["symbol"] == "/_"


def test_aprs_ambiguity_takes_the_middle():
    p = aprs({"dst": "APRS", "info": "!4700.  N/00800.  E>"})
    # Two hidden digits: somewhere in 47 00.00 to 47 00.99, so 47 00.50.
    assert p["lat"] == pytest.approx(47 + 0.5 / 60, abs=1e-6) and p["ambiguity"] == 2


def test_aprs_formats_the_old_reader_missed():
    gps = aprs({"dst": "APRS", "info": "$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,,,"})
    assert gps["lat"] == pytest.approx(48.1173, abs=1e-4) and gps["course"] == 84
    grid = aprs({"dst": "APRS", "info": "[JN36bk]"})
    assert (grid["lat"], grid["lon"], grid["locator"]) == (46.4375, 6.125, "JN36bk")
    third = aprs(
        {
            "src": "HB9GW",
            "dst": "APRS",
            "path": ["WIDE2-1*"],
            "info": "}W1AW>APRS,TCPIP,HB9GW*:!4903.50N/07201.75W-",
        }
    )
    assert third["ident"] == "W1AW" and third["digipeated"] is True
    net = aprs({"dst": "APRS", "path": ["TCPIP*", "qAC", "T2"], "info": "!4700.00N/00800.00E>"})
    assert net["digipeated"] is False  # an APRS-IS hop is not a digipeater
    phg = aprs({"dst": "APRS", "info": "!4700.00N/00800.00E#PHG5132 Digi"})
    assert phg["comment"] == "Digi"


def test_aprs_object_and_item():
    obj = aprs({"dst": "APRS", "info": ";LEADER   *092345z4903.50N/07201.75W>088/036"})
    assert obj["object"] == "LEADER" and obj["course"] == 88
    assert obj["lat"] == pytest.approx(49.0583, abs=1e-3)
    item = aprs({"dst": "APRS", "info": ")AID #2!4903.50N/07201.75WA"})
    assert item["object"] == "AID #2"


def test_aprs_compressed_and_mic_e_match_sdrdsp_encoder():
    sys.path.insert(0, str(ROOT))
    enc = pytest.importorskip("sdrdsp.inventions.aprs")
    body = enc.enc_compressed(46.5, 7.25, "/O", alt_ft=12000)
    c = aprs({"dst": "APRS", "info": "!" + body})
    assert c["lat"] == pytest.approx(46.5, abs=1e-4) and c["lon"] == pytest.approx(7.25, abs=1e-4)
    assert c["alt_m"] == pytest.approx(12000 * 0.3048, rel=0.01)
    dest, info = enc.enc_mic_e(46.95, 7.45, 40, 123)
    m = aprs({"dst": dest, "info": info})
    assert m["lat"] == pytest.approx(46.95, abs=1e-3) and m["lon"] == pytest.approx(7.45, abs=1e-3)
    assert m["course"] == 123 and m["speed_kmh"] == pytest.approx(40 * 1.852, abs=0.1)


def test_aprs_without_position_and_store_fallback():
    assert aprs({"dst": "APRS", "info": ">status only"}) is None
    assert aprs({"dst": "APRS", "info": ":BLN1     :hello"}) is None
    # Direwolf lines the store parsed already carry lat/lon: used when the info is odd.
    frame = parse_direwolf("[0.3] HB9XYZ-9>APRS,WIDE1-1:!4700.00N/00800.00E>")
    assert position_of("aprs", frame)["lat"] == 47.0
    assert aprs({"dst": "APRS", "info": "T#005,199", "lat": 46.0, "lon": 7.0})["lon"] == 7.0


def test_adsb_ais_and_generic():
    a = position_of(
        "adsb",
        {"hex": "4b1805", "lat": 47.5, "lon": 8.6, "alt_baro": 37000, "gs": 450, "track": 271.4},
    )
    assert (
        a["alt_m"] == round(37000 * 0.3048)
        and a["speed_kmh"] == round(450 * 1.852)
        and a["course"] == 271
    )
    g = position_of("adsb", {"hex": "x", "lat": 47.5, "lon": 8.6, "alt_baro": "ground"})
    assert g["ground"] is True and "alt_m" not in g
    assert position_of("adsb", {"hex": "x"}) is None
    s = position_of(
        "ais", {"mmsi": 1, "lat": 46.4, "lon": 6.5, "speed": 7.5, "heading": 511, "course": 88}
    )
    assert s["course"] == 88 and s["speed_kmh"] == pytest.approx(13.9)
    assert position_of("ais", {"mmsi": 1, "lat": 91, "lon": 181}) is None
    assert position_of("ism", {"model": "X", "temperature_C": 3}) is None
    assert position_of("ism", {"model": "GPS", "latitude": 46.1, "longitude": 7.1})["lat"] == 46.1
    sonde = position_of("other", {"serial": "S1", "lat": 47, "lon": 8, "alt": 12000.4})
    assert sonde["alt_m"] == 12000.4
    assert position_of("other", {"lat": 0, "lon": 0}) is None
    assert position_of("aprs", "not a dict") is None


def test_valid_and_geometry():
    assert not valid(None, 1) and not valid(95, 0) and not valid(0.0, 0.0)
    assert valid(-33.9, 151.2)
    assert distance_km((47.0, 8.0), (48.0, 8.0)) == pytest.approx(111.2, abs=0.2)
    assert bearing_deg((47.0, 8.0), (47.0, 9.0)) == pytest.approx(90, abs=0.5)


# -- tracks ---------------------------------------------------------------


def _row(t, kind, ident, data, station="s1", label=None):
    return {
        "time": t,
        "kind": kind,
        "ident": ident,
        "label": label,
        "station": station,
        "data": data,
    }


def test_tracks_group_thin_and_measure():
    rows = [
        _row(
            10,
            "adsb",
            "abc",
            {"hex": "abc", "lat": 47.0, "lon": 8.0, "alt_baro": 1000},
            label="SWR1",
        ),
        _row(20, "adsb", "abc", {"hex": "abc", "lat": 47.0, "lon": 8.0, "alt_baro": 1100}),
        _row(
            30,
            "adsb",
            "abc",
            {"hex": "abc", "lat": 47.1, "lon": 8.1, "alt_baro": 1200},
            station="s2",
        ),
        _row(15, "aprs", "HB9A", {"dst": "APRS", "info": ";OBJ      *092345z4700.00N/00800.00E>"}),
        _row(16, "aprs", "HB9A", {"dst": "APRS", "info": "!4701.00N/00801.00E>"}),
        _row(17, "ism", "1", {"model": "Acurite", "temperature_C": 3}),  # no position: left out
        _row(18, "acars", "HBJXA", {"tail": "HB-JXA", "lat": 46.0, "lon": 6.0}),
    ]
    out = trafficmap.build_tracks(rows, home=(47.0, 8.0))
    (ac,) = out["adsb"]
    assert [p[0] for p in ac["points"]] == [20, 30]  # repeat of the same spot merged
    assert ac["stations"] == ["s1", "s2"] and ac["count"] == 3 and ac["label"] == "SWR1"
    assert ac["km"] == pytest.approx(13.6, abs=0.3)
    ids = {t["id"] for t in out["aprs"]}
    assert ids == {"aprs:obj:OBJ", "aprs:HB9A"}
    obj = next(t for t in out["aprs"] if t["id"] == "aprs:obj:OBJ")
    assert obj["sender"] == "HB9A" and obj["ident"] == "OBJ"
    assert "ism" not in out and out["other"][0]["kind"] == "acars"


def test_killed_objects_leave_the_map_and_third_party_senders_get_their_own_track():
    obj = ";OBJ      {}092345z4700.00N/00800.00E>"
    rows = [
        _row(10, "aprs", "HB9A", {"dst": "APRS", "info": obj.format("*")}),
        _row(11, "aprs", "HB9A", {"dst": "APRS", "info": ";KEEP     *092345z4701.00N/00801.00E>"}),
        _row(20, "aprs", "HB9A", {"dst": "APRS", "info": obj.format("_")}),
        _row(
            21,
            "aprs",
            "HB9GW",
            {"src": "HB9GW", "dst": "APRS", "info": "}W1AW>APRS,TCPIP,HB9GW*:!4702.00N/00802.00E-"},
        ),
    ]
    out = trafficmap.build_tracks(rows)
    assert {t["id"] for t in out["aprs"]} == {"aprs:obj:KEEP", "aprs:W1AW"}
    gw = next(t for t in out["aprs"] if t["id"] == "aprs:W1AW")
    assert gw["ident"] == "W1AW" and gw["sender"] == "HB9GW"


def test_focus_keys_distinguish_senders_on_the_same_layer():
    rows = [
        _row(10, "acars", "ABC", {"lat": 46.0, "lon": 6.0}),
        _row(15, "other", "ABC", {"lat": 47.0, "lon": 7.0}),
    ]
    other = trafficmap.build_tracks(rows)["other"]
    assert [(t["id"], t["count"]) for t in other] == [("other:ABC", 1), ("acars:ABC", 1)]


def test_aprs_feed_positions_link_to_their_owners_and_stay_off_the_gateway_path():
    live = tracks.Live()
    rows = []
    for ts, (info, owner) in enumerate(
        [
            ("!4700.00N/00800.00E-", "HB9GW"),
            ("}W1AW>APRS,TCPIP,HB9GW*:!4702.00N/00802.00E-", "W1AW"),
            (";KEEP     *092345z4701.00N/00801.00E>", "obj:KEEP"),
        ],
        start=1,
    ):
        data = {"src": "HB9GW", "dst": "APRS", "info": info}
        meta = live.add("radio", ts, data, "direwolf")
        assert meta["ident"] == "HB9GW"
        assert meta["pos"].get("ident", meta["ident"]) == owner
        rows.append((ts, "radio", "aprs", "HB9GW", None, data))
    assert tracks.build(rows, now=4)["tracks"][0]["pos"]["time"] == 1
    assert tracks.one(rows, "aprs", "HB9GW", 4, 60)["path"] == [[1, 47.0, 8.0]]


def test_thin_keeps_first_and_last():
    pts = [[i, i * 0.001, 0, None] for i in range(1000)]
    thin = trafficmap._thin(pts, 50)
    assert len(thin) == 50 and thin[0][0] == 0 and thin[-1][0] == 999


def test_live_aircraft_reads_fresh_positions(tmp_path):
    p = tmp_path / "aircraft.json"
    p.write_text(
        json.dumps(
            {
                "now": 1000,
                "aircraft": [
                    {"hex": "~ABC", "lat": 47, "lon": 8, "seen_pos": 2, "flight": "X1  "},
                    {"hex": "old", "lat": 47, "lon": 8, "seen_pos": 300},
                    {"hex": "nopos"},
                ],
            }
        )
    )
    rows = trafficmap.live_aircraft({"adsb": p, "missing": tmp_path / "none.json"}, 1000)
    assert [(r["ident"], r["label"], r["time"]) for r in rows] == [("abc", "X1", 998)]


def test_live_aircraft_ignores_malformed_numeric_fields(tmp_path):
    p = tmp_path / "aircraft.json"
    p.write_text(
        json.dumps(
            {
                "now": "not-a-time",
                "aircraft": [
                    {"hex": "bad", "lat": 47, "seen_pos": "not-a-number"},
                    {"hex": "negative", "lat": 47, "seen_pos": -1},
                    {"hex": "infinite", "lat": 47, "seen_pos": "Infinity"},
                    {"hex": "fresh", "lat": 47, "seen_pos": 2},
                ],
            }
        )
    )

    rows = trafficmap.live_aircraft({"adsb": p}, 1000)

    assert [(row["ident"], row["time"]) for row in rows] == [("fresh", 998)]


# -- satellites -----------------------------------------------------------

ISS = (
    "ISS (ZARYA)",
    "1 25544U 98067A   26349.50000000  .00016717  00000-0  30000-3 0  9990",
    "2 25544  51.6400 120.0000 0003000  90.0000 270.0000 15.50000000400000",
)


def test_satellite_subpoint_and_footprint():
    from sdrbox.satpass import Orbit

    orb = Orbit.from_tle(*ISS)
    view = trafficmap.satellite_view(
        {"ISS": orb}, datetime(2026, 12, 15, 12, tzinfo=UTC).timestamp(), (47.0, 8.0)
    )
    (s,) = view
    assert 380 < s["alt_km"] < 450
    assert abs(s["lat"]) <= 52
    assert 2000 < s["footprint_km"] < 2500
    assert len(s["track"]) == 61 and isinstance(s["visible"], bool)
    assert trafficmap.footprint_km(0) == 0 and trafficmap.footprint_km(
        800, 10
    ) < trafficmap.footprint_km(800)

    class Broken:
        def teme(self, when):
            raise RuntimeError("decayed")

    assert trafficmap.satellite_view({"X": Broken()}, 0)[0]["error"] == "decayed"


# -- the feature ----------------------------------------------------------


@pytest.fixture
def box(example_config_path, tmp_path):
    sys.path.insert(0, str(ROOT))
    conf = cfg.load(example_config_path)
    conf = dataclasses.replace(
        conf, sections={**conf.sections, "location": {"lat": 47.0, "lon": 8.0}}
    )
    m = Manager(
        conf,
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=False, data_dir=tmp_path / "data", location=(47.0, 8.0)),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    m.message_store = Store(tmp_path / "messages.db")
    (tmp_path / "wspr.txt").write_text(
        datetime.fromtimestamp(time.time() - 300, UTC).strftime("%y%m%d %H%M")
        + "  -12  0.2   14.097104  0  K1ABC FN42 37\n"
    )
    args = SimpleNamespace(wspr_log=str(tmp_path / "wspr.txt"), ft8_log=str(tmp_path / "ALL.TXT"))
    ext = trafficmap.make_extension(args, conf, m)
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as c:
        c.manager, c.ext = m, ext
        yield c
        m.shutdown()


def test_feature_is_registered():
    assert "sdrbox.trafficmap" in extensions.FEATURES


def test_page_and_traffic(box):
    assert "sdrbox · Map" in box.get("/map").text
    st = box.manager.message_store
    now = time.time()
    st.add(
        "aprs",
        {"src": "HB9XYZ-9", "dst": "APRS", "path": [], "info": "!4700.00N/00800.00E>"},
        now - 100,
        "direwolf",
    )
    st.add(
        "aprs",
        {"src": "HB9XYZ-9", "dst": "APRS", "path": [], "info": "!4701.00N/00801.00E>"},
        now - 50,
        "direwolf",
    )
    st.add("ais", {"mmsi": 269000001, "lat": 46.4, "lon": 6.5}, now - 30, "ais-catcher")
    st.add(
        "ais", {"mmsi": 269000002, "lat": 46.4, "lon": 6.5}, now - 7200, "ais-catcher"
    )  # outside
    st.add("pager", {"address": 1, "message": "x"}, now - 10, "multimon")
    res = box.get("/api/map/traffic", params={"window": 3600}).json()
    assert res["home"] == {"lat": 47.0, "lon": 8.0} and res["demo"] is False
    (car,) = res["layers"]["aprs"]
    assert car["ident"] == "HB9XYZ-9" and len(car["points"]) == 2
    assert [s["ident"] for s in res["layers"]["ais"]] == ["269000001"]
    (spot,) = res["layers"]["wspr"]
    assert spot["call"] == "K1ABC" and spot["locator"] == "FN42" and spot["km"] > 5000
    only = box.get("/api/map/traffic", params={"layers": "ais,bogus"}).json()
    assert set(only["layers"]) == {"ais"}
    past = box.get("/api/map/traffic", params={"window": 3600, "until": now - 3600}).json()
    assert [s["ident"] for s in past["layers"]["ais"]] == ["269000002"]


def test_live_map_includes_same_tick_but_history_is_half_open(box, monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(trafficmap, "time", SimpleNamespace(time=lambda: now))
    store = box.manager.message_store
    for i, ts in enumerate((now - 60, now, math.nextafter(now, math.inf)), 1):
        store.add("ais", {"mmsi": i, "lat": 46.4, "lon": 6.5}, ts, "ais-catcher")

    def tracks(**params):
        response = box.get("/api/map/traffic", params={"layers": "ais", "window": 60, **params})
        result = response.json()
        assert result["until"] == now and result["since"] == now - 60
        return {int(track["ident"]) for track in result["layers"]["ais"]}

    assert tracks() == {1, 2}
    assert tracks(until=now) == {1}


def test_window_is_clamped_and_busy_window_noted(box, monkeypatch):
    monkeypatch.setattr(trafficmap, "MAX_ROWS", 2)
    st = box.manager.message_store
    for i in range(4):
        st.add("ais", {"mmsi": i + 1, "lat": 46.4, "lon": 6.5}, time.time() - i, "ais-catcher")
    res = box.get("/api/map/traffic", params={"window": 10**9, "layers": "ais"}).json()
    assert res["window"] == trafficmap.MAX_WINDOW_S
    assert res["truncated"] and "only the newest 2 of 4" in res["notes"][0]


def test_places_from_the_other_boxes_of_the_fleet(box):
    now = time.time()
    st = box.manager.message_store
    st.add("sea", {"mmsi": 269000001, "lat": 46.4, "lon": 6.5}, now - 300, "ais-catcher")

    def heard(kind, ident, age, station="attic: rtl", **pos):
        return {"time": now - age, "station": station, "box": "attic", "kind": kind,
                "ident": ident, "label": None, "data": {}, "pos": {"lat": 46.5, "lon": 6.6, **pos}}  # fmt: skip

    rows = [
        heard("ais", "269000001", 20, course=90),
        heard("aprs", "N0CALL", 30, object="FAIR", comment="come"),
        heard("adsb", "4b1805", 5, alt_m=900),
        heard("ais", "269000009", 1800),
    ]
    box.manager.fleet = SimpleNamespace(places=lambda: list(rows), others=lambda: True)
    # Only when the map asks for them: every question costs the other boxes something.
    alone = box.get("/api/map/traffic").json()
    assert alone["extras"]["fleet"] is True and "adsb" in alone["layers"]
    assert alone["layers"]["adsb"] == [] and len(alone["layers"]["ais"]) == 1
    res = box.get("/api/map/traffic", params={"boxes": True, "window": 900}).json()
    (ship,) = res["layers"]["ais"]  # heard here and there: one ship, at the newer place
    assert [p[1] for p in ship["points"]] == [46.4, 46.5] and ship["course"] == 90
    assert ship["stations"] == ["sea", "attic: rtl"] and ship["boxes"] == ["attic"]
    (fair,) = res["layers"]["aprs"]
    assert (fair["id"], fair["ident"], fair["label"]) == ("aprs:obj:FAIR", "FAIR", "come")
    assert res["layers"]["adsb"][0]["km"] > 0
    only = box.get("/api/map/traffic", params={"boxes": True, "layers": "ais"}).json()
    assert set(only["layers"]) == {"ais"}
    # A look back in time has no places from elsewhere: they are not stored here.
    past = box.get("/api/map/traffic", params={"boxes": True, "until": now - 10}).json()
    assert past["layers"]["adsb"] == [] and past["layers"]["aprs"] == []
    box.manager.fleet = None
    assert box.get("/api/map/traffic", params={"boxes": True}).json()["extras"]["fleet"] is False


def test_no_store_says_so(box):
    box.manager.message_store = None
    res = box.get("/api/map/traffic").json()
    assert "message store is off" in res["notes"][0]


def test_live_aircraft_from_adsb_stations(box, monkeypatch):
    path = Path(box.manager.settings.data_dir) / "live.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "now": time.time(),
                "aircraft": [{"hex": "4b1805", "lat": 47.3, "lon": 8.4, "seen_pos": 1}],
            }
        )
    )
    monkeypatch.setattr("sdrbox.trafficmap.adsb_paths", lambda manager: {"adsb": path})
    res = box.get("/api/map/traffic", params={"layers": "adsb"}).json()
    assert res["layers"]["adsb"][0]["ident"] == "4b1805"
    monkeypatch.undo()
    paths = trafficmap.adsb_paths(box.manager)
    assert all(p.name == "aircraft.json" for p in paths.values())


def test_satellites_endpoint(box):
    from sdrbox.satpass import Orbit

    box.ext.orbits = {"ISS": Orbit.from_tle(*ISS)}
    res = box.get("/api/map/satellites").json()
    assert res["satellites"][0]["name"] == "ISS" and "ISS" in res["wanted"]


def test_orbits_are_fetched_in_the_background(box, monkeypatch):
    from sdrbox import scheduler

    asked = []

    class Src:
        errors = ("one failed",)

        def orbits(self, names):
            asked.append(names)
            return {}

    monkeypatch.setattr(scheduler, "element_source", lambda config: Src())
    box.ext._refresh_orbits()
    assert "ISS" in asked[0] and box.ext.sat_errors == ["one failed"]


def test_demo_traffic_moves(example_config_path, tmp_path):
    sys.path.insert(0, str(ROOT))
    conf = cfg.load(example_config_path)
    m = Manager(conf, SimulatedBackend(DEMO_DEVICES), Settings(demo=True, data_dir=tmp_path))
    ext = trafficmap.make_extension(SimpleNamespace(), conf, m)
    res = ext.traffic(3600, None, set(trafficmap.LAYERS))
    assert res["demo"] and res["home"] == {"lat": 47.37, "lon": 8.54}
    layers = res["layers"]
    assert {t["ident"] for t in layers["aprs"]} >= {"HB9DMO-9", "HB9BAL-11"}
    car = next(t for t in layers["aprs"] if t["ident"] == "HB9DMO-9")
    assert len(car["points"]) > 30 and car["speed_kmh"] > 0
    balloon = next(t for t in layers["aprs"] if t["ident"] == "HB9BAL-11")
    assert balloon["digipeated"] and balloon["points"][-1][3] > balloon["points"][0][3]
    assert len(layers["adsb"]) == 3 and len(layers["ais"]) == 2
    assert layers["ism"] and layers["other"] and layers["wspr"] and layers["ft8"]
    for t in layers["aprs"] + layers["adsb"]:
        for _, lat, lon, _alt in t["points"]:
            assert math.dist((lat, lon), (47.37, 8.54)) < 3


@pytest.mark.parametrize(
    ("message", "sender"),
    [
        ("CQ HB9XYZ JN47", ("HB9XYZ", "JN47")),
        ("CQ DX K1ABC FN42", ("K1ABC", "FN42")),
        ("CQ POTA W1AW/4 EM73", ("W1AW/4", "EM73")),
        ("HB9XYZ K1ABC FN42", ("K1ABC", "FN42")),  # the second call is the sender
        ("K1ABC W9XYZ R EN37", ("W9XYZ", "EN37")),  # contest: roger and locator
        ("CQ K1ABC FN42                       a1", ("K1ABC", "FN42")),  # decoder's remarks
        ("CQ K1ABC FN42                     ? a2", ("K1ABC", "FN42")),
        ("HB9XYZ <PJ4/K1ABC> FK52", ("PJ4/K1ABC", "FK52")),
        ("<DL1ZZ> <G4ABC/P> R 570007 IO91NP", ("G4ABC/P", "IO91")),  # European VHF contest
        ("<...> <G4ABC/P> 570007 IO91NP", ("G4ABC/P", "IO91")),
        ("<DL1ZZ> <...> R 570007 IO91NP", None),
        ("K1ABC W9XYZ R 6A WI", None),
        ("TU; W9XYZ K1ABC R 579 MA", None),
        ("CQ R FN42", None),
        ("HB9XYZ K1ABC RR73", None),  # looks like a locator in the Arctic, means "bye"
        ("HB9XYZ K1ABC -12", None),
        ("HB9XYZ <...> FN42", None),  # a call the decoder does not know
        ("CQ K1ABC", None),
        ("TNX BOB 73 GL", None),
        ("FN42", None),
        ("", None),
    ],
)
def test_ft8_message_tells_who_sent_it_and_from_where(message, sender):
    assert trafficmap.ft8_sender(message) == sender


FT8_LOG = """\
261225_120000    14.074 Rx FT8    -12  0.3 1234 CQ K1ABC FN42
261225_120015    14.074 Tx FT8      0  0.0 1500 K1ABC HB9XYZ JN47
261225_120015    14.074 Rx FT8     -9  0.1 1234 HB9XYZ K1ABC FN42
261225_120030    14.074 Rx FT8     +3  0.2  900 CQ DL1ZZ JO62
261225_120037     7.047 Rx FT4     -7  0.2 2100 CQ DL1ZZ JO62
261225_120045    14.074 Rx FT8    -15  0.2 1000 HB9XYZ K1ABC RR73
261225_120100    14.074 Rx JT65   -15  0.2 1000 CQ K1ABC FN42
261399_120100    14.074 Rx FT8    -15  0.2 1000 CQ K1ABC FN42
261225_120100    14.074 Rx FT8
2026-12-25 12:00  14.074 MHz  FT8
"""


def test_ft8_spots_from_the_log_of_wsjtx():
    noon = datetime(2026, 12, 25, 12, tzinfo=UTC).timestamp()
    spots = trafficmap.ft8_spots(FT8_LOG.splitlines(), noon, noon + 3600)
    assert [(s["call"], s["locator"], s["mode"], s["band"], s["snr"]) for s in spots] == [
        ("K1ABC", "FN42", "FT8", "20m", -9),  # its newest, not one square per message
        ("DL1ZZ", "JO62", "FT8", "20m", 3),
        ("DL1ZZ", "JO62", "FT4", "40m", -7),
    ]
    assert spots[0]["time"] == noon + 15
    assert (spots[0]["lat"], spots[0]["lon"]) == (42.5, -71.0)
    assert trafficmap.ft8_spots(FT8_LOG.splitlines(), noon + 60, noon + 3600) == []


def test_logs_that_the_real_wsjtx_wrote():
    # Its own simulators, made-up calls: scripts/ci/wsjtx_log.py made them the same way.
    def stations(name):
        lines = (DATA / "wsjtx" / name).read_text().splitlines()
        assert all(map(trafficmap.ft8_time, lines))
        spots = trafficmap.ft8_spots(lines, 0, 4e9)
        return {(s["mode"], s["call"], s["locator"]) for s in spots}

    assert stations("ALL-2.7.0-rc3.TXT") == {
        ("FT8", "K1ABC", "FN42"),
        ("FT8", "G4ABC/P", "IO91"),
        ("FT8", "PA3XYZ", "JO22"),
        ("FT8", "DL1ZZ", "JO62"),
        ("FT8", "W9XYZ", "EN37"),
        ("FT8", "JA1XYZ", "PM95"),
        ("FT8", "HB9XYZ", "JN47"),
        ("FT8", "VK3ABC", "QF22"),
        ("FT8", "ZL2ABC/R", "RF80"),
        ("FT4", "K1ABC", "FN42"),
        ("FT4", "OE1ZZZ", "JN88"),
        ("FT4", "HB9XYZ", "JN47"),
        ("FT4", "W9XYZ", "EN37"),
    }
    # Version 3 listening for a SuperFox calls the mode FT8_SH.
    assert stations("ALL-3.0.0-rc1.TXT") == {
        ("FT8", "K1ABC", "FN42"),
        ("FT8", "HB9XYZ", "JN47"),
        ("FT8", "VK3ABC", "QF22"),
    }


def test_ft8_log_columns_may_touch():
    # "%10.3f" after the time leaves no space for the 122 GHz band.
    line = "261226_120000122250.174 Rx FT8    -12  0.3 1234 CQ K1ABC FN42"
    (spot,) = trafficmap.ft8_spots([line], 0, 4e9)
    assert spot["mhz"] == 122250.174 and spot["band"] == "other"


def test_ft8_spots_stay_where_they_were_for_a_replay():
    # The same station an hour later is a second spot, or it would be missing
    # from the map while the slider is before its newest message.
    lines = [
        f"261225_{hour}0000    14.074 Rx FT8    -12  0.3 1234 CQ K1ABC FN42" for hour in (12, 13)
    ]
    assert len(trafficmap.ft8_spots(lines, 0, 2e9)) == 2


def test_ft8_log_may_be_the_folder_of_wsjtx(tmp_path):
    # WSJT-X can start a new file every month or year; ALL_WSPR.TXT is beside them.
    names = ("2026-12-ALL.TXT", "2026-11-ALL.TXT", "ALL.TXT", "ALL_WSPR.TXT")
    for age, name in enumerate(names):
        (tmp_path / name).write_text("x")
        os.utime(tmp_path / name, (1e9 - age, 1e9 - age))
    os.utime(tmp_path / "ALL_WSPR.TXT", (2e9, 2e9))
    assert trafficmap.ft8_files(tmp_path) == [tmp_path / name for name in names[:2]]
    assert trafficmap.ft8_files(tmp_path / "ALL.TXT") == [tmp_path / "ALL.TXT"]
    assert trafficmap.ft8_files(tmp_path / "none") == [tmp_path / "none"]


def ft8_line(ago: float, message: str) -> str:
    stamp = datetime.fromtimestamp(time.time() - ago, UTC).strftime("%y%m%d_%H%M%S")
    return f"{stamp}    14.074 Rx FT8    -12  0.3 1234 {message}\n"


def test_a_new_month_keeps_the_stations_of_the_hour_before(tmp_path):
    folder = tmp_path / "wsjtx"
    folder.mkdir()
    old, new = folder / "2026-11-ALL.TXT", folder / "2026-12-ALL.TXT"
    old.write_text(ft8_line(9000, "CQ W9XYZ EN37") + ft8_line(1200, "CQ K1ABC FN42"))
    os.utime(old, (1e9, 1e9))
    new.write_text(ft8_line(300, "CQ DL1ZZ JO62"))
    args = SimpleNamespace(wspr_log=str(tmp_path / "wspr.txt"), ft8_log=str(folder))
    ext = trafficmap.make_extension(args, None, SimpleNamespace())
    res = ext.traffic(3600, None, {"ft8"})
    assert [s["call"] for s in res["layers"]["ft8"]] == ["K1ABC", "DL1ZZ"]
    assert not any("FT8" in note for note in res["notes"])
    res = ext.traffic(600, None, {"ft8"})  # nothing of the old file is needed
    assert [s["call"] for s in res["layers"]["ft8"]] == ["DL1ZZ"]


@pytest.mark.parametrize(
    "text",
    [
        # WSJT-X 1, and JTDX, whose lines name neither the band nor the mode.
        "2016-Dec-25 12:00  14.078 MHz  JT9\n1200 -12  0.3 1234 @ CQ K1ABC FN42\n",
        "20261225_120000  14.074 MHz  FT8\n20261225_120000 -12  0.3 1234 ~ CQ K1ABC FN42\n",
    ],
)
def test_a_log_in_another_format_is_said(tmp_path, text):
    log = tmp_path / "ALL.TXT"
    log.write_text(text)
    args = SimpleNamespace(wspr_log=str(tmp_path / "wspr.txt"), ft8_log=str(log))
    ext = trafficmap.make_extension(args, None, SimpleNamespace())
    res = ext.traffic(3600, None, {"ft8"})
    assert res["layers"]["ft8"] == [] and "ALL.TXT is not written as WSJT-X" in res["notes"][-1]
    log.write_text("261225_120000    14.074 Tx FT8      0  0.0 1500 CQ HB9XYZ JN47\n")
    assert not any("WSJT-X" in n for n in ext.traffic(3600, None, {"ft8"})["notes"])


def test_ft8_layer(box, tmp_path):
    stamp = datetime.fromtimestamp(time.time() - 300, UTC).strftime("%y%m%d_%H%M%S")
    log = tmp_path / "ALL.TXT"
    log.write_text(f"{stamp}    14.074 Rx FT8    -12  0.3 1234 CQ K1ABC FN42\n")
    (spot,) = box.get("/api/map/traffic").json()["layers"]["ft8"]
    assert spot["call"] == "K1ABC" and spot["mode"] == "FT8" and spot["km"] > 5000
    only = box.get("/api/map/traffic", params={"layers": "ft8"}).json()
    assert set(only["layers"]) == {"ft8"} and only["notes"] == []
    # A full log reaches back less far than the window: said, not hidden.
    line = f"{stamp}    14.074 Rx FT8    -12  0.3 1234 HB9XYZ K1ABC -10\n"
    log.write_text(line * 25_000)
    res = box.get("/api/map/traffic", params={"layers": "ft8"}).json()
    assert res["layers"]["ft8"] == [] and "FT8" in res["notes"][0]


def test_a_huge_ft8_log_is_read_from_its_end_only(tmp_path):
    from sdrbox.radiolog import TAIL_BYTES, tail_lines

    log = tmp_path / "ALL.TXT"
    lines = "".join(
        f"261225_12{m:02}{s:02}    14.074 Rx FT8    -12  0.3 {500 + k} CQ K{k}ABC FN42\n"
        for m in range(60)
        for s in (0, 15, 30, 45)
        for k in range(9)
    )
    with log.open("wb") as fh:
        fh.seek(150_000_000)  # years of messages; a hole takes no space
        fh.write(b"\n" + lines.encode())
    got = tail_lines(log)
    assert sum(map(len, got)) <= TAIL_BYTES and got[-1].endswith("CQ K8ABC FN42")
    noon = datetime(2026, 12, 25, 12, tzinfo=UTC).timestamp()
    spots = trafficmap.ft8_spots(got, noon, noon + 3600)
    assert len(spots) == 9 * 4  # nine stations, one spot a quarter of an hour


def test_wspr_without_sdrdsp_reads_the_same_spots():
    sys.path.insert(0, str(ROOT))
    full = pytest.importorskip("sdrdsp.inventions.wspr")
    lines = [
        "261214 0102  -12  0.2   14.097104  0  K1ABC FN42 37",
        "261214 0104  -25  0.1    7.040123  0  DL1XY JO62 23",
        "261214 0106  -25  0.1    7.040123  0  <...> JO62QM 23",  # a call not heard yet
        "garbage line",
        # What the real wsprd wrote, of a compound call too.
        *(DATA / "wsjtx/ALL_WSPR.TXT").read_text().splitlines(),
        *trafficmap._demo_wspr(time.time()),
    ]
    a = trafficmap.wspr_spots(lines, 0, 2e9, full)
    b = trafficmap.wspr_spots(lines, 0, 2e9, trafficmap.WsprLite)
    assert len(a) == 34 and a == b
    assert [(s["call"], s["locator"]) for s in a[2:4]] == [
        ("K1ABC", "FN42"),
        ("PJ4/K1ABC", "FK52ud"),
    ]
    assert trafficmap.WsprLite.parse_all_wspr("261214 0102 -12 0.2 14.0971 0 K1ABC") is None
