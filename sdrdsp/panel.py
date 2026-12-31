"""JSON for the sdrbox dashboard's Invent, RF map, Ham info, Pagers and other panels.

sdrbox runs this with the distro's python3 (the one with numpy and GNU
Radio), as it runs every sdrdsp job, and reads one JSON document from stdout:

    python3 -m sdrdsp.panel catalogue                       every invention, ratings, live plan
    python3 -m sdrdsp.panel demo meteors --seed 3           simulated scene, self-checked
    python3 -m sdrdsp.panel run hydrogen /srv/sdr/hi.sigmf-meta --set k=v
    python3 -m sdrdsp.panel rfmap --freq 145M --lat 46.5 --lon 7.0
    python3 -m sdrdsp.panel rfmap --demo                     the made-up demo town
    python3 -m sdrdsp.panel rfmap-data --lat 46.5 --lon 7.0  what the RF map store holds there
    python3 -m sdrdsp.panel rfmap-fetch --lat 46.5 --lon 7.0 --radius 15k   get an area once
    python3 -m sdrdsp.panel rfmap-import transmitters sites.csv            add a file
    python3 -m sdrdsp.panel hamwx --lat 46.5 --lon 7.0       space weather, bands, sun
    python3 -m sdrdsp.panel country --lat 46.5 --lon 7.0     amateur rules here and next door
    python3 -m sdrdsp.panel country --where --lat 46.5 --lon 7.0    only which country it is
    python3 -m sdrdsp.panel pocsag /srv/sdr/x.sigmf-meta --freq 439.9875M   pager pages
    python3 -m sdrdsp.panel pocsag-demo                      made-up pages, decoded back
    python3 -m sdrdsp.panel reception-site --lat 46.5 --lon 7.0 --agl 5      sight lines, relief
    python3 -m sdrdsp.panel reception-land --lat 46.5 --lon 7.0 --agl 5 --other 10   the land up to
                                             200 km around and the ways a signal takes from there
    python3 -m sdrdsp.panel reception-spots --lat 46.5 --lon 7.0 --agl 9 --within 5 --alt 1500
                                                             the widest views nearby
    python3 -m sdrdsp.panel reception-fixed --lat 46.5 --lon 7.0 --agl 9 --folder STORE
                                             transmitters with a known place, the loss from each
    python3 -m sdrdsp.panel pagers x.sigmf-meta --decoders pocsag,flex,selcall
    python3 -m sdrdsp.panel calls list --folder /srv/sdr/calls   what `sdrdsp calls` answers

Nothing here receives or transmits: it reads recordings, logs and the box's own
stores, like `sdrdsp invent` and `sdrdsp rfmap` do.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import sys
import time
from pathlib import Path

import numpy as np

from .inventions import guide, registry, score
from .inventions._common import rounded
from .units import parse_hz

# Bands for the RF map's strip: the centre spot at each (label, Hz).
STRIP = (
    ("80 m", 3.6e6),
    ("40 m", 7.1e6),
    ("20 m", 14.2e6),
    ("6 m", 50.2e6),
    ("FM", 98e6),
    ("Airband", 125e6),
    ("2 m", 145e6),
    ("70 cm", 435e6),
    ("ADS-B", 1090e6),
    ("Hydrogen", 1420.4e6),
    ("2.4 GHz", 2.44e9),
)
LAYERS = (
    "measured_db",
    "score",
    "noise_db",
    "manmade_db",
    "lines_db",
    "lines_high_db",
    "inband_dbm",
    "overload_dbm",
    "wifi_per_km2",
    "wifi_counted",
    "category",
)
MAX_EMITTERS = 400
MAX_LINES = 300


def _live(name: str, country: str | None = None) -> dict | None:
    """How `sdrdsp invent live` would feed this invention, or None before it existed."""
    try:
        from .inventions.live import plan
        from .inventions.local import absent
    except ImportError:
        return None
    lv = plan(name, country)
    return {
        "kind": lv.kind,
        "freq": lv.freq,
        "seconds": lv.seconds,
        "hint": lv.hint,
        "why": lv.why,
        "feed": lv.feed,
        "span": list(lv.span[:2]) if lv.span else None,
        "radio_why": lv.radio_why,
        "absent": absent(name, country) or "",
    }


def catalogue(country: str | None = None) -> dict:
    items = []
    for name, mod in registry().items():
        meta = mod.META
        items.append(
            {
                "name": name,
                "title": meta["title"],
                "summary": meta.get("summary", ""),
                "hardware": meta.get("hardware", ""),
                "input": meta.get("input", ""),
                "inventiveness": meta["inventiveness"],
                "usefulness": meta["usefulness"],
                "difficulty": meta["difficulty"],
                "score": score(meta),
                "references": [list(r) for r in meta.get("references", [])],
                "doc": (mod.__doc__ or "").strip(),
                "live": _live(name, country),
                "guide": guide.guide(name, mod, country),
            }
        )
    return {"inventions": items}


class PanelError(Exception):
    """Printed as {"error": ...} for sdrbox to show as it is."""


def _finish(name: str, how: str, started: float, res: dict, warnings=()) -> dict:
    return {
        "name": name,
        "how": how,
        "ok": bool(res.get("ok", True)),
        "seconds": round(time.monotonic() - started, 3),
        "warnings": list(warnings),
        "result": rounded(res),
    }


def demo(name: str, seed: int) -> dict:
    reg = registry()
    if name not in reg:
        raise PanelError(guide.unknown(name, reg))
    t = time.monotonic()
    return _finish(name, "demo", t, reg[name].demo(seed))


def run(name: str, path: str, opts: dict) -> dict:
    reg = registry()
    if name not in reg:
        raise PanelError(guide.unknown(name, reg))
    try:
        _info, warnings = guide.check_input(name, path)
    except guide.InputError as exc:
        raise PanelError(str(exc)) from None
    known = {k for k, _ in guide.options(reg[name])}
    for k in opts:
        if known and k not in known:
            near = guide.close(k, known)
            warnings.append(
                f"{name} has no option {k!r}" + (f"; did you mean {near[0]}?" if near else "")
            )
    t = time.monotonic()
    try:
        res = reg[name].run(path, opts)
    except Exception as exc:  # what to do about it, not a traceback
        raise PanelError(guide.explain(name, exc)) from None
    return _finish(name, "run", t, res, warnings)


def _grid(a: np.ndarray, floor: float | None = None) -> list:
    """Rows of numbers, 2 decimals; values at or below floor (no signal) become null."""
    out = []
    for row in a:
        out.append(
            [
                None
                if (floor is not None and v <= floor) or not math.isfinite(v)
                else round(float(v), 2)
                for v in row
            ]
        )
    return out


def _without_outline(count: int) -> str:
    what, them = "substations or solar plants", "them"
    if count == 1:
        what, them = "substation or solar plant", "it"
    return (
        f"{count} large {what} on this map: only the middle is known, so the noise beside the "
        f"fence is too low. Refresh the open data to get the outline of {them}."
    )


def rfmap(
    freq: float,
    lat: float | None,
    lon: float | None,
    radius: float,
    cells: int,
    count: int,
    min_sep: float,
    folder: Path | None,
    use_demo: bool,
    terrain: bool = False,
    dem_dir: str | None = None,
    elevation: bool = False,
) -> dict:
    from .rfmap import cli, linenoise, measured, model, registers, repeaters
    from .rfmap import store as rstore

    placed = lat is not None and lon is not None and not use_demo
    source, note = "store", ""
    scene = None
    data = None
    pts: list[dict] = []
    near: list[dict] = []
    other_band = 0
    omitted_simulated = 0
    if folder is None:
        from .context.store import default_dir

        folder = default_dir() / "rfmap"
    if use_demo:
        source, scene = "demo", cli.demo_scene()
        lat, lon = 46.5, 7.0
    elif lat is None or lon is None:
        # Nothing made up: without a place there is no map.
        source, scene = "none", model.Scene()
        lat, lon = 46.5, 7.0
        note = "No position yet: set the box's position, or pick a spot to map."
    else:
        s_, w_, n_, e_ = rstore.bbox_around(lat, lon, radius)
        bounds = {"south": s_, "west": w_, "north": n_, "east": e_}
        data = rstore.coverage(folder, bounds)
        scene = cli.load_scene(folder, bounds)
        with contextlib.suppress(OSError):  # a folder that this user can only read
            rstore.list_repeaters(folder)
        near = rstore.points(folder, bounds)
        pts = [p for p in near if measured.same_band(p["freq"], freq)]
        other_band = len(near) - len(pts)
        if any(not p.get("simulated") for p in pts):
            observed = [p for p in pts if not p.get("simulated")]
            omitted_simulated = len(pts) - len(observed)
            pts = observed
        has_open = bool(scene.emitters or scene.lines or scene.areas or scene.wifi)
        if not has_open and not pts:
            source = "none"
            note = (
                "Nothing known about this area yet: get its open data once (needs internet), "
                "import a file, or measure."
                + (f" {other_band} measured points here are for other bands." if other_band else "")
            )
        elif not has_open:
            source = "measured"
            note = (
                f"Built from {len(pts)} measured points only: get the open data too, so the "
                "map knows the masts, lines and land use between them."
            )
        elif data["fraction"] == 0:
            note = (
                "Only imported lists for this area: get the open data (land use, "
                "power lines, masts) too, or the map looks quieter than it is."
            )
        elif data["fraction"] < 0.98:
            note = (
                f"The data on the box covers {round(100 * data['fraction'])} % of this map: "
                "outside it the map looks quieter than it is. Get the data for this area "
                "to fill it."
            )
        elif data["stale"]:
            note = f"The open data for this area is {data['age_days']:.0f} days old: refresh it when online."
    reader = None
    if (elevation or terrain) and placed:
        from .propagation.cli import dem_dir as default_dem
        from .propagation.dem import DEM

        reader = DEM(dem_dir or default_dem(), fetch=False)
    dem = reader if terrain else None
    strip_cells = 21
    terrain_warning = ""
    if dem is not None:
        grids = ((cells, (freq,)), (strip_cells, tuple(f for _, f in STRIP)))
        try:
            model.check_visibility(scene, lat, lon, radius, grids)
        except model.VisibilityLimit as exc:
            # Keep elevation available, but never mix shaded and unshaded bands.
            terrain_warning = f"Terrain shadows skipped for the map and band comparison. {exc}"
            dem = None
    visibility = model.VisibilityCache(dem) if dem is not None else None
    m = model.build(scene, lat, lon, freq, radius, cells, dem, visibility=visibility)
    fused = measured.fuse(m, pts, scene)
    sites = model.suggest(m, count, min_sep) if source != "none" else []
    north, south = float(m.lat[0, 0]), float(m.lat[-1, 0])
    west, east = float(m.lon[0, 0]), float(m.lon[0, -1])

    def inside(la, lo) -> bool:
        return south <= la <= north and west <= lo <= east

    # On this frequency first, then the strongest: a town has more base stations
    # than a map can show.
    drawn = sorted(
        (e for e in scene.emitters if inside(e["lat"], e["lon"])),
        key=lambda e: (
            not any(lo <= freq <= hi for lo, hi in e.get("bands", [])),
            -(e.get("eirp_dbm") or 0),
        ),
    )
    emitters = [
        {
            "lat": e["lat"],
            "lon": e["lon"],
            "kind": e.get("kind", ""),
            "name": e.get("name", ""),
            "eirp_dbm": e.get("eirp_dbm"),
            "inband": any(lo <= freq <= hi for lo, hi in e.get("bands", [])),
            **({"info": e["info"]} if e.get("info") else {}),
        }
        for e in drawn[:MAX_EMITTERS]
    ]
    on_map = [ln for ln in scene.lines if any(inside(*p) for p in linenoise.corners(ln))]
    if missing := sum(1 for ln in on_map if ln.get("point_only")):
        note = (note + " " + _without_outline(missing)).strip()
    lines = [
        {"kind": ln.get("kind", ""), "kv": ln.get("kv"), "points": ln["points"]}
        for ln in on_map[:MAX_LINES]
    ]
    centre = cells // 2
    map_here = model.at_middle(m)
    strip = []
    mid = strip_cells // 2
    fields = model.lines_over(scene, lat, lon, [f for _, f in STRIP], radius, strip_cells)
    for (label, f), noise in zip(STRIP, fields, strict=True):
        s = model.build(
            scene, lat, lon, f, radius, strip_cells, dem, visibility=visibility, lines=noise
        )
        here_score, here_noise = model.at_middle(s)
        strip.append(
            {
                "band": label,
                "freq": f,
                "score": round(float(here_score[mid, mid]), 2),
                "noise_db": round(float(here_noise[mid, mid]), 1),
                "best": round(float(s.score.max()), 2),
            }
        )
    layers = {
        "score": _grid(m.score),
        "noise_db": _grid(m.noise_db),
        "manmade_db": _grid(m.manmade_db),
        "lines_db": _grid(m.lines_db),
        "lines_high_db": _grid(m.lines_high_db),
        "inband_dbm": _grid(m.inband_dbm, -199),
        "overload_dbm": _grid(m.overload_dbm, -199),
        "wifi_per_km2": _grid(m.wifi_per_km2),
        "wifi_counted": _grid(m.wifi_counted),
        "category": _grid(m.category.astype(float)),
        "measured_db": _grid(fused["layer"]),
    }
    coverage = None
    if reader is not None:
        # A missing sample must not look like a measured sea-level elevation.
        # Keep the fast, non-terrain map path completely offline and unchanged.
        heights = reader.height(m.lat, m.lon, missing=np.nan)
        layers["elevation_m"] = _grid(heights)
        coverage = {
            "available_tiles": len(reader.available_tiles),
            "missing_tiles": len(reader.missing_tiles),
            "missing_cells": int(np.count_nonzero(~np.isfinite(heights))),
            "has_voids": reader.has_voids,
        }
    used = {e.get("source") for e in scene.emitters}
    credits = [r["credit"] for ident, r in registers.REGISTERS.items() if ident in used]
    counted = bool(np.isfinite(m.wifi_counted).any())
    # Known but not counted anywhere: a typical value for that land use.
    guessed = bool((np.isfinite(m.wifi_per_km2) & ~np.isfinite(m.wifi_counted)).any())
    heard = [w for w in scene.wifi if not w.get("area_km2")]
    wifi = {
        "basis": {(0, 0): "none", (0, 1): "estimated", (1, 0): "counted", (1, 1): "both"}[
            counted, guessed
        ],
        "cells": len(heard),
        "networks": int(sum(w.get("count", 1) for w in heard)),
        "tiles": len(scene.wifi) - len(heard),
    }
    return {
        "source": source,
        "wifi": wifi,
        "terrain": coverage,
        "terrain_warning": terrain_warning,
        "note": note,
        "data": data,
        "needs_data": data is not None and source in ("none", "measured"),
        "repeaters": repeaters.nearby(scene.repeaters, bounds, lat, lon, freq)
        if placed
        else {"total": 0, "sites": []},
        "profile": measured.profile(near),
        "measured": {
            "points": fused["points"],
            "groups": fused["groups"],
            "used": fused["used"],
            "other_band": other_band,
            "omitted_simulated": omitted_simulated,
        },
        "folder": str(folder),
        "freq": freq,
        "centre": [lat, lon],
        "radius_m": radius,
        "cells": cells,
        "cell_m": round(m.cell_m, 1),
        "bounds": {"north": north, "south": south, "west": west, "east": east},
        "layers": layers,
        "categories": {str(v): k for k, v in model.CATEGORY_CODE.items()},
        "here": {
            "score": round(float(map_here[0][centre, centre]), 2),
            "noise_db": round(float(map_here[1][centre, centre]), 1),
        },
        "environment_cells": {
            k: int((m.category == v).sum()) for k, v in model.CATEGORY_CODE.items()
        },
        "sites": rounded(sites),
        "emitters": rounded(emitters, 5),
        "emitters_left_out": len(drawn) - len(emitters),
        "credits": credits,
        "lines": rounded(lines, 5),
        "line_sources": rounded(linenoise.table(on_map, freq), 1),
        "scene": {
            "emitters": len(scene.emitters),
            "lines": len(scene.lines),
            "areas": len(scene.areas),
            "wifi": len(scene.wifi),
        },
        "strip": strip,
    }


def rfmap_place(a) -> dict:
    from .rfmap import places

    try:
        return {"places": places.search(a.name), "credit": places.CREDIT}
    except ValueError as exc:
        raise PanelError(str(exc)) from None


def rfmap_data(a) -> dict:
    """The RF map store from the dashboard: what is kept, get an area, import
    a file, forget one, or the Overpass query for an offline box."""
    from .rfmap import sources
    from .rfmap import store as rstore

    if a.dir:
        folder = Path(a.dir)
    else:
        from .context.store import default_dir

        folder = default_dir() / "rfmap"
    radius = max(
        rstore.MIN_RADIUS_M, min(_metres(getattr(a, "radius", "15k")), rstore.MAX_RADIUS_M)
    )
    if a.what == "rfmap-import":
        try:
            res = rstore.import_file(folder, a.kind, Path(a.input), a.replace)
        except (OSError, ValueError) as exc:
            raise PanelError(str(exc)) from None
        return {**res, **rstore.summary(folder)}
    if a.what == "rfmap-point":
        try:
            got = json.loads(a.json)
            got = got if isinstance(got, list) else [got]
            total = rstore.add_points(folder, got)
        except (OSError, ValueError) as exc:
            raise PanelError(str(exc)) from None
        return {"added": len(got), "total": total}
    if a.what == "rfmap-register":
        from .rfmap import registers

        try:
            got = registers.fetch(folder, a.name)
        except (OSError, ValueError) as exc:
            raise PanelError(f"could not get the register ({exc})") from None
        return {"register": got, **rstore.summary(folder)}
    if a.what == "rfmap-wifi-count":
        try:
            kept = rstore.add_wifi_count(folder, a.lat, a.lon, a.count)
        except (OSError, ValueError) as exc:
            raise PanelError(str(exc)) from None
        return {"wifi_count": kept, **rstore.summary(folder)}
    if a.what == "rfmap-wigle":
        name, token = os.environ.get("WIGLE_API_NAME"), os.environ.get("WIGLE_API_TOKEN")
        if not (name and token):
            raise PanelError("your WiGLE API name and token are needed (wigle.net > Account)")
        try:
            got = rstore.fetch_wigle(folder, a.lat, a.lon, radius, a.tiles, name, token)
        except (OSError, ValueError) as exc:
            raise PanelError(str(exc)) from None
        return {"wigle": got, **rstore.summary(folder)}
    if a.what == "rfmap-points":
        from .rfmap import measured

        return {"csv": measured.to_csv(rstore.points(folder))}
    if a.what == "rfmap-forget":
        try:
            gone = rstore.remove(folder, a.name)
        except (OSError, ValueError) as exc:
            raise PanelError(str(exc)) from None
        return {"removed": gone, **rstore.summary(folder)}
    have = a.lat is not None and a.lon is not None
    if a.what in ("rfmap-fetch", "rfmap-query") and not have:
        raise PanelError("no position: set the box's position or pick a spot first")
    if a.what == "rfmap-query":
        return {"query": sources.overpass_query(*rstore.bbox_around(a.lat, a.lon, radius))}
    if a.what == "rfmap-fetch":
        import urllib.error

        try:
            meta = rstore.fetch_area(folder, a.lat, a.lon, radius)
        except urllib.error.HTTPError as exc:
            raise PanelError(
                f"Overpass refused ({exc.code}): it is busy or limits this address; try in a few minutes"
            ) from None
        except (OSError, ValueError) as exc:
            raise PanelError(
                f"could not get the open data ({exc}): is the box online? "
                "Offline, import an Overpass file instead"
            ) from None
        return {"fetched": meta, **rstore.summary(folder)}
    out = rstore.summary(folder, lat=a.lat, lon=a.lon)
    if have:
        s_, w_, n_, e_ = rstore.bbox_around(a.lat, a.lon, radius)
        out["coverage"] = rstore.coverage(
            folder, {"south": s_, "west": w_, "north": n_, "east": e_}
        )
    return out


# Made-up pages for the Pagers panel's self-test: one at each speed, the
# kinds a DAPNET pager shows. RICs are made up too.
DEMO_PAGES = (
    (1234567, "alpha", "DAPNET test via HB9 box", 512),
    (208, "numeric", "0123 456", 1200),
    (2504, "alpha", "QRV 439.9875 MHz 73", 2400),
    (165, "tone", "", 1200),
)


def horizon(lat: float, lon: float, agls: list[float], step: int, dem_dir: str | None) -> dict:
    """Terrain skyline per sector around the antenna, for the antenna survey.

    For each antenna height: the highest skyline elevation (degrees, 4/3
    earth, out to 50 km) within each step-degree sector, from the terrain
    tiles already on the box (nothing is downloaded here)."""
    import math

    from .propagation import terrain
    from .propagation.cli import dem_dir as default_dem
    from .propagation.dem import DEM

    folder = Path(dem_dir) if dem_dir else default_dem()
    dem = DEM(folder, fetch=False)
    if dem.path_for(math.floor(lat), math.floor(lon) if lon != 180 else -180) is None:
        raise PanelError(
            "No terrain tiles for this place. Open Spectrum & RF → RF map → Terrain tiles, "
            "select the 50 km survey area and download missing tiles. "
            f"The command-line alternative is `sdrdsp prop dem-fetch --lat {lat:.3f} "
            f"--lon {lon:.3f} --radius 50k`."
        )
    if step <= 0 or 360 % step:
        raise PanelError("step must divide 360")
    ground = float(dem.height(lat, lon, missing=np.nan)[0])
    if not math.isfinite(ground):
        raise PanelError(
            "The terrain tile has no ground height at the antenna. Check the position "
            "and use an elevation tile covering that point."
        )
    az = np.arange(0, 360, 2.0)
    per = len(az) * step // 360 if step >= 2 else 1
    out = {}
    for agl in agls:
        _, ang = terrain.horizon(dem, (lat, lon, agl), az)
        if step >= 2:
            sky = ang.reshape(360 // step, per).max(axis=1)
        else:
            sky = np.interp(np.arange(0, 360, step), az, ang)
        out[f"{agl:g}"] = [round(float(v), 3) for v in sky]
    return {
        "ground_m": round(ground, 1),
        "step_deg": step,
        "skylines": out,
        "dem_dir": str(folder),
        "missing_tiles": len(dem.missing_tiles),
        "available_tiles": len(dem.available_tiles),
        "has_voids": dem.has_voids,
    }


def _reception_dem(a):
    """The terrain for the 3D reception map: local tiles, or the made-up
    landscape moved under the box (--demo)."""
    from .propagation import dem as dems
    from .propagation.cli import dem_dir

    if a.demo:
        land = dems.demo_landscape()
        try:
            home = [float(v) for v in a.demo_at.split(",")] if a.demo_at else [a.lat, a.lon]
            lat, lon = home
        except ValueError:
            raise PanelError("--demo-at wants lat,lon") from None
        return dems.SyntheticDEM(lambda la, lo: land.fn(la - lat + 46.5, lo - lon + 7.0)), None
    folder = Path(a.dem) if a.dem else dem_dir()
    return dems.WideDEM(folder, a.lat, a.lon), folder


def _reception_radius(folder, lat: float, lon: float) -> float:
    """How far (m) the terrain around a place is worth reading."""
    from .propagation import sight, tiles

    if folder is None or tiles.wide_ready(folder, lat, lon):
        return float(tiles.WIDE_M)
    return sight.RADIUS_M


def _reception_need_ground(dem, folder, lat: float, lon: float) -> None:
    from .propagation.cli import box_tiles_out_of_reach

    if folder is None:
        return
    if dem.path_for(math.floor(lat), math.floor(lon) if lon != 180 else -180) is None:
        if box_tiles_out_of_reach(folder):
            raise PanelError(
                "The terrain tiles of this box belong to its service. Run the same command with sudo."
            )
        raise PanelError(
            "No terrain tiles for this place. Open Spectrum & RF → RF map → Terrain tiles, "
            "select the 50 km survey area and download the missing tiles."
        )
    if not math.isfinite(float(dem.height(lat, lon, missing=np.nan)[0])):
        raise PanelError("The terrain tile has no ground height at the antenna.")


def reception(a) -> dict:
    """The terrain side of sdrbox's 3D reception map (sdrbox/reception.py)."""
    from .propagation import sight

    if not (-89 <= a.lat <= 89 and -180 <= a.lon <= 180):
        raise PanelError("the position must be a latitude up to 89 and a longitude up to 180")
    dem, folder = _reception_dem(a)
    if a.what == "reception-heights":
        try:
            points = [
                (float(la), float(lo))
                for la, lo in (p.split(",") for p in str(a.points).split(";") if p.strip())
            ]
        except ValueError:
            raise PanelError("--points wants lat,lon;lat,lon") from None
        return {"heights": sight.heights(dem, points)}
    _reception_need_ground(dem, folder, a.lat, a.lon)
    if a.what == "reception-spots":
        found = sight.spots(dem, a.lat, a.lon, a.within * 1000, a.agl, a.alt, a.count)
        out = {
            "spots": [
                {
                    "lat": round(s["lat"], 5),
                    "lon": round(s["lon"], 5),
                    "ground_m": round(s["sweep"].h0 - a.agl, 1),
                    "sight": sight.sight_lines(dem, s["sweep"].site, sweep=s["sweep"]),
                    "cover": sight.cover(dem, s["sweep"], 81),
                }
                for s in found
            ]
        }
    elif a.what == "reception-path":
        try:
            bands = [parse_hz(f) for f in str(a.bands or "").split(",") if f.strip()]
        except ValueError:
            raise PanelError("--bands wants frequencies, e.g. 145M,435M") from None
        if not 0 <= a.to_agl <= 1000 or len(bands) > 12:
            raise PanelError("--to-agl wants up to 1000 m, --bands up to 12 frequencies")
        out = sight.path_report(
            dem, (a.lat, a.lon, a.agl), (a.to_lat, a.to_lon), a.to_alt, parse_hz(a.freq),
            agl=a.to_agl, bands=bands,
        )  # fmt: skip
    elif a.what == "reception-land":
        from .propagation import land

        radius = _reception_radius(folder, a.lat, a.lon)
        out = land.around(dem, (a.lat, a.lon, a.agl), radius, a.other, not a.no_heights)
        out["far_missing"] = len(getattr(dem, "far_missing", ()))
    elif a.what == "reception-fixed":
        from .rfmap import fixed

        try:
            points = [
                tuple(float(v) for v in p.split(","))
                for p in str(a.points or "").split(";")
                if p.strip()
            ]
        except ValueError:
            points = [()]
        if len(points) > 600 or not all(
            len(p) == 4 and abs(p[0]) <= 90 and abs(p[1]) <= 180 and 1e6 <= p[2] <= 1e11
            and 0 <= p[3] <= 1000
            for p in points
        ):  # fmt: skip
            raise PanelError("--points wants up to 600 of lat,lon,Hz,metres;...")
        store = Path(a.folder) if a.folder else None
        if a.folder == "default":
            from .context.store import default_dir

            store = default_dir() / "rfmap"
        out = fixed.around(dem, (a.lat, a.lon, a.agl), store, a.within, points)
    else:
        try:
            agls = sorted({float(v) for v in str(a.agl).split(",") if v.strip()})
        except ValueError:
            raise PanelError("--agl wants metres, e.g. 5,10") from None
        if not 1 <= len(agls) <= 8 or not all(0 <= v <= 1000 for v in agls):
            raise PanelError("--agl wants 1 to 8 heights up to 1000 m")
        if not 9 <= a.cells <= 161:
            raise PanelError("--cells must be 9 to 161")
        far = _reception_radius(folder, a.lat, a.lon)
        rays = sight.Rays(dem, a.lat, a.lon, far=far)
        sweeps = {f"{v:g}": sight.Sweep(dem, (a.lat, a.lon, v), rays=rays) for v in agls}
        out = {
            "ground_m": round(float(np.asarray(dem.height(a.lat, a.lon)).reshape(-1)[0]), 1),
            "radius_km": sight.RADIUS_M / 1000,
            "sight_km": far / 1000,
            "sight": {h: sight.sight_lines(dem, w.site, sweep=w) for h, w in sweeps.items()},
            "relief": sight.relief(dem, a.lat, a.lon, sight.RADIUS_M, a.cells),
            "cover": {h: sight.cover(dem, w, a.cells) for h, w in sweeps.items()},
        }
    out["dem_dir"] = None if folder is None else str(folder)
    out["missing_tiles"] = len(getattr(dem, "missing_tiles", ()))
    out["available_tiles"] = len(getattr(dem, "available_tiles", ()))
    out["has_voids"] = bool(getattr(dem, "has_voids", False))
    return out


