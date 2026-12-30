"""A box that calls the main box, for one behind a router and without a VPN.

Everywhere else the main box asks (fleet.py), so the other box needs an address. Here it
is the other way round, and only for looking:

    main box:    sudo sdrbox fleet invite cabin --host box.example.org --port 8443
    other box:   sudo sdrbox fleet call          (paste the code)

The main box then listens on that port for reports, and for nothing else: the listener
is apart from the dashboard, so a router forwards this port and never the dashboard's.
It accepts one request, POST /report with the key of an invited box, limits its size,
time and number, and says the same to everybody else. The other box knows the main box
by the pin of its certificate's key (tlspin.py) before it says anything.

A report is what the main box would have asked for: only data (fleet.tidy). Nothing
goes back to the caller but how long to wait, so stations there cannot be started from
here, and its message log and its places on the map stay there.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import re
import secrets
import socket
import ssl
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .paths import native

INVITED = native("/etc/sdrbox/fleet/invited.json")  # on the main box: {port, boxes: {name: hash}}
CALL = native("/etc/sdrbox/fleet-call.json")  # on the other one: whom to call, with the key
PATH = "/report"
PORT = 8443
EVERY = 30  # seconds between two calls
QUIET = 100.0  # no call for this long: down
MAX_BODY = 512 << 10
MAX_BOXES = 16
AT_ONCE = 8  # connections; more wait or are let go
SOCKET_WAIT = 15.0  # for the TLS handshake and for each piece of a request
MAX_FILE = 64 << 10
KEY = re.compile(r"[A-Za-z0-9_-]{32,128}")
HASH = re.compile(r"[0-9a-f]{64}")


def hash_of(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _read(path: Path) -> dict:
    from .tdoa import _read_regular_file

    try:
        raw = json.loads(_read_regular_file(path, MAX_FILE))
    except (OSError, ValueError, RecursionError):
        return {}
    return raw if isinstance(raw, dict) else {}


# -- the main box --------------------------------------------------------------------


def invited(path: Path = INVITED) -> tuple[int, dict[str, str]]:
    """(port, {name: hash of its key})"""
    raw = _read(path)
    port, boxes = raw.get("port"), raw.get("boxes")
    if type(port) is not int or not 0 < port < 65536 or not isinstance(boxes, dict):
        return PORT, {}
    good = {k: v for k, v in boxes.items() if k and isinstance(v, str) and HASH.fullmatch(v)}
    return port, dict(list(good.items())[:MAX_BOXES])


class Post:
    """What the invited boxes said last."""

    def __init__(
        self,
        path: Path = INVITED,
        changed: Callable[[], None] = lambda: None,
        clock: Callable[[], float] = time.time,
    ):
        self.path = path
        self.changed = changed
        self.clock = clock
        self.started = clock()
        self.port, self.keys = invited(path)
        self._lock = threading.Lock()
        self._boxes: dict[str, Any] = {}

    def reread(self) -> bool:
        """Whether the port or the invited boxes are other ones now."""
        now = invited(self.path)
        if now == (self.port, self.keys):
            return False
        with self._lock:
            self._boxes = {
                n: b for n, b in self._boxes.items() if now[1].get(n) == self.keys.get(n)
            }
            self.port, self.keys = now
        self.changed()
        return True

    def who(self, bearer: str) -> str | None:
        """The invited box with this key. Takes as long whichever it is."""
        said, found = hash_of(bearer), None
        for name, kept in self.keys.items():
            if hmac.compare_digest(said, kept):
                found = name
        return found

    def take(self, name: str, body: bytes, sender: str) -> None:
        """ValueError when it is no report."""
        from .fleet import Box, tidy
        from .remotes import Remote

        report = tidy(json.loads(body))
        # Nothing can be asked or started over there.
        report.update(control=False, messages=False, record=False)
        now = self.clock()
        with self._lock:
            if name not in self.keys:
                return
            b = self._boxes.get(name)
            if b is None:
                b = self._boxes[name] = Box(Remote(name, sender, radios=False), since=now)
            if b.state != "up":
                b.state, b.since = "up", now
            b.message, b.seen, b.report = "", now, report
            b.remote = Remote(name, sender, radios=False)
            b.offset_s = round(report["time"] - now, 1) if report["time"] is not None else None
        self.changed()

    def boxes(self) -> list[Any]:
        from dataclasses import replace

        from .fleet import Box
        from .remotes import Remote

        now, out = self.clock(), []
        with self._lock:
            for name in self.keys:
                b = self._boxes.get(name)
                if b is None:
                    b = Box(Remote(name, "", radios=False), since=self.started,
                            message="It has not called yet.")  # fmt: skip
                elif b.state == "up" and now - b.seen > QUIET:
                    b.state, b.since = "down", now
                    b.message = "it does not call any more"
                out.append(replace(b))
        return out


class _Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "sdrbox", ""
    protocol_version = "HTTP/1.0"  # one request for each connection
    timeout = SOCKET_WAIT
    server: Listener

    def log_message(self, *_: Any) -> None:
        """The whole internet knocks at an open port: that is no news."""

    def _say(self, status: int, data: dict) -> None:
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _no(self) -> None:
        self._say(404, {"detail": "nothing here"})

    do_GET = do_HEAD = do_PUT = _no

    def do_POST(self) -> None:
        value = self.headers.get("Authorization", "")
        name = self.server.post.who(value[7:].strip()) if value[:7] == "Bearer " else None
        if name is None or self.path != PATH:
            self._no()
            return
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"\d{1,9}", length) or int(length) > MAX_BODY:
            self._say(413, {"detail": "the report is too long"})
            return
        body = self.rfile.read(int(length))
        try:
            self.server.post.take(name, body, self.client_address[0])
        except (ValueError, RecursionError):
            self._say(422, {"detail": "that is no report of a box"})
            return
        self._say(200, {"again": EVERY})


class Listener(ThreadingHTTPServer):
    """HTTPS for reports only."""

    daemon_threads = True
    block_on_close = False
    request_queue_size = 16

    def __init__(self, host: str, port: int, post: Post, cert: str, key: str):
        self.post = post
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.minimum_version = ssl.TLSVersion.TLSv1_2
        self.tls.load_cert_chain(cert, key)
        self._room = threading.BoundedSemaphore(AT_ONCE)
        if ":" in host:
            self.address_family = socket.AF_INET6
        super().__init__((host, port), _Handler)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._room.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._room.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        # The handshake here, not in accept(): a caller that says nothing holds up nobody else.
        # A caller that sends a byte now and then is ended as a whole, not only byte by byte.
        end = threading.Timer(2 * SOCKET_WAIT, _cut, (request,))
        end.daemon = True
        end.start()
        try:
            request.settimeout(SOCKET_WAIT)
            with contextlib.suppress(OSError, ValueError):
                request = self.tls.wrap_socket(request, server_side=True)
                self.finish_request(request, client_address)
        finally:
            end.cancel()
            self.shutdown_request(request)
            self._room.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass


def _cut(sock: socket.socket) -> None:
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


class Reception:
    """The listener, only while somebody is invited."""

    def __init__(self, host: str, cert: str | None, key: str | None, post: Post):
        self.host, self.cert, self.key = host, cert, key
        self.post = post
        self.error: str | None = None
        self._stop = threading.Event()
        self._server: Listener | None = None
        self._thread: threading.Thread | None = None

    def turn(self) -> None:
        if self.post.reread():
            self._close()
        if self._server or not self.post.keys:
            return
        if not self.cert or not self.key:
            self.error = "the dashboard has no certificate, so no box can call"
            return
        try:
            self._server = Listener(self.host, self.post.port, self.post, self.cert, self.key)
        except (OSError, ValueError) as exc:
            self.error = f"cannot listen on port {self.post.port}: {exc}"[:200]
            return
        self.error = None
        threading.Thread(target=self._server.serve_forever, args=(1.0,),
                         name="fleet-reports", daemon=True).start()  # fmt: skip

    def _close(self) -> None:
        server, self._server = self._server, None
        if server:
            server.shutdown()
            server.server_close()

    def _run(self) -> None:
        while not self._stop.is_set():
            self.turn()
            self._stop.wait(3.0 if self._server or not self.post.keys else 30.0)
        self._close()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="fleet-reception", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(5)


# -- the box that calls --------------------------------------------------------------


class Caller:
    """Sends this box's report to the main box again and again, if it was told to."""

    def __init__(self, report: Callable[[], dict], path: Path = CALL, http: Any = None):
        self.report = report
        self.path = path
        self.state = ""  # for the page: "" when nobody is called
        self._http = http
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def turn(self) -> float:
        """One call. How long to wait then."""
        from . import tdoa
        from .tlspin import PinnedContext

        raw = _read(self.path)
        if not raw:
            self.state = ""
            return 5.0
        try:
            host, port, pin, key = raw["host"], int(raw["port"]), raw["pin"], raw["key"]
            context = PinnedContext(pin)
        except (KeyError, TypeError, ValueError):
            self.state = f"cannot read {self.path}"
            return EVERY
        at = f"[{host}]" if ":" in host else host
        status, said = (self._http or tdoa.http)(
            "POST", f"https://{at}:{port}{PATH}", key, self.report(), SOCKET_WAIT, context=context
        )
        if status == 200:
            self.state = f"calls {host}"
            with contextlib.suppress(ValueError, TypeError, KeyError):
                return min(600.0, max(5.0, float(json.loads(said)["again"])))
            return EVERY
        why = said[:200].decode("utf-8", "replace") if status == 0 else f"HTTP {status}"
        self.state = f"cannot reach {host}: {why}"
        return EVERY

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                wait = self.turn()
            except Exception as exc:  # the next call may go well
                self.state, wait = f"cannot call: {exc!r}"[:200], EVERY
            # Not all boxes in step.
            self._stop.wait(wait * (0.9 + 0.2 * secrets.randbelow(100) / 100))

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="fleet-call", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(2)


