"""Housekeeping: keep the disk from filling up and the state folder usable.

``sdrbox clean`` (run hourly as root by sdrbox-clean.timer) does two things:

1. **Ownership.** Files that a ``sudo sdrbox ...`` or ``sudo sdrdsp ...`` run
   left in /var/lib/sdrbox or in sdrbox's own data folders belong to root,
   and the service (user ``sdr``) can then no longer write there. They are
   handed back to the ``sdr`` user and group plugdev.
2. **Free space.** When the data disk or the system disk has less free space
   than ``MIN_FREE_GB`` from /etc/sdr-box.conf (or less than 15 % of a
   small disk), it frees space in this order and stops as soon as there is
   enough: downloaded package files (``apt-get clean``), unused Docker
   images (dangling layers only), the system journal down to 256 MB, then
   the oldest recordings in ``<data>/recordings`` and ``<data>/iq``.

Never deleted: anything changed in the last hour, a recording whose SigMF
metadata has annotations or ``"sdrbox:keep": true``, a folder with a
``.keep`` file, the message database, backups, captures in ``projects``,
profiles and settings. The result is kept in /var/lib/sdrbox/clean.json for
the dashboard and ``sdrbox doctor``.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import backup, fileio, storage, wear
from .paths import native

STATE = native("/var/lib/sdrbox")
REPORT = "clean.json"
# Folders under the data folder that sdrbox (as user sdr) writes into.
OWN_DATA = ("recordings", "hunt", "tdoa", "tdoa-node", "tiles", "invent", "decoded")
# Folders whose oldest recordings may go when space runs out.
EXPENDABLE = ("recordings", "iq")
MIN_AGE_S = 3600
JOURNAL_FLOOR = "256M"
SMALL_DISK_SHARE = 0.15
MAX_CLEAN_ENTRIES = 100_000
MAX_CLEAN_DEPTH = 128
MAX_SIGMF_METADATA_BYTES = 1024 * 1024
_IS_WINDOWS = os.name == "nt"

Run = Callable[..., subprocess.CompletedProcess]


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=600, **kw)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]}: not installed")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"{cmd[0]}: timed out")


@dataclass
class Report:
    started: float = field(default_factory=time.time)
    dry_run: bool = False
    notes: list[str] = field(default_factory=list)
    owners_fixed: int = 0
    freed_bytes: int = 0
    deleted: list[str] = field(default_factory=list)
    disks: list[dict[str, Any]] = field(default_factory=list)
    still_low: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "time": self.started,
            "dry_run": self.dry_run,
            "notes": self.notes,
            "owners_fixed": self.owners_fixed,
            "freed_bytes": self.freed_bytes,
            "deleted": self.deleted[:200],
            "deleted_count": len(self.deleted),
            "disks": self.disks,
            "still_low": self.still_low,
        }


class CleanBoundaryError(RuntimeError):
    """A service-owned tree changed or exceeded a housekeeping boundary."""


@dataclass(frozen=True)
class _FileRef:
    path: Path
    device: int
    inode: int
    size: int
    mtime: float
    mtime_ns: int
    change_ns: str
    birth_ns: int | None
    links: int


def _generation_ns(current: os.stat_result) -> int | None:
    return getattr(current, "st_birthtime_ns", None) if _IS_WINDOWS else None


def _same_ref_path(ref: _FileRef, current: os.stat_result) -> bool:
    return (
        stat.S_ISREG(current.st_mode)
        and current.st_dev == ref.device
        and current.st_ino == ref.inode
        and current.st_size == ref.size
        and current.st_mtime_ns == ref.mtime_ns
        and current.st_nlink == ref.links
        and (
            _generation_ns(current) == ref.birth_ns
            if _IS_WINDOWS
            else f"posix:{current.st_ctime_ns}" == ref.change_ns
        )
    )


def _same_ref_opened(ref: _FileRef, current: os.stat_result, fd: int) -> bool:
    return _same_ref_path(ref, current) and fileio.descriptor_change_token(fd) == ref.change_ns


def _file_ref(path: Path, current: os.stat_result) -> _FileRef:
    """Build a cleanup decision snapshot with a true Windows change time."""

    change_ns = f"posix:{current.st_ctime_ns}"
    birth_ns = _generation_ns(current)
    if _IS_WINDOWS:
        try:
            fd = fileio.open_readonly_shared(path)
        except OSError as exc:
            raise CleanBoundaryError(f"cannot pin {path} during housekeeping scan: {exc}") from exc
        try:
            try:
                opened = os.fstat(fd)
                if not fileio._same_open_target(current, opened):
                    raise CleanBoundaryError(f"{path} changed during housekeeping scan")
                change_ns = fileio.descriptor_change_token(fd)
                birth_ns = _generation_ns(opened)
            except OSError as exc:
                raise CleanBoundaryError(
                    f"cannot inspect {path} during housekeeping scan: {exc}"
                ) from exc
        finally:
            os.close(fd)
    return _FileRef(
        path,
        current.st_dev,
        current.st_ino,
        current.st_size,
        current.st_mtime,
        current.st_mtime_ns,
        change_ns,
        birth_ns,
        current.st_nlink,
    )


# -- ownership -------------------------------------------------------------------


def hand_back(folders: list[Path], uid: int, gid: int, dry_run: bool = False) -> int:
    """chown root-owned entries in these folders (and the folders) to uid:gid."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0 or uid == 0:
        return 0
    # Root path traversal is never performed through string paths. Without
    # the required dir-fd primitives, skip the ownership repair rather than
    # let a service-owned parent redirect it.
    if not backup._secure_dirfd_available():
        return 0
    fixed = 0
    visited = 0
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    dir_flags |= getattr(os, "O_CLOEXEC", 0)
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    file_flags |= getattr(os, "O_CLOEXEC", 0)

    def account() -> None:
        nonlocal visited
        visited += 1
        if visited > MAX_CLEAN_ENTRIES:
            raise CleanBoundaryError(f"ownership repair stopped after {MAX_CLEAN_ENTRIES} entries")

    def repair(fd: int, *, regular: bool = False) -> None:
        nonlocal fixed
        current = os.fstat(fd)
        if regular and current.st_nlink != 1:
            return  # fchown would also transfer every outside hardlink.
        if current.st_uid == 0:
            if not dry_run:
                os.fchown(fd, uid, gid)
            fixed += 1

    def walk(directory_fd: int, depth: int) -> None:
        if depth > MAX_CLEAN_DEPTH:
            raise CleanBoundaryError(f"ownership repair stopped at depth {MAX_CLEAN_DEPTH}")
        with os.scandir(directory_fd) as entries:
            names = []
            for entry in entries:
                account()
                names.append(entry.name)
        for name in sorted(names):
            try:
                before = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(before.st_mode):
                try:
                    child_fd = os.open(name, dir_flags, dir_fd=directory_fd)
                except OSError:
                    continue
                try:
                    opened = os.fstat(child_fd)
                    if not stat.S_ISDIR(opened.st_mode) or not backup._same_inode(before, opened):
                        continue
                    walk(child_fd, depth + 1)
                    # Chown after traversal: changing a root-owned directory to
                    # sdr-owned earlier would let it mutate the remaining walk.
                    repair(child_fd)
                finally:
                    os.close(child_fd)
            elif stat.S_ISREG(before.st_mode):
                try:
                    child_fd = os.open(name, file_flags, dir_fd=directory_fd)
                except OSError:
                    continue
                try:
                    opened = os.fstat(child_fd)
                    if stat.S_ISREG(opened.st_mode) and backup._same_inode(before, opened):
                        repair(child_fd, regular=True)
                finally:
                    os.close(child_fd)

    for top in folders:
        try:
            with backup._directory_source(top) as root_fd:
                account()
                walk(root_fd, 0)
                repair(root_fd)
        except (OSError, backup.RestoreError):
            continue
    return fixed


