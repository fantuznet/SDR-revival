"""Sensors panel, callsign log and the recordings cleanup (panels, API, CLI)."""

import contextlib
import errno
import io
import json
import os
import stat
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import next_file_tick
from sdrbox.store import Store
from sdrbox.userdata import JsonFile

from sdrbox import callsigns, cli, recordings, sensors

ROOT = Path(__file__).resolve().parents[2]
H = 3600


# -- sensors ---------------------------------------------------------------------


def test_readings_convert_units():
    r = sensors.readings(
        {
            "model": "X",
            "temperature_F": 50.0,
            "humidity": 81,
            "pressure_kPa": 101.3,
            "wind_avg_m_s": 2.5,
            "wind_max_mi_h": 10,
            "rain_in": 0.5,
            "battery_mV": 2900,
            "rssi": -12.3,
            "power_W": "245",
        }
    )
    assert r == {
        "temp": 10.0,
        "humidity": 81,
        "pressure": 1013.0,
        "wind": 9.0,
        "gust": 16.09,
        "rain": 12.7,
        "battery_v": 2.9,
        "power": 245.0,
        "rssi": -12.3,
    }
    assert sensors.readings({"temperature_C": "n/a", "humidity": True}) == {}
    assert sensors.battery({"battery_ok": 1}) == "ok"
    assert sensors.battery({"battery_ok": 0}) == "low"
    assert sensors.battery({"battery_ok": 0.4}) == "40 %"
    assert sensors.battery({}) is None
    assert sensors.battery({"battery_ok": 1, "battery_pct": 66}) == "66 %"
    assert sensors.battery({"battery_ok": 0, "battery_pct": 15}) == "low"
    assert sensors.battery({"battery_pct": 255}) == "100 %"
    assert sensors.sensor_key({"model": "Nexus-TH", "id": 12, "channel": 2}) == "Nexus-TH/12/ch2"
    assert sensors.extras({"model": "X", "id": 1, "button": 0, "code": "ab12", "temperature_C": 3})
    assert sensors.extras({"model": "X", "id": 1, "code": "ab12"}) == {"code": "ab12"}


def _rows(now):
    rows = []
    for i in range(10):  # a thermometer every 6 minutes, warming up
        t = now - 2 * H + i * 720
        d = {"model": "Nexus-TH", "id": 12, "channel": 1, "temperature_C": 4.0 + i * 0.5}
        d.update(humidity=80 - i, battery_ok=1)
        rows.append((t, "ism", d))
        rows.append((t + 0.4, "ism", d))  # the burst's repeat
    rows.append(
        (now - 300, "ism", {"model": "Toyota", "type": "TPMS", "id": "aa", "pressure_PSI": 32})
    )
    # rtl_433's own words: the model is the maker, only the type says what it is.
    tyre = {"model": "Schrader", "type": "TPMS", "id": "bb", "pressure_kPa": 230}
    rows += [(now - 600 + 3 * k, "ism", tyre) for k in range(4)]
    rows.append((now - 200, "ism", {"model": "Oneoff-Sensor", "id": 5, "temperature_C": 1}))
    return rows


def _store(tmp_path, rows):
    st = Store(tmp_path / "messages.db")
    for ts, station, data in rows:
        st.add(station, data, ts, "rtl_433" if station == "ism" else "direwolf")
    return st


def test_the_names_that_only_some_decoders_of_rtl_433_use():
    assert sensors.readings(
        {
            "wind_spd_km_h": 12.0,
            "wind_gust_km_h": 30.0,
            "uv": 4000,
            "uv_index": 5,
            "light_klx": 2.5,
            "total_kWh": 41.2,
            "pm_2_5_ug_m3": 7,
            "estimated_pm10_0_ug_m3": 9,
            "pressure_psi": 32.0,
            "temp1_C": 19.5,
            "temp2_C": 48.0,
        }
    ) == {
        "wind": 12.0,
        "gust": 30.0,
        "uv": 5.0,
        "light": 2500.0,
        "energy": 41.2,
        "pm25": 7.0,
        "pm10": 9.0,
        "pressure": 2206.32,
        "temp": 19.5,
        "temp2": 48.0,
    }


def test_summarize_groups_and_filters(tmp_path):
    now = time.time()
    st = _store(tmp_path, _rows(now))
    every = sensors.summarize(st.rows("ism", now - 86400), now - 86400, now)
    by = {s["key"]: s for s in every}
    th = by["Nexus-TH/12/ch1"]
    assert th["readings"] == 10  # repeats folded
    assert th["metrics"]["temp"]["value"] == 8.5
    assert th["metrics"]["temp"]["min"] == 4.0 and th["metrics"]["temp"]["max"] == 8.5
    assert th["metrics"]["temp"]["trend_1h"] == pytest.approx(2.5)
    assert th["metrics"]["humidity"]["unit"] == "%"
    assert th["battery"] == "ok" and th["interval_s"] == 720
    assert th["primary"] == "temp" and 1 < len(th["chart"]) <= sensors.CHART_POINTS
    tyre = by["Schrader/bb"]
    assert tyre["tpms"] and tyre["readings"] == 4 and tyre["metrics"]["pressure"]["value"] == 2300
    shown, left = sensors.pick(every)
    assert [s["key"] for s in shown] == ["Nexus-TH/12/ch1"] and left == 3
    shown, left = sensors.pick(every, min_count=1, tpms=True)
    assert len(shown) == 4 and left == 0


def _sensor_client(tmp_path, st):
    args = SimpleNamespace(sensor_names=str(tmp_path / "names.json"))
    manager = SimpleNamespace(message_store=st)
    ext = sensors.make_extension(args, None, manager)
    app = FastAPI()
    ext.routes(app)
    return ext, TestClient(app)


def test_sensors_api_names_and_hides(tmp_path):
    now = time.time()
    ext, c = _sensor_client(tmp_path, _store(tmp_path, _rows(now)))
    res = c.get("/api/sensors").json()
    assert res["available"] and res["total"] == 4 and res["left_out"] == 3
    assert res["sensors"][0]["metrics"]["temp"]["value"] == 8.5
    assert c.post(
        "/api/sensors/name", json={"key": "Nexus-TH/12/ch1", "name": "Garden"}
    ).json() == {
        "key": "Nexus-TH/12/ch1",
        "name": "Garden",
    }
    assert c.get("/api/sensors").json()["sensors"][0]["name"] == "Garden"
    assert json.loads((tmp_path / "names.json").read_text())["Nexus-TH/12/ch1"]["name"] == "Garden"
    c.post("/api/sensors/name", json={"key": "Nexus-TH/12/ch1", "hidden": True})
    assert c.get("/api/sensors").json()["sensors"] == []
    assert c.get("/api/sensors?hidden=1").json()["sensors"][0]["hidden"]
    assert c.get("/api/sensors?window=1h&min_count=1&tpms=1").json()["total"] == 4
    assert c.get("/api/sensors?window=nonsense").status_code == 400
    assert c.post("/api/sensors/name", json={}).status_code == 400
    ext.manager = SimpleNamespace(message_store=None)
    assert c.get("/api/sensors").json()["available"] is False


