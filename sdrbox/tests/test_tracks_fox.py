"""Tracks (senders over time, links between them), the live feed's details and the fox hunt."""

import json
import math
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.config import Config, DeviceSpec, Station
from sdrbox.store import Store

from sdrbox import foxhunt, tracks


def _rows(store, since=0):
    return tracks._rows(store, tracks.KINDS, since, 100_000)


def _store(tmp_path, items):
    s = Store(tmp_path / "m.db")
    for ts, station, decoder, data in items:
        s.add(station, data, ts, decoder)
    return s


def test_level_and_frequency_from_decoder_output():
    assert tracks.level_of({"rssi": -18.44}) == {"value": -18.4, "unit": "dBFS"}
    assert tracks.level_of({"level": -21.4, "snr": 9}) == {"value": -21.4, "unit": "dB", "snr": 9.0}
    assert tracks.level_of({"rssi": True}) is None
    assert tracks.level_of({"audio_level": 47}) == {"value": 47.0, "unit": "audio"}  # Dire Wolf
    assert tracks.level_of({"level_db": -12.34}) == {"value": -12.3, "unit": "dBFS"}  # sdrdsp
    assert tracks.level_of({"temperature_C": 3}) is None
    assert tracks.freq_of({"freq": 433.92}) == pytest.approx(433.92e6)
    assert tracks.freq_of({"freq": 131725000}) == 131725000
    assert tracks.freq_of({}) is None


def test_live_counts_seen_new_back_and_other_stations():
    live = tracks.Live(lambda st: {"adsb1": "readsb", "adsb2": "dump1090"}.get(st))
    m = live.add(
        "adsb1", 1000.0, {"hex": "4B1805", "flight": "SWR123 ", "rssi": -20.0, "alt_baro": 37000}
    )
    assert m["kind"] == "adsb" and m["ident"] == "4b1805" and m["seen"] == 1
    assert m["level"]["value"] == -20.0
    assert ["alt", "37000 ft"] in m["facts"]
    m = live.add("adsb2", 1010.0, {"hex": "4b1805", "rssi": -12.5})
    assert m["seen"] == 2 and m["also"] == {"adsb1": {"level": -20.0, "last": 1000.0}}
    m = live.add("adsb1", 1010.0 + 4000, {"hex": "4b1805"})
    assert m["back_after_s"] == 4000 and "also" not in m  # adsb2 heard it over 5 min ago
    # a message without a sender is described but not tracked
    assert "seen" not in live.add("x", 1.0, {"note": "hello"})


def test_live_is_bounded():
    live = tracks.Live(max_tracks=3)
    for i in range(10):
        live.add("ism", float(i), {"model": "T", "id": i}, decoder="rtl_433")
    assert len(live) == 3


def test_manager_annotates_the_feed():
    from sdrbox.inventory import SimulatedBackend
    from sdrbox.manager import Manager

    cfg = Config(devices={}, stations={})
    m = Manager(cfg, SimulatedBackend([]))
    m.annotators.append(lambda st, t, d: {"kind": "x"})
    m.annotators.append(lambda st, t, d: 1 / 0)  # a broken one loses nothing
    m.publish("s", {"a": 1}, 5.0)
    assert m.feed[-1]["meta"] == {"kind": "x"} and m.feed[-1]["data"] == {"a": 1}


