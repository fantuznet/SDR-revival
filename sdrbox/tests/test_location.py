"""The position set from the dashboard (sdrbox.location) and the suite restart."""

import json
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import config as cfg
from sdrbox import location


@pytest.fixture
def own(tmp_path, monkeypatch):
    p = tmp_path / "lib" / "location.yaml"
    p.parent.mkdir()
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(p))
    return p


def test_write_read_clear(own):
    assert location.read() is None and location.writable() is None
    e = location.write("46.1234567", 7.5, 812)
    assert (e["lat"], e["lon"], e["alt"]) == (46.123457, 7.5, 812.0) and e["set"]
    assert location.read() == {"lat": 46.123457, "lon": 7.5, "alt": 812.0, "set": e["set"]}
    assert "stations file" in own.read_text()  # says what it is when opened by hand
    # A new place without a height keeps the old height.
    assert location.write(45, 6)["alt"] == 812.0
    for bad in ((91, 0), ("x", 0), (0, 181)):
        with pytest.raises(location.LocationError):
            location.write(*bad)
    with pytest.raises(location.LocationError):
        location.write(1, 2, "high")
    assert location.clear() and not own.exists() and not location.clear()


def test_broken_or_odd_files_are_ignored(own):
    for text in ("lat: 99\nlon: 0\n", "- 1\n- 2\n", "lat: [\n", "lat: 1\n"):
        own.write_text(text)
        assert location.read() is None, text


def test_not_writable(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(tmp_path / "missing" / "location.yaml"))
    assert "missing" in location.writable()
    with pytest.raises(location.LocationError):
        location.write(1, 2)


def test_the_stations_file_sees_it(own, tmp_path):
    st = tmp_path / "stations.yaml"
    st.write_text("devices: {}\nstations: {}\nlocation: {lat: 47.0, lon: 8.0, alt: 410}\n")
    assert cfg.load(st).sections["location"] == {"lat": 47.0, "lon": 8.0, "alt": 410}
    location.write(46.0, 7.0)
    assert cfg.load(st).sections["location"] == {"lat": 46.0, "lon": 7.0, "alt": 410}
    assert location.source({"location": {"lat": 47.0, "lon": 8.0}}) == "dashboard"
    # A stations file without location: gets one.
    st.write_text("devices: {}\nstations: {}\n")
    assert cfg.load(st).sections["location"] == {"lat": 46.0, "lon": 7.0}
    location.clear()
    assert "location" not in cfg.load(st).sections
    assert location.source({}) is None
    assert location.source({"location": {"lat": 1, "lon": 2}}) == "stations file"


def test_listeners_are_shared():
    m = SimpleNamespace()
    a = location.listeners(m)
    a.append(print)
    assert location.listeners(m) is a and m.location_listeners == [print]
    assert location.listeners(object()) == []  # no attributes: a fresh list each time


def _suite_app():
    ext = location.make_extension(SimpleNamespace(), None, None)
    app = FastAPI()
    ext.routes(app)
    return TestClient(app), ext


def test_restart_needs_the_unit(tmp_path, monkeypatch):
    monkeypatch.setattr(location, "REQUEST_UNIT", tmp_path / "missing.path")
    c, _ = _suite_app()
    got = c.get("/api/suite").json()
    assert not got["restart"] and "systemctl restart sdrbox" in got["reason"]
    r = c.post("/api/suite/restart", json={})
    assert r.status_code == 409 and "by hand" in r.json()["detail"]


def test_restart_writes_the_request(tmp_path, monkeypatch):
    unit = tmp_path / "sdrbox-suite-restart.path"
    unit.write_text("[Path]\n")
    req = tmp_path / "suite-restart"
    monkeypatch.setattr(location, "REQUEST_UNIT", unit)
    monkeypatch.setattr(location, "REQUEST_FILE", req)
    c, ext = _suite_app()
    assert c.get("/api/suite").json()["restart"]
    r = c.post("/api/suite/restart", json={"reason": "station position changed"})
    assert r.status_code == 200 and r.json()["queued"]
    body = json.loads(req.read_text())
    assert body["reason"] == "station position changed" and body["time"] > 0
    # Not twice in a row (a double click, two open dashboards).
    assert c.post("/api/suite/restart", json={}).status_code == 429
    ext.last = 0
    assert c.post("/api/suite/restart", content=b"not json").status_code == 200
    assert json.loads(req.read_text())["reason"] == "dashboard"
    assert c.get("/api/suite").json()["last"]["reason"] == "dashboard"


def test_restart_folder_not_writable(tmp_path, monkeypatch):
    unit = tmp_path / "u.path"
    unit.write_text("")
    monkeypatch.setattr(location, "REQUEST_UNIT", unit)
    monkeypatch.setattr(location, "REQUEST_FILE", tmp_path / "nope" / "suite-restart")
    assert "not writable" in location.restart_ready()


def test_editor_keeps_the_dashboard_position(own, tmp_path):
    from sdrbox.editor import StationsFile

    st = tmp_path / "stations.yaml"
    st.write_text(
        "devices:\n  rtl0: {match: {driver: rtlsdr}}\nstations: {}\nlocation: {lat: 47.0, lon: 8.0}\n"
    )
    (tmp_path / "b").mkdir()
    location.write(45.0, 6.0)
    saved = StationsFile(st, tmp_path / "b").upsert("fm", {"device": "rtl0", "run": "free"})
    # The file keeps its own location:, the running config the dashboard's.
    assert yaml.safe_load(st.read_text())["location"] == {"lat": 47.0, "lon": 8.0}
    assert saved.config.sections["location"] == {"lat": 45.0, "lon": 6.0}


def test_a_schedule_of_passes_does_not_stop_an_edit(tmp_path, monkeypatch):
    """The position a satellite schedule needs may be the dashboard's as well."""
    from sdrbox.editor import EditError, StationsFile

    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(tmp_path / "location.yaml"))
    path = tmp_path / "stations.yaml"
    path.write_text(
        "devices: {r: {match: {driver: airspy}}}\n"
        "stations: {m: {device: r, run: recorder, freq: 137.9M}}\n"
        "schedules: {passes: {station: m, satellites: [METEOR-M2-4]}}\n"
    )
    fields = {"device": "r", "run": "recorder", "freq": "137.1M"}
    with pytest.raises(EditError, match="location"):
        StationsFile(path).upsert("m", fields)
    location.write(47.4, 8.5)
    assert StationsFile(path).upsert("m", fields).config.stations["m"].freq == 137_100_000
