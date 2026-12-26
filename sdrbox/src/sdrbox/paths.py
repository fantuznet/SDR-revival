"""Where sdrbox keeps its files on this operating system.

The code names its files the Linux way (``/etc/sdrbox/stations.yaml``,
``/var/lib/sdrbox/messages.db``, ``/var/log/sdr-box/health.log``). On Linux
:func:`native` returns those paths unchanged, so nothing moves.

On Windows there is no ``/etc`` or ``/var``: :func:`native` puts the same tree
under one folder, :func:`root`, so ``/etc/sdrbox/stations.yaml`` becomes
``%LOCALAPPDATA%\\sdrbox\\etc\\sdrbox\\stations.yaml``. The portable bundle sets
``SDRBOX_ROOT`` to its own ``data`` folder, which keeps everything next to the
program (a USB stick works). Paths that are not absolute POSIX paths, or that
already carry a drive letter, are left alone.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
from pathlib import Path, PurePosixPath

WINDOWS = sys.platform == "win32"


def root() -> Path:
    """The folder that stands in for ``/`` on Windows."""
    env = os.environ.get("SDRBOX_ROOT")
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "sdrbox"


def native(path: str | os.PathLike[str]) -> Path:
    """``path`` as this operating system stores it (see the module docstring)."""
    text = os.fspath(path)
    if not WINDOWS:
        return Path(text)
    posix = text.replace("\\", "/")
    if not posix.startswith("/") or posix.startswith("//"):
        return Path(text)
    return root().joinpath(*PurePosixPath(posix).parts[1:])


def prepare(*folders: str | os.PathLike[str], old: Path | None = None) -> None:
    """Make the folders that the Linux package brings along. Windows only.

    Up to 0.23.0 the message and reception databases went to ``C:\\var\\lib\\sdrbox``
    there. They move here once, unless this folder has its own.
    """
    if not WINDOWS:
        return
    for folder in folders:
        with contextlib.suppress(OSError):  # the page then says what is missing
            Path(folder).mkdir(parents=True, exist_ok=True)
    old = old or Path("/var/lib/sdrbox")
    new = native("/var/lib/sdrbox")
    moved = False
    for name in ("messages.db", "reception.db"):
        if not (old / name).is_file() or (new / name).exists():
            continue
        with contextlib.suppress(OSError):  # open in an older sdrbox: next time
            new.mkdir(parents=True, exist_ok=True)
            # The database itself last: an interrupted move is finished next time.
            for part in (f"{name}-wal", f"{name}-shm", name):
                if (old / part).is_file():
                    shutil.move(old / part, new / part)
            moved = True
    if moved:
        with contextlib.suppress(OSError):  # C:\\var goes when nothing else is in it
            for folder in (old, old.parent, old.parent.parent):
                folder.rmdir()
