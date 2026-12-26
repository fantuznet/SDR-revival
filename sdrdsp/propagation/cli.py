"""`sdrdsp prop`: terrain, path loss, ducting and TX windows.

python3 -m sdrdsp prop demo                                  # made-up landscape, self-checked
python3 -m sdrdsp prop dem-fetch --lat 46.5 --lon 7.0        # Copernicus GLO-30 tile(s)
python3 -m sdrdsp prop profile 46.5,7.0,10 46.6,7.3,15 --freq 145M --svg path.svg
python3 -m sdrdsp prop horizon --lat 46.5 --lon 7.0 --agl 10
python3 -m sdrdsp prop viewshed --lat 46.5 --lon 7.0 --radius 20k --tif cover.tif
python3 -m sdrdsp prop reflectors 46.5,7.0,10 46.6,7.3,15 --freq 145M
python3 -m sdrdsp prop tropo                                  # ducting forecast (context store)
python3 -m sdrdsp prop windows --hours 48                     # when each ham band is likely open
python3 -m sdrdsp prop windows --country US                   # with the bands of that country

Positions are lat,lon[,metres above ground]. Terrain comes from
$SDRDSP_DEM (default /var/lib/sdrbox/dem or ~/.cache/sdrdsp/dem); add
--fetch to download missing tiles, or --demo-terrain for the made-up one.
"""

from __future__ import annotations

import json
import math
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from .. import site
from ..boxpaths import native
from ..inventions._common import rounded
from ..units import parse_hz
from . import countrybands, loss, terrain, tropo, windows
from . import dem as demmod


def _print(obj) -> None:
    print(json.dumps(rounded(obj), indent=2, ensure_ascii=False))


def dem_dir() -> Path:
    env = os.environ.get("SDRDSP_DEM")
    if env:
        return Path(env)
    box = native("/var/lib/sdrbox") / "dem"
    if box.parent.is_dir() and os.access(box.parent, os.W_OK):
        return box
    return own_cache()


def own_cache() -> Path:
    return Path.home() / ".cache" / "sdrdsp" / "dem"


def box_tiles_out_of_reach(folder: Path) -> bool:
    """The box has terrain, but this user cannot use it, so dem_dir chose their own cache."""
    box = native("/var/lib/sdrbox") / "dem"
    try:
        there = (box / demmod.MANAGED).is_dir() or any(box.glob("*.tif"))
    except OSError:
        return False
    return there and folder == own_cache() and not os.access(box.parent, os.W_OK)


def _dem(args):
    if getattr(args, "demo_terrain", False):
        return demmod.demo_landscape()
    return demmod.DEM(args.dem or dem_dir(), fetch=args.fetch, res=args.res)


def parse_point(s: str, agl: float = 10.0) -> tuple[float, float, float]:
    parts = [float(p) for p in s.replace(";", ",").split(",")]
    if len(parts) not in (2, 3):
        raise ValueError(f"position {s!r}: want lat,lon[,agl]")
    return parts[0], parts[1], parts[2] if len(parts) == 3 else agl


def _parse_m(v: str) -> float:
    v = v.strip().lower()
    return float(v[:-1]) * 1000 if v.endswith("k") else float(v)