def test_sensors_cli(tmp_path, monkeypatch):
    now = time.time()
    _store(tmp_path, _rows(now)).close()
    monkeypatch.setenv("HOME", str(tmp_path))
    out = io.StringIO()
    db = str(tmp_path / "messages.db")
    assert cli.main(["sensors", "--db", db], out=out) == 0
    text = out.getvalue()
    assert "Nexus-TH/12/ch1" in text and "temperature 8.5°C" in text and "humidity 71 %" in text
    assert "3 more" in text
    out = io.StringIO()
    assert cli.main(["sensors", "--db", db, "--all", "--json"], out=out) == 0
    assert len(out.getvalue().splitlines()) == 4
    assert cli.main(["sensors", "--db", db, "--window", "x"], out=io.StringIO()) == 2
    assert cli.main(["sensors", "--db", str(tmp_path / "none.db")], out=io.StringIO()) == 1


def test_window_seconds():
    assert sensors.window_seconds("24h") == 86400
    assert sensors.window_seconds(None) == 86400
    assert sensors.window_seconds("400d") == 31 * 86400
    with pytest.raises(ValueError):
        sensors.window_seconds("1700000000")


# -- callsigns -------------------------------------------------------------------


def test_callsign_shapes_and_countries():
    for call in ("HB9GUS", "F4ABC", "DL1XY", "9A1AA", "K1ABC", "2E0ABC", "S51XX", "HB9XYZ-9"):
        assert callsigns.is_ham(call), call
    for name in ("WIDE1-1", "RELAY", "APRS", "BEACON", "TEMP"):
        assert not callsigns.is_ham(name), name
    assert callsigns.country("HB9GUS") == "Switzerland"
    assert callsigns.country("HB0XX") == "Liechtenstein"
    assert callsigns.country("F/HB9GUS/P") == "France"
    assert callsigns.country("HB9GUS/P") == "Switzerland"
    assert callsigns.country("DL1XY") == "Germany"
    assert callsigns.country("DS1ABC") == "South Korea"
    assert callsigns.country("K1ABC") == "USA"
    assert callsigns.country("ZZ9ZZ") == "Brazil"  # ZV to ZZ in the ITU table
    assert callsigns.country("QQ9ZZ") is None  # no country has a Q
    assert callsigns.base_call("hb9xyz-9") == "HB9XYZ"


def test_swiss_call_signs_for_data_on_cb():
    for call in ("HEZ999", "hez999-1", "HEA001-15"):
        assert callsigns.service(call) == "cb-data", call
        assert callsigns.country(call) == "Switzerland"
        assert not callsigns.is_ham(call), call
    for call in ("HE9ABC", "HB9XYZ", "F/HB9XYZ"):
        assert callsigns.service(call) == "amateur", call
    for name in ("HEZ99", "HEZ9999", "HE1999", "HBZ999", "CH1AAA1", "WIDE1-1", "HELLO", ""):
        assert callsigns.service(name) is None, name


def test_cb_data_calls_in_the_log(tmp_path, monkeypatch):
    now = time.time()
    packet = {"dst": "BEACON", "path": [], "info": "no 17"}
    rows = [
        (now - 60 * i, "aprs", {"src": s, **packet}) for i, s in enumerate(("HEZ999-1", "RELAY"))
    ]
    st = _store(tmp_path, rows)
    args = SimpleNamespace(callsign_notes=str(tmp_path / "n.json"), wspr_log=str(tmp_path / "none"))
    app = FastAPI()
    callsigns.make_extension(args, None, SimpleNamespace(message_store=st)).routes(app)
    c = TestClient(app)
    res = c.get("/api/callsigns").json()
    (e,) = res["calls"]
    want = {"service": "cb-data", "ham": False, "country": "Switzerland", "iso": "CH"}
    assert e["call"] == "HEZ999-1" and want.items() <= e.items()
    assert res["others"] == 1 and res["countries"] == 1
    assert want.items() <= c.get("/api/callsigns/HEZ999-1").json().items()
    head, row = c.get("/api/callsigns/export.csv").text.splitlines()
    assert head.endswith(",service") and row.endswith(",cb-data")
    other = next(e for e in c.get("/api/callsigns?all=1").json()["calls"] if e["call"] == "RELAY")
    assert other["service"] is None and other["country"] is None
    monkeypatch.setenv("HOME", str(tmp_path))
    db, w = str(tmp_path / "messages.db"), str(tmp_path / "none")
    for argv in (["calls"], ["calls", "show", "HEZ999-1"]):
        out = io.StringIO()
        assert cli.main([*argv, "--db", db, "--wspr-log", w], out=out) == 0
        assert "Switzerland (CB data)" in out.getvalue()


WSPR = """\
261214 0102  -12  0.2   14.097104  0  K1ABC FN42 37
261214 0104  -25  0.1    7.040123  0  HB9XYZ JN47 23
"""


def _calls_client(tmp_path, now):
    st = _store(
        tmp_path,
        [
            (
                now - 5 * H,
                "aprs",
                {
                    "src": "HB9XYZ-9",
                    "dst": "APRS",
                    "path": ["HB9W*", "WIDE2-1"],
                    "info": "!x",
                    "lat": 46.6,
                    "lon": 7.1,
                },
            ),
            (
                now - 1 * H,
                "aprs",
                {
                    "src": "HB9XYZ-9",
                    "dst": "APRS",
                    "path": [],
                    "info": ">on the road",
                    "lat": 46.7,
                    "lon": 7.0,
                },
            ),
            (now - 2 * H, "aprs", {"src": "F4ABC", "dst": "APRS", "path": [], "info": "hello"}),
            (now - 3 * H, "aprs", {"src": "BEACON", "dst": "APRS", "path": [], "info": "object"}),
            (now - 40 * 86400, "aprs", {"src": "DL1OLD", "dst": "APRS", "path": [], "info": "old"}),
        ],
    )
    (tmp_path / "wspr.txt").write_text(WSPR)
    os.utime(tmp_path / "wspr.txt")
    args = SimpleNamespace(
        callsign_notes=str(tmp_path / "notes.json"),
        wspr_log=str(tmp_path / "wspr.txt"),
        radio_home="46.5:7.0",
    )
    ext = callsigns.make_extension(args, None, SimpleNamespace(message_store=st))
    app = FastAPI()
    ext.routes(app)
    return ext, TestClient(app)


