"""`sdrbox backup` and `sdrbox restore`: everything that is not in a package.

One .tar.gz holds the stations file and the rest of /etc/sdrbox (the login
token included, so the archive is written readable by its owner only), the
box settings, the TX band limits, OpenWebRX+'s web-configured settings and
users, the calibration and TDOA fixes logs, and a consistent copy of the decoded-message database (SQLite's own
backup, safe while sdrbox writes to it). Recordings are not included:
they are large and have their own retention (/etc/sdr-box.conf).

    sudo sdrbox backup                          ./sdrbox-backup-<host>-<time>.tar.gz
    sudo sdrbox backup --dir /var/backups/sdrbox --keep 8     what the weekly timer runs
    sudo sdrbox restore FILE --verify           check it is whole (checksums, database)
    sudo sdrbox restore FILE --dry-run          list what would be written where
    sudo sdrbox restore FILE                    put it back (existing files are kept
                                                as <name>.before-restore)

Integrity: the manifest records a SHA-256 for every file and the result of
SQLite's integrity check on the database copy. `backup` reads back what it
wrote before it reports success; `restore` refuses an archive whose files do
not match their checksums, and writes each file through a temporary name so
a crash never leaves half a file. Archives from sdrbox 0.6 and older have no
checksums; they still restore.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import json
import os
import platform
import secrets
import sqlite3
import stat
import tarfile
import tempfile
import time
import zlib
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import yaml

from . import __version__
from . import config as cfg
from .paths import native

FORMAT = 1
_TOKEN = native("/etc/sdrbox/token")
# who may transmit, and who logs in (sdrbox/accounts.py)
_TRANSMITTERS = native("/etc/sdrbox/transmitters.json")
_ACCOUNTS = native("/var/lib/sdrbox/accounts.json")
_MESSAGES = native("/var/lib/sdrbox/messages.db")

# Restore input is normally a local backup, but profiles can arrive on removable
# media.  Keep malformed archives from turning a root-run verify/restore into an
# unbounded decompression or allocation.  The limits deliberately leave room for
# a large decoded-message database; member data is streamed below, not held in
# memory.  Changing these constants does not change the archive format.
MAX_ARCHIVE_BYTES = 16 * 1024**3
MAX_EXPANDED_BYTES = 32 * 1024**3
MAX_MEMBER_BYTES = 16 * 1024**3
MAX_MEMBERS = 50_000
MAX_METADATA_BYTES = 8 * 1024**2
MAX_CONFIG_BYTES = 1024**2
MAX_ARCHIVE_NAME_BYTES = 4096
COPY_CHUNK = 1024**2
TAR_BLOCK = 512
TAR_EXTENSION_TYPES = {b"x", b"g", b"L", b"K"}
MAX_BACKUP_DEPTH = 128
SQLITE_BACKUP_TIMEOUT = 15 * 60.0
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")


@dataclass(frozen=True)
class Item:
    name: str
    path: Path
    kind: str  # file | dir | sqlite


def _service_identity() -> tuple[int, set[int]] | None:
    """Identity whose writable configuration paths a root backup may trust."""
    try:
        import pwd

        account = pwd.getpwnam("sdr")
    except (ImportError, KeyError):
        # Source-tree use without an installed service account remains useful
        # to an ordinary user. Root without the account fails closed.
        if not hasattr(os, "geteuid") or os.geteuid() == 0:
            return None
        return os.geteuid(), set(os.getgroups()) | {os.getegid()}
    groups = {account.pw_gid}
    with contextlib.suppress(OSError):
        groups.update(os.getgrouplist(account.pw_name, account.pw_gid))
    return account.pw_uid, groups


def _service_controls(path: Path, *, directory: bool) -> bool:
    """Whether the sdr identity can read/write this no-follow source.

    Paths derived from stations.yaml are untrusted when dashboard editing is
    enabled. Requiring service ownership or a writable service group prevents
    a crafted path from making the root backup archive /etc or /root.
    """
    identity = _service_identity()
    if identity is None:
        return False
    uid, groups = identity
    path = Path(os.path.abspath(path))
    try:
        if directory:
            with _directory_source(path) as fd:
                current = os.fstat(fd)
        elif _secure_dirfd_available():
            with _open_parent_fd(path, create=False) as parent_fd:
                try:
                    current = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
                except FileNotFoundError:
                    current = os.fstat(parent_fd)
                    directory = True
        else:
            try:
                current = path.stat(follow_symlinks=False)
            except FileNotFoundError:
                current = path.parent.stat(follow_symlinks=False)
                directory = True
    except (OSError, RestoreError):
        return False
    if directory and not stat.S_ISDIR(current.st_mode):
        return False
    if not directory and not stat.S_ISREG(current.st_mode):
        return False
    if current.st_mode & 0o002:
        return False
    if current.st_uid == uid:
        access = (current.st_mode >> 6) & 0o7
    elif current.st_gid in groups:
        access = (current.st_mode >> 3) & 0o7
    else:
        return False  # World-writable paths are not a root trust anchor.
    required = 0o7 if directory else 0o6
    return access & required == required


def default_items(config_path: Path) -> list[Item]:
    # Keep the final component: resolving it here would turn a stations-file
    # symlink into an apparently ordinary root-readable source before the
    # no-follow backup boundary sees it.
    config_path = Path(os.path.abspath(config_path))
    items = [
        Item("stations", config_path, "file"),
        Item("sdrbox-etc", native("/etc/sdrbox"), "dir"),
        Item("box-settings", native("/etc/sdr-box.conf"), "file"),
        Item("sdrbox-defaults", Path("/etc/default/sdrbox"), "file"),
        Item("tx-bands", native("/etc/sdrdsp/tx-bands.toml"), "file"),
    ]
    from . import wear

    db = wear.store_path()
    owrx: Path | None = native("/var/lib/openwebrx")
    try:
        with _regular_source(config_path) as (source, source_stat):
            if source_stat.st_size > MAX_CONFIG_BYTES:
                raise RestoreError(f"{config_path}: stations file exceeds {MAX_CONFIG_BYTES} bytes")
            raw = source.read(MAX_CONFIG_BYTES + 1)
            if len(raw) != source_stat.st_size:
                raise RestoreError(f"{config_path}: stations file changed while being read")
            after = os.fstat(source.fileno())
            if (
                not _same_inode(source_stat, after)
                or source_stat.st_mtime_ns != after.st_mtime_ns
                or source_stat.st_ctime_ns != after.st_ctime_ns
            ):
                raise RestoreError(f"{config_path}: stations file changed while being read")
        conf = cfg.parse(yaml.safe_load(raw) or {})
        store = conf.sections.get("store") or {}
        if isinstance(store, dict) and (store.get("path") or store.get("db")):
            requested = Path(os.path.abspath(str(store.get("path") or store["db"])))
            if _service_controls(requested, directory=False):
                db = requested
        ow = conf.sections.get("openwebrx") or {}
        if isinstance(ow, dict) and ow.get("settings"):
            requested = Path(os.path.abspath(str(ow["settings"]))).parent
            if _service_controls(requested, directory=True):
                owrx = requested
    except (
        cfg.ConfigError,
        yaml.YAMLError,
        UnicodeError,
        OSError,
        RecursionError,
        RestoreError,
    ):
        pass  # a broken stations file still gets backed up, with the default paths
    items.append(Item("messages", db, "sqlite"))
    # long-term reception per direction (sdrbox/reception.py), kept beside it
    items.append(Item("reception", db.with_name("reception.db"), "sqlite"))
    # DMR and TETRA networks per hour (sdrbox/nethistory.py)
    items.append(Item("networks", db.with_name("networks.db"), "sqlite"))
    # how much of the time each channel was in use, per hour (sdrbox/occupancy.py)
    items.append(Item("occupancy", db.with_name("occupancy.db"), "sqlite"))
    # lost samples, USB errors and absences of each radio (sdrbox/radiohistory.py)
    items.append(Item("radio-history", db.with_name("radiohistory.db"), "sqlite"))
    items.append(Item("calibration", native("/var/lib/sdrbox/calibration"), "dir"))
    items.append(Item("tdoa-fixes", native("/var/lib/sdrbox/tdoa"), "dir"))
    items.append(Item("tx-audit", native("/var/lib/sdrbox/tx-audit.jsonl"), "file"))
    # best gain per radio and band (sdrbox/gainstore.py)
    items.append(Item("gain", native("/var/lib/sdrbox/gain/tuning.json"), "file"))
    # what was tried on this box's radios (sdrbox/fieldtests.py)
    items.append(Item("field-tests", native("/var/lib/sdrbox/fieldtests.json"), "file"))
    # when health checks failed and when nothing ran (sdrbox/report.py)
    items.append(Item("report", native("/var/lib/sdrbox/report.json"), "file"))
    # who logs in by name; who may transmit is in /etc/sdrbox
    items.append(Item("accounts", _ACCOUNTS, "file"))
    # whether the box may ask anything online by itself (sdrbox/online.py)
    items.append(Item("online", native("/var/lib/sdrbox/online"), "dir"))
    if owrx is not None:
        items.append(Item("openwebrx", owrx, "dir"))
    # /etc/sdrbox holds the stations file in a default install: keep one copy.
    if config_path.parent == native("/etc/sdrbox"):
        items = [i for i in items if i.name != "stations"]
    return items


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes, mode: int = 0o600) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    info.mtime = int(time.time())
    tar.addfile(info, io.BytesIO(data))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class _CreateBudget:
    members: int = 0
    expanded: int = 0
    scanned: int = 0
    metadata: int = 1024

    def add(self, name: str, size: int) -> None:
        if len(name.encode(errors="surrogateescape")) > MAX_ARCHIVE_NAME_BYTES:
            raise RestoreError(
                f"cannot back up an archive name longer than {MAX_ARCHIVE_NAME_BYTES} bytes"
            )
        if size < 0 or size > MAX_MEMBER_BYTES:
            raise RestoreError(
                f"cannot back up {name!r}: {size} bytes exceeds the "
                f"{MAX_MEMBER_BYTES}-byte member limit"
            )
        if self.members >= MAX_MEMBERS:
            raise RestoreError(f"cannot create an archive with more than {MAX_MEMBERS} members")
        if self.expanded + size > MAX_EXPANDED_BYTES:
            raise RestoreError(
                f"cannot create an archive expanding past {MAX_EXPANDED_BYTES} bytes"
            )
        self.members += 1
        self.expanded += size

    def scan(self, path: Path) -> None:
        self.scanned += 1
        if self.scanned > MAX_MEMBERS:
            raise RestoreError(
                f"cannot scan more than {MAX_MEMBERS} entries while backing up {path}"
            )

    def note_manifest(self, *values: str, overhead: int = 64) -> None:
        # json.dumps below may allocate a second copy. Keep the accumulated
        # object bounded before either the dictionary or encoded copy is huge.
        self.metadata += overhead + sum(
            len(json.dumps(value, ensure_ascii=True).encode()) for value in values
        )
        if self.metadata > MAX_METADATA_BYTES:
            raise RestoreError(f"archive manifest exceeds {MAX_METADATA_BYTES} bytes")


class _HashingReader:
    """A bounded file adapter whose digest covers exactly what tar writes."""

    def __init__(self, source, limit: int):
        self.source = source
        self.limit = limit
        self.size = 0
        self.digest = hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        data = self.source.read(size)
        self.size += len(data)
        if self.size > self.limit:
            raise RestoreError(f"archive source grew past {self.limit} bytes")
        self.digest.update(data)
        return data

    def hexdigest(self) -> str:
        return self.digest.hexdigest()


class _BoundedWriter:
    """Proxy that stops compressed output before it can exhaust a filesystem."""

    def __init__(self, destination, limit: int):
        self.destination = destination
        self.limit = limit
        self.size = 0

    def write(self, data: bytes) -> int:
        if self.size + len(data) > self.limit:
            raise RestoreError(f"compressed archive exceeds the {self.limit}-byte limit")
        written = self.destination.write(data)
        self.size += written
        return written

    def __getattr__(self, name):
        return getattr(self.destination, name)


@contextmanager
def _atomic_archive_output(out: Path):
    """Yield a private sibling file and publish it atomically on success."""
    out = Path(os.path.abspath(out))
    if not out.name:
        raise RestoreError(f"refusing archive destination {out}")
    if _secure_dirfd_available():
        with _open_parent_fd(out) as parent_fd:
            try:
                existing = os.stat(out.name, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                existing = None
            if existing is not None and not stat.S_ISREG(existing.st_mode):
                raise RestoreError(f"refusing non-regular archive destination {out}")
            temp_name, temp_fd = _temporary_at(parent_fd, out.name)
            try:
                proc_path = Path(f"/proc/self/fd/{temp_fd}")
                dev_path = Path(f"/dev/fd/{temp_fd}")
                staged = proc_path if proc_path.exists() else dev_path
                if not staged.exists():
                    raise RestoreError("platform cannot verify a pinned archive output")
                with os.fdopen(os.dup(temp_fd), "w+b") as destination:
                    yield destination, staged
                    destination.flush()
                    os.fsync(destination.fileno())
                os.fchmod(temp_fd, 0o600)
                expected = os.fstat(temp_fd)
                named = os.stat(temp_name, dir_fd=parent_fd, follow_symlinks=False)
                if not stat.S_ISREG(named.st_mode) or not _same_inode(expected, named):
                    raise RestoreError(f"temporary archive for {out} was replaced")
                os.replace(
                    temp_name,
                    out.name,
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
        return

    out.parent.mkdir(parents=True, exist_ok=True)
    if out.is_symlink() or (out.exists() and not out.is_file()):
        raise RestoreError(f"refusing non-regular archive destination {out}")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=out.parent, delete=False) as destination:
            temporary = Path(destination.name)
            if hasattr(os, "fchmod"):
                os.fchmod(destination.fileno(), 0o600)
            yield destination, temporary
            destination.flush()
            os.fsync(destination.fileno())
        with contextlib.suppress(OSError):
            os.chmod(temporary, 0o600)
        os.replace(temporary, out)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _tarinfo(name: str, source: os.stat_result) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = tarfile.REGTYPE
    info.size = source.st_size
    info.mode = stat.S_IMODE(source.st_mode)
    info.mtime = int(source.st_mtime)
    info.uid = source.st_uid
    info.gid = source.st_gid
    return info


def _add_open_file(
    tar: tarfile.TarFile,
    source,
    source_stat: os.stat_result,
    name: str,
    budget: _CreateBudget,
    tar_filter: TarFilter | None = None,
) -> str | None:
    info = _tarinfo(name, source_stat)
    if tar_filter is not None:
        filtered = tar_filter(info)
        if filtered is None:
            return None
        info = filtered
    if not info.isfile() or info.size != source_stat.st_size:
        raise RestoreError(f"archive filter changed the type or size of {name!r}")
    budget.add(name, info.size)
    reader = _HashingReader(source, info.size)
    try:
        tar.addfile(info, reader)
    except OSError as exc:
        if exc.errno is not None:
            raise
        # tarfile's "unexpected end of data": the file got shorter.
        raise RestoreError(f"{name!r} changed size while it was being backed up") from exc
    if reader.size != info.size:
        raise RestoreError(f"{name!r} changed size while it was being backed up")
    after = os.fstat(source.fileno())
    if (
        not _same_inode(source_stat, after)
        or after.st_nlink != 1
        or after.st_size != source_stat.st_size
        or after.st_mtime_ns != source_stat.st_mtime_ns
        or after.st_ctime_ns != source_stat.st_ctime_ns
    ):
        raise RestoreError(f"{name!r} changed while it was being backed up")
    return reader.hexdigest()


@contextmanager
def _regular_source(path: Path):
    """Open one regular file without following its final or parent links."""
    path = Path(os.path.abspath(path))
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    fd = None
    try:
        if _secure_dirfd_available():
            with _open_parent_fd(path, create=False) as parent_fd:
                fd = os.open(path.name, flags, dir_fd=parent_fd)
                source_stat = os.fstat(fd)
                if not stat.S_ISREG(source_stat.st_mode):
                    raise RestoreError(f"{path}: backup source is not a regular file")
                if source_stat.st_nlink != 1:
                    raise RestoreError(f"{path}: refusing a multiply linked backup source")
                with os.fdopen(fd, "rb") as source:
                    fd = None
                    yield source, source_stat
        else:
            fd = os.open(path, flags)
            source_stat = os.fstat(fd)
            if not stat.S_ISREG(source_stat.st_mode):
                raise RestoreError(f"{path}: backup source is not a regular file")
            if source_stat.st_nlink != 1:
                raise RestoreError(f"{path}: refusing a multiply linked backup source")
            with os.fdopen(fd, "rb") as source:
                fd = None
                yield source, source_stat
    finally:
        if fd is not None:
            os.close(fd)


@contextmanager
def _directory_source(path: Path):
    """Hold an input directory descriptor so renames cannot redirect a walk."""
    path = Path(os.path.abspath(path))
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    fd = None
    try:
        if _secure_dirfd_available():
            with _open_parent_fd(path, create=False) as parent_fd:
                fd = os.open(path.name, flags, dir_fd=parent_fd)
                yield fd
        else:
            fd = os.open(path, flags)
            yield fd
    finally:
        if fd is not None:
            os.close(fd)


def _same_inode(left: os.stat_result, right: os.stat_result) -> bool:
    return left.st_dev == right.st_dev and left.st_ino == right.st_ino


def _archive_directory(
    tar: tarfile.TarFile,
    root: Path,
    arc: str,
    manifest: dict,
    budget: _CreateBudget,
    tar_filter: TarFilter | None,
) -> None:
    """Walk a directory through held descriptors and archive regular files."""
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    file_flags |= getattr(os, "O_CLOEXEC", 0)
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    dir_flags |= getattr(os, "O_CLOEXEC", 0)

    def walk(directory_fd: int, relative: tuple[str, ...], depth: int) -> None:
        if depth > MAX_BACKUP_DEPTH:
            raise RestoreError(f"cannot back up a directory deeper than {MAX_BACKUP_DEPTH} levels")
        with os.scandir(directory_fd) as entries:
            names = []
            for entry in entries:
                budget.scan(root / Path(*relative) / entry.name)
                names.append(entry.name)
        for name in sorted(names):
            display = root / Path(*relative) / name
            try:
                before = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                budget.note_manifest(str(display), overhead=16)
                manifest["skipped"].append(str(display))
                continue
            if stat.S_ISDIR(before.st_mode):
                try:
                    child_fd = os.open(name, dir_flags, dir_fd=directory_fd)
                except OSError as exc:
                    raise RestoreError(
                        f"{display}: directory changed during backup: {exc}"
                    ) from exc
                try:
                    opened = os.fstat(child_fd)
                    if not stat.S_ISDIR(opened.st_mode) or not _same_inode(before, opened):
                        raise RestoreError(f"{display}: directory changed during backup")
                    walk(child_fd, (*relative, name), depth + 1)
                finally:
                    os.close(child_fd)
                continue
            if not stat.S_ISREG(before.st_mode):
                budget.note_manifest(str(display), overhead=16)
                manifest["skipped"].append(str(display))
                continue
            if before.st_nlink != 1:
                budget.note_manifest(str(display), overhead=16)
                manifest["skipped"].append(str(display))
                continue
            try:
                file_fd = os.open(name, file_flags, dir_fd=directory_fd)
            except OSError as exc:
                raise RestoreError(f"{display}: file changed during backup: {exc}") from exc
            try:
                opened = os.fstat(file_fd)
                if (
                    not stat.S_ISREG(opened.st_mode)
                    or opened.st_nlink != 1
                    or not _same_inode(before, opened)
                ):
                    raise RestoreError(f"{display}: file changed during backup")
                member = f"{arc}/{PurePosixPath(*relative, name).as_posix()}"
                with os.fdopen(file_fd, "rb") as source:
                    file_fd = -1
                    digest = _add_open_file(tar, source, opened, member, budget, tar_filter)
                if digest is not None:
                    budget.note_manifest(member, digest, overhead=16)
                    manifest["checksums"][member] = digest
            finally:
                if file_fd >= 0:
                    os.close(file_fd)

    with _directory_source(root) as root_fd:
        walk(root_fd, (), 0)


def _copy_sqlite(path: Path, destination: Path, max_bytes: int) -> None:
    """Create a consistent SQLite copy while anchoring the source directory."""
    path = Path(os.path.abspath(path))
    with contextlib.ExitStack() as stack:
        if _secure_dirfd_available():
            parent_fd = stack.enter_context(_open_parent_fd(path, create=False))
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            flags |= getattr(os, "O_CLOEXEC", 0)
            source_fd = os.open(path.name, flags, dir_fd=parent_fd)
            stack.callback(os.close, source_fd)
            original = os.fstat(source_fd)
            if not stat.S_ISREG(original.st_mode):
                raise RestoreError(f"{path}: SQLite source is not a regular file")
            if original.st_nlink != 1:
                raise RestoreError(f"{path}: refusing a multiply linked SQLite source")
            if original.st_size > max_bytes:
                raise RestoreError(f"{path}: SQLite source exceeds {max_bytes} bytes")
            proc_source = Path(f"/proc/self/fd/{source_fd}")
            dev_source = Path(f"/dev/fd/{source_fd}")
            if proc_source.exists():
                sqlite_path = proc_source
            elif dev_source.exists():
                sqlite_path = dev_source
            else:
                raise RestoreError(f"{path}: this platform cannot pin a root SQLite backup source")
        else:
            if path.is_symlink():
                raise RestoreError(f"{path}: refusing a SQLite source symlink")
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            source_fd = os.open(path, flags)
            stack.callback(os.close, source_fd)
            original = os.fstat(source_fd)
            if not stat.S_ISREG(original.st_mode):
                raise RestoreError(f"{path}: SQLite source is not a regular file")
            if original.st_nlink != 1:
                raise RestoreError(f"{path}: refusing a multiply linked SQLite source")
            if original.st_size > max_bytes:
                raise RestoreError(f"{path}: SQLite source exceeds {max_bytes} bytes")
            sqlite_path = path
            parent_fd = None
        deadline = time.monotonic() + SQLITE_BACKUP_TIMEOUT

        def source_bytes() -> int:
            """Bound SQLite's adjacent journals without following links."""
            total = original.st_size
            for suffix in SQLITE_SIDECARS:
                try:
                    if parent_fd is not None:
                        current = os.stat(
                            path.name + suffix,
                            dir_fd=parent_fd,
                            follow_symlinks=False,
                        )
                    else:
                        current = path.with_name(path.name + suffix).stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(current.st_mode):
                    raise RestoreError(f"{path}{suffix}: SQLite sidecar is not a regular file")
                total += current.st_size
                if total > max_bytes:
                    raise RestoreError(
                        f"{path}: SQLite source and journals exceed {max_bytes} bytes"
                    )
            return total

        source_bytes()
        uri = f"file:{quote(str(sqlite_path), safe='/')}?mode=ro"
        src = sqlite3.connect(uri, uri=True, timeout=min(5.0, SQLITE_BACKUP_TIMEOUT))
        dst = sqlite3.connect(destination)
        try:
            page_size = int(src.execute("PRAGMA page_size").fetchone()[0])
            page_count = int(src.execute("PRAGMA page_count").fetchone()[0])
            if page_size * page_count > max_bytes:
                raise RestoreError(f"{path}: SQLite backup exceeds {max_bytes} bytes")

            def progress(_status: int, _remaining: int, total: int) -> None:
                if time.monotonic() > deadline:
                    raise RestoreError(
                        f"{path}: SQLite backup exceeded {SQLITE_BACKUP_TIMEOUT:g} seconds"
                    )
                source_bytes()
                if page_size * total > max_bytes or (
                    destination.exists() and destination.stat().st_size > max_bytes
                ):
                    raise RestoreError(f"{path}: SQLite backup exceeds {max_bytes} bytes")

            src.backup(dst, pages=256, progress=progress, sleep=0.05)
        finally:
            dst.close()
            src.close()
        if destination.stat().st_size > max_bytes:
            raise RestoreError(f"{path}: SQLite backup exceeds {max_bytes} bytes")
        source_bytes()
        if parent_fd is not None:
            current = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
        else:
            current = path.stat(follow_symlinks=False)
        if (
            not stat.S_ISREG(current.st_mode)
            or current.st_nlink != 1
            or not _same_inode(original, current)
        ):
            raise RestoreError(f"{path}: SQLite source changed during backup")


