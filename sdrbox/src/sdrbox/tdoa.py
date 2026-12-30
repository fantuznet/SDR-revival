"""TDOA hunt mode and the live map: locate a transmitter again and again.

The `tdoa:` section of the stations file names the nodes file of
`sdrdsp tdoa` (docs/tdoa.md) and what to listen to:

    tdoa:
      nodes: /etc/sdrbox/tdoa-nodes.toml   # positions and radios of the nodes
      freq: 227.0M                         # centre of the recordings
      rate: 2.4M
      seconds: 1                           # length of each recording
      every: 60                            # hunt mode: seconds between fixes
      hunt: false                          # start hunting when sdrbox starts
      keep_recordings: false               # keep the IQ of every run (large)
      lead: 3                              # remote nodes: start this many s ahead
      max_offset: 0.05                     # remote nodes: clocks agree to within this
      format: ci16                         # remote nodes: ci8 halves the download

Each run records on every node at once (`sdrdsp tdoa capture`), locates the
target (`sdrdsp tdoa locate`), appends the fix to the fixes log
(/var/lib/sdrbox/tdoa/fixes.jsonl), and posts it to the live feed. The
dashboard's TDOA panel draws the nodes, the references and the track of
fixes, and switches hunt mode on and off.

    sdrbox tdoa run              one fix now, printed
    sdrbox tdoa hunt --count 10  ten fixes, `every` seconds apart, in the foreground
    sdrbox tdoa fixes            the latest fixes from the log

The nodes' radios that sdrbox knows (by serial, the PC's and the edge
nodes') are taken like a station takes them: a station using one of them
makes the run fail with "busy" rather than fight over it. Edge-node radios
are opened through SoapyRemote.

A node with `box = "attic"` in the nodes file (a node far away, over WireGuard;
docs/wireguard.md) is not streamed: the PC asks it to record at an agreed time
(now + `lead`), records its own radios at that moment too, downloads the
node's file, and lines the recordings up on the reference (`locate
--max-offset`). See sdrbox.tdoa_node for the node side. The name is one that
`sudo sdrbox fleet join` paired: its address, its fleet key and the pin of its
certificate are in the stations file's `remotes:`. The node must allow it with
`sudo sdrbox fleet share --record`.

Without a pairing a node is described by hand: `agent = "https://10.8.0.2:8080"`,
`token_file` (its fleet key, or its dashboard token) and either `cert_pin` (which
machine it is, tlspin.py) or `ca_cert`. With `ca_cert`, a raw VPN address in
`agent` must be in the node certificate's IP SAN.
`sdrbox tdoa nodes` shows whether each node answers, its round trip, how
far its clock is from the PC's, and whether its radio is free. With --simulate,
recordings are synthetic and the target circles the nodes, so the map and
hunt mode can be tried with no radio at all. Nothing is transmitted.
"""

from __future__ import annotations

import contextlib
import http.client as http_client
import json
import math
import os
import queue
import re
import shutil
import socket
import ssl
import stat
import tempfile
import threading
import time
import tomllib
import urllib.parse
from collections.abc import Callable
from concurrent.futures import Future, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from . import bench, boxconf, faults, fileio, sdrdsp_jobs
from . import config as cfg
from .leases import DeviceBusy, Lease
from .paths import native
from .remotes import Remote
from .tlspin import PIN_RE, PinnedContext
from .units import format_hz, parse_hz

DEFAULT_FIXES = native("/var/lib/sdrbox/tdoa/fixes.jsonl")
OWNER = "tdoa"
SIM_RADIUS_M = 1500.0  # the simulated target circles the nodes' centre at this distance
SIM_STEPS = 24  # ... once every this many runs
HTTP_BODY_MAX = 1 << 20  # status/error JSON must stay small
SIGMF_META_MAX = 1 << 20
DOWNLOAD_CHUNK = 1 << 20
DOWNLOAD_SLACK = 64 << 10
FORMAT_BYTES = {"ci8": 2, "ci16": 4, "cf32": 8}
DEFAULT_MAX_RUN_BYTES = 8 << 30
MIN_MAX_RUN_BYTES = 2 << 20
MAX_MAX_RUN_BYTES = 64 << 30
MAX_TDOA_NODES = 64
MAX_TDOA_REFERENCES = 64
PLACE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
AGENT_WORKERS = 8
CLOCK_TRIES = 3  # questions to a node before its clock counts as wrong
AGENT_CONTROL_TIMEOUT = 2.0
AGENT_FANOUT_DEADLINE = 5.0
AGENT_CLEANUP_DEADLINE = 3.0
AGENT_DOWNLOAD_TIMEOUT = 300.0
AGENT_DOWNLOAD_DEADLINE = 305.0
# One run can enqueue two bounded downloads per node. Keep that legitimate
# 64-node fan-out representable while still making the process-wide backlog a
# small, absolute constant across concurrent hunts/health requests.
AGENT_QUEUE_MAX = MAX_TDOA_NODES * 2
AGENT_READ_SLICE = 1 << 16
FIXES_MAX_BYTES = 8 << 20
FIXES_TARGET_BYTES = 6 << 20
FIXES_MAX_RECORDS = 4096
FIXES_LINE_MAX = 64 << 10
TOKEN_MAX_BYTES = 4096
CA_CERT_MAX_BYTES = 4 << 20
_FIXES_LOCK = threading.Lock()


def _byte_size(value: Any) -> int:
    """A byte count, accepting exact bytes and friendly KiB/MiB/GiB values."""
    if isinstance(value, bool):
        raise ValueError(f"not a byte size: {value!r}")
    if isinstance(value, int):
        if value < 0:
            raise ValueError(f"not a byte size: {value!r}")
        return value
    if isinstance(value, float):
        number, scale = value, 1
    else:
        text = str(value).strip().replace(" ", "").lower()
        scale = 1
        for suffix, multiplier in (
            ("gib", 2**30),
            ("gb", 10**9),
            ("mib", 2**20),
            ("mb", 10**6),
            ("kib", 2**10),
            ("kb", 10**3),
            ("b", 1),
        ):
            if text.endswith(suffix):
                text, scale = text[: -len(suffix)], multiplier
                break
        try:
            number = float(text)
        except ValueError:
            raise ValueError(f"not a byte size: {value!r}") from None
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"not a byte size: {value!r}")
    return int(number * scale)


