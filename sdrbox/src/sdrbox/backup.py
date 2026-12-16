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

import gzip
import hashlib
import io
import json
import os
import platform
import sqlite3
import tarfile
import tempfile
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import yaml

from . import __version__
from . import config as cfg
from .paths import native

FORMAT = 1
_TOKEN = native("/etc/sdrbox/token")
_MESSAGES = native("/var/lib/sdrbox/messages.db")


@dataclass(frozen=True)
class Item:
    name: str
    path: Path
    kind: str  # file | dir | sqlite


def default_items(config_path: Path) -> list[Item]:
    config_path = config_path.resolve()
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
        conf = cfg.load(config_path)
        store = conf.sections.get("store") or {}
        if isinstance(store, dict) and (store.get("path") or store.get("db")):
            db = Path(str(store.get("path") or store["db"]))
        ow = conf.sections.get("openwebrx") or {}
        if isinstance(ow, dict) and ow.get("settings"):
            owrx = Path(str(ow["settings"])).parent
    except (cfg.ConfigError, yaml.YAMLError):
        pass  # a broken stations file still gets backed up, with the default paths
    items.append(Item("messages", db, "sqlite"))
    items.append(Item("calibration", native("/var/lib/sdrbox/calibration"), "dir"))
    items.append(Item("tdoa-fixes", native("/var/lib/sdrbox/tdoa"), "dir"))
    items.append(Item("tx-audit", native("/var/lib/sdrbox/tx-audit.jsonl"), "file"))
    # best gain per radio and band (sdrbox/gainstore.py)
    items.append(Item("gain", native("/var/lib/sdrbox/gain/tuning.json"), "file"))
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


def _files(item: Item, arc: str) -> tuple[list[tuple[Path, str]], list[str]]:
    """(path, member name) of every regular file of an item, and what was
    skipped. Restore accepts regular files only, so a symlink or a socket in
    a backed-up folder must not make the whole archive unrestorable."""
    if item.path.is_file() and not item.path.is_symlink():
        return [(item.path, arc)], []
    if not item.path.is_dir() or item.path.is_symlink():
        return [], [str(item.path)]
    files, skipped = [], []
    for dirpath, dirnames, filenames in os.walk(item.path):
        dirnames.sort()
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if p.is_symlink() or not p.is_file():
                skipped.append(str(p))
                continue
            files.append((p, f"{arc}/{p.relative_to(item.path).as_posix()}"))
    return files, skipped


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
    out.parent.mkdir(parents=True, exist_ok=True)
    old_umask = os.umask(0o077)  # the token is inside: owner only
    try:
        with tarfile.open(out, "w:gz") as tar:
            for item in items:
                if not item.path.exists():
                    manifest["missing"].append(str(item.path))
                    continue
                arc = f"items/{item.name}"
                entry = {"name": item.name, "path": str(item.path), "kind": item.kind}
                if item.kind == "sqlite":
                    with tempfile.TemporaryDirectory() as tmp:
                        copy = Path(tmp) / "db"
                        src = sqlite3.connect(f"file:{item.path}?mode=ro", uri=True)
                        dst = sqlite3.connect(copy)
                        try:
                            src.backup(dst)
                        finally:
                            dst.close()
                            src.close()
                        entry["integrity"] = _sqlite_check(copy)
                        data = copy.read_bytes()
                    _add_bytes(tar, arc, data)
                    manifest["checksums"][arc] = _sha256(data)
                else:
                    files, skipped = _files(item, arc)
                    manifest["skipped"] += skipped
                    for path, name in files:
                        data = path.read_bytes()
                        info = tar.gettarinfo(str(path), arcname=name)
                        if tar_filter is not None and tar_filter(info) is None:
                            continue
                        info.size = len(data)  # the file may have grown since stat
                        tar.addfile(info, io.BytesIO(data))
                        manifest["checksums"][name] = _sha256(data)
                manifest["items"].append(entry)
            for name, data in (extra or {}).items():
                _add_bytes(tar, name, data)
                manifest["checksums"][name] = _sha256(data)
            _add_bytes(tar, "manifest.json", json.dumps(manifest, indent=2).encode())
    finally:
        os.umask(old_umask)
    os.chmod(out, 0o600)
    manifest["problems"] = verify(out)
    return manifest


def _read_manifest(tar: tarfile.TarFile, archive: Path) -> dict:
    try:
        manifest = json.loads(tar.extractfile("manifest.json").read())  # type: ignore[union-attr]
    except (KeyError, AttributeError, ValueError):
        raise RestoreError(f"{archive}: not an sdrbox backup (no manifest.json)") from None
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        fmt = manifest.get("format") if isinstance(manifest, dict) else None
        raise RestoreError(f"{archive}: backup format {fmt} not supported")
    return manifest


