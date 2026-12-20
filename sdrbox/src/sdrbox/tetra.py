"""TETRA panel: which TETRA networks and cells the box hears, how busy, how encrypted.

Live: a radio runs the `tetra` experiment (`sdrdsp invent live tetra`) on a
slice of a TETRA band; every 2.5 s block it scans that slice and the
result lands in the message store. The panel folds those results into one
row per carrier: network (country and network code), location area,
whether it is a cell's main carrier, the share of traffic slots and of
encrypted signalling, when it was last heard. Recordings: `sdrdsp tetra`
scans a SigMF file from the data folder. The self-test scans a made-up
scene with two networks and three carriers.

Receive only, and only what a TETRA network broadcasts so that terminals
can find it: no voice, no messages, no addresses, no decryption. The
active region's secrecy note is shown with the panel.

    GET  /api/tetra                  radios, running monitors, carriers heard, notes
    GET  /api/tetra/files            SigMF recordings in the data folder
    POST /api/tetra/listen           {"device": "hackrf", "freq": "420M"}
    POST /api/tetra/scan             {"path": "recordings/x.sigmf-meta"}
    POST /api/tetra/demo
    POST /api/tetra/cancel
"""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import boxconf
from .invent import PanelError, Slot, inside, list_inputs, sdrdsp_json

FEATURE = "invent-tetra"
DEFAULT_HZ = 420_000_000
FREQ_RANGE = (370e6, 940e6)  # TETRA bands 380-400, 410-430, 450-470, 870-921 MHz
SCAN_TIMEOUT_S = 300.0
MAX_EVENTS = 2000  # live results read per refresh (newest first)
MAX_CARRIERS = 200


def parse_freq(value: Any) -> int:
    from .units import parse_freq as parse_typed

    try:
        hz = float(parse_typed(str(value)))
    except (TypeError, ValueError):
        raise ValueError(f"bad frequency {value!r} (e.g. 420M)") from None
    if not FREQ_RANGE[0] <= hz <= FREQ_RANGE[1]:
        raise ValueError("TETRA lives between 380 and 921 MHz")
    return round(hz)


def fold(events: list[dict]) -> list[dict]:
    """Live scan results (newest first) -> one row per carrier, newest facts kept."""
    rows: dict[int, dict] = {}
    for m in events:
        d = m.get("data") or {}
        res = d.get("result") or {}
        for c in res.get("carriers") or []:
            if not c.get("tetra"):
                continue
            key = round(float(c["frequency_hz"]) / 6250) * 6250  # raster, not radio error
            row = rows.get(key)
            if row is None:
                if len(rows) >= MAX_CARRIERS:
                    continue
                row = rows[key] = {
                    "frequency_hz": key,
                    "first": m["time"],
                    "last": m["time"],
                    "heard": 0,
                    "station": m.get("station"),
                }
                for k in (
                    "network",
                    "country",
                    "colour_code",
                    "location_area",
                    "main_carrier",
                    "air_encryption",
                    "encryption",
                    "traffic_share",
                    "level_db",
                ):
                    row[k] = c.get(k)
            row["heard"] += 1
            row["first"] = min(row["first"], m["time"])
            row["last"] = max(row["last"], m["time"])
    return sorted(rows.values(), key=lambda r: (r["network"] or "~", r["frequency_hz"]))


def networks(rows: list[dict]) -> list[dict]:
    out: dict[str, dict] = {}
    for r in rows:
        if not r["network"]:
            continue
        n = out.setdefault(
            r["network"],
            {
                "network": r["network"],
                "country": r["country"],
                "carriers": 0,
                "location_areas": set(),
                "air_encryption": False,
            },
        )
        n["carriers"] += 1
        if r["location_area"] is not None:
            n["location_areas"].add(r["location_area"])
        n["air_encryption"] = n["air_encryption"] or bool(r["air_encryption"])
    return [{**n, "location_areas": sorted(n["location_areas"])} for n in out.values()]


def region_notes(config: Any) -> list[str]:
    if config is None:
        return []
    from . import regions

    try:
        active = regions.active(config)
    except Exception:  # a bad regions: line is reported elsewhere
        return []
    words = ("secrecy", "public-service", "correspondence")
    return [f"{r.code}: {n}" for r in active for n in r.notes if any(w in n for w in words)]


