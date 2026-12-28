"""Hardware exports use previously observed data. All device replies are synthetic."""

import asyncio
import json
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sdrbox.config import Config, DeviceSpec, Resolved, Station
from sdrbox.inventory import Device, SimulatedBackend
from sdrbox.manager import Manager
from sdrbox.supervisor import Job
from sdrbox.web import create_app

from sdrbox import clockref, gpsdo, metrics, qualification, system

URL = "/api/system/qualification.json"
SECRET = "private-station"
SERIAL = "a74068c82f531693"


def forbidden(*args, **kwargs):
    pytest.fail("the download must not touch a radio, a cache file or a diagnostic probe")


@pytest.fixture
def manager():
    spec = DeviceSpec("private-device", {"driver": "airspy"}, bias_tee=False, ppm=-2.125)
    station = Station(SECRET, spec.name, "sdrdsp", rate=2_500_000, extra={"bias_tee": True})
    config = Config({spec.name: spec}, {SECRET: station}, {"location": {"lat": 47.3705}})
    backend = SimpleNamespace(enumerate=lambda: [Device("airspy", SERIAL, SECRET)])
    manager = Manager(config, backend)
    backend.enumerate = forbidden
    return manager


def make_app(manager):
    ext = system.make_extension(SimpleNamespace(), manager.config, manager)
    return create_app(manager, extensions=[ext], autostart=False, token=SECRET)


