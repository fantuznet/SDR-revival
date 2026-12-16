"""Gadgets panel: the sensor bestiary and the signal hunter's latest catches.

The bestiary is built from the rtl_433 messages in the message store (the
last 30 days); the catches come from the hunt.jsonl of `sdrdsp gadget hunt`
(default folder /var/lib/sdrbox/hunt, e.g. from a `run:` station). The
analysis lives in sdrdsp (sdrdsp.gadgets, docs/gadgets.md); without the
sdrdsp package the panel says so.
"""

from __future__ import annotations

import secrets
import time
from pathlib import Path
from typing import Any

from .paths import native

HUNT_DIR = native("/srv/sdr/hunt")
SALT_FILE = native("/var/lib/sdrbox/bestiary.salt")
CACHE_S = 30.0


def _modules():
    try:
        from sdrdsp.gadgets import bestiary, hunt
    except ImportError:
        return None
    return bestiary, hunt


def salt(path: Path = SALT_FILE) -> str:
    """A random salt kept on this box, so individual counts stay stable but
    the hashes mean nothing anywhere else."""
    try:
        return path.read_text().strip()
    except OSError:
        pass
    value = secrets.token_hex(16)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value + "\n")
        path.chmod(0o600)
    except OSError:
        pass  # not writable (tests, a user run): counts are stable for this process only
    return value


def make_extension(args, config, manager):
    from .extensions import Extension

    if getattr(args, "hunt_dir", None):
        hunt_dir = Path(args.hunt_dir)
    else:
        settings = getattr(manager, "settings", None)
        hunt_dir = Path(settings.data_dir) / "hunt" if settings else HUNT_DIR
    db_arg = getattr(args, "db", None)
    salt_file = Path(getattr(args, "bestiary_salt", None) or SALT_FILE)

    class Gadgets(Extension):
        name = "gadgets"
        script = "gadgets.js"

        def __init__(self):
            self._cache: tuple[float, dict] | None = None
            self._salt: str | None = None

        def _db(self) -> Path:
            from .store import default_path

            return default_path(config, db_arg)

        def snapshot(self) -> dict:
            mods = _modules()
            if mods is None:
                return {"available": False, "why": "install the sdrdsp package for the gadgets"}
            now = time.time()
            if self._cache and now - self._cache[0] < CACHE_S:
                return self._cache[1]
            bestiary, hunt = mods
            if self._salt is None:
                self._salt = salt(salt_file)
            db = self._db()
            try:
                msgs = bestiary.from_store(db) if db.exists() else []
                why = "" if db.exists() else f"no message store at {db} yet"
            except Exception as exc:  # a locked or damaged database must not break the page
                msgs, why = [], f"message store unreadable: {exc}"
            best = bestiary.build(msgs, salt=self._salt, now=now)
            view = {
                "available": True,
                "time": now,
                "note": why,
                "bestiary": {
                    "species": best["species"],
                    "messages": best["messages"],
                    "days": best["days"],
                    "table": [
                        {
                            k: s[k]
                            for k in ("model", "class", "count", "individuals", "rarity", "last")
                        }
                        for s in best["table"]
                    ],
                    "achievements": best["achievements"],
                },
                "hunt_dir": str(hunt_dir),
                "catches": hunt.read_log(hunt_dir / "hunt.jsonl", 25),
            }
            self._cache = (now, view)
            return view

        def routes(self, app):
            @app.get("/api/gadgets")
            def gadgets():
                return self.snapshot()

        def status(self) -> dict[str, Any] | None:
            snap = self.snapshot()
            if not snap.get("available"):
                return None
            done = sum(1 for a in snap["bestiary"]["achievements"] if a["done"])
            return {
                "species": snap["bestiary"]["species"],
                "achievements": done,
                "catches": len(snap["catches"]),
            }

    return Gadgets()


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--hunt-dir", help="folder of `sdrdsp gadget hunt` catches (default <data dir>/hunt)"
    )
    parser.add_argument(
        "--bestiary-salt", default=str(SALT_FILE), help="file with the bestiary's private salt"
    )