def profile_svg(
    p: terrain.Profile, freq: float, k: float, result: loss.Loss, title: str = ""
) -> str:
    """Side view: terrain with Earth bulge, the ray, the first Fresnel zone, diffraction edges."""
    w, h, pad = 900, 340, 50
    obst = p.obstacles(k)
    ray = p.ray()
    f1 = terrain.fresnel_radius(p.d, p.length - p.d, freq)
    lo = float(min(obst.min(), (ray - f1).min())) - 20
    hi = float(max(obst.max(), (ray + f1).max())) + 20

    def X(d):
        return pad + (w - 2 * pad) * d / max(p.length, 1)

    def Y(z):
        return h - pad - (h - 2 * pad) * (z - lo) / max(hi - lo, 1)

    ground = " ".join(f"{X(d):.1f},{Y(z):.1f}" for d, z in zip(p.d, obst, strict=True))
    upper = " ".join(f"{X(d):.1f},{Y(z):.1f}" for d, z in zip(p.d, ray + f1, strict=True))
    lower = " ".join(
        f"{X(d):.1f},{Y(z):.1f}" for d, z in zip(p.d[::-1], (ray - f1)[::-1], strict=True)
    )
    edges = "".join(
        f'<circle cx="{X(e.at_m):.1f}" cy="{Y(obst[int(e.at_m / max(p.length, 1) * (len(p.d) - 1))]):.1f}" r="4" fill="#c0392b"/>'
        for e in result.edges
    )
    label = (
        f"{p.length / 1000:.1f} km, {freq / 1e6:.1f} MHz: loss {result.total_db:.1f} dB "
        f"(free space {result.free_space_db:.1f}, diffraction {result.diffraction_db:.1f}); {result.mode}"
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" font-family="sans-serif" font-size="13">'
        f'<rect width="{w}" height="{h}" fill="#fff"/>'
        f'<polygon points="{X(0):.1f},{h - pad} {ground} {X(p.length):.1f},{h - pad}" fill="#b7a07a" stroke="#7a6a4f"/>'
        f'<polygon points="{upper} {lower}" fill="#3498db" fill-opacity="0.15" stroke="#3498db" stroke-dasharray="4 3"/>'
        f'<line x1="{X(0):.1f}" y1="{Y(p.ha):.1f}" x2="{X(p.length):.1f}" y2="{Y(p.hb):.1f}" stroke="#2c3e50" stroke-width="2"/>'
        f"{edges}"
        f'<text x="{pad}" y="24">{title}</text><text x="{pad}" y="{h - 14}">{label}</text>'
        f'<text x="{pad - 6}" y="{Y(hi - 20):.1f}" text-anchor="end">{hi - 20:.0f} m</text>'
        f'<text x="{pad - 6}" y="{Y(lo + 20):.1f}" text-anchor="end">{lo + 20:.0f} m</text>'
        "</svg>"
    )


def demo(seed: int = 1) -> dict:
    """Paths across the made-up landscape: open valley, behind the ridge, reflections, ducting."""
    del seed  # deterministic
    d = demmod.demo_landscape()
    a = (46.5, 7.0, 10.0)
    valley = terrain.profile(d, a, (46.52, 7.02, 30.0))
    ridge = terrain.profile(d, a, (46.5, 7.25, 10.0))
    lv = loss.path_loss(valley, 145e6)
    lr = loss.path_loss(ridge, 145e6)
    lr70 = loss.path_loss(ridge, 435e6)
    _, _, vis = terrain.viewshed(d, a, radius=15_000, cells=41)
    _az, hz = terrain.horizon(d, a, radius=30_000)
    refl = loss.reflectors(d, a, (46.53, 7.05, 10.0), 145e6, radius=12_000, cells=41)
    rows = tropo.from_open_meteo(_demo_weather())
    ducting = [r for r in rows if r["state"] == "ducting"]
    east = float(hz[round(90 / 5)])
    west = float(hz[round(270 / 5)])
    return {
        "valley_loss_db": lv.total_db,
        "valley_mode": lv.mode,
        "ridge_loss_db": lr.total_db,
        "ridge_diffraction_db": lr.diffraction_db,
        "ridge_70cm_extra_db": lr70.diffraction_db - lr.diffraction_db,
        "visible_fraction": float(vis.mean()),
        "horizon_east_deg": east,
        "horizon_west_deg": west,
        "reflectors": len(refl),
        "strongest_echo_delay_us": refl[0].excess_delay_us if refl else None,
        "ducting_hours": len(ducting),
        "ok": bool(
            lv.mode == "line of sight"
            and lr.diffraction_db > 20
            and lr70.diffraction_db > lr.diffraction_db
            and east > 3 > west
            and 0.05 < vis.mean() < 0.95
            and refl
            and ducting
        ),
    }


def _demo_weather() -> dict:
    """Two hours of a made-up sounding: the second with a dry, warm layer over moist air."""
    hours = ["2026-01-01T00:00", "2026-01-01T01:00"]
    levels = {950: 540, 925: 760, 900: 990, 850: 1460}
    hourly = {
        "time": hours,
        "surface_pressure": [957.5, 957.5],
        "temperature_2m": [2.0, -2.0],
        "relative_humidity_2m": [75, 97],
    }
    for p, z in levels.items():
        lapse = 2 - 6.5 * (z - 470) / 1000
        inv = 600 < z < 1100
        hourly[f"geopotential_height_{p}hPa"] = [z, z]
        hourly[f"temperature_{p}hPa"] = [lapse, lapse + (13 if inv else -4)]
        hourly[f"relative_humidity_{p}hPa"] = [70, 5 if inv else 97]
    return {"elevation": 470.0, "hourly": hourly}


