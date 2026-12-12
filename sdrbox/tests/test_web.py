import pytest
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import config as cfg


@pytest.fixture
def client(example_config_path, tmp_path):
    m = Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    app = create_app(
        m, health_interval=3600, health_log=tmp_path / "health.log", openwebrx_url="http://box:8073"
    )
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        c.manager = m
        c.log = tmp_path / "health.log"
        yield c


def test_status_after_autostart(client):
    s = client.get("/api/status").json()
    assert s["openwebrx_url"] == "http://box:8073"
    active = {d["name"]: d["active"] for d in s["devices"]}
    assert active["rtl-v3"] == "adsb" and active["hackrf"] == "explore"
    assert {h["status"] for h in s["health"]} == {"PASS"}
    assert client.log.exists()


def test_feed_fills_from_demo_jobs(client):
    assert wait_for(lambda: len(client.get("/api/feed").json()) >= 2, timeout=10)
    items = client.get("/api/feed?station=ism").json()
    assert items and all(i["station"] == "ism" for i in items)
    assert "temperature_C" in items[0]["data"]


def test_post_without_csrf_header_is_refused(client):
    r = client.post("/api/refresh", headers={"X-Sdrbox": ""})
    assert r.status_code == 403 and "X-Sdrbox" in r.json()["detail"]
    assert client.get("/api/status", headers={"X-Sdrbox": ""}).status_code == 200  # reads stay open


def test_start_stop_free(client):
    r = client.post("/api/stations/airband/start")
    assert r.status_code == 200 and r.json()["state"] == "held"
    s = client.get("/api/status").json()
    assert next(d for d in s["devices"] if d["name"] == "nesdr")["active"] == "airband"
    assert client.post("/api/stations/airband/stop").json()["state"] == "stopped"
    assert client.post("/api/devices/airspy/free").json() == {"stopped": ["hf"]}


def test_errors(client):
    assert client.post("/api/stations/nope/start").status_code == 404
    client.manager.backend.unplug(client.manager.device_key("hackrf"))
    client.post("/api/refresh")
    client.post("/api/devices/airspy/free")
    r = client.post("/api/stations/explore/start")
    assert r.status_code == 409 and "not plugged in" in r.json()["detail"]


def test_dashboard_page(client):
    r = client.get("/")
    assert r.status_code == 200 and "<title>sdrbox</title>" in r.text