def _read_regular_file(path: str | os.PathLike, limit: int) -> bytes:
    """Bounded, nonblocking, no-follow read of one regular configuration file."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    if stat.S_ISLNK(os.lstat(path).st_mode):
        raise ValueError("symbolic links are not allowed")
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("not a regular file")
        if info.st_size > limit:
            raise ValueError(f"exceeds {limit} bytes")
        chunks = bytearray()
        while len(chunks) <= limit:
            chunk = os.read(fd, min(64 << 10, limit - len(chunks) + 1))
            if not chunk:
                break
            chunks.extend(chunk)
        if len(chunks) > limit:
            raise ValueError(f"exceeds {limit} bytes")
        return bytes(chunks)
    finally:
        os.close(fd)


@dataclass
class HuntConfig:
    nodes: Path
    freq: float
    rate: float = 2.4e6
    seconds: float = 1.0
    every: float = 60.0
    gain: float | None = None
    hunt: bool = False
    keep_recordings: bool = False
    lead: float = 3.0
    max_offset: float = 0.05
    format: str = "ci16"
    max_run_bytes: int = DEFAULT_MAX_RUN_BYTES


def parse(section: Any) -> HuntConfig | None:
    """The `tdoa:` section, or None when there is none."""
    if section is None:
        return None
    if not isinstance(section, dict):
        raise cfg.ConfigError("tdoa: must be a mapping (nodes, freq, ...)")
    for key in ("nodes", "freq"):
        if key not in section:
            raise cfg.ConfigError(f"tdoa: needs {key}")
    try:
        hc = HuntConfig(
            nodes=native(str(section["nodes"])),
            freq=parse_hz(section["freq"]),
            rate=parse_hz(section.get("rate", "2.4M")),
            seconds=float(section.get("seconds", 1.0)),
            every=float(section.get("every", 60.0)),
            gain=None if section.get("gain") is None else float(section["gain"]),
            hunt=bool(section.get("hunt", False)),
            keep_recordings=bool(section.get("keep_recordings", False)),
            lead=float(section.get("lead", 3.0)),
            max_offset=float(section.get("max_offset", 0.05)),
            format=str(section.get("format", "ci16")),
            max_run_bytes=_byte_size(section.get("max_run_bytes", DEFAULT_MAX_RUN_BYTES)),
        )
    except (TypeError, ValueError) as exc:
        raise cfg.ConfigError(f"tdoa: {exc}") from None
    if not math.isfinite(hc.freq) or hc.freq <= 0:
        raise cfg.ConfigError("tdoa: freq must be finite and positive")
    if not math.isfinite(hc.seconds) or not 0.05 <= hc.seconds <= 30:
        raise cfg.ConfigError("tdoa: seconds must be between 0.05 and 30")
    if not math.isfinite(hc.every) or hc.every < max(5.0, hc.seconds * 2):
        raise cfg.ConfigError("tdoa: every must be at least 5 s and twice `seconds`")
    if not math.isfinite(hc.lead) or not 0.5 <= hc.lead <= 60:
        raise cfg.ConfigError("tdoa: lead must be between 0.5 and 60 s")
    if not math.isfinite(hc.max_offset) or not 0.001 <= hc.max_offset <= 1:
        raise cfg.ConfigError("tdoa: max_offset must be between 0.001 and 1 s")
    if hc.format not in ("ci8", "ci16", "cf32"):
        raise cfg.ConfigError("tdoa: format must be ci8, ci16 or cf32")
    if not MIN_MAX_RUN_BYTES <= hc.max_run_bytes <= MAX_MAX_RUN_BYTES:
        raise cfg.ConfigError(
            f"tdoa: max_run_bytes must be between {MIN_MAX_RUN_BYTES} and {MAX_MAX_RUN_BYTES}"
        )
    if not math.isfinite(hc.rate) or hc.rate <= 0:
        raise cfg.ConfigError("tdoa: rate must be finite and positive")
    if hc.gain is not None and not math.isfinite(hc.gain):
        raise cfg.ConfigError("tdoa: gain must be finite")
    if hc.every < hc.seconds * 2 + hc.lead:
        raise cfg.ConfigError("tdoa: every must leave room for `lead` and twice `seconds`")
    return hc


def read_nodes(path: Path) -> dict:
    """Names and positions from the nodes file, for the map."""
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)

    nodes = raw.get("nodes", {})
    references = raw.get("references", {})
    if not isinstance(nodes, dict) or not isinstance(references, dict):
        raise ValueError("nodes and references must be TOML tables")
    if len(nodes) > MAX_TDOA_NODES:
        raise ValueError(f"nodes file has more than {MAX_TDOA_NODES} nodes")
    if len(references) > MAX_TDOA_REFERENCES:
        raise ValueError(f"nodes file has more than {MAX_TDOA_REFERENCES} references")
    for name in (*nodes, *references):
        if not PLACE_NAME_RE.fullmatch(name):
            raise ValueError(
                f"invalid place name {name!r}: use 1-64 letters, digits, '.', '_' or '-'"
            )

    def places(table: dict) -> list[dict]:
        out = []
        for name, d in (table or {}).items():
            if not isinstance(d, dict):
                raise ValueError(f"place {name!r} must be a TOML table")
            try:
                lat, lon = float(d["lat"]), float(d["lon"])
            except (KeyError, TypeError, ValueError):
                raise ValueError(f"place {name!r} needs numeric lat and lon") from None
            if not math.isfinite(lat) or not -90 <= lat <= 90:
                raise ValueError(f"place {name!r}: lat must be finite and between -90 and 90")
            if not math.isfinite(lon) or not -180 <= lon <= 180:
                raise ValueError(f"place {name!r}: lon must be finite and between -180 and 180")
            out.append(
                {
                    "name": name,
                    "lat": lat,
                    "lon": lon,
                    "device": str(d.get("device", "")),
                    "agent": str(d.get("agent", "")).rstrip("/"),
                    "token_file": str(d.get("token_file", "")),
                    "ca_cert": str(d.get("ca_cert", "")),
                    "cert_pin": str(d.get("cert_pin", "")),
                    "box": str(d.get("box", "")),
                }
            )
        return out

    return {"nodes": places(nodes), "references": places(references)}


def by_box(node: dict, remotes: list[Remote]) -> dict:
    """The node with `box` turned into its address, key and certificate check, or
    with `problem`: why it cannot be asked. Nodes without a box pass through."""
    pin, box = node.get("cert_pin"), node.get("box")
    problem = None
    if box:
        found = next((r for r in remotes if r.name == box), None)
        if any(node.get(k) for k in ("agent", "token_file", "ca_cert", "cert_pin")):
            problem = "box stands alone: agent, token_file, ca_cert and cert_pin come from it"
        elif found is None:
            problem = f"no box named {box} in remotes: (sudo sdrbox fleet join)"
        elif not found.key_file:
            problem = f"{box} is not paired yet (sudo sdrbox fleet join)"
        else:
            return {
                **node,
                "agent": found.dashboard_url,
                "token_file": found.key_file,
                "ca_cert": found.dashboard_ca or "",
                "cert_pin": found.dashboard_pin or "",
            }
    elif pin and not PIN_RE.fullmatch(pin):
        problem = "cert_pin must be 64 hexadecimal digits"
    elif pin and node.get("ca_cert"):
        problem = "cert_pin and ca_cert: give one of them"
    elif pin and not node.get("agent", "").startswith("https://"):
        problem = "cert_pin needs an https:// agent"
    return {**node, "problem": problem} if problem else node


def expected_run_bytes(hc: HuntConfig, nodes: list[dict], simulate: bool = False) -> int:
    """Maximum accepted IQ and metadata for one run, before radios start."""
    seconds = min(hc.seconds, 0.3) if simulate else hc.seconds
    # All participants use `format` when any node is an agent. An all-local
    # or simulated capture retains sdrdsp's cf32 default.
    fmt = hc.format if not simulate and any(n.get("agent") for n in nodes) else "cf32"
    data = math.ceil(hc.rate * seconds) * FORMAT_BYTES[fmt]
    per_node = data + max(DOWNLOAD_SLACK, data // 100) + SIGMF_META_MAX
    return per_node * len(nodes)


# ----------------------------------------------------------------- fixes log


def _valid_fix(line: bytes) -> dict | None:
    """Parse one bounded JSONL record, ignoring corrupt or partial records."""
    if not line or len(line) > FIXES_LINE_MAX:
        return None
    try:
        fix = json.loads(line)
    except (UnicodeDecodeError, ValueError):
        return None
    return fix if isinstance(fix, dict) and "lat" in fix and "lon" in fix else None


def _read_fixes_unlocked(path: Path, last: int) -> list[dict]:
    """Read only the bounded tail of the JSONL file.

    Seeking from EOF avoids making the service's memory use depend on how old
    an installation is.  When the seek lands inside a record, that partial
    first line is discarded.  The append path also rotates the file, but this
    bound protects upgrades from an older, unbounded log too.
    """
    wanted = max(0, min(int(last or FIXES_MAX_RECORDS), FIXES_MAX_RECORDS))
    if wanted == 0:
        return []
    try:
        with open(path, "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            start = max(0, size - FIXES_MAX_BYTES)
            fh.seek(start)
            data = fh.read(FIXES_MAX_BYTES)
    except FileNotFoundError:
        return []
    if start:
        _, separator, data = data.partition(b"\n")
        if not separator:
            return []
    out: list[dict] = []
    for line in data.splitlines():
        fix = _valid_fix(line.strip())
        if fix is not None:
            out.append(fix)
    return out[-wanted:]


def _rotate_fixes_unlocked(path: Path) -> None:
    """Atomically retain the newest valid records within the target size."""
    fixes = _read_fixes_unlocked(path, FIXES_MAX_RECORDS)
    kept: list[bytes] = []
    total = 0
    for fix in reversed(fixes):
        line = json.dumps(fix, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        if len(line) > FIXES_LINE_MAX:
            continue
        if kept and total + len(line) > FIXES_TARGET_BYTES:
            break
        if len(line) > FIXES_TARGET_BYTES:
            continue
        kept.append(line)
        total += len(line)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fh:
            tmp = Path(fh.name)
            for line in reversed(kept):
                fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        # Another process can still be reading the map history on Windows.
        fileio.replace(tmp, path)
        tmp = None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def append_fix(path: Path, fix: dict) -> bool:
    try:
        line = json.dumps(fix, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    except (TypeError, ValueError):
        return False
    if len(line) > FIXES_LINE_MAX:
        return False
    try:
        with _FIXES_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "ab") as fh:
                fh.write(line)
            if path.stat().st_size > FIXES_MAX_BYTES:
                _rotate_fixes_unlocked(path)
        return True
    except OSError:
        return False


def read_fixes(path: Path, last: int = 200) -> list[dict]:
    """Newest valid fixes, capped even when callers ask for an unbounded log."""
    with _FIXES_LOCK:
        return _read_fixes_unlocked(path, last)


def summary(fix: dict) -> dict:
    """What goes into the log and the feed: the fix without per-node detail."""
    keep = (
        "time",
        "lat",
        "lon",
        "residual_m",
        "sigma_m",
        "ellipse_m",
        "ambiguous",
        "alternatives",
        "error_m",
        "frequency",
        "run",
        "map",
        "nodes",
    )
    return {k: fix[k] for k in keep if k in fix}


# -------------------------------------------------------------------- runs


def simulated_target(nodes: list[dict], k: int) -> tuple[float, float]:
    """Run k's target position for --simulate: a circle around the nodes."""
    lat0 = sum(n["lat"] for n in nodes) / len(nodes)
    lon0 = sum(n["lon"] for n in nodes) / len(nodes)
    a = 2 * math.pi * (k % SIM_STEPS) / SIM_STEPS
    dlat = SIM_RADIUS_M * math.sin(a) / 111_320
    dlon = SIM_RADIUS_M * math.cos(a) / (111_320 * math.cos(math.radians(lat0)))
    return lat0 + dlat, lon0 + dlon


