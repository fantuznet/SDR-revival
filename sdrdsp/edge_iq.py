"""One leased IQ slice for a fixed Linux reader, suitable for a forced SSH command.

The reader sends no control messages. Both ends check the kernel's peer UID.
The supervisor owns the station and its process group, including the IQ worker.
"""

from __future__ import annotations

import contextlib
import os
import re
import select
import signal
import socket
import struct
import subprocess
import sys
import time

from .devices import check_tuning, parse_spec
from .units import parse_hz

CHANNELS = (48_000, 96_000, 192_000, 240_000, 288_000, 576_000)
MAX_SECONDS = 300
MAX_BYTES = 256 * 1024 * 1024
CHUNK = 64 * 1024
CONNECT_SECONDS = 30
MAX_CONNECTIONS = 8
FIRST_SECONDS = 15
STALL_SECONDS = 3
REAP_SECONDS = 2
HEADER = struct.Struct("!4sQII")  # magic, Hz, samples/second, seconds
MAGIC = b"IQ01"


def _address(owner: int, name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}", name):
        raise ValueError("edge-iq needs a short station name (1-48 letters, digits, . _ -)")
    # Linux abstract sockets disappear on close, even on process death. There
    # is no path to follow, unlink or trust. Names alone do not confer access.
    return f"\0sdrbox-iq-v1.{owner}.{name}"


def _peer(conn: socket.socket) -> int:
    cred = struct.Struct("iII")
    return cred.unpack(conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, cred.size))[1]


def _budget(freq: float, channel: float, seconds: int) -> int:
    if not 1e6 <= freq <= 6e9 or freq != int(freq):
        raise ValueError("edge-iq needs an integer frequency from 1 MHz through 6 GHz")
    if channel not in CHANNELS or not 1 <= seconds <= MAX_SECONDS:
        raise ValueError("unsupported edge-iq channel or duration")
    size = int(channel) * seconds * 4
    if size > MAX_BYTES:
        raise ValueError("edge-iq exceeds 256 MiB, shorten the capture")
    return size


def _remaining(deadline: float, limit: float) -> float:
    left = min(limit, deadline - time.monotonic())
    if left <= 0:
        raise TimeoutError("edge-iq deadline expired")
    return left


def _worker_args(args, fd: int) -> list[str]:
    if not re.fullmatch(r"[a-z]+:serial=[a-zA-Z0-9_.-]{1,96}", args.device):
        raise ValueError("edge-iq needs a single local driver:serial=ID")
    spec = parse_spec(args.device)
    if spec.kind == "file" or not -200 <= args.ppm <= 200:
        raise ValueError("edge-iq needs a local receiver and a correction within 200 ppm")
    rate = {"hackrf": 2e6, "bladerf": 2e6}.get(spec.kind, spec.device.default_rate)
    check_tuning(spec.kind, args.freq, rate)
    argv = [
        sys.executable,
        "-m",
        "sdrdsp",
        "iq",
        str(spec),
        str(int(args.freq)),
        "--rate",
        "native" if spec.kind == "airspy" else str(int(rate)),
        "--channel",
        str(int(args.channel)),
        "--seconds",
        str(args.seconds),
        "--ppm",
        str(args.ppm),
        "--out",
        f"fd:{fd}",
    ]
    if spec.kind in ("airspy", "hackrf"):
        key = "biastee" if spec.kind == "airspy" else "bias_tx"
        argv += ["--setting", f"{key}=false"]
    return argv


def _samples(args, conn, size, deadline):
    if args.simulate:
        # A quarter-rate complex tone, paced in 20 ms bursts, with no radio.
        block = struct.pack("<8h", 8192, 0, 0, 8192, -8192, 0, 0, -8192) * (
            int(args.channel) // 200
        )
        for _ in range(args.seconds * 50):
            yield block
            time.sleep(0.02)
        return

    # A separate fd keeps driver banners out of IQ. Keep the worker in the
    # station's process group so that controller cancellation covers both.
    r, w = os.pipe()
    with os.fdopen(r, "rb", buffering=0) as source:
        with os.fdopen(w, "wb", buffering=0):
            proc = subprocess.Popen(_worker_args(args, w), pass_fds=(w,), stdin=subprocess.DEVNULL)
        try:
            timeout = FIRST_SECONDS
            while True:
                ready, _, _ = select.select([conn, source], [], [], _remaining(deadline, timeout))
                if conn in ready:
                    raise ValueError("edge-iq reader disconnected or sent unexpected data")
                if not ready:
                    raise TimeoutError("edge-iq producer stalled")
                chunk = source.read(min(CHUNK, size + 1))
                if not chunk:
                    break
                size -= len(chunk)
                if size < 0:
                    raise ValueError("edge-iq producer exceeded its sample count")
                yield chunk
                timeout = STALL_SECONDS
            if proc.wait(timeout=_remaining(deadline, REAP_SECONDS)) or size:
                raise ValueError("edge-iq producer failed or ended early")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=REAP_SECONDS)