def _sqlite_check(path: Path) -> str:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = con.execute("PRAGMA integrity_check").fetchall()
    finally:
        con.close()
    return "; ".join(str(r[0]) for r in rows)


# Top-level members a backup or profile may carry besides items/ (written by
# the caller through `extra`, ignored by restore).
EXTRA_MEMBERS = ("manifest.json", "profile.yaml")

TarFilter = Callable[[tarfile.TarInfo], "tarfile.TarInfo | None"]


def create(
    items: list[Item],
    out: Path,
    *,
    tar_filter: TarFilter | None = None,
    extra: dict[str, bytes] | None = None,
    kind: str = "backup",
) -> dict:
    """Write the archive, then read it back. Returns the manifest (items found
    and missing, checksums, and "problems": empty when the archive is whole).

    `tar_filter` may drop files of dir items (return None) and `extra` adds
    top-level files such as a profile's profile.yaml.
    """
    manifest = {
        "format": FORMAT,
        "kind": kind,
        "sdrbox": __version__,
        "host": platform.node(),
        "created": time.time(),
        "items": [],
        "missing": [],
        "skipped": [],
        "checksums": {},
    }
    budget = _CreateBudget()
    old_umask = os.umask(0o077)  # the token is inside: owner only
    try:
        with _atomic_archive_output(out) as (destination, staged):
            compressed = _BoundedWriter(destination, MAX_ARCHIVE_BYTES)
            with tarfile.open(fileobj=compressed, mode="w:gz") as tar:
                for item in items:
                    if not item.path.exists():
                        budget.note_manifest(str(item.path), overhead=16)
                        manifest["missing"].append(str(item.path))
                        continue
                    arc = f"items/{item.name}"
                    entry = {"name": item.name, "path": str(item.path), "kind": item.kind}
                    budget.note_manifest(item.name, str(item.path), item.kind, overhead=96)
                    if item.kind == "sqlite":
                        with tempfile.TemporaryDirectory() as tmp:
                            copy = Path(tmp) / "db"
                            remaining = min(MAX_MEMBER_BYTES, MAX_EXPANDED_BYTES - budget.expanded)
                            _copy_sqlite(item.path, copy, remaining)
                            entry["integrity"] = _sqlite_check(copy)
                            with _regular_source(copy) as (source, source_stat):
                                digest = _add_open_file(tar, source, source_stat, arc, budget)
                            assert digest is not None
                            budget.note_manifest(arc, digest, overhead=16)
                            manifest["checksums"][arc] = digest
                    elif item.kind == "dir":
                        current = item.path.stat(follow_symlinks=False)
                        if not stat.S_ISDIR(current.st_mode):
                            budget.note_manifest(str(item.path), overhead=16)
                            manifest["skipped"].append(str(item.path))
                        else:
                            _archive_directory(tar, item.path, arc, manifest, budget, tar_filter)
                    elif item.kind == "file":
                        before = item.path.stat(follow_symlinks=False)
                        if not stat.S_ISREG(before.st_mode):
                            budget.note_manifest(str(item.path), overhead=16)
                            manifest["skipped"].append(str(item.path))
                        else:
                            with _regular_source(item.path) as (source, source_stat):
                                if not _same_inode(before, source_stat):
                                    raise RestoreError(f"{item.path}: file changed during backup")
                                digest = _add_open_file(
                                    tar, source, source_stat, arc, budget, tar_filter
                                )
                            if digest is not None:
                                budget.note_manifest(arc, digest, overhead=16)
                                manifest["checksums"][arc] = digest
                    else:
                        raise RestoreError(f"unknown backup item kind {item.kind!r}")
                    manifest["items"].append(entry)
                for name, data in (extra or {}).items():
                    budget.add(name, len(data))
                    _add_bytes(tar, name, data)
                    digest = _sha256(data)
                    budget.note_manifest(name, digest, overhead=16)
                    manifest["checksums"][name] = digest
                metadata = json.dumps(manifest, indent=2).encode()
                if len(metadata) > MAX_METADATA_BYTES:
                    raise RestoreError(
                        f"manifest is {len(metadata)} bytes; limit is {MAX_METADATA_BYTES}"
                    )
                budget.add("manifest.json", len(metadata))
                _add_bytes(tar, "manifest.json", metadata)
            destination.flush()
            os.fsync(destination.fileno())
            problems = verify(staged)
            if problems:
                raise RestoreError("archive verification failed: " + "; ".join(problems[:5]))
            manifest["problems"] = []
    finally:
        os.umask(old_umask)
    return manifest


