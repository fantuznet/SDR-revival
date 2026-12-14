"""One record shape for everything the box hears or fetches.

A record is a flat dict. Common keys (all optional except source and kind):

    source   where it came from: "box:aprs", "wspr.live", "opensky", ...
    kind     position | spot | weather | aircraft | satellite | space-weather | ...
    time     Unix seconds (UTC)
    id       callsign, ICAO address, sonde serial, NORAD number ...
    lat, lon, alt_m
    freq_hz, snr_db, power_dbm, km
    temp_c, humidity, pressure_hpa, wind_kmh, wind_dir_deg
    text     short free text (comment, mode, description)

Exports: JSON lines (one record per line), GeoJSON (records with lat/lon
become Points) and CSV (union of keys).
"""

from __future__ import annotations

import csv
import io
import json
import math

CORE = ("source", "kind", "time", "id", "lat", "lon", "alt_m")


def clean(rec: dict) -> dict:
    """Drop empty values and NaNs; floats rounded for compact output."""
    out = {}
    for k, v in rec.items():
        if v is None or v == "" or (isinstance(v, float) and not math.isfinite(v)):
            continue
        out[k] = round(v, 6) if isinstance(v, float) else v
    return out


def to_jsonl(records: list[dict]) -> str:
    return "".join(json.dumps(clean(r), ensure_ascii=False) + "\n" for r in records)


def to_geojson(records: list[dict]) -> str:
    feats = []
    for r in map(clean, records):
        if "lat" not in r or "lon" not in r:
            continue
        coords = [r["lon"], r["lat"]] + ([r["alt_m"]] if "alt_m" in r else [])
        props = {k: v for k, v in r.items() if k not in ("lat", "lon")}
        feats.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": coords},
                "properties": props,
            }
        )
    return json.dumps({"type": "FeatureCollection", "features": feats}, ensure_ascii=False)


def to_csv(records: list[dict]) -> str:
    rows = [clean(r) for r in records]
    keys = list(CORE) + sorted({k for r in rows for k in r} - set(CORE))
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=keys, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: _cell(r.get(k, "")) for k in keys})
    return buf.getvalue()


def _cell(v):
    s = str(v)
    return (
        "'" + s if s[:1] in ("=", "+", "-", "@") and not _number(s) else s
    )  # no spreadsheet formulas


def _number(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def write(records: list[dict], fmt: str) -> str:
    return {"jsonl": to_jsonl, "geojson": to_geojson, "csv": to_csv}[fmt](records)


# ------------------------------------------------- from the box's own decoders


def from_wspr(spots: list[dict], source: str = "box:wspr") -> list[dict]:
    from ..inventions.geo_radio import locator_to_latlon

    out = []
    for s in spots:
        lat, lon = locator_to_latlon(s["tx_loc"])
        out.append(
            {
                "source": source, "kind": "spot", "time": s["time"], "id": s["tx_call"],
                "lat": lat, "lon": lon, "freq_hz": s["mhz"] * 1e6, "snr_db": s["snr"],
                "power_dbm": s["dbm"], "locator": s["tx_loc"], "rx": s.get("rx_call"),
                "rx_locator": s.get("rx_loc"),
            }
        )  # fmt: skip
    return out


def from_aprs(lines: list[str], source: str = "box:aprs", now: float | None = None) -> list[dict]:
    import time

    from ..inventions.aprs import decode

    out = []
    t = now if now is not None else time.time()
    for line in lines:
        p = decode(line)
        if not p or "lat" not in p:
            continue
        rec = {
            "source": source, "kind": "weather" if p.get("weather") else "position", "time": t,
            "id": p.get("object") or p["from"], "lat": p["lat"], "lon": p["lon"],
            "alt_m": p.get("alt_m"), "symbol": p.get("symbol"), "text": p.get("comment"),
        }  # fmt: skip
        rec.update(p.get("weather") or {})
        out.append(rec)
    return out