def pocsag_file(path: str, freq: str | None, baud: str, max_seconds: float) -> dict:
    from .gadgets import pocsag
    from .gadgets.common import GadgetError

    started = time.time()
    bauds = pocsag.BAUDS if baud == "auto" else (int(baud),)
    try:
        res = pocsag.decode_file(
            path, parse_hz(freq) if freq else None, bauds, max(1.0, min(max_seconds, 3600.0))
        )
    except (GadgetError, OSError, ValueError, KeyError) as exc:
        raise PanelError(str(exc)) from None
    return {**res, "input": path, "took_s": round(time.time() - started, 2)}


PAGER_DECODERS = ("pocsag", "flex", "selcall")


def pagers_file(
    path: str, freq: str | None, baud: str, max_seconds: float, decoders: list[str]
) -> dict:
    """POCSAG, FLEX and/or 5-tone in one recording: one list of pages, oldest
    first, each with ric (POCSAG RIC, FLEX capcode or 5-tone number),
    protocol, kind and text."""
    from .gadgets import flex, selcall
    from .gadgets.common import GadgetError

    bad = [d for d in decoders if d not in PAGER_DECODERS]
    if bad or not decoders:
        raise PanelError(f"decoders: some of {', '.join(PAGER_DECODERS)}")
    started = time.time()
    hz = parse_hz(freq) if freq else None
    limit = max(1.0, min(max_seconds, 3600.0))
    pages: list[dict] = []
    out: dict = {}
    try:
        if "pocsag" in decoders:
            res = pocsag_file(path, freq, baud, limit)
            pages += [p | {"kind": p.get("kind") or ""} for p in res["pages"]]
            out = res
        if "flex" in decoders:
            res = flex.decode_file(path, hz, limit)
            pages += [p | {"ric": p.get("capcode", "")} for p in res["pages"]]
            out = out or res
        if "selcall" in decoders:
            res = selcall.decode_file(path, hz, None, limit)
            pages += [
                {"time": c["time"], "protocol": c["protocol"], "ric": c["address"],
                 "kind": f"5-tone ({c['tones']})", "text": ""}
                for c in res["calls"]
            ]  # fmt: skip
            out = out or res
    except (GadgetError, OSError, ValueError, KeyError) as exc:
        raise PanelError(str(exc)) from None
    return {
        "frequency": out.get("frequency"),
        "seconds": out.get("seconds"),
        "truncated": bool(out.get("truncated")),
        "decoders": list(decoders),
        "pages": sorted(pages, key=lambda p: p["time"]),
        "input": path,
        "took_s": round(time.time() - started, 2),
    }