def _conditions(args) -> windows.Conditions:
    from ..context.store import Store, latest_ionosonde

    store = Store(args.context)
    cond = windows.Conditions()
    recs = store.records()
    f107 = [r for r in recs if r["kind"] == "f107"]
    if f107:
        cond.f107 = f107[-1]["value"]
    if args.f107:
        cond.f107 = args.f107
    cond.kp = sorted(
        (windows._parse_time(r["t"]), r["value"])
        for r in recs
        if r["kind"] in ("kp", "kp_forecast")
    )
    if args.kp is not None:
        cond.kp = [(datetime(1970, 1, 1, tzinfo=UTC), args.kp)]
    cond.xray = sorted(
        (windows._parse_time(r["t"]), r["value"]) for r in recs if r["kind"] == "xray"
    )
    raw = store.raw("weather")
    if raw:
        cond.tropo = tropo.from_open_meteo(raw)
    if args.use_ionosonde and (iono := latest_ionosonde(recs)):
        cond.fof2 = iono["fof2"]
    return cond


def cmd_prop(args) -> int:
    a = args.action
    if a == "demo":
        res = demo()
        _print(res)
        return 0 if res["ok"] else 1
    if a == "dem-fetch":
        lat, lon = site.resolve(args.lat, args.lon)
        try:
            radius = _parse_m(args.radius or "0")
        except ValueError:
            print("--radius expects metres or a distance such as 50k", file=sys.stderr)
            return 2
        if not math.isfinite(radius) or radius < 0 or abs(lat) + radius / 111_200 >= 90:
            print("need a non-negative radius that stays clear of the poles", file=sys.stderr)
            return 2
        # Cover the same bounds as a viewshed, including partial one-degree tiles.
        latitudes, longitudes = terrain.grid_around(lat, lon, radius, 2)
        d = demmod.DEM(args.dem or dem_dir(), fetch=True, res=args.res)
        got = []
        for la in range(math.floor(latitudes.min()), math.floor(latitudes.max()) + 1):
            for col in range(math.floor(longitudes.min()), math.floor(longitudes.max()) + 1):
                lo = (col + 180) % 360 - 180
                p = d.path_for(la, lo)
                if p is None:
                    try:
                        p = d.download(la, lo)
                    except OSError as exc:
                        print(f"{la},{lo}: {exc}", file=sys.stderr)
                        continue
                got.append(str(p))
        _print({"tiles": got})
        return 0 if got else 1
    if a in ("profile", "reflectors"):
        if len(args.points) != 2:
            print(f"{a} needs two positions: lat,lon[,agl] lat,lon[,agl]", file=sys.stderr)
            return 2
        pa, pb = parse_point(args.points[0], args.agl), parse_point(args.points[1], args.agl)
        freq = parse_hz(args.freq)
        d = _dem(args)
        if a == "reflectors":
            refl = loss.reflectors(d, pa, pb, freq, _parse_m(args.radius or "15k"), args.cells)
            _print({"reflectors": [r.__dict__ for r in refl]})
            return 0
        p = terrain.profile(d, pa, pb, args.step)
        res = loss.path_loss(p, freq, args.k, args.time_pct)
        c = terrain.clearance(p, freq, args.k)
        out = {
            "distance_km": p.length / 1000,
            "bearing_deg": terrain.bearing_deg(pa[0], pa[1], pb[0], pb[1]),
            "antenna_heights_asl_m": [p.ha, p.hb],
            "line_of_sight": c.line_of_sight,
            "worst_clearance_m": c.worst_m,
            "fresnel_ratio": c.fresnel_ratio,
            "loss_db": res.total_db,
            "free_space_db": res.free_space_db,
            "diffraction_db": res.diffraction_db,
            "troposcatter_db": res.troposcatter_db,
            "mode": res.mode,
            "edges": [e.__dict__ for e in res.edges],
            "k": args.k,
        }
        if args.svg:
            Path(args.svg).write_text(profile_svg(p, freq, args.k, res))
            out["svg"] = args.svg
        _print(out)
        return 0
    if a == "horizon":
        lat, lon = site.resolve(args.lat, args.lon)
        az, hz = terrain.horizon(
            _dem(args), (lat, lon, args.agl), radius=_parse_m(args.radius or "50k")
        )
        _print({"azimuth_deg": az.tolist(), "elevation_deg": hz.tolist()})
        return 0
    if a == "viewshed":
        lat, lon = site.resolve(args.lat, args.lon)
        radius = _parse_m(args.radius or "20k")
        LA, LO, vis = terrain.viewshed(
            _dem(args), (lat, lon, args.agl), args.target_agl, radius, args.cells
        )
        out = {"visible_fraction": float(vis.mean()), "cells": args.cells, "radius_m": radius}
        if args.tif:
            demmod.write_grid_geotiff(args.tif, vis, LA, LO)
            out["tif"] = args.tif
        _print(out)
        return 0
    if a == "tropo":
        from ..context.store import Store

        raw = (
            json.loads(Path(args.points[0]).read_text())
            if args.points
            else Store(args.context).raw("weather")
        )
        if not raw:
            print(
                "no weather data: run `sdrdsp context fetch --source weather` or pass a file",
                file=sys.stderr,
            )
            return 2
        _print(tropo.from_open_meteo(raw))
        return 0
    # windows
    lat, lon = site.resolve(args.lat, args.lon)
    start = windows._parse_time(args.start) if args.start else datetime.now(UTC)
    try:
        if chosen := getattr(args, "country", None):
            countrybands.check(chosen)
        here = windows.country_bands(chosen or countrybands.planning(site.licence(), lat, lon))
    except ValueError as exc:
        print(f"--country: {exc}", file=sys.stderr)
        return 2
    rows = windows.plan(lat, lon, start, args.hours, _conditions(args), here.bands)
    for note in here.notes:
        print(f"note: {note}", file=sys.stderr)
    if here.classes:
        print(f"Bands of {' and '.join(here.names)}, {here.classes}", file=sys.stderr)
    if args.all:
        _print([w.__dict__ | {"time": w.time.isoformat()} for w in rows])
    else:
        # Not rounded: 5.3515 MHz is an edge, 5.351 is not.
        edges = {b.name: b.edges_mhz for b in here.bands}
        best = rounded(windows.best(rows, args.min_score))
        res = {"advice_only": True, **here.as_dict(), "bands_mhz": edges, "best": best}
        print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def _entry(args) -> None:
    rc = cmd_prop(args)
    if rc:
        raise SystemExit(rc)


