"""REST API and dashboard. Run with `sdrbox serve`."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import json
import re
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as AnyHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.staticfiles import NotModifiedResponse

from . import access, capabilities, faults, health, origin, regions, safejson
from .accounts import OPEN, TOKEN, AccountError, Accounts, Person, TooManyTries
from .commands import DECODERS
from .config import RUN_TYPES
from .editor import EditError, StationsFile
from .extensions import OFF, PAGES, Extension, in_page_order
from .leases import DeviceBusy
from .manager import Manager, StationError

STATIC = Path(__file__).parent / "static"


CSRF_HEADER = "X-Sdrbox"
# A start that would cut something short is answered with a question (manager.RadioKept):
# what it is about stands in KEPT_HEADER, and the same request with RADIO_HEADER, one of
# origin.CHOICES, is the answer.
KEPT_HEADER = "X-Sdrbox-Kept"
RADIO_HEADER = "X-Sdrbox-Radio"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
COOKIE = "sdrbox_session"
# Reachable without the token: the pages themselves (they show the login form).
OPEN_PATHS = (
    "/",
    *(f"/{p}" for p in PAGES if p != "home"),
    "/kiosk",
    "/tx",
    "/map",
    "/point",
    "/api/auth",
    "/api/login",
    "/api/logout",
)
FEED_ON_PAGE = 60
# A job's last lines change with every line a decoder prints. The pages show
# them in the log viewer (/api/stations/<name>/log), so the live status only
# carries them for a failed job (why it failed), and only these few.
FAILED_TAIL = 3
MAX_REQUEST_BODY = 1024 * 1024
MAX_RF_IMPORT_BODY = 64 * 1024 * 1024
MAX_LOGIN_BODY = 4096
MAX_EVENT_CLIENTS = 32
MAX_LOGIN_FAILURES = 8
# What somebody may do who has not chosen a password of their own yet.
FIRST_PATHS = ("/api/account/password",)
STILL_EVERY = 1.0  # seconds between two looks whether an open stream may go on
SESSION_MAX_AGE = 30 * 86400
SESSION_CLOCK_SKEW = 300
MAX_RANGES = 8  # parts of a file in one request; a browser or player asks for one
DEFAULT_TRUSTED_HOSTS = ("testserver", "localhost", "127.0.0.1", "::1")


class _BodyTooLarge(Exception):
    pass


def _body_limit_group(exc: BaseException) -> bool:
    """BaseHTTPMiddleware may wrap receive errors in nested task groups."""
    if isinstance(exc, _BodyTooLarge):
        return True
    return (
        isinstance(exc, BaseExceptionGroup)
        and bool(exc.exceptions)
        and all(_body_limit_group(item) for item in exc.exceptions)
    )


class RequestBodyLimit:
    """Bound Content-Length and chunked request bodies before JSON parsing.

    Starlette only gained a built-in equivalent recently; keeping this small
    ASGI middleware here preserves the project's FastAPI >= 0.110 support.
    """

    def __init__(self, app, maximum: int, path_limits: dict[str, int] | None = None):
        self.app = app
        self.maximum = maximum
        self.path_limits = path_limits or {}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        maximum = self.path_limits.get(scope.get("path", ""), self.maximum)
        try:
            length = int(Headers(scope=scope).get("content-length", "0"))
        except ValueError:
            length = 0
        if length > maximum:
            return await self._reject(scope, receive, send, maximum)

        total = 0
        started = False

        async def limited_receive():
            nonlocal total
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > maximum:
                    raise _BodyTooLarge
            return message

        async def tracked_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _BodyTooLarge:
            if started:
                raise
            await self._reject(scope, receive, send, maximum)
        except BaseExceptionGroup as exc:
            if not _body_limit_group(exc) or started:
                raise
            await self._reject(scope, receive, send, maximum)

    @staticmethod
    async def _reject(scope, receive, send, maximum: int):
        response = JSONResponse(
            {"detail": f"request body too large (limit {maximum} bytes)"}, status_code=413
        )
        await response(scope, receive, send)


class FewRanges:
    """Ignore a Range header that asks for very many parts, and send the whole file.

    Starlette before 0.49.1, which distributions still ship, compares every part with
    every other one, on files that need no login (CVE-2025-62727). HTTP lets a server ignore the header.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            parts = sum(1 + v.count(b",") for k, v in scope["headers"] if k == b"range")
            if parts > MAX_RANGES:
                scope = {**scope, "headers": [h for h in scope["headers"] if h[0] != b"range"]}
        await self.app(scope, receive, send)


