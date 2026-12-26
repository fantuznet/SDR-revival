"""Terrain heights from open elevation models: SRTM .hgt and Copernicus GLO-30.

    dem = DEM("/var/lib/sdrbox/dem")              # tiles already on disk
    dem = DEM("/var/lib/sdrbox/dem", fetch=True)  # download missing Copernicus tiles
    h = dem.height([46.5, 46.6], [7.0, 7.1])      # metres, bilinear

Tiles cover one degree. Copernicus GLO-30 (30 m, free licence, no account)
comes as Cloud-Optimised GeoTIFF from the public AWS bucket; SRTM 1" or 3"
.hgt files (NASA, viewfinderpanoramas.org) work too. The GeoTIFF reader
here handles what these DEMs use (tiles or strips, Deflate, predictors 2
and 3, int16 or float32) with numpy and zlib only, so no GDAL is needed.

SyntheticDEM gives a made-up landscape for tests and demos.
"""

from __future__ import annotations

import contextlib
import math
import os
import struct
import urllib.request
import zlib
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

COPERNICUS = {
    30: "https://copernicus-dem-30m.s3.amazonaws.com/{name}/{name}.tif",
    90: "https://copernicus-dem-90m.s3.amazonaws.com/{name}/{name}.tif",
}
# Where the dashboard puts its downloads, per cell size (tiles.py).
MANAGED = "dashboard-glo30"
MANAGED_WIDE = "dashboard-glo90"
MAX_TILE_BYTES = 96 << 20
MAX_GRID_SIDE = 4096
MAX_BLOCK_BYTES = 16 << 20
MAX_TAG_BYTES = 256 << 10


def copernicus_name(lat: int, lon: int, res: int = 30) -> str:
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    code = "10" if res == 30 else "30"
    return f"Copernicus_DSM_COG_{code}_{ns}{abs(lat):02d}_00_{ew}{abs(lon):03d}_00_DEM"


def hgt_name(lat: int, lon: int) -> str:
    return f"{'N' if lat >= 0 else 'S'}{abs(lat):02d}{'E' if lon >= 0 else 'W'}{abs(lon):03d}.hgt"


