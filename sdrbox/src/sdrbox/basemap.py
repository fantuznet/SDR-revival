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
import secrets
import stat
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import __version__, online
from .fileio import (
    FileBoundaryError,
    anchored_path,
    dirfd_available,
    open_directory_fd,
    read_regular_bytes,
    read_regular_bytes_rooted,
)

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
# Tiles are untrusted network or operator-provided files.  Keep one response
# and one disk read below a predictable ceiling even if a server lies about
# Content-Length or a local cache entry is replaced underneath us.
MAX_TILE_BYTES = 4 * 1024 * 1024
# A byte-only cache budget is insufficient for tiny files: inode use and the
# cost of sorting a cache catalogue can otherwise grow without useful bounds.
CACHE_BYTES_PER_FILE_BUDGET = 1024
MIN_CACHE_FILES = 1024
MAX_CACHE_FILES = 100_000
MAX_CACHE_SCAN_ENTRIES = 250_000
CACHE_DIRECTORY_DEPTH = 2  # cache/{z}/{x}/{y}.tile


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
        static_prefix = template.split("{", 1)[0]
        static_path = Path(static_prefix or ".")
        self.local_root = (
            Path(
                os.path.abspath(
                    static_path if static_prefix.endswith(("/", os.sep)) else static_path.parent
                )
            )
            if not self.remote
            else None
        )
        self.max_zoom = max(0, min(int(max_zoom), 22))
        # Match the tile host only. A folder, query or path may also name the upstream.
        host = urllib.parse.urlsplit(template).hostname if self.remote else None
        host = (host or "").rstrip(".")
        if attribution:
            self.attribution = attribution
        elif host == "openstreetmap.org" or host.endswith(".openstreetmap.org"):
            self.attribution = OSM_ATTRIBUTION
        else:
            self.attribution = ""
        # One cache folder per source, so switching servers never mixes tiles.
        tag = hashlib.sha256(template.encode()).hexdigest()[:12]
        self.cache = cache_dir / tag if (cache_dir and self.remote) else None
        self.cache_bytes = max(int(cache_mb), 1) * 1024 * 1024
        self.cache_files = max(
            MIN_CACHE_FILES,
            min(MAX_CACHE_FILES, self.cache_bytes // CACHE_BYTES_PER_FILE_BUDGET),
        )
        self._gate = threading.BoundedSemaphore(MAX_PARALLEL)
        self._lock = threading.Lock()
        self._offline_until = 0.0
        self._writes = 0
        self._cache_saturated = False
        self._cache_known_bytes: int | None = None
        self._cache_known_files: int | None = None
        self.stats = {"hits": 0, "fetched": 0, "failed": 0, "stale": 0}

    def describe(self) -> dict:
        host = self.template.split("://", 1)[1].split("/", 1)[0] if self.remote else "local folder"
        return {
            "enabled": True,
            "source": host,
            "attribution": self.attribution,
            "min_zoom": 0,
            "max_zoom": self.max_zoom,
            "offline": online.off() or time.time() < self._offline_until,
            "cached": self.cache is not None,
        }

    @staticmethod
    def _component(value: int) -> str:
        """Canonical decimal basename for one already range-checked coordinate."""

        text = f"{value:d}"
        safe = os.path.basename(text)
        if safe != text or not safe.isascii() or not safe.isdecimal():
            raise ValueError("map tile coordinate is not a decimal path component")
        return safe

    def _url(self, z: str, x: str, y: str) -> str:
        return self.template.replace("{s}", "a").format(z=z, x=x, y=y)

    def valid(self, z: int, x: int, y: int) -> bool:
        return (
            type(z) is int
            and type(x) is int
            and type(y) is int
            and 0 <= z <= self.max_zoom
            and 0 <= x < 2**z
            and 0 <= y < 2**z
        )

    def get(self, z: int, x: int, y: int) -> tuple[bytes, str] | None:
        if not self.valid(z, x, y):
            return None
        z_name, x_name, y_name = (
            self._component(z),
            self._component(x),
            self._component(y),
        )
        if not self.remote:
            return self._read_rooted(
                self.local_root,
                Path(self._url(z_name, x_name, y_name)),
            )
        path = self.cache / z_name / x_name / f"{y_name}.tile" if self.cache else None
        cached_file = self._read_pinned_rooted(self.cache, path) if path else None
        cached = cached_file[:2] if cached_file else None
        if cached:
            fresh_enough = time.time() - cached_file[2].st_mtime < MIN_AGE_S
            if fresh_enough:
                self.stats["hits"] += 1
                return cached
        fresh = self._fetch(z_name, x_name, y_name)
        if fresh:
            if path:
                self._store(path, fresh[0])
            return fresh
        if cached:
            self.stats["stale"] += 1  # old but better than nothing while offline
        return cached

    @staticmethod
    def _read_pinned(path: Path | None) -> tuple[bytes, str, os.stat_result] | None:
        if path is None:
            return None
        try:
            result = read_regular_bytes(path, MAX_TILE_BYTES)
        except (FileBoundaryError, OSError):
            return None
        kind = sniff(result.data)
        return (result.data, kind, result.stat) if kind else None

    @staticmethod
    def _read_pinned_rooted(
        root: Path, path: Path | None
    ) -> tuple[bytes, str, os.stat_result] | None:
        if path is None:
            return None
        try:
            result = read_regular_bytes_rooted(root, path, MAX_TILE_BYTES)
        except (FileBoundaryError, OSError):
            return None
        kind = sniff(result.data)
        return (result.data, kind, result.stat) if kind else None

    @staticmethod
    def _read(path: Path | None) -> tuple[bytes, str] | None:
        pinned = TileSource._read_pinned(path)
        return pinned[:2] if pinned else None

    @staticmethod
    def _read_rooted(root: Path, path: Path | None) -> tuple[bytes, str] | None:
        pinned = TileSource._read_pinned_rooted(root, path)
        return pinned[:2] if pinned else None

    def _fetch(self, z: str, x: str, y: str) -> tuple[bytes, str] | None:
        if online.off() or time.time() < self._offline_until:
            return None
        req = urllib.request.Request(self._url(z, x, y), headers={"User-Agent": USER_AGENT})
        with self._gate:
            try:
                with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as r:
                    data = r.read(MAX_TILE_BYTES + 1)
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
        kind = sniff(data) if len(data) <= MAX_TILE_BYTES else None
        if not kind:
            self.stats["failed"] += 1
            return None
        self.stats["fetched"] += 1
        return data, kind

    @contextlib.contextmanager
    def _cache_target(self, path: Path):
        """Yield a held parent fd/name, or one anchored portable path."""

        if self.cache is None:
            raise FileBoundaryError("map cache is disabled")
        root = Path(os.path.abspath(self.cache))
        candidate = anchored_path(root, path)
        relative = candidate.relative_to(root)
        if len(relative.parts) != CACHE_DIRECTORY_DEPTH + 1:
            raise FileBoundaryError(f"unexpected map cache path {path}")
        parts = []
        for raw in relative.parts:
            component = os.path.basename(raw)
            if component != raw or component in ("", ".", ".."):
                raise FileBoundaryError(f"unsafe map cache component {raw!r}")
            parts.append(component)
        if not parts[-1].endswith(".tile"):
            raise FileBoundaryError(f"unexpected map cache file {parts[-1]!r}")
        # From here onward, portable filesystem calls use only the trusted
        # root plus the validated basename components, never the request-built
        # Path object itself.
        candidate = root.joinpath(*parts)

        root.mkdir(parents=True, exist_ok=True)
        if not dirfd_available():
            if root.is_symlink() or not root.is_dir():
                raise FileBoundaryError(f"unsafe map cache root {root}")
            current = root
            for component in parts[:-1]:
                child = current / component
                if os.path.lexists(child):
                    if child.is_symlink() or not child.is_dir():
                        raise FileBoundaryError(f"unsafe map cache directory {child}")
                else:
                    child.mkdir(mode=0o755)
                current = child
            yield None, parts[-1], candidate
            return

        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        flags |= getattr(os, "O_CLOEXEC", 0)
        with open_directory_fd(root) as root_fd:
            directory_fd = os.dup(root_fd)
            try:
                for component in parts[:-1]:
                    with contextlib.suppress(FileExistsError):
                        os.mkdir(component, 0o755, dir_fd=directory_fd)
                    before = os.stat(component, dir_fd=directory_fd, follow_symlinks=False)
                    child_fd = os.open(component, flags, dir_fd=directory_fd)
                    opened = os.fstat(child_fd)
                    if (
                        not stat.S_ISDIR(before.st_mode)
                        or not stat.S_ISDIR(opened.st_mode)
                        or before.st_dev != opened.st_dev
                        or before.st_ino != opened.st_ino
                    ):
                        os.close(child_fd)
                        raise FileBoundaryError("map cache directory changed while opening")
                    os.close(directory_fd)
                    directory_fd = child_fd
                yield directory_fd, parts[-1], candidate
            finally:
                os.close(directory_fd)

    def _store(self, path: Path, data: bytes) -> None:
        if len(data) > min(MAX_TILE_BYTES, self.cache_bytes):
            return
        with self._lock, contextlib.suppress(OSError, FileBoundaryError):
            if self._cache_saturated:
                return
            # Establish/reconcile the catalogue before a write, and reserve
            # enough room first.  The cache never balloons by 200 maximum-size
            # tiles between periodic pruning passes.
            unknown = self._cache_known_bytes is None or self._cache_known_files is None
            periodic = self._writes % 200 == 0
            projected = (
                unknown
                or self._cache_known_bytes + len(data) > self.cache_bytes
                or self._cache_known_files + 1 > self.cache_files
            )
            if unknown or periodic or projected:
                self._prune_locked(reserve_bytes=len(data), reserve_files=1)
            if self._cache_saturated:
                return

            with self._cache_target(path) as (parent_fd, target_name, candidate):
                try:
                    old = (
                        os.stat(target_name, dir_fd=parent_fd, follow_symlinks=False)
                        if parent_fd is not None
                        else candidate.stat(follow_symlinks=False)
                    )
                    old_size = old.st_size if stat.S_ISREG(old.st_mode) else 0
                    old_file = stat.S_ISREG(old.st_mode)
                except OSError:
                    old_size, old_file = 0, False

                if parent_fd is None:
                    tmp: str | None = None
                    try:
                        with tempfile.NamedTemporaryFile(
                            dir=candidate.parent,
                            prefix=".sdrbox-tile-",
                            suffix=".part",
                            delete=False,
                        ) as fh:
                            tmp = fh.name
                            fh.write(data)
                            fh.flush()
                            os.fsync(fh.fileno())
                        os.replace(tmp, candidate)
                        tmp = None
                    finally:
                        if tmp is not None:
                            with contextlib.suppress(OSError):
                                os.unlink(tmp)
                else:
                    temp_name = f".sdrbox-tile-{secrets.token_hex(12)}.part"
                    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                    flags |= getattr(os, "O_CLOEXEC", 0)
                    temp_fd = os.open(temp_name, flags, 0o600, dir_fd=parent_fd)
                    try:
                        with os.fdopen(os.dup(temp_fd), "wb") as fh:
                            fh.write(data)
                            fh.flush()
                            os.fsync(fh.fileno())
                        expected = os.fstat(temp_fd)
                        named = os.stat(temp_name, dir_fd=parent_fd, follow_symlinks=False)
                        if (
                            not stat.S_ISREG(named.st_mode)
                            or named.st_dev != expected.st_dev
                            or named.st_ino != expected.st_ino
                        ):
                            raise FileBoundaryError("temporary map tile was replaced")
                        os.replace(
                            temp_name,
                            target_name,
                            src_dir_fd=parent_fd,
                            dst_dir_fd=parent_fd,
                        )
                        temp_name = ""
                        with contextlib.suppress(OSError):
                            os.fsync(parent_fd)
                    finally:
                        os.close(temp_fd)
                        if temp_name:
                            with contextlib.suppress(FileNotFoundError):
                                os.unlink(temp_name, dir_fd=parent_fd)

                self._writes += 1
                if self._cache_known_bytes is not None:
                    self._cache_known_bytes += len(data) - old_size
                if self._cache_known_files is not None and not old_file:
                    self._cache_known_files += 1

    def prune(self) -> int:
        """Drop oldest tiles to enforce byte, inode and scan-work budgets."""
        with self._lock:
            return self._prune_locked()

    def _prune_locked(self, reserve_bytes: int = 0, reserve_files: int = 0) -> int:
        """Prune with ``_lock`` held, reserving room for an imminent write."""
        if not self.cache or not self.cache.is_dir():
            self._cache_known_bytes = 0
            self._cache_known_files = 0
            return 0
        files: list[tuple[float, int, Path]] = []
        entries = 0
        overflow = False
        stack = [(self.cache, 0)]
        while stack and not overflow:
            folder, depth = stack.pop()
            try:
                iterator = os.scandir(folder)
            except OSError:
                continue
            with iterator:
                for entry in iterator:
                    entries += 1
                    if entries > MAX_CACHE_SCAN_ENTRIES:
                        overflow = True
                        break
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if depth < CACHE_DIRECTORY_DEPTH:
                                stack.append((Path(entry.path), depth + 1))
                            continue
                        if not entry.name.endswith(".tile") or not entry.is_file(
                            follow_symlinks=False
                        ):
                            continue
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    files.append((st.st_mtime, st.st_size, Path(entry.path)))
        total = sum(f[1] for f in files)
        dropped = 0
        remaining = len(files)
        for _mtime, size, p in sorted(files, key=lambda f: f[0]):
            if (
                not overflow
                and total + reserve_bytes <= self.cache_bytes
                and remaining + reserve_files <= self.cache_files
            ):
                break
            try:
                p.unlink()
                total -= size
                remaining -= 1
                dropped += 1
            except OSError:
                continue
        # An incomplete catalogue is never considered safe to grow.  Cache
        # data is disposable; an operator may clear a malicious/legacy tree
        # and restart to resume writes.
        self._cache_saturated = overflow
        self._cache_known_bytes = None if overflow else total
        self._cache_known_files = None if overflow else remaining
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
