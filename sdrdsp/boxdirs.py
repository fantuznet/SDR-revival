"""Keep sdrbox's state folder owned by the service user after `sudo sdrdsp`.

/var/lib/sdrbox belongs to the user `sdr` (sdrbox runs as it). When sdrdsp
runs as root (``sudo sdrdsp rfmap ...``) it still caches there (dem/,
context/, spacewx/), and every folder and file it creates is root's: the
service can no longer add to those caches afterwards. When the command ends,
anything root created there is handed to the folder's owner.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

BOX = Path("/var/lib/sdrbox")
# Budgets for the walk (the same as `sdrbox clean`'s ownership repair).
MAX_ENTRIES = 100_000
MAX_DEPTH = 128

_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_DIR_FLAGS |= getattr(os, "O_CLOEXEC", 0)
_FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
_FILE_FLAGS |= getattr(os, "O_CLOEXEC", 0)


class _Budget(Exception):
    pass


def _dirfd_available() -> bool:
    """Whether this OS can walk relative to open directories without following links."""
    return (
        os.name == "posix"
        and hasattr(os, "O_DIRECTORY")
        and hasattr(os, "O_NOFOLLOW")
        and os.open in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
        and hasattr(os, "fchown")
    )


def _same_inode(a: os.stat_result, b: os.stat_result) -> bool:
    return a.st_dev == b.st_dev and a.st_ino == b.st_ino


def _open_dir(path: Path) -> int:
    """Open ``path`` one component at a time from /, following no link."""
    path = Path(os.path.abspath(path))
    fd = os.open("/", _DIR_FLAGS)
    try:
        for part in path.parts[1:]:
            child = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def hand_back(box: Path = BOX) -> int:
    """chown root-owned entries under ``box`` to box's owner. Returns how many.

    This reuses the safe ownership hand-back of ``sdrbox clean`` (sdrdsp may be
    installed without sdrbox, so it carries its own copy): every step is made
    relative to an open directory, links are never followed, each entry is
    re-checked after it is opened, a file with more than one link is left
    alone, directories are handed back only after their contents, and the
    walk stops after MAX_ENTRIES entries or MAX_DEPTH levels."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0 or not _dirfd_available():
        return 0
    try:
        root_fd = _open_dir(box)
    except OSError:
        return 0
    fixed = 0
    visited = 0

    def account() -> None:
        nonlocal visited
        visited += 1
        if visited > MAX_ENTRIES:
            raise _Budget(f"stopped after {MAX_ENTRIES} entries")

    def repair(fd: int, uid: int, gid: int, *, regular: bool = False) -> None:
        nonlocal fixed
        current = os.fstat(fd)
        if regular and current.st_nlink != 1:
            return  # fchown would also hand over every other link to this file
        if current.st_uid == 0:
            os.fchown(fd, uid, gid)
            fixed += 1

    def walk(directory_fd: int, depth: int, uid: int, gid: int) -> None:
        if depth > MAX_DEPTH:
            raise _Budget(f"stopped at depth {MAX_DEPTH}")
        with os.scandir(directory_fd) as entries:
            names = []
            for entry in entries:
                account()
                names.append(entry.name)
        for name in sorted(names):
            try:
                before = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(before.st_mode):
                try:
                    child = os.open(name, _DIR_FLAGS, dir_fd=directory_fd)
                except OSError:
                    continue
                try:
                    opened = os.fstat(child)
                    if stat.S_ISDIR(opened.st_mode) and _same_inode(before, opened):
                        walk(child, depth + 1, uid, gid)
                        # After its contents: handing the folder over first
                        # would let its new owner change the rest of the walk.
                        repair(child, uid, gid)
                except OSError:
                    pass
                finally:
                    os.close(child)
            elif stat.S_ISREG(before.st_mode):
                try:
                    child = os.open(name, _FILE_FLAGS, dir_fd=directory_fd)
                except OSError:
                    continue
                try:
                    opened = os.fstat(child)
                    if stat.S_ISREG(opened.st_mode) and _same_inode(before, opened):
                        repair(child, uid, gid, regular=True)
                except OSError:
                    pass
                finally:
                    os.close(child)
            # Links, sockets, devices: left alone.

    try:
        st = os.fstat(root_fd)
        if st.st_uid != 0:  # root-owned box: nothing to hand back to
            walk(root_fd, 0, st.st_uid, st.st_gid)
    except (OSError, _Budget):
        pass
    finally:
        os.close(root_fd)
    return fixed


def at_exit(box: Path = BOX) -> None:
    """Register hand_back for the end of this process when it runs as root."""
    if hasattr(os, "geteuid") and os.geteuid() == 0 and box.is_dir():
        import atexit

        atexit.register(hand_back, box)
