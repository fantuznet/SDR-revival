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
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import storage, wear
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


# -- ownership -------------------------------------------------------------------


def hand_back(folders: list[Path], uid: int, gid: int, dry_run: bool = False) -> int:
    """chown root-owned entries in these folders (and the folders) to uid:gid."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0 or uid == 0:
        return 0
    fixed = 0

    def fix(p: str) -> None:
        nonlocal fixed
        with contextlib.suppress(OSError):
            if os.lstat(p).st_uid == 0:
                if not dry_run:
                    os.lchown(p, uid, gid)
                fixed += 1

    for top in folders:
        if not top.is_dir() or top.is_symlink():
            continue
        fix(str(top))
        for root, dirs, files in os.walk(top):
            for name in dirs + files:
                fix(os.path.join(root, name))
    return fixed


# -- free space ------------------------------------------------------------------


def min_free_bytes(total: int, conf: Path = wear.BOX_CONF) -> int:
    """MIN_FREE_GB, but never more than 15 % of a small disk."""
    try:
        gb = float(wear.conf_value("MIN_FREE_GB", "20", conf))
    except ValueError:
        gb = 20.0
    return int(min(gb * 1e9, total * SMALL_DISK_SHARE))


def _protected(meta: Path) -> bool:
    try:
        doc = json.loads(meta.read_text())
    except (OSError, ValueError):
        return False
    return bool(doc.get("annotations")) or bool((doc.get("global") or {}).get("sdrbox:keep"))


def candidates(
    folders: list[Path], now: float | None = None
) -> list[tuple[float, int, list[Path]]]:
    """(mtime, bytes, files) per recording, oldest first. SigMF pairs go together."""
    now = time.time() if now is None else now
    groups: dict[Path, list[Path]] = {}
    for top in folders:
        if not top.is_dir() or top.is_symlink():
            continue
        for root, dirs, files in os.walk(top):
            if ".keep" in files:
                dirs[:] = []
                continue
            for name in files:
                p = Path(root) / name
                if p.is_symlink() or name.startswith("."):
                    continue
                key = p.with_suffix("") if name.endswith((".sigmf-data", ".sigmf-meta")) else p
                groups.setdefault(key, []).append(p)
    out = []
    for key, files in groups.items():
        meta = Path(str(key) + ".sigmf-meta")
        if meta in files and _protected(meta):
            continue
        try:
            stats = [f.stat() for f in files]
        except OSError:
            continue
        newest = max(s.st_mtime for s in stats)
        if now - newest < MIN_AGE_S:
            continue
        out.append((newest, sum(s.st_size for s in stats), sorted(files)))
    out.sort(key=lambda c: c[0])
    return out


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
        for _mtime, size, files in candidates(same_fs):
            if now_free + gained >= need:
                break
            for f in files:
                if not report.dry_run:
                    with contextlib.suppress(OSError):
                        f.unlink()
                report.deleted.append(str(f))
            gained += size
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
    report.owners_fixed = hand_back([state, *(data / d for d in OWN_DATA)], uid, gid, dry_run)
    if report.owners_fixed:
        verb = "would hand" if dry_run else "handed"
        report.notes.append(f"{verb} {report.owners_fixed} root-owned files back to sdrbox")
    if data.is_dir():
        free_space(report, data, conf, run, free)
    if not dry_run:
        save(report, state)
    return report


def save(report: Report, state: Path = STATE) -> None:
    with contextlib.suppress(OSError):
        state.mkdir(parents=True, exist_ok=True)
        tmp = state / (REPORT + ".tmp")
        tmp.write_text(json.dumps(report.as_dict(), indent=1))
        tmp.replace(state / REPORT)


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
