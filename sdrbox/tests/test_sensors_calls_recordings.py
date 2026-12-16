"""Sensors panel, callsign log and the recordings cleanup (panels, API, CLI)."""

import contextlib
import io
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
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
    rows.append((now - 300, "ism", {"model": "Toyota-TPMS", "id": "aa", "pressure_PSI": 32}))
    for k in range(4):
        rows.append(
            (now - 600 + k, "ism", {"model": "Schrader-TPMS", "id": "bb", "pressure_kPa": 230})
        )
    rows.append((now - 200, "ism", {"model": "Oneoff-Sensor", "id": 5, "temperature_C": 1}))
    return rows


def _store(tmp_path, rows):
    st = Store(tmp_path / "messages.db")
    for ts, station, data in rows:
        st.add(station, data, ts, "rtl_433" if station == "ism" else "direwolf")
    return st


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
    assert (
        by["Schrader-TPMS/bb"]["tpms"]
        and by["Schrader-TPMS/bb"]["metrics"]["pressure"]["value"] == 2300
    )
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
    assert callsigns.country("ZZ9ZZ") is None
    assert callsigns.base_call("hb9xyz-9") == "HB9XYZ"


WSPR = """\
261214 0102  -12  0.2   14.097104  0  K1ABC FN42 37
261214 0104  -25  0.1    7.040123  0  HB9XYZ JN47 23
"""


def _calls_client(tmp_path, now):
    sys.path.insert(0, str(ROOT))  # sdrdsp lives at the repository root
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
    sys.path.insert(0, str(ROOT))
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
    items = c.get("/api/recordings/items?folder=iq").json()["items"]
    assert len(items) == 3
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
