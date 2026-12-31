import asyncio
import json
from io import StringIO
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.web import SESSION_MAX_AGE, create_app, session_value, valid_session
from starlette.datastructures import URL

from sdrbox import config as cfg
from sdrbox import web


def test_status_after_autostart(client):
    s = client.get("/api/status").json()
    assert s["openwebrx_url"] == "http://box:8073"
    assert s["units"] == "km"  # no licence in the example file
    # No GPS extension in this fixture. Neither of its controls should load.
    assert "/static/gnss.js" not in s["panels"]
    assert "/static/gps.js" not in s["panel_pages"]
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


def test_dashboard_revalidates_unversioned_files(token_client):
    for path in ("/", "/spectrum", "/kiosk", "/static/theme.js", "/static/base.css"):
        response = token_client.get(path)
        assert response.status_code == 200, path
        assert response.headers["cache-control"] == "no-cache", path
        if path.startswith("/static/"):
            etag = response.headers["etag"]
            same = token_client.get(path, headers={"If-None-Match": etag})
            assert same.status_code == 304 and not same.content
            assert same.headers["etag"] == etag
            assert same.headers["cache-control"] == "no-cache"
    assert token_client.get("/api/auth").headers["cache-control"] == "no-store"


def test_dashboard_file_etag_takes_precedence_over_date(token_client):
    path = "/static/theme.js"
    first = token_client.get(path)
    headers = {"If-Modified-Since": first.headers["last-modified"]}
    headers["If-None-Match"] = '"old"'
    updated = token_client.get(path, headers=headers)
    assert updated.status_code == 200 and updated.content == first.content
    headers["If-None-Match"] += ", W/" + first.headers["etag"]
    assert token_client.get(path, headers=headers).status_code == 304


def test_a_range_of_very_many_parts_gets_the_whole_file(token_client):
    path = "/static/theme.js"
    whole = token_client.get(path).content
    part = token_client.get(path, headers={"Range": "bytes=0-9"})
    if part.status_code == 206:  # Starlette before 0.39 knows no ranges
        assert part.content == whole[:10]
    many = "bytes=" + ",".join(f"{i}-{i}" for i in range(0, 2 * web.MAX_RANGES + 2, 2))
    answer = token_client.get(path, headers={"Range": many})
    assert answer.status_code == 200 and answer.content == whole


@pytest.mark.parametrize("name", ["%5C%5Cbox.invalid%5Cshare", "vendor%5Cx.js", "C:/x.js"])
def test_static_files_are_never_looked_for_elsewhere(token_client, monkeypatch, name):
    looked = []
    monkeypatch.setattr(
        web.DashboardFiles, "lookup_path", lambda self, path: looked.append(path) or ("", None)
    )
    assert token_client.get(f"/static/{name}").status_code == 404
    assert not looked
    assert token_client.get("/static/nothing.js").status_code == 404 and looked


def test_the_login_check_reads_the_path_of_the_router(token_client, monkeypatch):
    url = URL("http://testserver/static/theme.js")
    monkeypatch.setattr(web.Request, "url", property(lambda self: url))
    assert token_client.get("/api/status").status_code == 401
    assert token_client.post("/api/refresh").status_code == 401


def test_browser_boundary_headers_hosts_and_api_cache(client):
    page = client.get("/")
    assert page.headers["x-frame-options"] == "DENY"
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert "geolocation=(self)" in page.headers["permissions-policy"]
    assert client.get("/api/status").headers["cache-control"] == "no-store"

    rejected = client.get("/", headers={"Host": "rebind.attacker.example"})
    assert rejected.status_code == 400 and rejected.text == "Invalid host header"
    assert rejected.headers["x-frame-options"] == "DENY"
    assert client.get("/", headers={"Host": "[::1]:8080"}).status_code == 200
    assert client.get("/", headers={"Host": "[::1]:99999"}).status_code == 400
    assert client.get("/", headers={"Host": "testserver:99999"}).status_code == 400


def test_literal_host_must_match_the_socket_destination():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sdrbox.web import TrustedHosts

    inner = FastAPI()

    @inner.get("/")
    def home():
        return {"ok": True}

    app = TrustedHosts(inner, allowed=("localhost",))
    with TestClient(app, base_url="http://192.0.2.10") as local:
        assert local.get("/").json() == {"ok": True}
        assert local.get("/", headers={"Host": "192.0.2.11"}).status_code == 400
        assert local.get("/", headers={"Host": "rebind.example"}).status_code == 400
    # Older test clients (Debian 13's Starlette) cannot parse an IPv6 base_url:
    # give the server address they would derive from it.
    seen = {}

    async def over_ipv6(scope, receive, send):
        await app({**scope, "server": ("2001:db8::10", 8080)}, receive, send)
        seen["used"] = True

    local6 = TestClient(over_ipv6)
    assert local6.get("/", headers={"Host": "[2001:db8::10]:8080"}).status_code == 200
    assert local6.get("/", headers={"Host": "[2001:db8::11]:8080"}).status_code == 400
    assert seen