def add_parser(sub) -> None:
    p = sub.add_parser("prop", help="terrain, path loss, ducting, TX windows (docs/propagation.md)")
    p.add_argument(
        "action",
        choices=[
            "demo",
            "dem-fetch",
            "profile",
            "horizon",
            "viewshed",
            "reflectors",
            "tropo",
            "windows",
        ],
    )
    p.add_argument(
        "points",
        nargs="*",
        help="lat,lon[,agl] positions (profile, reflectors) or a weather file (tropo)",
    )
    site.add_arguments(p)
    p.add_argument("--freq", default="145M")
    p.add_argument("--agl", type=float, default=10.0, help="antenna height above ground (m)")
    p.add_argument("--target-agl", type=float, default=2.0, help="viewshed: height of the far end")
    p.add_argument("--dem", help="terrain tiles folder (default $SDRDSP_DEM)")
    p.add_argument("--fetch", action="store_true", help="download missing Copernicus tiles")
    p.add_argument(
        "--res", type=int, default=30, choices=[30, 90], help="Copernicus resolution (m)"
    )
    p.add_argument("--demo-terrain", action="store_true", help="use the made-up landscape")
    p.add_argument("--k", type=float, default=4 / 3, help="effective Earth radius factor")
    p.add_argument("--time-pct", type=float, default=50.0, help="troposcatter time percentage")
    p.add_argument("--step", type=float, default=30.0, help="profile sample spacing (m)")
    p.add_argument("--radius", help="metres, or e.g. 20k")
    p.add_argument("--cells", type=int, default=81)
    p.add_argument("--svg", help="profile: write a side view")
    p.add_argument("--tif", help="viewshed: write a GeoTIFF")
    p.add_argument("--context", help="context store folder (windows, tropo)")
    p.add_argument("--country", metavar="CODE", help=f"windows: {site.COUNTRY_HELP}")
    p.add_argument("--hours", type=int, default=48)
    p.add_argument("--start", help="windows: ISO start time (default now)")
    p.add_argument("--f107", type=float, help="windows: override solar flux")
    p.add_argument("--kp", type=float, help="windows: override Kp")
    p.add_argument("--use-ionosonde", action="store_true", help="windows: nearest measured foF2")
    p.add_argument("--min-score", type=float, default=0.5)
    p.add_argument("--all", action="store_true", help="windows: every hour and band")
    p.set_defaults(fn=_entry)
