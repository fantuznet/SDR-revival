"""GPS interference watch: what the aircraft in the message store say about GPS.

Every aircraft with ADS-B reports how good its own GPS position is. The box
keeps those reports in the message store; the `gps-watch` experiment in the
sdrdsp helper turns them into areas and hours with poor GPS. Needs a running
Aircraft (ADS-B) station, no radio of its own, and names no aircraft.

    GET /api/gpswatch?hours=6
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
from pathlib import Path

from .commands import location_of
from .invent import PanelError, Slot, sdrdsp_json

NAME = "gps-watch"  # the experiment
MAX_HOURS = 48
MAX_ROWS = 200_000  # aircraft reports per check, newest first
PER_READ = 50_000  # rows held in memory at a time
SNAPSHOT_S = 10  # reports this close together make one snapshot
TIMEOUT_S = 60
KEEP_S = 120  # an answer serves every viewer for two minutes
NOTHING = "No aircraft in this period. Start an Aircraft (ADS-B) station on the Overview page."
FIELDS = ("hex", "type", "version", "nac_p", "nic", "alt_baro", "lat", "lon", "mlat", "tisb",
          "gpsOkBefore", "gpsOkLat", "gpsOkLon")  # fmt: skip


def write_snapshots(store, since: float, until: float, out) -> tuple[int, bool]:
    """Stored aircraft as the decoder's snapshots, newest hours first: (reports, capped)."""
    count, end = 0, until
    while end > since:
        start = max(since, end - 3600)
        room = min(PER_READ, MAX_ROWS - count)
        rows = store.rows("adsb", start, room, until=end, newest=True)
        snaps: dict[int, list] = {}
        for ts, _station, _ident, _label, raw in rows:
            data = json.loads(raw)
            if isinstance(data, dict):
                kept = {k: data[k] for k in FIELDS if k in data}
                snaps.setdefault(int(ts // SNAPSHOT_S), []).append(kept)
        for at, aircraft in snaps.items():
            out.write(json.dumps({"now": at * SNAPSHOT_S, "aircraft": aircraft}) + "\n")
        count += len(rows)
        if len(rows) >= room:
            return count, True
        end = start
    return count, False


def make_extension(args, config, manager):
    from .extensions import Extension

    class GpsWatch(Extension):
        name = "gpswatch"
        script = "gpswatch.js"
        page = "track"

        def __init__(self):
            self.slot = Slot()
            self.working = threading.Lock()
            self.answers: dict[int, tuple[float, dict]] = {}  # hours -> (made at, answer)

        def stop(self):
            self.slot.cancel()

        def check(self, store, hours: int) -> dict:
            now = time.time()
            with tempfile.TemporaryDirectory(prefix="gps-watch-") as tmp:
                path = Path(tmp) / "aircraft.jsonl"
                with path.open("w", encoding="utf-8") as f:
                    count, capped = write_snapshots(store, now - hours * 3600, now + 1, f)
                if not count:
                    return {"state": "unknown", "verdict": NOTHING, "aircraft": 0,
                            "areas": [], "hours": [], "capped": False}  # fmt: skip
                argv = ["run", NAME, str(path)]
                if home := location_of(
                    getattr(getattr(manager, "config", config), "sections", None) or {}
                ):
                    argv += ["--set", f"home={home[0]}:{home[1]}"]
                res = sdrdsp_json(argv, TIMEOUT_S, slot=self.slot)["result"]
            return {**res, "capped": capped or bool(res.get("capped"))}

        def routes(self, app):
            from fastapi import HTTPException

            @app.get("/api/gpswatch")
            def watch(hours: float = 6.0):
                hours = round(max(1.0, min(hours, MAX_HOURS)))  # also for nan and inf
                store = getattr(manager, "message_store", None)
                base = {"store": store is not None, "hours_back": hours}
                if store is None:
                    why = "The message store is off (--no-store): aircraft are not kept."
                    return {**base, "state": "unknown", "verdict": why, "areas": [], "hours": []}
                made, answer = self.answers.get(hours, (0.0, {}))
                if time.monotonic() - made < KEEP_S and answer:
                    return answer
                if not self.working.acquire(blocking=False):
                    raise HTTPException(429, "Another GPS check is still running.")
                try:
                    answer = {**base, "checked": time.time(), **self.check(store, hours)}
                except PanelError as exc:
                    raise HTTPException(503, str(exc)[:300]) from None
                finally:
                    self.working.release()
                self.answers[hours] = (time.monotonic(), answer)
                return answer

    return GpsWatch()