def test_build_links_flights_operators_radios_and_together(tmp_path):
    t0 = time.time() - 3000
    items = []
    for k in range(5):
        t = t0 + k * 600
        items += [
            (t, "adsb", "readsb", {"hex": "4b1805", "flight": "EZS45KP", "rssi": -20 + k}),
            (t + 1, "adsb-b", "dump1090", {"hex": "4b1805", "flight": "EZS45KP", "rssi": -10}),
            (
                t + 2,
                "acars",
                "acarsdec",
                {"tail": ".HB-JXA", "flight": "EZS45KP", "text": "x", "label": "H1"},
            ),
            (t + 3, "aprs", "direwolf", {"src": "HB9XYZ-9", "dst": "APRS", "info": ">hi"}),
            (t + 4, "aprs", "direwolf", {"src": "HB9XYZ-7", "dst": "APRS", "info": ">hi"}),
            (t + 100, "ism", "rtl_433", {"model": "Bresser-5in1", "id": 7, "temperature_C": 3}),
            (t + 100.5, "ism", "rtl_433", {"model": "Bresser-Rain", "id": 8, "rain_mm": 1}),
            (
                t + 200,
                "ism",
                "rtl_433",
                {"model": "Schrader-TPMS", "id": "A1", "pressure_kPa": 230},
            ),
            (
                t + 200.5,
                "ism",
                "rtl_433",
                {"model": "Schrader-TPMS", "id": "A2", "pressure_kPa": 230},
            ),
        ]
    store = _store(tmp_path, items)
    res = tracks.build(_rows(store))
    by = {(lk["type"], tuple(lk["members"])) for lk in res["links"]}
    assert ("same flight", ("adsb:4b1805", "acars:HB-JXA")) in by
    assert ("same operator", ("aprs:HB9XYZ-7", "aprs:HB9XYZ-9")) in by
    radios = [lk for lk in res["links"] if lk["type"] == "several radios"]
    assert radios[0]["members"] == ["adsb:4b1805"] and radios[0]["best"] == "adsb-b"
    together = {tuple(lk["members"]) for lk in res["links"] if lk["type"] == "together"}
    assert ("ism:7", "ism:8") in together
    assert not any("A1" in "".join(p) for p in together)  # tyre sensors never grouped
    t = next(x for x in res["tracks"] if x["ident"] == "4b1805")
    assert t["count"] == 10 and t["stations"]["adsb-b"]["level"] == -10.0 and t["links"] >= 2
    assert next(x for x in res["tracks"] if x["ident"] == "A1")["tpms"] is True
    assert res["kinds"]["ism"] == 4
    assert [x["ident"] for x in tracks.build(_rows(store), q="hb9xyz")["tracks"]] == [
        "HB9XYZ-7",
        "HB9XYZ-9",
    ]


def test_hunter_catches_matched_to_decodes(tmp_path):
    t = time.time() - 100
    store = _store(
        tmp_path,
        [
            (t, "ism", "rtl_433", {"model": "Nexus-TH", "id": 12, "freq": 433.92}),
            (t + 50, "ism", "rtl_433", {"model": "Far-Off", "id": 13, "freq": 868.3}),
        ],
    )
    catches = [
        {"time": t + 0.4, "freq": 433.95e6, "summary": "OOK"},
        {"time": t + 50.2, "freq": 433.92e6, "summary": "OOK"},  # decode was on 868
        {"time": t + 30, "freq": 433.92e6},
    ]
    res = tracks.build(_rows(store), catches=catches)
    assert [(c["decode"]["ident"], c["dt_s"]) for c in res["catches"]] == [("12", 0.4)]
    assert any(lk["type"] == "burst decoded" for lk in res["links"])


def test_hunter_log_tail_is_bounded_and_skips_malformed_records(tmp_path, monkeypatch):
    hunt_dir = tmp_path / "hunt"
    hunt_dir.mkdir()
    path = hunt_dir / "hunt.jsonl"
    valid_old = json.dumps({"time": 1, "freq": 100, "summary": "old"}).encode()
    valid_new = json.dumps({"time": 2, "freq": 200, "summary": "new"}).encode()
    with path.open("wb") as fh:
        fh.seek(1024 * 1024 * 1024)
        fh.write(
            b"partial record to discard\n"
            + valid_old
            + b"\n\xffinvalid utf8\n[]\n"
            + json.dumps({"time": "bad", "freq": 300}).encode()
            + b"\n"
            + valid_new
            + b"\n"
        )
    monkeypatch.setattr(tracks, "HUNT_LOG_TAIL_BYTES", 256)

    assert tracks.read_catches(hunt_dir) == [
        {"time": 2, "freq": 200, "summary": "new"},
        {"time": 1, "freq": 100, "summary": "old"},
    ]


def test_hunter_log_count_is_capped(tmp_path):
    hunt_dir = tmp_path / "hunt"
    hunt_dir.mkdir()
    path = hunt_dir / "hunt.jsonl"
    path.write_text("".join(json.dumps({"time": n}) + "\n" for n in range(600)))

    catches = tracks.read_catches(hunt_dir, 10_000)

    assert len(catches) == tracks.MAX_CATCHES
    assert catches[0]["time"] == 599
    assert catches[-1]["time"] == 100


def test_one_sender_timeline(tmp_path):
    now = time.time()
    store = _store(
        tmp_path,
        [
            (
                now - 3600 * k,
                "ais",
                "ais",
                {"mmsi": 269000001, "lat": 46.4, "lon": 6.5, "signalpower": -30 + k, "speed": 7.5},
            )
            for k in range(5)
        ],
    )
    res = tracks.one(_rows(store), "ais", "269000001", now, 86400)
    assert sum(res["counts"]) == 5 and len(res["path"]) == 5
    assert [p[1] for p in res["levels"]["ais"]] == [-26.0, -27.0, -28.0, -29.0, -30.0]
    assert ["speed", "7.5 kn"] in res["facts"]


