"""The RF map's data on the box: fetched areas and imported files.

    <folder>/areas/<id>.json        one Overpass answer per fetched area
    <folder>/areas/<id>.meta.json   its box (south, west, north, east), centre,
                                    radius, when, from where, and what it held
    <folder>/areas/<id>.repeaters.json  its amateur repeaters with a known output,
                                    for the Ham radio page
    <folder>/overpass.json          a single area from older versions, or an
                                    imported Overpass file: still read
    <folder>/transmitters.json      imported transmitter lists (merged)
    <folder>/opencellid.json        imported OpenCelliD exports (merged)
    <folder>/wifi.json              WiFi counts per ~100 m cell (merged)
    <folder>/wifi_tiles.json        WiFi totals per tile from the WiGLE API
    <folder>/register_<id>.json     an official transmitter register (rfmap.registers)
    <folder>/measurements.json      measured noise points (rfmap.measured): the
                                    real survey the map is bent towards

Each area is fetched once, on demand (`sdrdsp rfmap fetch`, or the
dashboard's "Get open data for this area"), and kept: the map is then
computed from the box's own copy, offline too. Several areas can be kept
(home, a hilltop to survey, a club site): a map uses every area that
overlaps it, each OpenStreetMap element once.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Callable
from pathlib import Path

from ..boxpaths import json_to_change
from ..boxpaths import replace as put_in_place
from . import registers, repeaters, sources, wifi

# Bigger areas make Overpass queries that the public server refuses or
# times out on (land use around a city is tens of MB).
MAX_RADIUS_M = 40_000.0
MIN_RADIUS_M = 1_000.0
# Open data changes slowly: suggest a refresh after this, never force it.
STALE_DAYS = 90
IMPORT_KINDS = (
    "repeaters", "transmitters", "opencellid", "wigle", "overpass", "measurements",
    *registers.BY_HAND,
)  # fmt: skip
_ID = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


def bbox_around(lat: float, lon: float, radius_m: float) -> tuple[float, float, float, float]:
    """(south, west, north, east) of the square radius_m around a point."""
    dlat = radius_m / 111_200
    dlon = radius_m / (111_200 * max(math.cos(math.radians(lat)), 0.01))
    return (lat - dlat, lon - dlon, lat + dlat, lon + dlon)


def area_id(lat: float, lon: float, radius_m: float) -> str:
    ns = "n" if lat >= 0 else "s"
    ew = "e" if lon >= 0 else "w"
    return f"{abs(lat):.3f}{ns}_{abs(lon):.3f}{ew}_{radius_m / 1000:g}km"


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(data))
    put_in_place(tmp, path)


def _read(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _rows(path: Path) -> list:
    """What a file has that gets more rows."""
    rows = json_to_change(path)
    return rows if isinstance(rows, list) else []


def _write_area(folder: Path, meta: dict, data: dict) -> None:
    base = folder / "areas" / meta["id"]
    _write(base.with_name(base.name + ".json"), data)
    _write(base.with_name(base.name + ".meta.json"), meta)
    _write_repeaters(folder, meta["id"], data)


def _write_repeaters(folder: Path, ident: str, data: dict) -> None:
    sites = sources.parse_overpass(data).get("repeaters", [])
    _write(folder / "areas" / f"{ident}.repeaters.json", [s for s in sites if "freq" in s])


def list_repeaters(folder: Path) -> None:
    """The repeaters of areas kept by a version that did not write them apart."""
    for meta in areas(folder):
        ident = meta["id"]
        if ident != "overpass" and not (folder / "areas" / f"{ident}.repeaters.json").exists():
            data = _read(folder / "areas" / f"{ident}.json", {})
            _write_repeaters(folder, ident, data if isinstance(data, dict) else {})


def _counts(data: dict) -> dict:
    parsed = sources.parse_overpass(data)
    return {k: len(v) for k, v in parsed.items()}


def _extent(data: dict) -> tuple[float, float, float, float] | None:
    """The box an Overpass answer covers, from its own elements (older files
    and imports carry no box)."""
    lats: list[float] = []
    lons: list[float] = []
    for el in data.get("elements", []):
        for p in el.get("geometry") or ([el] if "lat" in el else []):
            lats.append(float(p["lat"]))
            lons.append(float(p["lon"]))
    if not lats:
        return None
    return (min(lats), min(lons), max(lats), max(lons))


def fetch_area(
    folder: Path,
    lat: float,
    lon: float,
    radius_m: float,
    fetcher: Callable | None = None,
    now: float | None = None,
) -> dict:
    """Ask Overpass once for the area and keep the answer; returns its meta."""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("lat -90..90, lon -180..180")
    radius_m = max(MIN_RADIUS_M, min(float(radius_m), MAX_RADIUS_M))
    box = bbox_around(lat, lon, radius_m)
    data = (fetcher or sources.fetch_overpass)(box)
    if problem := sources.overpass_problem(data):
        raise ValueError(problem)
    ident = area_id(lat, lon, radius_m)
    meta = {
        "id": ident,
        "south": box[0],
        "west": box[1],
        "north": box[2],
        "east": box[3],
        "centre": [lat, lon],
        "radius_m": radius_m,
        "fetched": now if now is not None else time.time(),
        "source": getattr(data, "server", "") or "overpass",
        "counts": _counts(data),
    }
    _write_area(folder, meta, data)
    return meta


def areas(folder: Path) -> list[dict]:
    """Every area kept, newest first (the old single overpass.json included)."""
    out = []
    for p in sorted((folder / "areas").glob("*.meta.json")):
        meta = _read(p)
        good = isinstance(meta, dict) and all(k in meta for k in ("south", "west", "north", "east"))
        if good and (folder / "areas" / f"{meta.get('id')}.json").is_file():
            out.append(meta)
    legacy = folder / "overpass.json"
    if legacy.is_file():
        data = _read(legacy, {})
        ext = _extent(data) if isinstance(data, dict) else None
        if ext:
            out.append(
                {
                    "id": "overpass",
                    "south": ext[0],
                    "west": ext[1],
                    "north": ext[2],
                    "east": ext[3],
                    "centre": [(ext[0] + ext[2]) / 2, (ext[1] + ext[3]) / 2],
                    "radius_m": None,
                    "fetched": legacy.stat().st_mtime,
                    "source": "file",
                    "counts": _counts(data),
                }
            )
    out.sort(key=lambda m: -float(m.get("fetched") or 0))
    return out


def _overlaps(meta: dict, bounds: dict | None) -> bool:
    if bounds is None:
        return True
    return not (
        meta["north"] < bounds["south"]
        or meta["south"] > bounds["north"]
        or meta["east"] < bounds["west"]
        or meta["west"] > bounds["east"]
    )


def coverage(folder: Path, bounds: dict, now: float | None = None) -> dict:
    """How much of bounds the kept areas cover (0..1, on a 24 x 24 sample),
    which areas, and how old the newest is."""
    used = [m for m in areas(folder) if _overlaps(m, bounds)]
    n = 24
    inside = 0
    for i in range(n):
        la = bounds["south"] + (bounds["north"] - bounds["south"]) * (i + 0.5) / n
        for j in range(n):
            lo = bounds["west"] + (bounds["east"] - bounds["west"]) * (j + 0.5) / n
            if any(m["south"] <= la <= m["north"] and m["west"] <= lo <= m["east"] for m in used):
                inside += 1
    t = now if now is not None else time.time()
    newest = max((float(m.get("fetched") or 0) for m in used), default=None)
    age = round((t - newest) / 86400, 1) if newest is not None else None
    return {
        "fraction": round(inside / (n * n), 3),
        "areas": [m["id"] for m in used],
        "age_days": age,
        "stale": bool(age is not None and age > STALE_DAYS),
    }


def overpass_elements(folder: Path, bounds: dict | None = None) -> dict:
    """One Overpass-shaped answer from every area overlapping bounds, each
    OpenStreetMap element once (neighbouring areas share their edges)."""
    seen: set[tuple] = set()
    elements = []
    for meta in areas(folder):
        if not _overlaps(meta, bounds):
            continue
        path = (
            folder / "overpass.json"
            if meta["id"] == "overpass"
            else folder / "areas" / f"{meta['id']}.json"
        )
        data = _read(path, {})
        for el in data.get("elements", []) if isinstance(data, dict) else []:
            key = (el.get("type"), el.get("id"))
            if key[1] is not None:
                if key in seen:
                    continue
                seen.add(key)
            elements.append(el)
    return {"elements": elements}


def _merge(old: list[dict], new: list[dict], key: Callable[[dict], tuple]) -> list[dict]:
    """new wins over old for the same key; order kept."""
    out: dict[tuple, dict] = {}
    for r in [*old, *new]:
        out[key(r)] = r
    return list(out.values())


def _emitter_key(r: dict) -> tuple:
    return (round(float(r["lat"]), 5), round(float(r["lon"]), 5), r.get("name", ""), r.get("kind"))


def _own_key(r: dict) -> tuple:
    """One mast has many programmes: the same place and name on another channel is another."""
    bands = r.get("bands") or [[0, 0]]
    return (*_emitter_key(r), *(round(hz, -3) for hz in bands[0]))


def fm_emitters(folder: Path) -> list[dict]:
    """Every FM transmitter with its stations, for the station finder: those of the kept
    registers and of your own list."""
    own = _read(folder / "transmitters.json", [])
    out = registers.emitters(folder, lambda e: bool(e.get("stations")))
    for r in own if isinstance(own, list) else []:
        if isinstance(r, dict) and (found := sources.fm_stations(r)):
            out.append({**r, "stations": found})
    return out


def import_file(folder: Path, kind: str, path: Path, replace: bool = False) -> dict:
    """import_text for a file, packed or plain."""
    if kind in registers.BY_HAND:  # not all of them are UTF-8, or text
        return registers.import_file(folder, kind, wifi.read_unpacked(path), replace)
    text = repeaters.read_csv(path) if kind == "repeaters" else wifi.read_export(path)
    return import_text(folder, kind, text, replace)


def import_text(folder: Path, kind: str, text: str, replace: bool = False) -> dict:
    """Add a file's records to the store (or replace that kind's records).
    Returns {"kind", "added", "total", "file"}, and "left_out" when rows were."""
    if kind not in IMPORT_KINDS or kind in registers.BY_HAND:
        raise ValueError(f"import type is one of {', '.join(IMPORT_KINDS)}, not {kind!r}")
    if kind == "overpass":
        try:
            data = json.loads(text)
        except ValueError:
            raise ValueError("an Overpass file is JSON ([out:json]): this is not") from None
        if isinstance(data, dict) and "elements" in data and sources.overpass_problem(data):
            raise ValueError(sources.overpass_problem(data))
        if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
            raise ValueError('an Overpass file has "elements": this one has none')
        ext = _extent(data)
        if ext is None:
            raise ValueError("no element in this file has a position (use out geom)")
        counts = _counts(data)
        n = sum(counts.values())
        if not n:
            raise ValueError("the file holds nothing the RF map uses (masts, lines, land use)")
        lat, lon = (ext[0] + ext[2]) / 2, (ext[1] + ext[3]) / 2
        ident = "import_" + area_id(lat, lon, 0).rsplit("_", 1)[0] + f"_{int(time.time())}"
        meta = {
            "id": ident,
            "south": ext[0],
            "west": ext[1],
            "north": ext[2],
            "east": ext[3],
            "centre": [lat, lon],
            "radius_m": None,
            "fetched": time.time(),
            "source": "imported file",
            "counts": counts,
        }
        _write_area(folder, meta, data)
        return {"kind": kind, "added": n, "total": n, "file": f"areas/{ident}.json"}
    if kind == "measurements":
        from . import measured

        pts = measured.parse_csv(text)
        if not pts:
            raise ValueError(
                "no measured points in this file (columns lat,lon,freq_mhz,floor_db; see docs/rf-map.md)"
            )
        total = add_points(folder, pts, replace=replace)
        return {"kind": kind, "added": len(pts), "total": total, "file": "measurements.json"}
    left_out = 0
    if kind == "repeaters":
        recs, left_out = repeaters.read(text)
        name, key = "repeaters.json", repeaters.key
    elif kind == "transmitters":
        recs, name, key = sources.parse_transmitters(text), "transmitters.json", _own_key
    elif kind == "opencellid":
        recs, name, key = sources.parse_opencellid(text), "opencellid.json", _emitter_key
    else:
        recs = wifi.per_cell(sources.parse_wigle_csv(text))
        name, key = "wifi.json", wifi.cell_key

    if not recs:
        raise ValueError(f"no {kind} records in this file (see docs/rf-map.md for the columns)")
    old = [] if replace else _rows(folder / name)
    merged = wifi.highest(old, recs) if kind == "wigle" else _merge(old, recs, key)
    if kind == "repeaters" and len(merged) > repeaters.MAX_ROWS:
        raise ValueError(f"at most {repeaters.MAX_ROWS} repeaters in the local directory")
    _write(folder / name, merged)
    done = {"kind": kind, "added": len(recs), "total": len(merged), "file": name}
    return {**done, "left_out": left_out} if left_out else done


def add_wifi_count(folder: Path, lat: float, lon: float, count: int) -> dict:
    """What a WiFi card heard at one place; returns the count kept for that cell."""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("lat -90..90, lon -180..180")
    if not 0 <= count <= wifi.MAX_COUNT:
        raise ValueError(f"a WiFi count is 0..{wifi.MAX_COUNT}")
    row = {"lat": round(lat, 3), "lon": round(lon, 3), "count": int(count)}
    merged = wifi.highest(_rows(folder / "wifi.json"), [row])
    _write(folder / "wifi.json", merged)
    return next(r for r in merged if not wifi.is_tile(r) and wifi.cell_key(r) == wifi.cell_key(row))


def fetch_wigle(
    folder: Path,
    lat: float,
    lon: float,
    radius_m: float,
    tiles: int,
    name: str,
    token: str,
    opener: Callable | None = None,
    now: float | None = None,
) -> dict:
    """Count the area's tiles with your WiGLE account. Accounts may ask only so
    often: a tile counted lately is not asked again, and what was counted
    before a refusal is kept, so the next run goes on from there."""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("lat -90..90, lon -180..180")
    tiles = max(1, min(int(tiles), wifi.MAX_TILES))
    t = now if now is not None else time.time()
    old = _rows(folder / "wifi_tiles.json")
    kept = {wifi.tile_key(r): r for r in old if isinstance(r, dict) and wifi.is_tile(r)}

    def fresh(tile):
        have = kept.get(wifi.tile_key(tile))
        return have is not None and t - have.get("time", 0) < wifi.KEEP_DAYS * 86400

    bbox = bbox_around(lat, lon, radius_m)
    wanted = [wifi.tile_key(sources.wigle_tile(b)) for b in sources.wigle_tiles(bbox, tiles)]
    error = None
    try:
        got = sources.wigle_counts(bbox, tiles, name, token, opener, skip=fresh)
    except sources.WigleError as exc:
        got, error = exc.tiles, str(exc)
    kept.update((wifi.tile_key(r), {**r, "time": t}) for r in got)
    if got:
        _write(folder / "wifi_tiles.json", list(kept.values()))
    have = [kept[k] for k in wanted if k in kept]
    return {
        "wanted": len(wanted),
        "tiles": len(have),
        "asked": len(got),
        "networks": sum(r["count"] for r in have),
        "error": error,
    }


IMPORT_FILES = {
    "repeaters": "repeaters.json",
    "transmitters": "transmitters.json",
    "opencellid": "opencellid.json",
    "wifi": "wifi.json",
    "wifi_tiles": "wifi_tiles.json",
    "measurements": "measurements.json",
}


def _point_key(p: dict) -> tuple:
    return (
        round(p["lat"], 6),
        round(p["lon"], 6),
        round(p["freq"]),
        round(p.get("time", 0), 1),
        p.get("device"),
        p.get("gain"),
        p.get("antenna"),
        p.get("bias_tee"),
        bool(p.get("simulated")),
    )


def _is_point(r) -> bool:
    return isinstance(r, dict) and all(k in r for k in ("lat", "lon", "freq", "floor_db"))


def points(folder: Path, bounds: dict | None = None, margin: float = 0.0) -> list[dict]:
    """Measured points kept (inside bounds widened by margin degrees)."""
    recs = _read(folder / "measurements.json", [])
    out = []
    for r in recs if isinstance(recs, list) else []:
        if not _is_point(r):
            continue
        if bounds is not None and not (
            bounds["south"] - margin <= r["lat"] <= bounds["north"] + margin
            and bounds["west"] - margin <= r["lon"] <= bounds["east"] + margin
        ):
            continue
        out.append(r)
    return out


def add_points(folder: Path, new: list[dict], replace: bool = False) -> int:
    """Add checked points (rfmap.measured.clean); returns how many are kept."""
    from . import measured

    old = [] if replace else [r for r in _rows(folder / "measurements.json") if _is_point(r)]
    merged = _merge(old, [measured.clean(p) for p in new], _point_key)
    merged.sort(key=lambda p: p.get("time", 0))
    if len(merged) > measured.MAX_POINTS:
        merged = merged[-measured.MAX_POINTS :]  # the oldest go first
    _write(folder / "measurements.json", merged)
    return len(merged)


def remove(folder: Path, what: str) -> bool:
    """Forget one area (by id), one register or one imported kind (transmitters,
    opencellid, wifi, wifi_tiles, measurements)."""
    if what in registers.REGISTERS:
        return registers.forget(folder, what)
    if what in IMPORT_FILES:
        p = folder / IMPORT_FILES[what]
        if p.is_file():
            p.unlink()
            return True
        return False
    if what == "overpass":
        p = folder / "overpass.json"
        if p.is_file():
            p.unlink()
            return True
        return False
    if not _ID.match(what):
        raise ValueError(f"not an area name: {what!r}")
    gone = False
    for kind in ("json", "meta.json", "repeaters.json"):
        p = folder / "areas" / f"{what}.{kind}"
        if p.is_file():
            p.unlink()
            gone = True
    return gone


def summary(
    folder: Path,
    now: float | None = None,
    lat: float | None = None,
    lon: float | None = None,
) -> dict:
    t = now if now is not None else time.time()
    kept = []
    for m in areas(folder):
        age = (t - float(m.get("fetched") or t)) / 86400
        kept.append({**m, "age_days": round(age, 1), "stale": age > STALE_DAYS})
    imports = {}
    for kind, name in IMPORT_FILES.items():
        recs = _read(folder / name, None)
        if isinstance(recs, list):
            imports[kind] = len(recs)
    pts = points(folder)
    measurements = {
        "count": len(pts),
        "newest": max((p.get("time", 0) for p in pts), default=None),
        "simulated": sum(1 for p in pts if p.get("simulated")),
    }
    imports.pop("measurements", None)
    return {
        "folder": str(folder),
        "areas": kept,
        "imports": imports,
        "registers": registers.status(folder, lat, lon, now=t),
        "measurements": measurements,
    }