def _host_name(value: str) -> str | None:
    """Return the RFC Host name without its optional port (IPv6 included)."""
    value = value.strip().lower()
    if not value or any(c in value for c in "\x00\r\n/\\@"):
        return None
    if value.startswith("["):
        match = re.fullmatch(r"\[([0-9a-f:.]+)\](?::(\d{1,5}))?", value)
        if not match or (match.group(2) and not 1 <= int(match.group(2)) <= 65535):
            return None
        with contextlib.suppress(ValueError):
            if ipaddress.ip_address(match.group(1)).version == 6:
                return match.group(1)
        return None
    if value.count(":") > 1:  # IPv6 Host headers must use brackets.
        return None
    host, separator, port = value.rpartition(":")
    if separator:
        if not port.isdigit() or not 1 <= int(port) <= 65535:
            return None
        value = host
    return value.rstrip(".") or None


class TrustedHosts:
    """Reject unrecognised Host headers, including correct bracketed IPv6."""

    def __init__(self, app, allowed: tuple[str, ...] | list[str]):
        self.app = app
        self.allow_any = "*" in allowed
        self.exact: set[str] = set()
        self.suffixes: list[str] = []
        for item in allowed:
            pattern = item.strip().lower().rstrip(".")
            if pattern == "*":
                continue
            if pattern.startswith("*.") and "*" not in pattern[2:]:
                self.suffixes.append(pattern[2:])
            elif "*" in pattern:
                raise ValueError(f"invalid trusted-host pattern {item!r}")
            else:
                self.exact.add(pattern.strip("[]"))

    async def __call__(self, scope, receive, send):
        if self.allow_any or scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        host = _host_name(Headers(scope=scope).get("host", ""))
        valid = bool(host) and (
            host in self.exact
            or any(host != suffix and host.endswith("." + suffix) for suffix in self.suffixes)
        )
        # A wildcard listener is often reached by a literal LAN IP that the
        # machine hostname does not resolve to. Accept only the socket's local
        # destination IP, never an arbitrary DNS name.
        server_host = str((scope.get("server") or ("", 0))[0]).split("%", 1)[0]
        if not valid and host and server_host:
            with contextlib.suppress(ValueError):
                valid = ipaddress.ip_address(host) == ipaddress.ip_address(server_host)
        if not valid:
            return await PlainTextResponse("Invalid host header", status_code=400)(
                scope, receive, send
            )
        await self.app(scope, receive, send)


class SecurityHeaders:
    """Browser boundary headers without buffering streaming responses."""

    CSP = (
        "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; "
        "form-action 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "img-src 'self' data: blob: https://fastapi.tiangolo.com; "
        "font-src 'self' data: https://cdn.jsdelivr.net; connect-src 'self'; "
        "media-src 'self' blob:; worker-src 'self' blob:; frame-src 'self' http: https:"
    )

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")

        async def add_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("Content-Security-Policy", self.CSP)
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "no-referrer")
                headers.setdefault(
                    "Permissions-Policy",
                    "camera=(), microphone=(), geolocation=(self), payment=(), serial=(), usb=()",
                )
                if path.startswith("/api/") or path in ("/metrics", "/openapi.json"):
                    headers.setdefault("Cache-Control", "no-store")
                elif path.startswith("/static/") or path in OPEN_PATHS:
                    # Pages and scripts keep their URLs across upgrades. Allow
                    # cached copies, but revalidate before reuse (including 304s).
                    headers.setdefault("Cache-Control", "no-cache")
            await send(message)

        await self.app(scope, receive, add_headers)