def _iso(t):
    return datetime.fromtimestamp(t, UTC).isoformat().replace("+00:00", "Z")


def _app(tmp_path, monkeypatch, store, catches=(), fixes=()):
    hunt = tmp_path / "data" / "hunt"
    hunt.mkdir(parents=True)
    (hunt / "hunt.jsonl").write_text("".join(json.dumps(c) + "\n" for c in catches))
    log = tmp_path / "fixes.jsonl"
    log.write_text("".join(json.dumps(f) + "\n" for f in fixes))
    st = Station("adsb", "rtl", "decoder", freq=1090_000_000, decoder="readsb")
    cfg = Config(devices={"rtl": DeviceSpec("rtl", {})}, stations={"adsb": st})
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(tmp_path / "nowhere.yaml"))
    manager = SimpleNamespace(
        config=cfg,
        settings=SimpleNamespace(data_dir=tmp_path / "data"),
        message_store=store,
        annotators=[],
        station=lambda n: cfg.stations.get(n),
    )
    app = FastAPI()
    exts = []
    for mod in (tracks, foxhunt):
        ext = mod.make_extension(SimpleNamespace(tdoa_fixes=str(log)), cfg, manager)
        ext.routes(app)
        exts.append(ext)
    return TestClient(app), manager, exts


def test_tracks_api_and_feed_annotation(tmp_path, monkeypatch):
    now = time.time()
    store = _store(
        tmp_path, [(now - 60, "adsb", "readsb", {"hex": "abc123", "flight": "TEST1", "rssi": -9})]
    )
    client, manager, (tr, _fox) = _app(tmp_path, monkeypatch, store)
    tr.attach(manager)
    assert manager.annotators == [tr.annotate]
    meta = tr.annotate("adsb", now, {"hex": "abc123", "rssi": -9.5})
    assert meta["tuned"] == 1090_000_000 and meta["device"] == "rtl" and meta["decoder"] == "readsb"
    r = client.get("/api/tracks?window=1h").json()
    assert r["available"] and r["tracks"][0]["ident"] == "abc123" and r["rows"] == 1
    assert client.get("/api/tracks?window=bad").status_code == 400
    assert client.get("/api/tracks?kind=nope").status_code == 400
    one = client.get("/api/tracks/one?kind=adsb&ident=abc123").json()
    assert one["stations"]["adsb"]["device"] == "rtl" and one["latest"]["label"] == "TEST1"
    assert client.get("/api/tracks/one?kind=adsb&ident=ffffff").status_code == 404


# -- fox hunt --------------------------------------------------------------


def _dest(lat, lon, bearing, metres):
    b = math.radians(bearing)
    return (
        lat + math.degrees(metres * math.cos(b) / foxhunt.EARTH_M),
        lon + math.degrees(metres * math.sin(b) / (foxhunt.EARTH_M * math.cos(math.radians(lat)))),
    )


def test_bearings_cross_at_the_fox():
    from sdrbox import positions

    fox = (47.0, 8.0)
    readings = []
    for start_bearing, dist in ((0, 800), (100, 600), (220, 1200)):
        lat, lon = _dest(*fox, start_bearing, dist)  # a place around the fox
        b = positions.bearing_deg((lat, lon), fox)
        readings.append({"lat": lat, "lon": lon, "bearing": round(b + 1.0, 1), "freq": 145e6})
    est = foxhunt.estimate(readings)
    assert est["ok"] and est["behind"] == 0
    assert positions.distance_km((est["lat"], est["lon"]), fox) * 1000 < 40
    assert est["spread_m"] < 30


def test_a_near_or_better_bearing_counts_for_more():
    from sdrbox import positions

    fox = (47.0, 8.0)

    def metres(est):
        return positions.distance_km((est["lat"], est["lon"]), fox) * 1000

    # Two good bearings from 300 m, and one from 5 km that is 10 degrees off.
    readings = []
    for start, dist, wrong in ((0, 300, 0), (90, 300, 0), (225, 5000, 10)):
        lat, lon = _dest(*fox, start, dist)
        b = positions.bearing_deg((lat, lon), fox) + wrong
        readings.append({"lat": lat, "lon": lon, "bearing": b, "freq": 145e6})
    est = foxhunt.estimate(readings)
    assert metres(est) < 15  # the same weight for each line would be 400 m off
    readings[2]["lat"], readings[2]["lon"] = _dest(*fox, 225, 300)
    even = metres(foxhunt.estimate(readings))
    readings[2]["accuracy"] = 30
    assert metres(foxhunt.estimate(readings)) < even / 3


