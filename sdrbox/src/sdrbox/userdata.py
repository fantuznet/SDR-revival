"""Small JSON files the dashboard writes: sensor names, callsign notes.

Kept in /var/lib/sdrbox (so `sdrbox backup` takes them along). When that
folder is not writable (a user run, the tests, the demo) the file lives in
~/.local/share/sdrbox instead, like the message database.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from . import fileio
from .paths import native

STATE = native("/var/lib/sdrbox")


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


class JsonFile:
    """A dict on disk, written atomically, re-read when another process changed it."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._mtime: float | None = None
        self._data: dict[str, Any] = {}

    def load(self) -> dict[str, Any]:
        with self._lock:
            try:
                mtime = self.path.stat().st_mtime
            except OSError:
                return dict(self._data)
            if mtime != self._mtime:
                try:
                    data = fileio.read_json(self.path)
                except OSError:  # it is there, so ask again the next time
                    return dict(self._data)
                except ValueError:
                    data = {}
                self._data = data if isinstance(data, dict) else {}
                self._mtime = mtime
            return dict(self._data)

    def update(self, key: str, value: dict | None) -> dict[str, Any]:
        """Set (or with None / an empty dict, remove) one entry and save."""
        with self._lock:
            data = fileio.json_to_change(self.path)
            data = data if isinstance(data, dict) else {}
            if value:
                data[key] = value
            else:
                data.pop(key, None)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix="." + self.path.name)
            try:
                with os.fdopen(fd, "w") as f:
                    json.dump(data, f, indent=1, sort_keys=True)
                fileio.replace(tmp, self.path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
            self._data = data
            self._mtime = self.path.stat().st_mtime
        return data
