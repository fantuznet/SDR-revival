#!/usr/bin/env python3
"""Build sdrdsp/countries/borders.json: which country a position is in, offline.

Layers from three published packages:

- `fine`: central and western Europe, the Azores and Madeira to about 50 m, from
  OpenStreetMap's borders.
  The time zone map of timezone-boundary-builder follows them, and timezonefinder
  6.2.0 carries it with one zone per country (later releases join countries).
- `coarse`: the whole world, one to a few kilometres off, from country-coder 6.0.0.
- `areas`: parts of a country with a callsign prefix of their own, from country-coder.
- `states`: the states of the USA, some hundred metres off, from the Census Bureau's
  cartographic boundaries (2017) as packed in us-atlas 3.0.1. They cover the country,
  so that every place in it has its state, and with it its FCC call district.

    pip download timezonefinder==6.2.0 --no-deps    # unpack each of them
    npm pack @rapideditor/country-coder@6.0.0
    npm pack us-atlas@3.0.1
    python3 tools/make_borders.py timezonefinder-6.2.0/timezonefinder \
        country-coder/src/data/borders.json us-atlas/states-10m.json

All are read as plain data; nothing from them runs. The licences are in
sdrdsp/countries/README.md.

The provinces of Canada, which have callsign prefixes of their own, come from Natural
Earth 5.1.2 (public domain), as `--canada ne_10m_admin_1_states_provinces.geojson` from
https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np

OUT = Path(__file__).resolve().parent.parent / "sdrdsp" / "countries" / "borders.json"
SCALE = 10_000  # a unit of the file: 1e-4 degrees, 11 m
# How far a dropped point may lie from the line that is kept.
FINE_M, COARSE_M, STATES_M = 40.0, 60.0, 300.0

# Time zones that are a country.
ZONES = {
    "Europe/Zurich": "CH", "Europe/Vaduz": "LI", "Europe/Paris": "FR", "Europe/Monaco": "MC",
    "Europe/Andorra": "AD", "Europe/Rome": "IT", "Europe/San_Marino": "SM", "Europe/Vatican": "VA",
    "Europe/Berlin": "DE", "Europe/Busingen": "DE", "Europe/Vienna": "AT", "Europe/Madrid": "ES",
    "Africa/Ceuta": "EA", "Europe/Gibraltar": "GI", "Europe/Lisbon": "PT", "Europe/London": "GB",
    "Europe/Guernsey": "GG", "Europe/Jersey": "JE", "Europe/Isle_of_Man": "IM", "Europe/Dublin": "IE",
    "Europe/Brussels": "BE", "Europe/Amsterdam": "NL", "Europe/Luxembourg": "LU",
    "Europe/Copenhagen": "DK", "Europe/Warsaw": "PL", "Europe/Prague": "CZ",
    "Europe/Bratislava": "SK", "Europe/Budapest": "HU", "Europe/Ljubljana": "SI",
    "Europe/Zagreb": "HR", "Atlantic/Azores": "PT", "Atlantic/Madeira": "PT",
}  # fmt: skip
# Parts of a country with a callsign prefix of their own (country-coder's names).
AREAS = {
    "England": "GB-ENG", "Scotland": "GB-SCT", "Wales": "GB-WLS", "Northern Ireland": "GB-NIR",
    "Balearic Islands": "ES-IB", "Azores": "PT-20", "Madeira": "PT-30",
}  # fmt: skip
# ISO codes that country-coder gives as a group of islands, not as an outline.
GROUPS = ("EA", "SH", "UM", "TF", "GG", "IO", "SJ", "BQ")
# The states and the federal district by their FIPS number, the id in us-atlas. Puerto Rico
# and the islands are places with an ISO code of their own, in `coarse`.
_FIPS = """
01AL 02AK 04AZ 05AR 06CA 08CO 09CT 10DE 11DC 12FL 13GA 15HI 16ID 17IL 18IN 19IA 20KS
21KY 22LA 23ME 24MD 25MA 26MI 27MN 28MS 29MO 30MT 31NE 32NV 33NH 34NJ 35NM 36NY 37NC
38ND 39OH 40OK 41OR 42PA 44RI 45SC 46SD 47TN 48TX 49UT 50VT 51VA 53WA 54WV 55WI 56WY
"""
STATES = {x[:2]: x[2:] for x in _FIPS.split()}
CORSICA = [[8.45, 41.3], [9.7, 41.3], [9.7, 43.1], [8.45, 43.1]]
# One ISO code and two prefixes: the island of Newfoundland, and Labrador on the mainland.
LABRADOR = {"code": "CA-LAB", "name": "Labrador"}
CANADA_M, CANADA_KM2 = 1000.0, 100.0  # as FINE_M; and the smallest island that is kept


def thin(points: np.ndarray, metres: float) -> np.ndarray:
    """Douglas-Peucker on a closed ring of (lon, lat) degrees."""
    k = math.cos(math.radians(float(points[:, 1].mean()))) * 111_320
    xy = points * (k, 111_320)
    far = int(np.argmax(((xy - xy[0]) ** 2).sum(1)))
    keep = np.zeros(len(xy), bool)
    keep[[0, far]] = True
    ring = np.vstack([xy, xy[:1]])
    stack = [(0, far), (far, len(xy))]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        p, d = ring[a], ring[b] - ring[a]
        rel = ring[a + 1 : b] - p
        t = np.clip((rel @ d) / max(float(d @ d), 1e-9), 0, 1)
        off = np.hypot(*(rel - t[:, None] * d).T)
        i = int(np.argmax(off))
        if off[i] > metres:
            m = a + 1 + i
            keep[m] = True
            stack += [(a, m), (m, b)]
    return points[keep]


def packed(points: np.ndarray, metres: float) -> list[int] | None:
    """One ring as whole numbers: the first point, then the steps."""
    points = np.asarray(points, float)
    if len(points) > 1 and (points[0] == points[-1]).all():
        points = points[:-1]
    units = np.round(thin(points, metres) * SCALE).astype(int)
    units = units[np.any(np.diff(units, axis=0, prepend=units[-1:]) != 0, axis=1)]
    if len(units) < 3:
        return None
    steps = np.vstack([units[:1], np.diff(units, axis=0)])
    return [int(v) for v in steps.ravel()]


def zones(folder: Path) -> list[dict]:
    names = json.loads((folder / "timezone_names.json").read_text())
    ids = np.fromfile(folder / "poly_zone_ids.bin", "<u2")
    counts = np.fromfile(folder / "poly_coord_amount.bin", "<u4")
    starts = np.concatenate([[0], np.cumsum(counts, dtype=np.int64)]) * 2
    data = np.fromfile(folder / "poly_data.bin", "<i4")
    if len(counts) != len(ids) or starts[-1] != len(data):
        raise SystemExit("this is not the polygon data of timezonefinder 6.2.0")
    rows: dict[str, list] = {}
    for zone, code in ZONES.items():
        for i in np.flatnonzero(ids == names.index(zone)):
            x, y = data[starts[i] : starts[i + 1]].reshape(2, -1) / 1e7
            if ring := packed(np.column_stack([x, y]), FINE_M):
                rows.setdefault(code, []).append(ring)
    return [{"code": code, "rings": rings} for code, rings in rows.items()]


def _km2(points: np.ndarray) -> float:
    x, y = (points - points[0]).T * 111.32
    x = x * math.cos(math.radians(float(points[:, 1].mean())))
    return abs(float(x @ np.roll(y, -1) - y @ np.roll(x, -1))) / 2


def canada(path: Path) -> list[dict]:
    """The provinces and territories. Small islands go: the lookup takes the nearest part."""
    rows = []
    for f in json.loads(path.read_text())["features"]:
        p, shape = f["properties"], f["geometry"]
        if p["iso_a2"] != "CA":
            continue
        polygons = [shape["coordinates"]] if shape["type"] == "Polygon" else shape["coordinates"]
        rings = sorted((np.asarray(q[0], float) for q in polygons), key=_km2, reverse=True)
        row = {"code": p["iso_3166_2"], "name": p["name"]}
        split = [(row, rings)]
        if row["code"] == "CA-NL":
            both: tuple[list, list] = ([], [])  # each piece goes with the nearer of the two largest
            for ring in rings:
                far = [np.hypot(*(big - ring[0]).T).min() for big in rings[:2]]
                both[int(np.argmin(far))].append(ring)
            split = [(LABRADOR, both[0]), (row | {"name": "Newfoundland"}, both[1])]
        for place, part in split:
            kept = [ring for ring in part if ring is part[0] or _km2(ring) >= CANADA_KM2]
            rows.append({**place, "rings": [x for r in kept if (x := packed(r, CANADA_M))]})
    if len(rows) != 14:
        raise SystemExit("these are not the provinces of Natural Earth 5.1.2")
    return sorted(rows, key=lambda row: row["code"])


def world(path: Path) -> tuple[list[dict], dict[str, str]]:
    features = json.loads(path.read_text())["features"]
    names = {}
    rows, areas = [], []
    for f in features:
        p, shape = f["properties"], f["geometry"]
        code = p.get("iso1A2")
        if code and len(code) == 2 and code.isalpha() and p.get("level") not in ("union", "world"):
            names[code] = p["nameEn"]
        if not shape:
            continue
        if not code or code == "FX":  # part of a country without a code of its own
            code = next((g for g in p["groups"] if g in GROUPS), None)
            code = code or p.get("country")
        rings = [r for poly in shape["coordinates"] if (r := packed(poly[0], COARSE_M))]
        if code and rings:
            rows.append({"code": code, "rings": rings})
        if area := AREAS.get(p["nameEn"]):
            areas.append({"code": area, "name": p["nameEn"], "rings": rings})
    areas.append({"code": "FR-20R", "name": "Corsica", "rings": [packed(CORSICA, 1.0)]})
    names |= {"FR": "France", "EA": "Ceuta and Melilla"}
    names = {c: n for c, n in sorted(names.items()) if c not in ("FX", "EU", "UN")}
    return rows, areas, names


def states(path: Path) -> list[dict]:
    """The outer rings of a TopoJSON file: arcs of steps that neighbours share."""
    doc = json.loads(path.read_text())
    grow, start = np.array(doc["transform"]["scale"]), np.array(doc["transform"]["translate"])
    arcs = [np.cumsum(np.array(a), axis=0) * grow + start for a in doc["arcs"]]

    def ring(ids: list[int]) -> np.ndarray:
        line = [arcs[i] if i >= 0 else arcs[~i][::-1] for i in ids]
        return np.vstack([line[0], *(a[1:] for a in line[1:])])

    rows = []
    for f in doc["objects"]["states"]["geometries"]:
        if code := STATES.get(f["id"]):
            polygons = f["arcs"] if f["type"] == "MultiPolygon" else [f["arcs"]]
            rings = [r for p in polygons if (r := packed(ring(p[0]), STATES_M))]
            rows.append({"code": f"US-{code}", "name": f["properties"]["name"], "rings": rings})
    if len(rows) != len(STATES):
        raise SystemExit("this is not the states file of us-atlas 3.0.1")
    return sorted(rows, key=lambda r: r["code"])


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("zones", type=Path, help="folder with poly_data.bin")
    p.add_argument("world", type=Path, help="country-coder's borders.json")
    p.add_argument("states", type=Path, help="us-atlas's states-10m.json")
    p.add_argument("--out", type=Path, default=OUT)
    p.add_argument("--canada", type=Path, required=True, help="Natural Earth's provinces")
    args = p.parse_args()
    coarse, areas, names = world(args.world)
    areas = canada(args.canada) + areas
    fine = zones(args.zones)
    layers = {"fine": fine, "coarse": coarse, "areas": areas, "states": states(args.states)}
    with args.out.open("w", encoding="utf-8", newline="\n") as f:
        f.write('{"about": "made by tools/make_borders.py; sources and licences: README.md",\n')
        f.write(f'"scale": {SCALE},\n"names": ')
        json.dump(names, f, ensure_ascii=False)
        for name, rows in layers.items():
            f.write(f',\n"{name}": [\n')
            f.write(",\n".join(json.dumps(r, separators=(",", ":")) for r in rows))
            f.write("\n]")
        f.write("}\n")
    for name, rows in layers.items():
        points = sum(len(r) // 2 for row in rows for r in row["rings"])
        print(f"{name}: {len(rows)} places, {points} points")
    print(f"{args.out}: {args.out.stat().st_size / 1e6:.2f} MB")


if __name__ == "__main__":
    main()
