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
import hashlib
import json
import os
import shutil
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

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


class RecordingsError(ValueError):
    pass


def _sigmf_key(p: Path) -> Path:
    name = p.name
    for suffix in (".sigmf-data", ".sigmf-meta"):
        if name.endswith(suffix):
            return p.with_name(name[: -len(suffix)])
    return p


def _protected_meta(meta: Path) -> str | None:
    try:
        doc = json.loads(meta.read_text())
    except (OSError, ValueError):
        return None
    if (doc.get("global") or {}).get("sdrbox:keep"):
        return "kept"
    if doc.get("annotations"):
        return "annotated"
    return None


def item_id(folder: str, rel: str) -> str:
    return hashlib.sha1(f"{folder}/{rel}".encode()).hexdigest()[:12]


def scan_folder(data: Path, folder: str, now: float | None = None) -> list[dict]:
    """Every recording in one folder: SigMF pairs as one, newest change time, size."""
    now = time.time() if now is None else now
    top = data / folder
    if not top.is_dir() or top.is_symlink():
        return []
    groups: dict[Path, list[Path]] = {}
    kept_dirs: set[Path] = set()
    for root, dirs, files in os.walk(top):
        rootp = Path(root)
        dirs[:] = [d for d in dirs if not (rootp / d).is_symlink()]
        if ".keep" in files or any(rootp.is_relative_to(k) for k in kept_dirs):
            kept_dirs.add(rootp)
        for name in files:
            if name.startswith("."):
                continue
            p = rootp / name
            if p.is_symlink():
                continue
            groups.setdefault(_sigmf_key(p), []).append(p)
    out = []
    for key, paths in groups.items():
        try:
            stats = [p.stat() for p in paths]
        except OSError:
            continue
        rel = key.relative_to(top).as_posix()
        meta = Path(str(key) + ".sigmf-meta")
        sigmf = meta in paths
        why = None
        if any(key.parent == k or key.parent.is_relative_to(k) for k in kept_dirs):
            why = ".keep folder"
        elif sigmf:
            why = _protected_meta(meta)
        mtime = max(s.st_mtime for s in stats)
        out.append(
            {
                "id": item_id(folder, rel),
                "folder": folder,
                "name": rel + (".sigmf" if sigmf else ""),
                "files": sorted(p.relative_to(data).as_posix() for p in paths),
                "bytes": sum(s.st_size for s in stats),
                "modified": mtime,
                "age_s": max(0.0, now - mtime),
                "sigmf": sigmf,
                "protected": why,
                "recent": now - mtime < MIN_AGE_S,
            }
        )
    return out


def summary(data: Path, items_by_folder: dict[str, list[dict]]) -> dict:
    folders = []
    for name, desc in FOLDERS.items():
        items = items_by_folder.get(name, [])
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
    }


def _token(items: Iterable[dict]) -> str:
    h = hashlib.sha256()
    for i in sorted(items, key=lambda x: x["id"]):
        h.update(f"{i['id']}:{i['bytes']}:{i['modified']}\n".encode())
    return h.hexdigest()[:16]


class Recordings:
    def __init__(self, data: Path):
        self.data = Path(data)
        self._lock = threading.Lock()
        self._cache: tuple[float, dict[str, list[dict]]] | None = None

    def scan(self, fresh: bool = False, now: float | None = None) -> dict[str, list[dict]]:
        now = time.time() if now is None else now
        with self._lock:
            if not fresh and self._cache and now - self._cache[0] < CACHE_S:
                return self._cache[1]
        found = {f: scan_folder(self.data, f, now) for f in FOLDERS}
        with self._lock:
            self._cache = (now, found)
        return found

    def overview(self) -> dict:
        return summary(self.data, self.scan(fresh=True))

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
        return {**full, "items": full["items"][:MAX_LISTED]}

    def _plan(self, folders=None, older_than_s=None, ids=None, larger_than=None, now=None) -> dict:
        folders = folders or list(FOLDERS)
        bad = [f for f in folders if f not in FOLDERS]
        if bad:
            raise RecordingsError(f"not a recordings folder: {', '.join(bad)}")
        if not ids and older_than_s is None and larger_than is None:
            raise RecordingsError("pick recordings, an age (older than) or a size")
        found = self.scan(fresh=True, now=now)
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

    def _inside(self, path: Path) -> bool:
        try:
            real = path.resolve(strict=True)
        except OSError:
            return False
        data = self.data.resolve()
        return any(real.is_relative_to(data / f) and real != data / f for f in FOLDERS)

    def delete(self, token: str, **choices: Any) -> dict:
        """Delete what plan(**choices) lists, only if it still matches the token."""
        plan = self._plan(**{"now": None, **choices})
        if not token or token != plan["token"]:
            raise RecordingsError("the recordings changed since the preview: preview again")
        freed, deleted, errors = 0, 0, []
        for item in plan["items"]:
            for rel in item["files"]:
                p = self.data / rel
                if p.is_symlink() or not self._inside(p):
                    errors.append(f"{rel}: outside the recordings folders, left alone")
                    continue
                try:
                    size = p.stat().st_size
                    p.unlink()
                except OSError as exc:
                    errors.append(f"{rel}: {exc.strerror or exc}")
                    continue
                freed += size
            deleted += 1
            self._prune(self.data / item["files"][0], item["folder"])
        with self._lock:
            self._cache = None
        return {"deleted": deleted, "freed_bytes": freed, "errors": errors[:50]}

    def _prune(self, path: Path, folder: str) -> None:
        """Remove folders the delete left empty (iq/2026-12-01/), up to the folder itself."""
        top = self.data / folder
        d = path.parent
        while d != top and d.is_relative_to(top):
            try:
                d.rmdir()
            except OSError:
                return
            d = d.parent

    def keep(self, rid: str, keep: bool = True) -> dict:
        """Set or clear "sdrbox:keep" in a SigMF recording's metadata."""
        for items in self.scan(fresh=True).values():
            for i in items:
                if i["id"] != rid:
                    continue
                if not i["sigmf"]:
                    raise RecordingsError(
                        "only SigMF recordings carry a keep mark; put a .keep file in the folder"
                    )
                meta = next(self.data / f for f in i["files"] if f.endswith(".sigmf-meta"))
                doc = json.loads(meta.read_text())
                g = doc.setdefault("global", {})
                if keep:
                    g["sdrbox:keep"] = True
                else:
                    g.pop("sdrbox:keep", None)
                st = meta.stat()
                tmp = meta.with_name("." + meta.name + ".tmp")
                tmp.write_text(json.dumps(doc, indent=2))
                # Keep the recording's age: a keep mark is not a new recording.
                os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
                os.replace(tmp, meta)
                with self._lock:
                    self._cache = None
                return {"id": rid, "keep": keep}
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
    except ValueError:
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
    return {
        "folders": list(folders) if folders else None,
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
                return {"items": guard(self.rec.items, folder, sort, limit)}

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
