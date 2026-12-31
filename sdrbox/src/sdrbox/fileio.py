"""Small bounded readers for files produced by long-running decoder jobs.

Decoder output is not configuration: a crashed or compromised child can leave
behind a FIFO, a link, a sparse multi-gigabyte file, invalid UTF-8, or a file
that changes while it is read.  Dashboard polling must treat all of those as a
miss, rather than blocking or making process memory depend on the file size.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import hashlib
import json
import logging
import os
import re
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

READ_CHUNK = 64 * 1024
TAIL_TRIES = 5  # a log can grow between two looks at it
LINE_HEAD = 512  # of a line, when only its start tells what it is
_IS_WINDOWS = os.name == "nt"
WAIT_S = 1.0  # for a file that another program has open, on Windows
log = logging.getLogger(__name__)
# Windows metadata version fields are not consistent across all filesystems
# and virtualization layers. Small files receive an exact bounded digest;
# large files require an NTFS/ReFS USN and fail closed when none is available.
# Entry-count ceilings bound worst-case hashing to 50 MiB (recordings) or
# 100 MiB (housekeeping), rather than hashing multi-gigabyte IQ files.
VERSION_FULL_HASH_BYTES = 1024


class FileBoundaryError(ValueError):
    """A decoder-owned file crossed its type, size, encoding or race boundary."""


def read_only_uri(path: str | Path) -> str:
    """How SQLite opens this database without writing (`sqlite3.connect(..., uri=True)`).

    While nobody has it open, the two files beside it are gone. A reader who may not make
    them in that folder can then only read it as a file that nobody changes."""
    path = Path(path).resolve()
    uri = path.as_uri() + "?mode=ro"
    alone = not any(Path(f"{path}{end}").exists() for end in ("-wal", "-shm"))
    return uri + "&immutable=1" if alone and not os.access(path.parent, os.W_OK) else uri


def is_link_or_junction(path: Path) -> bool:
    """Recognize both POSIX links and Windows directory junctions."""

    path = Path(path)
    return path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)())


def _patiently(do: Callable[[], Any]) -> Any:
    """`do()`, on Windows again for up to a second while another program has the file.

    There a file cannot be replaced while somebody reads it, nor read at the moment it is
    replaced. Elsewhere the same error means that it is not allowed, so it comes at once."""
    end = time.monotonic() + WAIT_S
    while True:
        try:
            return do()
        except PermissionError:
            if not _IS_WINDOWS or time.monotonic() > end:
                raise
            time.sleep(0.01)


def replace(new: str | os.PathLike, path: str | os.PathLike) -> None:
    """`os.replace` for a file that others may read just now. What is in it reaches the
    disk first: after a power cut there is the old file or the new one, never an empty one."""
    with contextlib.suppress(OSError):  # a folder, or a disk that cannot promise it
        fd = os.open(new, os.O_RDWR | getattr(os, "O_BINARY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    _patiently(lambda: os.replace(new, path))


def read_json(path: Path, *, maximum: int | None = None) -> Any:
    """Read the box's own JSON, optionally limiting the bytes read.

    A size violation is an I/O failure. A caller making changes must leave
    that file alone, even if the bytes up to the limit look like valid JSON.
    """
    path = Path(path)

    def read() -> str:
        if maximum is None:
            return path.read_text(encoding="utf-8")
        if maximum < 0:
            raise ValueError("maximum must be non-negative")
        with path.open("rb") as fh:
            data = fh.read(maximum + 1)
        if len(data) > maximum:
            raise OSError(errno.EFBIG, f"exceeds the {maximum}-byte limit", path)
        return data.decode("utf-8")

    try:
        return json.loads(_patiently(read))
    except RecursionError as exc:
        raise ValueError(f"{path} is nested too deeply") from exc


def json_to_change(path: Path, read: Callable[[Path], Any] = read_json) -> Any:
    """The same for somebody who changes it and writes it back. None when there is none.

    A file that cannot be read raises OSError: taken for an empty one, it would be written
    back without all that is in it. A damaged one is kept as `<name>.broken`, so that a
    person can repair it."""
    try:
        return read(path)
    except FileNotFoundError:
        return None
    except ValueError as exc:
        aside = Path(path).with_name(Path(path).name + ".broken")
        replace(path, aside)
        log.warning("%s is damaged (%s). It is kept as %s", path, exc, aside.name)
        return None


@dataclass(frozen=True)
class FileData:
    data: bytes
    stat: os.stat_result


def _same_regular_state(before: os.stat_result, after: os.stat_result) -> bool:
    return (
        stat.S_ISREG(after.st_mode)
        and before.st_dev == after.st_dev
        and before.st_ino == after.st_ino
        and before.st_size == after.st_size
        and before.st_mtime_ns == after.st_mtime_ns
        and before.st_nlink == after.st_nlink
    )


def _same_open_target(before: os.stat_result, opened: os.stat_result) -> bool:
    """Compare a pathname stat with the descriptor opened from that name.

    CPython's Windows path, directory-entry and descriptor stat code paths do
    not expose one portable ``st_ctime`` domain: some preserve legacy creation
    time while others can expose the filesystem change time. File ID, volume,
    birth time and content metadata are shared by both views, so use those for
    this one cross-API comparison. POSIX retains the stricter ctime check.
    """

    if not _same_regular_state(before, opened):
        return False
    if not _IS_WINDOWS:
        return before.st_ctime_ns == opened.st_ctime_ns
    before_birth = getattr(before, "st_birthtime_ns", None)
    opened_birth = getattr(opened, "st_birthtime_ns", None)
    return before_birth is None or opened_birth is None or before_birth == opened_birth


def _same_file(before: os.stat_result, after: os.stat_result) -> bool:
    """Compare two descriptor snapshots, including the real change time."""

    return _same_regular_state(before, after) and before.st_ctime_ns == after.st_ctime_ns


@functools.cache
def _windows_api():
    """Load the small Win32 file API surface once, only on Windows."""

    if not _IS_WINDOWS:  # pragma: no cover - callers guard this
        raise OSError("Windows file APIs are unavailable")
    import ctypes
    import msvcrt
    from ctypes import wintypes
    from types import SimpleNamespace

    class FileBasicInfo(ctypes.Structure):
        _fields_ = (
            ("CreationTime", ctypes.c_longlong),
            ("LastAccessTime", ctypes.c_longlong),
            ("LastWriteTime", ctypes.c_longlong),
            ("ChangeTime", ctypes.c_longlong),
            ("FileAttributes", wintypes.DWORD),
        )

    class FileRenameInfo(ctypes.Structure):
        _fields_ = (
            ("Flags", wintypes.DWORD),
            ("RootDirectory", wintypes.HANDLE),
            ("FileNameLength", wintypes.DWORD),
            ("FileName", ctypes.c_wchar * 1),
        )

    create_file = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    create_file.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    create_file.restype = wintypes.HANDLE
    close_handle = ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL
    get_information = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
    get_information.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    get_information.restype = wintypes.BOOL
    set_information = ctypes.WinDLL("kernel32", use_last_error=True).SetFileInformationByHandle
    set_information.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    set_information.restype = wintypes.BOOL
    device_io_control = ctypes.WinDLL("kernel32", use_last_error=True).DeviceIoControl
    device_io_control.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    )
    device_io_control.restype = wintypes.BOOL
    return SimpleNamespace(
        ctypes=ctypes,
        msvcrt=msvcrt,
        DWORD=wintypes.DWORD,
        FileBasicInfo=FileBasicInfo,
        FileRenameInfo=FileRenameInfo,
        create_file=create_file,
        close_handle=close_handle,
        get_information=get_information,
        set_information=set_information,
        device_io_control=device_io_control,
    )


def _windows_error(path: Path | None = None) -> OSError:
    api = _windows_api()
    error = api.ctypes.get_last_error()
    return OSError(error, api.ctypes.FormatError(error), os.fspath(path) if path else None)


def _bounded_content_fingerprint(fd: int, current: os.stat_result) -> str:
    """Hash one small file in full without moving the caller's descriptor."""

    size = current.st_size
    if size > VERSION_FULL_HASH_BYTES:
        raise OSError(
            errno.ENOTSUP,
            "an exact content digest would exceed the bounded hash budget",
        )
    digest = hashlib.blake2b(digest_size=20)
    identity = f"{current.st_dev}:{current.st_ino}:{size}".encode()
    digest.update(identity)
    position = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        remaining = size
        while remaining:
            data = os.read(fd, min(READ_CHUNK, remaining))
            if not data:
                raise OSError("file changed while its exact digest was read")
            digest.update(data)
            remaining -= len(data)
    finally:
        os.lseek(fd, position, os.SEEK_SET)
    return digest.hexdigest()