def test_the_area_the_fox_is_in():
    """The 95 % area holds the fox about that often, for bearings as wrong as they say."""
    import random

    from sdrbox import positions

    rng, fox, inside = random.Random(3), (47.0, 8.0), 0
    for _ in range(300):
        readings = []
        for start in (10, 80, 150, 200):
            lat, lon = _dest(*fox, start, rng.uniform(400, 2000))
            b = positions.bearing_deg((lat, lon), fox) + rng.gauss(0, 5)
            readings.append({"lat": lat, "lon": lon, "bearing": b, "accuracy": 5})
        est = foxhunt.estimate(readings)
        e = est["ellipse"]
        assert e["a_m"] >= e["b_m"] > 0
        dist = 1000 * positions.distance_km((est["lat"], est["lon"]), fox)
        off = math.radians(positions.bearing_deg((est["lat"], est["lon"]), fox) - e["bearing"])
        inside += math.hypot(dist * math.cos(off) / e["a_m"], dist * math.sin(off) / e["b_m"]) <= 1
    assert 270 <= inside <= 297

    # Two bearings from the south, 20 degrees apart: a long area, north to south.
    lines = [
        {"lat": lat, "lon": lon, "bearing": b}
        for b in (-10, 10)
        for lat, lon in [_dest(*fox, 180 + b, 1000)]
    ]
    e = foxhunt.estimate(lines)["ellipse"]
    assert e["a_m"] > 3 * e["b_m"] and min(e["bearing"], 180 - e["bearing"]) < 5


def test_no_fix_from_one_site_or_two_channels():
    first = {"lat": 47, "lon": 8, "bearing": 30, "freq": 145e6}
    second = {**first, "bearing": 120}
    for lat in (47, 47.000001):
        result = foxhunt.estimate([first, {**second, "lat": lat}])
        assert not result["ok"] and "one site" in result["why"] and "lat" not in result
    second["lon"] += 0.01
    mixed = foxhunt.estimate([first, {**second, "freq": 433e6}])
    assert not mixed["ok"] and "different frequencies" in mixed["why"]
    assert foxhunt.estimate([first, second, {"freq": 433e6, "level": -35}])["ok"]


def test_bearings_parallel_behind_and_too_few():
    assert foxhunt.estimate([{"lat": 47, "lon": 8, "bearing": 0}]) is None
    par = [{"lat": 47, "lon": 8, "bearing": 0}, {"lat": 47, "lon": 8.01, "bearing": 1}]
    assert foxhunt.estimate(par)["ok"] is False
    lat, lon = _dest(47, 8, 90, 500)
    back = [{"lat": 47, "lon": 8, "bearing": 270}, {"lat": lat, "lon": lon, "bearing": 0}]
    est = foxhunt.estimate(back)
    assert est["ok"] and est["behind"] == 1 and "point away" in est["why"]


def _toward(fox, start, dist, wrong=0.0, **more):
    from sdrbox import positions

    lat, lon = _dest(*fox, start, dist)
    b = (positions.bearing_deg((lat, lon), fox) + wrong) % 360
    return {"lat": lat, "lon": lon, "bearing": b, "freq": 145e6, **more}


def test_a_bearing_from_a_reflection_is_left_out():
    import random

    from sdrbox import positions

    rng, fox, off, found = random.Random(5), (47.0, 8.0), [], 0
    for _ in range(100):
        readings = [
            _toward(fox, rng.uniform(0, 200), rng.uniform(400, 3000), rng.gauss(0, 8))
            for _ in range(6)
        ]
        bad = rng.randrange(6)
        readings[bad]["bearing"] = (readings[bad]["bearing"] + rng.choice((-90, 70, 180))) % 360
        est = foxhunt.estimate(readings)
        found += est["doubtful"] == [bad]
        off.append(1000 * positions.distance_km((est["lat"], est["lon"]), fox))
    assert found >= 90 and sorted(off)[90] < 600
    assert "1 of the bearings does not fit" in est["why"]
    # The map and the panel mark it by its number in the hunt.
    assert foxhunt.estimate([{"index": 10 + i, **r} for i, r in enumerate(readings)])[
        "doubtful"
    ] == [10 + bad]
    # Two pairs that contradict each other: no majority, so nothing is left out.
    lines = [_toward(fox, b, 1000) for b in (0, 90)]
    lines += [_toward(_dest(*fox, 45, 3000), b, 500) for b in (0, 90)]
    split = foxhunt.estimate(lines)
    assert split["doubtful"] == [] and split["lines"] == 4 and split["why"]