Runner = Callable[[list[str], float], tuple[int, str]]
# http(method, url, token, json_body, timeout) -> (status, body bytes)
Http = Callable[[str, str, str | None, dict | None, float], tuple[int, bytes]]
Download = Callable[[str, str | None, Path, float, int], tuple[int, bytes]]


class _BoundedDaemonPool:
    """A fixed process-wide pool for potentially hostile remote nodes.

    Python cannot cancel a thread blocked in DNS resolution.  A fresh executor
    per hunt therefore lets repeated requests accumulate non-daemon threads.
    This pool has a fixed number of daemon workers and a bounded queue: even a
    broken resolver can exhaust remote-node capacity, but cannot grow process
    memory/thread count or hold shutdown open indefinitely.
    """

    def __init__(self, workers: int, queued: int):
        self.tasks: queue.Queue[tuple[Future, Callable[[], Any]]] = queue.Queue(queued)
        self.threads = [
            threading.Thread(target=self._worker, name=f"tdoa-agent-{i}", daemon=True)
            for i in range(workers)
        ]
        for thread in self.threads:
            thread.start()

    def _worker(self) -> None:
        while True:
            future, call = self.tasks.get()
            try:
                if future.set_running_or_notify_cancel():
                    try:
                        future.set_result(call())
                    except BaseException as exc:
                        future.set_exception(exc)
            finally:
                self.tasks.task_done()

    def submit(self, call: Callable[[], Any]) -> Future:
        future: Future = Future()
        try:
            self.tasks.put_nowait((future, call))
        except queue.Full:
            future.set_exception(RuntimeError("remote-node worker queue is full"))
        return future


_AGENT_POOL: _BoundedDaemonPool | None = None
_AGENT_POOL_LOCK = threading.Lock()


def _agent_pool() -> _BoundedDaemonPool:
    global _AGENT_POOL
    if _AGENT_POOL is None:
        with _AGENT_POOL_LOCK:
            if _AGENT_POOL is None:
                _AGENT_POOL = _BoundedDaemonPool(AGENT_WORKERS, AGENT_QUEUE_MAX)
    return _AGENT_POOL


def _fanout(items: list, call: Callable[[Any, float], Any], budget: float) -> list[Any]:
    """Call items on a small pool within one aggregate wall-clock budget.

    `call` receives the time left, so queued work cannot start a fresh full
    timeout just before the aggregate deadline. Results preserve input order;
    failures and deadline misses are returned as Exception values.
    """
    if not items:
        return []
    end = time.monotonic() + max(0.01, budget)

    def invoke(item: Any) -> Any:
        left = end - time.monotonic()
        if left <= 0:
            raise TimeoutError("aggregate deadline exceeded")
        return call(item, left)

    pool = _agent_pool()
    futures = {pool.submit(lambda item=item: invoke(item)): i for i, item in enumerate(items)}
    results: list[Any] = [TimeoutError("aggregate deadline exceeded") for _ in items]
    done, pending = wait(futures, timeout=max(0.0, end - time.monotonic()) + 0.01)
    for future in done:
        i = futures[future]
        try:
            results[i] = future.result()
        except Exception as exc:
            results[i] = exc
    for future in pending:
        future.cancel()
    return results