def test_auth_download_headers_and_missing_evidence(manager, monkeypatch):
    monkeypatch.setattr(system, "diagnostics", forbidden)
    client = TestClient(make_app(manager))
    assert client.get(URL).status_code == 401
    client.headers["Authorization"] = "Bearer " + SECRET
    assert client.get(URL, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    response = client.get(URL)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.headers["content-disposition"] == 'attachment; filename="sdrbox-hardware.json"'
    assert "no-store" in response.headers["cache-control"]
    data = response.json()
    assert data["schema"] == 1 and data["simulated"] is False
    assert data["gpsdo"] is data["usb_error_lines"] is None
    (radio,) = data["radios"]
    assert radio["driver"] == "airspy" and radio["configured_ppm"] == -2.125
    assert radio["last_idle_probe"] is radio["active_job"] is None
    assert radio["bias_tee_default"] is False


def test_cached_evidence_and_job_are_allowlisted(manager, tmp_path, monkeypatch):
    usb = dict(kind="airspy", serial=SERIAL, speed="480", hubs=2, busnum="1", devnum="2")
    monkeypatch.setattr(clockref.fw, "usb_devices", lambda root: [usb])
    monkeypatch.setattr(clockref.fw, "holders", lambda *args: [])
    device = manager.resolved["private-device"].device

    def tools(argv, timeout):
        if argv[0] == "airspy_info":
            return 0, (
                "Found AirSpy board 1\nBoard ID Number: 0 (AIRSPY)\n"
                f"Firmware Version: AirSpy R2 v1.2.3\nSerial Number: 0x{SERIAL}\n"
            )
        assert argv[0] == "airspy_si5351c"
        register = int(argv[argv.index("-n") + 1])
        return 0, f"[{register:3d}] -> 0x{12 if register == 15 else 0:02x}\n"

    clock = clockref.ClockExtension(
        manager,
        gpsdo.GpsdTarget(enabled=False),
        cache=clockref.Cache([tmp_path / "cached.json"]),
        simulated=False,
        runner=tools,
        sysfs=tmp_path,
        pps_root=tmp_path,
        bodnar_reader=lambda: [],
    )
    clock.attach(manager)
    clock.probe("private-device")
    clock.bodnar_reader = clock.runner = clock.gnss = clock.cache.load = forbidden
    usb_clock = {
        "product_id": "2210",
        "name": SECRET,
        "serial": SERIAL,
        "firmware": "0.9",
        "usb_port": SECRET,
        "error": SECRET,
        "status": {"sat_lock": True, "pll_lock": False, "loss_count": 4, "lat": 47.3705},
        "settings": {
            "raw": SECRET,
            "drive_ma": 8,
            "outputs": [{"n": 1, "enabled": True, "hz": 10_000_000, "text": SECRET}],
        },
    }
    clock._gnss = (time.time() - 30, {"bodnar": [usb_clock], "gpsd": {"host": SECRET}})
    counts = metrics.MetricsExtension(manager, kernel_cmd=["never-called"])
    counts.attach(manager)
    counts.kernel_line(f"usb 1-1: USB disconnect, {SECRET}")
    counts._on_line(SECRET, time.time(), "overflow")
    manager.leases.acquire(device.key, SECRET)
    job = Job(SECRET, device.key, ["cmd", SECRET], state="running", restarts=2)
    manager.supervisor._jobs[SECRET] = job
    job.log.append(SECRET)

    text = qualification.report(manager, False).decode()
    for private in (SECRET, SERIAL, "private-device", "47.3705", '"gpsd"', "never-called"):
        assert private not in text
    data = json.loads(text)
    assert data["gpsdo_age_s"] >= 30 and data["usb_error_lines"] is None
    (gps,) = data["gpsdo"]
    assert gps["gps_lock"] and not gps["pll_lock"]
    assert gps["model"] == "LBE-1418" and gps["firmware"] == "0.9"
    assert gps["outputs"] == [{"output": 1, "enabled": True, "hz": 10_000_000}]
    (radio,) = data["radios"]
    probe = radio["last_idle_probe"]
    assert probe["source"] == "external" and probe["firmware"] == "v1.2.3"
    assert probe["usb_mbps"] == 480 and probe["usb_hubs"] == 2
    active = radio["active_job"]
    assert active["restarts"] == 2 and active["station_overflow_lines"] == 1
    assert active["configured_rate_sps"] == 2_500_000 and active["bias_tee_requested"]
    assert active["stalls"] is None and manager.leases.holder(device.key) == SECRET
    with clock._gpsdo_lock, clock._probe_lock:
        busy = json.loads(qualification.report(manager, False))
        assert busy["gpsdo"] is busy["radios"][0]["last_idle_probe"] is None
    for changed in (replace(device, serial="new"), replace(device, extra=(("node", SECRET),))):
        prior = manager.resolved["private-device"]
        manager.resolved["private-device"] = replace(prior, device=changed)
        row = json.loads(qualification.report(manager, False))["radios"][0]
        assert row["last_idle_probe"] is row["active_job"] is None


def test_usb_counter_requires_a_live_watcher_and_real_inventory(manager, monkeypatch):
    counts = metrics.MetricsExtension(manager, kernel_cmd=["fake-journal"])
    counts.attach(manager)

    def exported(simulated=False):
        return json.loads(qualification.report(manager, simulated))["usb_error_lines"]

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("journal unavailable")

    def follow(stream):
        assert exported() == 0
        yield "usb 1-1: USB disconnect"
        assert exported() == 1
        assert exported(simulated=True) is None

    assert exported() is None
    monkeypatch.setattr(metrics.subprocess, "Popen", unavailable)
    counts._watch_kernel()
    assert exported() is None
    monkeypatch.setattr(metrics.subprocess, "Popen", lambda *a, **kw: SimpleNamespace(stdout=None))
    monkeypatch.setattr(metrics, "bounded_output_lines", follow)
    counts._watch_kernel()
    assert counts.usb_errors == 1 and exported() is None  # EOF, no longer monitoring


def test_simulation_and_bounds(manager):
    manager.clock_evidence = forbidden
    manager.backend = SimulatedBackend()
    assert json.loads(qualification.report(manager, False))["simulated"]
    manager.resolved = {
        str(i): Resolved(DeviceSpec(SECRET, {"driver": SECRET}), None)
        for i in range(qualification.MAX_RADIOS + 1)
    }
    manager.backend = None
    clocks = [
        {
            "product_id": "2444",
            "firmware": "0.9-" + SERIAL,
            "settings": {"outputs": [{"n": 1, "hz": float("inf")}] * 5},
        }
    ] * 16
    manager.clock_evidence = lambda: ({}, (time.time(), {"bodnar": clocks}))
    payload = qualification.report(manager, False)
    assert len(payload) <= qualification.MAX_BYTES and SECRET.encode() not in payload
    result = json.loads(payload)
    assert result["truncated"] and len(result["radios"]) == qualification.MAX_RADIOS
    assert len(result["gpsdo"]) == 8 and result["gpsdo"][0]["firmware"] is None
    outputs = result["gpsdo"][0]["outputs"]
    assert len(outputs) == 2 and outputs[0]["hz"] is None


@pytest.mark.parametrize("url", [URL, "/api/system/receivers"])
def test_download_slots_cover_send_failure_and_oversize(manager, monkeypatch, url):
    app = make_app(manager)
    route = next(r for r in app.routes if getattr(r, "path", None) == url)

    async def exercise():
        async def disconnect(*args):
            raise RuntimeError("broken connection")

        async def expect_failure(response):
            with pytest.raises((RuntimeError, ExceptionGroup)):
                await response({"type": "http"}, disconnect, disconnect)

        held = [await route.endpoint() for _ in range(qualification.DOWNLOAD_SLOTS)]
        with pytest.raises(HTTPException) as exhausted:
            await route.endpoint()
        assert exhausted.value.status_code == 429
        await expect_failure(held.pop())
        with monkeypatch.context() as ctx:
            ctx.setattr(qualification, "MAX_BYTES", 1)
            with pytest.raises(HTTPException) as large:
                await route.endpoint()
            assert large.value.status_code == 422
        await expect_failure(await route.endpoint())
        for response in held:
            await expect_failure(response)

    asyncio.run(exercise())


def test_named_receiver_snapshot_is_private_and_does_not_poll(manager):
    client = TestClient(make_app(manager))
    url = "/api/system/receivers"
    assert client.get(url).status_code == 401
    client.headers["Authorization"] = "Bearer " + SECRET
    assert client.get(url, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get("/api/status").json()["panel_pages"]["/static/receiverhealth.js"] == "home"

    def read():
        response = client.get(url)
        assert "no-store" in response.headers["cache-control"]
        assert "content-disposition" not in response.headers
        assert SERIAL not in response.text and "leak" not in response.text
        return response.json()["radios"][0]

    device = manager.resolved["private-device"].device
    assert read()["availability"] == "idle"
    manager.silent["private-device"] = "leak"
    assert read()["availability"] == "unresponsive"
    manager.silent.clear()
    manager.leases.acquire(device.key, SECRET)
    assert read()["availability"] == "busy"
    job = Job(SECRET, device.key, ["leak"], state="running")
    manager.supervisor._jobs[SECRET] = job
    job.log.append("leak")
    active = read()["active_job"]
    assert active["station"] == SECRET and active["decoder"] == "sdrdsp"
    assert active["messages"] is active["station_overflow_lines"] is None
    counts = metrics.MetricsExtension(manager, kernel_cmd=None)
    counts.attach(manager)
    counts.lost(SECRET, 3)
    manager.publish(SECRET, {"content": "leak"})
    active = read()["active_job"]
    assert active["messages"] == 1 and active["station_overflow_lines"] == 3
    assert SECRET not in client.get(URL).text
    job.state = "failed"
    job.stall_error = True
    manager.leases.release(device.key, SECRET)
    assert read()["failure"] == "progress timeout"
    manager.resolved["private-device"] = replace(manager.resolved["private-device"], device=None)
    row = read()
    assert row["availability"] == "unavailable" and "failure" not in row
