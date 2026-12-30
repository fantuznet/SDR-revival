"""Gadgets panel: the sensor bestiary and the signal hunter's latest catches.

The bestiary is built from the rtl_433 messages in the message store (the
last 30 days); the catches come from the hunt.jsonl of `sdrdsp gadget hunt`
(default folder /var/lib/sdrbox/hunt, e.g. from a `run:` station). The
analysis lives in sdrdsp (sdrdsp.gadgets, docs/gadgets.md); without the
sdrdsp package the panel says so.
"""

from __future__ import annotations

import secrets
import threading
import time
from pathlib import Path
from typing import Any

from . import boxconf
from .paths import native

SALT_FILE = native("/var/lib/sdrbox/bestiary.salt")
CACHE_S = 30.0
# The live status asks every second. Building the bestiary reads and parses
# every rtl_433 message of the last 30 days (seconds of CPU on a busy box),
# so the status only ever shows the last result and refreshes it in the
# background at most this often.
STATUS_REFRESH_S = 300.0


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
        kept = path.read_text().strip()
        if kept.isprintable() and kept:
            return kept
    except (OSError, UnicodeDecodeError):
        pass  # missing, or a power cut left something else there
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
        hunt_dir = Path(settings.data_dir) / "hunt" if settings else boxconf.data_dir() / "hunt"
    db_arg = getattr(args, "db", None)
    salt_file = Path(getattr(args, "bestiary_salt", None) or SALT_FILE)

    class Gadgets(Extension):
        name = "gadgets"
        script = "gadgets.js"
        page = "track"

        def __init__(self):
            self._cache: tuple[float, dict] | None = None
            self._salt: str | None = None
            self._building = threading.Lock()

        def _db(self) -> Path:
            from .store import default_path

            return default_path(config, db_arg)

        def snapshot(self) -> dict:
            mods = _modules()
            if mods is None:
                return {"available": False, "why": "install the sdrdsp package for the gadgets"}
            if self._cache and time.time() - self._cache[0] < CACHE_S:
                return self._cache[1]
            with self._building:  # one build at a time; the others take its result
                if self._cache and time.time() - self._cache[0] < CACHE_S:
                    return self._cache[1]
                return self._build(mods)

        def _build(self, mods) -> dict:
            now = time.time()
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
                "catches": self._decoded(hunt.read_log(hunt_dir / "hunt.jsonl", 25)),
            }
            self._cache = (now, view)
            return view

        def _decoded(self, catches: list[dict]) -> list[dict]:
            """Each catch with what a decoder made of it at the same moment, if anything."""
            store = getattr(manager, "message_store", None)
            times = [c["time"] for c in catches if isinstance(c.get("time"), int | float)]
            if store is None or not times:
                return catches
            from . import tracks

            try:
                rows = tracks._rows(store, ("ism", "pager", "other"), min(times) - 5, 20_000)
            except Exception:  # a locked database must not break the panel
                return catches
            found = tracks.build(rows, catches=catches)["catches"]
            by_time = {m["time"]: m["decode"] for m in found}
            return [
                {**c, "decoded": by_time[c.get("time")]} if c.get("time") in by_time else c
                for c in catches
            ]

        def _hunting(self) -> list[str]:
            """Stations running the signal hunter now."""
            out = []
            try:
                for name in manager.supervisor.jobs():
                    st = manager.station(name)
                    if st is not None and st.run == "sdrdsp" and st.extra.get("command") == "hunt":
                        out.append(name)
            except Exception:  # a manager stand-in in tests
                pass
            return out

        def routes(self, app):
            @app.get("/api/gadgets")
            def gadgets():
                snap = self.snapshot()
                return {**snap, "hunting": self._hunting()} if snap.get("available") else snap

        def _refresh(self) -> None:
            if self._building.locked():
                return
            threading.Thread(target=self.snapshot, name="bestiary", daemon=True).start()

        def status(self) -> dict[str, Any] | None:
            if _modules() is None:
                return None
            if self._cache is None or time.time() - self._cache[0] > STATUS_REFRESH_S:
                self._refresh()
            if self._cache is None:
                return None
            snap = self._cache[1]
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