def _windows_usn(fd: int) -> int | None:
    """Read the NTFS/ReFS update sequence number.

    Filesystems without a positive per-file USN are an expected compatibility
    case and return ``None``. Permission, I/O and malformed-record failures
    remain errors: silently downgrading those would turn a fail-closed identity
    check into a best-effort one. An administrator can delete and recreate the
    volume journal (and raw-volume writers can bypass it); those privileged
    mutations are outside this service-owned-file race boundary.
    """

    api = _windows_api()
    # A USN record contains metadata plus one filename component; 4 KiB is
    # comfortably above the Windows maximum filename record while avoiding a
    # 64 KiB allocation for every entry in a large recordings inventory.
    output = api.ctypes.create_string_buffer(4096)
    returned = api.DWORD()
    handle = api.msvcrt.get_osfhandle(fd)
    if not api.device_io_control(
        handle,
        0x000900EB,  # FSCTL_READ_FILE_USN_DATA
        None,
        0,
        output,
        len(output),
        api.ctypes.byref(returned),
        None,
    ):
        error = api.ctypes.get_last_error()
        # ERROR_INVALID_FUNCTION / NOT_SUPPORTED / INVALID_PARAMETER are the
        # normal responses on filesystems that do not implement this FSCTL.
        # The two journal errors are transient but also mean that no stable
        # USN can be used; large files consequently fail closed below.
        if error in {1, 50, 87, 1178, 1179}:
            return None
        raise _windows_error()
    raw = output.raw[: returned.value]
    if len(raw) < 32:
        raise OSError("filesystem returned a truncated file USN record")
    record_length = int.from_bytes(raw[0:4], "little")
    major = int.from_bytes(raw[4:6], "little")
    usn_offset = 24 if major == 2 else 40 if major == 3 else -1
    if record_length > len(raw) or usn_offset < 0 or usn_offset + 8 > record_length:
        raise OSError("filesystem returned an invalid file USN record")
    usn = int.from_bytes(raw[usn_offset : usn_offset + 8], "little", signed=True)
    # Microsoft permits a successful record with File.Usn == 0 when no usable
    # journal is active. Negative values are not valid change tokens either.
    return usn if usn > 0 else None


