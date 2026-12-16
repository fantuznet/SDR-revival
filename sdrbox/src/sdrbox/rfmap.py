"""RF map panel: where around the box it is noisy and where it is quiet.

Shows `sdrdsp rfmap` in the dashboard: the noise layers (man-made noise from
land use, power lines and railways, in-band transmitters, front-end
overload, WiFi density) and the quietness score on a grid around the
station's `location:`, for a chosen frequency, with the suggested quiet
sites, the transmitters and lines on top, and a strip of the same spot
across the bands. The data is whatever `sdrdsp rfmap fetch` / `import` put
in the store (default <context store>/rfmap); without it, or without a
location, the panel shows sdrdsp's made-up demo town and says so.

    GET /api/rfmap?freq=145M&radius=15k&cells=61&count=5&demo=0&terrain=0
    GET /api/location            where the box is, every other station with a
                                 position (edge nodes, TDOA nodes), and whether
                                 positions can be set here
    PUT /api/location            {"lat": .., "lon": .., "alt": .., "station": ..}
                                 into the stations file's `location:`, or with
                                 station, `remotes: <station>: location:`
                                 (needs --allow-edit)
"""

from __future__ import annotations

import dataclasses
import time
from pathlib import Path

from .invent import PanelError, Slot, sdrdsp_json

CACHE_S = 120.0
CACHE_MAX = 16
# Terrain shading takes seconds per map on a fast PC, minutes on a slow one.
TIMEOUT_S = 180.0
RADII = ("2k", "5k", "10k", "15k", "25k", "40k")