def test_browser_cross_origin_requests_cannot_start_api_streams(client):
    budget = client.app.state.event_budget
    before = budget.active
    evil = {"Origin": "https://evil.example"}
    assert client.get("/api/status", headers=evil).status_code == 403
    assert client.get("/api/events?once=1", headers=evil).status_code == 403
    assert budget.active == before
    # This is rejected before routing or opening a radio, even in a build
    # without the optional spectrum extension.
    assert client.get("/api/spectrum/stream?source=device:rtl", headers=evil).status_code == 403
    assert client.get("/api/status", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get("/api/status", headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    assert (
        client.get(
            "/api/status",
            headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
        ).status_code
        == 200
    )


def test_login_and_chunked_bodies_are_bounded_even_without_auth(client):
    too_large = b"{" + b'"padding":"' + b"x" * 4096 + b'"}'
    r = client.post("/api/login", content=too_large, headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and "4096 bytes" in r.json()["detail"]

    def chunks():
        yield b'{"padding":"'
        yield b"x" * 4096
        yield b'"}'

    r = client.post("/api/login", content=chunks(), headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and "4096 bytes" in r.json()["detail"]


def test_body_limit_has_a_small_default_and_one_larger_import_route(client):
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from sdrbox.web import RequestBodyLimit

    app = FastAPI()
    app.add_middleware(RequestBodyLimit, maximum=8, path_limits={"/api/rfmap/import": 16})

    @app.post("/{path:path}")
    async def consume(path: str, request: Request):
        return {"bytes": len(await request.body())}

    with TestClient(app) as bounded:
        assert bounded.post("/api/control", content=b"x" * 9).status_code == 413
        assert bounded.post("/api/rfmap/import", content=b"x" * 9).json() == {"bytes": 9}
        assert bounded.post("/api/rfmap/import", content=b"x" * 17).status_code == 413

    # create_app wires the same exception into the real middleware stack.
    ordinary = client.put("/api/stations/nope", content=b"x" * (1024 * 1024 + 1))
    assert ordinary.status_code == 413
    assert client.post("/api/bearing/plan", content=b"x" * 2049).status_code == 413
    assert client.post("/api/rfmap/import", content=b"x" * (1024 * 1024 + 1)).status_code == 404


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


def test_login_trims_edges_only_and_rejects_invalid_input(token_client):
    for wrong in ("s3cret- token", "s3cret–token", 123, None):
        response = token_client.post("/api/login", json={"token": wrong})
        assert response.status_code == 401
        assert "set-cookie" not in response.headers
    assert token_client.post("/api/login", json={"token": "  s3cret-token\r\n"}).status_code == 200


def test_https_login_cookie_is_secure(token_client):
    r = token_client.post("https://testserver/api/login", json={"token": "s3cret-token"})
    assert r.status_code == 200 and "Secure" in r.headers["set-cookie"]


def test_explicit_tls_mode_forces_secure_cookie(example_config_path):
    m = Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    app = create_app(
        m,
        autostart=False,
        health_interval=3600,
        token="s3cret-token",
        secure_cookie=True,
    )
    with TestClient(app, headers={"X-Sdrbox": "1"}) as secure_client:
        response = secure_client.post("/api/login", json={"token": "s3cret-token"})
    assert response.status_code == 200
    assert "Secure" in response.headers["set-cookie"]


def test_session_cookie_signature_and_server_side_expiry():
    token, now = "s3cret-token", 2_000_000_000
    cookie = session_value(token, now)
    assert valid_session(token, cookie, now + SESSION_MAX_AGE)
    assert not valid_session(token, cookie, now + SESSION_MAX_AGE + 1)
    assert not valid_session(token, cookie[:-1] + ("0" if cookie[-1] != "0" else "1"), now)
    assert not valid_session(token, "not-a-cookie", now)
    assert not valid_session(token, session_value(token, now + 301), now)


def test_login_still_needs_csrf_header(token_client):
    r = token_client.post("/api/login", json={"token": "s3cret-token"}, headers={"X-Sdrbox": ""})
    assert r.status_code == 403


def test_failed_login_delay_has_a_concurrency_budget(token_client):
    budget = token_client.app.state.login_budget
    budget.active = budget.limit
    try:
        r = token_client.post("/api/login", json={"token": "wrong"})
        assert r.status_code == 429 and r.headers["retry-after"] == "1"
        # Saturation gates the comparison itself, rather than turning the
        # correct token into a high-speed yes/no oracle during an attack.
        assert token_client.post("/api/login", json={"token": "s3cret-token"}).status_code == 429
    finally:
        budget.active = 0


def test_no_token_means_open(client):
    assert client.get("/api/auth").json() == {"required": False, "ok": True}
    assert client.post("/api/login", json={}).json() == {"ok": True}


def test_serve_defaults_to_loopback_and_refuses_open_network(
    example_config_path, tmp_path, monkeypatch
):
    import uvicorn

    from sdrbox import cli

    parser = cli.build_parser()
    defaults = parser.parse_args(["serve"])
    assert defaults.host == "127.0.0.1"
    assert defaults.ssl_certfile is None and defaults.ssl_keyfile is None
    assert defaults.http_concurrency == 256 and defaults.http_backlog == 256
    with pytest.raises(SystemExit):
        parser.parse_args(["serve", "--http-concurrency", "0"])
    with pytest.raises(SystemExit):
        parser.parse_args(["serve", "--http-backlog", "0"])
    with pytest.raises(SystemExit):
        parser.parse_args(["serve", "--openwebrx-url", "javascript:alert(1)"])
    assert cli.loopback_bind("127.0.0.1") and cli.loopback_bind("::1")
    assert not cli.loopback_bind("0.0.0.0")
    assert "localhost" in cli.trusted_hosts("0.0.0.0", ["radio.example"])
    assert "radio.example" in cli.trusted_hosts("0.0.0.0", ["radio.example"])

    args = parser.parse_args(
        [
            "--config",
            str(example_config_path),
            "--simulate",
            "demo",
            "serve",
            "--host",
            "0.0.0.0",
            "--token-file",
            str(tmp_path / "missing"),
        ]
    )
    out = StringIO()
    assert cli.cmd_serve(args, out) == 2
    assert "refusing an unauthenticated dashboard" in out.getvalue()

    token_file = tmp_path / "token"
    token_file.write_text("test-token\n")
    args = parser.parse_args(
        [
            "--config",
            str(example_config_path),
            "--simulate",
            "demo",
            "serve",
            "--host",
            "0.0.0.0",
            "--token-file",
            str(token_file),
        ]
    )
    out = StringIO()
    assert cli.cmd_serve(args, out) == 2
    assert "refusing token authentication over plaintext HTTP" in out.getvalue()

    called = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: called.update(kwargs))
    args = parser.parse_args(
        [
            "--config",
            str(example_config_path),
            "--simulate",
            "demo",
            "serve",
            "--token-file",
            str(tmp_path / "missing"),
            "--http-concurrency",
            "300",
            "--http-backlog",
            "400",
            "--no-store",
        ]
    )
    assert cli.cmd_serve(args, StringIO()) == 0
    assert called["limit_concurrency"] == 300 and called["backlog"] == 400

    args = parser.parse_args(
        [
            "--config",
            str(example_config_path),
            "--simulate",
            "demo",
            "serve",
            "--host",
            "0.0.0.0",
            "--token-file",
            str(token_file),
            "--allow-plaintext-auth",
            "--no-autostart",
            "--no-store",
        ]
    )
    out = StringIO()
    assert cli.cmd_serve(args, out) == 0
    assert "LAN observers can replay" in out.getvalue()


def test_serve_tls_pair_is_validated_and_passed_to_uvicorn(
    example_config_path, tmp_path, monkeypatch
):
    import uvicorn

    from sdrbox import certificates, cli

    parser = cli.build_parser()
    token_file = tmp_path / "token"
    token_file.write_text("test-token\n")
    cert_file, key_file = tmp_path / "server.crt", tmp_path / "server.key"
    checked = []
    called = {}
    monkeypatch.setattr(
        certificates,
        "validate_server_pair",
        lambda cert, key: checked.append((cert, key)),
    )
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: called.update(kwargs))
    args = parser.parse_args(
        [
            "--config",
            str(example_config_path),
            "--simulate",
            "demo",
            "serve",
            "--host",
            "0.0.0.0",
            "--token-file",
            str(token_file),
            "--ssl-certfile",
            str(cert_file),
            "--ssl-keyfile",
            str(key_file),
            "--no-autostart",
            "--no-store",
        ]
    )
    assert cli.cmd_serve(args, StringIO()) == 0
    assert checked == [(str(cert_file), str(key_file))]
    assert called["ssl_certfile"] == str(cert_file)
    assert called["ssl_keyfile"] == str(key_file)

    missing_key = parser.parse_args(
        [
            "--config",
            str(example_config_path),
            "--simulate",
            "demo",
            "serve",
            "--ssl-certfile",
            str(cert_file),
        ]
    )
    out = StringIO()
    assert cli.cmd_serve(missing_key, out) == 2
    assert "must be supplied together" in out.getvalue()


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
    assert client.app.state.event_budget.active == 0


def test_events_refuse_clients_over_budget(client):
    budget = client.app.state.event_budget
    budget.active = budget.limit
    try:
        r = client.get("/api/events?once=1")
        assert r.status_code == 503 and r.headers["retry-after"] == "3"
        assert "too many event streams" in r.json()["detail"]
    finally:
        budget.active = 0


def test_event_budget_released_when_sending_headers_fails():
    from sdrbox.web import ClientBudget, FinalizedStreamingResponse
    from starlette.requests import ClientDisconnect

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/events",
        "raw_path": b"/api/events",
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 1234),
        "server": ("127.0.0.1", 80),
    }

    async def call():
        budget = ClientBudget(1)
        assert await budget.acquire()

        async def body():
            yield b"data: should-not-be-reached\n\n"

        async def receive():
            await asyncio.Event().wait()

        async def send(message):
            if message["type"] == "http.response.start":
                raise OSError("client disappeared")

        response = FinalizedStreamingResponse(body(), finalize=budget.release)
        with pytest.raises(ClientDisconnect):
            await response(scope, receive, send)
        assert budget.active == 0

    asyncio.run(call())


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


