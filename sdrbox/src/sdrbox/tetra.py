"""TETRA panel: which TETRA networks and cells the box hears, how busy, how encrypted.

Live: a radio runs the `tetra` experiment (`sdrdsp invent live tetra`) on a
slice of a TETRA band; every 2.5 s block it scans that slice and the
result lands in the message store. `monitors.Heard` folds those results into
one row per carrier: network (country and network code), location area,
whether it is a cell's main carrier, the share of traffic slots and of
encrypted signalling, when it was last heard. The neighbour cells that a
network announces are listed too, heard here or not. Recordings: `sdrdsp tetra`
scans a SigMF file from the data folder. The self-test scans a made-up
scene with two networks and three carriers.

Receive only, and only what a TETRA network broadcasts so that terminals
can find it: no voice, no messages, no addresses, no decryption. The
active region's secrecy note is shown with the panel.

    GET  /api/tetra?hours=24         radios, running monitors, carriers heard, notes
    GET  /api/tetra/files            SigMF recordings in the data folder
    POST /api/tetra/listen           {"device": "hackrf", "freq": "420M"}
    POST /api/tetra/scan             {"path": "recordings/x.sigmf-meta"}
    POST /api/tetra/demo
    POST /api/tetra/cancel
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import boxconf, monitors
from .invent import PanelError, Slot, inside, list_inputs, sdrdsp_json

NAME = "tetra"  # the experiment
DEFAULT_HZ = 420_000_000
FREQ_RANGE = (370e6, 940e6)  # TETRA bands 380-400, 410-430, 450-470, 870-921 MHz
SCAN_TIMEOUT_S = 300.0
MAX_CARRIERS = 200
MAX_NEIGHBOURS = 200  # per network
RASTER_HZ = 6250
FACTS = (
    "network",
    "country",
    "colour_code",
    "location_area",
    "main_carrier",
    "air_encryption",
    "encryption",
    "traffic_share",
    "read_share",
    "level_db",
    "cell_hz",
)


def parse_freq(value: Any) -> int:
    from .units import parse_freq as parse_typed

    try:
        hz = float(parse_typed(str(value)))
    except (TypeError, ValueError):
        raise ValueError(f"bad frequency {value!r} (e.g. 420M)") from None
    if not FREQ_RANGE[0] <= hz <= FREQ_RANGE[1]:
        raise ValueError("TETRA lives between 380 and 921 MHz")
    return round(hz)


def _raster(hz: float) -> int:
    return round(float(hz) / RASTER_HZ) * RASTER_HZ


def _shares(c: dict) -> tuple[float, int]:
    """Traffic shares added up, and of how many looks. A line of `sdrdsp netwatch` speaks
    for the looks before it too."""
    looks = c.get("looks") or {"traffic_share": c.get("traffic_share"), "blocks": 1}
    share, n = looks["traffic_share"], int(looks["blocks"])
    return (0.0, 0) if share is None else (share * n, n)


def _sightings(result: dict, when: float, station: str) -> Iterator[dict]:
    """The TETRA carriers of one scan, in the shape of a row."""
    for c in result["carriers"]:
        if c.get("tetra"):
            yield {
                "frequency_hz": _raster(c["frequency_hz"]),  # not the radio's error
                "first": when,
                "last": when,
                "heard": 1,
                "station": station,
                **{k: c.get(k) for k in FACTS},
                # A look that missed the cell's own message does not know: None, so that
                # _add keeps what an earlier one said.
                "main_carrier": c.get("main_carrier") or (False if c.get("cell_hz") else None),
                "security": c.get("security"),
                "neighbours": {
                    n["main_carrier_hz"]: {"network": c.get("network"), **n}
                    for n in c.get("neighbours") or []
                },
                "granted": {g["carrier_hz"]: g["times"] for g in c.get("granted") or []},
                "shares": _shares(c),
                "radios": {
                    station: {"last": when, "level_db": c.get("level_db"), "heard": 1},
                },
            }


def _add(rows: dict[int, dict], row: dict) -> bool:
    """Merge a row into its carrier, the newest facts kept. False when the table is full."""
    key = row["frequency_hz"]
    if (had := rows.get(key)) is None:
        if len(rows) >= MAX_CARRIERS:
            return False
        rows[key] = row
        return True
    old, new = (had, row) if had["last"] <= row["last"] else (row, had)
    total, looks = (a + b for a, b in zip(old["shares"], new["shares"], strict=True))
    rows[key] = {
        # What a carrier says every few seconds only is missing in most scans.
        **{k: old[k] if v is None else v for k, v in new.items()},
        "heard": old["heard"] + new["heard"],
        "first": min(old["first"], new["first"]),
        "neighbours": {**old["neighbours"], **new["neighbours"]},
        "granted": monitors.merge_counts(old["granted"], new["granted"]),
        # Of all looks: the last one may fall between two calls.
        "traffic_share": round(total / looks, 3) if looks else None,
        "shares": (total, looks),
        "radios": monitors.merge_radios(old["radios"], new["radios"]),
    }
    return True


def networks(rows: list[dict]) -> list[dict]:
    out: dict[str, dict] = {}
    heard = {r["frequency_hz"] for r in rows}
    for r in sorted(rows, key=lambda r: r["last"]):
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
                "security": set(),
                "neighbours": {},
            },
        )
        n["carriers"] += 1
        if r["location_area"] is not None:
            n["location_areas"].add(r["location_area"])
        n["air_encryption"] = n["air_encryption"] or bool(r["air_encryption"])
        if r["security"]:
            n["security"].add(r["security"])
        n["neighbours"].update(r["neighbours"])
    return [
        {
            **n,
            "location_areas": sorted(n["location_areas"]),
            "security": sorted(n["security"]),
            "neighbours": [
                {**row, "heard": _raster(hz) in heard}
                for hz, row in sorted(n["neighbours"].items())[:MAX_NEIGHBOURS]
            ],
        }
        for _, n in sorted(out.items())
    ]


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


def new_reader() -> monitors.Heard:
    return monitors.Heard(NAME, _sightings, _add)


def reader(manager: Any, box: str | None = None) -> monitors.Heard:
    return monitors.shared(manager, NAME, new_reader, box)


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
            self.results = reader(manager)

        def heard(self, hours: float) -> dict:
            store = getattr(manager, "message_store", None)
            if store is None:
                return {"store": False, "carriers": [], "networks": []}
            found = self.results.read(store, hours, time.time())
            rows = sorted(found.pop("rows"), key=lambda r: (r["network"] or "~", r["frequency_hz"]))
            nets = networks(rows)
            inner = ("neighbours", "granted", "radios", "shares")
            carriers = [{k: v for k, v in r.items() if k not in inner} for r in rows]
            return {"store": True, **found, "carriers": carriers, "networks": nets}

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
                hours = max(0.1, min(hours, monitors.MAX_HOURS))
                return {
                    "default_hz": DEFAULT_HZ,
                    "receivers": monitors.receivers(manager, NAME),
                    "running": monitors.running(manager, NAME, DEFAULT_HZ),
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
                freq = b.get("freq")
                try:
                    hz = parse_freq(freq if freq not in (None, "") else DEFAULT_HZ)
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from None
                return monitors.listen_or_refuse(manager, NAME, b.get("device"), hz)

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
            return monitors.status(manager, NAME)

    return Tetra()