def make_extension(args, config, manager):
    from .extensions import Extension

    store = getattr(args, "rfmap_dir", None)
    stations_file = None
    if getattr(args, "allow_edit", False) and getattr(args, "config", None):
        from .editor import StationsFile

        backups = getattr(args, "backup_dir", None)
        stations_file = StationsFile(Path(args.config), Path(backups) if backups else None)

    def location():
        # Read each time: the position can be set from the panel while running.
        return getattr(getattr(manager, "settings", None), "location", None)

    def stations() -> list[dict]:
        """Every place with a radio: this box, edge nodes, TDOA nodes. Several
        can be at the same spot (a Pi next to the PC): the panel spreads them."""
        from . import remotes

        here = location()
        out = []
        if here:
            out.append({"name": "this box", "kind": "box", "lat": here[0], "lon": here[1]})
        conf = getattr(manager, "config", None)
        sections = getattr(conf, "sections", None) or {}
        try:
            for r in remotes.parse(sections.get("remotes")):
                row = {"name": r.name, "kind": "edge node", "settable": True}
                if r.location:
                    row.update(lat=r.location[0], lon=r.location[1])
                out.append(row)
        except ValueError:
            pass
        nodes = (
            (sections.get("tdoa") or {}).get("nodes")
            if isinstance(sections.get("tdoa"), dict)
            else None
        )
        if nodes:
            from .tdoa import read_nodes

            try:
                for n in read_nodes(Path(str(nodes)))["nodes"]:
                    out.append(
                        {"name": n["name"], "kind": "TDOA node", "lat": n["lat"], "lon": n["lon"]}
                    )
            except (OSError, ValueError):
                pass  # tomllib errors are ValueError too
        return out

    class RFMapPanel(Extension):
        name = "rfmap"
        script = "rfmap.js"

        def __init__(self):
            self._cache: dict[tuple, tuple[float, dict]] = {}
            # Only the newest map matters: a new request stops the one before.
            self.slot = Slot()

        def _store_stamp(self) -> float:
            """Newest change in the store, so an import shows up at once."""
            if not store:
                return 0.0
            try:
                return max((p.stat().st_mtime for p in Path(store).glob("*.json")), default=0.0)
            except OSError:
                return 0.0

        def compute(
            self, freq: str, radius: str, cells: int, count: int, demo: bool, terrain: bool
        ) -> dict:
            here = location()
            key = (freq, radius, cells, count, demo, terrain, here, self._store_stamp())
            now = time.time()
            hit = self._cache.get(key)
            if hit and now - hit[0] < CACHE_S:
                return hit[1]
            argv = [
                "rfmap",
                "--freq",
                freq,
                "--radius",
                radius,
                "--cells",
                str(cells),
                "--count",
                str(count),
            ]
            if demo:
                argv.append("--demo")
            elif here:
                argv += ["--lat", str(here[0]), "--lon", str(here[1])]
            if store:
                argv += ["--dir", str(store)]
            if terrain:
                argv.append("--terrain")
            res = sdrdsp_json(argv, TIMEOUT_S, slot=self.slot, replace=True)
            res["time"] = now
            if len(self._cache) >= CACHE_MAX:
                self._cache.pop(min(self._cache, key=lambda k: self._cache[k][0]))
            self._cache[key] = (now, res)
            return res

        def routes(self, app):
            from fastapi import HTTPException, Request

            @app.get("/api/rfmap")
            async def rfmap(
                freq: str = "145M",
                radius: str = "15k",
                cells: int = 61,
                count: int = 5,
                demo: bool = False,
                terrain: bool = False,
            ):
                import asyncio

                from .units import parse_hz

                try:
                    hz = parse_hz(freq)
                except (TypeError, ValueError):
                    raise HTTPException(422, f"cannot read frequency {freq!r}") from None
                if not 9e3 <= hz <= 6e9:
                    raise HTTPException(422, "frequency must be between 9 kHz and 6 GHz")
                if radius not in RADII:
                    raise HTTPException(422, f"radius must be one of {', '.join(RADII)}")
                cells = max(21, min(int(cells), 101)) | 1
                count = max(1, min(int(count), 10))
                try:
                    res = await asyncio.to_thread(
                        self.compute, str(int(hz)), radius, cells, count, demo, terrain
                    )
                except PanelError as exc:
                    raise HTTPException(499 if str(exc) == "cancelled" else 422, str(exc)) from None
                return {**res, "has_location": location() is not None}

            def editable() -> str | None:
                if stations_file is None:
                    return "setting the position needs sdrbox serve --allow-edit"
                return stations_file.writable()

            @app.get("/api/location")
            def get_location():
                here = location()
                return {
                    "location": {"lat": here[0], "lon": here[1]} if here else None,
                    "editable": editable() is None,
                    "reason": editable(),
                    "stations": stations(),
                }

            async def put_location(request: Request):
                from .editor import EditError

                if reason := editable():
                    raise HTTPException(403, reason)
                try:
                    body = await request.json()
                except ValueError:
                    raise HTTPException(400, "body must be JSON") from None
                if not isinstance(body, dict):
                    raise HTTPException(400, 'body must be {"lat": .., "lon": ..}')
                remote = body.get("station")
                if remote in ("", "this box"):
                    remote = None
                try:
                    saved = stations_file.set_location(
                        body.get("lat"), body.get("lon"), body.get("alt"), remote=remote
                    )
                except EditError as exc:
                    raise HTTPException(422, str(exc)) from None
                from .commands import location_of

                here = location_of(saved.config.sections)
                # Jobs started from now on (and this panel) use the new place;
                # running stations keep theirs until they restart.
                if getattr(manager, "settings", None) is not None:
                    manager.settings = dataclasses.replace(manager.settings, location=here)
                if hasattr(manager, "reload"):
                    manager.reload(saved.config)
                self._cache.clear()
                return {
                    "location": {"lat": here[0], "lon": here[1]} if here else None,
                    "stations": stations(),
                    "backup": str(saved.backup) if saved.backup else None,
                }

            # This module has `from __future__ import annotations` and Request
            # is imported here, not at the top: FastAPI must get the real class.
            put_location.__annotations__["request"] = Request
            app.put("/api/location")(put_location)

            @app.post("/api/rfmap/cancel")
            def cancel():
                return {"cancelled": self.slot.cancel()}

        def status(self):
            run = self.slot.view()
            return {"running": run} if run else None

    return RFMapPanel()


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--rfmap-dir",
        help="RF map store of `sdrdsp rfmap fetch/import` (default <context store>/rfmap)",
    )