def test_callsign_log_api(tmp_path, monkeypatch):
    now = time.time()
    _ext, c = _calls_client(tmp_path, now)
    res = c.get("/api/callsigns?window=31d").json()
    calls = {e["call"]: e for e in res["calls"]}
    assert set(calls) == {"HB9XYZ-9", "F4ABC", "DL1OLD"} or set(calls) >= {"HB9XYZ-9", "F4ABC"}
    x = calls["HB9XYZ-9"]
    assert x["count"] == 2 and x["country"] == "Switzerland" and x["last_text"] == ">on the road"
    assert 20 < x["km"] < 25 and x["sources"] == ["aprs"] and x["via"] == []
    assert res["others"] == 1  # BEACON
    assert "BEACON" in {e["call"] for e in c.get("/api/callsigns?all=1").json()["calls"]}
    assert [e["call"] for e in c.get("/api/callsigns?q=f4").json()["calls"]] == ["F4ABC"]
    # notes and stars, shared across SSIDs, starred first
    c.post("/api/callsigns/note", json={"call": "F4ABC-7", "note": "club friend", "star": True})
    first = c.get("/api/callsigns").json()["calls"][0]
    assert first["call"] == "F4ABC" and first["note"] == "club friend" and first["star"]
    assert c.post("/api/callsigns/note", json={"call": ""}).status_code == 400
    hist = c.get("/api/callsigns/HB9XYZ-9").json()
    assert [i["text"] for i in hist["items"]] == [">on the road", "!x"]
    assert hist["items"][1]["path"] == "HB9W*,WIDE2-1"
    assert c.get("/api/callsigns/X?window=bad").status_code == 400
    csv_text = c.get("/api/callsigns/export.csv").text
    assert csv_text.splitlines()[0].startswith("call,country,first,last")
    assert "club friend" in csv_text


def _calls_of(tmp_path, rows, home="45.0:9.0"):
    args = SimpleNamespace(
        callsign_notes=str(tmp_path / "notes.json"), wspr_log="", radio_home=home
    )
    ext = callsigns.make_extension(
        args, None, SimpleNamespace(message_store=_store(tmp_path, rows))
    )
    app = FastAPI()
    ext.routes(app)
    return TestClient(app)


def test_callsign_log_reads_an_older_mic_e_packet_again(tmp_path):
    """Dire Wolf prints control characters as text. Packets stored before
    sdrbox knew that carry a longitude of 132 degrees instead of 9."""
    frame = {
        "src": "HB9XAA",
        "dst": "T5PPV0",
        "path": ["WIDE1-1"],
        "info": "`<0x7f>\\+l;D>/<0x0a>",
        "lat": 45.01,
        "lon": 132.55,
    }
    c = _calls_of(tmp_path, [(time.time() - H, "aprs", frame)])
    row = c.get("/api/callsigns").json()["calls"][0]
    assert (row["lat"], row["lon"]) == (45.01, 9.069167) and row["km"] < 6
    item = c.get("/api/callsigns/HB9XAA").json()["items"][0]
    assert (item["lat"], item["lon"]) == (45.01, 9.069167)


def test_callsign_log_gives_no_object_position_to_its_sender(tmp_path):
    """The Map and Tracks give an object its own place; so does this log."""
    now = time.time()
    obj = {"src": "HB9XAB", "dst": "APRS", "path": [], "lat": 47.0, "lon": 8.0}
    obj["info"] = ";CLUB     *092345z4700.00N/00800.00E-"
    relayed = {"src": "HB9XAC", "dst": "APRS", "path": [], "lat": 47.0, "lon": 8.0}
    relayed["info"] = "}HB9XAD>APRS,TCPIP,HB9XAC*:!4700.00N/00800.00E-"
    plain = {"src": "HB9XAE", "dst": "APRS", "path": [], "info": "?", "lat": 47.0, "lon": 8.0}
    c = _calls_of(
        tmp_path, [(now - 60 * i, "aprs", d) for i, d in enumerate((obj, relayed, plain))]
    )
    calls = {e["call"]: e for e in c.get("/api/callsigns").json()["calls"]}
    assert set(calls) == {"HB9XAB", "HB9XAC", "HB9XAE"}
    assert not {"lat", "lon", "km"} & (set(calls["HB9XAB"]) | set(calls["HB9XAC"]))
    # A frame whose text gives no position keeps the stored one.
    assert calls["HB9XAE"]["lat"] == 47.0 and calls["HB9XAE"]["km"] > 200
    # The history shows what each packet says, an object's place too.
    assert c.get("/api/callsigns/HB9XAB").json()["items"][0]["lat"] == 47.0


def test_callsign_log_with_wspr(tmp_path, monkeypatch):
    now = time.time()
    _ext, c = _calls_client(tmp_path, now)
    monkeypatch.setattr(
        callsigns.WsprLog,
        "spots",
        lambda self: [
            {
                "time": now - 100,
                "snr": -12,
                "mhz": 14.097104,
                "tx_call": "K1ABC",
                "tx_loc": "FN42",
                "dbm": 37,
                "band": "20m",
            },
            {
                "time": now - 50,
                "snr": -25,
                "mhz": 7.040123,
                "tx_call": "HB9XYZ",
                "tx_loc": "JN47",
                "dbm": 23,
                "band": "40m",
            },
            {
                "time": now - 40,
                "snr": -8,
                "mhz": 14.0971,
                "tx_call": "K1ABC",
                "tx_loc": "FN42",
                "dbm": 37,
                "band": "20m",
            },
        ],
    )
    calls = {e["call"]: e for e in c.get("/api/callsigns").json()["calls"]}
    assert calls["K1ABC"]["sources"] == ["wspr"] and calls["K1ABC"]["best_snr"] == -8
    assert calls["K1ABC"]["country"] == "USA" and calls["K1ABC"]["count"] == 2
    assert calls["HB9XYZ"]["bands"] == ["40m"] and calls["HB9XYZ"]["locator"] == "JN47"
    hist = c.get("/api/callsigns/HB9XYZ").json()
    assert {i["source"] for i in hist["items"]} == {"aprs", "wspr"}


def test_wspr_log_reads_the_file(tmp_path):
    (tmp_path / "w.txt").write_text(WSPR)
    log = callsigns.WsprLog(tmp_path / "w.txt")
    spots = log.spots()
    assert [s["tx_call"] for s in spots] == ["K1ABC", "HB9XYZ"] and spots[0]["band"] == "20m"
    assert log.spots() is spots  # cached until the file changes
    assert callsigns.WsprLog(tmp_path / "missing").spots() == []
    assert callsigns.WsprLog(None).spots() == []