class DashboardFiles(StaticFiles):
    """Revalidate unversioned files even when a package preserves their date and size."""

    async def get_response(self, path, scope):
        # On Windows a name with a backslash or a colon can mean another drive or
        # another computer, and looking for it already connects there
        # (CVE-2026-48818). None of the dashboard's files has one.
        if any(c in scope["path"] for c in "\\:"):
            raise AnyHTTPException(404)
        return await super().get_response(path, scope)

    def file_response(self, full_path, stat_result, scope, status_code=200):
        response = FileResponse(full_path, status_code=status_code, stat_result=stat_result)
        # Use the metadata already fetched by StaticFiles. An atomic replacement
        # changes the file ID, an in-place edit on Unix changes ctime. Avoid
        # rereading every script for conditional requests on small boxes.
        st = stat_result
        revision = f"{st.st_ino}:{st.st_ctime_ns}:{st.st_mtime_ns}:{st.st_size}"
        etag = '"' + hashlib.sha256(revision.encode()).hexdigest()[:32] + '"'
        response.headers["etag"] = etag
        # A date alone cannot distinguish these files. In particular a matching
        # If-Modified-Since must never override a mismatching If-None-Match.
        tags = Headers(scope=scope).get("if-none-match", "")
        if tags.strip() == "*" or any(
            t.strip().removeprefix("W/") == etag for t in tags.split(",")
        ):
            return NotModifiedResponse(response.headers)
        return response


class Answer(JSONResponse):
    """JSON that a browser can read, whatever came in: null for NaN and Infinity, and
    U+FFFD for half a character, as a text cut in the middle of an emoji ends with."""

    def render(self, content) -> bytes:
        try:
            return super().render(content)
        except ValueError:
            return super().render(safejson.loads(json.dumps(content)))


async def refused(_request: Request, exc: AnyHTTPException) -> Response:
    if exc.status_code in (204, 304):
        return Response(status_code=exc.status_code, headers=exc.headers)
    return Answer({"detail": exc.detail}, exc.status_code, exc.headers)


async def not_valid(_request: Request, exc: RequestValidationError) -> Response:
    """A sentence for the pages, not FastAPI's list with all that was sent in it."""
    said = []
    for e in exc.errors()[:5]:
        where = ".".join(str(x)[:80] for x in e["loc"][1:])
        said.append(f"{where}: {e['msg']}" if where else e["msg"])
    return Answer({"detail": "; ".join(said) or "not a valid request"}, 422)


class ClientBudget:
    """Small non-blocking budget for long-lived browser event streams."""

    def __init__(self, limit: int):
        self.limit = max(0, limit)
        self.active = 0
        self._lock = asyncio.Lock()

    async def acquire(self) -> bool:
        async with self._lock:
            if self.active >= self.limit:
                return False
            self.active += 1
            return True

    async def release(self) -> None:
        async with self._lock:
            self.active = max(0, self.active - 1)


class FinalizedStreamingResponse(StreamingResponse):
    """Release a lease even when sending response headers itself fails."""

    def __init__(self, *args, finalize, **kwargs):
        super().__init__(*args, **kwargs)
        self.finalize = finalize

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.finalize()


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


def session_value(token: str, now: float | None = None) -> str:
    """A signed issuance time: the token itself never enters the cookie."""
    issued = str(int(time.time() if now is None else now))
    signature = hmac.new(
        token.encode(), b"sdrbox-session:" + issued.encode(), hashlib.sha256
    ).hexdigest()
    return issued + "." + signature


def valid_session(token: str, value: str, now: float | None = None) -> bool:
    try:
        issued_text, supplied = value.split(".", 1)
        issued = int(issued_text)
    except (ValueError, TypeError):
        return False
    current = int(time.time() if now is None else now)
    if issued <= 0 or issued > current + SESSION_CLOCK_SKEW or current - issued > SESSION_MAX_AGE:
        return False
    expected = session_value(token, issued).split(".", 1)[1]
    return hmac.compare_digest(supplied, expected)


