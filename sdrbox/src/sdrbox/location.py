"""The station's position set from the dashboard, and the suite restart.

The antennas' position normally sits in the stations file (`location:` in
/etc/sdrbox/stations.yaml), which sdrbox may only change when it runs with
--allow-edit. So that the position can be changed from the dashboard without
that option, it is saved in a small file of sdrbox's own,
/var/lib/sdrbox/location.yaml, which wins over the stations file's
`location:` everywhere the stations file is read (sdrbox and sdrdsp alike).
"Use the stations file" in the dashboard deletes it again.

Running jobs and the services around sdrbox (OpenWebRX+, the ADS-B map) keep
the old position until they restart, so the dashboard offers a restart of the
whole suite: sdrbox writes /var/lib/sdrbox/suite-restart and the root unit
sdrbox-suite-restart.path (installed by the sdrbox package) runs
/usr/lib/sdr-box/scripts/suite-restart.sh.

    POST /api/suite/restart     restart the suite (needs the root unit)
    GET  /api/suite             whether that works here
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path
from typing import Any

import yaml

from . import fileio
from .paths import native

DEFAULT_FILE = "/var/lib/sdrbox/location.yaml"
REQUEST_FILE = native("/var/lib/sdrbox/suite-restart")
REQUEST_UNIT = Path("/usr/lib/systemd/system/sdrbox-suite-restart.path")
RESTART_MIN_S = 30.0


class LocationError(ValueError):
    pass


def path() -> Path:
    """Where the dashboard's position lives ($SDRBOX_LOCATION_FILE for tests)."""
    return Path(os.environ.get("SDRBOX_LOCATION_FILE") or native(DEFAULT_FILE))