def _windows_change_time(fd: int) -> int:
    api = _windows_api()
    info = api.FileBasicInfo()
    handle = api.msvcrt.get_osfhandle(fd)
    if not api.get_information(
        handle,
        0,  # FileBasicInfo
        api.ctypes.byref(info),
        api.ctypes.sizeof(info),
    ):
        raise _windows_error()
    return int(info.ChangeTime)


def descriptor_change_token(fd: int) -> str:
    """Return an exact, bounded version token for a pinned file.

    POSIX ctime provides the version boundary directly.  On Windows, an
    NTFS/ReFS per-file USN provides the constant-time boundary for large IQ
    files.  Files small enough for the named hash budget are read completely,
    which also supports filesystems without a USN.  A large file without a USN
    is rejected rather than represented by a probabilistic content sample.
    """

    current = os.fstat(fd)
    if not _IS_WINDOWS:
        return f"posix:{current.st_ctime_ns}"
    change_before = _windows_change_time(fd)
    usn_before = _windows_usn(fd)
    # A working per-file journal is both exact and constant-time. Only take
    # the complete small-file digest when that primitive is unavailable.
    fingerprint_before = (
        _bounded_content_fingerprint(fd, current)
        if usn_before is None and current.st_size <= VERSION_FULL_HASH_BYTES
        else None
    )
    if usn_before is None and fingerprint_before is None:
        raise OSError(
            errno.ENOTSUP,
            "large-file revalidation requires a filesystem file-change journal",
        )
    after = os.fstat(fd)
    change_after = _windows_change_time(fd)
    usn_after = _windows_usn(fd)
    fingerprint_after = (
        _bounded_content_fingerprint(fd, after)
        if usn_before is None and after.st_size <= VERSION_FULL_HASH_BYTES
        else None
    )
    if (
        not _same_regular_state(current, after)
        or change_before != change_after
        or usn_before != usn_after
        or fingerprint_before != fingerprint_after
    ):
        raise OSError("file changed while its version token was read")
    usn = "none" if usn_after is None else str(usn_after)
    fingerprint = "journal" if fingerprint_after is None else fingerprint_after
    return f"windows:{change_after}:{usn}:{fingerprint}"


