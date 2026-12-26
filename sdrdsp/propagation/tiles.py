"""Explicit dashboard acquisition of Copernicus terrain for a fixed map area:
GLO-30 (30 m cells) for a radius up to 50 km, GLO-90 (90 m cells, about an
eighth of the size) for the country within 200 km that the 3D map draws.

Use the normal DEM reader and its offline search order. Only this module's
private subdirectory is writable here. The panel also owns a process slot
and kills stalled workers, including ones blocked on DNS or network I/O.
"""

from __future__ import annotations

import contextlib
import http.client
import math
import os
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

from . import dem, terrain

NEAR_M = 50_000
WIDE_M = 200_000  # the only larger area, in 90 m cells
MAX_TILES = {30: 12, 90: 72}
MAX_BATCH_BYTES = 384 << 20
CACHE_LIMIT = {30: 1024 << 20, 90: 512 << 20}
TILE_MB = {30: 40, 90: 5}  # what a tile of land is about, to announce a download
MIN_FREE = 128 << 20
MAX_ENTRIES = 512
BATCH_SECONDS = 240
SOCKET_SECONDS = 20
CHUNK = 128 << 10


def cell_size(radius_m: float) -> int:
    """The cells (30 or 90 m) an area of this radius is kept in."""
    return 90 if radius_m == WIDE_M else 30


def _area(lat: float, lon: float, radius_m: float) -> list[tuple[int, int]]:
    fits = 2_000 <= radius_m <= NEAR_M or radius_m == WIDE_M
    if not -90 <= lat <= 90 or not -180 <= lon <= 180 or not fits:
        raise ValueError("Terrain needs a valid position and a radius of 2 to 50 km, or 200 km.")
    # Cover the map grid and the survey's spherical horizon, including the
    # final 90 m sampling step on its 50 km paths.
    angular = (radius_m + (90 if radius_m == NEAR_M else 0)) / terrain.R_EARTH
    dlat = math.degrees(angular)
    if abs(lat) + dlat >= 90:
        raise ValueError("Terrain area crosses a pole. Choose a smaller radius.")
    dlon = math.degrees(math.asin(math.sin(angular) / math.cos(math.radians(lat))))
    rows = range(math.floor(lat - dlat), math.floor(lat + dlat) + 1)
    cols = range(math.floor(lon - dlon), math.floor(lon + dlon) + 1)
    most = MAX_TILES[cell_size(radius_m)]
    if len(rows) * len(cols) > most:
        raise ValueError(f"Terrain needs more than {most} tiles. Choose a smaller radius.")
    return [(row, (col + 180) % 360 - 180) for row in rows for col in cols]


def _usage(cache: Path) -> tuple[int, int]:
    used = count = 0
    if cache.is_dir():
        with os.scandir(cache) as entries:
            for count, entry in enumerate(entries, 1):
                if count > MAX_ENTRIES:
                    raise ValueError("Too many files in the dashboard terrain cache.")
                # Status is also available while a writer is working.
                with contextlib.suppress(FileNotFoundError):
                    if entry.name != ".incoming" and entry.is_file(follow_symlinks=False):
                        used += entry.stat(follow_symlinks=False).st_size
    return used, count


@contextlib.contextmanager
def _writer(cache: Path):
    # Multiple controller processes may share a folder. The OS releases the
    # lock on process death and the next writer reclaims the sole staging file.
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = cache / ".lock"
    if lock.is_symlink() or (lock.exists() and not lock.is_file()):
        raise ValueError("Invalid terrain cache lock.")
    with lock.open("a+b") as f:
        try:
            if os.name == "nt":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("Another terrain update is in progress.") from exc
        stage = cache / ".incoming"
        stage.unlink(missing_ok=True)
        try:
            yield stage
        finally:
            stage.unlink(missing_ok=True)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _open(url):
    return urllib.request.build_opener(_NoRedirect).open(url, timeout=SOCKET_SECONDS)


def _validate(path: Path, lat: int, lon: int, res: int):
    grid = dem.read_geotiff(path)
    rows, cols = grid.data.shape
    side = 3600 * 30 // res
    # The longitude spacing varies with latitude. Check both extents and
    # the expected origin, allowing the pixel-as-area half-pixel offset.
    if not (
        rows == side
        and side // 10 <= cols <= side
        and math.isclose(grid.dlat * rows, 1.0)
        and math.isclose(grid.dlon * cols, 1.0)
        and abs(grid.lat0 - lat - 1) <= grid.dlat
        and abs(grid.lon0 - lon) <= grid.dlon
        and np.isfinite(grid.data).any()
        and not np.isinf(grid.data).any()
    ):
        raise ValueError("unexpected Copernicus grid")