def read(where: Path | None = None) -> dict | None:
    """{"lat", "lon", ["alt"], "set"} from the file, or None when absent or broken."""
    p = where or path()
    try:
        raw = yaml.safe_load(p.read_text())
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(raw, dict):
        return None
    try:
        lat, lon = float(raw["lat"]), float(raw["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 360):
        return None
    out: dict[str, Any] = {"lat": lat, "lon": lon - 360 if lon > 180 else lon}
    if raw.get("alt") is not None:
        with contextlib.suppress(TypeError, ValueError):
            out["alt"] = float(raw["alt"])
    if raw.get("set"):
        out["set"] = str(raw["set"])
    return out


_NAMES = ("location", "position", "lat", "latitude", "lon", "lng", "longitude")
_seen: dict[Path, tuple[tuple, Any]] = {}  # file -> (its state, what it holds)


def _strict(raw: Any, where: Any) -> tuple[float, float] | None:
    from .commands import location_of

    if raw is None or raw == {} or (isinstance(raw, dict) and not set(raw) - {"alt", "set"}):
        return None
    if isinstance(raw, dict) and {"lat", "lon"} <= set(raw):
        if raw["lat"] is None and raw["lon"] is None:
            return None
        if found := location_of({"location": raw}):
            return found
    raise LocationError(f"the position in {where} is not `lat` and `lon` in degrees")


def _holds(p: Path) -> Any:
    """What a YAML file holds now; parsed again only when it changed."""
    try:
        st = p.stat()
        state = (st.st_mtime_ns, st.st_size, st.st_ino)
        kept = _seen.get(p)
        if kept and kept[0] == state:
            return kept[1]
        text = p.read_text(encoding="utf-8")
        if p == path() and not text.strip():  # cut off by a power failure
            raise ValueError("it is empty, save the position again")
        doc = yaml.safe_load(text)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError, yaml.YAMLError) as exc:  # also a 45 December
        why = (str(exc).splitlines() or [type(exc).__name__])[0][:120]
        raise LocationError(f"cannot read the position in {p}: {why}") from None
    _seen[p] = (state, doc)
    return doc


def standing(config: Any) -> tuple[float, float] | None:
    """Where the station stands, for the rules that go with the country.

    Read from the files as they are now, not as they were when sdrbox started.
    None when no position is set. A position that is there and cannot be read
    is no "not set": LocationError. sdrdsp.site.saved() reads the same way.
    """
    p = path()
    if found := _strict(_holds(p), p):
        return found
    source = getattr(config, "source", None)
    if source is None:
        sections, name = getattr(config, "sections", None) or {}, "the stations file"
    else:
        sections, name = _holds(Path(source)) or {}, source
    if not isinstance(sections, dict):
        raise LocationError(f"cannot read the position in {name}: no mapping")
    if odd := [k for k in sections if k != "location" and str(k).lower() in _NAMES]:
        raise LocationError(f"{name}: {odd[0]!r} must be written `location: {{lat: .., lon: ..}}`")
    return _strict(sections.get("location"), name)


def writable(where: Path | None = None) -> str | None:
    """None when the position can be saved, else why not."""
    p = where or path()
    folder = p.parent
    if p.exists():
        return None if os.access(p, os.W_OK) else f"{p} is read-only for this user"
    if not folder.is_dir():
        return f"folder {folder} is missing"
    if not os.access(folder, os.W_OK):
        return f"folder {folder} is read-only for this user"
    return None


def check(lat, lon, alt=None) -> tuple[float, float, float | None]:
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        raise LocationError("location: lat and lon must be numbers") from None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise LocationError("location: lat must be -90..90 and lon -180..180")
    if alt is not None and alt != "":
        try:
            alt = round(float(alt), 1)
        except (TypeError, ValueError):
            raise LocationError("location: alt must be a number (metres)") from None
    else:
        alt = None
    return round(lat, 6), round(lon, 6), alt


def write(lat, lon, alt=None, where: Path | None = None) -> dict:
    """Save the position (whole file replaced, so a reader never sees half)."""
    lat, lon, alt = check(lat, lon, alt)
    p = where or path()
    if reason := writable(p):
        raise LocationError(reason)
    entry: dict[str, Any] = {"lat": lat, "lon": lon}
    old = read(p) or {}
    if alt is not None:
        entry["alt"] = alt
    elif "alt" in old:
        entry["alt"] = old["alt"]
    entry["set"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    text = (
        "# Station position set from the sdrbox dashboard. It wins over `location:`\n"
        "# in the stations file; delete this file to use that one again.\n"
        + yaml.safe_dump(entry, sort_keys=False)
    )
    tmp = p.with_name(p.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())  # or a power failure may leave an empty file
    fileio.replace(tmp, p)
    return entry


def clear(where: Path | None = None) -> bool:
    p = where or path()
    try:
        p.unlink()
        return True
    except FileNotFoundError:
        return False


def merged(sections: dict, where: Path | None = None) -> dict:
    """The stations file's sections with the dashboard's position in `location:`."""
    over = read(where)
    if not over:
        return sections
    base = sections.get("location") if isinstance(sections.get("location"), dict) else {}
    loc = {**base, "lat": over["lat"], "lon": over["lon"]}
    if "alt" in over:
        loc["alt"] = over["alt"]
    return {**sections, "location": loc}


def source(sections_file: dict, where: Path | None = None) -> str | None:
    """Where the position in use comes from: "dashboard", "stations file" or None."""
    if read(where):
        return "dashboard"
    from .commands import location_of

    return "stations file" if location_of(sections_file) else None


def listeners(manager) -> list:
    """Functions called with the new (lat, lon) when the position changes."""
    found = getattr(manager, "location_listeners", None)
    if found is None:
        found = []
        with contextlib.suppress(AttributeError):
            manager.location_listeners = found
    return found


# ------------------------------------------------------------------ restart


def restart_ready() -> str | None:
    """None when the dashboard can restart the suite, else why not."""
    if not REQUEST_UNIT.exists():
        return (
            "the restart unit is not installed (sdrbox package); restart by hand: "
            "sudo systemctl restart sdrbox"
        )
    folder = REQUEST_FILE.parent
    if not folder.is_dir() or not os.access(folder, os.W_OK):
        return f"{folder} is not writable for this user"
    return None


def request_restart(reason: str) -> dict:
    if why := restart_ready():
        raise LocationError(why)
    body = {"time": time.time(), "reason": reason[:200]}
    REQUEST_FILE.write_text(json.dumps(body) + "\n")
    return body


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--lock-location",
        action="store_true",
        help="the dashboard may not change the station position (only the stations file)",
    )


def make_extension(args, config, manager):
    from .extensions import Extension

    class Suite(Extension):
        name = "suite"

        def __init__(self):
            self.last = 0.0
            self.last_request: dict | None = None

        def routes(self, app):
            from fastapi import HTTPException, Request

            @app.get("/api/suite")
            def suite():
                return {
                    "restart": restart_ready() is None,
                    "reason": restart_ready(),
                    "last": self.last_request,
                }

            async def restart(request: Request):
                try:
                    body = await request.json()
                except ValueError:
                    body = {}
                if not isinstance(body or {}, dict):
                    raise HTTPException(400, "body must be a JSON object")
                now = time.time()
                if now - self.last < RESTART_MIN_S:
                    raise HTTPException(429, "a restart was asked a moment ago")
                try:
                    self.last_request = request_restart(
                        str((body or {}).get("reason") or "dashboard")
                    )
                except LocationError as exc:
                    raise HTTPException(409, str(exc)) from None
                self.last = now
                return {
                    "queued": True,
                    "message": "The SDR box suite restarts now; the dashboard is back in about 20 s.",
                }

            restart.__annotations__["request"] = Request
            app.post("/api/suite/restart")(restart)

    return Suite()