def verify(archive: Path) -> list[str]:
    """Everything wrong with an archive; an empty list means it is whole.

    Checks that it reads to the end (a truncated download fails here), that
    every file matches the checksum in the manifest and none is missing or
    extra, and that each database copy passes SQLite's integrity check."""
    problems = []
    try:
        # tarfile stops at the end-of-archive blocks and never reaches the
        # gzip trailer, so a cut-off tail or a flipped bit there would pass:
        # read the whole stream once, which checks its CRC and length.
        with gzip.open(archive, "rb") as gz:
            while gz.read(1 << 20):
                pass
        with tarfile.open(archive, "r:gz") as tar:
            manifest = _read_manifest(tar, archive)
            sums = manifest.get("checksums")
            kinds = {f"items/{i['name']}": i["kind"] for i in manifest.get("items", [])}
            seen = set()
            for m in tar.getmembers():
                if m.name == "manifest.json" or m.isdir():
                    continue
                if not m.isfile():
                    problems.append(f"{m.name}: not a regular file")
                    continue
                data = tar.extractfile(m).read()  # type: ignore[union-attr]
                seen.add(m.name)
                if sums is None:
                    continue
                if m.name not in sums:
                    problems.append(f"{m.name}: not in the manifest's checksums")
                elif _sha256(data) != sums[m.name]:
                    problems.append(f"{m.name}: checksum mismatch")
                if kinds.get(m.name) == "sqlite":
                    with tempfile.TemporaryDirectory() as tmp:
                        db = Path(tmp) / "db"
                        db.write_bytes(data)
                        try:
                            check = _sqlite_check(db)
                        except sqlite3.DatabaseError as exc:
                            check = str(exc)
                    if check != "ok":
                        problems.append(f"{m.name}: database check: {check}")
            for name in sorted(set(sums or {}) - seen):
                problems.append(f"{name}: missing from the archive")
    except (tarfile.TarError, OSError, EOFError, zlib.error) as exc:
        problems.append(f"{archive}: cannot read: {exc}")
    return problems


def prune(directory: Path, keep: int) -> list[Path]:
    archives = sorted(directory.glob("sdrbox-backup-*.tar.gz"), key=lambda p: p.stat().st_mtime)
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
    with tarfile.open(archive, "r:gz") as tar:
        manifest = _read_manifest(tar, archive)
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
        for m in tar.getmembers():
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


def _restore_permissions(fd: int, target: Path, mode: int) -> None:
    """Use the destination's owners, never numeric IDs from another box."""
    if target in (_TOKEN, _MESSAGES):
        mode = 0o600
    if os.geteuid() == 0:
        if target.is_file():
            existing = target.stat(follow_symlinks=False)
            os.fchown(fd, existing.st_uid, existing.st_gid)
            if target == _TOKEN:
                mode |= existing.st_mode & 0o040
        elif target in (_TOKEN, _MESSAGES):
            # Only the installed paths use this host's service accounts. A
            # staging tree (--root) may have an entirely different passwd file.
            try:
                import grp
                import pwd

                gid = grp.getgrnam("plugdev").gr_gid
                uid = 0 if target == _TOKEN else pwd.getpwnam("sdr").pw_uid
            except (ImportError, KeyError):
                pass  # No installed service account (or Windows): leave the caller as owner.
            else:
                os.fchown(fd, uid, gid)
                mode = 0o640 if target == _TOKEN else 0o600
    os.fchmod(fd, mode & 0o777)


def restore(archive: Path, root: Path = Path("/")) -> list[Path]:
    """Write every file; one that already has the same content is left alone."""
    written = []
    steps = plan_restore(archive, root)
    problems = verify(archive)
    if problems:
        raise RestoreError(f"{archive}: damaged, nothing restored: " + "; ".join(problems[:5]))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    with tarfile.open(archive, "r:gz") as tar:
        for name, target in steps:
            member = tar.getmember(name)
            data = tar.extractfile(member).read()  # type: ignore[union-attr]
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file() and not target.is_symlink() and target.read_bytes() == data:
                continue  # already the same: no copy, no .before-restore file
            # Through a temporary name: a crash leaves the old file or the new
            # one, never half of either.
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
                tmp = Path(f.name)
                try:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                    _restore_permissions(f.fileno(), target, member.mode)
                    if target.exists():
                        # Keep the old file in place until the atomic replacement.
                        before = target.with_name(f"{target.name}.before-restore-{stamp}")
                        if before.exists():
                            before = before.with_name(f"{before.name}-{tmp.name}")
                        os.link(target, before)
                    tmp.replace(target)
                finally:
                    tmp.unlink(missing_ok=True)
            written.append(target)
    return written


def cmd_backup(args, out) -> int:
    items = default_items(Path(args.config))
    if args.output:
        path = Path(args.output)
    else:
        name = f"sdrbox-backup-{platform.node()}-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
        path = Path(args.dir or ".") / name
    try:
        manifest = create(items, path)
    except (OSError, sqlite3.Error) as exc:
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
        steps = plan_restore(Path(args.archive), root)
    except (RestoreError, OSError, tarfile.TarError, EOFError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    problems = verify(Path(args.archive))
    if args.verify or problems:
        for p in problems:
            out.write(f"PROBLEM: {p}\n")
        if not problems:
            out.write(f"{args.archive}: whole ({len(steps)} files)\n")
        return 2 if problems else 0
    if args.dry_run:
        for _, target in steps:
            out.write(f"would write {target}\n")
        return 0
    written = restore(Path(args.archive), root)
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
