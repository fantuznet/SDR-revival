"""Clean up recordings: what fills the data folder, and deleting it safely.

The dashboard's "Clean up recordings" panel and `sdrbox recordings` show,
per folder under the data folder (SDR_DATA, /srv/sdr by default), how many
recordings there are, how big and how old, and delete the ones you pick:

    iq/          raw IQ from recorder stations (record-iq.sh)
    recordings/  sdrdsp recordings and workbench captures
    captures/    workbench captures copied to the data disk
    audio/       audio files of sdrdsp stations
    satellites/  satellite passes
    decoded/     decoder output files
    hunt/        signal hunter catches
    tdoa/ tdoa-node/   TDOA recordings
    invent/      output of the experiments

Never listed, never deleted: projects/ (your keepers), backups/,
profiles/, validation/, state/ and anything outside these folders.

Deleting is always two steps: a preview lists exactly which files would go
(with a token for that list), and the delete only runs with that token, so
a file that appeared or changed in between stops it. Kept in any case:
files changed in the last 15 minutes (a recording still being written), a
SigMF recording with annotations or ``"sdrbox:keep": true`` (the Keep
button sets it) and every folder holding a ``.keep`` file. A SigMF
recording's .sigmf-meta and .sigmf-data go together.

    sdrbox recordings [list]                          sizes per folder
    sdrbox recordings clean --older-than 14d          what would go
    sdrbox recordings clean --older-than 14d --folder iq --yes
    sdrbox recordings keep <id>                       protect a SigMF recording

Turn the dashboard's delete off with ``recordings: {allow_delete: false}``
in the stations file.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import math
import os
import secrets
import shutil
import stat
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from . import backup, fileio

_IS_WINDOWS = os.name == "nt"

FOLDERS: dict[str, str] = {
    "iq": "Raw IQ from recorder stations",
    "recordings": "sdrdsp recordings and workbench captures",
    "captures": "Workbench captures",
    "audio": "Audio of sdrdsp stations",
    "satellites": "Satellite passes",
    "decoded": "Decoder output files",
    "hunt": "Signal hunter catches",
    "tdoa": "TDOA recordings",
    "tdoa-node": "TDOA node recordings",
    "invent": "Experiment output",
}
MIN_AGE_S = 15 * 60
MAX_LISTED = 500
CACHE_S = 30.0

# A recordings tree is operator-controlled data, but the dashboard walks it on
# behalf of every authenticated browser.  Keep one scan predictable on small
# hosts even if a decoder goes wild or an untrusted archive created a very deep
# or very large tree.  The overview reports when one of these limits was hit;
# cleanup refuses to act on an incomplete view.
MAX_SCAN_ENTRIES_TOTAL = 50_000
MAX_SCAN_ENTRIES_PER_FOLDER = 10_000
MAX_SCAN_ITEMS_PER_FOLDER = 5_000
MAX_SCAN_DEPTH = 12
MAX_METADATA_BYTES = 4 * 1024 * 1024
MAX_METADATA_TOTAL_BYTES = 64 * 1024 * 1024


class RecordingsError(ValueError):
    pass


class ScanCancelled(RuntimeError):
    """A caller stopped an in-progress recordings scan."""


class _MetadataError(ValueError):
    pass


@dataclass
class _ScanBudget:
    remaining: int

    def take(self) -> bool:
        if self.remaining <= 0:
            return False
        self.remaining -= 1
        return True


@dataclass
class _MetadataBudget:
    remaining: int

    def take(self, amount: int) -> None:
        if amount > self.remaining:
            raise _MetadataError("metadata scan byte limit reached")
        self.remaining -= amount


@dataclass
class _ScanStatus:
    entries: int = 0
    retained: int = 0
    reasons: set[str] = field(default_factory=set)

    def result(self) -> dict[str, Any]:
        return {
            "entries": self.entries,
            "retained": self.retained,
            "truncated": bool(self.reasons),
            "reasons": sorted(self.reasons),
        }


@dataclass(frozen=True)
class _File:
    path: Path
    size: int
    modified: float
    modified_ns: int
    changed_ns: str
    birth_ns: int | None
    device: int
    inode: int
    mode: int
    links: int


@dataclass(frozen=True)
class _HeldFile:
    parent_fd: int
    fd: int
    name: str
    current: os.stat_result
    ancestor_fds: tuple[int, ...]
    path: Path
    ancestor_paths: tuple[Path, ...]
    ancestor_inodes: tuple[tuple[int, int], ...]


def _same_path_file(ref: _File, current: os.stat_result) -> bool:
    return (
        stat.S_ISREG(current.st_mode)
        and current.st_dev == ref.device
        and current.st_ino == ref.inode
        and current.st_size == ref.size
        and current.st_mtime_ns == ref.modified_ns
        and _same_path_change(ref, current)
        and current.st_nlink == ref.links == 1
    )


def _same_open_file(ref: _File, current: os.stat_result, fd: int) -> bool:
    """Revalidate both pathname identity and the descriptor change stamp."""

    return _same_path_file(ref, current) and fileio.descriptor_change_token(fd) == ref.changed_ns


def _same_staged_file(ref: _File, current: os.stat_result) -> bool:
    """A rename updates ctime, while content identity must remain unchanged."""

    return (
        stat.S_ISREG(current.st_mode)
        and current.st_dev == ref.device
        and current.st_ino == ref.inode
        and current.st_size == ref.size
        and current.st_mtime_ns == ref.modified_ns
        and _recording_generation_ns(current) == ref.birth_ns
        and current.st_nlink == ref.links == 1
    )


def _recording_generation_ns(current: os.stat_result) -> int | None:
    """A generation stamp comparable between Windows stat and fstat.

    On Windows CPython exposes creation time as pathname ``st_ctime`` and the
    filesystem change time as descriptor ``st_ctime``.  Birth time is stable
    in both views and, together with the volume/file ID, detects replacement.
    POSIX retains its stronger metadata-change check.
    """

    if _IS_WINDOWS:
        return getattr(current, "st_birthtime_ns", None)
    return None


def _same_path_change(ref: _File, current: os.stat_result) -> bool:
    if _IS_WINDOWS:
        return _recording_generation_ns(current) == ref.birth_ns
    return f"posix:{current.st_ctime_ns}" == ref.changed_ns


def _scan_entry_stat(entry: os.DirEntry) -> os.stat_result:
    """Return a complete identity snapshot for one scanned entry.

    Windows ``DirEntry.stat(follow_symlinks=False)`` is populated from
    FindFirstFile data: its device, file ID and link count are zero.  A real
    pathname stat supplies the values required by preview tokens and later
    mutation revalidation.
    """

    if _IS_WINDOWS:
        return os.stat(entry.path, follow_symlinks=False)
    return entry.stat(follow_symlinks=False)


def _scan_entry_identity(entry: os.DirEntry) -> tuple[os.stat_result, str, int | None]:
    """Capture path identity plus a true descriptor change timestamp."""

    current = _scan_entry_stat(entry)
    if not _IS_WINDOWS:
        return current, f"posix:{current.st_ctime_ns}", None
    fd = fileio.open_readonly_shared(Path(entry.path))
    try:
        opened = os.fstat(fd)
        if not fileio._same_open_target(current, opened):
            raise fileio.FileBoundaryError(f"{entry.path} changed during recording scan")
        return current, fileio.descriptor_change_token(fd), _recording_generation_ns(opened)
    finally:
        os.close(fd)


def _relative_parts(relative: str) -> tuple[str, ...]:
    path = PurePosixPath(relative)
    parts = path.parts
    if (
        path.is_absolute()
        or len(parts) < 2
        or parts[0] not in FOLDERS
        or any(part in ("", ".", "..") or "\\" in part for part in parts)
    ):
        raise RecordingsError(f"unsafe recording path {relative!r}")
    return parts


def _keep_exists(directory_fd: int) -> bool:
    try:
        os.stat(".keep", dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


@contextlib.contextmanager
def _open_allowed_parent(data: Path, relative: str, *, require_unkept: bool = False):
    """Hold a no-follow parent below one of the explicitly allowed folders."""

    parts = _relative_parts(relative)
    if not backup._secure_dirfd_available():
        raise RecordingsError("this platform cannot safely modify the recordings tree")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    flags |= getattr(os, "O_CLOEXEC", 0)
    try:
        with backup._directory_source(data) as root_fd:
            directory_fds = [os.dup(root_fd)]
            try:
                for part in parts[:-1]:
                    directory_fd = directory_fds[-1]
                    before = os.stat(part, dir_fd=directory_fd, follow_symlinks=False)
                    child_fd = os.open(part, flags, dir_fd=directory_fd)
                    opened = os.fstat(child_fd)
                    if not stat.S_ISDIR(opened.st_mode) or not backup._same_inode(before, opened):
                        os.close(child_fd)
                        raise RecordingsError(f"recording parent changed while opening {relative}")
                    directory_fds.append(child_fd)
                    if require_unkept and _keep_exists(child_fd):
                        raise RecordingsError(f"{relative}: protected by a .keep file")
                yield directory_fds[-1], parts[-1], tuple(directory_fds[1:])
            finally:
                for directory_fd in reversed(directory_fds):
                    os.close(directory_fd)
    except backup.RestoreError as exc:
        raise RecordingsError(f"cannot safely open {relative}: {exc}") from exc


@contextlib.contextmanager
def _open_recording(data: Path, relative: str, expected: _File, *, require_unkept: bool = False):
    """Open exactly the regular, single-link inode recorded by the preview."""

    try:
        expected_relative = expected.path.relative_to(data).as_posix()
    except ValueError:
        raise RecordingsError(f"{relative}: preview path is outside the data folder") from None
    if expected_relative != relative:
        raise RecordingsError(f"{relative}: preview identity does not match the requested path")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    if not backup._secure_dirfd_available():
        parts = _relative_parts(relative)
        target = data.joinpath(*parts)
        ancestors = tuple(data.joinpath(*parts[:depth]) for depth in range(len(parts)))
        ancestor_inodes = []
        try:
            for directory in ancestors:
                current_dir = directory.stat(follow_symlinks=False)
                if fileio.is_link_or_junction(directory) or not stat.S_ISDIR(current_dir.st_mode):
                    raise RecordingsError(f"unsafe recording parent for {relative}")
                ancestor_inodes.append((current_dir.st_dev, current_dir.st_ino))
                if directory != data and require_unkept and os.path.lexists(directory / ".keep"):
                    raise RecordingsError(f"{relative}: protected by a .keep file")
            current = target.stat(follow_symlinks=False)
            if not _same_path_file(expected, current) or fileio.is_link_or_junction(target):
                raise RecordingsError(f"{relative}: recording changed after preview")
            fd = fileio.open_readonly_shared(target, delete_access=True)
        except OSError as exc:
            raise RecordingsError(f"{relative}: cannot safely open recording: {exc}") from exc
        try:
            opened = os.fstat(fd)
            if not _same_open_file(expected, opened, fd) or not backup._same_inode(current, opened):
                raise RecordingsError(f"{relative}: recording changed while being opened")
            yield _HeldFile(
                -1,
                fd,
                target.name,
                opened,
                (),
                target,
                ancestors,
                tuple(ancestor_inodes),
            )
        finally:
            with contextlib.suppress(OSError):
                os.close(fd)
        return
    with _open_allowed_parent(data, relative, require_unkept=require_unkept) as (
        parent_fd,
        name,
        ancestor_fds,
    ):
        try:
            current = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            if not _same_path_file(expected, current):
                raise RecordingsError(f"{relative}: recording changed after preview")
            fd = os.open(name, flags, dir_fd=parent_fd)
        except OSError as exc:
            raise RecordingsError(f"{relative}: cannot safely open recording: {exc}") from exc
        try:
            opened = os.fstat(fd)
            if not _same_open_file(expected, opened, fd) or not backup._same_inode(current, opened):
                raise RecordingsError(f"{relative}: recording changed while being opened")
            yield _HeldFile(
                parent_fd,
                fd,
                name,
                opened,
                ancestor_fds,
                data / relative,
                (),
                (),
            )
        finally:
            os.close(fd)


def _portable_parent_unchanged(opened: _HeldFile) -> None:
    for directory, identity in zip(opened.ancestor_paths, opened.ancestor_inodes, strict=True):
        current = directory.stat(follow_symlinks=False)
        if (
            fileio.is_link_or_junction(directory)
            or not stat.S_ISDIR(current.st_mode)
            or (current.st_dev, current.st_ino) != identity
        ):
            raise RecordingsError(f"recording parent changed for {opened.path}")


def _entry_path(opened: _HeldFile, name: str) -> Path:
    _portable_parent_unchanged(opened)
    return opened.path.parent / name


def _entry_stat(opened: _HeldFile, name: str) -> os.stat_result:
    if opened.parent_fd >= 0:
        return os.stat(name, dir_fd=opened.parent_fd, follow_symlinks=False)
    return _entry_path(opened, name).stat(follow_symlinks=False)


def _entry_rename(opened: _HeldFile, source: str, destination: str) -> None:
    if opened.parent_fd >= 0:
        os.rename(
            source,
            destination,
            src_dir_fd=opened.parent_fd,
            dst_dir_fd=opened.parent_fd,
        )
    else:
        os.replace(_entry_path(opened, source), _entry_path(opened, destination))


def _entry_link(opened: _HeldFile, source: str, destination: str) -> None:
    if opened.parent_fd >= 0:
        os.link(
            source,
            destination,
            src_dir_fd=opened.parent_fd,
            dst_dir_fd=opened.parent_fd,
            follow_symlinks=False,
        )
    else:
        os.link(_entry_path(opened, source), _entry_path(opened, destination))


def _entry_unlink(opened: _HeldFile, name: str) -> None:
    if opened.parent_fd >= 0:
        os.unlink(name, dir_fd=opened.parent_fd)
    else:
        _entry_path(opened, name).unlink()


def _entry_replace(opened: _HeldFile, source: str, destination: str) -> None:
    if opened.parent_fd >= 0:
        os.replace(
            source,
            destination,
            src_dir_fd=opened.parent_fd,
            dst_dir_fd=opened.parent_fd,
        )
    else:
        os.replace(_entry_path(opened, source), _entry_path(opened, destination))


def _held_is_kept(opened: _HeldFile) -> bool:
    if opened.parent_fd >= 0:
        return any(_keep_exists(fd) for fd in opened.ancestor_fds)
    _portable_parent_unchanged(opened)
    return any(os.path.lexists(directory / ".keep") for directory in opened.ancestor_paths[1:])


def _protection(doc: dict[str, Any]) -> str | None:
    if (doc.get("global") or {}).get("sdrbox:keep"):
        return "kept"
    if doc.get("annotations"):
        return "annotated"
    return None


def _stage_name(opened: _HeldFile) -> str:
    for _ in range(100):
        candidate = f".{opened.name}.sdrbox-delete-{secrets.token_hex(12)}"
        try:
            _entry_stat(opened, candidate)
        except FileNotFoundError:
            return candidate
    raise RecordingsError(f"cannot reserve a deletion stage for {opened.path}")


def _stage_recording(opened: _HeldFile, staged_name: str) -> None:
    """Atomically move one pinned recording to its hidden deletion name."""

    if _IS_WINDOWS and opened.parent_fd < 0:
        fileio.rename_open_file(
            opened.fd,
            _entry_path(opened, staged_name),
            replace=False,
        )
    else:
        _entry_rename(opened, opened.name, staged_name)


def _rollback_staged(
    staged: list[tuple[str, _HeldFile, str, _File, str | None]],
) -> list[str]:
    """Put validated staged files back without overwriting a raced entry."""

    errors = []
    for relative, opened, staged_name, expected, change_token in reversed(staged):
        try:
            current = _entry_stat(opened, staged_name)
            if not _same_staged_file(expected, current) or (
                change_token is not None
                and fileio.descriptor_change_token(opened.fd) != change_token
            ):
                errors.append(f"{relative}: staged recording changed; retained as {staged_name}")
                continue
            if _IS_WINDOWS and opened.parent_fd < 0:
                # Rename the still-pinned staged inode and fail if a writer
                # recreated the public name. No path-open race is introduced.
                fileio.rename_open_file(
                    opened.fd,
                    _entry_path(opened, opened.name),
                    replace=False,
                )
            else:
                # link(2) fails atomically if a writer recreated the public
                # name; unlike rename it cannot overwrite that writer's entry.
                _entry_link(opened, staged_name, opened.name)
                _entry_unlink(opened, staged_name)
        except (OSError, RecordingsError) as exc:
            errors.append(f"{relative}: rollback retained {staged_name}: {exc}")
    return errors


def _revalidate_item_protection(item: dict, held: list[_HeldFile]) -> None:
    if any(_held_is_kept(opened) for opened in held):
        raise RecordingsError(f"{item['name']}: protected by a .keep file")
    if not item["sigmf"]:
        return
    for relative, opened in zip(item["files"], held, strict=True):
        if not relative.endswith(".sigmf-meta"):
            continue
        try:
            protected = _protection(_load_meta_fd(opened.fd))
        except _MetadataError as exc:
            raise RecordingsError(
                f"{relative}: metadata protection cannot be established: {exc}"
            ) from None
        if protected:
            raise RecordingsError(f"{relative}: recording became {protected}")
        return
    raise RecordingsError(f"{item['name']}: SigMF metadata disappeared")


def _sigmf_key(p: Path) -> Path:
    name = p.name
    for suffix in (".sigmf-data", ".sigmf-meta"):
        if name.endswith(suffix):
            return p.with_name(name[: -len(suffix)])
    return p


def _decode_meta(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_METADATA_BYTES:
        raise _MetadataError("metadata too large")
    try:
        doc = json.loads(raw)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise _MetadataError("metadata is not valid JSON") from exc
    if not isinstance(doc, dict):
        raise _MetadataError("metadata is not a JSON object")
    if "global" in doc and not isinstance(doc["global"], dict):
        raise _MetadataError("metadata global section is not a JSON object")
    if "annotations" in doc and not isinstance(doc["annotations"], list):
        raise _MetadataError("metadata annotations section is not a JSON array")
    return doc


def _load_meta_fd(fd: int, budget: _MetadataBudget | None = None) -> dict[str, Any]:
    """Read bounded SigMF metadata from one already pinned regular inode."""

    try:
        size = os.fstat(fd).st_size
        if size > MAX_METADATA_BYTES:
            raise _MetadataError("metadata too large")
        if budget is not None:
            budget.take(size)
        os.lseek(fd, 0, os.SEEK_SET)
        with os.fdopen(os.dup(fd), "rb") as fh:
            raw = fh.read(size + 1)
        if len(raw) > size:
            raise _MetadataError("metadata grew past the reserved byte limit")
        if len(raw) < size:
            raise _MetadataError("metadata shrank during the scan")
    except OSError as exc:
        raise _MetadataError(f"metadata cannot be read: {exc}") from exc
    return _decode_meta(raw)


def _descriptor_matches_bytes(fd: int, expected: bytes) -> bool:
    """Compare one writer-excluded descriptor with bounded expected bytes.

    This is used across the Windows writable-handle close/reopen boundary.
    Closing the last writer can legitimately advance NTFS USN and ChangeTime,
    so those tokens are not comparable across the close. The reopened handle
    excludes writers; exact bytes plus stable descriptor state therefore give
    a deterministic boundary without weakening the publication race check.
    """

    if len(expected) > MAX_METADATA_BYTES:
        return False
    before = os.fstat(fd)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size != len(expected):
        return False
    position = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        offset = 0
        while offset < len(expected):
            chunk = os.read(fd, min(64 * 1024, len(expected) - offset))
            if not chunk or chunk != expected[offset : offset + len(chunk)]:
                return False
            offset += len(chunk)
        if os.read(fd, 1):
            return False
        return fileio._same_file(before, os.fstat(fd))
    finally:
        os.lseek(fd, position, os.SEEK_SET)


def _load_meta(meta: _File, budget: _MetadataBudget) -> dict[str, Any]:
    """Read one SigMF document without allowing metadata to exhaust memory."""

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = fileio.open_readonly_shared(meta.path) if _IS_WINDOWS else os.open(meta.path, flags)
    except OSError as exc:
        raise _MetadataError(f"metadata cannot be read: {exc}") from exc
    try:
        if not _same_open_file(meta, os.fstat(fd), fd):
            raise _MetadataError("metadata changed or is not a single-link regular file")
        doc = _load_meta_fd(fd, budget)
        if not _same_open_file(meta, os.fstat(fd), fd):
            raise _MetadataError("metadata changed during scan")
        return doc
    finally:
        os.close(fd)


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _capture_details(doc: dict, data_file: _File | None) -> dict:
    """Retain only numeric display fields from the existing protection read."""
    from .workbench import capture_seconds

    g = doc.get("global", {})
    caps = doc.get("captures")
    first = caps[0] if isinstance(caps, list) and caps and isinstance(caps[0], dict) else {}
    rate = _number(g.get("core:sample_rate"))
    if rate is not None and rate <= 0:
        rate = None
    size = data_file.size if data_file and data_file.links == 1 else None
    return {
        "frequency": _number(first.get("core:frequency")),
        "sample_rate": rate,
        "seconds": capture_seconds(size, g.get("core:datatype", ""), rate),
    }


def item_id(folder: str, rel: str) -> str:
    return hashlib.sha1(f"{folder}/{rel}".encode()).hexdigest()[:12]


def scan_folder(
    data: Path,
    folder: str,
    now: float | None = None,
    *,
    budget: _ScanBudget | None = None,
    status: _ScanStatus | None = None,
    metadata_budget: _MetadataBudget | None = None,
    cancel: threading.Event | None = None,
) -> list[dict]:
    """Return a bounded view of one folder, with SigMF pairs grouped as one."""

    now = time.time() if now is None else now
    top = data / folder
    if not top.is_dir() or top.is_symlink():
        return []
    budget = budget or _ScanBudget(MAX_SCAN_ENTRIES_TOTAL)
    status = status or _ScanStatus()
    metadata_budget = metadata_budget or _MetadataBudget(MAX_METADATA_TOTAL_BYTES)
    groups: dict[Path, list[_File]] = {}
    kept_dirs: set[Path] = set()
    stack: list[tuple[Path, int]] = [(top, 0)]
    stop = False
    while stack and not stop:
        rootp, depth = stack.pop()
        if cancel is not None and cancel.is_set():
            raise ScanCancelled("recordings scan cancelled")
        try:
            iterator = os.scandir(rootp)
        except OSError:
            status.reasons.add("unreadable")
            continue
        with iterator:
            for entry in iterator:
                if cancel is not None and cancel.is_set():
                    raise ScanCancelled("recordings scan cancelled")
                if status.entries >= MAX_SCAN_ENTRIES_PER_FOLDER:
                    status.reasons.add("folder entry limit")
                    stop = True
                    break
                if not budget.take():
                    status.reasons.add("total entry limit")
                    stop = True
                    break
                status.entries += 1
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if depth >= MAX_SCAN_DEPTH:
                            status.reasons.add("depth limit")
                        else:
                            stack.append((Path(entry.path), depth + 1))
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                except OSError:
                    status.reasons.add("unreadable")
                    continue
                if entry.name == ".keep":
                    kept_dirs.add(rootp)
                    continue
                if entry.name.startswith("."):
                    continue
                try:
                    st, changed_ns, birth_ns = _scan_entry_identity(entry)
                except OSError as exc:
                    status.reasons.add(
                        "filesystem change journal required"
                        if exc.errno == errno.ENOTSUP
                        else "unreadable"
                    )
                    continue
                except fileio.FileBoundaryError:
                    status.reasons.add("unreadable")
                    continue
                p = Path(entry.path)
                groups.setdefault(_sigmf_key(p), []).append(
                    _File(
                        p,
                        st.st_size,
                        st.st_mtime,
                        st.st_mtime_ns,
                        changed_ns,
                        birth_ns,
                        st.st_dev,
                        st.st_ino,
                        st.st_mode,
                        st.st_nlink,
                    )
                )

    # When a folder contains more results than the dashboard can safely retain,
    # prefer the newest ones.  This keeps the common monitoring view useful and
    # is deterministic for equal mtimes; cleanup still refuses this partial view.
    ordered = sorted(
        groups.items(),
        key=lambda item: (-max(f.modified for f in item[1]), item[0].relative_to(top).as_posix()),
    )
    if len(ordered) > MAX_SCAN_ITEMS_PER_FOLDER:
        status.reasons.add("item limit")
        ordered = ordered[:MAX_SCAN_ITEMS_PER_FOLDER]
    out = []
    for key, files in ordered:
        if cancel is not None and cancel.is_set():
            raise ScanCancelled("recordings scan cancelled")
        paths = {f.path: f for f in files}
        rel = key.relative_to(top).as_posix()
        meta = Path(str(key) + ".sigmf-meta")
        sigmf = meta in paths
        why = None
        details = {}
        if sigmf:
            try:
                doc = _load_meta(paths[meta], metadata_budget)
            except _MetadataError as exc:
                # Fail closed if the keep flag or annotations could not be inspected.
                why = str(exc)
                if why == "metadata scan byte limit reached":
                    status.reasons.add("metadata byte limit")
            else:
                why = _protection(doc)
                details = _capture_details(doc, paths.get(meta.with_suffix(".sigmf-data")))
        if any(key.parent == k or key.parent.is_relative_to(k) for k in kept_dirs):
            why = ".keep folder"
        mtime = max(f.modified for f in files)
        out.append(
            {
                "id": item_id(folder, rel),
                "folder": folder,
                "name": rel + (".sigmf" if sigmf else ""),
                "files": sorted(p.relative_to(data).as_posix() for p in paths),
                "_refs": {f.path.relative_to(data).as_posix(): f for f in files},
                "bytes": sum(f.size for f in files),
                "modified": mtime,
                "age_s": max(0.0, now - mtime),
                "sigmf": sigmf,
                **details,
                "protected": why,
                "recent": now - mtime < MIN_AGE_S,
            }
        )
    status.retained = len(out)
    return out


def summary(
    data: Path,
    items_by_folder: dict[str, list[dict]],
    scan_status: dict[str, dict[str, Any]] | None = None,
) -> dict:
    folders = []
    for name, desc in FOLDERS.items():
        items = items_by_folder.get(name, [])
        state = (scan_status or {}).get(name, {})
        folders.append(
            {
                "name": name,
                "description": desc,
                "exists": (data / name).is_dir(),
                "count": len(items),
                "bytes": sum(i["bytes"] for i in items),
                "protected": sum(1 for i in items if i["protected"]),
                "oldest": min((i["modified"] for i in items), default=None),
                "newest": max((i["modified"] for i in items), default=None),
                "truncated": bool(state.get("truncated", False)),
                "scan": state,
            }
        )
    disk = None
    with contextlib.suppress(OSError):
        u = shutil.disk_usage(data)
        disk = {"free": u.free, "total": u.total, "used": u.used}
    return {
        "data_dir": str(data),
        "disk": disk,
        "folders": folders,
        "bytes": sum(f["bytes"] for f in folders),
        "count": sum(f["count"] for f in folders),
        "truncated": any(f["truncated"] for f in folders),
        "scan_limits": {
            "total_entries": MAX_SCAN_ENTRIES_TOTAL,
            "folder_entries": MAX_SCAN_ENTRIES_PER_FOLDER,
            "folder_items": MAX_SCAN_ITEMS_PER_FOLDER,
            "depth": MAX_SCAN_DEPTH,
            "metadata_bytes": MAX_METADATA_BYTES,
            "metadata_total_bytes": MAX_METADATA_TOTAL_BYTES,
        },
    }


def _token(items: Iterable[dict]) -> str:
    h = hashlib.sha256()
    for i in sorted(items, key=lambda x: x["id"]):
        h.update(f"{i['id']}:{i['bytes']}:{i['modified']}\n".encode())
        for relative, ref in sorted(i.get("_refs", {}).items()):
            h.update(
                f"{relative}:{ref.device}:{ref.inode}:{ref.mode}:{ref.links}:"
                f"{ref.size}:{ref.modified_ns}:{ref.changed_ns}:{ref.birth_ns}\n".encode()
            )
    return h.hexdigest()[:16]


def _public_item(item: dict) -> dict:
    return {key: value for key, value in item.items() if not key.startswith("_")}


class Recordings:
    def __init__(self, data: Path):
        self.data = Path(os.path.abspath(data))
        self._lock = threading.Lock()
        self._cache: tuple[float, dict[str, list[dict]], dict[str, dict[str, Any]]] | None = None
        self._scan_status: dict[str, dict[str, Any]] = {}

    def scan(
        self,
        fresh: bool = False,
        now: float | None = None,
        cancel: threading.Event | None = None,
    ) -> dict[str, list[dict]]:
        found = self._scan(fresh=fresh, now=now, cancel=cancel)[0]
        return {folder: [_public_item(item) for item in items] for folder, items in found.items()}

    def _scan(
        self,
        fresh: bool = False,
        now: float | None = None,
        cancel: threading.Event | None = None,
    ) -> tuple[dict[str, list[dict]], dict[str, dict[str, Any]]]:
        now = time.time() if now is None else now
        if cancel is not None and cancel.is_set():
            raise ScanCancelled("recordings scan cancelled")
        with self._lock:
            if not fresh and self._cache and now - self._cache[0] < CACHE_S:
                self._scan_status = self._cache[2]
                return self._cache[1], self._cache[2]
        budget = _ScanBudget(MAX_SCAN_ENTRIES_TOTAL)
        metadata_budget = _MetadataBudget(MAX_METADATA_TOTAL_BYTES)
        found: dict[str, list[dict]] = {}
        statuses: dict[str, dict[str, Any]] = {}
        for folder in FOLDERS:
            state = _ScanStatus()
            found[folder] = scan_folder(
                self.data,
                folder,
                now,
                budget=budget,
                status=state,
                metadata_budget=metadata_budget,
                cancel=cancel,
            )
            statuses[folder] = state.result()
        with self._lock:
            self._cache = (now, found, statuses)
            self._scan_status = statuses
        return found, statuses

    def overview(self) -> dict:
        found, statuses = self._scan(fresh=True)
        return summary(self.data, found, statuses)

    def scan_status(self, folder: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._scan_status.get(folder, {}))

    def items(self, folder: str, sort: str = "oldest", limit: int = 200) -> list[dict]:
        if folder not in FOLDERS:
            raise RecordingsError(f"folder must be one of {', '.join(FOLDERS)}")
        items = list(self.scan().get(folder, []))
        if sort == "largest":
            items.sort(key=lambda i: -i["bytes"])
        elif sort == "newest":
            items.sort(key=lambda i: -i["modified"])
        else:
            items.sort(key=lambda i: i["modified"])
        return items[: max(1, min(limit, MAX_LISTED))]

    def plan(
        self,
        folders: list[str] | None = None,
        older_than_s: float | None = None,
        ids: list[str] | None = None,
        larger_than: int | None = None,
        now: float | None = None,
    ) -> dict:
        """What a delete with these choices would remove (nothing is touched)."""
        full = self._plan(folders, older_than_s, ids, larger_than, now)
        return {
            **full,
            "items": [_public_item(item) for item in full["items"][:MAX_LISTED]],
        }

    def _plan(self, folders=None, older_than_s=None, ids=None, larger_than=None, now=None) -> dict:
        folders = folders or list(FOLDERS)
        bad = [f for f in folders if f not in FOLDERS]
        if bad:
            raise RecordingsError(f"not a recordings folder: {', '.join(bad)}")
        if not ids and older_than_s is None and larger_than is None:
            raise RecordingsError("pick recordings, an age (older than) or a size")
        found, statuses = self._scan(fresh=True, now=now)
        incomplete = [f for f in folders if statuses.get(f, {}).get("truncated")]
        if incomplete:
            raise RecordingsError(
                "recordings scan limit reached in "
                + ", ".join(incomplete)
                + "; no cleanup was planned"
            )
        want = set(ids or [])
        chosen, skipped = [], {"protected": 0, "recent": 0}
        for f in folders:
            for i in found.get(f, []):
                if want and i["id"] not in want:
                    continue
                if older_than_s is not None and i["age_s"] < older_than_s:
                    continue
                if larger_than is not None and i["bytes"] < larger_than:
                    continue
                if i["protected"]:
                    skipped["protected"] += 1
                    continue
                if i["recent"]:
                    skipped["recent"] += 1
                    continue
                chosen.append(i)
        chosen.sort(key=lambda i: i["modified"])
        return {
            "count": len(chosen),
            "bytes": sum(i["bytes"] for i in chosen),
            "skipped": skipped,
            "items": chosen,
            "token": _token(chosen),
        }

    def delete(self, token: str, **choices: Any) -> dict:
        """Delete what plan(**choices) lists, only if it still matches the token."""
        plan = self._plan(**{"now": None, **choices})
        if not token or token != plan["token"]:
            raise RecordingsError("the recordings changed since the preview: preview again")
        freed, deleted, errors = 0, 0, []
        for item in plan["items"]:
            held: list[_HeldFile] = []
            stack = contextlib.ExitStack()
            try:
                for rel in item["files"]:
                    expected = item["_refs"].get(rel)
                    if expected is None:
                        raise RecordingsError(f"{rel}: no preview identity")
                    held.append(
                        stack.enter_context(
                            _open_recording(
                                self.data,
                                rel,
                                expected,
                                require_unkept=True,
                            )
                        )
                    )
                _revalidate_item_protection(item, held)
            except (OSError, RecordingsError) as exc:
                stack.close()
                errors.append(str(exc))
                continue
            staged: list[tuple[str, _HeldFile, str, _File, str | None]] = []
            try:
                for rel, opened in zip(item["files"], held, strict=True):
                    expected = item["_refs"][rel]
                    current = _entry_stat(opened, opened.name)
                    if (
                        not _same_path_file(expected, current)
                        or not backup._same_inode(opened.current, current)
                        or not _same_open_file(expected, os.fstat(opened.fd), opened.fd)
                    ):
                        raise RecordingsError(f"{rel}: recording changed before deletion")
                    staged_name = _stage_name(opened)
                    _stage_recording(opened, staged_name)
                    # Append before querying the post-rename token so even a
                    # token API failure is rolled back through the exact held
                    # handle rather than leaving an untracked tombstone.
                    staged.append((rel, opened, staged_name, expected, None))
                    staged_change = fileio.descriptor_change_token(opened.fd)
                    staged[-1] = (rel, opened, staged_name, expected, staged_change)
                    staged_current = _entry_stat(opened, staged_name)
                    if not _same_staged_file(expected, staged_current) or not backup._same_inode(
                        opened.current, staged_current
                    ):
                        raise RecordingsError(f"{rel}: recording changed while being staged")
                # A .keep or SigMF protection update that arrived after the
                # preview aborts the whole item while every member can still
                # be restored to its public name.
                _revalidate_item_protection(item, held)
                for rel, opened, staged_name, expected, staged_change in staged:
                    current = _entry_stat(opened, staged_name)
                    if not _same_staged_file(expected, current) or (
                        fileio.descriptor_change_token(opened.fd) != staged_change
                    ):
                        raise RecordingsError(f"{rel}: staged recording changed before commit")
            except (OSError, RecordingsError) as exc:
                errors.append(str(exc))
                errors.extend(_rollback_staged(staged))
                stack.close()
                continue
            committed = 0
            for rel, opened, staged_name, expected, _staged_change in staged:
                try:
                    if _IS_WINDOWS and opened.parent_fd < 0:
                        fileio.delete_open_file(opened.fd)
                    else:
                        _entry_unlink(opened, staged_name)
                    committed += expected.size
                except (OSError, RecordingsError) as exc:
                    # All public item names are already absent: restoring only
                    # this hidden tombstone would expose a partial SigMF pair.
                    # Leave it hidden for a later cleanup and report that its
                    # bytes have not actually been freed.
                    errors.append(f"{rel}: hidden deletion stage {staged_name} remains: {exc}")
            stack.close()
            freed += committed
            deleted += 1
            self._prune(item["files"][0], item["folder"])
        with self._lock:
            self._cache = None
        return {"deleted": deleted, "freed_bytes": freed, "errors": errors[:50]}

    def _prune(self, relative: str, folder: str) -> None:
        """Remove folders the delete left empty (iq/2026-12-01/), up to the folder itself."""
        parts = list(PurePosixPath(relative).parts[:-1])
        while len(parts) > 1 and parts[0] == folder:
            if not backup._secure_dirfd_available():
                # Portable controllers do not cross a privilege boundary.
                # rmdir removes only this empty directory entry (never its
                # contents), while explicit no-link ancestor checks prevent a
                # junction/symlink from redirecting the cleanup.
                target = self.data.joinpath(*parts)
                try:
                    ancestors = [self.data.joinpath(*parts[:depth]) for depth in range(len(parts))]
                    if any(fileio.is_link_or_junction(path) for path in (*ancestors, target)):
                        return
                    current = target.stat(follow_symlinks=False)
                    if not stat.S_ISDIR(current.st_mode):
                        return
                    target.rmdir()
                except OSError:
                    return
                parts.pop()
                continue
            directory = PurePosixPath(*parts).as_posix()
            try:
                with _open_allowed_parent(self.data, directory) as (
                    parent_fd,
                    name,
                    _ancestor_fds,
                ):
                    before = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
                    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                    child_fd = os.open(name, flags, dir_fd=parent_fd)
                    try:
                        if not backup._same_inode(before, os.fstat(child_fd)):
                            return
                        os.rmdir(name, dir_fd=parent_fd)
                    finally:
                        os.close(child_fd)
            except (OSError, RecordingsError):
                return
            parts.pop()

    def keep(self, rid: str, keep: bool = True) -> dict:
        """Set or clear "sdrbox:keep" in a SigMF recording's metadata."""
        found, statuses = self._scan(fresh=True)
        for items in found.values():
            for i in items:
                if i["id"] != rid:
                    continue
                if not i["sigmf"]:
                    raise RecordingsError(
                        "only SigMF recordings carry a keep mark; put a .keep file in the folder"
                    )
                relative = next(f for f in i["files"] if f.endswith(".sigmf-meta"))
                expected = i["_refs"][relative]
                try:
                    with _open_recording(self.data, relative, expected) as opened:
                        try:
                            doc = _load_meta_fd(opened.fd)
                        except _MetadataError as exc:
                            raise RecordingsError(f"cannot update {opened.name}: {exc}") from None
                        g = doc.setdefault("global", {})
                        if keep:
                            g["sdrbox:keep"] = True
                        else:
                            g.pop("sdrbox:keep", None)
                        encoded = json.dumps(doc, indent=2).encode()
                        if len(encoded) > MAX_METADATA_BYTES:
                            raise RecordingsError(
                                f"cannot update {opened.name}: metadata too large"
                            )
                        temp_name = f".{opened.name}.sdrbox-{secrets.token_hex(12)}"
                        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                        flags |= getattr(os, "O_NOFOLLOW", 0)
                        flags |= getattr(os, "O_CLOEXEC", 0)
                        temp_fd = (
                            os.open(temp_name, flags, 0o600, dir_fd=opened.parent_fd)
                            if opened.parent_fd >= 0
                            else os.open(_entry_path(opened, temp_name), flags, 0o600)
                        )
                        temp_open = True
                        try:
                            with os.fdopen(os.dup(temp_fd), "wb") as fh:
                                fh.write(encoded)
                                fh.flush()
                                os.fsync(fh.fileno())
                            mode = stat.S_IMODE(opened.current.st_mode)
                            if hasattr(os, "fchmod"):
                                os.fchmod(temp_fd, mode)
                            else:
                                os.chmod(_entry_path(opened, temp_name), mode)
                            if hasattr(os, "geteuid") and os.geteuid() == 0:
                                os.fchown(temp_fd, opened.current.st_uid, opened.current.st_gid)
                            # A keep mark is not a new recording.
                            timestamps = (opened.current.st_atime_ns, opened.current.st_mtime_ns)
                            if opened.parent_fd >= 0:
                                os.utime(temp_fd, ns=timestamps)
                            else:
                                os.utime(_entry_path(opened, temp_name), ns=timestamps)
                            os.fsync(temp_fd)
                            temporary = os.fstat(temp_fd)
                            named = _entry_stat(opened, temp_name)
                            if (
                                not stat.S_ISREG(named.st_mode)
                                or named.st_nlink != 1
                                or temporary.st_nlink != 1
                                or not backup._same_inode(named, temporary)
                            ):
                                raise RecordingsError("temporary metadata file was replaced")
                            current = _entry_stat(opened, opened.name)
                            if (
                                not _same_path_file(expected, current)
                                or not backup._same_inode(opened.current, current)
                                or not _same_open_file(expected, os.fstat(opened.fd), opened.fd)
                            ):
                                raise RecordingsError(
                                    f"{relative}: metadata changed before publication"
                                )
                            # Windows CRT-created handles do not necessarily
                            # share delete access.  The destination recording
                            # remains pinned by its explicitly shared handle;
                            # close only the fully written/revalidated temp
                            # source before the atomic replacement.
                            if _IS_WINDOWS:
                                os.close(temp_fd)
                                temp_open = False
                                source_path = _entry_path(opened, temp_name)
                                source_fd = fileio.open_readonly_shared(
                                    source_path, delete_access=True
                                )
                                try:
                                    reopened = os.fstat(source_fd)
                                    if (
                                        not stat.S_ISREG(reopened.st_mode)
                                        or not backup._same_inode(temporary, reopened)
                                        or temporary.st_size != reopened.st_size
                                        or reopened.st_nlink != 1
                                        or temporary.st_nlink != 1
                                        or getattr(temporary, "st_birthtime_ns", None)
                                        != getattr(reopened, "st_birthtime_ns", None)
                                        or stat.S_IMODE(temporary.st_mode)
                                        != stat.S_IMODE(reopened.st_mode)
                                        or not _descriptor_matches_bytes(source_fd, encoded)
                                    ):
                                        raise RecordingsError(
                                            "temporary metadata file changed before publication"
                                        )
                                    fileio.rename_open_file(
                                        source_fd,
                                        _entry_path(opened, opened.name),
                                        replace=True,
                                    )
                                finally:
                                    os.close(source_fd)
                            else:
                                _entry_replace(opened, temp_name, opened.name)
                            temp_name = ""
                            installed = _entry_stat(opened, opened.name)
                            if not backup._same_inode(installed, temporary):
                                raise RecordingsError("published metadata file was replaced")
                            if opened.parent_fd >= 0:
                                with contextlib.suppress(OSError):
                                    os.fsync(opened.parent_fd)
                        finally:
                            if temp_open:
                                os.close(temp_fd)
                            if temp_name:
                                with contextlib.suppress(FileNotFoundError):
                                    _entry_unlink(opened, temp_name)
                except OSError as exc:
                    raise RecordingsError(f"cannot update {relative}: {exc}") from exc
                with self._lock:
                    self._cache = None
                return {"id": rid, "keep": keep}
        if any(s.get("truncated") for s in statuses.values()):
            raise RecordingsError("recordings scan limit reached; cannot safely locate recording")
        raise RecordingsError(f"no recording {rid!r}")


