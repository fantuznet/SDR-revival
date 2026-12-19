"""One fixed operation per local systemd connection. No archive bytes or restore RPC."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import socket
import stat
import struct
import time
from pathlib import Path

ROOT_UID = 0
SOCKET = Path("/run/sdrbox-archive.sock")
ARCHIVES = Path("/var/backups/sdrbox")
CONFIG = Path("/etc/sdrbox/stations.yaml")
LATEST = "sdrbox-backup-dashboard-latest.tar.gz"
MAX_REPLY = 96 * 1024
MAX_REQUEST = 256
MAX_FILE = 1024**3
WRITE_INTERVAL = 300
UNAVAILABLE = "Private backup service unavailable. Check sdrbox-archive.socket on the host."


class Refused(ValueError):
    """Only fixed, non-sensitive diagnostics can cross the privilege boundary."""


def _peer(sock: socket.socket) -> int:
    size = struct.calcsize("3i")
    return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, size))[1]


def _read(sock: socket.socket, limit: int, seconds: float) -> bytes:
    end = time.monotonic() + seconds
    data = bytearray()
    while len(data) <= limit:
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        sock.settimeout(remaining)
        part = sock.recv(min(8192, limit + 1 - len(data)))
        if not part:
            return bytes(data)
        data.extend(part)
    raise Refused("Backup message exceeds its size limit.")


def request(operation: str, name: str = "") -> dict:
    """No fallback to an unprivileged, potentially incomplete backup on failure."""
    payload = f"{operation} {name}".encode("ascii")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            sock.connect(str(SOCKET))
            if _peer(sock) != ROOT_UID:
                raise Refused(UNAVAILABLE)
            sock.sendall(payload)
            sock.shutdown(socket.SHUT_WR)
            seconds = {"list": 5, "plan": 55}.get(operation, 605)
            result = json.loads(_read(sock, MAX_REPLY, seconds))
    except (OSError, json.JSONDecodeError) as exc:
        raise Refused(UNAVAILABLE) from exc
    if "error" in result:
        raise Refused(result["error"])
    return result


def _private(path: Path) -> bool:
    info = path.lstat()
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == ROOT_UID
        and info.st_nlink == 1
        and not info.st_mode & 0o077
    )


def _make() -> dict:
    from . import backup

    latest = ARCHIVES / LATEST
    if latest.exists() or latest.is_symlink():
        if not _private(latest):
            raise Refused("Check the owner and permissions of the dashboard backup.")
        if time.time() - latest.stat().st_mtime < WRITE_INTERVAL:
            raise Refused("Wait five minutes between dashboard backups.")
    # A worker killed during compression can leave a private staging file.
    # The lock excludes concurrent writers of this reserved name.
    with os.scandir(ARCHIVES) as entries:
        for index, entry in enumerate(entries):
            if index >= 4096:
                raise Refused("Too many files in the backup folder.")
            if re.fullmatch(
                rf"\.{re.escape(LATEST)}\.sdrbox-restore-[a-f0-9]{{24}}", entry.name
            ) and _private(Path(entry.path)):
                os.unlink(entry.path)
    # Space for one new archive, the SQLite snapshot and a reserve.
    if shutil.disk_usage(ARCHIVES).free < 3 * MAX_FILE:
        raise Refused("Dashboard backups require 3 GiB free. Check storage on the host.")
    result = backup.create(backup.default_items(CONFIG), latest)
    return {
        "name": LATEST,
        "included": len(result["items"]),
        "omitted": len(result["missing"]) + len(result["skipped"]),
    }


def dispatch(raw: bytes) -> dict:
    import fcntl

    from . import backup
    from .system import ARCHIVE_RE, list_archives

    op, sep, name = raw.decode("ascii").partition(" ")
    if not sep or not (
        (op in ("list", "backup") and not name)
        or (op in ("verify", "plan") and ARCHIVE_RE.fullmatch(name))
    ):
        raise Refused("Invalid backup request.")
    if op == "backup":
        ARCHIVES.mkdir(mode=0o700, exist_ok=True)
    try:
        info = ARCHIVES.lstat()
    except FileNotFoundError:
        if op == "list":
            return {"archives": []}
        raise Refused("No backups yet.") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != ROOT_UID or info.st_mode & 0o022:
        raise Refused("Check the ownership and permissions of the backup folder.")
    if op == "list":
        listing = list_archives(ARCHIVES)
        if "problem" in listing:
            raise Refused("Cannot list private archives.")
        return {key: listing[key] for key in ("archives", "more", "truncated") if key in listing}
    # Also held by the weekly backup timer. No delayed queue of old requests.
    with (ARCHIVES.parent / ".sdrbox.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("A backup or check is already running.") from None
        if op == "backup":
            return _make()
        path = ARCHIVES / name
        if not _private(path):
            raise Refused("Select a private, root-owned backup.")
        if op == "verify":
            return {"name": name, "whole": not backup.verify(path)}
        return {"name": name, "count": len(backup.plan_restore(path))}


def serve(sock: socket.socket, uid: int, *, isolated: bool = False) -> None:
    if _peer(sock) != uid:
        return
    try:
        raw = _read(sock, MAX_REQUEST, 2)
        if isolated and raw.startswith((b"list ", b"plan ")):
            # The worker is a dedicated process. Bound work even after the client leaves.
            import signal

            signal.alarm(4 if raw.startswith(b"list ") else 50)
        result = dispatch(raw)
    except Refused as exc:
        result = {"error": str(exc)}
    except Exception:
        # Exceptions from tar, config and SQLite can contain private paths or data.
        result = {"error": "Backup operation failed. Check the archive and storage on the host."}
    reply = json.dumps(result, allow_nan=False).encode()
    if len(reply) > MAX_REPLY:
        raise Refused("Backup result exceeds its size limit.")
    sock.settimeout(2)
    with contextlib.suppress(OSError):
        sock.sendall(reply)


if __name__ == "__main__":
    import pwd

    # An Accept=yes socket supplies one connected descriptor on standard input.
    with socket.socket(fileno=0) as connection:
        serve(connection, pwd.getpwnam("sdr").pw_uid, isolated=True)