def _archive_size(archive: Path, max_bytes: int | None = None) -> None:
    max_bytes = MAX_ARCHIVE_BYTES if max_bytes is None else max_bytes
    try:
        size = archive.stat().st_size
    except OSError as exc:
        raise RestoreError(f"{archive}: cannot read: {exc}") from exc
    if size > max_bytes:
        raise RestoreError(f"{archive}: compressed archive is {size} bytes; limit is {max_bytes}")


def _tar_size(field: bytes, archive: Path) -> int:
    """Decode a tar size without asking tarfile to allocate the member."""
    try:
        if field and field[0] & 0x80:
            # POSIX/GNU base-256. Negative sizes are never meaningful here.
            if field[0] & 0x40:
                raise ValueError("negative base-256 size")
            return int.from_bytes(bytes([field[0] & 0x7F]) + field[1:], "big")
        raw = field.strip(b"\0 ")
        return int(raw or b"0", 8)
    except ValueError:
        raise RestoreError(f"{archive}: malformed tar member size") from None


def _preflight_tar_stream(
    archive: Path,
    *,
    max_archive_bytes: int | None = None,
    max_members: int | None = None,
    max_member_bytes: int | None = None,
    max_expanded_bytes: int | None = None,
    max_metadata_bytes: int | None = None,
) -> None:
    """Bound raw tar headers before :mod:`tarfile` parses extension records.

    Python's tar reader consumes PAX and GNU long-name payloads before it
    yields a ``TarInfo``.  A declared multi-gigabyte extension could therefore
    allocate memory before :func:`archive_members` had a chance to reject it.
    This small streaming pass caps those internal records, member counts and
    the complete gzip expansion without retaining member contents.
    """
    max_archive_bytes = MAX_ARCHIVE_BYTES if max_archive_bytes is None else max_archive_bytes
    max_members = MAX_MEMBERS if max_members is None else max_members
    max_member_bytes = MAX_MEMBER_BYTES if max_member_bytes is None else max_member_bytes
    max_expanded_bytes = MAX_EXPANDED_BYTES if max_expanded_bytes is None else max_expanded_bytes
    max_metadata_bytes = MAX_METADATA_BYTES if max_metadata_bytes is None else max_metadata_bytes
    _archive_size(archive, max_archive_bytes)
    expanded = 0
    members = 0
    extensions = 0
    extension_bytes = 0

    def read_exact(stream, amount: int) -> bytes:
        nonlocal expanded
        if amount < 0 or expanded + amount > max_expanded_bytes:
            raise RestoreError(f"{archive}: expanded archive exceeds {max_expanded_bytes} bytes")
        chunks = []
        remaining = amount
        while remaining:
            chunk = stream.read(min(COPY_CHUNK, remaining))
            if not chunk:
                raise RestoreError(f"{archive}: truncated tar stream")
            expanded += len(chunk)
            remaining -= len(chunk)
            chunks.append(chunk)
        return b"".join(chunks)

    with gzip.open(archive, "rb") as stream:
        while True:
            header = read_exact(stream, TAR_BLOCK)
            if header == b"\0" * TAR_BLOCK:
                second = read_exact(stream, TAR_BLOCK)
                if second != b"\0" * TAR_BLOCK:
                    raise RestoreError(f"{archive}: malformed tar end marker")
                while tail := stream.read(COPY_CHUNK):
                    expanded += len(tail)
                    if expanded > max_expanded_bytes:
                        raise RestoreError(
                            f"{archive}: expanded archive exceeds {max_expanded_bytes} bytes"
                        )
                    if tail.strip(b"\0"):
                        raise RestoreError(f"{archive}: non-zero data after tar end marker")
                return
            size = _tar_size(header[124:136], archive)
            kind = header[156:157]
            if kind == b"S":
                # GNU sparse metadata is parsed internally before TarInfo is
                # returned and is not produced or restored by sdrbox.
                raise RestoreError(f"{archive}: GNU sparse members are not supported")
            if kind in TAR_EXTENSION_TYPES:
                extensions += 1
                extension_bytes += size
                if (
                    extensions > max_members
                    or size > max_metadata_bytes
                    or extension_bytes > max_metadata_bytes
                ):
                    raise RestoreError(
                        f"{archive}: tar extension metadata exceeds the "
                        f"{max_metadata_bytes}-byte limit"
                    )
            else:
                members += 1
                if members > max_members:
                    raise RestoreError(f"{archive}: more than {max_members} archive members")
                if size > max_member_bytes:
                    raise RestoreError(
                        f"{archive}: raw tar member is {size} bytes; limit is {max_member_bytes}"
                    )
            padded = (size + TAR_BLOCK - 1) // TAR_BLOCK * TAR_BLOCK
            # Do not retain file payloads. read_exact only joins at most a tar
            # header; skip member data in bounded chunks instead.
            if expanded + padded > max_expanded_bytes:
                raise RestoreError(
                    f"{archive}: expanded archive exceeds {max_expanded_bytes} bytes"
                )
            remaining = padded
            while remaining:
                chunk = stream.read(min(COPY_CHUNK, remaining))
                if not chunk:
                    raise RestoreError(f"{archive}: truncated tar member")
                expanded += len(chunk)
                remaining -= len(chunk)