def parse_size(text: str | None) -> int | None:
    if not text:
        return None
    t = str(text).strip().upper().removesuffix("B")
    mult = {"K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12}
    try:
        if t and t[-1] in mult:
            return int(float(t[:-1]) * mult[t[-1]])
        return int(float(t))
    except (ValueError, OverflowError):
        raise RecordingsError(f"bad size {text!r}: use 500M, 2G") from None


def parse_age(text: str | None) -> float | None:
    """Seconds from 12h / 14d / 2w; a bare number means days."""
    if text in (None, ""):
        return None
    t = str(text).strip().lower()
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}
    try:
        value = float(t[:-1]) * mult[t[-1]] if t[-1] in mult else float(t) * 86400
    except (ValueError, IndexError):
        raise RecordingsError(f"bad age {text!r}: use 12h, 14d") from None
    if not value >= 0 or value == float("inf"):
        raise RecordingsError(f"bad age {text!r}: use 12h, 14d")
    return value


def choices_from(body: dict) -> dict:
    folders = body.get("folders")
    if isinstance(folders, str):
        folders = [f for f in folders.split(",") if f]
    ids = body.get("ids")
    if not isinstance(folders or [], list) or not isinstance(ids or [], list):
        raise RecordingsError("folders and ids are lists")
    return {
        "folders": [str(f) for f in folders] if folders else None,
        "older_than_s": parse_age(body.get("older_than")),
        "larger_than": parse_size(body.get("larger_than")),
        "ids": [str(i) for i in ids] if ids else None,
    }


