"""Dashboard clock operations on simulated HID reports only."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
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


TELEMETRY = "/api/gpsdo/telemetry"
SAMPLE = {"serial": "classic"}
POLL = {**SAMPLE, "ask": True}


def test_passive_telemetry_uses_dashboard_auth_and_needs_no_edit_rights(clock):
    from sdrbox.web import create_app
    from test_bodnar_ubx import packets, pvt, sat

    _, ext, hid = clock
    ext.stations_file = None
    hid.frames = packets(pvt() + sat())
    app = create_app(ext.manager, extensions=[ext], token="test")
    # No app lifespan here, so no receiver or periodic health worker starts.
    client = TestClient(app)
    try:
        headers = {"X-Sdrbox": "1", "Authorization": "Bearer test"}
        assert client.post(TELEMETRY, json=SAMPLE).status_code == 403
        assert client.post(TELEMETRY, json=SAMPLE, headers={"X-Sdrbox": "1"}).status_code == 401
        response = client.post(TELEMETRY, json=SAMPLE, headers=headers)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        result = response.json()
        assert result["fix"] == "3D" and result["satellites"][0]["cno"] == 43
        assert "location" not in response.text and not hid.sent and hid.closed
    finally:
        client.close()


def test_receiver_poll_needs_origin_token_and_edit_permission(clock):
    from sdrbox.web import create_app

    _, ext, hid = clock
    ext.stations_file = None
    ext.bodnar_finder = lambda: pytest.fail("unauthorised clock scan")
    client = TestClient(create_app(ext.manager, extensions=[ext], token="test"))
    try:
        headers = {"X-Sdrbox": "1", "Authorization": "Bearer test"}
        bad_origin = {**headers, "Origin": "https://other.invalid"}
        assert client.post(TELEMETRY, json=POLL).status_code == 403
        assert client.post(TELEMETRY, json=POLL, headers={"X-Sdrbox": "1"}).status_code == 401
        assert client.post(TELEMETRY, json=POLL, headers=bad_origin).status_code == 403
        assert client.post(TELEMETRY, json=POLL, headers=headers).status_code == 403
        assert not hid.sent and not hid.closed
    finally:
        client.close()


def test_explicit_poll_has_no_settings_commands_and_reuses_sample_budget(clock, monkeypatch):
    from test_bodnar_ubx import packets, pvt, svinfo

    client, _, hid = clock
    hid.frames = [bytes(64)]
    send = hid.set_feature

    def reply(data):
        send(data)
        assert data[1] == bodnar.CMD_UBX and not any(data[4:])
        response = {b"\x01\x07": pvt(), b"\x01\x30": svinfo((5, 1, 40))}
        hid.frames.extend(packets(response[data[2:4]]))

    monkeypatch.setattr(hid, "set_feature", reply)
    response = client.post(TELEMETRY, json=POLL)
    assert response.status_code == 200
    result = response.json()
    assert result["fix_ok"] and result["clock"]["sat_lock"] is False
    assert result["seen"] == 1 and "location" not in response.text
    assert [cmd[2:4] for cmd in hid.sent] == [b"\x01\x07", b"\x01\x30"]
    assert hid.closed and hid.settings == SETTINGS
    assert client.post(TELEMETRY, json=SAMPLE).status_code == 429


def test_query_revalidates_config_and_refuses_old_firmware(clock):
    client, ext, hid = clock
    ext.stations_file.path.write_text("gpsdo: {}")
    assert client.post(TELEMETRY, json=POLL).status_code == 409
    ext.stations_file.path.write_text(CONFIG)
    ext._telemetry_after -= clockref.TELEMETRY_INTERVAL
    ext.bodnar_finder = lambda: [replace(device(serial="classic"), firmware="1.05")]
    assert client.post(TELEMETRY, json=POLL).status_code == 422
    assert not hid.sent and not hid.closed
    assert not ext._gnss_lock.locked() and not ext._gpsdo_lock.locked()


def test_poll_excludes_status_reads_and_refuses_duplicate_targets(clock):
    client, ext, hid = clock
    with ext._gnss_lock:
        assert client.post(TELEMETRY, json=POLL).status_code == 409
        assert ext._gnss_lock.locked()
    ext._telemetry_after -= clockref.TELEMETRY_INTERVAL
    ext.bodnar_finder = lambda: [device(serial="classic"), device(serial="CLASSIC")]
    assert client.post(TELEMETRY, json=POLL).status_code == 404
    assert not hid.sent and not hid.closed
    assert not ext._gnss_lock.locked() and not ext._gpsdo_lock.locked()


def test_receiver_sample_discarded_if_configuration_changes(clock, monkeypatch):
    client, ext, hid = clock
    send = hid.set_feature

    def concurrent_change(data):
        send(data)
        ext.stations_file.path.write_text("gpsdo: {}")

    monkeypatch.setattr(hid, "set_feature", concurrent_change)
    hid.frames = [bytes(64)]
    response = client.post(TELEMETRY, json=POLL)
    assert response.status_code == 409 and "configuration changed" in response.json()["detail"]
    assert hid.closed and len(hid.sent) == 1 and hid.sent[0][1] == bodnar.CMD_UBX
    assert not ext._gnss_lock.locked() and not ext._gpsdo_lock.locked()


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"serial": ""},
        {"serial": "/dev/hidraw0"},
        {"serial": 7},
        {"serial": " "},
        {"serial": "a" * 41},
        {"serial": "classic\n"},
        {"serial": ["classic"]},
        {"serial": "0000000000", "ask": True},
        {**SAMPLE, "ask": "true"},
        {**SAMPLE, "ask": 1},
        {**SAMPLE, "ask": None},
        {**POLL, "stream": True},
        {**SAMPLE, "activate": True},
    ],
)
def test_invalid_telemetry_request_never_scans(clock, body):
    client, ext, _ = clock
    ext.bodnar_finder = lambda: pytest.fail("invalid request started a scan")
    assert client.post(TELEMETRY, json=body).status_code == 422


def test_telemetry_refuses_simulation_and_wrong_identity(clock):
    client, ext, _ = clock
    ext.bodnar_finder = lambda: pytest.fail("simulated or mismatched clock was scanned")
    ext.simulated = True
    assert client.post(TELEMETRY, json=SAMPLE).status_code == 403
    ext.simulated = False
    assert client.post(TELEMETRY, json={"serial": "other"}).status_code == 409


def test_ambiguous_feeds_with_newer_clock_disable_control_and_telemetry(clock):
    client, ext, hid = clock
    ext.stations_file.path.write_text(CONFIG.replace("  serial: classic\n", ""))
    ext.gpsdo_conf = bodnar.GpsdoConf(feeds={1: ["airspy"]})
    ext.bodnar_finder = lambda: [device(serial="classic"), device(pid="2444", serial="other")]
    assert client.post(IDENTIFY).status_code == 409
    assert client.post(TELEMETRY, json=SAMPLE).status_code == 409
    assert not hid.sent and not hid.closed


@pytest.mark.parametrize("devices", [[], [device(pid="2444", serial="classic")]])
def test_missing_or_unsupported_clock_does_not_open_hid_or_repeat_scan(clock, devices):
    client, ext, hid = clock
    ext.bodnar_finder = lambda: devices
    assert client.post(TELEMETRY, json=SAMPLE).status_code == 404
    ext.bodnar_finder = lambda: pytest.fail("failed lookup should enforce cooldown")
    assert client.post(TELEMETRY, json=SAMPLE).status_code == 429
    assert not hid.sent and not hid.closed


def test_telemetry_discards_sample_if_model_changed_at_same_path(clock):
    client, ext, hid = clock
    devices = iter([[device(serial="classic")], [device(pid=bodnar.MINI, serial="classic")]])
    ext.bodnar_finder = lambda: next(devices)
    response = client.post(TELEMETRY, json=SAMPLE)
    assert response.status_code == 409 and "changed" in response.json()["detail"]
    assert hid.closed and not hid.sent


def test_telemetry_busy_releases_slot(clock):
    client, ext, hid = clock
    with ThreadPoolExecutor(max_workers=1) as pool, bodnar._open_lock:
        # Releasing the lock on timeout must not strand the test worker.
        future = pool.submit(client.post, TELEMETRY, json=SAMPLE)
        assert future.result(timeout=3).status_code == 409
    assert not ext._gpsdo_lock.locked() and not hid.closed


@pytest.mark.fault
def test_telemetry_disconnect_and_cooldown_bound_all_clocks(clock, monkeypatch):
    client, ext, hid = clock
    entered, resume = Event(), Event()
    read = hid.read_input

    def disconnect(*args):
        entered.set()
        assert resume.wait(5)
        raise OSError("private device information")

    monkeypatch.setattr(hid, "read_input", disconnect)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, TELEMETRY, json=SAMPLE)
        try:
            assert entered.wait(5)
            assert client.post(TELEMETRY, json=SAMPLE).status_code == 409
            assert client.post(IDENTIFY).status_code == 409
        finally:
            resume.set()
        failed = first.result(timeout=5)
    assert failed.status_code == 503 and "private" not in failed.text
    assert hid.closed and not hid.sent and not ext._gpsdo_lock.locked()
    with monkeypatch.context() as pause:
        pause.setattr(ext, "bodnar_finder", lambda: pytest.fail("cooldown must precede scan"))
        assert client.post(TELEMETRY, json={"serial": "other"}).status_code == 429
    ext._telemetry_after -= clockref.TELEMETRY_INTERVAL
    monkeypatch.setattr(hid, "read_input", read)
    response = client.post(TELEMETRY, json=SAMPLE)
    assert response.status_code == 200 and not response.json()["available"]
    assert client.post(TELEMETRY, json=SAMPLE).status_code == 429