def archive_members(
    tar: tarfile.TarFile,
    archive: Path,
    *,
    max_members: int | None = None,
    max_member_bytes: int | None = None,
    max_expanded_bytes: int | None = None,
) -> list[tarfile.TarInfo]:
    """Read and bound the member table before any member contents are used."""
    max_members = MAX_MEMBERS if max_members is None else max_members
    max_member_bytes = MAX_MEMBER_BYTES if max_member_bytes is None else max_member_bytes
    max_expanded_bytes = MAX_EXPANDED_BYTES if max_expanded_bytes is None else max_expanded_bytes
    members: list[tarfile.TarInfo] = []
    expanded = 0
    for member in tar:
        if len(members) >= max_members:
            raise RestoreError(f"{archive}: more than {max_members} archive members")
        if member.size < 0 or member.size > max_member_bytes:
            raise RestoreError(
                f"{archive}: member {member.name!r} is {member.size} bytes; "
                f"limit is {max_member_bytes}"
            )
        expanded += member.size
        if expanded > max_expanded_bytes:
            raise RestoreError(
                f"{archive}: members expand past the {max_expanded_bytes}-byte limit"
            )
        members.append(member)
    return members


def read_member_bytes(
    tar: tarfile.TarFile, member: tarfile.TarInfo, archive: Path, limit: int
) -> bytes:
    """Read a small metadata member, enforcing its separate, tighter limit."""
    if not member.isfile() or member.size > limit:
        raise RestoreError(
            f"{archive}: metadata member {member.name!r} exceeds the {limit}-byte limit"
        )
    source = tar.extractfile(member)
    if source is None:
        raise RestoreError(f"{archive}: cannot read member {member.name!r}")
    data = source.read(limit + 1)
    if len(data) != member.size or len(data) > limit:
        raise RestoreError(f"{archive}: malformed metadata member {member.name!r}")
    return data