# -- free space ------------------------------------------------------------------


def min_free_bytes(total: int, conf: Path = wear.BOX_CONF) -> int:
    """MIN_FREE_GB, but never more than 15 % of a small disk."""
    try:
        gb = float(wear.conf_value("MIN_FREE_GB", "20", conf))
    except ValueError:
        gb = 20.0
    return int(min(gb * 1e9, total * SMALL_DISK_SHARE))


@contextlib.contextmanager
def _open_ref(ref: _FileRef):
    """Open the same regular inode recorded by the bounded walker."""
    if backup._secure_dirfd_available():
        with backup._open_parent_fd(ref.path, create=False) as parent_fd:
            current = os.stat(ref.path.name, dir_fd=parent_fd, follow_symlinks=False)
            if not _same_ref_path(ref, current):
                raise CleanBoundaryError(f"{ref.path} changed after housekeeping scan")
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            flags |= getattr(os, "O_CLOEXEC", 0)
            fd = os.open(ref.path.name, flags, dir_fd=parent_fd)
            try:
                if not _same_ref_opened(ref, os.fstat(fd), fd):
                    raise CleanBoundaryError(f"{ref.path} changed while being opened")
                yield fd, parent_fd
            finally:
                os.close(fd)
        return
    current = ref.path.stat(follow_symlinks=False)
    if not _same_ref_path(ref, current):
        raise CleanBoundaryError(f"{ref.path} changed after housekeeping scan")
    fd = fileio.open_readonly_shared(ref.path, delete_access=True)
    try:
        if not _same_ref_opened(ref, os.fstat(fd), fd):
            raise CleanBoundaryError(f"{ref.path} changed while being opened")
        yield fd, None
    finally:
        os.close(fd)