def test_calls_cli(tmp_path, monkeypatch):
    now = time.time()
    _calls_client(tmp_path, now)
    monkeypatch.setenv("HOME", str(tmp_path))
    db, w = str(tmp_path / "messages.db"), str(tmp_path / "nowspr.txt")
    out = io.StringIO()
    assert cli.main(["calls", "--db", db, "--wspr-log", w], out=out) == 0
    assert "HB9XYZ-9" in out.getvalue() and "1 other APRS names" in out.getvalue()
    out = io.StringIO()
    assert cli.main(["calls", "list", "--db", db, "--wspr-log", w, "--csv"], out=out) == 0
    assert out.getvalue().startswith("call,")
    out = io.StringIO()
    assert cli.main(["calls", "show", "HB9XYZ-9", "--db", db, "--wspr-log", w], out=out) == 0
    assert "on the road" in out.getvalue()
    assert cli.main(["calls", "show", "NOPE", "--db", db, "--wspr-log", w], out=io.StringIO()) == 1
    assert cli.main(["calls", "--db", db, "--window", "?"], out=io.StringIO()) == 2


# -- recordings ------------------------------------------------------------------


def _file(path: Path, size: int, age_s: float, text: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if text is None:
        path.write_bytes(b"\0" * size)
    else:
        path.write_text(text)
    t = time.time() - age_s
    os.utime(path, (t, t))
    return path


def _data(tmp_path) -> Path:
    d = tmp_path / "data"
    day = 86400
    _file(d / "iq/2026-11-01/a.cu8", 1000, 40 * day)
    _file(d / "iq/2026-12-15/b.cu8", 2000, 1 * day)
    _file(d / "iq/2026-12-16/now.cu8", 3000, 60)  # still being written
    meta = json.dumps({"global": {"core:datatype": "cf32_le"}, "captures": [], "annotations": []})
    _file(d / "recordings/aprs/c.sigmf-data", 5000, 20 * day)
    _file(d / "recordings/aprs/c.sigmf-meta", 0, 20 * day, meta)
    ann = json.dumps({"global": {}, "annotations": [{"core:sample_start": 0}]})
    _file(d / "recordings/aprs/annotated.sigmf-data", 7000, 30 * day)
    _file(d / "recordings/aprs/annotated.sigmf-meta", 0, 30 * day, ann)
    _file(d / "audio/keepme/.keep", 0, 30 * day, "")
    _file(d / "audio/keepme/x.wav", 900, 30 * day)
    _file(d / "projects/mine.cu8", 9999, 99 * day)
    # A link out of the recordings is never followed (Windows may not allow links).
    with contextlib.suppress(OSError):
        (d / "iq/link.cu8").symlink_to(d / "projects/mine.cu8")
    return d


def test_scan_and_overview(tmp_path):
    d = _data(tmp_path)
    rec = recordings.Recordings(d)
    s = rec.overview()
    f = {x["name"]: x for x in s["folders"]}
    assert f["iq"]["count"] == 3 and f["iq"]["bytes"] == 6000
    assert f["recordings"]["count"] == 2 and f["recordings"]["protected"] == 1
    assert f["audio"]["protected"] == 1
    assert "projects" not in f and s["disk"]["total"] > 0
    items = rec.items("recordings", "largest")
    assert items[0]["name"] == "aprs/annotated.sigmf" and items[0]["protected"] == "annotated"
    assert items[1]["files"] == ["recordings/aprs/c.sigmf-data", "recordings/aprs/c.sigmf-meta"]
    assert rec.items("iq")[0]["name"] == "2026-11-01/a.cu8"  # oldest first
    assert rec.items("iq", "newest")[0]["recent"]
    with pytest.raises(recordings.RecordingsError):
        rec.items("projects")


def test_recording_details_share_the_bounded_metadata_read(tmp_path, monkeypatch):
    data, client = _rec_client(tmp_path)
    folder = data / "recordings" / "nested"
    meta = json.dumps(
        {
            "global": {"core:datatype": "ci16_le", "core:sample_rate": 48_000},
            "captures": [{"core:frequency": 0}],
            "annotations": [{"core:sample_start": 1}],
        }
    )
    _file(folder / "short.sigmf-meta", 0, 86400, meta)
    _file(folder / "short.sigmf-data", 41, 86400)
    _file(folder / "missing.sigmf-meta", 0, 86400, meta)
    _file(
        folder / "bad.sigmf-meta",
        0,
        86400,
        '{"global":{"core:sample_rate":1e500,"core:datatype":[]},"captures":[true]}',
    )
    reads = []
    load = recordings._load_meta

    def count_reads(ref, budget):
        reads.append(ref.path)
        return load(ref, budget)

    monkeypatch.setattr(recordings, "_load_meta", count_reads)
    assert client.get("/api/recordings").is_success
    rows = client.get("/api/recordings/items?folder=recordings").json()["items"]
    assert len(reads) == len(set(reads)) == len(rows)
    rows = {row["name"]: row for row in rows}
    short = rows["nested/short.sigmf"]
    assert short["seconds"] == 10 / 48000  # neither the metadata nor a partial sample
    assert short["sample_rate"] == 48000 and short["frequency"] == 0
    assert short["protected"] == "annotated"
    assert not short.get("capture_id")  # workbench is disabled
    assert rows["nested/missing.sigmf"]["seconds"] is None
    assert rows["nested/bad.sigmf"]["frequency"] is None
    assert rows["nested/bad.sigmf"]["sample_rate"] is None


def test_changed_metadata_is_protected_and_never_used_for_display(tmp_path, monkeypatch):
    data = _data(tmp_path)
    load = recordings._load_meta

    def replace_after_scan(ref, budget):
        if ref.path.name == "c.sigmf-meta":
            ref.path.write_text('{"global":{"core:sample_rate":48000}}')
        return load(ref, budget)

    monkeypatch.setattr(recordings, "_load_meta", replace_after_scan)
    items = recordings.Recordings(data).items("recordings")
    changed = next(row for row in items if row["name"] == "aprs/c.sigmf")
    assert "changed" in changed["protected"] and not changed.get("sample_rate")


def test_windows_recording_scan_uses_full_path_identity(tmp_path, monkeypatch):
    target = tmp_path / "capture.cu8"
    target.write_bytes(b"capture")

    class CachedWindowsEntry:
        path = str(target)

        @staticmethod
        def stat(*, follow_symlinks):
            assert not follow_symlinks
            # FindFirstFile-backed DirEntry snapshots omit these identity
            # fields on Windows, even though a real os.stat provides them.
            return SimpleNamespace(st_dev=0, st_ino=0, st_nlink=0)

    monkeypatch.setattr(recordings, "_IS_WINDOWS", True)
    current = recordings._scan_entry_stat(CachedWindowsEntry())

    assert current.st_ino == target.stat().st_ino
    assert current.st_nlink == 1


def test_windows_recording_identity_uses_birthtime_across_stat_apis(monkeypatch):
    monkeypatch.setattr(recordings, "_IS_WINDOWS", True)
    ref = recordings._File(
        path=Path("capture.cu8"),
        size=8,
        modified=0.0,
        modified_ns=99,
        changed_ns="token-456",
        birth_ns=123,
        device=7,
        inode=11,
        mode=stat.S_IFREG | 0o600,
        links=1,
    )

    def view(change):
        return SimpleNamespace(
            st_mode=stat.S_IFREG | 0o600,
            st_dev=7,
            st_ino=11,
            st_size=8,
            st_mtime_ns=99,
            st_ctime_ns=change,
            st_birthtime_ns=123,
            st_nlink=1,
        )

    assert recordings._same_path_file(ref, view(123))
    monkeypatch.setattr(recordings.fileio, "descriptor_change_token", lambda _fd: "token-456")
    assert recordings._same_open_file(ref, view(123), 42)
    monkeypatch.setattr(recordings.fileio, "descriptor_change_token", lambda _fd: "token-457")
    assert not recordings._same_open_file(ref, view(123), 42)


def test_recording_scan_reports_missing_large_file_change_journal(tmp_path, monkeypatch):
    data = tmp_path / "data"
    folder = data / "iq"
    folder.mkdir(parents=True)
    (folder / "capture.cu8").write_bytes(b"capture")

    def no_journal(_entry):
        raise OSError(errno.ENOTSUP, "file-change journal required")

    monkeypatch.setattr(recordings, "_scan_entry_identity", no_journal)
    rec = recordings.Recordings(data)

    overview = rec.overview()
    iq = next(item for item in overview["folders"] if item["name"] == "iq")
    assert iq["truncated"]
    assert iq["scan"]["reasons"] == ["filesystem change journal required"]


def test_plan_and_delete_are_safe(tmp_path):
    d = _data(tmp_path)
    rec = recordings.Recordings(d)
    with pytest.raises(recordings.RecordingsError):
        rec.plan()  # no criteria: never "everything"
    with pytest.raises(recordings.RecordingsError):
        rec.plan(folders=["projects"], older_than_s=0)
    plan = rec.plan(older_than_s=0)
    names = sorted(i["name"] for i in plan["items"])
    assert names == ["2026-11-01/a.cu8", "2026-12-15/b.cu8", "aprs/c.sigmf"]
    assert plan["skipped"] == {"protected": 2, "recent": 1} and 8000 < plan["bytes"] < 8200
    old = rec.plan(older_than_s=10 * 86400, folders=["iq"])
    assert [i["name"] for i in old["items"]] == ["2026-11-01/a.cu8"]
    with pytest.raises(recordings.RecordingsError, match="changed"):
        rec.delete("wrong", older_than_s=10 * 86400, folders=["iq"])
    res = rec.delete(old["token"], older_than_s=10 * 86400, folders=["iq"])
    assert res == {"deleted": 1, "freed_bytes": 1000, "errors": []}
    assert not (d / "iq/2026-11-01").exists()  # empty day folder pruned
    assert (d / "iq").is_dir() and (d / "projects/mine.cu8").exists()
    # by id and by size
    big = rec.plan(larger_than=4000)
    assert [i["name"] for i in big["items"]] == ["aprs/c.sigmf"]
    one = rec.plan(ids=[big["items"][0]["id"]])
    rec.delete(one["token"], ids=[big["items"][0]["id"]])
    assert not list((d / "recordings/aprs").glob("c.*"))
    assert (d / "recordings/aprs/annotated.sigmf-data").exists()


def test_keep_mark(tmp_path):
    d = _data(tmp_path)
    rec = recordings.Recordings(d)
    c = next(i for i in rec.items("recordings") if i["name"] == "aprs/c.sigmf")
    rec.keep(c["id"])
    assert json.loads((d / "recordings/aprs/c.sigmf-meta").read_text())["global"]["sdrbox:keep"]
    assert rec.plan(older_than_s=0, folders=["recordings"])["count"] == 0
    rec.keep(c["id"], False)
    assert rec.plan(older_than_s=0, folders=["recordings"])["count"] == 1
    iq = rec.items("iq")[0]
    with pytest.raises(recordings.RecordingsError, match="SigMF"):
        rec.keep(iq["id"])
    with pytest.raises(recordings.RecordingsError, match="no recording"):
        rec.keep("nope")


def _race_recording_open(monkeypatch, mutate):
    original = recordings._open_recording
    fired = False

    @contextlib.contextmanager
    def raced(data, relative, expected, **kwargs):
        nonlocal fired
        if not fired:
            fired = True
            mutate(data, relative)
        with original(data, relative, expected, **kwargs) as opened:
            yield opened

    monkeypatch.setattr(recordings, "_open_recording", raced)


def test_delete_parent_swap_cannot_reach_external_file(tmp_path, monkeypatch):
    data = _data(tmp_path)
    rec = recordings.Recordings(data)
    plan = rec.plan(older_than_s=10 * 86400, folders=["iq"])
    parent = data / "iq/2026-11-01"
    parked = data / "iq/parked"
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "a.cu8"
    victim.write_bytes(b"outside")

    def swap(_data, _relative):
        parent.rename(parked)
        parent.symlink_to(outside, target_is_directory=True)

    _race_recording_open(monkeypatch, swap)
    result = rec.delete(plan["token"], older_than_s=10 * 86400, folders=["iq"])
    assert result["deleted"] == 0 and result["errors"]
    assert victim.read_bytes() == b"outside"
    assert (parked / "a.cu8").read_bytes() == b"\0" * 1000


@pytest.mark.parametrize("replacement", ["symlink", "hardlink", "aba"])
def test_delete_rejects_final_entry_swap_and_preserves_external_victim(
    tmp_path, monkeypatch, replacement
):
    data = _data(tmp_path)
    rec = recordings.Recordings(data)
    plan = rec.plan(older_than_s=10 * 86400, folders=["iq"])
    target = data / "iq/2026-11-01/a.cu8"
    outside = tmp_path / "outside.cu8"
    outside.write_bytes(b"external victim")

    def swap(_data, relative):
        assert relative == "iq/2026-11-01/a.cu8"
        old = target.stat()
        target.unlink()
        if replacement == "symlink":
            target.symlink_to(outside)
        elif replacement == "hardlink":
            os.link(outside, target)
        else:
            target.write_bytes(b"A" * 1000)
            os.utime(target, ns=(old.st_atime_ns, old.st_mtime_ns))

    _race_recording_open(monkeypatch, swap)
    result = rec.delete(plan["token"], older_than_s=10 * 86400, folders=["iq"])
    assert result["deleted"] == 0 and result["errors"]
    assert outside.read_bytes() == b"external victim"


def test_delete_token_detects_same_size_and_mtime_aba(tmp_path):
    data = _data(tmp_path)
    rec = recordings.Recordings(data)
    plan = rec.plan(older_than_s=10 * 86400, folders=["iq"])
    target = data / "iq/2026-11-01/a.cu8"
    before = target.stat()
    target.unlink()
    target.write_bytes(b"A" * before.st_size)
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))

    with pytest.raises(recordings.RecordingsError, match="changed"):
        rec.delete(plan["token"], older_than_s=10 * 86400, folders=["iq"])
    assert target.read_bytes() == b"A" * before.st_size