def _named_member(members: list[tarfile.TarInfo], name: str, archive: Path) -> tarfile.TarInfo:
    found = [member for member in members if member.name == name]
    if len(found) != 1:
        detail = "missing" if not found else "duplicated"
        raise RestoreError(f"{archive}: {detail} member {name!r}")
    return found[0]


def _read_manifest(
    tar: tarfile.TarFile,
    archive: Path,
    members: list[tarfile.TarInfo] | None = None,
) -> dict:
    try:
        members = archive_members(tar, archive) if members is None else members
        info = _named_member(members, "manifest.json", archive)
        manifest = json.loads(read_member_bytes(tar, info, archive, MAX_METADATA_BYTES))
    except RestoreError as exc:
        if "manifest.json" in str(exc):
            raise RestoreError(f"{archive}: not an sdrbox backup ({exc})") from None
        raise
    except (AttributeError, ValueError, UnicodeError):
        raise RestoreError(f"{archive}: not an sdrbox backup (no manifest.json)") from None
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        fmt = manifest.get("format") if isinstance(manifest, dict) else None
        raise RestoreError(f"{archive}: backup format {fmt} not supported")
    return manifest


def _copy_member(source, destination=None) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    while chunk := source.read(COPY_CHUNK):
        size += len(chunk)
        if size > MAX_MEMBER_BYTES:
            raise RestoreError(f"archive member exceeds {MAX_MEMBER_BYTES} bytes")
        digest.update(chunk)
        if destination is not None:
            destination.write(chunk)
    return digest.hexdigest(), size


def _same_file(left: Path, right: Path) -> bool:
    try:
        if left.stat(follow_symlinks=False).st_size != right.stat().st_size:
            return False
        with left.open("rb") as a, right.open("rb") as b:
            while True:
                ac, bc = a.read(COPY_CHUNK), b.read(COPY_CHUNK)
                if ac != bc:
                    return False
                if not ac:
                    return True
    except OSError:
        return False


def _secure_dirfd_available() -> bool:
    """Whether this OS can keep restore operations relative to an open directory."""
    # os.replace has the same dir-fd signature as os.rename, which is the
    # capability Python lists in supports_dir_fd.
    needed = (os.open, os.mkdir, os.stat, os.link, os.rename, os.unlink)
    return (
        os.name == "posix"
        and hasattr(os, "O_DIRECTORY")
        and hasattr(os, "O_NOFOLLOW")
        and all(fn in os.supports_dir_fd for fn in needed)
    )


