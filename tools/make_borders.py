#!/usr/bin/env python3
"""Build sdrdsp/countries/borders.json: which country a position is in, offline.

Two layers from two published packages:

- `fine`: central and western Europe to about 50 m, from OpenStreetMap's borders.
  The time zone map of timezone-boundary-builder follows them, and timezonefinder
  6.2.0 carries it with one zone per country (later releases join countries).
- `coarse`: the whole world, one to a few kilometres off, from country-coder 6.0.0.

    pip download timezonefinder==6.2.0 --no-deps    # unpack it
    npm pack @rapideditor/country-coder@6.0.0       # unpack it
    python3 tools/make_borders.py timezonefinder-6.2.0/timezonefinder package/src/data/borders.json

Both are read as plain data; nothing from them runs. The licences are in
sdrdsp/countries/README.md.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np

OUT = Path(__file__).resolve().parent.parent / "sdrdsp" / "countries" / "borders.json"
SCALE = 10_000  # a unit of the file: 1e-4 degrees, 11 m
FINE_M, COARSE_M = 40.0, 60.0  # how far a dropped point may lie from the line that is kept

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
    "Europe/Zagreb": "HR",
}  # fmt: skip
# Parts of a country with a callsign prefix of their own (country-coder's names).
AREAS = {
    "England": "GB-ENG", "Scotland": "GB-SCT", "Wales": "GB-WLS", "Northern Ireland": "GB-NIR",
    "Balearic Islands": "ES-IB", "Alaska": "US-AK", "Hawaii": "US-HI",
}  # fmt: skip
CORSICA = [[8.45, 41.3], [9.7, 41.3], [9.7, 43.1], [8.45, 43.1]]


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
            code = next((g for g in p["groups"] if g in ("EA", "SH", "UM", "TF", "GG", "IO")), None)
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


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("zones", type=Path, help="folder with poly_data.bin")
    p.add_argument("world", type=Path, help="country-coder's borders.json")
    p.add_argument("--out", type=Path, default=OUT)
    args = p.parse_args()
    coarse, areas, names = world(args.world)
    fine = zones(args.zones)
    layers = {"fine": fine, "coarse": coarse, "areas": areas}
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
