"""REST API and dashboard. Run with `sdrbox serve`."""

from __future__ import annotations

import contextlib
import threading
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import health
from .extensions import Extension
from .leases import DeviceBusy
from .manager import Manager, StationError

STATIC = Path(__file__).parent / "static"


CSRF_HEADER = "X-Sdrbox"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


def create_app(
    manager: Manager,
    autostart: bool = True,
    health_interval: float = 300.0,
    health_log: Path | None = None,
    openwebrx_url: str | None = None,
    extensions: list[Extension] | tuple[Extension, ...] = (),
) -> FastAPI:
    state: dict = {"health": []}
    stop = threading.Event()

    def run_health() -> None:
        results = health.check(manager)
        state["health"] = [asdict(r) for r in results]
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
        yield
        stop.set()
        for ext in reversed(extensions):
            with contextlib.suppress(Exception):
                ext.stop()
        manager.shutdown()

    app = FastAPI(title="sdrbox", lifespan=lifespan)

    @app.middleware("http")
    async def same_origin_only(request: Request, call_next):
        # The dashboard has no login, so a web page open in any browser on
        # the LAN could otherwise POST here (start/stop stations, restart
        # OpenWebRX+). Browsers only send a custom header cross-site after a
        # CORS preflight, which this app never grants.
        if request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != "1":
            return JSONResponse({"detail": f"missing {CSRF_HEADER} header"}, status_code=403)
        return await call_next(request)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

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

    @app.get("/api/status")
    def status():
        snap = manager.snapshot()
        snap["health"] = state["health"]
        snap["openwebrx_url"] = openwebrx_url
        snap["panels"] = [f"/static/{e.script}" for e in extensions if e.script]
        for ext in extensions:
            extra = ext.status()
            if extra is not None:
                snap[ext.name] = extra
        return snap

    @app.get("/api/health")
    def get_health():
        return state["health"]

    @app.post("/api/health")
    def run_health_now():
        run_health()
        return state["health"]

    @app.get("/api/feed")
    def feed(limit: int = 100, station: str | None = None):
        items = [m for m in manager.feed if station is None or m["station"] == station]
        return list(reversed(items[-limit:]))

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