def make_extension(args, config, manager):
    from .extensions import Extension

    settings = getattr(manager, "settings", None)
    data_dir = Path(settings.data_dir) if settings else boxconf.data_dir()

    class Tetra(Extension):
        name = "tetra"
        script = "tetra.js"
        page = "decode"

        def __init__(self):
            self.slot = Slot()
            self._demo: dict | None = None
            self.last_scan: dict | None = None

        def receivers(self) -> list[dict]:
            from .capabilities import menu

            try:
                entries = menu(manager)
            except Exception as exc:  # no radios configured: say why, keep the panel
                return [{"device": "", "ok": False, "why": str(exc)}]
            out = []
            for dev, entry in entries.items():
                item = next((f for f in entry["features"] if f["id"] == FEATURE), None)
                if item is None:
                    continue
                row = {"device": dev, "driver": entry["driver"], "ok": item["ok"]}
                if not item["ok"]:
                    row["why"] = item.get("why", "")
                out.append(row)
            return out

        def running(self) -> list[dict]:
            stations = {**manager.config.stations, **getattr(manager, "quick", {})}
            jobs = manager.supervisor.jobs()
            out = []
            for name, st in stations.items():
                x = st.extra or {}
                if st.run != "sdrdsp" or x.get("command") != "invent" or x.get("name") != "tetra":
                    continue
                job = jobs.get(name)
                out.append(
                    {
                        "station": name,
                        "device": st.device,
                        "freq": st.freq or DEFAULT_HZ,
                        "state": job.state if job else "stopped",
                        "since": job.started_at if job else None,
                        "quick": name not in manager.config.stations,
                    }
                )
            return out

        def heard(self, hours: float) -> dict:
            store = getattr(manager, "message_store", None)
            if store is None:
                return {"store": False, "carriers": [], "networks": []}
            since = time.time() - hours * 3600
            found = store.search(q="tetra", kind="other", since=since, limit=MAX_EVENTS)["items"]
            events = [
                m
                for m in found
                if (m.get("data") or {}).get("event") == "invent"
                and (m.get("data") or {}).get("name") == "tetra"
            ]
            rows = fold(events)
            return {
                "store": True,
                "blocks": len(events),
                "capped": len(found) >= MAX_EVENTS,
                "carriers": rows,
                "networks": networks(rows),
            }

        def listen(self, device: str, freq: Any) -> dict:
            from .capabilities import station_for

            hz = parse_freq(freq if freq not in (None, "") else DEFAULT_HZ)
            st = station_for(device, FEATURE, manager, freq=hz)
            return manager.start_quick(replace(st, freq=hz)).summary()

        def scan(self, rel: str) -> dict:
            path = inside(data_dir, rel)
            res = sdrdsp_json(["tetra-scan", str(path)], SCAN_TIMEOUT_S, slot=self.slot)
            res = {**res, "input": path.relative_to(data_dir.resolve()).as_posix()}
            res["time"] = time.time()
            self.last_scan = res
            return res

        def demo(self) -> dict:
            if self._demo is None:  # deterministic: once per run of sdrbox
                self._demo = {**sdrdsp_json(["tetra-demo"], 120), "time": time.time()}
            return self._demo

        def routes(self, app):
            import asyncio

            from fastapi import Body, HTTPException

            from .leases import DeviceBusy
            from .manager import StationError

            def answer(fn, *a):
                try:
                    return fn(*a)
                except PanelError as exc:
                    msg = str(exc)
                    code = 409 if "still running" in msg else 499 if msg == "cancelled" else 422
                    raise HTTPException(code, msg) from None
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from None

            @app.get("/api/tetra")
            def tetra(hours: float = 24.0):
                hours = max(0.1, min(hours, 24 * 30.0))
                return {
                    "default_hz": DEFAULT_HZ,
                    "receivers": self.receivers(),
                    "running": self.running(),
                    "notes": region_notes(config),
                    "hours": hours,
                    "scanning": self.slot.view(),
                    "last_scan": self.last_scan,
                    **self.heard(hours),
                }

            @app.get("/api/tetra/files")
            def files():
                items = [f for f in list_inputs(data_dir) if f["path"].endswith(".sigmf-meta")]
                return {"data_dir": str(data_dir), "files": items}

            @app.post("/api/tetra/listen")
            def listen(b: dict = Body(default={})):  # noqa: B008
                try:
                    return self.listen(str(b.get("device") or ""), b.get("freq"))
                except ValueError as exc:
                    msg = str(exc)
                    raise HTTPException(404 if msg.startswith("unknown d") else 409, msg) from None
                except (StationError, DeviceBusy) as exc:
                    raise HTTPException(409, str(exc)) from None

            @app.post("/api/tetra/scan")
            async def scan(b: dict = Body(default={})):  # noqa: B008
                return await asyncio.to_thread(answer, self.scan, str(b.get("path", "")))

            @app.post("/api/tetra/cancel")
            def cancel():
                return {"cancelled": self.slot.cancel()}

            @app.post("/api/tetra/demo")
            async def demo():
                return await asyncio.to_thread(answer, self.demo)

        def status(self) -> dict[str, Any] | None:
            run = [r for r in self.running() if r["state"] in ("running", "starting")]
            return {"monitoring": [r["station"] for r in run]} if run else None

    return Tetra()