def make_extension(args, config, manager):
    from .extensions import Extension

    conf = (getattr(config, "sections", {}) or {}).get("recordings") or {}
    allow = conf.get("allow_delete", True) is not False

    class CleanupPanel(Extension):
        name = "recordings"
        script = "recordings.js"
        page = "lab"

        def __init__(self):
            self.manager = manager
            self._rec: Recordings | None = None

        @property
        def rec(self) -> Recordings:
            if self._rec is None:
                settings = getattr(self.manager, "settings", None)
                self._rec = Recordings(Path(settings.data_dir))
            return self._rec

        def attach(self, m):
            self.manager = m

        def routes(self, app):
            from fastapi import Body, HTTPException

            def guard(fn, *a, **kw):
                try:
                    return fn(*a, **kw)
                except RecordingsError as exc:
                    code = (
                        409 if "changed" in str(exc) else 404 if "no recording" in str(exc) else 400
                    )
                    raise HTTPException(code, str(exc)) from None

            @app.get("/api/recordings")
            def overview():
                return {**self.rec.overview(), "allow_delete": allow, "min_age_s": MIN_AGE_S}

            @app.get("/api/recordings/items")
            def items(folder: str, sort: str = "oldest", limit: int = 200):
                found = guard(self.rec.items, folder, sort, limit)
                catalog = getattr(self.manager, "capture_catalog", None)
                if catalog is not None:
                    indexed = catalog.indexed_paths()
                    for item in found:
                        if item["sigmf"] and item.get("seconds"):
                            meta = self.rec.data / folder / (item["name"] + "-meta")
                            if meta in indexed:
                                item["capture_id"] = indexed[meta]
                return {"items": found, "scan": self.rec.scan_status(folder)}

            @app.post("/api/recordings/preview")
            def preview(body: dict = Body(...)):  # noqa: B008
                return guard(lambda: self.rec.plan(**choices_from(body)))

            @app.post("/api/recordings/delete")
            def delete(body: dict = Body(...)):  # noqa: B008
                if not allow:
                    raise HTTPException(403, "deleting is off (recordings: allow_delete: false)")
                token = str(body.get("token") or "")
                return guard(lambda: self.rec.delete(token, **choices_from(body)))

            @app.post("/api/recordings/keep")
            def keep(body: dict = Body(...)):  # noqa: B008
                return guard(self.rec.keep, str(body.get("id") or ""), bool(body.get("keep", True)))

    return CleanupPanel()