def rename_open_file(fd: int, destination: Path, *, replace: bool = False) -> None:
    """Rename the exact open Windows file without releasing its identity pin."""

    if not _IS_WINDOWS:  # pragma: no cover - portable callers use os.rename
        raise OSError("handle-based rename is only available on Windows")
    api = _windows_api()
    encoded = os.path.abspath(destination).encode("utf-16-le")
    offset = api.FileRenameInfo.FileName.offset
    buffer = api.ctypes.create_string_buffer(api.ctypes.sizeof(api.FileRenameInfo) + len(encoded))
    info = api.FileRenameInfo.from_buffer(buffer)
    # FileRenameInfoEx plus POSIX semantics permits replacing a destination
    # that remains open with FILE_SHARE_DELETE.  This is the Windows analogue
    # of renameat(2) while retaining both identity pins.
    replace_if_exists = 0x00000001
    posix_semantics = 0x00000002
    info.Flags = posix_semantics
    if replace:
        info.Flags |= replace_if_exists
    info.RootDirectory = None
    info.FileNameLength = len(encoded)
    api.ctypes.memmove(api.ctypes.addressof(buffer) + offset, encoded, len(encoded))
    handle = api.msvcrt.get_osfhandle(fd)
    if not api.set_information(
        handle,
        22,  # FileRenameInfoEx
        buffer,
        len(buffer),
    ):
        raise _windows_error(Path(destination))


def delete_open_file(fd: int) -> None:
    """Mark the exact open Windows file for deletion.

    The namespace entry can remain visible until this descriptor closes on
    some Windows/filesystem combinations. Callers retain the identity pin for
    their whole transaction and close it before reporting completion.
    """

    if not _IS_WINDOWS:  # pragma: no cover - portable callers use unlink
        raise OSError("handle-based deletion is only available on Windows")
    api = _windows_api()
    flags = api.ctypes.c_uint32(0x00000001 | 0x00000002 | 0x00000010)
    handle = api.msvcrt.get_osfhandle(fd)
    if not api.set_information(
        handle,
        21,  # FileDispositionInfoEx
        api.ctypes.byref(flags),
        api.ctypes.sizeof(flags),
    ):
        raise _windows_error()