def _fetch(cache: Path, stage: Path, area, res: int, errors: list[str]) -> int:
    reader = dem.DEM(cache.parent, res=res)
    used, entries = _usage(cache)
    remaining = MAX_BATCH_BYTES
    deadline = time.monotonic() + BATCH_SECONDS
    downloaded = 0
    for lat, lon in area:
        if reader.path_for(lat, lon):
            continue
        if entries >= MAX_ENTRIES or used >= CACHE_LIMIT[res]:
            errors.append("Terrain cache full. Remove old dashboard tiles first.")
            break
        if remaining <= 0 or time.monotonic() >= deadline:
            errors.append("Download limit reached. Request the remaining tiles again.")
            break
        name = dem.copernicus_name(lat, lon, res)
        dest = cache / f"{name}.tif"
        if dest.is_symlink() or dest.exists():
            errors.append(f"{name}: invalid terrain cache entry.")
            continue
        url = dem.COPERNICUS[res].format(name=name)
        try:
            with _open(url) as response:
                size = int(response.headers.get("Content-Length", 0))
                if response.status != 200 or not 0 < size <= dem.MAX_TILE_BYTES:
                    raise ValueError("invalid or oversized terrain response")
                if size > remaining:
                    errors.append("Download limit reached. Request the remaining tiles again.")
                    break
                if size + used > CACHE_LIMIT[res]:
                    errors.append("Terrain cache full. Remove old dashboard tiles first.")
                    break
                if shutil.disk_usage(cache).free < size + MIN_FREE:
                    errors.append("Insufficient disk space. Keep 128 MiB free after download.")
                    break
                # Reserve even a failed transfer against this request's budget.
                remaining -= size
                with stage.open("xb") as out:
                    while out.tell() < size:
                        if time.monotonic() >= deadline:
                            raise TimeoutError
                        limit = min(size - out.tell(), CHUNK)
                        block = response.read(limit)
                        if not block or len(block) > limit:
                            raise ValueError("incomplete tile")
                        out.write(block)
            _validate(stage, lat, lon, res)
            stage.replace(dest)
            used += size
            downloaded += 1
            entries += 1
        except urllib.error.HTTPError as exc:
            exc.close()
            detail = "unavailable (possibly ocean)" if exc.code == 404 else f"HTTP {exc.code}"
            errors.append(f"{name}: {detail}")
        except TimeoutError:
            errors.append(f"{name}: download timed out. Request the remaining tiles again.")
        except (OSError, http.client.HTTPException):
            errors.append(f"{name}: cannot download or store tile. Check network and disk.")
        except ValueError:
            errors.append(f"{name}: invalid or incomplete Copernicus tile.")
        finally:
            stage.unlink(missing_ok=True)
    return downloaded


def _status(cache: Path, area, res: int) -> dict:
    reader = dem.DEM(cache.parent, res=res)
    used, _ = _usage(cache)
    tiles = []
    for lat, lon in area:
        path = reader.path_for(lat, lon)
        name = dem.copernicus_name(lat, lon, res) + ".tif"
        managed = cache / name
        tiles.append(
            {
                "name": path.name if path else name,
                "available": path is not None,
                "managed": managed.is_file() and not managed.is_symlink(),
            }
        )
    available = sum(t["available"] for t in tiles)
    return {
        "cell_m": res,
        "tile_mb": TILE_MB[res],
        "total": len(tiles),
        "available": available,
        "missing": len(tiles) - available,
        "removable": sum(t["managed"] for t in tiles),
        "cache_bytes": used,
        "cache_limit_bytes": CACHE_LIMIT[res],
        "tiles": tiles,
    }


def _cache(folder, res: int) -> Path:
    cache = Path(folder) / (dem.MANAGED if res == 30 else dem.MANAGED_WIDE)
    if cache.is_symlink() or (hasattr(cache, "is_junction") and cache.is_junction()):
        raise ValueError("Invalid dashboard terrain cache directory.")
    return cache


def prepare(folder, lat, lon, radius_m, *, fetch=False) -> dict:
    """Report coverage without network access unless explicitly requested."""
    res = cell_size(radius_m)
    cache = _cache(folder, res)
    area = _area(lat, lon, radius_m)
    errors: list[str] = []
    downloaded = 0
    if fetch:
        with _writer(cache) as stage:
            downloaded = _fetch(cache, stage, area, res, errors)
    return {**_status(cache, area, res), "downloaded": downloaded, "removed": 0, "errors": errors}


def clear(folder, lat, lon, radius_m) -> dict:
    """Remove only dashboard downloads in the selected area. Keep manual files."""
    res = cell_size(radius_m)
    cache = _cache(folder, res)
    area = _area(lat, lon, radius_m)
    removed = 0
    if cache.is_dir():
        with _writer(cache):
            for la, lo in area:
                tile = cache / (dem.copernicus_name(la, lo, res) + ".tif")
                if tile.is_file() and not tile.is_symlink():
                    tile.unlink()
                    removed += 1
    return {**_status(cache, area, res), "downloaded": 0, "removed": removed, "errors": []}


def wide_ready(folder, lat: float, lon: float) -> bool:
    """Whether the country within 200 km is on disk: a coarse tile was
    downloaded for it, or most of it is there in other files."""
    try:
        area = _area(lat, lon, WIDE_M)
    except ValueError:  # near a pole
        return False
    fine, coarse = dem.DEM(folder, res=30), dem.DEM(folder, res=90)
    found = [(coarse.path_for(*t), fine.path_for(*t)) for t in area]
    if any(c is not None and c.suffix == ".tif" for c, _ in found):
        return True
    return sum(c is not None or f is not None for c, f in found) >= 0.6 * len(area)