@contextmanager
def _open_parent_fd(target: Path, *, create: bool = True):
    """Open every parent without following links and hold the final directory.

    Once a directory is open, renaming or replacing its pathname cannot redirect
    operations made relative to the descriptor.  This matters for automatic
    profile destinations below /var/lib/sdrbox, whose parent belongs to `sdr`.
    """
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    flags |= getattr(os, "O_CLOEXEC", 0)
    fd = os.open("/", flags)
    opened = False
    try:
        for part in target.parent.parts[1:]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                created = False
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                    created = True
                except FileExistsError:
                    pass  # raced with a creator; the no-follow open decides safety
                child = os.open(part, flags, dir_fd=fd)
                if created and os.geteuid() == 0:
                    # A new service/home child should remain usable by the
                    # owner of its held parent; children under /etc stay root.
                    owner = os.fstat(fd)
                    os.fchown(child, owner.st_uid, owner.st_gid)
                    os.fchmod(child, 0o755)
                if created:
                    with contextlib.suppress(OSError):
                        os.fsync(child)
                        os.fsync(fd)
            os.close(fd)
            fd = child
        opened = True
        yield fd
    except OSError as exc:
        if opened:  # what the caller did there: a full disk is no unsafe folder
            raise RestoreError(f"{target}: {exc}") from exc
        raise RestoreError(f"refusing unsafe restore parent for {target}: {exc}") from exc
    finally:
        os.close(fd)


def _temporary_at(parent_fd: int, target_name: str) -> tuple[str, int]:
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    flags |= getattr(os, "O_CLOEXEC", 0)
    for _ in range(100):
        name = f".{target_name}.sdrbox-restore-{secrets.token_hex(12)}"
        try:
            return name, os.open(name, flags, 0o600, dir_fd=parent_fd)
        except FileExistsError:
            continue
    raise RestoreError(f"cannot reserve a temporary file for {target_name!r}")


def _existing_at(parent_fd: int, name: str) -> tuple[int | None, os.stat_result | None]:
    try:
        current = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None, None
    if not stat.S_ISREG(current.st_mode):
        raise RestoreError(f"refusing non-regular restore destination {name!r}")
    if current.st_nlink != 1:
        raise RestoreError(f"refusing multiply linked restore destination {name!r}")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(name, flags, dir_fd=parent_fd)
    except PermissionError:
        # Replacement may be permitted by the directory even when the existing
        # file is unreadable.  It simply cannot use the identical-file shortcut.
        return None, current
    opened = os.fstat(fd)
    if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or not _same_inode(current, opened):
        os.close(fd)
        raise RestoreError(f"restore destination {name!r} changed while being opened")
    return fd, current


def _same_fds(left: int, right: int) -> bool:
    if os.fstat(left).st_size != os.fstat(right).st_size:
        return False
    os.lseek(left, 0, os.SEEK_SET)
    os.lseek(right, 0, os.SEEK_SET)
    while True:
        a, b = os.read(left, COPY_CHUNK), os.read(right, COPY_CHUNK)
        if a != b:
            return False
        if not a:
            return True


def _unchanged_at(parent_fd: int, name: str, expected: os.stat_result) -> bool:
    """The directory entry still names the regular file examined earlier."""
    try:
        current = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return (
        stat.S_ISREG(current.st_mode)
        and current.st_dev == expected.st_dev
        and current.st_ino == expected.st_ino
    )


