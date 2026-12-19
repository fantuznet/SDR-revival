"""Receive-only directory layer. A listing is neither an RF measurement nor an ERP estimate."""

from __future__ import annotations

import csv
import io
import math
from pathlib import Path

MAX_BYTES = 2 << 20
MAX_ROWS = 10_000
MAX_MARKERS = 256
MAX_LABEL = 64


def read_csv(path: Path) -> str:
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("repeater directory exceeds 2 MiB")
    return data.decode("utf-8-sig")


def parse(text: str) -> list[dict]:
    """A small regional CSV with the repeater output (listener frequency) in MHz."""
    if len(text.encode()) > MAX_BYTES:
        raise ValueError("repeater directory exceeds 2 MiB")
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True)
    aliases = {
        "call": "callsign",
        "name": "callsign",
        "latitude": "lat",
        "longitude": "lon",
        "long": "lon",
        "output_mhz": "freq_mhz",
        "frequency": "freq_mhz",
    }
    rows = []
    try:
        head = [s.strip().lower() for s in next(reader, [])]
        # Prefer canonical columns, e.g. "name" may be a town in a callsign list.
        for alias, field in aliases.items():
            if alias in head and field not in head:
                head[head.index(alias)] = field
        if not all(head.count(k) == 1 for k in ("callsign", "lat", "lon", "freq_mhz")):
            raise ValueError("expected CSV columns callsign,lat,lon,freq_mhz[,mode]")
        for row in reader:
            if not row:
                continue
            if len(rows) >= MAX_ROWS:
                raise ValueError(f"at most {MAX_ROWS} repeaters per directory")
            try:
                fields = dict(zip(head, row, strict=True))
                name = fields["callsign"].strip()
                mode = fields.get("mode", "").strip()
                lat, lon = float(fields["lat"]), float(fields["lon"])
                freq = float(fields["freq_mhz"])
                if (
                    not name
                    or len(name) > MAX_LABEL
                    or len(mode) > 24
                    or not (name + mode).isprintable()
                    or not (-90 <= lat <= 90 and -180 <= lon <= 180 and 0.009 <= freq <= 6000)
                ):
                    raise ValueError
            except ValueError:
                raise ValueError(
                    f"invalid repeater on line {reader.line_num}. Check columns, callsign, "
                    "coordinates and output frequency in MHz"
                ) from None
            rows.append(dict(name=name, lat=lat, lon=lon, freq=round(freq * 1e6), mode=mode))
    except csv.Error as exc:
        raise ValueError(f"invalid repeater CSV on line {reader.line_num}") from exc
    if not rows:
        raise ValueError("no repeaters in this file")
    return rows


def key(row: dict) -> tuple:
    return (row["name"].casefold(), row["freq"], round(row["lat"], 5), round(row["lon"], 5))


def nearby(
    records: list[dict], bounds: dict, lat: float, lon: float, freq: float | None = None
) -> dict:
    """Keep close listings in the map rectangle, reserving space for the selected output."""
    scale = math.cos(math.radians(lat))
    local = []
    for r in records:
        if (
            bounds["south"] <= r["lat"] <= bounds["north"]
            and bounds["west"] <= r["lon"] <= bounds["east"]
        ):
            distance = math.hypot((r["lat"] - lat) * 110.574, (r["lon"] - lon) * 111.32 * scale)
            local.append({**r, "km": round(distance, 2)})
    local.sort(key=lambda r: (r["km"], r.get("freq", 0), r["name"]))
    if freq is not None and len(local) > MAX_MARKERS:
        # Stable sort keeps the nearest sites within each group.
        local.sort(key=lambda r: r.get("freq") != freq)
    return {"total": len(local), "sites": local[:MAX_MARKERS]}
