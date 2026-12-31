"""`sdrdsp rfmap`: where is it quiet? Noise estimates from open data, and site suggestions.

python3 -m sdrdsp rfmap demo                                   # made-up town, self-checked
python3 -m sdrdsp rfmap fetch --radius 15k                     # OpenStreetMap via Overpass, kept per area
python3 -m sdrdsp rfmap query --lat 46.5 --lon 7 > area.overpassql   # offline box: run it elsewhere
python3 -m sdrdsp rfmap import overpass area.json              # ... and import the answer
python3 -m sdrdsp rfmap data                                   # what is kept; rfmap forget AREA
python3 -m sdrdsp rfmap register ch-broadcast                  # Swiss radio and TV transmitters (OFCOM)
python3 -m sdrdsp rfmap register us-broadcast                  # or at-, au-, ca-broadcast, fr-transmitters, ch-mobile
python3 -m sdrdsp rfmap import ofcom TxParamsVHF.csv           # downloaded by you: ofcom (UK), agcom (Italy), fcc, acma
python3 -m sdrdsp rfmap import transmitters sites.csv          # name,lat,lon,freq_mhz,erp_kw,kind,station,pi
python3 -m sdrdsp rfmap import opencellid cells.csv
python3 -m sdrdsp rfmap import wigle WigleWifi_....csv.gz      # counts only are kept
python3 -m sdrdsp rfmap wigle-api --tiles 5                    # $WIGLE_API_NAME / $WIGLE_API_TOKEN
python3 -m sdrdsp rfmap map --freq 145M --svg noise.svg --tif score.tif
python3 -m sdrdsp rfmap sites --freq 145M --count 5
python3 -m sdrdsp rfmap tdoa --freq 1090M --nodes 3 --toml nodes.toml

Everything is stored under the context store (rfmap/ beside the
environment data), so the box's real surroundings never enter the repository.
"""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

import numpy as np

from .. import site
from ..context.store import Store
from ..inventions._common import rounded
from ..units import parse_hz
from . import hearham, linenoise, model, registers, repeaters, sources, store


def _print(obj) -> None:
    print(json.dumps(rounded(obj), indent=2, ensure_ascii=False))


def _folder(args) -> Path:
    return Store(args.dir).dir / "rfmap"


def load_scene(folder: Path, bounds: dict | None = None) -> model.Scene:
    """Everything in the store; with bounds, only the fetched areas that overlap them."""
    sc = model.Scene()
    osm = store.overpass_elements(folder, bounds)
    if osm["elements"]:
        sc.merge(sources.parse_overpass(osm))
    sc.covered = [
        (m["south"], m["west"], m["north"], m["east"])
        for m in store.areas(folder)
        if store._overlaps(m, bounds)
    ]

    def near(r, margin):
        # Imports may hold a whole country: keep what matters for this map
        # (strong transmitters overload a receiver from far away).
        return bounds is None or (
            bounds["south"] - margin <= r["lat"] <= bounds["north"] + margin
            and bounds["west"] - margin <= r["lon"] <= bounds["east"] + margin
        )

    # Exact directory matches use the operator's entry, then the local OSM
    # extract, then the national list, then the worldwide listing. Keep other
    # outputs at the same site.
    listings = {}
    for r in sc.repeaters:
        if "freq" in r:
            listings[repeaters.key(r)] = r
    sc.repeaters = [r for r in sc.repeaters if "freq" not in r]
    for r in store._read(folder / "repeaters.json", []):
        if near(r, 0):
            listings[repeaters.key(r)] = r
    national = [r for r in hearham.cached(folder, "oevsv") if near(r, 0)]
    world = [r for r in hearham.cached(folder) if near(r, 0)]
    for r in [*national, *repeaters.without_copies(world, national)]:
        listings.setdefault(repeaters.key(r), r)
    sc.repeaters.extend(listings.values())
    cells = store._read(folder / "opencellid.json", []) or []
    cells = [sources.with_todays_bands(r) for r in cells if near(r, 1.0)]
    official = registers.emitters(folder, lambda r: near(r, 1.0))
    sc.emitters = registers.without_guesses(sc.emitters + cells, official) + official
    # Your own list stands as you wrote it.
    own = store._read(folder / "transmitters.json", []) or []
    sc.emitters.extend(sources.with_todays_bands(r) for r in own if near(r, 1.0))
    for name, margin in (("wifi.json", 0.0), ("wifi_tiles.json", 0.5)):
        # A tile's centre may lie outside a map that it reaches into.
        sc.wifi.extend(r for r in store._read(folder / name, []) or [] if near(r, margin))
    return sc


