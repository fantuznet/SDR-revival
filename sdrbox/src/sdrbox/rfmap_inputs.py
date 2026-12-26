"""Bounded metadata checks for offline RF map reuse, including changes made by the CLI."""

from __future__ import annotations

import hashlib
import os
import stat
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

from . import fileio
from .hamlocal import rfmap_folder
from .paths import native
from .sdrdsp_jobs import default_repo_dir

# Shared by all four directories, including entries that aren't map inputs.
MAX_SCAN_ENTRIES = 1024
MAX_PATH_PARTS = 64
MAX_NAME_CHARS = 255


def _worker_dir(name: str) -> Path:
    """Match sdrdsp.context.store and propagation.cli without loading NumPy here."""
    override = os.environ.get(f"SDRDSP_{name.upper()}")
    if override:
        return default_repo_dir() / override
    box = native("/var/lib/sdrbox")
    if box.is_dir() and os.access(box, os.W_OK):
        return box / name
    return Path.home() / ".cache" / "sdrdsp" / name


def _folders(store, terrain):
    try:
        folder = rfmap_folder(SimpleNamespace(rfmap_dir=store))
    except ImportError:
        # The helper may be installed only for its own interpreter.
        folder = default_repo_dir() / store if store else _worker_dir("context") / "rfmap"
    yield folder, (".json",)
    yield folder / "areas", (".json",)  # both the extract and its .meta.json
    if terrain:
        dem = _worker_dir("dem")
        yield dem, (".tif", ".hgt")
        yield dem / "dashboard-glo30", (".tif",)  # sdrdsp.propagation.dem.MANAGED


def _version(info: os.stat_result) -> tuple:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def input_stamp(store, *, terrain: bool) -> tuple | None:
    """Fingerprint the worker's map inputs. An incomplete scan must bypass reuse."""
    remaining = MAX_SCAN_ENTRIES
    stamps = []
    try:
        for folder, suffixes in _folders(store, terrain):
            folder = folder.absolute()
            if len(folder.parts) > MAX_PATH_PARTS:
                return None
            digest = hashlib.blake2b(digest_size=16)
            digest.update(os.fsencode(folder) + b"\0")
            try:
                before = folder.lstat()
            except FileNotFoundError:
                stamps.append(digest.digest())
                continue
            if not stat.S_ISDIR(before.st_mode):
                return None
            if fileio.dirfd_available():
                directory = fileio.open_directory_fd(folder)
            else:
                if any(fileio.is_link_or_junction(p) for p in (folder, *folder.parents)):
                    return None
                directory = nullcontext(folder)
            rows = []
            with directory as target, os.scandir(target) as entries:
                if isinstance(target, int) and not os.path.samestat(before, os.fstat(target)):
                    return None
                for entry in entries:
                    if not remaining or len(entry.name) > MAX_NAME_CHARS:
                        return None
                    remaining -= 1
                    if not entry.name.lower().endswith(suffixes):
                        continue
                    # On Windows DirEntry.stat can omit the file ID.
                    info = (
                        entry.stat(follow_symlinks=False)
                        if isinstance(target, int)
                        else os.stat(entry.path, follow_symlinks=False)
                    )
                    if not stat.S_ISREG(info.st_mode):
                        return None
                    rows.append((entry.name, _version(info)))
            if _version(before) != _version(folder.lstat()):
                return None  # a replacement or removal raced the scan
            digest.update(ascii((before.st_dev, before.st_ino)).encode())
            for row in sorted(rows):
                digest.update(ascii(row).encode())
            stamps.append(digest.digest())
    except (OSError, ValueError, RuntimeError):
        return None
    return tuple(stamps)
