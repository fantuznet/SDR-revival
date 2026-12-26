"""Radio log panel: WSPR spots and APRS stations the box decoded, on the dashboard.

Reads the decoders' own logs (no database needed):

    --wspr-log   wsprd / WSJT-X ALL_WSPR.TXT   (default /var/lib/sdrbox/wspr/ALL_WSPR.TXT)
    --aprs-log   Dire Wolf text log            (default /var/lib/sdrbox/aprs/packets.log)
    --radio-home lat:lon of the antenna, for distances (optional, never committed)
    --wspr-locator  receiver locator for WSPR distances (optional)

The parsing lives in sdrdsp (sdrdsp.inventions.wspr and .aprs, docs/inventions.md);
when the sdrdsp package is not installed the panel says so.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from .fileio import FileBoundaryError, read_tail
from .paths import native

WSPR_LOG = native("/var/lib/sdrbox/wspr/ALL_WSPR.TXT")
APRS_LOG = native("/var/lib/sdrbox/aprs/packets.log")
TAIL_BYTES = 2_000_000  # logs grow forever; the panel looks at the recent end
TAIL_RECORDS = 20_000


def tail_lines(path: Path, limit: int = TAIL_BYTES) -> list[str]:
    return tail_from(path, limit)[1]


def tail_from(path: Path, limit: int = TAIL_BYTES) -> tuple[int, list[str]]:
    """The newest lines of a log, and where in the file the first of them begins."""
    try:
        start, raw = read_tail(path, max(0, min(int(limit), TAIL_BYTES)), TAIL_RECORDS)
    except (FileBoundaryError, OSError, ValueError):
        return 0, []
    return start, [line.decode("utf-8", "replace") for line in raw]


def _modules():
    try:
        from sdrdsp.inventions import aprs, wspr
    except ImportError:
        return None
    return wspr, aprs


def wspr_view(lines: list[str], locator: str, wspr) -> dict:
    spots = [s for s in (wspr.parse_all_wspr(ln, "", locator) for ln in lines) if s]
    recent = sorted(spots, key=lambda s: -s["time"])[:15]
    summary = wspr.summary(spots) if locator else {"spots": len(spots), "bands": {}}
    return {
        "spots": len(spots),
        "bands": summary["bands"],
        "recent": [
            {
                "time": s["time"],
                "band": wspr.band(s["mhz"]),
                "call": s["tx_call"],
                "locator": s["tx_loc"],
                "snr": s["snr"],
                "dbm": s["dbm"],
                "km": round(s["km"]) if "km" in s else None,
            }
            for s in recent
        ],
    }


def aprs_view(lines: list[str], home: tuple[float, float] | None, aprs) -> dict:
    res = aprs.stations(lines, home)
    keep = (
        "call",
        "packets",
        "direct",
        "digipeated",
        "lat",
        "lon",
        "km",
        "bearing",
        "symbol",
        "weather",
        "alt_m",
        "speed_kmh",
    )
    return {
        "stations": res["stations"],
        "packets": res["packets"],
        "table": [{k: s[k] for k in keep if k in s} for s in res["table"][:40]],
    }


def make_extension(args, config, manager):
    from .extensions import Extension

    wspr_log = Path(getattr(args, "wspr_log", None) or WSPR_LOG)
    aprs_log = Path(getattr(args, "aprs_log", None) or APRS_LOG)
    locator = getattr(args, "wspr_locator", "") or ""
    home = None
    if getattr(args, "radio_home", None):
        lat, lon = str(args.radio_home).split(":")
        home = (float(lat), float(lon))

    class RadioLog(Extension):
        name = "radiolog"
        script = "radiolog.js"
        page = "ham"

        def __init__(self):
            self._cache: dict[str, Any] = {}

        def _view(self, path: Path, build) -> dict | None:
            try:
                mtime = path.stat().st_mtime
            except OSError:
                return None
            hit = self._cache.get(str(path))
            if hit and hit[0] == mtime:
                return hit[1]
            view = build(tail_lines(path))
            self._cache[str(path)] = (mtime, view)
            return view

        def snapshot(self) -> dict:
            mods = _modules()
            if mods is None:
                return {
                    "available": False,
                    "why": "Install the sdrdsp package to decode WSPR and APRS logs.",
                }
            wspr, aprs = mods
            return {
                "available": True,
                "time": time.time(),
                "wspr_log": str(wspr_log),
                "aprs_log": str(aprs_log),
                "wspr": self._view(wspr_log, lambda ls: wspr_view(ls, locator, wspr)),
                "aprs": self._view(aprs_log, lambda ls: aprs_view(ls, home, aprs)),
            }

        def routes(self, app):
            @app.get("/api/radiolog")
            def radiolog():
                return self.snapshot()

        def status(self):
            snap = self.snapshot()
            if not snap.get("available"):
                return None
            w, a = snap["wspr"], snap["aprs"]
            out = {}
            if w:
                out["wspr_spots"] = w["spots"]
            if a:
                out["aprs_stations"] = a["stations"]
            return out or None

    return RadioLog()


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--wspr-log", default=str(WSPR_LOG), help="WSPR decodes (ALL_WSPR.TXT) for the dashboard"
    )
    parser.add_argument("--aprs-log", default=str(APRS_LOG), help="Dire Wolf log for the dashboard")
    parser.add_argument("--wspr-locator", default="", help="receiver locator for WSPR distances")
    parser.add_argument(
        "--radio-home", default="", help="lat:lon of the antenna for APRS distances"
    )