def test_delete_token_detects_in_place_rewrite_with_restored_mtime(tmp_path):
    data = _data(tmp_path)
    rec = recordings.Recordings(data)
    plan = rec.plan(older_than_s=10 * 86400, folders=["iq"])
    target = data / "iq/2026-11-01/a.cu8"
    before = target.stat()
    next_file_tick()
    target.write_bytes(b"B" * before.st_size)
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))

    with pytest.raises(recordings.RecordingsError, match="changed"):
        rec.delete(plan["token"], older_than_s=10 * 86400, folders=["iq"])
    assert target.read_bytes() == b"B" * before.st_size


def test_keep_parent_swap_cannot_overwrite_external_metadata(tmp_path, monkeypatch):
    data = _data(tmp_path)
    rec = recordings.Recordings(data)
    rid = next(item["id"] for item in rec.items("recordings") if item["name"] == "aprs/c.sigmf")
    parent = data / "recordings/aprs"
    parked = data / "recordings/parked"
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "c.sigmf-meta"
    victim.write_text('{"global": {"outside": true}}')

    def swap(_data, _relative):
        parent.rename(parked)
        parent.symlink_to(outside, target_is_directory=True)

    _race_recording_open(monkeypatch, swap)
    with pytest.raises(recordings.RecordingsError):
        rec.keep(rid)
    assert json.loads(victim.read_text()) == {"global": {"outside": True}}
    assert "sdrbox:keep" not in (json.loads((parked / "c.sigmf-meta").read_text())["global"])


