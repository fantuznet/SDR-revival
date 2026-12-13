import json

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


def test_station_log_tail(client):
    assert wait_for(lambda: client.get("/api/stations/ism/log").json()["lines"], timeout=10)
    log = client.get("/api/stations/ism/log?lines=1").json()
    assert log["state"] == "running" and len(log["lines"]) == 1 and log["command"]
    assert client.get("/api/stations/airband/log").json() == {
        "name": "airband",
        "state": "stopped",
        "command": None,
        "lines": [],
    }
    assert client.get("/api/stations/nope/log").status_code == 404


def test_events_stream_sends_status_and_feed(client):
    with client.stream("GET", "/api/events?once=1") as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        body = "".join(r.iter_text())
    assert body.startswith("retry: 3000")
    event = next(ln for ln in body.splitlines() if ln.startswith("data: "))
    data = json.loads(event[len("data: ") :])
    assert {d["name"] for d in data["status"]["devices"]} >= {"rtl-v3", "hackrf"}
    assert isinstance(data["feed"], list)


@pytest.fixture
def token_client(example_config_path):
    m = Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    app = create_app(m, autostart=False, health_interval=3600, token="s3cret-token")
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        yield c


def test_token_login_cookie_and_bearer(token_client):
    c = token_client
    assert c.get("/").status_code == 200  # the page shows the login form
    assert c.get("/api/auth").json() == {"required": True, "ok": False}
    assert c.get("/api/status").status_code == 401
    assert c.post("/api/refresh").status_code == 401
    assert c.get("/api/events?once=1").status_code == 401
    assert c.post("/api/login", json={"token": "wrong"}).status_code == 401
    assert c.get("/api/status", headers={"Authorization": "Bearer s3cret-token"}).status_code == 200
    r = c.post("/api/login", json={"token": "s3cret-token"})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "samesite=strict" in cookie.lower()
    assert "s3cret-token" not in cookie
    assert c.get("/api/auth").json()["ok"] is True
    assert c.get("/api/status").status_code == 200
    c.post("/api/logout")
    assert c.get("/api/status").status_code == 401


def test_login_still_needs_csrf_header(token_client):
    r = token_client.post("/api/login", json={"token": "s3cret-token"}, headers={"X-Sdrbox": ""})
    assert r.status_code == 403


def test_no_token_means_open(client):
    assert client.get("/api/auth").json() == {"required": False, "ok": True}
    assert client.post("/api/login", json={}).json() == {"ok": True}
