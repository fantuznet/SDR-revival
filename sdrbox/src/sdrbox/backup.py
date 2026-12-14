"""`sdrbox backup` and `sdrbox restore`: everything that is not in a package.

One .tar.gz holds the stations file and the rest of /etc/sdrbox (the login
token included, so the archive is written readable by its owner only), the
box settings, the TX band limits, OpenWebRX+'s web-configured settings and
users, the calibration and TDOA fixes logs, and a consistent copy of the decoded-message database (SQLite's own
backup, safe while sdrbox writes to it). Recordings are not included:
they are large and have their own retention (/etc/sdr-box.conf).

    sudo sdrbox backup                          ./sdrbox-backup-<host>-<time>.tar.gz
    sudo sdrbox backup --dir /var/backups/sdrbox --keep 8     what the weekly timer runs
    sudo sdrbox restore FILE --dry-run          list what would be written where
    sudo sdrbox restore FILE                    put it back (existing files are kept
                                                as <name>.before-restore)
"""

from __future__ import annotations

import io
import json
import os
import platform
import sqlite3
import tarfile
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import yaml

from . import __version__
from . import config as cfg

FORMAT = 1


@dataclass(frozen=True)
class Item:
    name: str
    path: Path
    kind: str  # file | dir | sqlite


def default_items(config_path: Path) -> list[Item]:
    config_path = config_path.resolve()
    items = [
        Item("stations", config_path, "file"),
        Item("sdrbox-etc", Path("/etc/sdrbox"), "dir"),
        Item("box-settings", Path("/etc/sdr-box.conf"), "file"),
        Item("sdrbox-defaults", Path("/etc/default/sdrbox"), "file"),
        Item("tx-bands", Path("/etc/sdrdsp/tx-bands.toml"), "file"),
    ]
    db = Path("/var/lib/sdrbox/messages.db")
    owrx: Path | None = Path("/var/lib/openwebrx")
    try:
        conf = cfg.load(config_path)
        store = conf.sections.get("store") or {}
        if isinstance(store, dict) and store.get("db"):
            db = Path(str(store["db"]))
        ow = conf.sections.get("openwebrx") or {}
        if isinstance(ow, dict) and ow.get("settings"):
            owrx = Path(str(ow["settings"])).parent
    except (cfg.ConfigError, yaml.YAMLError):
        pass  # a broken stations file still gets backed up, with the default paths
    items.append(Item("messages", db, "sqlite"))
    items.append(Item("calibration", Path("/var/lib/sdrbox/calibration"), "dir"))
    items.append(Item("tdoa-fixes", Path("/var/lib/sdrbox/tdoa"), "dir"))
    if owrx is not None:
        items.append(Item("openwebrx", owrx, "dir"))
    # /etc/sdrbox holds the stations file in a default install: keep one copy.
    if config_path.parent == Path("/etc/sdrbox"):
        items = [i for i in items if i.name != "stations"]
    return items


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes, mode: int = 0o600) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    info.mtime = int(time.time())
    tar.addfile(info, io.BytesIO(data))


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
    """Write the archive. Returns the manifest (items found and missing).

    `tar_filter` may drop members of dir items (return None) and `extra`
    adds top-level files such as a profile's profile.yaml.
    """
    manifest = {
        "format": FORMAT,
        "kind": kind,
        "sdrbox": __version__,
        "host": platform.node(),
        "created": time.time(),
        "items": [],
        "missing": [],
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
                        tar.add(copy, arcname=arc)
                else:
                    tar.add(item.path, arcname=arc, filter=tar_filter)
                manifest["items"].append(
                    {"name": item.name, "path": str(item.path), "kind": item.kind}
                )
            for name, data in (extra or {}).items():
                _add_bytes(tar, name, data)
            _add_bytes(tar, "manifest.json", json.dumps(manifest, indent=2).encode())
    finally:
        os.umask(old_umask)
    os.chmod(out, 0o600)
    return manifest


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
        try:
            manifest = json.loads(tar.extractfile("manifest.json").read())  # type: ignore[union-attr]
        except (KeyError, AttributeError, ValueError):
            raise RestoreError(f"{archive}: not an sdrbox backup (no manifest.json)") from None
        if manifest.get("format") != FORMAT:
            raise RestoreError(f"{archive}: backup format {manifest.get('format')} not supported")
        dest = {f"items/{i['name']}": Path(i["path"]) for i in manifest["items"]}
        out = []
        for m in tar.getmembers():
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
            out.append((m.name, root / target.relative_to("/")))
        return out


def restore(archive: Path, root: Path = Path("/")) -> list[Path]:
    """Write every file; one that already has the same content is left alone."""
    written = []
    steps = plan_restore(archive, root)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    with tarfile.open(archive, "r:gz") as tar:
        for name, target in steps:
            member = tar.getmember(name)
            data = tar.extractfile(member).read()  # type: ignore[union-attr]
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file() and target.read_bytes() == data:
                continue
            if target.exists():
                target.rename(target.with_name(f"{target.name}.before-restore-{stamp}"))
            target.write_bytes(data)
            os.chmod(target, member.mode & 0o777)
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
    if args.dir and args.keep:
        for p in prune(Path(args.dir), args.keep):
            out.write(f"  removed old {p.name}\n")
    return 0


def cmd_restore(args, out) -> int:
    root = Path(args.root)
    try:
        steps = plan_restore(Path(args.archive), root)
    except (RestoreError, OSError, tarfile.TarError) as exc:
        out.write(f"error: {exc}\n")
        return 2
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
    r.add_argument("--root", default="/", help="restore under this folder instead of /")
    r.set_defaults(func=cmd_restore)
