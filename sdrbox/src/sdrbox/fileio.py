"""Small bounded readers for files produced by long-running decoder jobs.

Decoder output is not configuration: a crashed or compromised child can leave
behind a FIFO, a link, a sparse multi-gigabyte file, invalid UTF-8, or a file
that changes while it is read.  Dashboard polling must treat all of those as a
miss, rather than blocking or making process memory depend on the file size.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

READ_CHUNK = 64 * 1024


class FileBoundaryError(ValueError):
    """A decoder-owned file crossed its type, size, encoding or race boundary."""


@dataclass(frozen=True)
class FileData:
    data: bytes
    stat: os.stat_result


def _same_file(before: os.stat_result, after: os.stat_result) -> bool:
    return (
        stat.S_ISREG(after.st_mode)
        and before.st_dev == after.st_dev
        and before.st_ino == after.st_ino
        and before.st_size == after.st_size
        and before.st_mtime_ns == after.st_mtime_ns
        and before.st_ctime_ns == after.st_ctime_ns
    )


def _same_directory(before: os.stat_result, after: os.stat_result) -> bool:
    return (
        stat.S_ISDIR(before.st_mode)
        and stat.S_ISDIR(after.st_mode)
        and before.st_dev == after.st_dev
        and before.st_ino == after.st_ino
    )


def dirfd_available() -> bool:
    needed = (os.open, os.stat)
    return (
        os.name == "posix"
        and hasattr(os, "O_DIRECTORY")
        and hasattr(os, "O_NOFOLLOW")
        and all(function in os.supports_dir_fd for function in needed)
    )


def _safe_component(component: str) -> str:
    """Return one basename-only component (also a CodeQL path sanitizer)."""

    safe = os.path.basename(component)
    if safe != component or safe in ("", ".", "..") or os.sep in safe:
        raise FileBoundaryError(f"unsafe path component {component!r}")
    if os.altsep and os.altsep in safe:
        raise FileBoundaryError(f"unsafe path component {component!r}")
    return safe


def anchored_path(root: Path, path: Path) -> Path:
    """Normalize ``path`` and require it to stay below the trusted ``root``.

    The lexical boundary is followed by no-link component traversal on POSIX
    and explicit link rejection in the portable fallback.  Keeping the
    normalization and prefix guard here also makes the trust transition
    visible to static path-injection analysis.
    """

    base = os.path.abspath(os.fspath(root))
    candidate = os.path.abspath(os.fspath(path))
    if candidate == base:
        return Path(base)
    prefix = base.rstrip("/\\") + os.sep
    if not candidate.startswith(prefix):
        raise FileBoundaryError(f"{path} is outside trusted root {root}")
    return Path(candidate)


@contextlib.contextmanager
def open_directory_fd(path: Path):
    """Hold one existing POSIX directory through a no-follow component walk."""

    absolute = Path(os.path.abspath(path))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    directory_fd = os.open(os.sep, flags)
    try:
        for raw in absolute.parts[1:]:
            component = _safe_component(raw)
            before = os.stat(component, dir_fd=directory_fd, follow_symlinks=False)
            child_fd = os.open(component, flags, dir_fd=directory_fd)
            opened = os.fstat(child_fd)
            if not _same_directory(before, opened):
                os.close(child_fd)
                raise FileBoundaryError(f"directory changed while opening {path}")
            os.close(directory_fd)
            directory_fd = child_fd
        yield directory_fd
    except OSError as exc:
        raise FileBoundaryError(f"cannot safely open directory {path}: {exc}") from exc
    finally:
        os.close(directory_fd)


@contextlib.contextmanager
def _open_parent(path: Path):
    """Hold every POSIX ancestor without following a renamed link."""

    absolute = Path(os.path.abspath(path))
    name = _safe_component(absolute.name)
    with open_directory_fd(absolute.parent) as directory_fd:
        yield directory_fd, name


def _open_regular_dirfd(path: Path, flags: int) -> tuple[int, os.stat_result]:
    """Open a regular file relative to its held, no-follow POSIX parent."""

    with _open_parent(path) as (parent_fd, name):
        try:
            before = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            if not stat.S_ISREG(before.st_mode):
                raise FileBoundaryError(f"{path} is not a regular file")
            fd = os.open(name, flags, dir_fd=parent_fd)
        except OSError as exc:
            raise FileBoundaryError(f"cannot safely open {path}: {exc}") from exc
    return fd, before


def _open_regular_portable(path: Path, flags: int) -> tuple[int, os.stat_result]:
    """Open one intentional portable path; no request-derived root is accepted."""

    absolute = Path(os.path.abspath(path))
    _safe_component(absolute.name)
    try:
        for parent in (absolute, *absolute.parents[:-1]):
            if parent.is_symlink():
                raise FileBoundaryError(f"refusing a link in {path}")
        before = absolute.stat(follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode):
            raise FileBoundaryError(f"{path} is not a regular file")
        fd = os.open(absolute, flags)
    except OSError as exc:
        raise FileBoundaryError(f"cannot safely open {path}: {exc}") from exc
    return fd, before


def _open_regular_portable_rooted(root: Path, path: Path, flags: int) -> tuple[int, os.stat_result]:
    """Open a portable path rebuilt only below its explicit trusted root."""

    base = Path(os.path.abspath(root))
    candidate = anchored_path(base, path)
    relative = candidate.relative_to(base)
    components = []
    for raw in relative.parts:
        component = os.path.basename(raw)
        if component != raw or component in ("", ".", ".."):
            raise FileBoundaryError(f"unsafe path component {raw!r}")
        components.append(component)
    absolute = base.joinpath(*components)
    try:
        for parent in (absolute, *absolute.parents[:-1]):
            if parent.is_symlink():
                raise FileBoundaryError(f"refusing a link in {path}")
        before = absolute.stat(follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode):
            raise FileBoundaryError(f"{path} is not a regular file")
        fd = os.open(absolute, flags)
    except OSError as exc:
        raise FileBoundaryError(f"cannot safely open {path}: {exc}") from exc
    return fd, before


def _finish_regular_open(path: Path, fd: int, before: os.stat_result) -> tuple[int, os.stat_result]:
    """Verify that an opened descriptor still names the inspected file."""

    try:
        opened = os.fstat(fd)
    except OSError as exc:
        os.close(fd)
        raise FileBoundaryError(f"cannot inspect opened file {path}: {exc}") from exc
    if not _same_file(before, opened):
        os.close(fd)
        raise FileBoundaryError(f"{path} changed while it was opened")
    return fd, opened


def _open_regular(path: Path) -> tuple[int, os.stat_result]:
    """Open one intentional path; rooted request paths use the separate helper."""

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    if dirfd_available():
        fd, before = _open_regular_dirfd(path, flags)
    else:
        fd, before = _open_regular_portable(path, flags)
    return _finish_regular_open(path, fd, before)


def _open_regular_rooted(root: Path, path: Path) -> tuple[int, os.stat_result]:
    """Open one path only after anchoring it below an explicit trusted root."""

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    if dirfd_available():
        safe = anchored_path(root, path)
        fd, before = _open_regular_dirfd(safe, flags)
    else:
        fd, before = _open_regular_portable_rooted(root, path, flags)
    return _finish_regular_open(path, fd, before)


def _read_opened_regular(path: Path, maximum: int, fd: int, opened: os.stat_result) -> FileData:
    """Read and revalidate an already boundary-checked regular-file descriptor."""

    try:
        if opened.st_size > maximum:
            raise FileBoundaryError(f"{path} exceeds the {maximum}-byte limit")
        data = bytearray()
        while len(data) <= maximum:
            chunk = os.read(fd, min(READ_CHUNK, maximum + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        if len(data) > maximum:
            raise FileBoundaryError(f"{path} exceeds the {maximum}-byte limit")
        after = os.fstat(fd)
        if not _same_file(opened, after):
            raise FileBoundaryError(f"{path} changed while it was read")
        return FileData(bytes(data), after)
    finally:
        os.close(fd)


def read_regular_bytes(path: Path, maximum: int) -> FileData:
    """Read one intentional stable regular file with an exact byte ceiling."""

    if maximum < 0:
        raise ValueError("maximum must be non-negative")
    path = Path(path)
    fd, opened = _open_regular(path)
    return _read_opened_regular(path, maximum, fd, opened)


def read_regular_bytes_rooted(root: Path, path: Path, maximum: int) -> FileData:
    """Read one stable regular file constrained below ``root``.

    This is deliberately a separate entry point from :func:`read_regular_bytes`:
    request-derived paths can only reach the rooted opener and never merge into
    the portable intentional-path reader.
    """

    if maximum < 0:
        raise ValueError("maximum must be non-negative")
    root = Path(root)
    path = Path(path)
    fd, opened = _open_regular_rooted(root, path)
    return _read_opened_regular(path, maximum, fd, opened)


def read_json_object(path: Path, maximum: int) -> tuple[dict[str, Any], os.stat_result]:
    """Read a bounded, stable UTF-8 JSON object and its pinned file identity."""

    result = read_regular_bytes(path, maximum)
    try:
        value = json.loads(result.data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise FileBoundaryError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise FileBoundaryError(f"{path} does not contain a JSON object")
    return value, result.stat


def read_tail_lines(path: Path, maximum: int, limit: int) -> list[bytes]:
    """Return at most the newest ``limit`` complete lines from a bounded tail.

    When the byte window begins inside a line, that partial first line is
    discarded. A final unterminated line is retained. Invalid UTF-8 remains as
    bytes so the format parser can reject only that record, not the whole log.
    """

    if maximum < 0 or limit < 0:
        raise ValueError("tail limits must be non-negative")
    if maximum == 0 or limit == 0:
        return []
    path = Path(path)
    fd, opened = _open_regular(path)
    try:
        start = max(0, opened.st_size - maximum)
        os.lseek(fd, start, os.SEEK_SET)
        data = bytearray()
        while len(data) < maximum:
            chunk = os.read(fd, min(READ_CHUNK, maximum - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        after = os.fstat(fd)
        if not _same_file(opened, after):
            raise FileBoundaryError(f"{path} changed while its tail was read")
    finally:
        os.close(fd)
    raw = bytes(data)
    if start:
        _partial, separator, raw = raw.partition(b"\n")
        if not separator:
            return []
    return raw.splitlines()[-limit:]