def _protected(meta: _FileRef) -> bool:
    try:
        with _open_ref(meta) as (fd, _parent_fd), os.fdopen(os.dup(fd), "rb") as source:
            raw = source.read(MAX_SIGMF_METADATA_BYTES + 1)
        if len(raw) > MAX_SIGMF_METADATA_BYTES:
            return True  # Cannot safely establish that the recording is expendable.
        doc = json.loads(raw)
        if not isinstance(doc, dict):
            return True
    except (OSError, ValueError, CleanBoundaryError, backup.RestoreError):
        # If annotations cannot be established safely, retain the recording.
        return True
    global_metadata = doc.get("global") or {}
    if not isinstance(global_metadata, dict):
        return True
    return bool(doc.get("annotations")) or bool(global_metadata.get("sdrbox:keep"))


def _scan_files(top: Path, budget: list[int]) -> list[_FileRef]:
    """Regular files below one held root, without following any link."""
    found: list[_FileRef] = []
    top = Path(os.path.abspath(top))

    def account() -> None:
        budget[0] += 1
        if budget[0] > MAX_CLEAN_ENTRIES:
            raise CleanBoundaryError(f"recording scan stopped after {MAX_CLEAN_ENTRIES} entries")

    if not backup._secure_dirfd_available():
        # Portable builds do not run the privileged Linux cleanup service.
        for root, dirs, files in os.walk(top, followlinks=False):
            if ".keep" in files:
                dirs[:] = []
                continue
            for name in files:
                account()
                path = Path(root) / name
                try:
                    current = path.stat(follow_symlinks=False)
                except OSError:
                    continue
                if name.startswith(".") or not stat.S_ISREG(current.st_mode):
                    continue
                found.append(_file_ref(path, current))
        return found

    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    dir_flags |= getattr(os, "O_CLOEXEC", 0)

    def walk(directory_fd: int, relative: tuple[str, ...], depth: int) -> None:
        if depth > MAX_CLEAN_DEPTH:
            raise CleanBoundaryError(f"recording scan stopped at depth {MAX_CLEAN_DEPTH}")
        with os.scandir(directory_fd) as entries:
            names = []
            for entry in entries:
                account()
                names.append(entry.name)
        if ".keep" in names:
            return
        for name in sorted(names):
            try:
                before = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(before.st_mode):
                try:
                    child_fd = os.open(name, dir_flags, dir_fd=directory_fd)
                except OSError:
                    continue
                try:
                    opened = os.fstat(child_fd)
                    if stat.S_ISDIR(opened.st_mode) and backup._same_inode(before, opened):
                        walk(child_fd, (*relative, name), depth + 1)
                finally:
                    os.close(child_fd)
            elif stat.S_ISREG(before.st_mode) and not name.startswith("."):
                found.append(_file_ref(top / Path(*relative, name), before))

    try:
        with backup._directory_source(top) as root_fd:
            walk(root_fd, (), 0)
    except (OSError, backup.RestoreError):
        return []
    return found


def candidates(
    folders: list[Path], now: float | None = None
) -> list[tuple[float, int, list[_FileRef]]]:
    """(mtime, bytes, files) per recording, oldest first. SigMF pairs go together."""
    now = time.time() if now is None else now
    groups: dict[Path, list[_FileRef]] = {}
    budget = [0]
    for top in folders:
        for ref in _scan_files(top, budget):
            key = (
                ref.path.with_suffix("")
                if ref.path.name.endswith((".sigmf-data", ".sigmf-meta"))
                else ref.path
            )
            groups.setdefault(key, []).append(ref)
    out = []
    for key, files in groups.items():
        meta = Path(str(key) + ".sigmf-meta")
        metadata = next((ref for ref in files if ref.path == meta), None)
        if metadata is not None and _protected(metadata):
            continue
        newest = max(ref.mtime for ref in files)
        if now - newest < MIN_AGE_S:
            continue
        out.append((newest, sum(ref.size for ref in files), sorted(files, key=lambda r: r.path)))
    out.sort(key=lambda c: c[0])
    return out


