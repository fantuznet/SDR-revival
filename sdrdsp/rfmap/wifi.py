"""WiFi on the RF map: how many networks, never which ones.

Three ways to a count, all reduced to numbers before anything is kept:

    a WiGLE export   the app's own .csv.gz or .csv (one row per sighting):
                     each network once, at its strongest sighting, then only
                     "so many in this ~100 m cell"
    the WiGLE API    totals per tile for your own account (rfmap.sources)
    this box's card  how many networks its WiFi card hears where it stands

The addresses are needed to count a network once. They live in memory while
the file is read and are never written, logged or returned.
"""

from __future__ import annotations

import csv
import gzip
import math
import zlib
from collections.abc import Iterable
from pathlib import Path

# A day of driving is a few MB. Unpacked text and distinct networks are bounded
# separately, since a small .gz can hold a lot of either.
MAX_TEXT = 256 << 20
MAX_NETWORKS = 500_000
MAX_COUNT = 10_000  # one ~100 m cell; a stadium has fewer
KEEP_DAYS = 30  # WiGLE limits how often an account may ask: reuse a tile this long
MAX_TILES = 15  # per side
CHUNK = 1 << 20


def read_export(path: Path, limit: int = MAX_TEXT) -> str:
    """The text of an export, packed (.gz, as the WiGLE app and OpenCelliD write it) or plain."""
    return read_unpacked(path, limit).decode("utf-8", errors="replace")


def read_unpacked(path: Path, limit: int = MAX_TEXT) -> bytes:
    with open(path, "rb") as raw:
        packed = raw.read(2) == b"\x1f\x8b"
        raw.seek(0)
        stream = gzip.GzipFile(fileobj=raw) if packed else raw
        data = bytearray()
        try:
            while chunk := stream.read(min(CHUNK, limit + 1 - len(data))):
                data += chunk
                if len(data) > limit:
                    raise ValueError(
                        f"the file holds more than {limit // 1_000_000} MB of text: split it"
                    )
        except (EOFError, zlib.error, gzip.BadGzipFile):
            raise ValueError("the .gz file is damaged or incomplete: get it again") from None
    return bytes(data)


def _place(row: dict) -> tuple[float, float] | None:
    try:
        lat, lon = float(row["CurrentLatitude"]), float(row["CurrentLongitude"])
    except (KeyError, TypeError, ValueError):
        return None
    # The app writes 0, 0 until the phone has a position.
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    return lat, lon


def positions(lines: Iterable[str]) -> list[tuple[float, float]]:
    """One (lat, lon) per WiFi network: where it was heard best."""
    try:
        return _positions(csv.DictReader(lines))
    except csv.Error:  # a quote that never ends
        raise ValueError("a row of the file is damaged: export it again") from None


def _positions(rows: Iterable[dict]) -> list[tuple[float, float]]:
    best: dict[str, tuple[float, float, float]] = {}
    unnamed = []
    for row in rows:
        if (row.get("Type") or "WIFI").strip().upper() != "WIFI":
            continue
        place = _place(row)
        if place is None:
            continue
        address = (row.get("MAC") or "").strip().lower()
        seen = best.get(address)
        # Each unidentified row consumes one slot because we cannot deduplicate it.
        if seen is None and len(best) + len(unnamed) >= MAX_NETWORKS:
            raise ValueError(f"more than {MAX_NETWORKS} networks in one file: split it")
        if not address:
            unnamed.append(place)
            continue
        try:
            level = float(row.get("RSSI") or "nan")
        except ValueError:
            level = math.nan
        level = level if math.isfinite(level) else -200.0
        if seen is None or level > seen[0]:
            best[address] = (level, *place)
    return [(lat, lon) for _, lat, lon in best.values()] + unnamed


def per_cell(places: Iterable[tuple[float, float]]) -> list[dict]:
    """Counts per ~100 m cell: the position of a single network is not kept."""
    counts: dict[tuple[float, float], int] = {}
    for lat, lon in places:
        key = (round(lat, 3), round(lon, 3))
        counts[key] = counts.get(key, 0) + 1
    return [{"lat": k[0], "lon": k[1], "count": n} for k, n in counts.items()]


def cell_key(row: dict) -> tuple[float, float]:
    return round(float(row["lat"]), 3), round(float(row["lon"]), 3)


def tile_key(row: dict) -> tuple[float, float, float]:
    return round(float(row["lat"]), 4), round(float(row["lon"]), 4), round(row["area_km2"], 2)


def is_tile(row: dict) -> bool:
    """A total over an area, not what was heard at one place."""
    return isinstance(row.get("area_km2"), (int, float)) and row["area_km2"] > 0


def highest(old: list[dict], new: list[dict]) -> list[dict]:
    """Two walks past one place may have heard the same networks: without
    their names the sum would count them twice, so the higher count stands."""
    out = {cell_key(r): r for r in old if not is_tile(r)}
    for r in new:
        have = out.get(cell_key(r))
        if have is None or r["count"] > have["count"]:
            out[cell_key(r)] = r
    return [r for r in old if is_tile(r)] + list(out.values())