def fixture_scene(folder: Path) -> model.Scene:
    """The made-up scene in tests/fixtures/rfmap (all formats at once)."""
    sc = model.Scene().merge(
        sources.parse_overpass(json.loads((folder / "overpass.json").read_text()))
    )
    sc.emitters += sources.parse_transmitters((folder / "transmitters.csv").read_text())
    sc.emitters += sources.parse_opencellid((folder / "opencellid.csv").read_text())
    sc.wifi += [
        {"lat": a, "lon": b, "count": 1}
        for a, b in sources.parse_wigle_csv((folder / "wigle.csv").read_text())
    ]
    return sc


DEMO_FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "rfmap"


def demo_scene() -> model.Scene:
    """A small made-up place: a town north-west of the point, a 380 kV line east, a tower."""
    if DEMO_FIXTURES.is_dir():
        return fixture_scene(DEMO_FIXTURES)

    def ring(lat, lon, dl, dn):
        return [
            [lat - dl, lon - dn],
            [lat - dl, lon + dn],
            [lat + dl, lon + dn],
            [lat + dl, lon - dn],
        ]

    return model.Scene(
        emitters=[
            {
                "kind": "fm",
                "lat": 46.56,
                "lon": 7.06,
                "name": "made-up",
                "eirp_dbm": 72.0,
                "bands": sources.BANDS["fm"],
                "source": "demo",
            }
        ],
        lines=[{"kind": "power_line", "kv": 380.0, "points": [[46.40, 7.06], [46.62, 7.07]]}],
        areas=[
            {"kind": "residential", "ring": ring(46.53, 6.97, 0.012, 0.018)},
            {"kind": "industrial", "ring": ring(46.522, 6.955, 0.004, 0.006)},
        ],
    )


def demo(seed: int = 1) -> dict:
    del seed
    from ..propagation.dem import demo_landscape

    sc = demo_scene()
    hf = model.build(sc, 46.5, 7.0, 7.1e6, dem=demo_landscape())
    vhf = model.build(sc, 46.5, 7.0, 145e6, dem=demo_landscape())
    sites = model.suggest(hf, 3, 3000)
    lay = model.tdoa_layout(vhf, 3, 3000)

    def at(m, lat, lon):
        i = np.unravel_index(np.argmin(np.abs(m.lat - lat) + np.abs(m.lon - lon)), m.lat.shape)
        return float(m.score[i]), float(m.noise_db[i])

    town = at(hf, 46.53, 6.97)
    line = at(hf, 46.50, 7.065)
    best = sites[0]
    return {
        "town_hf": {"score": town[0], "noise_db": town[1]},
        "under_380kv_line_hf": {"score": line[0], "noise_db": line[1]},
        "quietest_hf": best,
        "tdoa_nodes": [(n["lat"], n["lon"]) for n in lay["nodes"]],
        "tdoa_median_error_m": lay["median_error_m"],
        "ok": bool(
            best["score"] > town[0] + 0.3
            and best["score"] > line[0] + 0.3
            and town[1] > 40
            and lay["median_error_m"] is not None
            and math.isfinite(lay["median_error_m"])
        ),
    }


def map_svg(m: model.RFMap, layer: str, sites: list[dict], title: str) -> str:
    grid = getattr(m, layer)
    size, pad = 560, 30
    n = grid.shape[0]
    cw = size / n
    lo, hi = float(np.nanmin(grid)), float(np.nanmax(grid))
    good_high = layer == "score"

    def colour(v):
        t = (v - lo) / (hi - lo) if hi > lo else 0.5
        t = t if good_high else 1 - t
        # red (bad) -> yellow -> green (good)
        r = int(215 - 189 * max(0, t - 0.5) * 2) if t > 0.5 else 215
        g = int(48 + 167 * min(1, t * 2))
        return f"#{r:02x}{g:02x}50"

    cells = "".join(
        f'<rect x="{pad + j * cw:.1f}" y="{pad + i * cw:.1f}" width="{cw + 0.5:.1f}" height="{cw + 0.5:.1f}" fill="{colour(grid[i, j])}"/>'
        for i in range(n)
        for j in range(n)
    )
    lat0, lon0 = m.lat[0, 0], m.lon[0, 0]
    dlat, dlon = m.lat[0, 0] - m.lat[-1, 0], m.lon[0, -1] - m.lon[0, 0]

    def xy(lat, lon):
        return pad + (lon - lon0) / dlon * (size - cw) + cw / 2, pad + (lat0 - lat) / dlat * (
            size - cw
        ) + cw / 2

    marks = ""
    for k, s in enumerate(sites, 1):
        x, y = xy(s["lat"], s["lon"])
        marks += f'<circle cx="{x:.1f}" cy="{y:.1f}" r="7" fill="#fff" stroke="#000"/><text x="{x:.1f}" y="{y + 4:.1f}" text-anchor="middle" font-size="10">{k}</text>'
    cx, cy = xy(*m.centre)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size + 2 * pad} {size + 2 * pad + 20}" font-family="sans-serif" font-size="12">'
        f'<rect width="100%" height="100%" fill="#fff"/>{cells}'
        f'<path d="M{cx - 6:.1f},{cy:.1f}h12M{cx:.1f},{cy - 6:.1f}v12" stroke="#000" stroke-width="2"/>{marks}'
        f'<text x="{pad}" y="20">{title}</text>'
        f'<text x="{pad}" y="{size + 2 * pad + 12}">{layer}: {lo:.1f} .. {hi:.1f}; {m.cell_m:.0f} m cells; green = better</text></svg>'
    )