def test_where_the_next_bearing_helps_most():
    fox = (47.0, 8.0)
    # Two bearings from the south: well known from east to west, badly from north to south.
    lines = [_toward(fox, 170, 2000), _toward(fox, 190, 2000)]
    est = foxhunt.estimate(lines)
    to = est["next"]
    assert to["a_m"] < 0.7 * est["ellipse"]["a_m"]
    # So it sends the hunter to the east or to the west of the crossing.
    assert abs(to["lat"] - fox[0]) < 0.001 and 0.008 < abs(to["lon"] - fox[1]) < 0.018
    from sdrbox import positions

    b = positions.bearing_deg((to["lat"], to["lon"]), fox)
    better = foxhunt.estimate([*lines, {"lat": to["lat"], "lon": to["lon"], "bearing": b}])
    assert better["ellipse"]["a_m"] == pytest.approx(to["a_m"], rel=0.05)
    # Bearings from all around leave little to win.
    around = [_toward(fox, b, 300) for b in range(0, 360, 45)]
    assert "next" not in foxhunt.estimate(around)


def test_a_reading_sent_twice_is_kept_once(tmp_path):
    hunts = foxhunt.Hunts(tmp_path)
    mine = {"freq": 145e6, "bearing": 10, "id": "phone-0001", "time": time.time() - 3600}
    first = hunts.add("fox", mine)
    assert hunts.add("fox", {**mine, "bearing": 99}) == first
    assert len(hunts.read("fox")) == 1 and first["time"] == mine["time"]
    hunts.add("fox", {**mine, "id": "phone-0002"})
    assert len(hunts.read("fox")) == 2
    # A phone whose clock is years off does not decide when it was.
    old = hunts.add("fox", {**mine, "id": "phone-0003", "time": 1000.0})
    assert abs(old["time"] - time.time()) < 60
    with pytest.raises(foxhunt.FoxError, match="id"):
        foxhunt.clean({**mine, "id": "../x"})


def test_clean_reading_checks_input():
    r = foxhunt.clean(
        {
            "freq": 145.5e6,
            "level": "-60.04",
            "bearing": 370,
            "lat": 47,
            "lon": 8,
            "where": "phone",
            "x": 1,
        },
        now=5,
    )
    assert r == {
        "time": 5,
        "freq": 145500000,
        "level": -60.0,
        "bearing": 10.0,
        "lat": 47.0,
        "lon": 8.0,
        "where": "phone",
    }
    for bad in (
        {},
        {"freq": "abc"},
        {"freq": 1e6, "lat": 47},
        {"freq": 1e6, "lat": 91, "lon": 0},
        {"freq": 1e6, "level": -45, "bandwidth_hz": 0},
        {"freq": 1e6, "level": -45, "bandwidth_hz": 1_000_001},
        {"freq": float("nan")},
    ):
        with pytest.raises(foxhunt.FoxError):
            foxhunt.clean(bad)
    # A frequency (and the radio) alone is not a reading: nothing to keep.
    with pytest.raises(foxhunt.EmptyReading, match="nothing to mark"):
        foxhunt.clean({"freq": 1e6, "radio": "rtl", "note": ""})
    assert foxhunt.clean({"freq": 1e6, "note": "behind the shed"}, now=1)["note"]


def test_a_reading_keeps_how_sure_its_bearing_is():
    r = foxhunt.clean({"freq": 145e6, "bearing": 359.97, "accuracy": 7.26})
    assert r["bearing"] == 0 and r["accuracy"] == 7.3
    assert "accuracy" not in foxhunt.clean({"freq": 145e6, "level": -50, "accuracy": 7})
    with pytest.raises(foxhunt.FoxError):
        foxhunt.clean({"freq": 145e6, "bearing": 10, "accuracy": 0})


def test_strongest_reading():
    rs = [
        {"level": -70, "floor": -90},
        {"level": -50, "floor": -60},
        {"level": -55, "floor": -85},
        {"freq": 1},
    ]
    assert foxhunt.strongest(rs)["index"] == 2