@dataclass
class Grid:
    """Heights on a regular lat/lon grid. Row 0 is the north edge."""

    data: np.ndarray  # float32, NaN for voids
    lat0: float  # latitude of the centre of row 0
    lon0: float  # longitude of the centre of column 0
    dlat: float  # degrees per row (positive, rows go south)
    dlon: float  # degrees per column

    def sample(self, lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
        r = (self.lat0 - np.asarray(lat, float)) / self.dlat
        c = (np.asarray(lon, float) - self.lon0) / self.dlon
        h, w = self.data.shape
        r = np.clip(r, 0, h - 1.000001)
        c = np.clip(c, 0, w - 1.000001)
        r0, c0 = np.floor(r).astype(int), np.floor(c).astype(int)
        fr, fc = r - r0, c - c0
        d = self.data
        top = d[r0, c0] * (1 - fc) + d[r0, c0 + 1] * fc
        bot = d[r0 + 1, c0] * (1 - fc) + d[r0 + 1, c0 + 1] * fc
        return top * (1 - fr) + bot * fr


# ------------------------------------------------------------------ readers


def read_hgt(path) -> Grid:
    """SRTM .hgt: big-endian int16, square, -32768 = void, named after its SW corner."""
    path = Path(path)
    size = path.stat().st_size
    n = math.isqrt(size // 2)
    if not 2 <= n <= MAX_GRID_SIDE or 2 * n * n != size:
        raise ValueError(f"{path.name}: expected a square .hgt up to {MAX_GRID_SIDE} per side")
    raw = np.fromfile(path, ">i2", count=n * n)
    data = raw.reshape(n, n).astype(np.float32)
    data[data == -32768] = np.nan
    name = path.stem.upper()
    lat = int(name[1:3]) * (1 if name[0] == "N" else -1)
    lon = int(name[4:7]) * (1 if name[3] == "E" else -1)
    step = 1.0 / (n - 1)
    return Grid(data, lat + 1.0, float(lon), step, step)


_TYPES = {
    1: "B",
    2: "c",
    3: "H",
    4: "I",
    5: "II",
    6: "b",
    8: "h",
    9: "i",
    11: "f",
    12: "d",
    16: "Q",
}
_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 11: 4, 12: 8, 16: 8}


def _tiff_tags(buf: bytes) -> tuple[str, dict]:
    e = {b"II": "<", b"MM": ">"}.get(buf[:2])
    if e is None or struct.unpack(e + "H", buf[2:4])[0] != 42:
        raise ValueError("not a classic TIFF (BigTIFF is not supported)")
    off = struct.unpack(e + "I", buf[4:8])[0]
    count = struct.unpack(e + "H", buf[off : off + 2])[0]
    if count > 256 or off + 2 + 12 * count > len(buf):
        raise ValueError("invalid GeoTIFF directory")
    tags = {}
    remaining = MAX_TAG_BYTES
    for i in range(count):
        p = off + 2 + 12 * i
        tag, typ, n = struct.unpack(e + "HHI", buf[p : p + 8])
        size = _SIZES.get(typ, 1) * n
        if size > remaining:
            raise ValueError("GeoTIFF metadata too large")
        remaining -= size
        where = p + 8 if size <= 4 else struct.unpack(e + "I", buf[p + 8 : p + 12])[0]
        raw = buf[where : where + size]
        if typ == 2:
            tags[tag] = raw.rstrip(b"\0").decode("latin-1")
        elif typ in (5, 10):
            v = struct.unpack(f"{e}{2 * n}I", raw)
            tags[tag] = [v[j] / v[j + 1] for j in range(0, len(v), 2)]
        elif typ == 7:
            tags[tag] = raw
        else:
            tags[tag] = list(struct.unpack(f"{e}{n}{_TYPES[typ][-1]}", raw))
    return e, tags


def _undo_predictor(block: bytes, rows: int, cols: int, bps: int, fmt: str, pred: int, e: str):
    if pred == 3:
        # Floating-point predictor: bytes differenced along the row, stored
        # as byte planes most significant first, whatever the file order.
        b = np.frombuffer(block, np.uint8)[: rows * cols * bps].reshape(rows, cols * bps)
        b = np.cumsum(b, axis=1, dtype=np.uint8)
        b = b.reshape(rows, bps, cols).transpose(0, 2, 1).copy()
        return b.view(">" + fmt).reshape(rows, cols)
    arr = np.frombuffer(block, e + fmt)[: rows * cols].reshape(rows, cols)
    if pred == 2:
        arr = np.cumsum(arr, axis=1, dtype=arr.dtype)
    return arr


def read_geotiff(path) -> Grid:
    """Single-band GeoTIFF in geographic coordinates (as Copernicus DEM tiles are)."""
    with Path(path).open("rb") as f:
        size = os.fstat(f.fileno()).st_size
        if size > MAX_TILE_BYTES:
            raise ValueError("GeoTIFF exceeds the tile size limit")
        buf = f.read(size)
    try:
        return _read_geotiff(buf)
    except (struct.error, zlib.error, KeyError, IndexError, TypeError, ArithmeticError) as exc:
        raise ValueError("invalid or truncated GeoTIFF") from exc


def _read_geotiff(buf: bytes) -> Grid:
    e, t = _tiff_tags(buf)
    width, height = t[256][0], t[257][0]
    if not all(isinstance(n, int) and 1 <= n <= MAX_GRID_SIDE for n in (width, height)):
        raise ValueError("invalid GeoTIFF dimensions")
    bits = t.get(258, [16])[0]
    comp = t.get(259, [1])[0]
    pred = t.get(317, [1])[0]
    sfmt = t.get(339, [1])[0]
    if t.get(277, [1])[0] != 1:
        raise ValueError("only single-band GeoTIFFs are supported")
    fmt = {(16, 1): "u2", (16, 2): "i2", (32, 3): "f4", (32, 2): "i4", (64, 3): "f8"}.get(
        (bits, sfmt)
    )
    if fmt is None:
        raise ValueError(f"unsupported sample format: {bits} bits, format {sfmt}")
    if comp not in (1, 8, 32946):
        raise ValueError(f"unsupported compression {comp} (only none and Deflate)")
    if pred not in (1, 2, 3):
        raise ValueError(f"unsupported GeoTIFF predictor {pred}")
    bps = bits // 8
    tiled = 322 in t
    if tiled:
        tw, th = t[322][0], t[323][0]
        offsets, counts = t[324], t[325]
    else:
        tw, th = width, min(height, t.get(278, [height])[0])
        offsets, counts = t[273], t[279]
    if not all(isinstance(n, int) and n > 0 for n in (tw, th)) or tw * th * bps > MAX_BLOCK_BYTES:
        raise ValueError("invalid GeoTIFF block size")
    across = (width + tw - 1) // tw
    blocks = across * ((height + th - 1) // th)
    if len(offsets) != blocks or len(counts) != blocks or blocks * tw * th > 2 * MAX_GRID_SIDE**2:
        raise ValueError("invalid GeoTIFF block count")
    if not all(isinstance(n, int) and n > 0 for n in counts) or sum(counts) > len(buf):
        raise ValueError("invalid GeoTIFF block lengths")
    if any(
        offset < 0 or size > len(buf) - offset for offset, size in zip(offsets, counts, strict=True)
    ):
        raise ValueError("invalid GeoTIFF block offset")
    data = memoryview(buf)
    out = np.empty((height, width), np.float32)
    for i, (offset, size) in enumerate(zip(offsets, counts, strict=True)):
        r0, c0 = (i // across) * th, (i % across) * tw
        h, w = min(th, height - r0), min(tw, width - c0)
        rows = th if tiled else h
        expected = rows * tw * bps
        raw = data[offset : offset + size]
        if comp != 1:
            decoder = zlib.decompressobj()
            raw = decoder.decompress(raw, expected + 1)
            if not decoder.eof:
                raise ValueError("oversized or truncated GeoTIFF block")
        if len(raw) != expected:
            raise ValueError("wrong GeoTIFF block length")
        tile = _undo_predictor(raw, rows, tw, bps, fmt, pred, e)
        out[r0 : r0 + h, c0 : c0 + w] = tile[:h, :w]
    nodata = t.get(42113)
    if nodata:
        with contextlib.suppress(ValueError):
            out[out == float(nodata)] = np.nan
    sx, sy = t[33550][0], t[33550][1]
    tie = t[33922]
    lon_tl, lat_tl = tie[3] - tie[0] * sx, tie[4] + tie[1] * sy
    if sx <= 0 or sy <= 0 or not all(map(math.isfinite, (sx, sy, lon_tl, lat_tl))):
        raise ValueError("invalid GeoTIFF coordinates")
    keys = t.get(34735, [])
    point = any(keys[j] == 1025 and keys[j + 3] == 2 for j in range(4, len(keys), 4))
    if point:  # tie point is a pixel centre
        return Grid(out, lat_tl, lon_tl, sy, sx)
    return Grid(out, lat_tl - sy / 2, lon_tl + sx / 2, sy, sx)


def write_grid_geotiff(path, data: np.ndarray, lat: np.ndarray, lon: np.ndarray) -> Path:
    """Export a north-up grid given pixel centre coordinates, in degrees."""
    dy = float(lat[0, 0] - lat[1, 0])
    dx = float(lon[0, 1] - lon[0, 0])
    north, west = float(lat[0, 0]) + dy / 2, float(lon[0, 0]) - dx / 2
    return write_geotiff(path, data, north, west, dy, step_lon=dx)


def write_geotiff(
    path, data: np.ndarray, north: float, west: float, step: float, *, step_lon: float | None = None
) -> Path:
    """Float32 GeoTIFF (Deflate, floating-point predictor, strips) for QGIS and friends.

    Used to export coverage and noise maps; north/west is the outer corner
    of the top-left pixel. Steps are positive degrees per row and column.
    """
    if step_lon is None:
        step_lon = step
    data = np.asarray(data, np.float32)
    h, w = data.shape
    rows_per = max(1, 8192 // max(w, 1))
    strips = []
    for r0 in range(0, h, rows_per):
        block = data[r0 : r0 + rows_per]
        planes = block.astype(">f4").view(np.uint8).reshape(len(block), w, 4).transpose(0, 2, 1)
        b = planes.reshape(len(block), 4 * w)
        diff = np.diff(b, axis=1, prepend=np.zeros((len(block), 1), np.uint8)).astype(np.uint8)
        strips.append(zlib.compress(diff.tobytes(), 6))
    geokeys = [1, 1, 0, 3, 1024, 0, 1, 2, 1025, 0, 1, 1, 2048, 0, 1, 4326]
    entries = [
        (256, 4, [w]), (257, 4, [h]), (258, 3, [32]), (259, 3, [8]), (262, 3, [1]),
        (273, 4, [0] * len(strips)), (277, 3, [1]), (278, 4, [rows_per]),
        (279, 4, [len(s) for s in strips]), (284, 3, [1]), (317, 3, [3]), (339, 3, [3]),
        (33550, 12, [step_lon, step, 0.0]), (33922, 12, [0.0, 0.0, 0.0, west, north, 0.0]),
        (34735, 3, geokeys), (42113, 2, "nan"),
    ]  # fmt: skip
    # Layout: header, IFD, out-of-line values, strips.
    ifd_size = 2 + 12 * len(entries) + 4
    extra = bytearray()
    base = 8 + ifd_size

    def pack(typ, vals):
        if typ == 2:
            return vals.encode() + b"\0"
        return struct.pack("<" + _TYPES[typ][-1] * len(vals), *vals)

    data_start = base + sum(
        (len(pack(t, v)) + 1) & ~1 for _, t, v in entries if len(pack(t, v)) > 4
    )
    offsets, pos = [], data_start
    for s in strips:
        offsets.append(pos)
        pos += len(s)
    ifd = bytearray(struct.pack("<H", len(entries)))
    for tag, typ, vals in entries:
        if tag == 273:
            vals = offsets
        payload = pack(typ, vals)
        count = len(payload) if typ == 2 else len(vals)
        if len(payload) <= 4:
            ifd += struct.pack("<HHI", tag, typ, count) + payload.ljust(4, b"\0")
        else:
            ifd += struct.pack("<HHII", tag, typ, count, base + len(extra))
            extra += payload
            if len(extra) % 2:
                extra += b"\0"
    ifd += b"\0\0\0\0"
    path = Path(path)
    path.write_bytes(b"II*\0" + struct.pack("<I", 8) + bytes(ifd) + bytes(extra) + b"".join(strips))
    return path


# ------------------------------------------------------------------ models


class DEM:
    """Heights from one-degree tiles in `folder`, optionally downloading Copernicus tiles."""

    def __init__(self, folder, fetch: bool = False, res: int = 30, cache: int = 4, opener=None):
        self.folder = Path(folder)
        self.fetch = fetch
        self.res = res
        self._tiles: OrderedDict[tuple[int, int], Grid | None] = OrderedDict()
        self.available_tiles: set[tuple[int, int]] = set()
        self.missing_tiles: set[tuple[int, int]] = set()
        self.has_voids = False  # A sampled location lacked data inside a present tile.
        self._cache = cache
        self._open = opener or urllib.request.urlopen

    def path_for(self, lat: int, lon: int) -> Path | None:
        tif = copernicus_name(lat, lon, self.res) + ".tif"
        for name in (tif, hgt_name(lat, lon)):
            p = self.folder / name
            if p.is_file():
                return p
        managed = self.folder / (MANAGED if self.res == 30 else MANAGED_WIDE)
        p = managed / tif
        if not managed.is_symlink() and not p.is_symlink() and p.is_file():
            return p
        return None

    def download(self, lat: int, lon: int) -> Path:
        name = copernicus_name(lat, lon, self.res)
        dest = self.folder / f"{name}.tif"
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        with self._open(COPERNICUS[self.res].format(name=name), timeout=120) as r:
            tmp.write_bytes(r.read())
        tmp.rename(dest)
        return dest

    def tile(self, lat: int, lon: int) -> Grid | None:
        key = (int(lat), int(lon))
        if not (-90 <= key[0] <= 90 and -180 <= key[1] < 180):
            raise ValueError("terrain coordinate out of bounds")
        if key in self._tiles:
            self._tiles.move_to_end(key)
            return self._tiles[key]
        p = self.path_for(lat, lon)
        if p is None and self.fetch:
            try:
                p = self.download(lat, lon)
            except OSError:
                p = None  # sea tiles do not exist in the bucket
        g = None if p is None else (read_hgt(p) if p.suffix == ".hgt" else read_geotiff(p))
        (self.missing_tiles if g is None else self.available_tiles).add(key)
        self._tiles[key] = g
        while len(self._tiles) > self._cache:
            self._tiles.popitem(last=False)
        return g

    def _sample(self, grid: Grid, lat, lon, missing: float) -> np.ndarray:
        # Keep this flag across all rays and map layers. A missing *tile*
        # already has its own count, even when its fill value is also NaN.
        out = grid.sample(lat, lon)
        void = ~np.isfinite(out)
        if void.any():
            self.has_voids = True
            out[void] = missing
        return out

    def height(self, lat, lon, *, missing: float = 0.0) -> np.ndarray:
        """Bilinear heights in metres. Use missing=np.nan to preserve gaps for display."""
        lat, lon = np.broadcast_arrays(
            np.atleast_1d(np.asarray(lat, float)), np.asarray(lon, float)
        )
        if not np.isfinite(lon).all() or not np.all(np.abs(lat) <= 90):
            raise ValueError("terrain coordinate out of bounds")
        # A grid crossing the antimeridian uses continuous longitudes, tiles do not.
        lon = np.where((lon < -180) | (lon >= 180), (lon + 180) % 360 - 180, lon)
        # A scalar tile code avoids making one Python list and tuple per sample.
        keys = (np.floor(lat).astype(np.int32) * 360 + np.floor(lon).astype(np.int32) + 180).ravel()
        if keys.size and keys.min() == keys.max():
            la, lo = divmod(int(keys[0]), 360)
            g = self.tile(la, lo - 180)
            if g is None:
                return np.full(lat.shape, missing, float)
            out = self._sample(g, lat, lon, missing)
        else:
            out = np.full(lat.shape, missing, float)
            flat_lat, flat_lon, flat_out = lat.reshape(-1), lon.reshape(-1), out.reshape(-1)
            for key in np.unique(keys):
                la, lo = divmod(int(key), 360)
                g = self.tile(la, lo - 180)
                if g is not None:
                    m = keys == key
                    flat_out[m] = self._sample(g, flat_lat[m], flat_lon[m], missing)
        return out


class WideDEM:
    """Fine tiles near a place, coarse ones in the country around it.

    Within `near_m` of the centre a height comes from the 30 m tiles, and from
    the 90 m ones where a fine tile is missing. Further out it is the other
    way round: a 30 m tile holds nine times the data for hills that far away,
    so it is only read where no coarse one is. Local files only."""

    def __init__(self, folder, lat: float, lon: float, near_m: float = 50_000.0):
        self.folder = Path(folder)
        self.centre, self.near_m = (lat, lon), near_m
        self.fine = DEM(folder, res=30)
        self.coarse = DEM(folder, res=90, cache=16)
        self.missing_tiles: set[tuple[int, int]] = set()  # asked for near the centre
        self.far_missing: set[tuple[int, int]] = set()
        self.has_voids = False

    @property
    def available_tiles(self) -> set[tuple[int, int]]:
        return self.fine.available_tiles | self.coarse.available_tiles

    def path_for(self, lat: int, lon: int) -> Path | None:
        return self.fine.path_for(lat, lon) or self.coarse.path_for(lat, lon)

    def height(self, lat, lon, *, missing: float = 0.0) -> np.ndarray:
        from .terrain import distance_m

        lat, lon = np.broadcast_arrays(
            np.atleast_1d(np.asarray(lat, float)), np.asarray(lon, float)
        )
        near = distance_m(*self.centre, lat, lon) <= self.near_m + 100
        out = np.full(lat.shape, np.nan)
        for part, order, lacking in (
            (near, (self.fine, self.coarse), self.missing_tiles),
            (~near, (self.coarse, self.fine), self.far_missing),
        ):
            left = part
            for model in order:
                if left.any():
                    out[left] = model.height(lat[left], lon[left], missing=np.nan)
                    left = part & np.isnan(out)
            if left.any():
                self._note(lat[left], lon[left], lacking)
        out[np.isnan(out)] = missing
        return out

    def _note(self, lat: np.ndarray, lon: np.ndarray, lacking: set) -> None:
        """Remember whether a tile is missing or only has a hole."""
        lon = (lon + 180) % 360 - 180
        for la, lo in np.unique(np.floor(np.stack([lat, lon], -1)), axis=0).astype(int).tolist():
            if self.path_for(la, lo) is None:
                lacking.add((la, lo))
            else:
                self.has_voids = True


class SyntheticDEM:
    """A made-up landscape: height = f(lat, lon) in metres. For tests and demos."""

    def __init__(self, fn: Callable[[np.ndarray, np.ndarray], np.ndarray]):
        self.fn = fn

    def height(self, lat, lon) -> np.ndarray:
        return np.asarray(self.fn(np.asarray(lat, float), np.asarray(lon, float)), float)


def demo_landscape() -> SyntheticDEM:
    """Valley at 450 m around (46.5, 7.0), a 1600 m ridge 8 km east, a 2500 m peak to
    the south-east. Further out folded hills in the north-west, and high mountains
    from the east to the south."""

    def f(lat, lon):
        lat, lon = np.asarray(lat, float), np.asarray(lon, float)
        dx = (lon - 7.0) * 76.6  # km east (cos 46.5 deg x 111.3)
        dy = (lat - 46.5) * 111.2  # km north
        ridge = (
            1150 * np.exp(-(((dx - 8.0) / 1.6) ** 2)) * (1 / (1 + np.exp((np.abs(dy) - 12) / 2)))
        )
        peak = 2050 * np.exp(-(((dx - 14) ** 2 + (dy + 10) ** 2) / 18.0))
        hills = 60 * np.sin(dx / 1.7) * np.cos(dy / 2.3)
        km = np.hypot(dx, dy)
        toward = np.degrees(np.arctan2(dx, dy))  # -180 to 180, 0 is north
        # Two folds, 45 and 58 km out, open in the middle.
        across = -0.72 * dx + 0.69 * dy + 4 * np.sin((dx + dy) / 19)
        along = 0.69 * dx + 0.72 * dy
        folds = 620 * np.exp(-(((across - 45) / 3.5) ** 2)) + 780 * np.exp(
            -(((across - 58) / 4) ** 2)
        )
        folds = folds * np.exp(-((along / 75) ** 4)) * (0.8 + 0.2 * np.sin(along / 7))
        # A chain of summits with valleys through it.
        chain = np.exp(-(((km - 125 - 9 * np.sin(toward / 11)) / 34) ** 4))
        chain = chain * np.exp(-(((toward - 118) / 62) ** 6))
        rough = (
            0.5 + 0.23 * np.sin(dx / 5.1 + 1.6 * np.sin(dy / 13)) * np.cos(dy / 4.3)
            + 0.17 * np.sin((dx - dy) / 8.7) + 0.1 * np.sin((dx + 2 * dy) / 3.1)
        )  # fmt: skip
        return 450 + ridge + peak + hills + folds + 3300 * chain * rough

    return SyntheticDEM(f)