@pytest.mark.parametrize("replacement", ["symlink", "hardlink", "aba"])
def test_keep_rejects_final_entry_swap_and_preserves_external_metadata(
    tmp_path, monkeypatch, replacement
):
    data = _data(tmp_path)
    rec = recordings.Recordings(data)
    rid = next(item["id"] for item in rec.items("recordings") if item["name"] == "aprs/c.sigmf")
    target = data / "recordings/aprs/c.sigmf-meta"
    outside = tmp_path / "outside.sigmf-meta"
    outside.write_text('{"global": {"outside": true}}')

    def swap(_data, relative):
        assert relative == "recordings/aprs/c.sigmf-meta"
        old = target.stat()
        raw = target.read_bytes()
        target.unlink()
        if replacement == "symlink":
            target.symlink_to(outside)
        elif replacement == "hardlink":
            os.link(outside, target)
        else:
            target.write_bytes(raw)
            os.utime(target, ns=(old.st_atime_ns, old.st_mtime_ns))

    _race_recording_open(monkeypatch, swap)
    with pytest.raises(recordings.RecordingsError):
        rec.keep(rid)
    assert json.loads(outside.read_text()) == {"global": {"outside": True}}


def test_keep_rejects_exact_temp_change_during_windows_reopen(tmp_path, monkeypatch):
    data = _data(tmp_path)
    rec = recordings.Recordings(data)
    rid = next(item["id"] for item in rec.items("recordings") if item["name"] == "aprs/c.sigmf")
    target = data / "recordings/aprs/c.sigmf-meta"
    original = target.read_bytes()
    altered = False

    def open_with_gap_change(path, *, delete_access=False):
        nonlocal altered
        path = Path(path)
        if delete_access and ".sdrbox-" in path.name:
            current = path.stat()
            raw = path.read_bytes()
            path.write_bytes((b"X" if raw[:1] != b"X" else b"Y") + raw[1:])
            os.utime(path, ns=(current.st_atime_ns, current.st_mtime_ns))
            altered = True
        return os.open(path, os.O_RDONLY)

    # Emulate the Windows stat domains and close/reopen branch while retaining
    # portable filesystem calls. The same-size rewrite restores mtime and keeps
    # the inode, so only the exact bounded byte comparison detects it.
    monkeypatch.setattr(recordings, "_IS_WINDOWS", True)
    monkeypatch.setattr(recordings.fileio, "_IS_WINDOWS", True)
    monkeypatch.setattr(recordings.fileio, "open_readonly_shared", open_with_gap_change)
    monkeypatch.setattr(recordings.fileio, "descriptor_change_token", lambda _fd: "stable")
    monkeypatch.setattr(
        recordings.fileio,
        "rename_open_file",
        lambda *_args, **_kwargs: pytest.fail("altered temp file must not be published"),
    )

    with pytest.raises(recordings.RecordingsError, match="temporary metadata file changed"):
        rec.keep(rid)
    assert altered
    assert target.read_bytes() == original
    assert not list(target.parent.glob(".*.sdrbox-*"))


def test_metadata_descriptor_exact_comparison_is_bounded_and_preserves_offset(tmp_path):
    expected = b"metadata" * (16 * 1024)
    target = tmp_path / "metadata.json"
    target.write_bytes(expected)
    fd = os.open(target, os.O_RDONLY)
    try:
        os.lseek(fd, 17, os.SEEK_SET)
        assert recordings._descriptor_matches_bytes(fd, expected)
        assert os.lseek(fd, 0, os.SEEK_CUR) == 17
    finally:
        os.close(fd)
    target.write_bytes(expected[:-1] + b"X")
    fd = os.open(target, os.O_RDONLY)
    try:
        os.lseek(fd, 17, os.SEEK_SET)
        assert not recordings._descriptor_matches_bytes(fd, expected)
        assert os.lseek(fd, 0, os.SEEK_CUR) == 17
    finally:
        os.close(fd)


