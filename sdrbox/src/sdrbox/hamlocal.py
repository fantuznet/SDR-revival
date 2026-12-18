"""Offline HAM directory and independent callsign and survey matches for the station."""

from __future__ import annotations

import json
import math
import re
import sqlite3
from pathlib import Path

from .callsigns import HAM
from .fileio import FileBoundaryError, read_regular_bytes_rooted
from .positions import bearing_deg, distance_km

RADIUS_KM = 100
MAX_SITES = 64
MAX_APRS = 512
DAY = 86400
# RF Map stores JSON after merging multiple CSV files. Keep the same row caps
# as its importer, with separate byte limits on the serialized snapshots.
MAX_DIRECTORY = 10_000
MAX_POINTS = 20_000
MAX_DIRECTORY_BYTES = 8 << 20
MAX_POINT_BYTES = 16 << 20


def _rows(folder, filename, maximum, count):
    try:
        data = read_regular_bytes_rooted(folder, folder / filename, maximum).data
    except FileBoundaryError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            raise FileNotFoundError(filename) from exc
        raise
    rows = json.loads(data.decode("utf-8"))
    if not isinstance(rows, list) or len(rows) > count:
        raise ValueError("invalid RF Map snapshot")
    return (row for row in rows if isinstance(row, dict))


def _between(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _valid(lat, lon):
    return _between(lat, -90, 90) and _between(lon, -180, 180)


def _directory(folder, home):
    matches = []
    for row in _rows(folder, "repeaters.json", MAX_DIRECTORY_BYTES, MAX_DIRECTORY):
        point = row.get("lat"), row.get("lon")
        name, freq, mode = row.get("name"), row.get("freq"), row.get("mode", "")
        if (
            not _valid(*point)
            or type(freq) is not int
            or not 9000 <= freq <= 6_000_000_000
            or not isinstance(name, str)
            or not 1 <= len(name) <= 64
            or not name.strip()
            or not isinstance(mode, str)
            or len(mode) > 24
            or not (name + mode).isprintable()
        ):
            continue
        km = distance_km(home, point)
        if km <= RADIUS_KM:
            matches.append((km, name.strip(), freq, mode, point))
    matches.sort()
    return [
        dict(
            name=name,
            freq=freq,
            mode=mode,
            km=round(km, 2),
            bearing=round(bearing_deg(home, point), 1) % 360,
            heard=[],
        )
        for km, name, freq, mode, point in matches[:MAX_SITES]
    ], len(matches)


def _aprs(store, now, notes):
    # Raw Dire Wolf text doesn't establish receipt time. Use the timestamped
    # message store, excluding workbench recordings and simulator output.
    if store is None:
        return set()
    result = store.search(
        kind="aprs", since=now - DAY, until=math.nextafter(now, math.inf), limit=MAX_APRS
    )
    if result["total"] > MAX_APRS:
        notes.append(f"APRS matches use the latest {MAX_APRS} packets.")
    calls = set()
    for item in result["items"]:
        call, data = item.get("ident"), item.get("data")
        if (
            not isinstance(call, str)
            or len(call) > 24
            or item.get("run") is not None
            or not isinstance(data, dict)
            or data.get("simulated")
            or data.get("demo")
        ):
            continue
        # Only APRS SSIDs 0..15 are removed. Never collapse /P, /M or prefixes.
        calls.add(re.sub(r"-(?:[0-9]|1[0-5])$", "", call.strip().upper()))
    return calls


def _survey(folder, home, now, frequencies):
    latest = {}
    for row in _rows(folder, "measurements.json", MAX_POINT_BYTES, MAX_POINTS):
        freq, stamp, floor = row.get("freq"), row.get("time"), row.get("floor_db")
        point = row.get("lat"), row.get("lon")
        if (
            not _between(freq, 9000, 6e9)
            or freq not in frequencies
            or not _between(stamp, 0, now)
            or stamp <= 0
            or not _between(floor, -250, 50)
            or row.get("simulated")
            or row.get("source") not in ("box", "gps", "device", "picked")
            or not _valid(*point)
            or distance_km(home, point) > RADIUS_KM
        ):
            continue
        if freq not in latest or stamp > latest[freq]["time"]:
            latest[freq] = {"time": stamp, "floor_db": floor}
    return latest


def nearby(args, manager, now: float, *, wspr_calls=frozenset()) -> dict:
    """Nearest imported output frequencies. wspr_calls is the 24 h set from Ham info."""
    settings = getattr(manager, "settings", None)
    home = getattr(settings, "location", None)
    if not isinstance(home, (tuple, list)) or len(home) < 2 or not _valid(*home[:2]):
        return {
            "sites": [],
            "total": 0,
            "note": "Set the station position to find nearby repeaters.",
        }
    try:
        folder = getattr(args, "rfmap_dir", None)
        if folder:
            folder = Path(folder)
        else:
            from sdrdsp.context.store import default_dir

            folder = default_dir() / "rfmap"
        sites, total = _directory(folder, home)
    except ImportError:
        return {"sites": [], "total": 0, "note": "Install sdrdsp or specify --rfmap-dir."}
    except FileNotFoundError:
        return {"sites": [], "total": 0, "note": "Import a repeater directory in RF Map."}
    except (ValueError, OSError, RecursionError):
        return {"sites": [], "total": 0, "note": "Could not read the RF Map repeater directory."}
    notes = []
    if not sites:
        notes.append("No valid directory entries within 100 km.")
    elif getattr(settings, "demo", False) or getattr(args, "simulate", None) is not None:
        notes.append("Simulation. Local reception and survey matches are disabled.")
    else:
        try:
            aprs = _aprs(getattr(manager, "message_store", None), now, notes)
        except (sqlite3.Error, ValueError, OSError, RecursionError, OverflowError):
            aprs = set()
            notes.append("APRS log unavailable.")
        try:
            survey = _survey(folder, home, now, {s["freq"] for s in sites})
        except FileNotFoundError:
            survey = {}
        except (ValueError, OSError, RecursionError):
            survey = {}
            notes.append("RF Map survey unavailable.")
        for s in sites:
            call = s["name"].upper()
            if HAM.fullmatch(call):
                s["heard"] = [
                    label
                    for label, group in (("APRS", aprs), ("WSPR", wspr_calls))
                    if call in group
                ]
            if s["freq"] in survey:
                s["survey"] = survey[s["freq"]]
    return {"sites": sites, "total": total, "note": " ".join(notes)}
