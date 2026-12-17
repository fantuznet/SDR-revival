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
    # Wait for the ism station itself: on a busy runner the other demo job
    # can fill the feed first.
    assert wait_for(lambda: client.get("/api/feed?station=ism").json(), timeout=20)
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
    assert client.post("/api/devices/airspy/free").json() == {"stopped": ["wide"]}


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


def _events(resp, n):
    """The first n server-sent events of a stream: [(event, data), ...]."""
    out, event = [], None
    for line in resp.iter_lines():
        if line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: "):
            out.append((event, json.loads(line[6:])))
            if len(out) >= n:
                break
    return out


def test_events_delta_sends_only_what_changed(client):
    with client.stream("GET", "/api/events?delta=1&limit=3") as r:
        events = _events(r, 3)
    (first, full), *rest = events
    assert first == "status" and "devices" in full["status"] and isinstance(full["feed"], list)
    for kind, d in rest:
        assert kind == "delta"
        assert d["status"] or d["gone"] or "feed" in d or "feed_new" in d
        # The demo's decoders print all the time; that alone must not resend the radios.
        assert "features" not in d["status"] and "devices" not in d["status"]
        if "feed_new" in d:
            assert d["feed_new"] and "feed" not in d


def test_status_leaves_job_logs_out_unless_failed(client):
    s = client.get("/api/status").json()
    jobs = [st["job"] for st in s["stations"] if st["job"]]
    assert jobs and all("log_tail" not in j for j in jobs)
    from sdrbox.web import light_job

    job = {"state": "failed", "log_tail": [str(i) for i in range(20)], "pid": 1}
    assert light_job(job, "failed")["log_tail"] == ["17", "18", "19"]
    assert "log_tail" not in light_job(job, "running") and light_job(None, "x") is None


def test_pages_and_json_are_gzipped_but_not_the_stream(client):
    r = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
    r = client.get("/api/status", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
    with client.stream("GET", "/api/events?once=1", headers={"Accept-Encoding": "gzip"}) as r:
        assert "content-encoding" not in r.headers


def test_live_snapshot_is_shared_between_pages():
    import asyncio

    from sdrbox.web import LiveSnapshot

    calls = []

    def build():
        calls.append(1)
        return {"a": 1, "b": [1, 2]}, [{"station": "x", "received": 1}]

    snap = LiveSnapshot(build, interval=60)

    async def main():
        return await asyncio.gather(*(snap.get() for _ in range(5)))

    results = asyncio.run(main())
    assert len(calls) == 1 and all(r == results[0] for r in results)
    parts, feed, items = results[0]
    assert parts == {"a": "1", "b": "[1,2]"} and json.loads(feed) == items


def test_dashboard_pages_are_the_one_page(token_client):
    """/decode, /track ... serve the dashboard page itself (static/nav.js picks
    the panels by the path), before login too: the page shows the login form."""
    from sdrbox.extensions import PAGES

    home = token_client.get("/").text
    for page in PAGES:
        if page != "home":
            r = token_client.get(f"/{page}")
            assert r.status_code == 200 and r.text == home, page


def test_every_panel_names_a_page_and_the_tabs_agree():
    """Each panel's extension names a page of PAGES; the tabs (static/nav.js)
    and the demo site (tools/make_site.py) list the same pages in that order."""
    import inspect
    import re
    from pathlib import Path

    from sdrbox import extensions

    for mod in extensions.modules():
        for _, cls in inspect.getmembers(mod, inspect.isclass):
            if getattr(cls, "script", None) and cls.__module__ == mod.__name__:
                assert getattr(cls, "page", "home") in extensions.PAGES, cls
    root = Path(__file__).resolve().parents[2]
    nav = (root / "sdrbox/src/sdrbox/static/nav.js").read_text()
    tabs = re.findall(r'^\s*\["([a-z]+)", "([^"]+)"', nav, re.M)
    assert [k for k, _ in tabs][: len(extensions.PAGES)] == list(extensions.PAGES)
    assert dict(tabs[: len(extensions.PAGES)]) == extensions.PAGES
    import ast

    site = (root / "tools/make_site.py").read_text()
    listed = re.search(r"^PAGES = (\(.*\))$", site, re.M)
    assert listed and ast.literal_eval(listed.group(1)) == tuple(extensions.PAGES)
