"""Where the box's own files are on this operating system.

The same rule as sdrbox/paths.py, which cannot be imported here (sdrdsp can run
under another Python): on Linux a path stays as it is, on Windows the tree sits
under $SDRBOX_ROOT, else %LOCALAPPDATA%\\sdrbox. Only the standard library.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

WINDOWS = sys.platform == "win32"
WAIT_S = 1.0  # for a file that another program has open, on Windows


def native(path: str) -> Path:
    """An absolute Linux path such as /var/lib/sdrbox as this system stores it."""
    if not WINDOWS:
        return Path(path)
    root = os.environ.get("SDRBOX_ROOT")
    if not root:
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        root = str(Path(local) / "sdrbox")
    return Path(root).joinpath(*PurePosixPath(path).parts[1:])


# The same as in sdrbox/fileio.py, for the same reason.


def _patiently(do: Callable[[], Any]) -> Any:
    """`do()`, on Windows again for up to a second while another program has the file."""
    end = time.monotonic() + WAIT_S
    while True:
        try:
            return do()
        except PermissionError:
            if not WINDOWS or time.monotonic() > end:
                raise
            time.sleep(0.01)


def replace(new: str | os.PathLike, path: str | os.PathLike) -> None:
    """`os.replace` for a file that others, such as the dashboard, may read just now."""
    _patiently(lambda: os.replace(new, path))


def json_to_change(path: Path) -> Any:
    """What is in a file that is changed and written back. None when there is none.

    A file that cannot be read raises OSError: taken for an empty one, it would be written
    back without all that is in it. A damaged one is kept as `<name>.broken`."""
    try:
        return json.loads(_patiently(lambda: path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return None
    except (ValueError, RecursionError):
        replace(path, path.with_name(path.name + ".broken"))
        return None