def test_fox_api_readings_estimate_related_export(tmp_path, monkeypatch):
    now = time.time()
    store = _store(
        tmp_path, [(now - 5, "ism", "rtl_433", {"model": "Remote", "id": 3, "freq": 433.93})]
    )
    catches = [
        {"time": now - 3, "freq": 433.9e6, "snr_db": 15, "summary": "OOK"},
        {"time": now - 3, "freq": 868e6},
    ]
    fixes = [  # as `sdrdsp tdoa` logs them: the time is text
        {"time": _iso(now - 7200), "lat": 47.1, "lon": 8.1, "frequency": 433.92e6},
        {"time": _iso(now - 2), "lat": 47.0, "lon": 8.0, "frequency": 433.92e6, "sigma_m": 12},
        {"time": _iso(now - 2), "lat": 47.0, "lon": 8.0, "frequency": 868e6},
        {"time": "yesterday", "lat": 47.0, "lon": 8.0},
    ]
    client, _m, _ = _app(tmp_path, monkeypatch, store, catches, fixes)
    assert client.get("/api/fox").json()["readings"] == []
    assert client.get("/api/fox/layer").status_code == 204  # nothing for the map
    fox = (47.0, 8.0)
    for b0 in (0, 120):
        lat, lon = _dest(*fox, b0, 700)
        from sdrbox import positions

        r = client.post(
            "/api/fox/reading",
            json={
                "hunt": "park",
                "freq": 433.92e6,
                "bandwidth_hz": 12500,
                "level": -50,
                "floor": -80,
                "lat": lat,
                "lon": lon,
                "bearing": positions.bearing_deg((lat, lon), fox),
                "accuracy": 6,
                "note": "=cmd()",
            },
        )
        assert r.status_code == 200, r.text
    v = r.json()
    assert v["hunt"] == "park" and len(v["readings"]) == 2 and v["estimate"]["ok"]
    assert abs(v["readings"][0]["to_estimate_m"] - 700) < 20
    assert [c["freq"] for c in v["related"]["catches"]] == [433.9e6]
    assert v["related"]["decodes"][0]["ident"] == "3"
    assert [(f["sigma_m"], round(f["time"] - now)) for f in v["related"]["tdoa"]] == [(12, -2)]
    assert client.post("/api/fox/reading", json={"hunt": "../x", "freq": 1e6}).status_code == 400
    assert client.post("/api/fox/reading", json={"hunt": "park"}).status_code == 400
    empty = client.post("/api/fox/reading", json={"hunt": "park", "freq": 1e6, "radio": "rtl"})
    assert empty.status_code == 422 and "nothing to mark" in empty.json()["detail"]
    assert len(client.get("/api/fox?hunt=park").json()["readings"]) == 2
    client.post("/api/fox/reading", json={"hunt": "park", "freq": 433.92e6, "level": -60})
    for q in ("", "?hunt=park"):  # the map draws the bearings only, and knows the newest hunt
        layer = client.get("/api/fox/layer" + q).json()
        assert layer["hunt"] == "park" and layer["hunts"] == ["park"]
        assert [b["index"] for b in layer["bearings"]] == [0, 1]
        assert layer["estimate"]["ok"] and layer["bearings"][0]["accuracy"] == 6
    assert client.get("/api/fox/layer?hunt=other").status_code == 204
    assert client.get("/api/fox/layer?hunt=../x").status_code == 400
    client.post("/api/fox/forget", json={"hunt": "park", "index": 2})
    gj = client.get("/api/fox/export?hunt=park").json()
    assert len(gj["features"]) == 3 and gj["features"][-1]["properties"]["estimate"]
    assert gj["features"][0]["properties"]["bandwidth_hz"] == 12500
    csv_text = client.get("/api/fox/export?hunt=park&format=csv").text
    assert csv_text.splitlines()[0].endswith(",bandwidth_hz,accuracy")
    assert csv_text.splitlines()[1].endswith(",12500,6.0")
    assert "'=cmd()" in csv_text
    assert client.get("/api/fox/export?hunt=park&format=kml").status_code == 400
    assert (
        len(client.post("/api/fox/forget", json={"hunt": "park", "index": 0}).json()["readings"])
        == 1
    )
    assert client.post("/api/fox/forget", json={"hunt": "park", "index": 9}).status_code == 400
    assert client.post("/api/fox/forget", json={"hunt": "park"}).json()["hunts"] == []
    assert not (Path(tmp_path) / "data" / "fox" / "park.jsonl").exists()
