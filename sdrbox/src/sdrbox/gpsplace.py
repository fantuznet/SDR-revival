"""The last GPS fix, kept where sdrdsp's transmit check finds it.

The transmit limits follow the saved position. When the GPS puts the box in
another country, sdrdsp refuses to transmit, whoever asks: the Transmit page, a
beacon, `sdrdsp tx-test` or a gadget (the rules are in sdrdsp/gpsfix.py). It
reads two small files next to the dashboard's position (location.py):

    gps-fix.json         the last real fix, written by the GPS panel (gps.py)
    gps-dismissed.json   a person's word that this fix is wrong: who, when, the
                         fix it was about and the saved position it was for

Two files, so that neither writer can lose what the other one wrote. Simulated
fixes are never written.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from . import fileio, location
from .coverage import distance_km

MAX_BYTES = 4096
SAME_KM = 2.0  # sdrdsp.gpsfix has the same: a fix farther away is another place
KEEP = ("lat", "lon", "alt", "time", "spread_m", "sats", "device", "boot", "up")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
TRIES = 10  # Windows cannot replace a file while somebody reads it


def fix_file() -> Path:
    return location.path().with_name("gps-fix.json")


def dismissed_file() -> Path:
    return location.path().with_name("gps-dismissed.json")


def stamp() -> tuple:
    """Changes with every fix and every dismissal, without reading them."""
    out: list[Any] = []
    for path in (fix_file(), dismissed_file()):
        try:
            st = path.stat()
            out.append((st.st_mtime_ns, st.st_size, st.st_ino))
        except OSError as exc:
            out.append(type(exc).__name__)
    return tuple(out)


def _write(path: Path, data: dict) -> None:
    """The whole file replaced, so that a reader never sees half."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, allow_nan=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    for left in range(TRIES, 0, -1):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if left == 1:
                raise
            time.sleep(0.05)


def _read(path: Path) -> dict | None:
    try:
        return fileio.read_json_object(path, MAX_BYTES)[0]
    except (OSError, ValueError, fileio.FileBoundaryError):
        return None


def fix() -> dict | None:
    """The fix as it was written; None when there is none to be read."""
    return _read(fix_file())


def uptime() -> dict:
    """This run of the computer and the seconds since its start, which no correction of
    the clock changes. Empty where it cannot be told. sdrdsp.gpsfix has the same."""
    try:
        boot = BOOT_ID.read_text(encoding="ascii").strip()[:64]
        return {"boot": boot, "up": round(time.clock_gettime(time.CLOCK_BOOTTIME), 1)}
    except (OSError, UnicodeError, AttributeError):
        return {}


def record(position: dict, run: dict | None = None) -> None:
    """Keep a real fix. OSError or ValueError when it cannot be kept. run: uptime()
    when it was taken, which tells its age after a correction of the clock."""
    new = {k: position[k] for k in KEEP if position.get(k) is not None} | (run or {})
    try:
        old = (_read(dismissed_file()) or {})["fix"]
        far = distance_km(old["lat"], old["lon"], new["lat"], new["lon"]) > SAME_KM
    except (KeyError, TypeError, ValueError):
        far = True
    if far:  # the GPS has moved: a later fix back at that place counts again, too
        dismissed_file().unlink(missing_ok=True)
    _write(fix_file(), new)


def dismiss(about: dict, saved: tuple[float, float] | None, who: str) -> dict:
    """Write down that a person says this fix is wrong and the saved position right."""
    entry = {
        "who": str(who)[:80],
        "time": time.time(),
        "fix": {k: about[k] for k in KEEP if k in about},
        "saved": list(saved) if saved else None,
    }
    _write(dismissed_file(), entry)
    return entry