# -- CLI ------------------------------------------------------------------------


def gb(n: int) -> str:
    return f"{n / 1e9:.2f} GB" if n >= 1e8 else f"{n / 1e6:.1f} MB"


def add_commands(sub) -> None:
    p = sub.add_parser("recordings", help="what fills the data folder; delete old recordings")
    p.add_argument("--data", help="data folder (default SDR_DATA from /etc/sdr-box.conf)")
    rsub = p.add_subparsers(dest="recordings_command")
    ls = rsub.add_parser("list", help="recordings per folder (the default)")
    ls.add_argument("--folder", choices=list(FOLDERS), help="list this folder's recordings")
    ls.add_argument("--sort", choices=("oldest", "newest", "largest"), default="oldest")
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=cmd_list)
    c = rsub.add_parser("clean", help="delete recordings by age, size or folder")
    c.add_argument("--older-than", help="age: 12h, 14d (a bare number is days)")
    c.add_argument("--larger-than", help="size: 500M, 2G")
    c.add_argument("--folder", action="append", choices=list(FOLDERS), help="only this folder")
    c.add_argument("--yes", action="store_true", help="delete (without it: only show)")
    c.set_defaults(func=cmd_clean)
    k = rsub.add_parser("keep", help="protect a SigMF recording from every cleanup")
    k.add_argument("id", help="id from `sdrbox recordings list --folder ...`")
    k.add_argument("--undo", action="store_true", help="remove the keep mark")
    k.set_defaults(func=cmd_keep)
    p.set_defaults(func=cmd_list, folder=None, sort="oldest", json=False)