def _origin(value: str) -> tuple[str, str, int] | None:
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return parsed.scheme, parsed.hostname.lower().rstrip("."), port
    except ValueError:
        return None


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
    trusted_hosts: tuple[str, ...] | list[str] = DEFAULT_TRUSTED_HOSTS,
    secure_cookie: bool = False,
    max_request_body: int = MAX_REQUEST_BODY,
    max_event_clients: int = MAX_EVENT_CLIENTS,
    accounts: Accounts | None = None,
) -> FastAPI:
    """token: require it (login cookie or `Authorization: Bearer`) for /api.
    accounts: people who log in by name. While there are none, nothing changes.
    stations_file: allow station edits from the dashboard (`--allow-edit`).
    secure_cookie: force Secure cookies behind an HTTPS reverse proxy."""
    state: dict = {"health": []}
    stop = threading.Event()
    due = getattr(manager, "health_due", None) or threading.Event()

    def part(ext: Extension, work: Callable[[], None]) -> None:
        """One step of a part of the box; the others go on without it when it fails."""
        try:
            work()
        except Exception as exc:
            if getattr(ext, "required", False) or not hasattr(manager, "faults"):
                raise
            manager.faults.add(ext.name, OFF, exc, "FAIL")

    def run_health() -> None:
        results = health.check(manager)
        state["health"] = [asdict(r) for r in results]
        # Listeners (alerts) get plain dicts, like the dashboard.
        if hasattr(manager, "emit"):
            manager.emit("health", results=state["health"])
        if health_log:
            with contextlib.suppress(OSError):
                health.append_log(results, health_log)

    def guarded_health() -> None:
        with faults.guard(manager, "health check", "the checks were given up"):
            run_health()

    def check_health(limit: float) -> None:
        """Run the checks, or say that they do not end. One round at a time."""
        running = state.get("checking")
        if running is None or not running.is_alive():
            running = threading.Thread(target=guarded_health, name="health check", daemon=True)
            state["checking"], state["checking_since"] = running, time.monotonic()
            running.start()
        running.join(limit)
        if running.is_alive():
            waited = (time.monotonic() - state["checking_since"]) / 60
            stuck = health.stuck(waited)
            others = [r for r in state["health"] if r["check"] != stuck.check]
            state["health"] = [*others, asdict(stuck)]
            if hasattr(manager, "emit"):
                manager.emit("health", results=state["health"])

    def health_loop() -> None:
        while True:
            due.wait(health_interval)
            due.clear()
            if stop.is_set():
                return
            check_health(health.LONGEST_S)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if autostart:
            manager.autostart()
        check_health(health.LONGEST_START_S)
        thread = threading.Thread(target=health_loop, name="health", daemon=True)
        thread.start()
        for ext in extensions:
            part(ext, ext.start)
        from . import watchdog

        watchdog.notify("READY=1")
        every = watchdog.interval()
        dog = asyncio.create_task(watchdog.run(manager, every)) if every else None
        yield
        if dog:
            dog.cancel()
        watchdog.notify("STOPPING=1")
        stop.set()
        due.set()  # wakes the health loop, so it ends
        for ext in reversed(extensions):
            with contextlib.suppress(Exception):
                ext.stop()
        manager.shutdown()

    app = FastAPI(title="sdrbox", lifespan=lifespan, default_response_class=Answer)
    app.add_exception_handler(AnyHTTPException, refused)
    app.add_exception_handler(RequestValidationError, not_valid)
    event_budget = ClientBudget(max_event_clients)
    login_budget = ClientBudget(MAX_LOGIN_FAILURES)
    app.state.event_budget = event_budget
    app.state.login_budget = login_budget
    app.state.login_required = token is not None  # for what is not for everybody (calls.py)

    def shared(request: Request) -> bool:
        """Does the request come with the token, or with a login by it?"""
        if token is None:
            return False
        cookie = request.cookies.get(COOKIE, "")
        bearer = request.headers.get("authorization", "")
        if cookie and valid_session(token, cookie):
            return True
        if bearer.lower().startswith("bearer ") and token:
            given = bearer[7:].strip().encode("utf-8", "surrogatepass")
            return hmac.compare_digest(given, token.encode())
        return False

    def by_name() -> bool:
        return accounts is not None and accounts.active

    def asker(request: Request) -> Person | None:
        """Who sent a request, as things are now. None: nobody who is logged in."""
        named = by_name()
        if token is None and not named:
            return OPEN
        if shared(request):
            return TOKEN if named else OPEN
        cookie = request.cookies.get(COOKIE, "")
        return accounts.whose(cookie) if named and cookie else None

    def may(person: Person) -> frozenset[str]:
        transmits = accounts is not None and accounts.callsign(person.id) is not None
        return access.rights(person, transmits)

    async def while_allowed(request: Request, person: Person, needs: str, chunks):
        """The answer of a stream, up to the moment when its reader may not read it any more."""
        looked = time.monotonic()
        async for chunk in chunks:
            now = time.monotonic()
            if now - looked >= STILL_EVERY:
                looked, still = now, asker(request)
                if still is None or still.role != person.role or needs not in may(still):
                    return
            yield chunk

    def granted(request: Request) -> bool:
        """A key of an extension's own, for the addresses that extension names."""
        bearer = request.headers.get("authorization", "")
        if bearer[:7].lower() != "bearer ":
            return False
        # The path the router matches, not the one rebuilt from the URL.
        asked = request.method, request.scope["path"], bearer[7:].strip()
        request.state.by_key = any(ext.grants(*asked) for ext in extensions)
        return request.state.by_key

    def whose(request: Request, person: Person | None):
        """Who sent a request that changes something (origin.py)."""
        named = person is not None and person.account
        cookie = named or (
            token is not None and valid_session(token, request.cookies.get(COOKIE, ""))
        )
        if getattr(request.state, "by_key", False):
            kind = "box"
        elif cookie or "sec-fetch-site" in request.headers or "origin" in request.headers:
            kind = "person"
        else:
            kind = "program"
        radio = request.headers.get(RADIO_HEADER, "")
        return origin.by(
            kind,
            person.name if named else "",
            where=request.client.host if request.client else "",
            radio=radio if radio in origin.CHOICES else "",
            account=person.id if named else "",
        )

    @app.middleware("http")
    async def same_origin_only(request: Request, call_next):
        # The dashboard may have no login. A page from another site could
        # otherwise POST controls or start resource-owning GET streams (for
        # example a spectrum feed) on loopback/the LAN. Browser provenance
        # headers protect both; direct CLI clients legitimately omit them.
        # What the router looks at. request.url also holds the Host header, and an older
        # Starlette can read the two together as another path (CVE-2026-48710).
        path = request.scope["path"]
        if path.startswith("/api/"):
            fetch_site = request.headers.get("sec-fetch-site", "").lower()
            supplied_origin = request.headers.get("origin")
            expected_origin = _origin(f"{request.url.scheme}://{request.headers.get('host', '')}")
            if (fetch_site and fetch_site not in ("same-origin", "none")) or (
                supplied_origin is not None and _origin(supplied_origin) != expected_origin
            ):
                return JSONResponse({"detail": "cross-origin API request refused"}, status_code=403)
        if request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != "1":
            return JSONResponse({"detail": f"missing {CSRF_HEADER} header"}, status_code=403)
        person = asker(request)
        is_open = path in OPEN_PATHS or path.startswith("/static/")
        if person is not None and person.fresh and not (is_open or path in FIRST_PATHS):
            return JSONResponse({"detail": "choose a password of your own first"}, status_code=401)
        if not (is_open or person is not None or granted(request)):
            return JSONResponse({"detail": "login required"}, status_code=401)
        needs = access.LOOK
        if person is not None and not person.everything and not is_open:
            # request.scope is what the router looks at, too.
            needs = access.needed(app.router.routes, request.scope) or access.LOOK
            if needs not in may(person):
                return JSONResponse({"detail": access.NEEDS[needs]}, status_code=403)
        if not path.startswith("/api/") or request.method in SAFE_METHODS:
            with access.asks(person or OPEN):
                response = await call_next(request)
            kind = response.headers.get("content-type", "")
            if person not in (None, OPEN) and kind.startswith("text/event-stream"):
                response.body_iterator = while_allowed(
                    request, person, needs, response.body_iterator
                )
            return response
        with access.asks(person or OPEN), whose(request, person) as asked:
            response = await call_next(request)
        if response.status_code == 409 and asked.kept is not None:
            # A question, not a failure: the radio has work the asker may not know of.
            response.headers[KEPT_HEADER] = json.dumps(asked.kept)
        return response

    app.mount("/static", DashboardFiles(directory=STATIC), name="static")
    app.add_middleware(
        RequestBodyLimit,
        maximum=max_request_body,
        path_limits={
            "/api/login": MAX_LOGIN_BODY,
            "/api/bearing/plan": min(2048, max_request_body),
            "/api/rfmap/import": MAX_RF_IMPORT_BODY,
        },
    )
    app.add_middleware(FewRanges)
    app.add_middleware(TrustedHosts, allowed=tuple(trusted_hosts))
    app.add_middleware(Compress)
    # Added last so rejected hosts, oversized bodies and endpoint errors get
    # the same browser protections as successful responses.
    app.add_middleware(SecurityHeaders)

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
        person, named = asker(request), by_name()
        out: dict = {
            "required": token is not None or named,
            "ok": person is not None and not person.fresh,
        }
        if named:
            out.update(accounts=True, token=token is not None)
        if named and person is not None:
            out["you"] = {
                "name": person.name,  # empty: logged in with the token
                "role": person.role,
                "may": sorted(may(person)),
                "fresh": person.fresh,
                "callsign": accounts.callsign(person.id),
            }
        return out

    async def log_in_by_name(request: Request, name, password) -> Person:
        """At most two at a time are looked at (accounts.CHECKS_AT_ONCE); few may wait."""
        address = request.client.host if request.client else ""
        if not await login_budget.acquire():
            raise HTTPException(429, "too many login attempts", headers={"Retry-After": "1"})
        try:
            person = await run_in_threadpool(accounts.log_in, name, password, address)
        except TooManyTries as exc:
            wait = {"Retry-After": str(max(1, round(exc.wait + 0.5)))}
            raise HTTPException(429, str(exc), headers=wait) from None
        finally:
            await login_budget.release()
        if person is None:
            raise HTTPException(401, "wrong name or password")
        return person

    def logged_in(request: Request, value: str, **answer) -> Response:
        resp = JSONResponse({"ok": True, **answer})
        resp.set_cookie(
            COOKIE,
            value,
            max_age=SESSION_MAX_AGE,
            httponly=True,
            samesite="strict",
            secure=secure_cookie or request.url.scheme == "https",
            path="/",
        )
        return resp

    @app.post("/api/login")
    async def login(request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if by_name() and isinstance(body, dict) and "name" in body:
            person = await log_in_by_name(request, body["name"], body.get("password"))
            return logged_in(request, accounts.session(person), fresh=person.fresh)
        given = body.get("token") if isinstance(body, dict) else None
        # Mirror read_token() on disk. Invalid input must follow the same delayed
        # rejection path as a mismatch, including pasted non-ASCII characters.
        candidate = (
            given.strip().encode("utf-8", "surrogatepass") if isinstance(given, str) else b""
        )
        if token is None:
            return {"ok": True}
        # Reserve before comparing: otherwise a saturated delay budget would
        # return immediate 429s for wrong guesses but 200 for the right one,
        # allowing comparisons at the attacker's request rate.
        if not await login_budget.acquire():
            raise HTTPException(429, "too many login attempts", headers={"Retry-After": "1"})
        try:
            if not (token and hmac.compare_digest(candidate, token.encode())):
                await asyncio.sleep(0.5)  # slow down guessing without unbounded sleepers
                raise HTTPException(401, "wrong token")
        finally:
            await login_budget.release()
        return logged_in(request, session_value(token))

    @app.post("/api/account/password")
    async def choose_password(request: Request):
        """A person's own password. Their logins in other browsers end with it."""
        person = asker(request)
        if person is None or not person.account:
            raise HTTPException(409, "you are not logged in with an account")
        try:
            body = await request.json()
        except ValueError:
            body = None
        body = body if isinstance(body, dict) else {}
        address = request.client.host if request.client else ""
        if not await login_budget.acquire():
            raise HTTPException(429, "too many login attempts", headers={"Retry-After": "1"})
        try:
            person = await run_in_threadpool(
                accounts.choose_password, person, body.get("old"), body.get("new"), address
            )
        except TooManyTries as exc:
            wait = {"Retry-After": str(max(1, round(exc.wait + 0.5)))}
            raise HTTPException(429, str(exc), headers=wait) from None
        except AccountError as exc:
            raise HTTPException(422, str(exc)) from None
        finally:
            await login_budget.release()
        return logged_in(request, accounts.session(person))

    @app.post("/api/logout")
    def logout(request: Request):
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(
            COOKIE,
            path="/",
            samesite="strict",
            secure=secure_cookie or request.url.scheme == "https",
        )
        return resp

    # Register the optional Overview controls only for enabled extensions.
    # Keep one copy of each extension, its device leases and its API routes.
    panel_pages = {
        f"/static/{e.home_script}": "home" for e in extensions if getattr(e, "home_script", None)
    }
    for page in PAGES:
        scripts = [e.script for e in extensions if e.script and getattr(e, "page", "home") == page]
        panel_pages.update({f"/static/{s}": page for s in in_page_order(scripts)})

    def status_payload() -> dict:
        snap = manager.snapshot()
        for st in snap["stations"]:
            st["job"] = light_job(st.get("job"), st.get("state", ""))
        snap["health"] = state["health"]
        snap["openwebrx_url"] = openwebrx_url
        snap["panels"] = list(panel_pages)
        snap["panel_pages"] = panel_pages
        for ext in extensions:
            extra = None
            with faults.guard(manager, f"{ext.name} panel", "it has nothing to show"):
                extra = ext.status()
            if extra is not None:
                snap[ext.name] = extra
        if "features" in snap:
            snap["feature_names"] = capabilities.names(manager.config)
        snap["units"] = regions.units(manager.config)
        snap["editable"] = stations_file is not None and stations_file.writable() is None
        return snap

    def status_for(person: Person) -> dict:
        """The live status without what this person may not see or change."""
        snap, rights = status_payload(), may(person)
        if access.MANAGE not in rights:
            snap["editable"] = False
        if access.OPERATE not in rights:
            hidden = {f"/static/{e.script}" for e in extensions if e.name in access.NOT_FOR_VIEWERS}
            snap["panels"] = [p for p in snap["panels"] if p not in hidden]
            snap["panel_pages"] = {k: v for k, v in snap["panel_pages"].items() if k not in hidden}
            for name in access.NOT_FOR_VIEWERS:
                snap.pop(name, None)
            for st in snap["stations"]:  # the last lines of a decoder can be pages, too
                if st.get("job"):
                    st["job"].pop("log_tail", None)
        return snap

    def feed_items(
        limit: int = 100, station: str | None = None, person: Person | None = None
    ) -> list:
        items = [m for m in manager.feed if station is None or m["station"] == station]
        if not access.sees_private(person):
            items = [m for m in items if not access.private(m)]
        return list(reversed(items[-limit:]))

    @app.get("/api/status")
    def status():
        return status_for(access.asking())

    # One for each role that has a page open: they do not see the same.
    snapshots: dict[str, LiveSnapshot] = {}

    def live_snapshot(person: Person) -> LiveSnapshot:
        return snapshots.setdefault(
            person.role,
            LiveSnapshot(
                lambda: (status_for(person), feed_items(FEED_ON_PAGE, person=person)),
                event_interval,
            ),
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
        live = live_snapshot(access.asking())
        if not await event_budget.acquire():
            return JSONResponse(
                {"detail": f"too many event streams (limit {event_budget.limit})"},
                status_code=503,
                headers={"Retry-After": "3"},
            )

        async def stream():
            last_parts: dict[str, str] | None = None
            last_feed: str | None = None
            last_items: list = []
            last_body: str | None = None
            quiet, count = 0.0, 0
            yield "retry: 3000\n\n"
            while True:
                parts, feed, items = await live.get()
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

        return FinalizedStreamingResponse(
            stream(),
            finalize=event_budget.release,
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

    # {name:path}: a name written by hand in the file may have a slash, and the
    # server decodes %2F before it looks for a route.
    @app.get("/api/stations/{name:path}/log")
    def station_log(name: str, lines: int = 200):
        if manager.station(name) is None:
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
        return {**saved.answer(), "results": results}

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

    @app.put("/api/stations/{name:path}")
    async def put_station(name: str, request: Request):
        ed = editor()
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "body must be JSON") from None
        if not isinstance(body, dict) or not isinstance(body.get("station"), dict):
            raise HTTPException(400, 'body must be {"station": {...}}')

        def edit() -> dict:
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

        # A slow disk and a station that takes long to stop hold up nobody else.
        return await run_in_threadpool(edit)

    @app.delete("/api/stations/{name:path}")
    def delete_station(name: str):
        ed = editor()
        try:
            saved = ed.delete(name)
        except EditError as exc:
            raise HTTPException(
                404 if str(exc).startswith("unknown station") else 422, str(exc)
            ) from None
        return apply(saved)

    @app.post("/api/stations/{name:path}/start")
    def start(name: str):
        job = guard(lambda: manager.start_station(name, manual=True))
        return job.summary()

    @app.post("/api/stations/{name:path}/stop")
    def stop_station(name: str):
        job = guard(manager.stop_station, name)
        return job.summary() if job else {"name": name, "state": "stopped"}

    @app.post("/api/devices/{name:path}/free")
    def free(name: str):
        return {"stopped": guard(manager.free_device, name)}

    @app.post("/api/refresh")
    def refresh():
        manager.refresh()
        return manager.snapshot()

    for ext in extensions:
        part(ext, lambda ext=ext: ext.routes(app))

    return app
