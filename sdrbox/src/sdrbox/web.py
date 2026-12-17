"""REST API and dashboard. Run with `sdrbox serve`."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from . import health
from .commands import DECODERS
from .config import RUN_TYPES
from .editor import EditError, StationsFile
from .extensions import PAGES, Extension
from .leases import DeviceBusy
from .manager import Manager, StationError

STATIC = Path(__file__).parent / "static"


CSRF_HEADER = "X-Sdrbox"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
COOKIE = "sdrbox_session"
# Reachable without the token: the pages themselves (they show the login form).
OPEN_PATHS = (
    "/",
    *(f"/{p}" for p in PAGES if p != "home"),
    "/kiosk",
    "/tx",
    "/map",
    "/api/auth",
    "/api/login",
    "/api/logout",
)
FEED_ON_PAGE = 60
# A job's last lines change with every line a decoder prints. The pages show
# them in the log viewer (/api/stations/<name>/log), so the live status only
# carries them for a failed job (why it failed), and only these few.
FAILED_TAIL = 3


class Compress:
    """gzip for pages, scripts and JSON, never for live streams: a compressor
    holds back small writes, so server-sent events would arrive in bursts
    (older Starlette releases compress text/event-stream too)."""

    def __init__(self, app, minimum_size: int = 1024):
        self.plain = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope.get("path", "")
            accept = dict(scope.get("headers") or []).get(b"accept", b"")
            # Map tiles are PNG/JPEG already: gzip would only cost CPU.
            stream = path == "/api/events" or path.endswith("/stream") or b"event-stream" in accept
            if not (stream or path.startswith("/api/basemap/")):
                return await self.gzip(scope, receive, send)
        return await self.plain(scope, receive, send)


class LiveSnapshot:
    """The status every open page gets, built at most once per interval.

    Each page used to build its own snapshot every second (every extension's
    status, the feed), so two open tabs and the kiosk did the work three
    times. The parts are serialised per top-level key, so a page that asked
    for changes only can compare them cheaply."""

    def __init__(self, build, interval: float):
        self.build, self.interval = build, interval
        self._lock = asyncio.Lock()
        self._at = -1e9
        self._value: tuple[dict[str, str], str, list] | None = None

    async def get(self) -> tuple[dict[str, str], str, list]:
        async with self._lock:
            now = time.monotonic()
            if self._value is None or now - self._at >= self.interval * 0.9:
                # In a worker thread: a slow probe must never stall the event loop
                # (every other request and every open page waits on it).
                self._value = await asyncio.to_thread(self._parts)
                self._at = time.monotonic()
            return self._value

    def _parts(self) -> tuple[dict[str, str], str, list]:
        status, feed = self.build()
        parts = {k: json.dumps(v, default=str, separators=(",", ":")) for k, v in status.items()}
        return parts, json.dumps(feed, default=str, separators=(",", ":")), feed


def feed_key(m: dict) -> tuple:
    return (m.get("station"), m.get("received"))


def joined(parts: dict[str, str]) -> str:
    return "{" + ",".join(f"{json.dumps(k)}:{v}" for k, v in parts.items()) + "}"


def light_job(job: dict | None, state: str) -> dict | None:
    if not job:
        return job
    out = {k: v for k, v in job.items() if k != "log_tail"}
    if state == "failed":
        out["log_tail"] = list(job.get("log_tail") or [])[-FAILED_TAIL:]
    return out


def session_value(token: str) -> str:
    """What the login cookie holds: derived from the token, not the token itself."""
    return hmac.new(token.encode(), b"sdrbox-session", hashlib.sha256).hexdigest()


def create_app(
    manager: Manager,
    autostart: bool = True,
    health_interval: float = 300.0,
    health_log: Path | None = None,
    openwebrx_url: str | None = None,
    extensions: list[Extension] | tuple[Extension, ...] = (),
    token: str | None = None,
    stations_file: StationsFile | None = None,
    event_interval: float = 1.0,
) -> FastAPI:
    """token: require it (login cookie or `Authorization: Bearer`) for /api.
    stations_file: allow station edits from the dashboard (`--allow-edit`)."""
    state: dict = {"health": []}
    session = session_value(token) if token else None
    stop = threading.Event()

    def run_health() -> None:
        results = health.check(manager)
        state["health"] = [asdict(r) for r in results]
        # Listeners (alerts) get plain dicts, like the dashboard.
        if hasattr(manager, "emit"):
            manager.emit("health", results=state["health"])
        if health_log:
            with contextlib.suppress(OSError):
                health.append_log(results, health_log)

    def health_loop() -> None:
        while not stop.wait(health_interval):
            run_health()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if autostart:
            manager.autostart()
        run_health()
        thread = threading.Thread(target=health_loop, name="health", daemon=True)
        thread.start()
        for ext in extensions:
            ext.start()
        from . import watchdog

        watchdog.notify("READY=1")
        every = watchdog.interval()
        dog = asyncio.create_task(watchdog.run(manager, every)) if every else None
        yield
        if dog:
            dog.cancel()
        watchdog.notify("STOPPING=1")
        stop.set()
        for ext in reversed(extensions):
            with contextlib.suppress(Exception):
                ext.stop()
        manager.shutdown()

    app = FastAPI(title="sdrbox", lifespan=lifespan)

    def authorized(request: Request) -> bool:
        if session is None:
            return True
        cookie = request.cookies.get(COOKIE, "")
        bearer = request.headers.get("authorization", "")
        if cookie and hmac.compare_digest(cookie, session):
            return True
        if bearer.lower().startswith("bearer ") and token:
            return hmac.compare_digest(bearer[7:].strip(), token)
        return False

    @app.middleware("http")
    async def same_origin_only(request: Request, call_next):
        # The dashboard has no login, so a web page open in any browser on
        # the LAN could otherwise POST here (start/stop stations, restart
        # OpenWebRX+). Browsers only send a custom header cross-site after a
        # CORS preflight, which this app never grants.
        if request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != "1":
            return JSONResponse({"detail": f"missing {CSRF_HEADER} header"}, status_code=403)
        path = request.url.path
        if not (path in OPEN_PATHS or path.startswith("/static/") or authorized(request)):
            return JSONResponse({"detail": "login required"}, status_code=401)
        return await call_next(request)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    app.add_middleware(Compress)

    def guard(fn, *args):
        try:
            return fn(*args)
        except StationError as exc:
            raise HTTPException(404 if "unknown" in str(exc) else 409, str(exc)) from None
        except DeviceBusy as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC / "index.html")

    # The dashboard's other pages are the same page showing other panels.
    for name in PAGES:
        if name != "home":
            app.add_api_route(f"/{name}", index, include_in_schema=False)

    @app.get("/kiosk", include_in_schema=False)
    def kiosk():
        """Full-screen touch view with an idle screensaver (docs/kiosk.md)."""
        return FileResponse(STATIC / "kiosk.html")

    @app.get("/api/auth")
    def auth(request: Request):
        return {"required": session is not None, "ok": authorized(request)}

    @app.post("/api/login")
    async def login(request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = {}
        given = str(body.get("token", "")) if isinstance(body, dict) else ""
        if session is None:
            return {"ok": True}
        if not (token and hmac.compare_digest(given, token)):
            await asyncio.sleep(0.5)  # slow down guessing
            raise HTTPException(401, "wrong token")
        resp = JSONResponse({"ok": True})
        resp.set_cookie(
            COOKIE, session, max_age=30 * 86400, httponly=True, samesite="strict", path="/"
        )
        return resp

    @app.post("/api/logout")
    def logout():
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE, path="/")
        return resp

    def status_payload() -> dict:
        snap = manager.snapshot()
        for st in snap["stations"]:
            st["job"] = light_job(st.get("job"), st.get("state", ""))
        snap["health"] = state["health"]
        snap["openwebrx_url"] = openwebrx_url
        snap["panels"] = [f"/static/{e.script}" for e in extensions if e.script]
        snap["panel_pages"] = {
            f"/static/{e.script}": getattr(e, "page", "home") for e in extensions if e.script
        }
        for ext in extensions:
            extra = ext.status()
            if extra is not None:
                snap[ext.name] = extra
        snap["editable"] = stations_file is not None and stations_file.writable() is None
        return snap

    def feed_items(limit: int = 100, station: str | None = None) -> list:
        items = [m for m in manager.feed if station is None or m["station"] == station]
        return list(reversed(items[-limit:]))

    @app.get("/api/status")
    def status():
        return status_payload()

    live_snapshot = LiveSnapshot(
        lambda: (status_payload(), feed_items(FEED_ON_PAGE)), event_interval
    )

    @app.get("/api/events")
    async def events(request: Request, once: bool = False, delta: bool = False, limit: int = 0):
        """Server-sent events: the status and the newest decodes, sent when they change.

        delta=1: the first event ("status") is the whole status; after that
        "delta" events carry only the top-level status keys that changed
        ("gone" lists keys that went away), and of the feed only the new
        decodes ("feed_new", newest first) or, when it changed otherwise, the
        whole feed ("feed"). once=1 / limit=N: stop after 1 / N events.
        """
        limit = 1 if once else max(0, limit)

        async def stream():
            last_parts: dict[str, str] | None = None
            last_feed: str | None = None
            last_items: list = []
            last_body: str | None = None
            quiet, count = 0.0, 0
            yield "retry: 3000\n\n"
            while True:
                parts, feed, items = await live_snapshot.get()
                sent = False
                if not delta or last_parts is None:
                    body = '{"status":' + joined(parts) + ',"feed":' + feed + "}"
                    if body != last_body:
                        yield f"event: status\ndata: {body}\n\n"
                        sent = True
                    last_body = body
                else:
                    changed = {k: v for k, v in parts.items() if last_parts.get(k) != v}
                    gone = [k for k in last_parts if k not in parts]
                    if changed or gone or feed != last_feed:
                        body = '{"status":' + joined(changed) + ',"gone":' + json.dumps(gone)
                        if feed != last_feed:
                            old = {feed_key(m) for m in last_items}
                            new = [m for m in items if feed_key(m) not in old]
                            fresh = (
                                len(new) < len(items)
                                and items[len(new) :] == last_items[: len(items) - len(new)]
                            )
                            if fresh:
                                body += ',"feed_new":' + json.dumps(
                                    new, default=str, separators=(",", ":")
                                )
                            else:
                                body += ',"feed":' + feed
                        yield f"event: delta\ndata: {body}}}\n\n"
                        sent = True
                last_parts, last_feed, last_items = parts, feed, items
                if sent:
                    quiet, count = 0.0, count + 1
                    if limit and count >= limit:
                        return
                elif quiet >= 15:
                    quiet = 0.0
                    yield ": keep-alive\n\n"
                await asyncio.sleep(event_interval)
                quiet += event_interval
                if await request.is_disconnected():
                    return

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/health")
    def get_health():
        return state["health"]

    @app.post("/api/health")
    def run_health_now():
        run_health()
        return state["health"]

    @app.get("/api/feed")
    def feed(limit: int = 100, station: str | None = None):
        return feed_items(limit, station)

    @app.get("/api/stations/{name}/log")
    def station_log(name: str, lines: int = 200):
        if name not in manager.config.stations:
            raise HTTPException(404, f"unknown station {name!r}")
        job = manager.supervisor.get(name)
        tail = list(job.log)[-max(1, min(lines, 1000)) :] if job else []
        return {
            "name": name,
            "state": job.state if job else "stopped",
            "command": job.argv if job else None,
            "lines": tail,
        }

    # -- station editing (sdrbox serve --allow-edit) ----------------------
    def editor() -> StationsFile:
        if stations_file is None:
            raise HTTPException(403, "station editing is off; start sdrbox serve with --allow-edit")
        return stations_file

    def apply(saved) -> dict:
        results = manager.reload(saved.config)
        return {"backup": str(saved.backup) if saved.backup else None, "results": results}

    @app.get("/api/config")
    def get_config():
        reason = (
            "station editing is off; start sdrbox serve with --allow-edit"
            if stations_file is None
            else stations_file.writable()
        )
        raw: dict = {}
        if stations_file is not None:
            with contextlib.suppress(EditError):
                raw = stations_file.raw().get("stations") or {}
        return {
            "editable": reason is None,
            "reason": reason,
            "path": str(stations_file.path) if stations_file else None,
            "devices": list(manager.config.devices),
            "run_types": list(RUN_TYPES),
            "decoders": sorted(DECODERS),
            "stations": raw,
        }

    @app.put("/api/stations/{name}")
    async def put_station(name: str, request: Request):
        ed = editor()
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "body must be JSON") from None
        if not isinstance(body, dict) or not isinstance(body.get("station"), dict):
            raise HTTPException(400, 'body must be {"station": {...}}')
        try:
            saved = ed.upsert(
                name,
                body["station"],
                rename_from=body.get("rename_from"),
                check=manager.check_command,
            )
        except EditError as exc:
            raise HTTPException(422, str(exc)) from None
        return apply(saved)

    @app.delete("/api/stations/{name}")
    def delete_station(name: str):
        ed = editor()
        try:
            saved = ed.delete(name)
        except EditError as exc:
            raise HTTPException(
                404 if str(exc).startswith("unknown station") else 422, str(exc)
            ) from None
        return apply(saved)

    @app.post("/api/stations/{name}/start")
    def start(name: str):
        job = guard(manager.start_station, name)
        return job.summary()

    @app.post("/api/stations/{name}/stop")
    def stop_station(name: str):
        job = guard(manager.stop_station, name)
        return job.summary() if job else {"name": name, "state": "stopped"}

    @app.post("/api/devices/{name}/free")
    def free(name: str):
        return {"stopped": guard(manager.free_device, name)}

    @app.post("/api/refresh")
    def refresh():
        manager.refresh()
        return manager.snapshot()

    for ext in extensions:
        ext.routes(app)

    return app