def cmd_rfmap(args) -> int:
    a = args.action
    if a == "demo":
        res = demo()
        _print(res)
        return 0 if res["ok"] else 1
    folder = _folder(args)
    if a == "import":
        if len(args.inputs) != 2:
            print(
                f"import needs a type ({', '.join(store.IMPORT_KINDS)}) and a file",
                file=sys.stderr,
            )
            return 2
        kind, path = args.inputs
        try:
            res = store.import_file(folder, kind, Path(path), args.replace)
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        n = res.get("left_out")
        print(
            f"{res['added']} {kind} records added, {res['total']} in {folder / res['file']}"
            + (f", {n} rows without a position or a clear frequency left out" if n else ""),
            file=sys.stderr,
        )
        return 0
    if a == "data":
        _print(store.summary(folder))
        return 0
    if a == "register":
        if len(args.inputs) != 1:
            print("register needs one of " + ", ".join(registers.REGISTERS), file=sys.stderr)
            return 2
        try:
            _print(registers.fetch(folder, args.inputs[0]))
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return 0
    if a == "forget":
        if len(args.inputs) != 1:
            print(
                "forget needs an area name or "
                + ", ".join((*store.IMPORT_FILES, *registers.REGISTERS)),
                file=sys.stderr,
            )
            return 2
        gone = store.remove(folder, args.inputs[0])
        print(("forgot " if gone else "nothing called ") + args.inputs[0], file=sys.stderr)
        return 0 if gone else 1
    lat, lon = site.resolve(args.lat, args.lon)
    radius = _parse_m(args.radius)
    dlat = radius / 111_200
    dlon = radius / (111_200 * math.cos(math.radians(lat)))
    bbox = (lat - dlat, lon - dlon, lat + dlat, lon + dlon)
    if a == "fetch":
        meta = store.fetch_area(folder, lat, lon, radius)
        _print(meta["counts"] | {"area": meta["id"], "saved": str(folder / "areas")})
        return 0
    if a == "query":
        # For a box that is never online: run this at https://overpass-turbo.eu
        # (or any Overpass), save the JSON, then `rfmap import overpass FILE`.
        print(sources.overpass_query(*bbox))
        return 0
    if a == "wigle-api":
        name, token = os.environ.get("WIGLE_API_NAME"), os.environ.get("WIGLE_API_TOKEN")
        if not (name and token):
            print(
                "set WIGLE_API_NAME and WIGLE_API_TOKEN (your WiGLE API name and token)",
                file=sys.stderr,
            )
            return 2
        got = store.fetch_wigle(folder, lat, lon, radius, args.tiles, name, token)
        _print({k: got[k] for k in ("tiles", "wanted", "networks")})
        if got["error"]:
            print(got["error"], file=sys.stderr)
        return 1 if got["error"] else 0
    scene = load_scene(
        folder, {"south": bbox[0], "west": bbox[1], "north": bbox[2], "east": bbox[3]}
    )
    if not (scene.emitters or scene.lines or scene.areas or scene.wifi):
        print(
            f"nothing in {folder}: run `sdrdsp rfmap fetch` or `rfmap import` first",
            file=sys.stderr,
        )
        return 2
    dem = None
    if args.terrain:
        from ..propagation.cli import dem_dir
        from ..propagation.dem import DEM

        dem = DEM(args.dem or dem_dir(), fetch=args.fetch)
    m = model.build(scene, lat, lon, parse_hz(args.freq), radius, args.cells, dem)
    if a == "map":
        out = {
            "freq_hz": m.freq, "cell_m": m.cell_m,
            "environment_cells": {k: int((m.category == v).sum()) for k, v in model.CATEGORY_CODE.items()},
            "noise_db": [float(m.noise_db.min()), float(m.noise_db.max())],
            "overload_dbm_max": float(m.overload_dbm.max()),
            "score": [float(m.score.min()), float(m.score.max())],
            "here": {k: float(v[args.cells // 2, args.cells // 2])
                     for k, v in zip(("score", "noise_db"), model.at_middle(m), strict=True)},
            "line_sources": linenoise.table(scene.lines, m.freq),
            "plants_without_outline": sum(1 for ln in scene.lines if ln.get("point_only")),
        }  # fmt: skip
        if args.svg:
            Path(args.svg).write_text(
                map_svg(
                    m,
                    args.layer,
                    model.suggest(m, args.count, args.min_sep),
                    f"RF quietness, {m.freq / 1e6:g} MHz",
                )
            )
            out["svg"] = args.svg
        if args.tif:
            from ..propagation.dem import write_grid_geotiff

            write_grid_geotiff(args.tif, getattr(m, args.layer), m.lat, m.lon)
            out["tif"] = args.tif
        _print(out)
        return 0
    if a == "sites":
        _print({"freq_hz": m.freq, "sites": model.suggest(m, args.count, args.min_sep)})
        return 0
    # tdoa
    lay = model.tdoa_layout(m, args.nodes, args.min_sep, args.sigma_ns)
    if args.toml:
        lines = [
            "# Suggested TDOA nodes from `sdrdsp rfmap tdoa` (check each site on the ground).",
            "",
        ]
        for k, n in enumerate(lay["nodes"], 1):
            lines += [
                f"[nodes.site{k}]",
                f"lat = {n['lat']:.5f}",
                f"lon = {n['lon']:.5f}",
                "alt = 0.0",
                "",
            ]
        Path(args.toml).write_text("\n".join(lines))
        lay["toml"] = args.toml
    _print(lay)
    return 0


def _parse_m(v: str) -> float:
    v = str(v).strip().lower()
    return float(v[:-1]) * 1000 if v.endswith("k") else float(v)


def _entry(args) -> None:
    rc = cmd_rfmap(args)
    if rc:
        raise SystemExit(rc)


def add_parser(sub) -> None:
    p = sub.add_parser("rfmap", help="noisy and quiet places from open data (docs/rf-map.md)")
    p.add_argument(
        "action",
        choices=[
            "demo",
            "fetch",
            "query",
            "import",
            "data",
            "forget",
            "register",
            "wigle-api",
            "map",
            "sites",
            "tdoa",
        ],
    )
    p.add_argument(
        "inputs", nargs="*", help="import: TYPE FILE; register: ID; forget: AREA, ID or KIND"
    )
    p.add_argument(
        "--replace",
        action="store_true",
        help="import: replace that kind's records instead of adding",
    )
    site.add_arguments(p)
    p.add_argument(
        "--dir", help="context store (default $SDRDSP_CONTEXT or /var/lib/sdrbox/context)"
    )
    p.add_argument("--freq", default="145M", help="receive frequency the map is for")
    p.add_argument("--radius", default="15k")
    p.add_argument("--cells", type=int, default=61)
    p.add_argument("--terrain", action="store_true", help="shadow transmitters with the DEM")
    p.add_argument("--dem", help="terrain tiles folder")
    p.add_argument("--fetch", action="store_true", help="download missing terrain tiles")
    p.add_argument("--count", type=int, default=5, help="sites to suggest")
    p.add_argument("--min-sep", type=float, default=2000.0, help="metres between suggested sites")
    p.add_argument(
        "--layer",
        default="score",
        choices=[
            "score",
            "noise_db",
            "spot_db",
            "lines_db",
            "lines_high_db",
            "inband_dbm",
            "overload_dbm",
            "manmade_db",
            "wifi_per_km2",
            "wifi_counted",
        ],
    )
    p.add_argument("--svg", help="map: write an SVG")
    p.add_argument("--tif", help="map: write the layer as GeoTIFF")
    p.add_argument("--tiles", type=int, default=5, help="wigle-api: tiles per side")
    p.add_argument("--nodes", type=int, default=3, help="tdoa: how many nodes")
    p.add_argument("--sigma-ns", type=float, default=30.0, help="tdoa: timing error per node")
    p.add_argument("--toml", help="tdoa: write a nodes file skeleton")
    p.set_defaults(fn=_entry)