def _rec(args) -> Recordings:
    from . import storage

    return Recordings(Path(args.data) if args.data else storage.data_dir())


def cmd_list(args, out) -> int:
    rec = _rec(args)
    from .cli import _table

    if args.folder:
        items = rec.items(args.folder, args.sort, MAX_LISTED)
        if args.json:
            for i in items:
                out.write(json.dumps(i) + "\n")
            return 0
        rows = [["ID", "RECORDING", "SIZE", "CHANGED", "NOTE"]]
        for i in items:
            note = i["protected"] or ("being written" if i["recent"] else "")
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(i["modified"]))
            rows.append([i["id"], i["name"], gb(i["bytes"]), when, note])
        _table(rows, out)
        return 0
    s = rec.overview()
    if args.json:
        out.write(json.dumps(s) + "\n")
        return 0
    rows = [["FOLDER", "RECORDINGS", "SIZE", "OLDEST", "KEPT"]]
    for f in s["folders"]:
        if not f["exists"]:
            continue
        oldest = time.strftime("%Y-%m-%d", time.localtime(f["oldest"])) if f["oldest"] else "-"
        rows.append([f["name"], str(f["count"]), gb(f["bytes"]), oldest, str(f["protected"])])
    out.write(f"Data folder {s['data_dir']}")
    if s["disk"]:
        out.write(f": {gb(s['disk']['free'])} free of {gb(s['disk']['total'])}")
    out.write("\n")
    _table(rows, out)
    return 0