# -- commands ------------------------------------------------------------------------

PREFIX = "sdrbox-call:"


def cmd_invite(args: Any, out: Any) -> int:
    from . import cli, fleet

    path = Path(args.file)
    port, boxes = invited(path)
    if not args.name:
        for name in boxes:
            out.write(f"{name}\n")
        out.write(f"Port {port}\n" if boxes else "Nobody is invited.\n")
        return 0
    name = args.name.strip()
    if not name or len(name) > 80 or "/" in name or not name.isprintable():
        out.write("error: a name has 1 to 80 characters and no slash\n")
        return 2
    if args.off:
        if boxes.pop(name, None) is None:
            out.write(f"error: {name} is not invited\n")
            return 2
        return cli.write_secret(path, json.dumps({"port": port, "boxes": boxes}), out) or _said(
            out, f"{name} is shut out now.\n"
        )
    if not args.host or not fleet._address(args.host):
        out.write("error: --host: the address under which the other box reaches this one\n")
        return 2
    try:
        pin = fleet.pin_of_file(args.cert_file)
    except (OSError, ValueError) as exc:
        out.write(f"error: cannot read this box's certificate {args.cert_file}: {exc}\n")
        return 2
    if name not in boxes and len(boxes) >= MAX_BOXES:
        out.write(f"error: {MAX_BOXES} boxes are invited already\n")
        return 2
    port = args.port or port
    key = secrets.token_urlsafe(32)
    boxes[name] = hash_of(key)
    if code := cli.write_secret(path, json.dumps({"port": port, "boxes": boxes}), out):
        return code
    pairing = fleet.Pairing(name if fleet._address(name) else "box", (args.host,), port, pin, key)
    return _said(
        out,
        f"This code lets one box report here as {name}, and nothing else. Keep it like a password.\n\n"
        f"{pairing.code(PREFIX)}\n\n"
        "On that box run `sudo sdrbox fleet call` and paste it there.\n"
        f"This box listens on port {port} from now on. If a router is in between, forward\n"
        f"TCP port {port} to this box, never the port of the dashboard (docs/fleet.md).\n",
    )