def pocsag_demo(rate: int = 48000, seed: int = 7) -> dict:
    """Pages made here, sent through noise at every speed, read back: proof
    the decoder works on this box without a radio or a pager."""
    from .gadgets import pocsag

    started = time.time()
    rng = np.random.default_rng(seed)
    parts = [np.zeros(int(rate * 0.5), np.complex64)]
    for ric, kind, text, baud in DEMO_PAGES:
        parts += [pocsag.page_iq(ric, text, kind, baud, rate), np.zeros(rate, np.complex64)]
    iq = np.concatenate(parts)
    iq = iq + 0.08 * (rng.standard_normal(iq.size) + 1j * rng.standard_normal(iq.size))
    pages = pocsag.decode_auto(iq.astype(np.complex64), rate)
    sent = [
        {"ric": ric, "kind": kind, "text": text, "baud": baud}
        for ric, kind, text, baud in DEMO_PAGES
    ]
    got = {(p["ric"], p["kind"], p["text"], p["baud"]) for p in pages}
    return {
        "sent": sent,
        "pages": pages,
        "ok": all((s["ric"], s["kind"], s["text"], s["baud"]) in got for s in sent),
        "seconds": round(iq.size / rate, 2),
        "took_s": round(time.time() - started, 2),
    }


def _opts(pairs) -> dict:
    out = {}
    for p in pairs or []:
        k, sep, v = p.partition("=")
        if not sep:
            raise SystemExit(f"--set wants KEY=VALUE, got {p!r}")
        out[k.strip()] = v.strip()
    return out


