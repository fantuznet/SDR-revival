"""Small bounded readers for files produced by long-running decoder jobs.

Decoder output is not configuration: a crashed or compromised child can leave
behind a FIFO, a link, a sparse multi-gigabyte file, invalid UTF-8, or a file
that changes while it is read.  Dashboard polling must treat all of those as a
miss, rather than blocking or making process memory depend on the file size.
"""

from __future__ import annotations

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


def _open_regular(path: Path) -> tuple[int, os.stat_result]:
    """Open the final regular file without following a link where supported."""

    try:
        before = path.stat(follow_symlinks=False)
    except OSError as exc:
        raise FileBoundaryError(f"cannot inspect {path}: {exc}") from exc
    if not stat.S_ISREG(before.st_mode):
        raise FileBoundaryError(f"{path} is not a regular file")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise FileBoundaryError(f"cannot safely open {path}: {exc}") from exc
    try:
        opened = os.fstat(fd)
    except OSError as exc:
        os.close(fd)
        raise FileBoundaryError(f"cannot inspect opened file {path}: {exc}") from exc
    if not _same_file(before, opened):
        os.close(fd)
        raise FileBoundaryError(f"{path} changed while it was opened")
    return fd, opened


def read_regular_bytes(path: Path, maximum: int) -> FileData:
    """Read one stable regular file with an exact retained-byte ceiling."""

    if maximum < 0:
        raise ValueError("maximum must be non-negative")
    path = Path(path)
    fd, opened = _open_regular(path)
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