def _accept(listener, reader_uid):
    deadline = time.monotonic() + CONNECT_SECONDS
    for _ in range(MAX_CONNECTIONS):
        listener.settimeout(_remaining(deadline, CONNECT_SECONDS))
        conn, _ = listener.accept()
        try:
            if _peer(conn) == reader_uid:
                return conn
        except OSError:
            pass  # refuse this connection if its credentials cannot be checked
        conn.close()
    raise ValueError("edge-iq reader UID does not match the station")


def serve(args):
    size = _budget(args.freq, args.channel, args.seconds)
    if not args.simulate:
        _worker_args(args, 3)  # validate before advertising the station
    uid = os.geteuid()
    address = _address(uid, args.station)
    with socket.socket(socket.AF_UNIX) as slot, socket.socket(socket.AF_UNIX) as listener:
        # One active or waiting capture in total per service UID. No queue.
        slot.bind(f"\0sdrbox-iq-slot-v1.{uid}")
        listener.bind(address)
        listener.listen(1)
        print(f"Waiting up to {CONNECT_SECONDS}s for one edge-iq reader", flush=True)
        with _accept(listener, args.reader_uid) as conn:
            listener.close()
            deadline = time.monotonic() + FIRST_SECONDS + args.seconds + STALL_SECONDS
            conn.settimeout(STALL_SECONDS)
            conn.sendall(HEADER.pack(MAGIC, int(args.freq), int(args.channel), args.seconds))
            with contextlib.closing(_samples(args, conn, size, deadline)) as samples:
                for chunk in samples:
                    conn.settimeout(_remaining(deadline, STALL_SECONDS))
                    conn.sendall(chunk)
            conn.sendall(b"!")  # only after successful, exact-length capture


def _copy(conn, fd):
    deadline = time.monotonic() + STALL_SECONDS
    header = bytearray()
    while len(header) < HEADER.size:
        conn.settimeout(_remaining(deadline, STALL_SECONDS))
        chunk = conn.recv(HEADER.size - len(header))
        if not chunk:
            raise ValueError("edge-iq station refused the reader or closed early")
        header.extend(chunk)
    magic, freq, channel, seconds = HEADER.unpack(header)
    if magic != MAGIC:
        raise ValueError("unknown edge-iq protocol")
    left = _budget(freq, channel, seconds)
    print(f"{freq} Hz, {channel} S/s, ci16_le, {seconds} s", file=sys.stderr)
    deadline = time.monotonic() + FIRST_SECONDS + seconds + STALL_SECONDS
    blocking = os.get_blocking(fd)
    os.set_blocking(fd, False)
    try:
        timeout = FIRST_SECONDS
        while left:
            conn.settimeout(_remaining(deadline, timeout))
            chunk = memoryview(conn.recv(min(left, CHUNK)))
            if not chunk:
                raise ValueError("incomplete edge-iq stream")
            left -= len(chunk)
            timeout = STALL_SECONDS
            while chunk:
                _, ready, _ = select.select([], [fd], [], _remaining(deadline, STALL_SECONDS))
                if not ready:
                    raise TimeoutError("edge-iq output stalled")
                chunk = chunk[os.write(fd, chunk) :]
        conn.settimeout(_remaining(deadline, STALL_SECONDS))
        if conn.recv(1) != b"!":
            raise ValueError("edge-iq station did not confirm the capture")
    finally:
        os.set_blocking(fd, blocking)


def read(args):
    if os.isatty(1):
        raise ValueError("pipe edge-iq to a decoder or redirect to a private file")
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(STALL_SECONDS)
        conn.connect(_address(args.owner_uid, args.station))
        if _peer(conn) != args.owner_uid:
            raise ValueError("unexpected edge-iq station owner")
        _copy(conn, 1)


def _run(args):
    if not sys.platform.startswith("linux") or sys.byteorder != "little":
        raise ValueError("edge-iq requires little-endian Linux")
    uid = args.reader_uid if args.action == "serve" else args.owner_uid
    if not 0 <= uid < 2**32 - 1 or uid == 65534:
        raise ValueError("edge-iq needs a valid local UID")
    try:
        if args.action == "read":
            return read(args)
        previous = signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        try:
            serve(args)
        finally:
            signal.signal(signal.SIGTERM, previous)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"edge-iq: {exc}") from None


def add_parser(sub):
    edge = sub.add_parser("edge-iq", help="one receive-only IQ slice over a local Linux socket")
    actions = edge.add_subparsers(dest="action", required=True)
    station = actions.add_parser("serve", help="offer a fixed slice to one local reader UID")
    station.add_argument("station")
    source = station.add_mutually_exclusive_group(required=True)
    source.add_argument("--device", help="local driver:serial=ID, normally set by sdrbox")
    source.add_argument("--simulate", action="store_true", help="use a synthetic tone")
    station.add_argument("--reader-uid", type=int, required=True)
    station.add_argument("--freq", type=parse_hz, required=True)
    station.add_argument(
        "--channel", type=parse_hz, required=True, help="48/96/192/240/288/576 kS/s"
    )
    station.add_argument("--seconds", type=int, required=True, help="1-300 s, up to 256 MiB")
    station.add_argument("--ppm", type=float, default=0)
    client = actions.add_parser("read", help="copy this station's ci16_le IQ to stdout")
    client.add_argument("station")
    client.add_argument("--owner-uid", type=int, required=True)
    edge.set_defaults(fn=_run)