def test_sigmf_delete_rolls_back_first_stage_when_second_stage_fails(tmp_path, monkeypatch):
    data = _data(tmp_path)
    rec = recordings.Recordings(data)
    rid = next(item["id"] for item in rec.items("recordings") if item["name"] == "aprs/c.sigmf")
    plan = rec.plan(ids=[rid])
    original = recordings._stage_recording
    calls = 0

    def fail_second(opened, destination):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated second-member staging failure")
        original(opened, destination)

    monkeypatch.setattr(recordings, "_stage_recording", fail_second)
    result = rec.delete(plan["token"], ids=[rid])
    assert result["deleted"] == 0 and result["errors"]
    assert (data / "recordings/aprs/c.sigmf-data").exists()
    assert (data / "recordings/aprs/c.sigmf-meta").exists()


def test_delete_revalidates_keep_file_after_open(tmp_path, monkeypatch):
    data = _data(tmp_path)
    rec = recordings.Recordings(data)
    plan = rec.plan(older_than_s=10 * 86400, folders=["iq"])
    original = recordings._open_recording
    created = False

    @contextlib.contextmanager
    def add_keep_after_open(root, relative, expected, **kwargs):
        nonlocal created
        with original(root, relative, expected, **kwargs) as opened:
            if not created:
                created = True
                (data / "iq/2026-11-01/.keep").write_text("")
            yield opened

    monkeypatch.setattr(recordings, "_open_recording", add_keep_after_open)
    result = rec.delete(plan["token"], older_than_s=10 * 86400, folders=["iq"])
    assert result["deleted"] == 0 and any(".keep" in error for error in result["errors"])
    assert (data / "iq/2026-11-01/a.cu8").exists()


def test_delete_revalidates_sigmf_protection_from_held_metadata(tmp_path, monkeypatch):
    data = _data(tmp_path)
    rec = recordings.Recordings(data)
    rid = next(item["id"] for item in rec.items("recordings") if item["name"] == "aprs/c.sigmf")
    plan = rec.plan(ids=[rid])
    original = recordings._load_meta_fd
    reads = 0

    def becomes_annotated(fd, *args, **kwargs):
        nonlocal reads
        doc = original(fd, *args, **kwargs)
        reads += 1
        # The first held read permits staging; the commit-time read sees a
        # newly protected document. On Windows an actual pathname writer is
        # correctly excluded by the destructive handle, so model the observed
        # held-file state rather than depending on an invalid sharing pattern.
        if reads >= 2:
            doc["annotations"] = [{"core:sample_start": 0}]
        return doc

    monkeypatch.setattr(recordings, "_load_meta_fd", becomes_annotated)
    result = rec.delete(plan["token"], ids=[rid])
    assert result["deleted"] == 0 and any("annotated" in error for error in result["errors"])
    assert (data / "recordings/aprs/c.sigmf-data").exists()
    assert (data / "recordings/aprs/c.sigmf-meta").exists()


def test_metadata_budget_charges_bytes_grown_after_initial_fstat(tmp_path, monkeypatch):
    meta = tmp_path / "capture.sigmf-meta"
    meta.write_text('{"global": {"core:description": "grown metadata"}}')
    fd = os.open(meta, os.O_RDONLY)
    real_fstat = os.fstat
    first = True

    def stale_size(target_fd):
        nonlocal first
        current = real_fstat(target_fd)
        if target_fd == fd and first:
            first = False
            return SimpleNamespace(st_size=0)
        return current

    monkeypatch.setattr(recordings.os, "fstat", stale_size)
    try:
        with pytest.raises(recordings._MetadataError, match="byte limit"):
            recordings._load_meta_fd(fd, recordings._MetadataBudget(8))
    finally:
        os.close(fd)


def test_cumulative_metadata_budget_truncates_cleanup_scan(tmp_path, monkeypatch):
    data = tmp_path / "data"
    for name in ("a", "b"):
        _file(data / f"recordings/{name}.sigmf-data", 1, 86400)
        _file(
            data / f"recordings/{name}.sigmf-meta",
            0,
            86400,
            '{"global": {"core:description": "metadata"}}',
        )
    monkeypatch.setattr(recordings, "MAX_METADATA_TOTAL_BYTES", 50)
    rec = recordings.Recordings(data)
    overview = rec.overview()
    folder = next(row for row in overview["folders"] if row["name"] == "recordings")
    assert folder["truncated"] and "metadata byte limit" in folder["scan"]["reasons"]
    with pytest.raises(recordings.RecordingsError, match="scan limit"):
        rec.plan(older_than_s=0, folders=["recordings"])


def test_portable_recording_mutations_remain_available(tmp_path, monkeypatch):
    data = _data(tmp_path)
    monkeypatch.setattr(recordings.backup, "_secure_dirfd_available", lambda: False)
    rec = recordings.Recordings(data)
    rid = next(item["id"] for item in rec.items("recordings") if item["name"] == "aprs/c.sigmf")
    assert rec.keep(rid)["keep"]
    assert not rec.keep(rid, False)["keep"]
    plan = rec.plan(older_than_s=10 * 86400, folders=["iq"])
    result = rec.delete(plan["token"], older_than_s=10 * 86400, folders=["iq"])
    assert result["deleted"] == 1 and not result["errors"]


def test_recording_metadata_reads_are_bounded_and_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(recordings, "MAX_METADATA_BYTES", 64)
    d = tmp_path / "data"
    old = 30 * 86400
    _file(d / "recordings/huge.sigmf-data", 10, old)
    _file(d / "recordings/huge.sigmf-meta", 0, old, "{" + " " * 80 + "}")
    _file(d / "recordings/bad.sigmf-data", 10, old)
    _file(d / "recordings/bad.sigmf-meta", 0, old, '{"global": []}')

    rec = recordings.Recordings(d)
    items = {i["name"]: i for i in rec.items("recordings")}
    assert items["huge.sigmf"]["protected"] == "metadata too large"
    assert "global section" in items["bad.sigmf"]["protected"]
    plan = rec.plan(older_than_s=0, folders=["recordings"])
    assert plan["count"] == 0 and plan["skipped"]["protected"] == 2
    with pytest.raises(recordings.RecordingsError, match="metadata too large"):
        rec.keep(items["huge.sigmf"]["id"])


def test_recording_item_limit_keeps_newest_and_blocks_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(recordings, "MAX_SCAN_ITEMS_PER_FOLDER", 2)
    d = tmp_path / "data"
    for age, name in ((30, "old"), (20, "middle"), (10, "new")):
        _file(d / "iq" / f"{name}.cu8", 1, age * 86400)

    rec = recordings.Recordings(d)
    overview = rec.overview()
    iq = next(folder for folder in overview["folders"] if folder["name"] == "iq")
    assert overview["truncated"] and iq["truncated"]
    assert iq["scan"]["reasons"] == ["item limit"]
    assert [i["name"] for i in rec.items("iq", "newest")] == ["new.cu8", "middle.cu8"]
    with pytest.raises(recordings.RecordingsError, match="no cleanup was planned"):
        rec.plan(older_than_s=0, folders=["iq"])


