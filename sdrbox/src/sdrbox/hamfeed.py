"""Box-wide, opt-in acquisition of the public receive directories.

Only the bounded DSP worker uses the network. It takes no coordinates: each
directory comes whole. A successful update swaps one complete snapshot for
the previous one. The small, separate opt-in marker survives a restart,
never a Forget action.
"""

from __future__ import annotations

import contextlib
import json
import math
import stat
import tempfile
import threading
import time
from pathlib import Path

from . import faults, fileio, online
from .fileio import FileBoundaryError, read_regular_bytes_rooted
from .hamlocal import rfmap_folder
from .invent import PanelError, Slot, sdrdsp_json

INTERVAL = 24 * 3600
COOLDOWN = 3600
TIMEOUT = 45
MAX_BYTES = 8 << 20
MAX_ROWS = 50_000
OPT_IN = b"daily\n"
# <id>.json is the snapshot, <id>.auto the marker, rfmap-<id> the DSP worker's
# command. HearHam covers the world; ÖVSV is Austria's own list (CC BY 4.0).
FEEDS = {"hearham": "HearHam", "oevsv": "ÖVSV"}


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        tmp = Path(staging) / path.name
        tmp.write_bytes(data)
        fileio.replace(tmp, path)


class Directory:
    def __init__(self, args, manager, source="hearham"):
        self.source, self.name = source, FEEDS[source]
        self.manager = manager
        self.generation = 0
        self.folder = None
        with contextlib.suppress(ImportError):
            self.folder = rfmap_folder(args)
        self._never = bool(
            getattr(args, "spacewx_offline", False)
            or getattr(args, "spacewx_from_dir", None)
            or getattr(args, "simulate", None) is not None
            or getattr(getattr(manager, "settings", None), "demo", False)
        )
        self._lock = threading.Lock()
        self._slot = Slot()
        self._retry = 0.0
        self._error = ""
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None

    @property
    def offline(self):
        return self._never or online.off()

    def _enabled(self):
        if not self.folder:
            return False
        try:
            flag = read_regular_bytes_rooted(
                self.folder, self.folder / f"{self.source}.auto", len(OPT_IN)
            )
            return flag.data == OPT_IN
        except (FileBoundaryError, OSError):
            return False

    def _mtime(self, name):
        try:
            info = (self.folder / name).lstat()
            if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_BYTES:
                return info.st_mtime
        except OSError:
            pass
        return None

    def status(self):
        reason = ""
        location = getattr(getattr(self.manager, "settings", None), "location", None)
        if not self.folder:
            reason = "Install sdrdsp or set --rfmap-dir to use the repeater directory."
        elif self.offline:
            reason = f"{self.name} downloads are off (System page, What goes online) or in offline, demo and saved-response modes."
        elif not location:
            reason = "Save the box position to find nearby repeaters."
        updated = self._mtime(f"{self.source}.json") if self.folder else None
        enabled = self._enabled()
        # Clamped: a coarse clock (Windows) can make the difference a hair over COOLDOWN.
        cooldown = min(COOLDOWN, max(0, math.ceil(self._retry - time.monotonic())))
        now = time.time()
        if updated and updated <= now:
            cooldown = max(cooldown, min(COOLDOWN, math.ceil(COOLDOWN - (now - updated))))
        return dict(
            enabled=enabled,
            available=not reason,
            reason=reason,
            updated=updated,
            fresh=bool(updated and 0 <= now - updated < INTERVAL),
            busy=self._lock.locked(),
            retry_after=cooldown,
            error=self._error,
        )

    def apply(self, action):
        if not self._lock.acquire(blocking=False):
            raise PanelError(f"A {self.name} update is already running.")
        try:
            self._apply(action)
        except OSError:
            self._error = "Cannot update the repeater directory. Check free space and permissions."
            raise PanelError(self._error) from None
        finally:
            self._lock.release()
            self._wake.set()
        return self.status()

    def _apply(self, action):
        current = self.status()
        if not self.folder or self._stop.is_set():
            raise PanelError(current["reason"] or "The dashboard is stopping.")
        marker = self.folder / f"{self.source}.auto"
        snapshot = self.folder / f"{self.source}.json"
        if action in ("disable", "forget"):
            marker.unlink(missing_ok=True)
            if action == "forget":
                snapshot.unlink(missing_ok=True)
                self.generation += 1
            self._error = ""
            return
        if not current["available"]:
            raise PanelError(current["reason"])
        if action == "daily" and not current["enabled"]:
            return
        if action == "refresh" or not current["fresh"]:
            if current["retry_after"]:
                raise PanelError(f"Please wait before downloading {self.name} again.")
            self._retry = time.monotonic() + COOLDOWN
            try:
                answer = sdrdsp_json([f"rfmap-{self.source}"], TIMEOUT, slot=self._slot)
                rows = answer.get("sites")
                if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
                    raise PanelError(f"Invalid {self.name} directory.")
                data = json.dumps(
                    rows, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                ).encode()
                if len(data) > MAX_BYTES or self._stop.is_set():
                    raise PanelError(f"{self.name} update stopped.")
            except (PanelError, ValueError, OSError, AttributeError, TypeError):
                self._error = f"{self.name} update failed. Check the connection and try again later. Existing listings were kept."
                raise PanelError(self._error) from None
            _write(snapshot, data)
            self.generation += 1
            self._error = ""
        if action == "enable":
            _write(marker, OPT_IN)
            self._error = ""

    def wake(self, _location=None):
        self._wake.set()

    def _loop(self):
        while not self._stop.is_set():
            self._wake.clear()
            if self._stop.is_set():
                return
            wait = 60.0  # after a turn that failed
            with faults.guard(None, self.source, "the daily look failed"):
                wait = self._turn()
            if wait != 0:
                self._wake.wait(wait)

    def _turn(self) -> float | None:
        """Look for something new when it is time. How long to wait then; None: until woken."""
        state = self.status()
        if not state["enabled"] or not state["available"]:
            return None
        age = max(0, time.time() - state["updated"]) if state["fresh"] else INTERVAL
        delay = max(INTERVAL - age, state["retry_after"])
        if delay > 0:
            return min(delay, INTERVAL)
        if state["busy"]:
            return 60.0
        with contextlib.suppress(PanelError):
            self.apply("daily")
        return 0

    def start(self):
        if self._never or not self.folder or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name=self.source, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        self._slot.cancel()
        if self._thread:
            self._thread.join(2)
