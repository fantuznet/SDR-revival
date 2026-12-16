"""Map tiles for the dashboard's maps (the RF map draws them under or over
its noise layers), served by sdrbox itself.

The browser never asks a tile server directly: sdrbox fetches each tile
once, keeps it on disk and answers from there, so

- a box without internet still shows the tiles it saw before, and the
  RF layer works with no tiles at all (the panel just draws no map);
- every browser on the LAN shares one cache, and the tile server sees one
  polite client: a real User-Agent, at most two downloads at a time, tiles
  kept at least 7 days, no bulk prefetch (OpenStreetMap's tile usage
  policy, https://operations.osmfoundation.org/policies/tiles/);
- the source is one option: another tile server, your own, or a folder of
  tiles ({z}/{x}/{y}.png) for a box that is never online.

    GET /api/basemap                  source, attribution, zoom range
    GET /api/basemap/{z}/{x}/{y}      one tile (204 No Content when there is
                                      none: the page just draws no map there)

`sdrbox serve --map-tiles off` turns it off.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__

OSM_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
OSM_ATTRIBUTION = (
    '© <a href="https://www.openstreetmap.org/copyright" target="_blank" '
    'rel="noopener noreferrer">OpenStreetMap</a> contributors'
)
USER_AGENT = f"sdrbox/{__version__} (+https://github.com/fantuznet/sdr-revival)"
# OSM asks to keep tiles at least 7 days; other servers may say longer.
MIN_AGE_S = 7 * 86400
FETCH_TIMEOUT_S = 6.0
# After a failed download, answer from the cache only for a while: a box
# without internet must not make every tile wait for a timeout.
OFFLINE_BACKOFF_S = 60.0
MAX_PARALLEL = 2
DEFAULT_CACHE_MB = 300


def sniff(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class TileSource:
    """Tiles from a URL template (cached on disk) or a local folder."""

    def __init__(
        self,
        template: str,
        cache_dir: Path | None,
        attribution: str = "",
        max_zoom: int = 19,
        cache_mb: int = DEFAULT_CACHE_MB,
    ):
        template = template.strip()
        self.remote = "://" in template
        if not self.remote and "{z}" not in template:
            template = template.rstrip("/") + "/{z}/{x}/{y}.png"
        if not all(k in template for k in ("{z}", "{x}", "{y}")):
            raise ValueError(f"map tile source needs {{z}}, {{x}} and {{y}}: {template!r}")
        if self.remote and not template.startswith(("http://", "https://")):
            raise ValueError(f"map tiles: only http(s) URLs or a folder: {template!r}")
        self.template = template
        self.max_zoom = max(0, min(int(max_zoom), 22))
        if attribution:
            self.attribution = attribution
        elif "openstreetmap.org" in template:
            self.attribution = OSM_ATTRIBUTION
        else:
            self.attribution = ""
        # One cache folder per source, so switching servers never mixes tiles.
        tag = hashlib.sha256(template.encode()).hexdigest()[:12]
        self.cache = cache_dir / tag if (cache_dir and self.remote) else None
        self.cache_bytes = max(int(cache_mb), 1) * 1024 * 1024
        self._gate = threading.BoundedSemaphore(MAX_PARALLEL)
        self._lock = threading.Lock()
        self._offline_until = 0.0
        self._writes = 0
        self.stats = {"hits": 0, "fetched": 0, "failed": 0, "stale": 0}

    def describe(self) -> dict:
        host = self.template.split("://", 1)[1].split("/", 1)[0] if self.remote else "local folder"
        return {
            "enabled": True,
            "source": host,
            "attribution": self.attribution,
            "min_zoom": 0,
            "max_zoom": self.max_zoom,
            "offline": time.time() < self._offline_until,
            "cached": self.cache is not None,
        }

    def _url(self, z: int, x: int, y: int) -> str:
        return self.template.replace("{s}", "a").format(z=z, x=x, y=y)

    def valid(self, z: int, x: int, y: int) -> bool:
        return 0 <= z <= self.max_zoom and 0 <= x < 2**z and 0 <= y < 2**z

    def get(self, z: int, x: int, y: int) -> tuple[bytes, str] | None:
        if not self.valid(z, x, y):
            return None
        if not self.remote:
            return self._read(Path(self._url(z, x, y)))
        path = self.cache / str(z) / str(x) / f"{y}.tile" if self.cache else None
        cached = self._read(path) if path else None
        if cached and time.time() - path.stat().st_mtime < MIN_AGE_S:
            self.stats["hits"] += 1
            return cached
        fresh = self._fetch(z, x, y)
        if fresh:
            if path:
                self._store(path, fresh[0])
            return fresh
        if cached:
            self.stats["stale"] += 1  # old but better than nothing while offline
        return cached

    @staticmethod
    def _read(path: Path | None) -> tuple[bytes, str] | None:
        try:
            data = path.read_bytes() if path else b""
        except OSError:
            return None
        kind = sniff(data)
        return (data, kind) if kind else None

    def _fetch(self, z: int, x: int, y: int) -> tuple[bytes, str] | None:
        if time.time() < self._offline_until:
            return None
        req = urllib.request.Request(self._url(z, x, y), headers={"User-Agent": USER_AGENT})
        with self._gate:
            try:
                with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as r:
                    data = r.read(4 * 1024 * 1024)
            except urllib.error.HTTPError as exc:
                self.stats["failed"] += 1
                if exc.code in (403, 429) or exc.code >= 500:
                    # Refused or overloaded: back off rather than insist.
                    self._offline_until = time.time() + OFFLINE_BACKOFF_S
                return None
            except (OSError, ValueError):
                self.stats["failed"] += 1
                self._offline_until = time.time() + OFFLINE_BACKOFF_S
                return None
        kind = sniff(data)
        if not kind:
            self.stats["failed"] += 1
            return None
        self.stats["fetched"] += 1
        return data, kind

    def _store(self, path: Path, data: bytes) -> None:
        with contextlib.suppress(OSError):
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.part")
            tmp.write_bytes(data)
            tmp.replace(path)
            with self._lock:
                self._writes += 1
                due = self._writes % 200 == 0
            if due:
                self.prune()

    def prune(self) -> int:
        """Drop the oldest tiles once the cache is over its size."""
        if not self.cache or not self.cache.is_dir():
            return 0
        files = []
        for p in self.cache.rglob("*.tile"):
            with contextlib.suppress(OSError):
                st = p.stat()
                files.append((st.st_mtime, st.st_size, p))
        total = sum(f[1] for f in files)
        dropped = 0
        for _mtime, size, p in sorted(files, key=lambda f: f[0]):
            if total <= self.cache_bytes:
                break
            with contextlib.suppress(OSError):
                p.unlink()
                total -= size
                dropped += 1
        return dropped


def source_from_args(args, data_dir: Path | None) -> TileSource | None:
    value = getattr(args, "map_tiles", None) or os.environ.get("SDRBOX_MAP_TILES") or OSM_URL
    if value.strip().lower() in ("off", "none", "no", ""):
        return None
    cache = getattr(args, "map_cache", None)
    cache_dir = Path(cache) if cache else (Path(data_dir) / "tiles" if data_dir else None)
    return TileSource(
        value,
        cache_dir,
        attribution=getattr(args, "map_attribution", None) or "",
        max_zoom=getattr(args, "map_max_zoom", None) or 19,
        cache_mb=getattr(args, "map_cache_mb", None) or DEFAULT_CACHE_MB,
    )


def make_extension(args, config, manager):
    from .extensions import Extension

    settings = getattr(manager, "settings", None)
    source = source_from_args(args, getattr(settings, "data_dir", None))

    class BaseMap(Extension):
        name = "basemap"

        def routes(self, app):
            from fastapi import Response

            @app.get("/api/basemap")
            def basemap():
                if source is None:
                    return {"enabled": False}
                return {**source.describe(), "stats": dict(source.stats)}

            @app.get("/api/basemap/{z}/{x}/{y}")
            def tile(z: int, x: int, y: int):
                got = source.get(z, x, y) if source else None
                if got is None:
                    # Offline, outside the map or tiles off: an empty answer,
                    # not an error, so an offline box does not fill the
                    # browser console with one failure per tile.
                    return Response(status_code=204, headers={"Cache-Control": "no-store"})
                data, kind = got
                return Response(
                    data, media_type=kind, headers={"Cache-Control": "private, max-age=86400"}
                )

    return BaseMap()


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--map-tiles",
        help="map tiles under the dashboard's maps: a URL with {z}/{x}/{y}, a folder "
        "of tiles, or off (default $SDRBOX_MAP_TILES, else OpenStreetMap)",
    )
    parser.add_argument(
        "--map-attribution", help="credit line for --map-tiles (HTML; OSM's is built in)"
    )
    parser.add_argument("--map-max-zoom", type=int, help="highest zoom the tile source has (19)")
    parser.add_argument("--map-cache", help="tile cache folder (default <data dir>/tiles)")
    parser.add_argument(
        "--map-cache-mb",
        type=int,
        help=f"tile cache size before the oldest go ({DEFAULT_CACHE_MB} MB)",
    )
