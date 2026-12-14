"""The touch kiosk: /kiosk, a full-screen page for a small touch screen.

The page (static/kiosk.html) is a touch-first view of the dashboard with an
idle screensaver that cycles live data. It uses the same API as the
dashboard; this module adds /api/kiosk, the few facts a wall screen shows
that the dashboard does not: host name, board, temperature, load, memory,
disk, addresses and the antenna position for the map.

On a Raspberry Pi image the screen side (cage + a browser on the local
display) is scripts/07-kiosk.sh and image/kiosk/; see docs/kiosk.md.
"""

from __future__ import annotations

import os
import shutil
import socket
import time
from pathlib import Path
from typing import Any

from . import __version__
from . import board as boards
from .commands import location_of

PROC = Path("/proc")
THERMAL = Path("/sys/class/thermal")


def cpu_temp(thermal: Path = THERMAL) -> float | None:
    """CPU temperature in °C: the first thermal zone that reads (the SoC on a Pi)."""
    zones = sorted(thermal.glob("thermal_zone*/temp")) if thermal.is_dir() else []
    for z in zones:
        try:
            milli = int(z.read_text().strip())
        except (OSError, ValueError):
            continue
        if -40_000 < milli < 150_000:
            return round(milli / 1000, 1)
    return None


def meminfo(proc: Path = PROC) -> dict[str, int] | None:
    """Total and available memory in bytes, from /proc/meminfo."""
    try:
        text = (proc / "meminfo").read_text()
    except OSError:
        return None
    vals: dict[str, int] = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            vals[key] = int(parts[0]) * 1024
    if "MemTotal" not in vals:
        return None
    return {
        "total": vals["MemTotal"],
        "available": vals.get("MemAvailable", vals.get("MemFree", 0)),
    }


def uptime(proc: Path = PROC) -> float | None:
    try:
        return float((proc / "uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def addresses() -> list[str]:
    """This host's IPv4 addresses other than loopback (best effort, no extra packages)."""
    found: list[str] = []
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        infos = []
    for info in infos:
        addr = str(info[4][0])
        if not addr.startswith("127.") and addr not in found:
            found.append(addr)
    if not found:
        # The address the default route would use; connect() on UDP sends nothing.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.connect(("192.0.2.1", 9))
                addr = s.getsockname()[0]
                if not addr.startswith("127."):
                    found.append(addr)
            except OSError:
                pass
    return found


def system(data_dir: Path | None = None) -> dict[str, Any]:
    try:
        load = list(os.getloadavg())
    except OSError:
        load = None
    disk = None
    for d in (data_dir, Path("/")):
        if d is not None and d.exists():
            u = shutil.disk_usage(d)
            disk = {"path": str(d), "total": u.total, "free": u.free}
            break
    return {
        "temp_c": cpu_temp(),
        "load": load,
        "cpus": os.cpu_count(),
        "memory": meminfo(),
        "uptime_s": uptime(),
        "disk": disk,
        "addresses": addresses(),
        "throttled": boards.throttled(),
    }


def info(config: Any, data_dir: Path | None = None) -> dict[str, Any]:
    sections = getattr(config, "sections", {}) or {}
    loc = location_of(sections)
    try:
        board = boards.detect()
        board_info = {"key": board.key, "model": board.model}
    except ValueError:
        board_info = None
    return {
        "host": socket.gethostname(),
        "version": __version__,
        "time": time.time(),
        "board": board_info,
        "location": {"lat": loc[0], "lon": loc[1]} if loc else None,
        "system": system(data_dir),
    }


def make_extension(args, config, manager):
    from .extensions import Extension

    data_dir = getattr(args, "data_dir", None)

    class Kiosk(Extension):
        name = "kiosk"

        def routes(self, app) -> None:
            @app.get("/api/kiosk")
            def kiosk_info():
                return info(manager.config, Path(data_dir) if data_dir else None)

    return Kiosk()