def _unused_backup_name(parent_fd: int, target_name: str, stamp: str) -> str:
    base = f"{target_name}.before-restore-{stamp}"
    for candidate in (base, *(f"{base}-{secrets.token_hex(6)}" for _ in range(100))):
        try:
            os.stat(candidate, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return candidate
    raise RestoreError(f"cannot reserve a before-restore name for {target_name!r}")


@contextmanager
def snapshot_archive(
    archive: Path,
    *,
    max_bytes: int | None = None,
    require_root_private: bool = False,
):
    """Yield one immutable, private snapshot of an archive path.

    Root restore must not validate one pathname and later extract another file
    an unprivileged owner swapped into it. The source is opened once without
    following links and copied into a mode-0700 temporary directory. When
    requested for an installed system's unattended profile, both its containing
    directory and file must also be root-owned and not group/other-writable.
    """
    archive = Path(archive)
    max_bytes = MAX_ARCHIVE_BYTES if max_bytes is None else max_bytes
    source_path = Path(os.path.abspath(archive))
    source_fd = None
    with tempfile.TemporaryDirectory(prefix="sdrbox-archive-") as folder:
        snapshot = Path(folder) / archive.name
        try:
            if _secure_dirfd_available():
                with _open_parent_fd(source_path, create=False) as parent_fd:
                    parent = os.fstat(parent_fd)
                    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                    flags |= getattr(os, "O_CLOEXEC", 0)
                    source_fd = os.open(source_path.name, flags, dir_fd=parent_fd)
                    source = os.fstat(source_fd)
                    if require_root_private and (
                        parent.st_uid != 0
                        or parent.st_mode & 0o022
                        or source.st_uid != 0
                        or source.st_mode & 0o022
                    ):
                        raise RestoreError(
                            f"{archive}: automatic profile source must be root-owned and private"
                        )
            else:
                if require_root_private:
                    raise RestoreError(
                        f"{archive}: platform cannot securely validate an automatic profile"
                    )
                if source_path.is_symlink():
                    raise RestoreError(f"{archive}: refusing an archive symlink")
                flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
                flags |= getattr(os, "O_NOFOLLOW", 0)
                source_fd = os.open(source_path, flags)
                source = os.fstat(source_fd)
                if require_root_private and (source.st_uid != 0 or source.st_mode & 0o022):
                    raise RestoreError(
                        f"{archive}: automatic profile source must be root-owned and private"
                    )
            if not stat.S_ISREG(source.st_mode):
                raise RestoreError(f"{archive}: archive source is not a regular file")
            if source.st_nlink != 1:
                raise RestoreError(f"{archive}: refusing a multiply linked archive source")
            if source.st_size > max_bytes:
                raise RestoreError(
                    f"{archive}: compressed archive is {source.st_size} bytes; limit is {max_bytes}"
                )
            copied = 0
            with os.fdopen(os.dup(source_fd), "rb") as incoming, snapshot.open("xb") as outgoing:
                if hasattr(os, "fchmod"):
                    os.fchmod(outgoing.fileno(), 0o600)
                while chunk := incoming.read(COPY_CHUNK):
                    copied += len(chunk)
                    if copied > max_bytes:
                        raise RestoreError(
                            f"{archive}: compressed archive exceeds the {max_bytes}-byte limit"
                        )
                    outgoing.write(chunk)
                outgoing.flush()
                os.fsync(outgoing.fileno())
            after = os.fstat(source_fd)
            if (
                copied != source.st_size
                or after.st_size != source.st_size
                or after.st_nlink != 1
                or after.st_mtime_ns != source.st_mtime_ns
                or after.st_ctime_ns != source.st_ctime_ns
            ):
                raise RestoreError(f"{archive}: archive changed while it was staged")
            yield snapshot
        except OSError as exc:
            raise RestoreError(f"{archive}: cannot stage archive: {exc}") from exc
        finally:
            if source_fd is not None:
                os.close(source_fd)


def verify(archive: Path) -> list[str]:
    """Everything wrong with an archive; an empty list means it is whole.

    Checks that it reads to the end (a truncated download fails here), that
    every file matches the checksum in the manifest and none is missing or
    extra, and that each database copy passes SQLite's integrity check."""
    problems = []
    try:
        # This reaches gzip's trailer and checks raw extension headers before
        # tarfile can allocate their declared payloads.
        _preflight_tar_stream(archive)
        with tarfile.open(archive, "r:gz") as tar:
            members = archive_members(tar, archive)
            manifest = _read_manifest(tar, archive, members)
            sums = manifest.get("checksums")
            if sums is not None and not isinstance(sums, dict):
                problems.append("manifest checksums: expected a mapping")
                sums = {}
            raw_items = manifest.get("items", [])
            if not isinstance(raw_items, list):
                problems.append("manifest items: expected a list")
                raw_items = []
            kinds = {}
            for item in raw_items:
                if not isinstance(item, dict) or not all(
                    isinstance(item.get(key), str) for key in ("name", "kind")
                ):
                    problems.append("manifest items: malformed entry")
                    continue
                kinds[f"items/{item['name']}"] = item["kind"]
            seen = set()
            for m in members:
                if m.name == "manifest.json" or m.isdir():
                    continue
                if not m.isfile():
                    problems.append(f"{m.name}: not a regular file")
                    continue
                source = tar.extractfile(m)
                if source is None:
                    problems.append(f"{m.name}: cannot read member")
                    continue
                seen.add(m.name)
                sqlite = kinds.get(m.name) == "sqlite"
                try:
                    if sqlite:
                        with tempfile.TemporaryDirectory() as folder:
                            db = Path(folder) / "db"
                            with db.open("wb") as destination:
                                digest, size = _copy_member(source, destination)
                            try:
                                check = _sqlite_check(db)
                            except sqlite3.DatabaseError as exc:
                                check = str(exc)
                    else:
                        digest, size = _copy_member(source)
                        check = "ok"
                    if size != m.size:
                        problems.append(f"{m.name}: expected {m.size} bytes, read {size}")
                except (OSError, RestoreError) as exc:
                    problems.append(f"{m.name}: cannot read: {exc}")
                    continue
                if sums is None:
                    pass
                elif m.name not in sums:
                    problems.append(f"{m.name}: not in the manifest's checksums")
                elif digest != sums[m.name]:
                    problems.append(f"{m.name}: checksum mismatch")
                if sqlite and check != "ok":
                    problems.append(f"{m.name}: database check: {check}")
            for name in sorted(set(sums or {}) - seen):
                problems.append(f"{name}: missing from the archive")
    except (RestoreError, tarfile.TarError, OSError, EOFError, zlib.error) as exc:
        problems.append(f"{archive}: cannot read: {exc}")
    return problems


def prune(directory: Path, keep: int) -> list[Path]:
    from .archive_bridge import LATEST

    weekly = (p for p in directory.glob("sdrbox-backup-*.tar.gz") if p.name != LATEST)
    archives = sorted(weekly, key=lambda p: p.stat().st_mtime)
    gone = archives[:-keep] if keep > 0 else []
    for p in gone:
        p.unlink()
    return gone


class RestoreError(ValueError):
    pass


def _safe_member(name: str) -> bool:
    p = PurePosixPath(name)
    return not p.is_absolute() and ".." not in p.parts


def plan_restore(archive: Path, root: Path = Path("/")) -> list[tuple[str, Path]]:
    """(member name, destination) for every file in the archive."""
    _preflight_tar_stream(archive)
    with tarfile.open(archive, "r:gz") as tar:
        members = archive_members(tar, archive)
        manifest = _read_manifest(tar, archive, members)
        dest = {}
        for item in manifest.get("items", []):
            if not isinstance(item, dict) or not all(
                isinstance(item.get(k), str) and item[k] for k in ("name", "path", "kind")
            ):
                raise RestoreError(f"{archive}: malformed restore item")
            prefix = f"items/{item['name']}"
            if prefix in dest or "/" in item["name"]:
                raise RestoreError(f"{archive}: ambiguous restore item {prefix}")
            dest[prefix] = Path(item["path"])
        seen = set()
        out = []
        for m in members:
            if m.name in seen:
                raise RestoreError(f"{archive}: duplicate member {m.name!r}")
            seen.add(m.name)
            if m.name in EXTRA_MEMBERS or m.isdir():
                continue
            if not _safe_member(m.name) or not (m.isfile()):
                raise RestoreError(f"{archive}: refusing member {m.name!r}")
            prefix = "/".join(m.name.split("/")[:2])
            if prefix not in dest:
                raise RestoreError(f"{archive}: member {m.name!r} is not in the manifest")
            rel = m.name[len(prefix) :].lstrip("/")
            target = dest[prefix] / rel if rel else dest[prefix]
            if not target.is_absolute():
                raise RestoreError(f"{archive}: {target} is not an absolute path")
            if ".." in target.parts or target.anchor != "/":
                raise RestoreError(f"{archive}: unsafe restore path {target}")
            path = root.resolve() / target.relative_to("/")
            if path.resolve() != path or path.is_symlink():
                raise RestoreError(f"{archive}: refusing a symlink in {path}")
            out.append((m.name, path))
        return out


_UNSET = object()
_ROOT_CONFIGS = {
    Path("/etc/sdr-box.conf"),
    Path("/etc/default/sdrbox"),
    Path("/etc/sdrdsp/tx-bands.toml"),
}


def _restore_permissions(
    fd: int,
    target: Path,
    mode: int,
    existing: os.stat_result | object | None = _UNSET,
    logical: Path | None = None,
    parent: os.stat_result | None = None,
) -> None:
    """Use the destination's owners, never numeric IDs from another box."""
    logical = target if logical is None else logical
    of_root = logical in (_TOKEN, _TRANSMITTERS)  # the service only reads these
    if of_root or logical in (_MESSAGES, _ACCOUNTS):
        mode = 0o600
    elif logical in _ROOT_CONFIGS:
        mode = 0o644
    if os.geteuid() == 0:
        if existing is _UNSET:
            try:
                existing = target.stat(follow_symlinks=False)
            except OSError:
                existing = None
        if logical in _ROOT_CONFIGS:
            os.fchown(fd, 0, 0)
        elif of_root or logical in (_MESSAGES, _ACCOUNTS):
            # These identities are policy, not archive metadata and not the
            # ownership of a possibly misconfigured existing file.
            try:
                import grp
                import pwd

                gid = grp.getgrnam("plugdev").gr_gid
                uid = 0 if of_root else pwd.getpwnam("sdr").pw_uid
            except (ImportError, KeyError):
                pass  # Offline roots may have different account IDs.
            else:
                os.fchown(fd, uid, gid)
                mode = 0o640 if of_root else 0o600
        elif existing is not None and existing is not _UNSET and stat.S_ISREG(existing.st_mode):
            os.fchown(fd, existing.st_uid, existing.st_gid)
        elif parent is not None and stat.S_ISDIR(parent.st_mode):
            # Fresh service-state members inherit the destination directory's
            # local identity, not numeric owners recorded on another box.
            os.fchown(fd, parent.st_uid, parent.st_gid)
    os.fchmod(fd, mode & 0o777)


def _restore_member_secure(
    source, member: tarfile.TarInfo, target: Path, logical: Path, stamp: str
) -> bool:
    """Restore one member using only operations relative to a held parent fd."""
    if not target.name:
        raise RestoreError(f"refusing restore destination {target}")
    with _open_parent_fd(target) as parent_fd:
        temp_name, temp_fd = _temporary_at(parent_fd, target.name)
        existing_fd = None
        try:
            with os.fdopen(os.dup(temp_fd), "wb") as destination:
                _digest, size = _copy_member(source, destination)
                if size != member.size:
                    raise RestoreError(
                        f"member {member.name!r} expected {member.size} bytes, read {size}"
                    )
                destination.flush()
                os.fsync(destination.fileno())

            existing_fd, existing = _existing_at(parent_fd, target.name)
            _restore_permissions(
                temp_fd,
                target,
                member.mode,
                existing,
                logical,
                os.fstat(parent_fd),
            )
            os.fsync(temp_fd)
            if existing_fd is not None and _same_fds(existing_fd, temp_fd):
                assert existing is not None
                if not _unchanged_at(parent_fd, target.name, existing):
                    raise RestoreError(f"restore destination {target} changed while being checked")
                before = os.fstat(existing_fd)
                desired = os.fstat(temp_fd)
                if (
                    stat.S_IMODE(before.st_mode) == stat.S_IMODE(desired.st_mode)
                    and before.st_uid == desired.st_uid
                    and before.st_gid == desired.st_gid
                ):
                    return False
            if existing is not None:
                if not _unchanged_at(parent_fd, target.name, existing):
                    raise RestoreError(f"restore destination {target} changed while being replaced")
                before = _unused_backup_name(parent_fd, target.name, stamp)
                os.link(
                    target.name,
                    before,
                    src_dir_fd=parent_fd,
                    dst_dir_fd=parent_fd,
                    follow_symlinks=False,
                )
                linked = os.stat(before, dir_fd=parent_fd, follow_symlinks=False)
                if (
                    not stat.S_ISREG(linked.st_mode)
                    or linked.st_dev != existing.st_dev
                    or linked.st_ino != existing.st_ino
                ):
                    os.unlink(before, dir_fd=parent_fd)
                    raise RestoreError(
                        f"restore destination {target} changed while being backed up"
                    )
                with contextlib.suppress(OSError):
                    os.fsync(parent_fd)

            expected = os.fstat(temp_fd)
            named = os.stat(temp_name, dir_fd=parent_fd, follow_symlinks=False)
            if (
                not stat.S_ISREG(named.st_mode)
                or named.st_dev != expected.st_dev
                or named.st_ino != expected.st_ino
            ):
                raise RestoreError(f"temporary restore file for {target} was replaced")
            os.replace(
                temp_name,
                target.name,
                src_dir_fd=parent_fd,
                dst_dir_fd=parent_fd,
            )
            temp_name = ""
            installed = os.stat(target.name, dir_fd=parent_fd, follow_symlinks=False)
            if (
                not stat.S_ISREG(installed.st_mode)
                or installed.st_dev != expected.st_dev
                or installed.st_ino != expected.st_ino
            ):
                raise RestoreError(f"restore destination {target} changed during replacement")
            with contextlib.suppress(OSError):
                os.fsync(parent_fd)
            return True
        finally:
            if existing_fd is not None:
                os.close(existing_fd)
            os.close(temp_fd)
            if temp_name:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temp_name, dir_fd=parent_fd)


