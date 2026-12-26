"""Where the box's own files are on this operating system.

The same rule as sdrbox/paths.py, which cannot be imported here (sdrdsp can run
under another Python): on Linux a path stays as it is, on Windows the tree sits
under $SDRBOX_ROOT, else %LOCALAPPDATA%\\sdrbox. Only the standard library.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path, PurePosixPath

WINDOWS = sys.platform == "win32"


def native(path: str) -> Path:
    """An absolute Linux path such as /var/lib/sdrbox as this system stores it."""
    if not WINDOWS:
        return Path(path)
    root = os.environ.get("SDRBOX_ROOT")
    if not root:
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        root = str(Path(local) / "sdrbox")
    return Path(root).joinpath(*PurePosixPath(path).parts[1:])