def _delete_ref(ref: _FileRef) -> bool:
    """Unlink only below the pinned parent that still contains this inode."""
    try:
        with _open_ref(ref) as (fd, parent_fd):
            if _IS_WINDOWS and parent_fd is None:
                fileio.delete_open_file(fd)
            elif parent_fd is None:
                ref.path.unlink()
            else:
                # Replacing the final name can only substitute another entry in
                # this same service-owned directory; it cannot redirect root to
                # an outside tree because the parent descriptor is pinned.
                os.unlink(ref.path.name, dir_fd=parent_fd)
        return True
    except (OSError, CleanBoundaryError, backup.RestoreError):
        return False


def _free(path: Path) -> tuple[int, int]:
    u = shutil.disk_usage(path)
    return u.free, u.total


def _fs_id(path: Path) -> int:
    return os.stat(path).st_dev


def free_space(
    report: Report,
    data: Path,
    conf: Path = wear.BOX_CONF,
    run: Run = _run,
    free: Callable[[Path], tuple[int, int]] = _free,
) -> None:
    """Free space on the data disk and the system disk when either runs low."""
    disks: dict[int, Path] = {}
    for p in (data, Path("/")):
        with contextlib.suppress(OSError):
            disks.setdefault(_fs_id(p), p)
    for path in disks.values():
        before, total = free(path)
        need = min_free_bytes(total, conf)
        entry = {"path": str(path), "free": before, "total": total, "min_free": need}
        report.disks.append(entry)
        if before >= need:
            continue
        report.notes.append(
            f"{path}: {before / 1e9:.1f} GB free, below {need / 1e9:.1f} GB: freeing space"
        )
        # Cheap and harmless first; these live on the system disk.
        steps = [
            (["apt-get", "clean"], "downloaded package files removed"),
            (["docker", "image", "prune", "-f"], "unused Docker image layers removed"),
            (
                ["journalctl", f"--vacuum-size={JOURNAL_FLOOR}"],
                f"journal trimmed to {JOURNAL_FLOOR}",
            ),
        ]
        for cmd, what in steps:
            if shutil.which(cmd[0]) is None:
                continue
            if report.dry_run:
                report.notes.append(f"would run: {' '.join(cmd)}")
                continue
            res = run(cmd)
            if res.returncode == 0:
                report.notes.append(what)
        now_free = free(path)[0]
        if now_free >= need:
            report.freed_bytes += max(0, now_free - before)
            entry["after"] = now_free
            continue
        folders = [data / d for d in EXPENDABLE]
        same_fs = []
        for f in folders:
            with contextlib.suppress(OSError):
                if f.is_dir() and _fs_id(f) == _fs_id(path):
                    same_fs.append(f)
        gained = 0
        try:
            expendable = candidates(same_fs)
        except CleanBoundaryError as exc:
            report.notes.append(f"{path}: {exc}; no recordings deleted")
            report.still_low.append(str(path))
            entry["after"] = free(path)[0]
            continue
        for _mtime, _size, files in expendable:
            if now_free + gained >= need:
                break
            for ref in files:
                removed = report.dry_run or _delete_ref(ref)
                if removed:
                    report.deleted.append(str(ref.path))
                    gained += ref.size
        if report.deleted:
            verb = "would delete" if report.dry_run else "deleted"
            report.notes.append(
                f"{verb} {len(report.deleted)} old recording files ({gained / 1e9:.1f} GB)"
            )
        after = now_free + gained if report.dry_run else free(path)[0]
        report.freed_bytes += max(0, after - before)
        entry["after"] = after
        if after < need:
            report.still_low.append(str(path))
            report.notes.append(
                f"{path}: still only {after / 1e9:.1f} GB free; nothing else is safe to delete "
                "automatically (see `sudo du -xh --max-depth=2 / | sort -h | tail`)"
            )


def run_clean(
    data: Path | None = None,
    state: Path = STATE,
    conf: Path = wear.BOX_CONF,
    dry_run: bool = False,
    run: Run = _run,
    free: Callable[[Path], tuple[int, int]] = _free,
) -> Report:
    data = data or storage.data_dir(conf)
    report = Report(dry_run=dry_run)
    uid, gid = storage.owner_ids()
    try:
        report.owners_fixed = hand_back([state, *(data / d for d in OWN_DATA)], uid, gid, dry_run)
    except CleanBoundaryError as exc:
        report.notes.append(str(exc))
    if report.owners_fixed:
        verb = "would hand" if dry_run else "handed"
        report.notes.append(f"{verb} {report.owners_fixed} root-owned files back to sdrbox")
    if data.is_dir():
        free_space(report, data, conf, run, free)
    if not dry_run:
        save(report, state)
    return report