def _restore_member_path(
    source, member: tarfile.TarInfo, target: Path, logical: Path, stamp: str
) -> bool:
    """Portable fallback for platforms without POSIX directory-relative APIs."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=target.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as destination:
            _digest, size = _copy_member(source, destination)
            if size != member.size:
                raise RestoreError(
                    f"member {member.name!r} expected {member.size} bytes, read {size}"
                )
            destination.flush()
            os.fsync(destination.fileno())
        if (
            target.is_file()
            and not target.is_symlink()
            and target.stat(follow_symlinks=False).st_nlink != 1
        ):
            raise RestoreError(f"refusing multiply linked restore destination {target}")
        existing = (
            target.stat(follow_symlinks=False)
            if target.is_file() and not target.is_symlink()
            else None
        )
        fd = os.open(tmp, os.O_RDWR)
        try:
            _restore_permissions(
                fd,
                target,
                member.mode,
                existing=existing,
                logical=logical,
                parent=target.parent.stat(follow_symlinks=False),
            )
            os.fsync(fd)
            desired = os.fstat(fd)
        finally:
            os.close(fd)
        if (
            existing is not None
            and _same_file(target, tmp)
            and (
                stat.S_IMODE(existing.st_mode) == stat.S_IMODE(desired.st_mode)
                and existing.st_uid == desired.st_uid
                and existing.st_gid == desired.st_gid
            )
        ):
            return False
        if target.exists():
            before = target.with_name(f"{target.name}.before-restore-{stamp}")
            if before.exists():
                before = before.with_name(f"{before.name}-{tmp.name}")
            os.link(target, before)
        tmp.replace(target)
        return True
    finally:
        tmp.unlink(missing_ok=True)


def _restore_snapshot(archive: Path, root: Path = Path("/")) -> list[Path]:
    """Restore from a private immutable snapshot created by snapshot_archive."""
    written = []
    resolved_root = root.resolve()
    steps = plan_restore(archive, root)
    problems = verify(archive)
    if problems:
        raise RestoreError(f"{archive}: damaged, nothing restored: " + "; ".join(problems[:5]))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    with tarfile.open(archive, "r:gz") as tar:
        members = archive_members(tar, archive)
        by_name = {member.name: member for member in members}
        for name, target in steps:
            logical = Path("/") / target.relative_to(resolved_root)
            member = by_name[name]
            source = tar.extractfile(member)
            if source is None:
                raise RestoreError(f"{archive}: cannot read member {name!r}")
            # Through a temporary name: a crash leaves the old file or the new
            # one, never half of either.  POSIX uses dirfds so a service-owned
            # parent cannot be swapped to a symlink after plan_restore().
            changed = (
                _restore_member_secure(source, member, target, logical, stamp)
                if _secure_dirfd_available()
                else _restore_member_path(source, member, target, logical, stamp)
            )
            if changed:
                written.append(target)
    return written


def restore(archive: Path, root: Path = Path("/")) -> list[Path]:
    """Write every file; one that already has the same content is left alone."""
    with snapshot_archive(archive) as staged:
        return _restore_snapshot(staged, root)


def cmd_backup(args, out) -> int:
    items = default_items(Path(args.config))
    if args.output:
        path = Path(args.output)
    else:
        name = f"sdrbox-backup-{platform.node()}-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
        path = Path(args.dir or ".") / name
    try:
        manifest = create(items, path)
    except (OSError, RestoreError, sqlite3.Error) as exc:
        out.write(f"error: {exc}\n")
        return 1
    names = ", ".join(i["name"] for i in manifest["items"]) or "nothing"
    out.write(f"Wrote {path}: {names}\n")
    if manifest["missing"]:
        out.write(f"  not present (skipped): {', '.join(manifest['missing'])}\n")
    if manifest["skipped"]:
        out.write(f"  not regular files (skipped): {', '.join(manifest['skipped'])}\n")
    if manifest["problems"]:
        for p in manifest["problems"]:
            out.write(f"  PROBLEM: {p}\n")
        return 1
    if args.dir and args.keep:
        for p in prune(Path(args.dir), args.keep):
            out.write(f"  removed old {p.name}\n")
    return 0


def cmd_restore(args, out) -> int:
    root = Path(args.root)
    try:
        with snapshot_archive(Path(args.archive)) as staged:
            steps = plan_restore(staged, root)
            problems = verify(staged)
            if args.verify or problems:
                for problem in problems:
                    out.write(f"PROBLEM: {problem}\n")
                if not problems:
                    out.write(f"{args.archive}: whole ({len(steps)} files)\n")
                return 2 if problems else 0
            if args.dry_run:
                for _, target in steps:
                    out.write(f"would write {target}\n")
                return 0
            written = _restore_snapshot(staged, root)
    except (RestoreError, OSError, tarfile.TarError, EOFError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    out.write(f"Restored {len(written)} files. Restart sdrbox and OpenWebRX+ to use them:\n")
    out.write("  sudo systemctl restart sdrbox && docker restart openwebrx\n")
    return 0


def add_commands(sub) -> None:
    b = sub.add_parser("backup", help="save stations, settings and the message database")
    b.add_argument("-o", "--output", help="archive file")
    b.add_argument("--dir", help="write into this folder with a dated name")
    b.add_argument("--keep", type=int, default=0, help="with --dir: keep only the newest N")
    b.set_defaults(func=cmd_backup)
    r = sub.add_parser("restore", help="put a backup back in place")
    r.add_argument("archive")
    r.add_argument("--dry-run", action="store_true", help="only list what would be written")
    r.add_argument("--verify", action="store_true", help="only check checksums and the database")
    r.add_argument("--root", default="/", help="restore under this folder instead of /")
    r.set_defaults(func=cmd_restore)