def test_a_page_lists_its_panels_in_the_order_of_the_guide():
    """Look first, set up later. A panel nobody placed follows its neighbour."""
    from sdrbox import extensions

    found = ["store.js", "calibration.js", "clockref.js", "spectrum.js", "gain.js",
             "rfmap.js", "survey.js", "extra.js", "tracks.js"]  # fmt: skip
    assert extensions.in_page_order(found) == [
        "store.js", "spectrum.js", "rfmap.js", "survey.js", "extra.js", "tracks.js",
        "gain.js", "calibration.js", "clockref.js",
    ]  # fmt: skip
    assert extensions.in_page_order(["clockref.js", "gain.js"]) == ["gain.js", "clockref.js"]
    assert extensions.in_page_order([]) == []


# -- serve --open ----------------------------------------------------------------


def _open_args(port, **kw):
    options = {"host": "127.0.0.1", "port": port, "ssl_certfile": None, **kw}
    return SimpleNamespace(**options)


@pytest.fixture
def page():
    """A tiny web server; `page.body` is what it says."""
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(server.status)
            self.end_headers()
            self.wfile.write(server.body)

        def log_message(self, *_args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    server.body, server.status = b"<title>sdrbox</title>", 200
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def test_dashboard_url():
    from sdrbox.cli import dashboard_url

    assert dashboard_url(_open_args(8080)) == "http://127.0.0.1:8080/"
    assert dashboard_url(_open_args(80, host="0.0.0.0")) == "http://127.0.0.1:80/"
    assert dashboard_url(_open_args(1, host="::1")) == "http://[::1]:1/"
    assert dashboard_url(_open_args(1, host="box", ssl_certfile="x")) == "https://box:1/"


def test_open_shows_the_dashboard_that_runs_already(page):
    from sdrbox import cli

    out, seen = StringIO(), []
    args = _open_args(page.server_port)
    assert cli.open_dashboard(args, out, seen.append) is False
    assert seen == [cli.dashboard_url(args)] and "already" in out.getvalue()
    page.status = 401  # the login page of a dashboard with a token
    assert cli.open_dashboard(args, out, seen.append) is False


def test_open_waits_until_the_dashboard_answers(page, monkeypatch):
    import threading

    from sdrbox import cli

    answers = iter([None, None, b"sdrbox"])
    monkeypatch.setattr(cli, "_answers", lambda _url: next(answers))
    monkeypatch.setattr(cli.time, "sleep", lambda _s: None)
    opened = threading.Event()
    assert cli.open_dashboard(_open_args(1), StringIO(), lambda _url: opened.set()) is True
    assert opened.wait(10)
    # Nothing ever answers: no page is opened on an error.
    monkeypatch.setattr(cli, "_answers", lambda _url: None)
    cli._open_when_up("http://nowhere/", lambda _url: pytest.fail("opened"), limit_s=0.01)


def test_serve_open_starts_no_second_dashboard(page, example_config_path, monkeypatch):
    import webbrowser

    import uvicorn

    from sdrbox import cli

    monkeypatch.setattr(webbrowser, "open", lambda _url: True)
    monkeypatch.setattr(uvicorn, "run", lambda *_a, **_k: pytest.fail("started"))
    args = cli.build_parser().parse_args(
        [
            *("--config", str(example_config_path), "--simulate", "demo"),
            *("serve", "--open", "--port", str(page.server_port)),
        ]
    )
    assert cli.cmd_serve(args, StringIO()) == 0