def open_readonly_shared(path: Path, *, delete_access: bool = False) -> int:
    """Open a read-only file descriptor that does not block Windows rename/delete.

    CRT ``open`` handles do not reliably include ``FILE_SHARE_DELETE``.  A
    recording held for identity validation would then prevent the very atomic
    rename/unlink operation it was intended to protect.  Native Windows opens
    explicitly share read, write and delete; POSIX keeps its no-follow open.
    The caller must still compare the returned descriptor with a pre-open
    pathname snapshot and close it.
    """

    path = Path(path)
    if not _IS_WINDOWS:
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        return os.open(path, flags)

    api = _windows_api()
    generic_read = 0x80000000
    delete = 0x00010000
    synchronize = 0x00100000
    share_read = 0x00000001
    share_write = 0x00000002
    share_delete = 0x00000004
    # Destructive operations first acquire an exclusive-against-writers pin.
    # Existing writers make the open fail, and no writer can enter between the
    # final change-token validation and rename/delete. Monitoring reads remain
    # cooperative with active decoder writers.
    share = share_read | share_delete
    if not delete_access:
        share |= share_write
    open_existing = 3
    # Open the final reparse point itself.  A pre-open link check plus the
    # post-open file-ID comparison below then rejects a swapped-in link.
    open_reparse_point = 0x00200000
    sequential_scan = 0x08000000
    handle = api.create_file(
        os.fspath(path),
        generic_read | (delete | synchronize if delete_access else 0),
        share,
        None,
        open_existing,
        open_reparse_point | sequential_scan,
        None,
    )
    invalid_handle = api.ctypes.c_void_p(-1).value
    if handle == invalid_handle:
        raise _windows_error(path)
    try:
        return api.msvcrt.open_osfhandle(int(handle), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except BaseException:
        api.close_handle(handle)
        raise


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


def _only_grew(before: os.stat_result, after: os.stat_result) -> bool:
    """The same regular file, unchanged or with something appended to it."""

    return _same_file(before, after) or (
        stat.S_ISREG(after.st_mode)
        and before.st_dev == after.st_dev
        and before.st_ino == after.st_ino
        and before.st_nlink == after.st_nlink
        and before.st_size < after.st_size
    )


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
            if is_link_or_junction(parent):
                raise FileBoundaryError(f"{path} is not a regular file (refusing a link)")
        before = absolute.stat(follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode):
            raise FileBoundaryError(f"{path} is not a regular file")
        fd = open_readonly_shared(absolute) if _IS_WINDOWS else os.open(absolute, flags)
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
            if is_link_or_junction(parent):
                raise FileBoundaryError(f"{path} is not a regular file (refusing a link)")
        before = absolute.stat(follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode):
            raise FileBoundaryError(f"{path} is not a regular file")
        fd = open_readonly_shared(absolute) if _IS_WINDOWS else os.open(absolute, flags)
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
    if not _same_open_target(before, opened):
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


def read_shared_rooted(root: Path, path: Path, maximum: int) -> FileData:
    """Worker-only read. Retry a short sharing conflict, rechecking the entire path."""

    def read() -> FileData:
        try:
            return read_regular_bytes_rooted(root, path, maximum)
        except FileBoundaryError as exc:
            # The rooted opener wraps OS failures. Preserve denial as an I/O
            # error so a recovery worker can keep its pending request.
            if isinstance(exc.__cause__, PermissionError):
                raise exc.__cause__ from None
            raise

    return _patiently(read)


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


def _read_tail(path: Path, maximum: int) -> tuple[int, bytes]:
    """The last ``maximum`` bytes of a regular file and where they begin."""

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
        if not _only_grew(opened, os.fstat(fd)):
            raise FileBoundaryError(f"{path} changed while its tail was read")
    finally:
        os.close(fd)
    return start, bytes(data)


def read_tail_lines(path: Path, maximum: int, limit: int) -> list[bytes]:
    """The lines of :func:`read_tail`, for a caller that needs no more of the file."""

    return read_tail(path, maximum, limit)[1]


def read_tail(path: Path, maximum: int, limit: int) -> tuple[int, list[bytes]]:
    """At most the newest ``limit`` complete lines from a bounded tail, and
    where in the file the first of them begins.

    When the byte window begins inside a line, that partial first line is
    discarded. A final unterminated line is retained. Invalid UTF-8 remains as
    bytes so the format parser can reject only that record, not the whole log.
    A decoder may append to its log meanwhile: the window stays where it began.
    """

    if maximum < 0 or limit < 0:
        raise ValueError("tail limits must be non-negative")
    if maximum == 0 or limit == 0:
        return 0, []
    path = Path(path)
    for tries_left in reversed(range(TAIL_TRIES)):
        try:
            start, raw = _read_tail(path, maximum)
            break
        except FileBoundaryError:
            if not tries_left:
                raise
    if start:
        partial, separator, raw = raw.partition(b"\n")
        if not separator:
            return start, []
        start += len(partial) + 1
    lines = raw.splitlines(keepends=True)
    start += sum(map(len, lines[:-limit]))
    return start, [line.rstrip(b"\r\n") for line in lines[-limit:]]


def find_line_back(
    path: Path, marker: bytes, form: re.Pattern[bytes], maximum: int, before: int | None = None
) -> re.Match[bytes] | None:
    """The last line that holds ``marker`` and has ``form``, or None.

    Looks at the ``maximum`` bytes before the offset ``before`` (the end of the
    file when None), from the end on. ``form`` is matched at the start of the
    line and sees at most ``LINE_HEAD`` bytes of it."""

    fd, opened = _open_regular(Path(path))
    try:
        end = opened.st_size if before is None else before
        if end > opened.st_size:
            return None  # another file by now
        floor = max(0, end - maximum)
        rest = b""  # of the line that goes on in the chunk read before
        while end > floor:
            begin = max(floor, end - READ_CHUNK)
            os.lseek(fd, begin, os.SEEK_SET)
            data = bytearray()
            while len(data) < end - begin:
                chunk = os.read(fd, end - begin - len(data))
                if not chunk:
                    return None  # cut off meanwhile
                data.extend(chunk)
            data += rest
            at = len(data)
            while (at := data.rfind(marker, 0, at)) >= 0:
                at = data.rfind(b"\n", 0, at) + 1
                if not at and begin:
                    break  # the line begins further up
                if match := form.match(bytes(data[at : at + LINE_HEAD])):
                    return match
            rest = bytes(data[: data.find(b"\n") + 1 or len(data)][:LINE_HEAD])
            end = begin
    finally:
        os.close(fd)
    return None