def _metres(v: str) -> float:
    v = str(v).strip().lower()
    return float(v[:-1]) * 1000 if v.endswith("k") else float(v)


def main(argv: list[str] | None = None) -> int:
    from .bearing_config import add_configure

    p = argparse.ArgumentParser(prog="python3 -m sdrdsp.panel", description=__doc__)
    sub = p.add_subparsers(dest="what", required=True)
    add_configure(sub)
    q = sub.add_parser("catalogue")
    q.add_argument("--country", help="ISO code, or ITU1 to ITU3, whose frequencies count")
    sub.add_parser("rfmap-hearham")
    sub.add_parser("rfmap-oevsv")
    place = sub.add_parser("rfmap-place")
    place.add_argument("--name", required=True, help="asked of OpenStreetMap's Nominatim")
    d = sub.add_parser("demo")
    d.add_argument("name")
    d.add_argument("--seed", type=int, default=1)
    r = sub.add_parser("run")
    r.add_argument("name")
    r.add_argument("input")
    r.add_argument("--set", action="append", metavar="KEY=VALUE")
    m = sub.add_parser("rfmap")
    m.add_argument("--freq", default="145M")
    m.add_argument("--lat", type=float)
    m.add_argument("--lon", type=float)
    m.add_argument("--radius", default="15k")
    m.add_argument("--cells", type=int, default=61)
    m.add_argument("--count", type=int, default=5)
    m.add_argument("--min-sep", type=float, default=2000.0)
    m.add_argument("--dir", help="RF map store (default <context store>/rfmap)")
    m.add_argument("--demo", action="store_true", help="the made-up demo scene")
    m.add_argument("--terrain", action="store_true", help="shadow transmitters with the DEM")
    m.add_argument("--elevation", action="store_true", help="sample local elevation tiles")
    m.add_argument("--dem", help="terrain tiles folder")
    tile = sub.add_parser("rfmap-terrain")
    tile.add_argument("action", choices=("status", "fetch", "clear"))
    tile.add_argument("--lat", type=float, required=True)
    tile.add_argument("--lon", type=float, required=True)
    tile.add_argument("--radius", required=True)
    for name in ("rfmap-data", "rfmap-fetch", "rfmap-query"):
        q = sub.add_parser(name)
        q.add_argument("--lat", type=float)
        q.add_argument("--lon", type=float)
        q.add_argument("--radius", default="15k")
        q.add_argument("--dir", help="RF map store (default <context store>/rfmap)")
    for name in ("rfmap-wifi-count", "rfmap-wigle"):
        q = sub.add_parser(name)
        q.add_argument("--lat", type=float, required=True)
        q.add_argument("--lon", type=float, required=True)
        if name == "rfmap-wigle":  # $WIGLE_API_NAME and $WIGLE_API_TOKEN, never arguments
            q.add_argument("--radius", default="15k")
            q.add_argument("--tiles", type=int, default=5)
        else:
            q.add_argument("--count", type=int, required=True)
        q.add_argument("--dir", help="RF map store (default <context store>/rfmap)")
    q = sub.add_parser("rfmap-import")
    q.add_argument("kind")
    q.add_argument("input")
    q.add_argument("--replace", action="store_true")
    q.add_argument("--dir", help="RF map store (default <context store>/rfmap)")
    q = sub.add_parser("rfmap-point")
    q.add_argument("json", help="one point or a list, as JSON (rfmap.measured.clean)")
    q.add_argument("--dir", help="RF map store (default <context store>/rfmap)")
    q = sub.add_parser("rfmap-points")
    q.add_argument("--dir", help="RF map store (default <context store>/rfmap)")
    for name in ("rfmap-forget", "rfmap-register"):
        q = sub.add_parser(name)
        q.add_argument("name")
        q.add_argument("--dir", help="RF map store (default <context store>/rfmap)")
    h = sub.add_parser("hamwx")
    h.add_argument("--lat", type=float, required=True)
    h.add_argument("--lon", type=float, required=True)
    h.add_argument("--cache", help="space weather cache folder")
    h.add_argument("--offline", action="store_true", help="cache only, fetch nothing")
    h.add_argument("--force", action="store_true", help="fetch every source now")
    h.add_argument(
        "--coarse",
        type=float,
        default=0.0,
        help="ask for the weather with a place rounded to these degrees (a station that moves)",
    )
    h.add_argument("--from-dir", help="saved responses instead of the network")
    h.add_argument("--observatory", help="magnetic observatory code (default: nearest)")
    h.add_argument("--country", help="ISO code whose amateur bands the outlook covers")
    h.add_argument("--class", dest="licence_class", help="licence class of the station, e.g. HB3")
    h.add_argument("--callsign", help="the call, which shows the class in some countries")
    h.add_argument(
        "--stands-here",
        action="store_true",
        help="the station is at --lat/--lon: abroad, only what both countries allow",
    )
    c = sub.add_parser("country")
    c.add_argument("--lat", type=float)
    c.add_argument("--lon", type=float)
    c.add_argument("--licence", help="e.g. CH-HB9 (default: the TX band file's)")
    c.add_argument("--to", help="ISO code of a country to compare with")
    c.add_argument("--gps", action="store_true", help="compare --lat/--lon with the last GPS fix")
    c.add_argument("--where", action="store_true", help="only the country at --lat/--lon")
    g = sub.add_parser("pocsag")
    g.add_argument("input")
    g.add_argument("--freq", help="pager channel, if not the recording's centre")
    g.add_argument("--baud", default="auto", choices=["auto", "512", "1200", "2400"])
    g.add_argument("--max-seconds", type=float, default=3600.0)
    sub.add_parser("pocsag-demo")
    g = sub.add_parser("pagers")
    g.add_argument("input")
    g.add_argument("--freq", help="pager channel, if not the recording's centre")
    g.add_argument("--baud", default="auto", choices=["auto", "512", "1200", "2400"])
    g.add_argument("--max-seconds", type=float, default=3600.0)
    g.add_argument("--decoders", default="pocsag", help="comma separated: pocsag,flex,selcall")
    dm = sub.add_parser("dmr-scan")
    dm.add_argument("input")
    dm.add_argument("--freq")
    dn = sub.add_parser("dmr-networks")
    dn.add_argument("input")
    dn.add_argument("--max", type=int, default=32)
    sub.add_parser("dmr-demo").add_argument("--networks", action="store_true")
    sub.add_parser("calls").add_argument("args", nargs=argparse.REMAINDER)
    t = sub.add_parser("tetra-scan")
    t.add_argument("input")
    t.add_argument("--max", type=int, default=16)
    sub.add_parser("tetra-demo")
    tp = sub.add_parser("tetrapol-scan")
    tp.add_argument("input")
    tp.add_argument("--max", type=int, default=24)
    sub.add_parser("tetrapol-demo")
    z = sub.add_parser("horizon")
    z.add_argument("--lat", type=float, required=True)
    z.add_argument("--lon", type=float, required=True)
    z.add_argument("--agl", default="10", help="antenna heights above ground, comma separated (m)")
    z.add_argument("--step", type=int, default=10, help="sector width (degrees)")
    z.add_argument("--dem", help="terrain tiles folder")
    for name in ("reception-site", "reception-heights", "reception-path", "reception-spots",
                 "reception-land", "reception-fixed"):  # fmt: skip
        q = sub.add_parser(name)
        q.add_argument("--lat", type=float, required=True)
        q.add_argument("--lon", type=float, required=True)
        q.add_argument("--dem", help="terrain tiles folder")
        q.add_argument("--demo", action="store_true", help="the made-up landscape")
        q.add_argument("--demo-at", help="lat,lon it is moved to (default: --lat, --lon)")
        if name == "reception-site":
            q.add_argument("--agl", default="10", help="antenna heights (m), comma separated")
            q.add_argument("--cells", type=int, default=81, help="relief grid cells per side")
        elif name == "reception-land":
            q.add_argument("--agl", type=float, default=10.0, help="antenna height (m)")
            q.add_argument("--other", type=float, default=10.0, help="the other antenna's (m)")
            q.add_argument("--no-heights", action="store_true", help="only the ways")
        elif name == "reception-fixed":
            q.add_argument("--agl", type=float, default=10.0, help="antenna height (m)")
            q.add_argument(
                "--folder", help="the RF map's store of registers and repeater lists, or `default`"
            )
            q.add_argument("--within", type=float, default=200.0, help="how far around (km)")
            q.add_argument("--points", help="more transmitters: lat,lon,Hz,mast in m;...")
        elif name == "reception-heights":
            q.add_argument("--points", required=True, help="lat,lon;lat,lon;...")
        elif name == "reception-spots":
            q.add_argument("--agl", type=float, default=10.0, help="antenna height (m)")
            q.add_argument("--within", type=float, default=5.0, help="search radius (km)")
            q.add_argument(
                "--alt", type=float, required=True, help="aircraft height (m, sea level)"
            )
            q.add_argument("--count", type=int, default=8, help="places to return")
        else:
            q.add_argument("--agl", type=float, default=10.0)
            q.add_argument("--to-lat", type=float, required=True)
            q.add_argument("--to-lon", type=float, required=True)
            q.add_argument("--to-alt", type=float, help="metres above sea level (default: ground)")
            q.add_argument("--to-agl", type=float, default=2.0, help="without --to-alt (m)")
            q.add_argument("--freq", required=True)
            q.add_argument(
                "--bands", help="also the loss along the ground at these, e.g. 145M,435M"
            )
    a = p.parse_args(argv)
    try:
        out = _answer(a)
    except (PanelError, ValueError) as exc:
        json.dump({"error": str(exc)}, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
        return 1
    json.dump(out, sys.stdout, ensure_ascii=False, default=float)
    sys.stdout.write("\n")
    return 0


def _answer(a) -> dict:
    if a.what == "configure":
        from .bearing_config import configure

        return configure(a)
    if a.what == "catalogue":
        from .localbands import check

        try:
            out = catalogue(check(a.country))
        except ValueError as exc:
            raise PanelError(f"--country: {exc}") from None
    elif a.what == "demo":
        out = demo(a.name, a.seed)
    elif a.what == "run":
        out = run(a.name, a.input, _opts(a.set))
    elif a.what == "pocsag":
        out = pocsag_file(a.input, a.freq, a.baud, a.max_seconds)
    elif a.what == "pocsag-demo":
        out = pocsag_demo()
    elif a.what == "pagers":
        decoders = [d.strip() for d in str(a.decoders).split(",") if d.strip()]
        out = pagers_file(a.input, a.freq, a.baud, a.max_seconds, decoders)
    elif a.what == "dmr-scan":
        from .dmr.recording import scan as dmr_scan

        out = dmr_scan(a.input, a.freq)
    elif a.what == "dmr-networks":
        from .dmr.networks import survey

        out = survey(a.input, a.max)
    elif a.what == "dmr-demo":
        from .dmr import demo as dmr_demo

        out = dmr_demo.networks_demo() if a.networks else dmr_demo.demo()
    elif a.what == "calls":
        from .calls import cli as calls

        try:
            out = calls.answer(a.args)
        except (OSError, RuntimeError) as exc:
            raise PanelError(str(exc)) from None
    elif a.what == "tetra-scan":
        from .tetra import scan as tetra_scan

        if not 1 <= a.max <= 64:
            raise ValueError("--max must be 1 to 64")
        out = tetra_scan.scan_recording(a.input, a.max)
    elif a.what == "tetra-demo":
        from .tetra.cli import demo as tetra_demo

        out = tetra_demo()
    elif a.what == "tetrapol-scan":
        from .tetrapol import scan as tetrapol_scan

        if not 1 <= a.max <= 64:
            raise ValueError("--max must be 1 to 64")
        out = tetrapol_scan.scan_recording(a.input, a.max)
    elif a.what == "tetrapol-demo":
        from .tetrapol.cli import demo as tetrapol_demo

        out = tetrapol_demo()
    elif a.what == "horizon":
        try:
            agls = [float(v) for v in str(a.agl).split(",") if v.strip()]
        except ValueError:
            raise PanelError("--agl wants metres, e.g. 5,10") from None
        out = horizon(a.lat, a.lon, agls, a.step, a.dem)
    elif a.what.startswith("reception-"):
        out = reception(a)
    elif a.what == "country":
        from .bands import TxNotAllowed
        from .countries.report import here_json, where_json

        try:
            if a.where and None in (a.lat, a.lon):
                raise ValueError("--where needs --lat and --lon")
            if a.where:
                out = where_json(a.lat, a.lon)
            else:
                out = here_json(a.lat, a.lon, a.licence, a.to, a.gps)
        except (TxNotAllowed, ValueError) as exc:
            raise PanelError(str(exc)) from None
    elif a.what == "hamwx":
        from . import spacewx
        from .propagation import countrybands, windows

        a.country = countrybands.licence(a.country, a.licence_class, a.callsign)
        if a.stands_here:
            a.country = countrybands.planning(a.country, a.lat, a.lon)
        try:
            windows.country_bands(a.country)
        except ValueError as exc:
            raise PanelError(f"--country: {exc}") from None
        get = spacewx.fixture_getter(a.from_dir) if a.from_dir else None
        spacewx.COARSE = max(0.0, a.coarse)
        out = spacewx.tidy(
            spacewx.build(
                a.lat,
                a.lon,
                spacewx.default_cache(a.cache),
                a.offline,
                a.force,
                get,
                observatory=spacewx.default_observatory(a.observatory),
                country=a.country,
            )
        )
    elif a.what == "rfmap-terrain":
        from .propagation import tiles
        from .propagation.cli import dem_dir

        try:
            area = (dem_dir(), a.lat, a.lon, _metres(a.radius))
            if a.action == "clear":
                out = tiles.clear(*area)
            else:
                out = tiles.prepare(*area, fetch=a.action == "fetch")
        except OSError:
            raise PanelError(
                "Cannot access the terrain cache. Check storage and permissions."
            ) from None
        except ValueError as exc:
            raise PanelError(str(exc)) from None
    elif a.what == "rfmap-place":
        out = rfmap_place(a)
    elif a.what == "rfmap-hearham":
        from .rfmap import hearham

        out = {"sites": hearham.download()}
    elif a.what == "rfmap-oevsv":
        from .rfmap import oevsv

        out = {"sites": oevsv.download()}
    elif a.what.startswith("rfmap-"):
        out = rfmap_data(a)
    else:
        cells = max(11, min(int(a.cells), 121)) | 1  # odd: the site is the centre cell
        out = rfmap(
            parse_hz(a.freq),
            a.lat,
            a.lon,
            max(1000.0, min(_metres(a.radius), 50_000.0)),
            cells,
            max(1, min(a.count, 20)),
            a.min_sep,
            Path(a.dir) if a.dir else None,
            a.demo,
            a.terrain,
            a.dem,
            a.elevation,
        )
    return out


if __name__ == "__main__":
    raise SystemExit(main())