def cmd_clean(args, out) -> int:
    rec = _rec(args)
    try:
        choices = {
            "folders": args.folder,
            "older_than_s": parse_age(args.older_than),
            "larger_than": parse_size(args.larger_than),
        }
        plan = rec.plan(**choices)
    except RecordingsError as exc:
        out.write(f"error: {exc}\n")
        return 2
    for i in plan["items"][:50]:
        out.write(f"  {i['folder']}/{i['name']}  {gb(i['bytes'])}\n")
    if plan["count"] > 50:
        out.write(f"  ... and {plan['count'] - 50} more\n")
    sk = plan["skipped"]
    out.write(
        f"{plan['count']} recordings, {gb(plan['bytes'])}"
        f" ({sk['protected']} kept, {sk['recent']} still being written left alone)\n"
    )
    if not plan["count"]:
        return 0
    if not args.yes:
        out.write("Nothing deleted: add --yes to delete them.\n")
        return 0
    res = rec.delete(plan["token"], **choices)
    out.write(f"Deleted {res['deleted']} recordings, freed {gb(res['freed_bytes'])}.\n")
    for e in res["errors"]:
        out.write(f"  {e}\n")
    return 1 if res["errors"] else 0


def cmd_keep(args, out) -> int:
    try:
        _rec(args).keep(args.id, not args.undo)
    except RecordingsError as exc:
        out.write(f"error: {exc}\n")
        return 1
    out.write(("No longer kept" if args.undo else "Kept") + f": {args.id}\n")
    return 0