class _RequestWatchdog:
    """Actively close one owned HTTP request at its monotonic deadline."""

    def __init__(self, conn: http_client.HTTPConnection, timeout: float):
        self.conn = conn
        self.response: http_client.HTTPResponse | None = None
        self.sent = self.answered = 0.0  # time.perf_counter()
        self.deadline = time.monotonic() + max(0.01, timeout)
        self.expired = threading.Event()
        self._lock = threading.Lock()
        self._timer = threading.Timer(max(0.01, timeout), self.abort)
        self._timer.daemon = True
        self._timer.start()

    def set_response(self, response: http_client.HTTPResponse) -> None:
        with self._lock:
            self.response = response

    def abort(self) -> None:
        self.expired.set()
        with self._lock:
            response, conn = self.response, self.conn
        if response is not None:
            with contextlib.suppress(OSError, http_client.HTTPException):
                response.close()
        sock = conn.sock
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                sock.close()
        with contextlib.suppress(OSError, http_client.HTTPException):
            conn.close()

    def close(self) -> None:
        self._timer.cancel()
        self.abort()


def _open_response(
    method: str,
    url: str,
    token: str | None,
    data: bytes | None,
    timeout: float,
    ca_cert: str | None = None,
    context: ssl.SSLContext | None = None,
) -> tuple[http_client.HTTPResponse, _RequestWatchdog]:
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("node URL must be an http(s) URL without user information")
    if parsed.scheme == "https":
        if context is None:
            context = ssl.create_default_context()
        if ca_cert:
            ca_data = _read_regular_file(ca_cert, CA_CERT_MAX_BYTES)
            try:
                context.load_verify_locations(cadata=ca_data.decode("ascii"))
            except UnicodeDecodeError:
                context.load_verify_locations(cadata=ca_data)
        conn = http_client.HTTPSConnection(
            parsed.hostname, parsed.port, timeout=max(0.01, timeout), context=context
        )
    else:
        if ca_cert or context is not None:
            raise ValueError("a certificate check is only valid for an https node URL")
        conn = http_client.HTTPConnection(parsed.hostname, parsed.port, timeout=max(0.01, timeout))
    watchdog = _RequestWatchdog(conn, timeout)
    path = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    headers = {"X-Sdrbox": "1", "Connection": "close"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        # Resolve/connect first. If DNS outlives the watchdog there is not yet a
        # socket for it to close, so do not send anything after connect returns.
        conn.connect()
        # If the watchdog closes the socket between this check and request(),
        # HTTPConnection must not silently reconnect and deliver a late POST.
        conn.auto_open = 0
        if watchdog.expired.is_set() or time.monotonic() >= watchdog.deadline:
            raise TimeoutError("absolute request deadline exceeded before send")
        watchdog.sent = time.perf_counter()
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        watchdog.answered = time.perf_counter()
        watchdog.set_response(response)
        return response, watchdog
    except BaseException:
        watchdog.close()
        raise


def _read_chunk(response: http_client.HTTPResponse, watchdog: _RequestWatchdog, size: int) -> bytes:
    remaining = watchdog.deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("absolute request deadline exceeded")
    sock = watchdog.conn.sock
    if sock is not None:
        sock.settimeout(max(0.01, remaining))
    read = getattr(response, "read1", response.read)
    return read(size)


def _bounded_read(
    response: http_client.HTTPResponse, watchdog: _RequestWatchdog, limit: int = HTTP_BODY_MAX
) -> bytes:
    body = bytearray()
    while True:
        chunk = _read_chunk(response, watchdog, min(AGENT_READ_SLICE, limit - len(body) + 1))
        if not chunk:
            break
        body.extend(chunk)
        if len(body) > limit:
            raise ValueError(f"response exceeds {limit} bytes")
    return bytes(body)


def http(
    method: str,
    url: str,
    token: str | None,
    body: dict | None,
    timeout: float,
    ca_cert: str | None = None,
    context: ssl.SSLContext | None = None,
    timing: dict | None = None,
):
    """A request to a node's sdrbox (stdlib only). Status 0 means no answer.
    `context` is a ready TLS context, for a caller that asks often. `timing` gets
    when the request left and the answer began, without connecting and TLS."""
    data = None if body is None else json.dumps(body).encode()
    watchdog: _RequestWatchdog | None = None
    try:
        response, watchdog = _open_response(method, url, token, data, timeout, ca_cert, context)
        if timing is not None:
            timing.update(sent=watchdog.sent, answered=watchdog.answered)
        return response.status, _bounded_read(response, watchdog)
    except (OSError, TimeoutError, ValueError, http_client.HTTPException) as exc:
        return 0, str(exc).encode()
    finally:
        if watchdog is not None:
            watchdog.close()


def download(
    url: str,
    token: str | None,
    dest: Path,
    timeout: float,
    max_bytes: int,
    ca_cert: str | None = None,
    pin: str | None = None,
) -> tuple[int, bytes]:
    """Stream one remote recording into place, never buffering it in RAM.

    A sibling temporary file means an interrupted or oversized transfer never
    leaves a partial SigMF file for the locator to consume.
    """
    tmp: Path | None = None
    watchdog: _RequestWatchdog | None = None
    try:
        context = PinnedContext(pin) if pin else None
        response, watchdog = _open_response("GET", url, token, None, timeout, ca_cert, context)
        if response.status != 200:
            return response.status, _bounded_read(response, watchdog)
        length = response.headers.get("Content-Length")
        declared: int | None = None
        if length:
            try:
                declared = int(length)
                if declared < 0:
                    return 502, b"invalid Content-Length"
                if declared > max_bytes:
                    return 413, f"download exceeds {max_bytes} bytes".encode()
            except ValueError:
                return 502, b"invalid Content-Length"
        dest.parent.mkdir(parents=True, exist_ok=True)
        total = 0
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as fh:
            tmp = Path(fh.name)
            while chunk := _read_chunk(
                response, watchdog, min(DOWNLOAD_CHUNK, max_bytes - total + 1)
            ):
                total += len(chunk)
                if total > max_bytes:
                    return 413, f"download exceeds {max_bytes} bytes".encode()
                fh.write(chunk)
            if declared is not None and total != declared:
                return (
                    502,
                    f"incomplete download: expected {declared}, received {total}".encode(),
                )
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(dest)
        tmp = None
        return response.status, b""
    except http_client.IncompleteRead as exc:
        return 502, f"incomplete download: received {len(exc.partial)} bytes".encode()
    except http_client.HTTPException as exc:
        return 502, str(exc).encode()
    except (OSError, TimeoutError, ValueError) as exc:
        return 0, str(exc).encode()
    finally:
        if watchdog is not None:
            watchdog.close()
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _detail(status: int, body: bytes) -> str:
    try:
        d = json.loads(body)
        if isinstance(d, dict) and d.get("detail"):
            return str(d["detail"])
    except ValueError:
        pass
    text = body.decode(errors="replace").strip()
    return text or f"HTTP {status}" if status else (text or "no answer")


def _refusal(status: int, body: bytes) -> str:
    """What a node said instead of recording, in words that help."""
    if status == 401:
        return (
            "it does not accept our key for recording: run `sudo sdrbox fleet share "
            "--record` there, and check that it has a tdoa_node: section"
        )
    return _detail(status, body)


def _token(node: dict) -> str | None:
    path = node.get("token_file")
    if not path:
        return None
    try:
        raw = _read_regular_file(path, TOKEN_MAX_BYTES)
        token = raw.decode("utf-8", errors="strict").strip()
        if not token:
            raise ValueError("is empty")
        if "\n" in token or "\r" in token:
            raise ValueError("contains more than one line")
        return token
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise RuntimeError(f"node {node['name']}: cannot read token_file: {exc}") from None


def node_mode(node: dict) -> str:
    if node.get("agent") or node.get("box"):
        return "agent"
    if "remote=" in node.get("device", ""):
        return "soapyremote"
    return "local" if node.get("device") else "none"


def _soapy_host(device: str) -> tuple[str, int] | None:
    for part in device.split(","):
        if part.startswith("remote=tcp://"):
            host, _, port = part[len("remote=tcp://") :].rpartition(":")
            if host and port.isdigit():
                return host.strip("[]"), int(port)
    return None


class Hunter:
    """One fix per run(); hunt mode repeats it every `every` seconds."""

    def __init__(
        self,
        hc: HuntConfig,
        *,
        data_dir: Path,
        fixes: Path = DEFAULT_FIXES,
        stations: str | Path | None = None,
        manager: Any = None,
        simulate: bool = False,
        runner: Runner | None = None,
        sdrdsp_dir: Path | None = None,
        python: str | None = None,
        http: Http | None = None,
        downloader: Download | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self.hc = hc
        self._native_http = http is None
        self.http = http or globals()["http"]
        # Tests and embedded callers can provide an in-process HTTP bridge.
        # Production uses the streaming downloader above; the bridge adapter
        # still enforces the same byte ceiling and atomic publication.
        self._native_downloader = downloader is None and http is None
        self.downloader = downloader or (
            globals()["download"] if http is None else self._buffered_download
        )
        self.clock = clock
        self.data_dir = Path(data_dir)
        self.fixes = fixes
        self.stations = stations  # its remotes: name the boxes of the nodes file
        self.manager = manager
        self.simulate = simulate
        self.runner = runner
        self.prefix = [
            "env",
            f"PYTHONPATH={sdrdsp_dir or sdrdsp_jobs.default_repo_dir()}",
            python or sdrdsp_jobs.default_python(),
            "-m",
            "sdrdsp",
            "tdoa",
        ]
        self.runs = 0
        self.last_error: str | None = None
        self.last_run: float | None = None
        self._lock = threading.Lock()  # one run at a time
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def nodes(self) -> list[dict]:
        """The nodes, each with what it takes to ask it. The stations file is read
        again every time: a pairing made or ended meanwhile counts."""
        found = read_nodes(self.hc.nodes)["nodes"]
        paired: list[Remote] = []
        if self.stations and any(n["box"] for n in found):
            from .fleet import read_remotes

            try:
                paired = read_remotes(self.stations)
            except (OSError, ValueError, yaml.YAMLError) as exc:
                raise ValueError(f"remotes: of {self.stations}: {exc}") from None
        return [by_box(n, paired) for n in found]

    def _node_http(
        self,
        method: str,
        url: str,
        node: dict,
        token: str | None,
        body: dict | None,
        timeout: float,
        timing: dict | None = None,
    ) -> tuple[int, bytes]:
        if self._native_http:
            pin = node.get("cert_pin")
            context = PinnedContext(pin) if pin else None
            ca = node.get("ca_cert") or None
            return self.http(method, url, token, body, timeout, ca, context, timing)
        return self.http(method, url, token, body, timeout)

    def _node_download(
        self,
        url: str,
        node: dict,
        token: str | None,
        dest: Path,
        timeout: float,
        max_bytes: int,
    ) -> tuple[int, bytes]:
        if self._native_downloader:
            ca, pin = node.get("ca_cert") or None, node.get("cert_pin") or None
            return self.downloader(url, token, dest, timeout, max_bytes, ca, pin)
        return self.downloader(url, token, dest, timeout, max_bytes)

    def _buffered_download(
        self, url: str, token: str | None, dest: Path, timeout: float, max_bytes: int
    ) -> tuple[int, bytes]:
        status, body = self.http("GET", url, token, None, timeout)
        if status != 200:
            return status, body
        if len(body) > max_bytes:
            return 413, f"download exceeds {max_bytes} bytes".encode()
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as fh:
                tmp = Path(fh.name)
                fh.write(body)
                fh.flush()
                os.fsync(fh.fileno())
            tmp.replace(dest)
            tmp = None
            return 200, b""
        except OSError as exc:
            return 0, str(exc).encode()
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    # -- radios --------------------------------------------------------------
    def local_devices(self, nodes: list[dict]) -> list[str]:
        """Keys of the radios (the PC's and edge nodes') that the nodes file uses."""
        if self.manager is None:
            return []
        keys = []
        for r in self.manager.resolved.values():
            dev = r.device
            if dev is None or not dev.serial:
                continue
            if any(f"serial={dev.serial}" in n["device"] for n in nodes):
                keys.append(dev.key)
        return keys

    def _take(self, keys: list[str]) -> list[Lease]:
        taken: list[Lease] = []
        try:
            for k in keys:
                taken.append(self.manager.leases.acquire(k, OWNER))
        except DeviceBusy as exc:
            self._give(taken)
            raise RuntimeError(f"radio busy: {exc}") from None
        return taken

    def _give(self, leases: list[Lease]) -> None:
        for lease in leases:
            self.manager.leases.release(lease.device, OWNER, lease)

    # -- one run -------------------------------------------------------------
    def run(self) -> dict:
        """Record, locate, log. Returns the fix, or {"error": ...}."""
        if not self._lock.acquire(blocking=False):
            return {"error": "a run is already in progress"}
        try:
            return self._run()
        finally:
            self._lock.release()

    def _run(self) -> dict:
        runner = self.runner or bench.run
        stamp = time.strftime("%Y%m%d-%H%M%S")
        folder = self.data_dir / "tdoa" / f"{stamp}-{self.runs:04d}"
        self.last_run = time.time()
        try:
            nodes = self.nodes()
        except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
            return self._fail(f"nodes file {self.hc.nodes}: {exc}")
        if not nodes:
            return self._fail(f"nodes file {self.hc.nodes}: no valid nodes")
        for n in nodes:
            if n.get("problem") and not self.simulate:
                return self._fail(f"node {n['name']}: {n['problem']}")
        run_bytes = expected_run_bytes(self.hc, nodes, self.simulate)
        if run_bytes > self.hc.max_run_bytes:
            return self._fail(
                f"TDOA run needs {run_bytes} bytes for {len(nodes)} nodes; "
                f"max_run_bytes is {self.hc.max_run_bytes}"
            )
        agents = [n for n in nodes if node_mode(n) == "agent"]
        locate = [*self.prefix, "locate", str(self.hc.nodes), str(folder)]
        if agents:
            locate += ["--max-offset", f"{self.hc.max_offset:g}"]
        keys: list[str] = []
        record: list[str] | None
        if self.simulate:
            lat, lon = simulated_target(nodes, self.runs)
            record = [
                *self.prefix,
                "simulate",
                str(self.hc.nodes),
                str(folder),
                "--rate",
                f"{self.hc.rate:.0f}",
                "--seconds",
                f"{min(self.hc.seconds, 0.3):g}",
                "--target",
                f"{lat:.6f},{lon:.6f}",
                "--seed",
                str(self.runs),
            ]
            if agents:  # remote nodes start when their own clock says so
                record += ["--offset-ms", f"{self.hc.max_offset * 1000 * 0.6:g}"]
            agents = []
        else:
            direct = [n for n in nodes if not n["agent"]]
            record = self._capture_cmd(folder, direct, nodes)
            keys = self.local_devices(direct)
        self.runs += 1
        asked: list[tuple] = []
        try:
            if agents:
                start_at = self.clock() + self.hc.lead
                if record is not None:
                    record += ["--start-at", f"{start_at:.6f}", "--format", self.hc.format]
                asked = self._ask_agents(agents, folder.name, start_at)
            taken = self._take(keys) if keys else []
            try:
                if record is not None:
                    code, out = runner(record, self.hc.seconds + self.hc.lead + 60)
                    if code != 0:
                        return self._fail(_tail(out, f"recording failed (exit {code})"))
            finally:
                self._give(taken)
            if asked:
                self._fetch_agents(asked, folder)
            code, out = runner(locate, 120)
            fix = _json_event(out, "tdoa")
            if code != 0 or fix is None:
                return self._fail(_tail(out, f"locate failed (exit {code})"))
        except RuntimeError as exc:
            return self._fail(str(exc))
        finally:
            # Idempotent best effort: this also covers a failed local capture,
            # a truncated remote transfer and a failed locator. Active node
            # recordings mark themselves for deletion when their worker ends.
            self._cleanup_agents(asked)
            if not self.hc.keep_recordings:
                _drop_iq(folder)
        fix["run"] = folder.name
        fix.setdefault("time", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        entry = summary(fix)
        append_fix(self.fixes, entry)
        self.last_error = None
        if self.manager is not None:
            self.manager.publish(
                "tdoa",
                {
                    "text": f"TDOA fix {entry['lat']:.5f}, {entry['lon']:.5f} "
                    f"(+-{(entry.get('ellipse_m') or [0])[0]:.0f} m)",
                    **entry,
                },
            )
        return entry

    # -- recording ------------------------------------------------------------
    def _capture_cmd(self, folder: Path, direct: list[dict], nodes: list[dict]) -> list[str] | None:
        """`sdrdsp tdoa capture` for the radios the PC opens itself (local and
        SoapyRemote), or None when every node records on its own."""
        if not direct:
            return None
        cmd = [
            *self.prefix,
            "capture",
            str(self.hc.nodes),
            str(folder),
            f"{self.hc.freq:.0f}",
            "--rate",
            f"{self.hc.rate:.0f}",
            "--seconds",
            f"{self.hc.seconds:g}",
        ]
        if self.hc.gain is not None:
            cmd += ["--gain", f"{self.hc.gain:g}"]
        if len(direct) < len(nodes):
            cmd += ["--only", ",".join(n["name"] for n in direct)]
        return cmd

    def _ask_agents(self, agents: list[dict], rid: str, start_at: float) -> list[tuple]:
        """Ask every remote node to record at start_at. All or nothing: when one
        refuses, the others' recordings are cancelled (deleted once done)."""
        body = {
            "id": rid,
            "freq": self.hc.freq,
            "rate": self.hc.rate,
            "seconds": self.hc.seconds,
            "start_at": start_at,
            # A request delayed in DNS or the network must not create a remote
            # recording after the coordinator has already cleaned this run up.
            "expires_at": start_at + self.hc.seconds + 60,
            "format": self.hc.format,
        }
        if self.hc.gain is not None:
            body["gain"] = self.hc.gain
        asked = [(node, _token(node), rid) for node in agents]

        def post(item, left):
            node, token, _ = item
            return self._node_http(
                "POST",
                f"{node['agent']}/api/tdoa-node/record",
                node,
                token,
                body,
                min(AGENT_CONTROL_TIMEOUT, left),
            )

        results = _fanout(asked, post, AGENT_FANOUT_DEADLINE)
        for (node, _token_value, _), result in zip(asked, results, strict=True):
            if isinstance(result, Exception):
                self._cleanup_agents(asked)
                raise RuntimeError(f"node {node['name']}: control request deadline exceeded")
            status, raw = result
            if status != 202:
                self._cleanup_agents(asked)
                raise RuntimeError(f"node {node['name']}: {_refusal(status, raw)}")
        return asked

    def _cleanup_agents(self, asked: list[tuple]) -> None:
        """Bounded best-effort deletion of every remote recording in a run."""

        def drop(item, left):
            node, token, rid = item
            return self._node_http(
                "DELETE",
                f"{node['agent']}/api/tdoa-node/record/{rid}",
                node,
                token,
                None,
                min(AGENT_CONTROL_TIMEOUT, left),
            )

        with contextlib.suppress(Exception):
            _fanout(asked, drop, AGENT_CLEANUP_DEADLINE)

    def _fetch_agents(self, asked: list[tuple], folder: Path) -> None:
        """Wait for each node's recording, download it as <node>.sigmf-*, delete it there."""
        folder.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.hc.lead + self.hc.seconds + 60
        waiting = list(asked)
        ready: list[tuple[dict, str | None, str, list[str]]] = []
        while waiting:

            def state(item, left):
                node, token, rid = item
                base = f"{node['agent']}/api/tdoa-node/record/{rid}"
                return self._node_http(
                    "GET", base, node, token, None, min(AGENT_CONTROL_TIMEOUT, left)
                )

            round_budget = min(AGENT_FANOUT_DEADLINE, max(0.01, deadline - time.monotonic()))
            results = _fanout(waiting, state, round_budget)
            still_waiting = []
            for (node, token, rid), result in zip(waiting, results, strict=True):
                if isinstance(result, Exception):
                    raise RuntimeError(f"node {node['name']}: control request deadline exceeded")
                status, raw = result
                if status != 200:
                    raise RuntimeError(f"node {node['name']}: {_refusal(status, raw)}")
                try:
                    rec = json.loads(raw)
                except (TypeError, ValueError):
                    raise RuntimeError(f"node {node['name']}: invalid recording status") from None
                if not isinstance(rec, dict) or rec.get("state") not in (
                    "waiting",
                    "recording",
                    "done",
                    "failed",
                ):
                    raise RuntimeError(f"node {node['name']}: invalid recording status")
                if rec["state"] == "failed":
                    raise RuntimeError(f"node {node['name']}: {rec.get('error') or 'failed'}")
                if rec["state"] != "done":
                    still_waiting.append((node, token, rid))
                    continue
                files = rec.get("files")
                if not isinstance(files, list) or len(files) != 2:
                    raise RuntimeError(f"node {node['name']}: invalid recording file list")
                suffixes = {
                    ".sigmf-data"
                    if isinstance(n, str) and n.endswith(".sigmf-data")
                    else ".sigmf-meta"
                    if isinstance(n, str) and n.endswith(".sigmf-meta")
                    else ""
                    for n in files
                }
                if suffixes != {".sigmf-data", ".sigmf-meta"}:
                    raise RuntimeError(f"node {node['name']}: invalid recording filename")
                ready.append((node, token, rid, files))
            waiting = still_waiting
            if waiting:
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"node {waiting[0][0]['name']}: recording not ready in time")
                time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))

        expected = math.ceil(self.hc.rate * self.hc.seconds) * FORMAT_BYTES[self.hc.format]
        data_max = expected + max(DOWNLOAD_SLACK, expected // 100)
        downloads = []
        for node, token, rid, files in ready:
            base = f"{node['agent']}/api/tdoa-node/record/{rid}"
            for name in files:
                suffix = ".sigmf-data" if name.endswith(".sigmf-data") else ".sigmf-meta"
                downloads.append(
                    (
                        node,
                        token,
                        f"{base}/{urllib.parse.quote(name, safe='')}",
                        folder / f"{node['name']}{suffix}",
                        data_max if suffix == ".sigmf-data" else SIGMF_META_MAX,
                    )
                )

        def fetch(item, left):
            _node, token, url, target, limit = item
            return self._node_download(
                url,
                _node,
                token,
                target,
                min(AGENT_DOWNLOAD_TIMEOUT, left),
                limit,
            )

        results = _fanout(downloads, fetch, AGENT_DOWNLOAD_DEADLINE)
        for (node, _token_value, url, _target, _limit), result in zip(
            downloads, results, strict=True
        ):
            name = urllib.parse.unquote(url.rsplit("/", 1)[-1])
            if isinstance(result, Exception):
                raise RuntimeError(f"node {node['name']}: download {name}: deadline exceeded")
            status, raw = result
            if status != 200:
                raise RuntimeError(f"node {node['name']}: download {name}: {_refusal(status, raw)}")

    # -- node health ----------------------------------------------------------
    def nodes_health(self) -> list[dict]:
        """For each node: how it records, whether it answers, the round trip,
        how far its clock is from this one, and its radio's state."""
        nodes = self.nodes()
        if not nodes:
            return []
        results = _fanout(
            nodes,
            lambda node, _left: self._node_health(node),
            AGENT_FANOUT_DEADLINE,
        )
        out = []
        for node, result in zip(nodes, results, strict=True):
            if isinstance(result, Exception):
                out.append(
                    {
                        "name": node["name"],
                        "mode": node_mode(node),
                        "ok": False,
                        "error": "health check deadline exceeded",
                    }
                )
            else:
                out.append(result)
        return out

    def _node_health(self, node: dict) -> dict:
        mode = node_mode(node)
        row: dict = {"name": node["name"], "mode": mode, "ok": True}
        if node.get("problem"):
            row.update(ok=False, error=node["problem"])
        elif mode == "agent":
            row.update(self._agent_health(node))
        elif mode == "soapyremote":
            hp = _soapy_host(node["device"])
            if hp is None:
                row.update(ok=False, error="cannot read remote=tcp://host:port")
            else:
                t0 = time.monotonic()
                try:
                    socket.create_connection(hp, timeout=3).close()
                    row["rtt_ms"] = round((time.monotonic() - t0) * 1000, 1)
                except OSError as exc:
                    row.update(ok=False, error=f"{hp[0]}:{hp[1]}: {exc}")
        elif mode == "none":
            row.update(ok=False, error="no device or agent in the nodes file")
        return row

    def _agent_health(self, node: dict) -> dict:
        try:
            token = _token(node)
        except RuntimeError as exc:
            return {"ok": False, "error": str(exc)}
        best = None
        for _ in range(CLOCK_TRIES):
            answer = self._ask_status(node, token)
            if "error" in answer:
                # A node that answered a moment ago is there: keep that answer.
                if best is None:
                    return {"ok": False, "error": answer["error"], "agent": node["agent"]}
                break
            if best is None or answer["rtt"] < best["rtt"]:
                best = answer
            # A busy computer can lose time in the middle of a question, which looks
            # like a wrong clock. The quickest of three answers tells the two apart.
            if abs(best["offset"]) <= self.hc.max_offset / 2:
                break
        st, offset, clock = best["status"], best["offset"], best["clock"]
        problems = []
        if st.get("problem"):
            problems.append(st["problem"])
        if st.get("busy"):
            problems.append(f"radio busy ({st['busy']})")
        if abs(offset) > self.hc.max_offset / 2:
            problems.append(f"clock {offset * 1000:+.0f} ms from this PC")
        if clock and not clock.get("ok"):
            problems.append(f"chrony: {clock.get('error') or clock.get('leap') or 'not synced'}")
        return {
            "ok": not problems,
            "agent": node["agent"],
            "rtt_ms": round(best["rtt"] * 1000, 1),
            "clock_offset_ms": round(offset * 1000, 1),
            "chrony": clock,
            "radio": st.get("radio"),
            "error": "; ".join(problems) or None,
        }

    def _ask_status(self, node: dict, token: str | None) -> dict:
        """One question to the agent: its `status`, `clock`, the round trip `rtt` and the
        `offset` of its clock from this one in seconds, or an `error`."""
        timing: dict = {}
        t0 = self.clock()
        m0 = time.perf_counter()
        status, raw = self._node_http(
            "GET", f"{node['agent']}/api/tdoa-node", node, token, None, 5, timing
        )
        # Connecting and TLS take several round trips (and on Windows the
        # certificate store is read first): they would look like a wrong clock.
        sent, answered = timing.get("sent", m0), timing.get("answered", time.perf_counter())
        rtt = answered - sent
        if status != 200:
            return {"error": _refusal(status, raw)}
        try:
            st = json.loads(raw)
        except (TypeError, ValueError):
            return {"error": "invalid node status JSON"}
        if not isinstance(st, dict):
            return {"error": "invalid node status object"}
        node_time = st.get("time")
        if (
            isinstance(node_time, bool)
            or not isinstance(node_time, int | float)
            or not math.isfinite(node_time)
        ):
            return {"error": "invalid node clock value"}
        clock = st.get("clock")
        if clock is None:
            clock = {}
        elif not isinstance(clock, dict):
            return {"error": "invalid node clock status"}
        # NTP-style: the node read its clock halfway through the time on the way,
        # and `took` after the question reached it (0 from an older node).
        took = st.get("took")
        if isinstance(took, bool) or not isinstance(took, int | float) or not 0 <= took <= rtt:
            took = 0.0
        offset = float(node_time) - (t0 + (sent - m0) + (rtt + took) / 2)
        return {"status": st, "clock": clock, "rtt": rtt, "offset": offset}

    def _fail(self, why: str) -> dict:
        self.last_error = why
        return {"error": why}

    # -- hunt mode -----------------------------------------------------------
    @property
    def hunting(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.hunting:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="tdoa-hunt", daemon=True)
        self._thread.start()

    def stop(self, wait: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(wait)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            with faults.guard(None, "tdoa", "one measurement failed"):
                self.run()
            self._stop.wait(max(0.0, self.hc.every - (time.monotonic() - t0)))

    def status(self) -> dict:
        return {
            "hunting": self.hunting,
            "every": self.hc.every,
            "freq": self.hc.freq,
            "runs": self.runs,
            "last_run": self.last_run,
            "last_error": self.last_error,
            "simulate": self.simulate,
        }


def _json_event(output: str, event: str) -> dict | None:
    for line in reversed(output.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("event") == event:
                return d
    return None


def _tail(output: str, default: str) -> str:
    lines = [ln for ln in output.strip().splitlines() if ln.strip()]
    return lines[-1] if lines else default


def _drop_iq(folder: Path) -> None:
    """Keep the map, the GeoJSON and the metadata; drop the bulky samples."""
    if not folder.is_dir():
        return
    for f in folder.glob("*.sigmf-data"):
        f.unlink(missing_ok=True)
    if not any(folder.iterdir()):
        shutil.rmtree(folder, ignore_errors=True)


# --------------------------------------------------------------------- CLI


def _hunter(args, out) -> Hunter | None:
    conf = cfg.load(args.config)
    hc = parse(conf.sections.get("tdoa"))
    if hc is None:
        out.write("error: no `tdoa:` section in the stations file (see docs/tdoa.md)\n")
        return None
    return Hunter(
        hc,
        data_dir=Path(args.data_dir) if args.data_dir else boxconf.data_dir(),
        fixes=Path(args.fixes),
        stations=args.config,
        simulate=args.simulate is not None,
    )


def _line(fix: dict) -> str:
    if "error" in fix:
        return f"error: {fix['error']}"
    ell = fix.get("ellipse_m") or [None]
    extra = f", {fix['error_m']} m from the truth" if "error_m" in fix else ""
    amb = ", AMBIGUOUS" if fix.get("ambiguous") else ""
    size = f"+-{ell[0]:.0f} m" if ell[0] is not None else "no ellipse"
    return f"{fix.get('time', '')}  {fix['lat']:.5f}, {fix['lon']:.5f}  {size}{amb}{extra}"


def _node_line(row: dict) -> str:
    bits = [f"{row['name']:<12}", f"{row['mode']:<11}", "ok  " if row["ok"] else "FAIL"]
    if "rtt_ms" in row:
        bits.append(f"round trip {row['rtt_ms']:.0f} ms")
    if "clock_offset_ms" in row:
        bits.append(f"clock {row['clock_offset_ms']:+.1f} ms")
    if row.get("error"):
        bits.append(row["error"])
    return "  ".join(bits)


def cmd_tdoa(args, out) -> int:
    try:
        if args.tdoa_cmd == "fixes":
            fixes = read_fixes(Path(args.fixes), args.last)
            if args.json:
                out.write(json.dumps(fixes, indent=2) + "\n")
            else:
                out.write("\n".join(_line(f) for f in fixes) + "\n" if fixes else "No fixes yet.\n")
            return 0
        hunter = _hunter(args, out)
        if hunter is None:
            return 2
        if args.tdoa_cmd == "nodes":
            rows = hunter.nodes_health()
            if args.json:
                out.write(json.dumps(rows, indent=2) + "\n")
            else:
                out.write("\n".join(_node_line(r) for r in rows) + "\n")
            return 0 if all(r["ok"] for r in rows) else 1
        count = 1 if args.tdoa_cmd == "run" else args.count
        out.write(
            f"Locating on {format_hz(hunter.hc.freq)} with {hunter.hc.nodes}"
            + (f", {count} runs {hunter.hc.every:g} s apart" if count > 1 else "")
            + "...\n"
        )
        failed = 0
        for i in range(count):
            t0 = time.monotonic()
            fix = hunter.run()
            out.write(_line(fix) + "\n")
            failed += "error" in fix
            if i < count - 1:
                time.sleep(max(0.0, hunter.hc.every - (time.monotonic() - t0)))
        return 1 if failed == count else 0
    except (cfg.ConfigError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 2


def add_commands(sub) -> None:
    p = sub.add_parser("tdoa", help="locate a transmitter from several nodes (hunt mode)")
    p.add_argument("--fixes", default=str(DEFAULT_FIXES), help="fixes log (JSON lines)")
    p.add_argument(
        "--data-dir",
        help="recordings go in <data-dir>/tdoa (default SDR_DATA from /etc/sdr-box.conf, /srv/sdr)",
    )
    tsub = p.add_subparsers(dest="tdoa_cmd", required=True)
    tsub.add_parser("run", help="record on every node and locate once").set_defaults(func=cmd_tdoa)
    h = tsub.add_parser("hunt", help="locate again and again, `every` seconds apart")
    h.add_argument("--count", type=int, default=10)
    h.set_defaults(func=cmd_tdoa)
    n = tsub.add_parser("nodes", help="does each node answer, its clock, its radio")
    n.add_argument("--json", action="store_true")
    n.set_defaults(func=cmd_tdoa)
    f = tsub.add_parser("fixes", help="the latest fixes")
    f.add_argument("--last", type=int, default=20)
    f.add_argument("--json", action="store_true")
    f.set_defaults(func=cmd_tdoa)


# --------------------------------------------------------------- dashboard


def make_extension(args, config, manager):
    from fastapi import HTTPException

    from .extensions import Extension

    hc = parse(config.sections.get("tdoa"))
    if hc is None:
        return None
    fixes = Path(getattr(args, "tdoa_fixes", None) or DEFAULT_FIXES)
    hunter = Hunter(
        hc,
        data_dir=manager.settings.data_dir,
        fixes=fixes,
        stations=getattr(args, "config", None),
        manager=manager,
        simulate=getattr(args, "simulate", None) is not None,
    )

    class Tdoa(Extension):
        name = "tdoa"
        script = "tdoa.js"
        page = "track"

        def __init__(self):
            self.hunter = hunter

        def start(self):
            if hc.hunt:
                hunter.start()

        def stop(self):
            hunter.stop()

        def routes(self, app):
            @app.get("/api/tdoa")
            def tdoa(last: int = 200):
                try:
                    places = read_nodes(hc.nodes)
                except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
                    places = {"nodes": [], "references": [], "error": str(exc)}
                for n in places["nodes"]:
                    n["mode"] = "agent" if node_mode(n) == "agent" else "direct"
                    for key in ("device", "agent", "box", "token_file", "ca_cert", "cert_pin"):
                        n.pop(key, None)
                return {
                    **hunter.status(),
                    **places,
                    "fixes": read_fixes(fixes, max(1, min(last, 2000))),
                }

            @app.get("/api/tdoa/nodes")
            def nodes_health():
                try:
                    return {"nodes": hunter.nodes_health()}
                except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
                    raise HTTPException(503, f"nodes file: {exc}") from None

            @app.post("/api/tdoa/hunt")
            def hunt(on: bool = True):
                hunter.start() if on else hunter.stop()
                return hunter.status()

            @app.post("/api/tdoa/run")
            def run_once():
                if hunter.hunting:
                    raise HTTPException(409, "hunt mode is on: it makes the runs")
                threading.Thread(target=hunter.run, name="tdoa-run", daemon=True).start()
                return {"started": True}

        def status(self):
            return {"hunting": hunter.hunting, "runs": hunter.runs}

    return Tdoa()


def add_serve_args(parser) -> None:
    parser.add_argument("--tdoa-fixes", default=str(DEFAULT_FIXES), help="TDOA fixes log")