def _said(out: Any, text: str) -> int:
    out.write(text)
    return 0


def cmd_call(args: Any, out: Any) -> int:
    import sys

    from . import cli, fleet

    path = Path(args.file)
    if args.off:
        try:
            path.unlink()
        except FileNotFoundError:
            return _said(out, "This box calls nobody.\n")
        except OSError as exc:
            out.write(f"error: cannot remove {path}: {exc}\n")
            return 2
        return _said(out, "This box calls nobody any more.\n")
    text = args.code
    if not text:
        out.write("Paste the code from `sudo sdrbox fleet invite NAME` on the main box:\n")
        if hasattr(out, "flush"):
            out.flush()
        text = sys.stdin.readline(2 * fleet.MAX_CODE)
    try:
        pairing = fleet.read_code(text, PREFIX)
        host = pairing.addresses[0]
        why = fleet.answers(host, pairing.port, pairing.pin)
    except ValueError as exc:
        out.write(f"error: {exc}\n")
        return 2
    told = {"host": host, "port": pairing.port, "pin": pairing.pin, "key": pairing.key}
    if code := cli.write_secret(path, json.dumps(told), out):
        return code
    out.write(
        f"This box reports to {host}, port {pairing.port}, every {EVERY} seconds from now on.\n"
    )
    if why:
        out.write(f"It does not answer there yet ({why}). This box goes on trying.\n")
    return 0
