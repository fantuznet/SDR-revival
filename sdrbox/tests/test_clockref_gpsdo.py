"""Dashboard clock operations on simulated HID reports only."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_bodnar import SETTINGS, FakeHid, device

from sdrbox import bodnar, clockref
from sdrbox import config as cfg

SET = "/api/gpsdo/settings"
IDENTIFY = "/api/gpsdo/identify?output=1"
CONFIG = """\
gpsd: false
devices:
  airspy: {match: {driver: airspy}}
gpsdo:
  serial: classic
  feeds: {1: airspy}
"""


@pytest.fixture
def clock(tmp_path):
    path = tmp_path / "stations.yaml"
    path.write_text(CONFIG)
    args = SimpleNamespace(config=path, allow_edit=True)
    ext = clockref.make_extension(args, cfg.load(path), SimpleNamespace(resolved={}))
    ext.simulated = False
    ext.sysfs = ext.pps_root = tmp_path
    hid = FakeHid(SETTINGS)
    ext.bodnar_opener = hid
    ext.bodnar_finder = lambda: [device(serial="CLASSIC")]
    ext.bodnar_reader = lambda: bodnar.snapshot(ext.bodnar_finder(), hid)
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as client:
        yield client, ext, hid


@pytest.mark.parametrize("flag", ["confirm_drive", "dry_run"])
@pytest.mark.parametrize("value", ["false", "true", 1, 0, None])
def test_write_flags_require_json_booleans(clock, flag, value):
    client, _, hid = clock
    response = client.post(SET, json={"drive_ma": 16, "confirm_drive": True, flag: value})
    assert response.status_code == 422 and flag in response.json()["detail"]
    assert not hid.sent


def test_confirm_drive_applies_only_to_shared_drive(clock):
    client, _, hid = clock
    view = client.get("/api/clock").json()
    assert view["gpsdo_serial"] == "classic" and view["gpsdo_editing"]
    change = {"drive_ma": 16, "serial": "CLASSIC"}
    response = client.post(SET, json=change)
    assert response.status_code == 422 and "airspy" in response.json()["detail"]
    change["confirm_drive"] = True
    assert client.post(SET, json={**change, "out1": False}).status_code == 422
    assert client.post(SET, json={**change, "dry_run": True}).status_code == 200
    assert not hid.sent
    response = client.post(SET, json=change)
    assert response.status_code == 200 and len(hid.sent) == 1
    assert response.json()["bodnar"][0]["settings"]["drive_ma"] == 16


@pytest.mark.parametrize("text", ["invalid: [", "", "gpsdo: {feeds: {1: missing}}", "gpsdo: {}"])
def test_both_operations_refuse_invalid_or_changed_configuration(clock, text):
    client, ext, hid = clock
    ext.stations_file.path.write_text(text)
    ext.bodnar_finder = lambda: pytest.fail("no device selection with unsafe configuration")
    assert client.post(SET, json={"out2": False}).status_code == 409
    assert client.post(IDENTIFY).status_code == 409
    assert not hid.sent
    assert not ext._gpsdo_lock.locked()


def test_invalid_startup_configuration_never_enables_settings(clock):
    _, ext, _ = clock
    args = SimpleNamespace(config=ext.stations_file.path, allow_edit=True)
    invalid = cfg.Config(devices={}, stations={}, sections={"gpsdo": {"unknown": "value"}})
    fresh = clockref.make_extension(args, invalid, ext.manager)
    fresh.simulated = False
    fresh.sysfs = fresh.pps_root = ext.sysfs
    fresh.gpsd_reader = lambda target: {}
    fresh.bodnar_reader = lambda: []
    fresh.bodnar_finder = lambda: pytest.fail("must restart after invalid startup configuration")
    fresh.stations_file.path.write_text("gpsdo: {}")
    assert not fresh.view()["gpsdo_editing"]
    with pytest.raises(clockref.ClockError):
        fresh.gpsdo_change({"out2": False})


def test_serial_cannot_override_configured_clock_or_bind_ambiguous_feeds(clock):
    client, ext, hid = clock
    ext.bodnar_finder = lambda: [device(serial="CLASSIC"), device(serial="OTHER")]
    assert client.post(SET, json={"serial": "OTHER", "out2": False}).status_code == 409
    assert client.post(IDENTIFY + "&serial=OTHER").status_code == 409
    ext.stations_file.path.write_text(CONFIG.replace("  serial: classic\n", ""))
    ext.gpsdo_conf = bodnar.GpsdoConf(feeds={1: ["airspy"]})
    assert client.post(SET, json={"serial": "OTHER", "out2": False}).status_code == 409
    assert not hid.sent


def test_serial_cannot_be_a_reused_device_path(clock):
    client, ext, hid = clock
    ext.stations_file.path.write_text("gpsdo: {}")
    ext.gpsdo_conf = bodnar.GpsdoConf()
    path = ext.bodnar_finder()[0].path
    assert client.post(SET, json={"serial": path, "out2": False}).status_code == 422
    assert not hid.sent


def test_missing_and_duplicate_clocks_never_open_hid(clock):
    client, ext, hid = clock
    ext.bodnar_finder = lambda: []
    assert client.post(SET, json={"out2": False}).status_code == 404
    ext.bodnar_finder = lambda: [device(serial="classic"), device(serial="CLASSIC")]
    assert client.post(IDENTIFY).status_code == 404
    assert not hid.sent


def test_no_edits_in_simulation_or_without_a_writable_file(clock):
    client, ext, hid = clock
    ext.simulated = True
    assert not client.get("/api/clock").json()["gpsdo_editing"]
    assert client.post(IDENTIFY).status_code == 403
    ext.simulated = False
    ext.stations_file.path.unlink()
    assert not client.get("/api/clock").json()["gpsdo_editing"]
    assert client.post(SET, json={"out2": False}).status_code == 403
    assert not hid.sent


@pytest.mark.fault
def test_partial_write_invalidates_cached_settings_and_releases_locks(clock, monkeypatch):
    client, ext, hid = clock
    assert client.get("/api/clock").json()["bodnar"][0]["settings"]["drive_ma"] == 8
    send = hid.set_feature
    entered, resume = Event(), Event()

    def interrupt(data):
        if data[1] == bodnar.CMD_OUTPUT:
            entered.set()
            assert resume.wait(5)
            raise bodnar.BodnarError("Simulated interrupted output command")
        send(data)

    monkeypatch.setattr(hid, "set_feature", interrupt)
    change = {"drive_ma": 16, "confirm_drive": True, "out2": False}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.post, SET, json=change)
        try:
            assert entered.wait(5)
            assert ext._gnss_lock.locked()
            assert client.post(IDENTIFY).status_code == 409
            assert client.post(SET, json=change).status_code == 409
            reading = pool.submit(client.get, "/api/clock")
        finally:
            resume.set()
        response = first.result(timeout=5)
        assert response.status_code == 422 and "interrupted" in response.json()["detail"]
        settings = reading.result(timeout=5).json()["bodnar"][0]["settings"]
    assert settings["drive_ma"] == 16 and settings["outputs"][1]["enabled"]
    assert len(hid.sent) == 1 and hid.closed
    assert client.post(IDENTIFY).status_code == 200
