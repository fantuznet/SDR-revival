"""Offline terrain context for existing bearing candidates. No direction fitting."""

from __future__ import annotations

import json
import math
import os
import stat
from collections.abc import Callable, Sequence
from pathlib import Path

from .propagation.terrain import bearing_deg

MAX_BYTES = 32 * 1024
MAX_HINTS = 128
MAX_REFLECTORS = 10  # prop reflectors exports at most ten terrain cells
MATCH_DEG = 5.0


class _Unavailable(ValueError):
    """A diagnostic safe to include alongside the original bearing result."""


def _unique(pairs):
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise _Unavailable("Duplicate fields in terrain JSON.")
    return doc


def _load(path: Path) -> dict:
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= MAX_BYTES:
        raise _Unavailable("Use a regular terrain JSON file of up to 32 KiB.")
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with open(path, "rb", opener=lambda p, mode: os.open(p, mode | flags)) as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or not os.path.samestat(before, info)
            or before.st_size != info.st_size
        ):
            raise _Unavailable("Terrain file changed during open.")
        raw = stream.read(MAX_BYTES + 1)
        if len(raw) != info.st_size or os.fstat(stream.fileno()).st_mtime_ns != info.st_mtime_ns:
            raise _Unavailable("Terrain file changed during read.")
    doc = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(doc, dict) or "error" in doc:
        raise _Unavailable("Expected a successful terrain export.")
    return doc


def _elevations(values, count):
    if (
        not isinstance(values, list)
        or len(values) != count
        or any(type(v) not in (float, int) or not -90 <= v <= 90 for v in values)
    ):
        raise _Unavailable("Expected a complete circle of finite skyline elevations.")
    return [round(v, 1) for v in values]


def _sectors(doc, bearings):
    # sdrdsp.panel.horizon samples every two degrees and keeps sector maxima.
    if not (
        type(doc.get("available_tiles")) is int
        and doc["available_tiles"] > 0
        and type(doc.get("missing_tiles")) is int
        and doc["missing_tiles"] == 0
        and doc.get("has_voids") is False
    ):
        raise _Unavailable("Survey terrain coverage is incomplete or unknown.")
    skies, step = doc["skylines"], doc.get("step_deg")
    if not isinstance(skies, dict) or len(skies) != 1:
        raise _Unavailable("Export the survey skyline for one antenna height.")
    if type(step) is not int or not 2 <= step <= 90 or step % 2 or 360 % step:
        raise _Unavailable("Use an even survey sector width from 2 to 90 degrees dividing 360.")
    ((height, values),) = skies.items()
    agl = float(height)
    if not 0 <= agl <= 1000:
        raise _Unavailable("Invalid survey antenna height.")
    angles = _elevations(values, 360 // step)
    return {
        "source": "panel horizon",
        "coverage": "reported complete",
        "antenna_agl_m": agl,
        "step_deg": step,
        "candidates": [
            {
                "bearing_deg": b,
                "sector_start_deg": int(b // step) * step,
                "sector_max_elevation_deg": angles[int(b // step)],
            }
            for b in bearings
        ],
    }


def _samples(doc, bearings):
    # prop horizon has rays at 0, 5, ... 355, without any coverage flags.
    az = doc.get("azimuth_deg")
    if not (
        set(doc) == {"azimuth_deg", "elevation_deg"}
        and isinstance(az, list)
        and len(az) == 72
        and all(type(a) in (float, int) and a == i * 5 for i, a in enumerate(az))
    ):
        raise _Unavailable("Expected a survey or prop horizon export.")
    angles = _elevations(doc["elevation_deg"], 72)
    rows = []
    for b in bearings:
        index = int((b + 2.5) // 5) % 72
        rows.append(
            {
                "bearing_deg": b,
                "sample_azimuth_deg": index * 5,
                "skyline_elevation_deg": angles[index],
            }
        )
    return {"source": "prop horizon", "coverage": "unverified", "step_deg": 5, "candidates": rows}


def _context(path: str | Path, bearings: Sequence[float], lookup: Callable) -> dict:
    """Keep optional file failures separate from the original bearing result."""
    try:
        if not 1 <= len(bearings) <= MAX_HINTS or any(
            type(b) not in (float, int) or not 0 <= b < 360 for b in bearings
        ):
            raise _Unavailable(f"Terrain lookup needs 1 to {MAX_HINTS} discrete bearings.")
        return {"available": True, **lookup(_load(Path(path)))}
    except _Unavailable as exc:
        return {"available": False, "warning": str(exc)}
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        return {"available": False, "warning": "Cannot read a valid local terrain export."}


def hints(path: str | Path, bearings: Sequence[float]) -> dict:
    """Look up the skyline for each bearing in the original order."""

    def skyline(doc):
        result = _sectors(doc, bearings) if "skylines" in doc else _samples(doc, bearings)
        return {
            **result,
            "warning": "Check the site and antenna height. A skyline alone cannot establish "
            "line of sight or identify a reflection.",
        }

    return _context(path, bearings, skyline)


def _position(lat, lon):
    return (
        type(lat) in (int, float)
        and -90 < lat < 90
        and type(lon) in (int, float)
        and -180 <= lon <= 180
    )


def reflection_hints(path: str | Path, bearings: Sequence[float], lat: float, lon: float) -> dict:
    """Compare with modeled echoes for one known path, never with a guessed transmitter."""

    def reflections(doc):
        if not _position(lat, lon):
            raise _Unavailable("Supply valid receiver coordinates away from the poles.")
        cells = doc.get("reflectors")
        if not isinstance(cells, list) or len(cells) > MAX_REFLECTORS:
            raise _Unavailable("Expected up to ten cells from prop reflectors.")
        rays = []
        for cell in cells:
            if not isinstance(cell, dict):
                raise _Unavailable("Invalid modeled reflector.")
            y, x, delay = cell.get("lat"), cell.get("lon"), cell.get("excess_delay_us")
            if not (
                _position(y, x)
                and type(delay) in (int, float)
                and delay > 0
                and math.isfinite(delay)
            ):
                raise _Unavailable("Invalid modeled reflector position or delay.")
            delta = abs((x - lon + 180) % 360 - 180)
            if (lat == y and delta == 0) or (lat == -y and delta == 180):
                raise _Unavailable("Reflector direction is undefined.")
            rays.append((bearing_deg(lat, lon, y, x), delay))

        rows = []
        for b in bearings:
            distances = [(abs((a - b + 180) % 360 - 180), a, d) for a, d in rays]
            matches = [
                {
                    "model_bearing_deg": round(angle, 1) % 360,
                    "separation_deg": round(gap, 1),
                    "excess_delay_us": round(delay, 1),
                }
                for gap, angle, delay in sorted(distances, key=lambda row: row[0])
                if gap <= MATCH_DEG
            ]
            rows.append({"bearing_deg": b, "matches": matches})
        return {
            "source": "prop reflectors",
            "within_deg": MATCH_DEG,
            "candidates": rows,
            "warning": "Check both endpoints and frequency against the modeled path. "
            "A match cannot confirm an echo. An empty list leaves other paths possible.",
        }

    return _context(path, bearings, reflections)