def save(report: Report, state: Path = STATE) -> None:
    target = state / REPORT
    if not backup._secure_dirfd_available():
        # No privileged dir-fd boundary exists on these platforms. Preserve
        # atomic publication and avoid final-component links for portable
        # controller builds.
        with contextlib.suppress(OSError):
            state.mkdir(parents=True, exist_ok=True)
            if state.is_symlink() or target.is_symlink():
                return
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", dir=state, prefix=f".{REPORT}.", delete=False
                ) as fh:
                    temporary = Path(fh.name)
                    if hasattr(os, "fchmod"):
                        os.fchmod(fh.fileno(), 0o644)
                    json.dump(report.as_dict(), fh, indent=1)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(temporary, target)
                temporary = None
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        return
    with (
        contextlib.suppress(OSError, backup.RestoreError),
        backup._open_parent_fd(target) as parent_fd,
    ):
        # This command runs as root in sdrbox-clean.service while `state` belongs
        # to the unprivileged sdr account. Hold the directory and use an
        # unpredictable, no-follow temporary inode so renames and links cannot
        # redirect the privileged write.
        temp_name, temp_fd = backup._temporary_at(parent_fd, target.name)
        try:
            with os.fdopen(os.dup(temp_fd), "w") as fh:
                json.dump(report.as_dict(), fh, indent=1)
                fh.flush()
                os.fsync(fh.fileno())
            os.fchmod(temp_fd, 0o644)  # dashboard and doctor may read it
            os.fsync(temp_fd)
            expected = os.fstat(temp_fd)
            named = os.stat(temp_name, dir_fd=parent_fd, follow_symlinks=False)
            if not backup._same_inode(expected, named):
                raise backup.RestoreError("temporary cleanup report was replaced")
            os.replace(
                temp_name,
                target.name,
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


def last(state: Path | None = None) -> dict[str, Any] | None:
    try:
        return json.loads(((state or STATE) / REPORT).read_text())
    except (OSError, ValueError):
        return None


# -- CLI -------------------------------------------------------------------------


def cmd_clean(args, out=sys.stdout) -> int:
    if args.last:
        rep = last()
        out.write(json.dumps(rep, indent=2) + "\n" if rep else "no clean run yet\n")
        return 0
    if not args.dry_run and hasattr(os, "geteuid") and os.geteuid() != 0:
        out.write(
            "sdrbox clean changes owners and deletes files: run it with sudo, or add --dry-run\n"
        )
        return 2
    rep = run_clean(Path(args.data) if args.data else None, dry_run=args.dry_run)
    if args.json:
        out.write(json.dumps(rep.as_dict(), indent=2) + "\n")
    else:
        for d in rep.disks:
            out.write(
                f"{d['path']}: {d['free'] / 1e9:.1f} GB free of {d['total'] / 1e9:.1f} GB "
                f"(keep {d['min_free'] / 1e9:.1f} GB)\n"
            )
        for n in rep.notes or ["nothing to do"]:
            out.write(f"- {n}\n")
    return 1 if rep.still_low else 0


def add_commands(sub) -> None:
    c = sub.add_parser("clean", help="free disk space and fix file owners (hourly timer)")
    c.add_argument("--dry-run", action="store_true", help="only say what would be done")
    c.add_argument("--json", action="store_true")
    c.add_argument("--last", action="store_true", help="show the last run's result")
    c.add_argument("--data", help="data folder (default SDR_DATA from /etc/sdr-box.conf)")
    c.set_defaults(func=cmd_clean)


def doctor_text(state: Path | None = None) -> str:
    """For `sdrbox doctor`: disk use and the last housekeeping run."""
    lines = []
    data = storage.data_dir()
    seen: set[int] = set()
    for p in (data, Path("/")):
        try:
            if _fs_id(p) in seen:
                continue
            seen.add(_fs_id(p))
            f, t = _free(p)
        except OSError:
            continue
        need = min_free_bytes(t)
        flag = "WARN " if f < need else ""
        lines.append(
            f"{flag}{p}: {f / 1e9:.1f} GB free of {t / 1e9:.1f} GB (keep {need / 1e9:.1f} GB)"
        )
    rep = last(state)
    if rep is None:
        lines.append("no `sdrbox clean` run yet (sdrbox-clean.timer runs it hourly)")
    else:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(rep.get("time", 0)))
        lines.append(f"last clean {when}: " + ("; ".join(rep.get("notes") or ["nothing to do"])))
        if rep.get("still_low"):
            lines.append("WARN still low after cleaning: " + ", ".join(rep["still_low"]))
    return "\n".join(lines)