def test_recording_walk_has_entry_and_depth_budgets(tmp_path, monkeypatch):
    d = tmp_path / "data"
    for n in range(12):
        _file(d / "iq" / f"many/{n:02}.cu8", 1, 86400)
    _file(d / "recordings/a/b/deep.cu8", 1, 86400)
    monkeypatch.setattr(recordings, "MAX_SCAN_ENTRIES_PER_FOLDER", 5)
    monkeypatch.setattr(recordings, "MAX_SCAN_DEPTH", 1)

    overview = recordings.Recordings(d).overview()
    states = {folder["name"]: folder["scan"] for folder in overview["folders"]}
    assert states["iq"]["entries"] == 5
    assert "folder entry limit" in states["iq"]["reasons"]
    assert "depth limit" in states["recordings"]["reasons"]


def test_cancelled_recording_scan_preserves_the_previous_cache(tmp_path):
    d = tmp_path / "data"
    _file(d / "iq/one.cu8", 1, 86400)
    rec = recordings.Recordings(d)
    assert len(rec.scan(now=100)["iq"]) == 1
    _file(d / "iq/two.cu8", 1, 86400)

    cancel = threading.Event()
    cancel.set()
    with pytest.raises(recordings.ScanCancelled):
        rec.scan(fresh=True, now=101, cancel=cancel)
    # A cancelled refresh never replaces a known-good snapshot.
    assert len(rec.scan(now=101)["iq"]) == 1
    cancel.clear()
    assert len(rec.scan(fresh=True, now=101, cancel=cancel)["iq"]) == 2


def test_parse_age_and_size():
    assert recordings.parse_age("14d") == 14 * 86400
    assert recordings.parse_age("12h") == 12 * 3600
    assert recordings.parse_age("2w") == 14 * 86400
    assert recordings.parse_age("3") == 3 * 86400
    assert recordings.parse_age("") is None
    assert recordings.parse_size("500M") == 500_000_000
    assert recordings.parse_size("2GB") == 2_000_000_000
    assert recordings.parse_size(None) is None
    for bad in ("x", "-1d", "inf"):
        with pytest.raises(recordings.RecordingsError):
            recordings.parse_age(bad)
    with pytest.raises(recordings.RecordingsError):
        recordings.parse_size("lots")


def _rec_client(tmp_path, allow=True):
    d = _data(tmp_path)
    config = SimpleNamespace(sections={"recordings": {"allow_delete": allow}})
    manager = SimpleNamespace(settings=SimpleNamespace(data_dir=d))
    ext = recordings.make_extension(SimpleNamespace(), config, manager)
    app = FastAPI()
    ext.routes(app)
    return d, TestClient(app)


def test_recordings_api(tmp_path):
    _d, c = _rec_client(tmp_path)
    o = c.get("/api/recordings").json()
    assert o["allow_delete"] and o["count"] == 6
    item_response = c.get("/api/recordings/items?folder=iq").json()
    items = item_response["items"]
    assert len(items) == 3
    assert item_response["scan"]["truncated"] is False
    assert c.get("/api/recordings/items?folder=etc").status_code == 400
    body = {"folders": ["iq"], "older_than": "10d"}
    p = c.post("/api/recordings/preview", json=body).json()
    assert p["count"] == 1
    assert c.post("/api/recordings/delete", json={**body, "token": "x"}).status_code == 409
    r = c.post("/api/recordings/delete", json={**body, "token": p["token"]}).json()
    assert r["deleted"] == 1
    assert c.post("/api/recordings/preview", json={}).status_code == 400
    assert c.post("/api/recordings/preview", json={"older_than": "soon"}).status_code == 400
    c_id = next(i["id"] for i in c.get("/api/recordings/items?folder=recordings").json()["items"])
    assert c.post("/api/recordings/keep", json={"id": c_id}).json()["keep"]
    assert c.post("/api/recordings/keep", json={"id": "zz"}).status_code == 404


def test_recordings_api_delete_can_be_off(tmp_path):
    _, c = _rec_client(tmp_path, allow=False)
    assert c.get("/api/recordings").json()["allow_delete"] is False
    body = {"older_than": "1d"}
    p = c.post("/api/recordings/preview", json=body).json()
    assert c.post("/api/recordings/delete", json={**body, "token": p["token"]}).status_code == 403


def test_recordings_cli(tmp_path):
    d = _data(tmp_path)
    out = io.StringIO()
    assert cli.main(["recordings", "--data", str(d)], out=out) == 0
    assert "iq" in out.getvalue() and "projects" not in out.getvalue()
    out = io.StringIO()
    assert (
        cli.main(["recordings", "--data", str(d), "list", "--folder", "recordings"], out=out) == 0
    )
    assert "annotated" in out.getvalue()
    out = io.StringIO()
    assert cli.main(["recordings", "--data", str(d), "clean", "--older-than", "10d"], out=out) == 0
    assert "Nothing deleted" in out.getvalue() and (d / "iq/2026-11-01/a.cu8").exists()
    out = io.StringIO()
    args = [
        "recordings",
        "--data",
        str(d),
        "clean",
        "--older-than",
        "10d",
        "--folder",
        "iq",
        "--yes",
    ]
    assert cli.main(args, out=out) == 0
    assert "Deleted 1" in out.getvalue() and not (d / "iq/2026-11-01/a.cu8").exists()
    assert cli.main(["recordings", "--data", str(d), "clean"], out=io.StringIO()) == 2
    rid = next(i for i in recordings.Recordings(d).items("recordings") if not i["protected"])["id"]
    assert cli.main(["recordings", "--data", str(d), "keep", rid], out=io.StringIO()) == 0
    assert cli.main(["recordings", "--data", str(d), "keep", rid, "--undo"], out=io.StringIO()) == 0
    assert cli.main(["recordings", "--data", str(d), "keep", "nope"], out=io.StringIO()) == 1


def test_json_file_round_trip(tmp_path):
    f = JsonFile(tmp_path / "x" / "n.json")
    assert f.load() == {}
    f.update("a", {"name": "A"})
    assert JsonFile(tmp_path / "x" / "n.json").load() == {"a": {"name": "A"}}
    f.update("a", None)
    assert f.load() == {}
    (tmp_path / "x" / "n.json").write_text("not json")
    os.utime(tmp_path / "x" / "n.json", (1, 1))
    assert f.load() == {}
