"""Small JSON files the dashboard writes: sensor names, callsign notes, watched stations.

Kept in /var/lib/sdrbox (so `sdrbox backup` takes them along). When that
folder is not writable (a user run, the tests, the demo) the file lives in
~/.local/share/sdrbox instead, like the message database.

The dashboard runs as a user of its own, and a command that changes such a file
often runs with sudo. The file then belongs to whom the folder belongs to, so the
dashboard can read it at once.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import stat
import tempfile
import threading
from pathlib import Path
from typing import Any

from . import fileio
from .paths import native

log = logging.getLogger(__name__)

STATE = native("/var/lib/sdrbox")
RIGHTS = 0o640  # as the folder: its owner writes, its group (plugdev) reads


def _writable(path: Path) -> bool:
    d = path.parent
    while not d.exists() and d != d.parent:
        d = d.parent
    return os.access(path if path.exists() else d, os.W_OK)


def default_file(name: str, explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit)
    path = STATE / name
    return path if _writable(path) else Path.home() / ".local/share/sdrbox" / name


def box_file(name: str, explicit: str | Path | None = None) -> Path:
    """The same for a command: the file of this box's dashboard, also for somebody who may
    not write it. A file of their own would look right and change nothing."""
    if not explicit and STATE.is_dir():
        return STATE / name
    return default_file(name, explicit)


def _is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _read_as_root(path: Path) -> Any:
    """Only the file itself, not what a link there points to: the folder belongs to the
    service, and what root reads here ends up in a file that the service can read."""
    if path.is_symlink():
        raise OSError(errno.ELOOP, "it is a link, and root does not follow it")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise OSError(errno.EINVAL, "it is not a file")
        try:
            return json.loads(f.read())
        except RecursionError as exc:
            raise ValueError(f"{path} is nested too deeply") from exc


def _hand_over(fd: int, path: Path) -> None:
    """Give a new file the owner of its folder, and rights with which its group can read."""
    if not hasattr(os, "fchown"):
        return
    rights = RIGHTS
    with contextlib.suppress(OSError):
        rights |= path.stat().st_mode & 0o666
    if _is_root():
        folder = path.parent.stat()
        os.fchown(fd, folder.st_uid, folder.st_gid)
    os.fchmod(fd, rights)


class JsonFile:
    """A dict on disk, written atomically, re-read when another process changed it.

    Without a path it is kept in memory only. `problem` says why the file cannot be read;
    what was read before then goes on to count, and `denied` that only the rights are missing.
    The log says it too, unless `tell` is false: for a caller who shows it."""

    def __init__(self, path: str | Path | None, tell: bool = True):
        self.path = Path(path) if path is not None else None
        self.problem = ""
        self.denied = False
        self._tell = tell
        self._lock = threading.Lock()
        self._read: tuple[int, int] | None = None  # which file: inode and time
        self._data: dict[str, Any] = {}

    def _trouble(self, why: str, denied: bool = False) -> None:
        if why and why != self.problem and self._tell:
            log.warning("%s", why)
        self.problem, self.denied = why, denied

    def load(self) -> dict[str, Any]:
        with self._lock:
            if self.path is None:
                return dict(self._data)
            try:
                found = self.path.stat()
                if (found.st_ino, found.st_mtime_ns) != self._read:
                    data = (_read_as_root if _is_root() else fileio.read_json)(self.path)
                    self._data = data if isinstance(data, dict) else {}
                    self._read = (found.st_ino, found.st_mtime_ns)
                    self._trouble("")
            except FileNotFoundError:
                self._trouble("")
            except OSError as exc:  # it is there, so ask again the next time
                why = f"cannot read {self.path}: {exc.strerror or exc}"
                self._trouble(why, isinstance(exc, PermissionError))
            except ValueError as exc:
                self._data, self._read = {}, (found.st_ino, found.st_mtime_ns)
                self._trouble(f"{self.path} is damaged: {exc}")
            return dict(self._data)

    def update(self, key: str, value: dict | None) -> dict[str, Any]:
        """Set (or with None / an empty dict, remove) one entry and save."""
        with self._lock:
            if self.path is None:
                data = dict(self._data)
            else:
                read = _read_as_root if _is_root() else fileio.read_json
                data = fileio.json_to_change(self.path, read)
            data = data if isinstance(data, dict) else {}
            if value:
                data[key] = value
            else:
                data.pop(key, None)
            if self.path is not None:
                self._write(data)
                self._trouble("")
            self._data = data
        return data

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix="." + self.path.name)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=1, sort_keys=True)
                _hand_over(f.fileno(), self.path)
            fileio.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        found = self.path.stat()
        self._read = (found.st_ino, found.st_mtime_ns)
