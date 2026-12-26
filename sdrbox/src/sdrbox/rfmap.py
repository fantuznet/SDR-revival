"""RF map panel: where around the box it is noisy and where it is quiet.

Shows `sdrdsp rfmap` in the dashboard: the noise layers (man-made noise from
land use, power lines and railways, in-band transmitters, front-end
overload, WiFi density) and the quietness score on a grid around the
station's `location:`, for a chosen frequency, with the suggested quiet
sites, the transmitters and lines on top, and a strip of the same spot
across the bands. The data is whatever `sdrdsp rfmap fetch` / `import` put
in the store (default <context store>/rfmap); without it, or without a
location, the panel shows what is missing. The made-up town is shown only
when the user explicitly selects it (`demo=1`).

    GET /api/rfmap?freq=145M&radius=15k&cells=61&count=5&demo=0&terrain=0
    GET/POST/DELETE /api/rfmap/terrain?lat=46.5&lon=7.5&radius=15k
    POST /api/rfmap/terrain/cancel
                 &lat=..&lon=..   map another spot than the box (a site to survey)
    GET /api/rfmap/data?lat=..&lon=..&radius=15k
                                 what the store holds (areas, imports) and how
                                 much of that map it covers
    POST /api/rfmap/fetch        {"lat", "lon", "radius"}: get the area's open
                                 data once from Overpass (default: the box)
    POST /api/rfmap/import?kind=repeaters|transmitters|opencellid|wigle|overpass|measurements
                           |ofcom|agcom|fcc|acma&replace=0
                                 the file as the request body: added to the store
    DELETE /api/rfmap/data/{name}  forget an area or an imported kind
    GET /api/rfmap/radios?freq=145M  radios that can take a reading (free, reach it)
    POST /api/rfmap/measure      {"device", "freq", "lat"?, "lon"?, "source"?, "acc_m"?}
                                 optional antenna label, bias_tee=false to force
                                 DC off, take_over=true to pause a station.
                                 Configured power requires receiver_id from
                                 /radios and confirm_dc=true.
    GET /api/rfmap/measurements.csv  every measured point, for a spreadsheet
    GET /api/rfmap/query?lat=..&lon=..&radius=15k
                                 the Overpass query for that area, to run on
                                 another computer when the box is never online
    POST /api/rfmap/register     {"id": "ch-broadcast"}: get an official transmitter
                                 register, whole; it learns no position
    POST /api/rfmap/place        {"name"}: find a place with OpenStreetMap's Nominatim,
                                 which gets that name and nothing else
    GET /api/rfmap/wifi          whether this box's WiFi card can count networks
    POST /api/rfmap/wifi         {"lat"?, "lon"?, "source"?}: count them here
    GET/DELETE /api/rfmap/wigle  whether a WiGLE token is kept; forget it
    POST /api/rfmap/wigle        {"lat", "lon", "radius", "name"?, "token"?,
                                 "remember"?}: count the area with your account
    GET /api/rfmap/hearham       local directory status, never contacts a provider
    POST /api/rfmap/hearham?action=refresh|enable|disable|forget
                                 one download or opt-in daily updates
    GET/POST /api/rfmap/oevsv    the same for Austria's own list
    GET /api/location            where the box is, where that comes from, every
                                 other station with a position (edge nodes, TDOA
                                 nodes), and whether positions can be set here
    PUT /api/location            {"lat": .., "lon": .., "alt": .., "station": ..}
                                 the box: into the stations file's `location:`
                                 with --allow-edit, else into sdrbox's own
                                 /var/lib/sdrbox/location.yaml (sdrbox.location),
                                 which needs no option; with station, that edge
                                 node's `remotes: <station>: location:` (needs
                                 --allow-edit)
    DELETE /api/location         forget the dashboard's position: the stations
                                 file's `location:` counts again
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import re
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

from . import regions, wigle
from .invent import PanelError, Slot, sdrdsp_json, slot_owner
from .rfmap_inputs import input_stamp
from .wificount import Counter, WifiError

# What `sdrdsp rfmap-fetch` says when it cannot reach Overpass, and what the panel shows.
OFFLINE_PREFIX = "could not get the open data ("
OFFLINE_TEXT = (
    "Could not reach the open data server (offline?). "
    "The details are in the sdrbox log. Offline, import an Overpass file instead."
)

# Recheck map inputs on every visit. Time is a backstop for age-based data
# advisories. Bound the encoded responses separately from their count.
CACHE_S = 3600.0
CACHE_MAX = 16
CACHE_BYTES = 32 << 20
# Terrain shading takes seconds per map on a fast PC, minutes on a slow one.
TIMEOUT_S = 180.0
# Another page's map can wait this long for its turn, and this many pages can.
WAIT_S = 60.0
MAX_WAITING = 8
# The geocoder's usage policy: one question a second from everybody here together.
PLACE_PAUSE_S = 1.0
PLACE_TIMEOUT_S = 25.0
# Overpass retries busy answers with pauses: up to about three minutes.
FETCH_TIMEOUT_S = 300.0
# The French register is a download of 62 MB, then a minute of work on a small box.
# The American one is six slow searches on the FCC's side.
REGISTER_TIMEOUT_S = 1200.0
MAX_IMPORT_BYTES = 64 * 1024 * 1024
MAX_REPEATER_BYTES = 2 << 20
IMPORT_KINDS = (
    "repeaters", "transmitters", "opencellid", "wigle", "overpass", "measurements",
    "ofcom", "agcom", "fcc", "acma",  # official registers that a person downloads
)  # fmt: skip
WIGLE_TILES = 5  # per side: 25 questions of the account's allowance
RADII = ("2k", "5k", "10k", "15k", "25k", "40k")


class _MapCache:
    """Process-local LRU. Never keep the expanded grid of Python objects."""

    def __init__(self):
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple, tuple[float, bytes]] = OrderedDict()
        self._size = 0
        self._generation = 0

    def clear(self):
        with self._lock:
            self._generation += 1  # reject results still being computed
            self._entries.clear()
            self._size = 0

    def lookup(self, key: tuple) -> tuple[bytes | None, int]:
        with self._lock:
            item = self._entries.get(key)
            if item:
                created, body = item
                if time.monotonic() - created < CACHE_S:
                    self._entries.move_to_end(key)
                    return body, self._generation
                self._size -= len(self._entries.pop(key)[1])
            return None, self._generation

    def remember(self, key: tuple, body: bytes, generation: int):
        with self._lock:
            if self._generation != generation or len(body) > CACHE_BYTES:
                return
            if key in self._entries:
                self._size -= len(self._entries.pop(key)[1])
            while len(self._entries) >= CACHE_MAX or self._size + len(body) > CACHE_BYTES:
                self._size -= len(self._entries.popitem(last=False)[1][1])
            self._entries[key] = (time.monotonic(), body)
            self._size += len(body)


class Busy(PanelError):
    """Another map is being calculated and this one's turn did not come."""


class _Run:
    """One calculation and the requests that wait for it."""

    def __init__(self, slot: Slot, key, work):
        self.key = key
        self._slot = slot
        self._lock = threading.Lock()
        self._askers: set[_Asker] = set()
        self._stop = threading.Event()  # the slot knows this calculation by it
        self.task = asyncio.create_task(asyncio.to_thread(work, self._stop))

    def join(self, asker: _Asker) -> bool:
        with self._lock:
            if self._stop.is_set():
                return False
            self._askers.add(asker)
            asker.run = self
            return True

    def leave(self, asker: _Asker) -> None:
        with self._lock:
            self._askers.discard(asker)
            if self._askers:
                return
            self._stop.set()
        self._slot.cancel(self._stop)


class _Asker:
    """A request, as `slot_owner` sees it: gone means that its run loses one asker."""

    run: _Run | None = None

    def cancel(self, _owner) -> None:
        if self.run:
            self.run.leave(self)


class _Runs:
    """One calculation at a time. The same map is shared, another one waits its turn.

    All methods run in the event loop, so waiting holds no worker thread.
    """

    def __init__(self, slot: Slot):
        self._slot = slot
        self._current: _Run | None = None
        self._waiting = 0

    def _finished(self, task) -> None:
        self._current = None
        if not task.cancelled():
            task.exception()  # read here in case every asker has gone

    async def get(self, request, key, work):
        """work(stop event) in a thread, once for everyone who asks for `key` meanwhile."""
        asker = _Asker()
        async with slot_owner(request, asker) as gone:
            until = time.monotonic() + WAIT_S
            while True:
                if self._current is None:
                    self._current = _Run(self._slot, key, work)
                    self._current.task.add_done_callback(self._finished)
                run = self._current
                if run.key == key and run.join(asker):
                    break
                left = until - time.monotonic()
                if left <= 0 or self._waiting >= MAX_WAITING:
                    raise Busy(
                        "The box is calculating a map for another page. Try again in a moment."
                    )
                self._waiting += 1
                try:
                    await asyncio.wait([run.task], timeout=min(left, 1.0))
                finally:
                    self._waiting -= 1
                if gone.is_set():
                    raise PanelError("cancelled")
            if gone.is_set():  # left at the moment of joining
                run.leave(asker)
            return await asyncio.shield(run.task)


def make_extension(args, config, manager):
    from .extensions import Extension

    store = getattr(args, "rfmap_dir", None)
    stations_file = None
    # Until the setup ran, the file is the packaged example and belongs to it (firstrun.py).
    first_run = bool(getattr(args, "first_run", False))
    if getattr(args, "allow_edit", False) and getattr(args, "config", None) and not first_run:
        from .editor import StationsFile

        backups = getattr(args, "backup_dir", None)
        stations_file = StationsFile(Path(args.config), Path(backups) if backups else None)

    locked = bool(getattr(args, "lock_location", False))
    # Called with the new (lat, lon) after a move (the Ham info panel listens).
    from .location import listeners

    on_move = listeners(manager)

    def location():
        # Read each time: the position can be set from the panel while running.
        return getattr(getattr(manager, "settings", None), "location", None)

    def config_now():
        """The stations file as it is now, with the dashboard's position."""
        from . import config as cfg_mod
        from . import firstrun

        path = getattr(args, "config", None)
        conf = getattr(manager, "config", None)
        if path:
            with contextlib.suppress(cfg_mod.ConfigError, OSError, ValueError):
                now = cfg_mod.load(path)
                return firstrun.blank(now) if first_run else now
        if conf is not None:
            return cfg_mod.with_location(
                dataclasses.replace(conf, sections={k: v for k, v in conf.sections.items()})
            )
        return None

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
        page = "spectrum"

        def __init__(self):
            self._cache = _MapCache()
            self.slot = Slot()
            self.runs = _Runs(self.slot)
            # Store changes (get an area, import, forget): one at a time.
            self.data_slot = Slot()
            self.terrain_slot = Slot()
            self.place_gate = threading.Lock()
            self._place_asked = float("-inf")
            self._terrain_gate = threading.BoundedSemaphore(1)
            self._terrain_generation = 0
            # Reserve before an upload is read, not only when its eventual
            # import subprocess starts. This bounds concurrent ingestion and
            # coordinates it with fetch/forget store mutations.
            self._data_gate = threading.BoundedSemaphore(1)
            from .hamfeed import FEEDS, Directory
            from .rfmeasure import Measurer

            self.directories = {source: Directory(args, manager, source) for source in FEEDS}
            self.directory = self.directories["hearham"]
            on_move.extend(d.wake for d in self.directories.values())

            self.measurer = Measurer(manager)
            self.wifi = Counter(demo=self.measurer.demo)
            self._measuring = threading.Lock()

        def start(self):
            for directory in self.directories.values():
                directory.start()

        def stop(self):
            for directory in self.directories.values():
                directory.stop()

        def data(
            self,
            argv: list[str],
            timeout: float = 60.0,
            pre_reserved: bool = False,
            env: dict[str, str] | None = None,
        ) -> dict:
            """sdrdsp.panel rfmap-* against the same store the map reads."""
            if store:
                argv = [*argv, "--dir", str(store)]
            reads = argv[0] in ("rfmap-data", "rfmap-query", "rfmap-points")
            owns_gate = False
            if not reads and not pre_reserved:
                owns_gate = self._data_gate.acquire(blocking=False)
                if not owns_gate:
                    raise PanelError("another experiment is still running (RF map data)")
            try:
                # Reading never waits for a download that is under way.
                more = {"env": env} if env else {}
                slot = Slot() if reads else self.data_slot
                res = sdrdsp_json(argv, timeout, slot=slot, **more)
                if not reads:
                    self._cache.clear()  # the next map uses the new data
                return res
            finally:
                if not reads and owns_gate:
                    self._data_gate.release()

        def place(self, name: str) -> dict:
            """Ask the geocoder, not sooner than a second after the last question."""
            if not self.place_gate.acquire(blocking=False):
                raise Busy("A place search is running. Try again in a moment.")
            try:
                time.sleep(max(0.0, self._place_asked + PLACE_PAUSE_S - time.monotonic()))
                try:
                    return sdrdsp_json(["rfmap-place", f"--name={name}"], PLACE_TIMEOUT_S)
                finally:
                    self._place_asked = time.monotonic()
            finally:
                self.place_gate.release()

        def tiles(self, argv: list[str]) -> dict:
            # Keep the reservation until the child is reaped, even on client
            # disconnect. A partial fetch may have installed complete tiles.
            try:
                return sdrdsp_json(
                    argv, FETCH_TIMEOUT_S if argv[1] == "fetch" else 30.0, slot=self.terrain_slot
                )
            finally:
                if argv[1] != "status":
                    self._terrain_generation += 1
                self._terrain_gate.release()

        def look_up(
            self,
            freq: str,
            radius: str,
            cells: int,
            count: int,
            demo: bool,
            terrain: bool,
            spot: tuple[float, float] | None = None,
            elevation: bool = False,
        ) -> tuple[bytes | None, tuple, Callable[[threading.Event], bytes]]:
            """The remembered map if there is one, its key, and how to calculate it."""
            box = location()
            here = spot or box
            uses_dem = terrain or elevation
            stamp = input_stamp(store, terrain=uses_dem)
            key = (
                freq,
                radius,
                cells,
                count,
                demo,
                terrain,
                elevation,
                self._terrain_generation if uses_dem else 0,
                here,
                spot is not None,
                box is not None,
                stamp,
                tuple(d.generation for d in self.directories.values()),
            )
            body, generation = self._cache.lookup(key)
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
                argv += ["--lat", f"{here[0]:.6f}", "--lon", f"{here[1]:.6f}"]
            if store:
                argv += ["--dir", str(store)]
            if terrain:
                argv.append("--terrain")
            if elevation:
                argv.append("--elevation")

            def calculate(stop: threading.Event) -> bytes:
                res = sdrdsp_json(argv, TIMEOUT_S, slot=self.slot, owner=stop)
                if (res.get("source") == "demo" and not demo) or "measured_db" not in (
                    res.get("layers") or {}
                ):
                    raise PanelError(
                        "The SDR DSP helper returned an older RF map format. Update sdrbox and "
                        "sdrdsp together, restart the dashboard and reload this page."
                    )
                res["time"] = time.time()
                res["spot"] = spot is not None
                res["has_location"] = box is not None
                # Encode once off the event loop. An in-flight CLI import or tile
                # update must not make a mixed snapshot reusable on the next visit.
                fresh = json.dumps(
                    res, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                ).encode()
                if stamp is not None and stamp == input_stamp(store, terrain=uses_dem):
                    self._cache.remember(key, fresh, generation)
                return fresh

            return body, key, calculate

        def routes(self, app):
            from fastapi import HTTPException, Request, Response

            async def rfmap(
                request,
                freq: str = "145M",
                radius: str = "15k",
                cells: int = 61,
                count: int = 5,
                demo: bool = False,
                terrain: bool = False,
                elevation: bool = False,
                lat: float | None = None,
                lon: float | None = None,
            ):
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
                spot = check_spot(lat, lon)
                try:
                    body, key, calculate = await asyncio.to_thread(
                        self.look_up,
                        str(int(hz)),
                        radius,
                        cells,
                        count,
                        demo,
                        terrain,
                        spot,
                        elevation,
                    )
                    hit = body is not None
                    if not hit:
                        body = await self.runs.get(request, key, calculate)
                except PanelError as exc:
                    code = 409 if isinstance(exc, Busy) else 422
                    raise HTTPException(
                        499 if str(exc) == "cancelled" else code, str(exc)
                    ) from None
                return Response(
                    body,
                    media_type="application/json",
                    headers={
                        "X-RFMap-Cache": "hit" if hit else "miss",
                        "Cache-Control": "no-store",
                    },
                )

            rfmap.__annotations__["request"] = Request
            app.get("/api/rfmap")(rfmap)

            def check_spot(lat, lon) -> tuple[float, float] | None:
                if lat is None and lon is None:
                    return None
                # JSON booleans are subclasses of int but are not coordinates.
                if not (
                    type(lat) in (int, float)
                    and type(lon) in (int, float)
                    and -90 <= lat <= 90
                    and -180 <= lon <= 180
                ):
                    raise HTTPException(422, "a spot needs lat -90..90 and lon -180..180")
                return (round(float(lat), 6), round(float(lon), 6))

            def where(lat, lon, radius) -> list[str]:
                """--lat/--lon/--radius for a spot, else the box."""
                if radius not in RADII:
                    raise HTTPException(422, f"radius must be one of {', '.join(RADII)}")
                spot = check_spot(lat, lon) or location()
                argv = ["--radius", radius]
                if spot:
                    argv += ["--lat", f"{spot[0]:.6f}", "--lon", f"{spot[1]:.6f}"]
                return argv

            async def finish_data(worker, status=422):
                try:
                    return await asyncio.shield(worker)
                except asyncio.CancelledError:
                    # The thread and subprocess continue after a request goes
                    # away. Keep their reservation and consume their result;
                    # their worker-owned finally blocks perform cleanup.
                    def consume(done):
                        with contextlib.suppress(Exception, asyncio.CancelledError):
                            done.result()

                    worker.add_done_callback(consume)
                    raise
                except PanelError as exc:
                    msg = str(exc)
                    if msg.startswith("another experiment is still running"):
                        raise HTTPException(
                            409,
                            "the RF map data is busy (a download or import): try again in a moment",
                        ) from None
                    raise HTTPException(status, msg) from None

            async def run_data(argv, timeout=60.0, status=422, env=None):
                worker = asyncio.create_task(asyncio.to_thread(self.data, argv, timeout, env=env))
                return await finish_data(worker, status)

            async def json_body(request) -> dict:
                try:
                    body = await request.json()
                except (ValueError, RecursionError):
                    raise HTTPException(400, "body must be JSON") from None
                if not isinstance(body, dict):
                    raise HTTPException(400, "body must be a JSON object")
                return body

            async def terrain_request(action, lat, lon, radius):
                # Always use an explicit centre. A station may have moved
                # between displaying the area and confirming a download.
                here = check_spot(lat, lon)
                if here is None or radius not in (*RADII, "50k", "200k"):
                    raise HTTPException(
                        422, "Select a map area, the 50 km survey area or the 200 km around it."
                    )
                argv = [
                    "rfmap-terrain",
                    action,
                    "--lat",
                    f"{here[0]:.6f}",
                    "--lon",
                    f"{here[1]:.6f}",
                    "--radius",
                    radius,
                ]
                if not self._terrain_gate.acquire(blocking=False):
                    raise HTTPException(
                        409,
                        "Terrain tiles are busy. Try again when the current operation finishes.",
                    )
                try:
                    worker = asyncio.create_task(asyncio.to_thread(self.tiles, argv))
                except BaseException:
                    self._terrain_gate.release()
                    raise
                return await finish_data(worker)

            @app.get("/api/rfmap/terrain")
            async def terrain_status(lat: float, lon: float, radius: str):
                return await terrain_request("status", lat, lon, radius)

            @app.post("/api/rfmap/terrain")
            async def terrain_fetch(lat: float, lon: float, radius: str):
                return await terrain_request("fetch", lat, lon, radius)

            @app.delete("/api/rfmap/terrain")
            async def terrain_clear(lat: float, lon: float, radius: str):
                return await terrain_request("clear", lat, lon, radius)

            @app.post("/api/rfmap/terrain/cancel")
            def cancel_terrain():
                return {"cancelled": self.terrain_slot.cancel()}

            def directory_routes(source, directory):
                @app.get(f"/api/rfmap/{source}")
                def repeater_directory():
                    return directory.status()

                @app.post(f"/api/rfmap/{source}")
                def update_directory(action: str):
                    if action not in ("refresh", "enable", "disable", "forget"):
                        raise HTTPException(422, "Choose refresh, enable, disable or forget.")
                    state = directory.status()
                    if state["busy"]:
                        raise HTTPException(409, f"A {directory.name} update is already running.")
                    if action in ("refresh", "enable"):
                        if not state["available"]:
                            raise HTTPException(403, state["reason"])
                        if state["retry_after"] and (action == "refresh" or not state["fresh"]):
                            raise HTTPException(
                                429,
                                f"Please wait before downloading {directory.name} again.",
                                headers={"Retry-After": str(state["retry_after"])},
                            )
                    try:
                        # This sync route runs in a worker. A disconnect cannot release
                        # its reservation while the bounded download is still running.
                        return directory.apply(action)
                    except PanelError as exc:
                        raise HTTPException(502, str(exc)) from None

            for source, directory in self.directories.items():
                directory_routes(source, directory)

            @app.get("/api/rfmap/data")
            async def rfmap_data(
                lat: float | None = None, lon: float | None = None, radius: str = "15k"
            ):
                return await run_data(["rfmap-data", *where(lat, lon, radius)])

            @app.get("/api/rfmap/query")
            async def rfmap_query(
                lat: float | None = None, lon: float | None = None, radius: str = "15k"
            ):
                from fastapi.responses import PlainTextResponse

                res = await run_data(["rfmap-query", *where(lat, lon, radius)])
                return PlainTextResponse(
                    res["query"],
                    headers={"Content-Disposition": 'attachment; filename="rfmap-area.overpassql"'},
                )

            async def fetch_area(request: Request):
                try:
                    body = await request.json()
                except ValueError:
                    body = {}
                if not isinstance(body, dict):
                    raise HTTPException(400, 'body must be {"lat": .., "lon": .., "radius": ..}')
                argv = where(body.get("lat"), body.get("lon"), str(body.get("radius") or "15k"))
                if "--lat" not in argv:
                    raise HTTPException(
                        422, "no position: set the box's position or pick a spot first"
                    )
                # Overpass is busy at times: a failure there is not this box's fault.
                try:
                    return await run_data(["rfmap-fetch", *argv], FETCH_TIMEOUT_S, status=502)
                except HTTPException as exc:
                    detail = str(exc.detail)
                    if exc.status_code != 502 or not detail.startswith(OFFLINE_PREFIX):
                        raise
                    # The raw urlopen/proxy text is for the log, not the panel.
                    sys.stderr.write(f"sdrbox rfmap: {detail}\n")
                    raise HTTPException(502, OFFLINE_TEXT) from None

            fetch_area.__annotations__["request"] = Request
            app.post("/api/rfmap/fetch")(fetch_area)

            async def fetch_register(request: Request):
                ident = (await json_body(request)).get("id")
                if not isinstance(ident, str) or not re.fullmatch(r"[a-z]{2}-[a-z]{2,20}", ident):
                    raise HTTPException(422, "no such register")
                return await run_data(["rfmap-register", ident], REGISTER_TIMEOUT_S, status=502)

            async def find_place(request: Request, response: Response):
                name = (await json_body(request)).get("name")
                name = name.strip() if isinstance(name, str) else ""
                if not (2 <= len(name) <= 120 and name.isprintable()):
                    raise HTTPException(422, "type the name of a place, 2 to 120 characters")
                response.headers["Cache-Control"] = "no-store"
                try:
                    return await asyncio.to_thread(self.place, name)
                except Busy as exc:
                    raise HTTPException(429, str(exc)) from None
                except PanelError as exc:
                    raise HTTPException(502, str(exc)) from None

            find_place.__annotations__.update(request=Request, response=Response)
            app.post("/api/rfmap/place")(find_place)

            fetch_register.__annotations__["request"] = Request
            app.post("/api/rfmap/register")(fetch_register)

            @app.get("/api/rfmap/wifi")
            def wifi_card():
                why = self.wifi.unavailable()
                return {"available": why is None, "why": why}

            async def count_wifi(request: Request):
                from .rfmeasure import MeasureError

                body = await json_body(request)
                try:
                    where = self.measurer.position(body)
                    heard = await asyncio.to_thread(self.wifi.count)
                except MeasureError as exc:
                    raise HTTPException(exc.status, str(exc)) from None
                except WifiError as exc:
                    raise HTTPException(422, str(exc)) from None
                kept = await run_data(
                    ["rfmap-wifi-count", "--lat", f"{where['lat']:.6f}",
                     "--lon", f"{where['lon']:.6f}", "--count", str(heard["networks"])]
                )  # fmt: skip
                more = {"heard": heard["networks"], "fresh": heard["fresh"], "position": where,
                        "bands": heard.get("bands")}  # fmt: skip
                return {**kept, **more}

            count_wifi.__annotations__["request"] = Request
            app.post("/api/rfmap/wifi")(count_wifi)

            @app.get("/api/rfmap/wigle")
            def wigle_state():
                return {"saved": wigle.saved() is not None}

            @app.delete("/api/rfmap/wigle")
            def wigle_forget():
                return {"removed": wigle.forget(), "saved": False}

            async def wigle_count(request: Request):
                body = await json_body(request)
                argv = where(body.get("lat"), body.get("lon"), str(body.get("radius") or "15k"))
                if "--lat" not in argv:
                    raise HTTPException(422, "no position: set the box's position or pick a spot")
                given = "name" in body or "token" in body
                try:
                    name, token = (
                        wigle.check(body.get("name"), body.get("token"))
                        if given
                        else wigle.saved() or wigle.check(None, None)
                    )
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from None
                res = await run_data(
                    ["rfmap-wigle", *argv, "--tiles", str(WIGLE_TILES)],
                    FETCH_TIMEOUT_S,
                    status=502,
                    env={"WIGLE_API_NAME": name, "WIGLE_API_TOKEN": token},
                )
                got = res["wigle"]
                if given and body.get("remember") is True:
                    # Only a newly answered tile confirms this account, even if
                    # the day's allowance ran out before all tiles came back.
                    if got.get("asked", 0) > 0:
                        try:
                            await asyncio.to_thread(wigle.remember, name, token)
                        except OSError:
                            res["remember_error"] = "The token could not be saved on the box."
                    elif not got["error"]:
                        res["remember_error"] = (
                            "The account could not be verified from cached or older results "
                            "and was not saved."
                        )
                return res

            wigle_count.__annotations__["request"] = Request
            app.post("/api/rfmap/wigle")(wigle_count)

            async def import_file(request: Request, kind: str, replace: bool = False):
                if kind not in IMPORT_KINDS:
                    raise HTTPException(422, f"kind must be one of {', '.join(IMPORT_KINDS)}")
                if not self._data_gate.acquire(blocking=False):
                    raise HTTPException(
                        409,
                        "the RF map data is busy (a download or import): try again in a moment",
                    )
                gate_owned = True
                fd, tmp = -1, None
                temp_owned = False
                try:
                    fd, tmp = tempfile.mkstemp(prefix="sdrbox-rfmap-", suffix=".import")
                    temp_owned = True
                    total = 0
                    limit = MAX_REPEATER_BYTES if kind == "repeaters" else MAX_IMPORT_BYTES
                    with os.fdopen(fd, "wb") as fh:
                        fd = -1
                        async for chunk in request.stream():
                            total += len(chunk)
                            if total > limit:
                                raise HTTPException(
                                    413,
                                    f"file too big (over {limit >> 20} MiB)",
                                )
                            if chunk:
                                write = asyncio.create_task(asyncio.to_thread(fh.write, chunk))
                                try:
                                    await asyncio.shield(write)
                                except asyncio.CancelledError:
                                    # Do not close the descriptor underneath an
                                    # in-flight worker write.
                                    with contextlib.suppress(Exception):
                                        await write
                                    raise
                    if not total:
                        raise HTTPException(400, "empty file")
                    # Readable by the sdrdsp python, which may run as the same user only.
                    argv = ["rfmap-import", kind, tmp]
                    if replace:
                        argv.append("--replace")

                    def import_and_clean():
                        try:
                            return self.data(argv, 120.0, pre_reserved=True)
                        finally:
                            with contextlib.suppress(OSError):
                                os.unlink(tmp)
                            self._data_gate.release()

                    worker = asyncio.create_task(asyncio.to_thread(import_and_clean))
                    # The worker now owns both reservation and temporary file,
                    # including when the request task is cancelled.
                    gate_owned = temp_owned = False
                    return await finish_data(worker)
                finally:
                    if fd >= 0:
                        os.close(fd)
                    if temp_owned and tmp:
                        with contextlib.suppress(OSError):
                            os.unlink(tmp)
                    if gate_owned:
                        self._data_gate.release()

            import_file.__annotations__["request"] = Request
            app.post("/api/rfmap/import")(import_file)

            def survey_frequency(value):
                from .units import parse_hz

                try:
                    if isinstance(value, str) and len(value) > 48:
                        raise ValueError
                    hz = parse_hz(value)
                except (TypeError, ValueError, OverflowError):
                    raise HTTPException(422, "cannot read frequency") from None
                if not 9e3 <= hz <= 6e9:
                    raise HTTPException(422, "frequency must be between 9 kHz and 6 GHz")
                return hz

            @app.get("/api/rfmap/radios")
            def rfmap_radios(freq: str = "145M"):
                hz = survey_frequency(freq)
                position = self.measurer.auto_position()
                return {
                    "freq": hz,
                    "radios": self.measurer.radios(hz),
                    "position_source": position["source"] if position else None,
                }

            async def measure(request: Request):
                import json

                from .rfmeasure import MeasureError

                try:
                    body = await request.json()
                except (ValueError, RecursionError):
                    raise HTTPException(400, "body must be JSON") from None
                device = body.get("device") if isinstance(body, dict) else None
                if not isinstance(device, str) or not 1 <= len(device) <= 128:
                    raise HTTPException(400, 'body must be {"device": .., "freq": ..}')
                hz = survey_frequency(body.get("freq"))

                def measure_and_save():
                    try:
                        point = self.measurer.measure(device, hz, body)
                        saved = self.data(
                            ["rfmap-point", json.dumps(point, allow_nan=False)], pre_reserved=True
                        )
                        return {"point": point, "total": saved["total"]}
                    finally:
                        self._data_gate.release()
                        self._measuring.release()

                # Reserve both slots before interrupting a station. The worker
                # owns them through capture, station resumption and persistence,
                # even if the browser disconnects while the radio is in use.
                if not self._measuring.acquire(blocking=False):
                    raise HTTPException(409, "a reading is under way: wait for it")
                if not self._data_gate.acquire(blocking=False):
                    self._measuring.release()
                    raise HTTPException(409, "the RF map data is busy: try again in a moment")
                try:
                    worker = asyncio.get_running_loop().run_in_executor(None, measure_and_save)
                except BaseException:
                    self._data_gate.release()
                    self._measuring.release()
                    raise
                try:
                    return await finish_data(worker)
                except MeasureError as exc:
                    raise HTTPException(exc.status, str(exc)) from None

            measure.__annotations__["request"] = Request
            app.post("/api/rfmap/measure")(measure)

            @app.get("/api/rfmap/measurements.csv")
            async def measurements_csv():
                from fastapi.responses import PlainTextResponse

                res = await run_data(["rfmap-points"])
                return PlainTextResponse(
                    res["csv"],
                    media_type="text/csv",
                    headers={
                        "Content-Disposition": 'attachment; filename="rfmap-measurements.csv"'
                    },
                )

            @app.delete("/api/rfmap/data/{name}")
            async def forget(name: str):
                return await run_data(["rfmap-forget", name])

            from . import location as own

            def file_editable() -> str | None:
                if stations_file is None:
                    return "setting an edge node's position needs sdrbox serve --allow-edit"
                return stations_file.writable()

            def editable() -> str | None:
                """Why the box's position cannot be set here, or None."""
                if stations_file is not None and stations_file.writable() is None:
                    return None
                if locked:
                    return "the position is locked (sdrbox serve --lock-location)"
                return own.writable()

            def described() -> dict:
                here = location()
                conf = getattr(manager, "config", None)
                raw = (getattr(conf, "sections", None) or {}).get("location")
                return {
                    "location": {"lat": here[0], "lon": here[1]} if here else None,
                    "alt": raw.get("alt") if isinstance(raw, dict) else None,
                    "source": "dashboard" if own.read() else ("stations file" if here else None),
                    "dashboard_file": str(own.path()),
                    "editable": editable() is None,
                    "reason": editable(),
                    "remotes_editable": file_editable() is None,
                    "restart": own.restart_ready() is None,
                    "restart_reason": own.restart_ready(),
                    # Whose frequencies count, and from the next start on (docs/regions.md).
                    "receiving": regions.said(conf),
                }

            def moved(conf) -> None:
                from .commands import location_of

                here = location_of(conf.sections) if conf is not None else None
                # Jobs started from now on (and the panels) use the new place;
                # running stations keep theirs until they restart.
                if getattr(manager, "settings", None) is not None:
                    manager.settings = dataclasses.replace(manager.settings, location=here)
                if hasattr(manager, "reload") and conf is not None:
                    manager.reload(conf)
                self._cache.clear()
                for fn in on_move:
                    fn(here)

            @app.get("/api/location")
            def get_location():
                return {**described(), "stations": stations()}

            async def put_location(request: Request):
                from .editor import EditError

                try:
                    body = await request.json()
                except ValueError:
                    raise HTTPException(400, "body must be JSON") from None
                if not isinstance(body, dict):
                    raise HTTPException(400, 'body must be {"lat": .., "lon": ..}')
                remote = body.get("station")
                if remote in ("", "this box"):
                    remote = None
                backup = None
                if remote is not None or (stations_file is not None and file_editable() is None):
                    if reason := file_editable():
                        raise HTTPException(403, reason)
                    try:
                        saved = stations_file.set_location(
                            body.get("lat"), body.get("lon"), body.get("alt"), remote=remote
                        )
                    except EditError as exc:
                        raise HTTPException(422, str(exc)) from None
                    conf, backup = saved.config, saved.backup
                    if remote is None and own.clear():
                        # The stations file is the one place again.
                        conf = config_now() or conf
                else:
                    if reason := editable():
                        raise HTTPException(403, reason)
                    try:
                        own.write(body.get("lat"), body.get("lon"), body.get("alt"))
                    except own.LocationError as exc:
                        raise HTTPException(422, str(exc)) from None
                    conf = config_now()
                moved(conf)
                return {
                    # In a thread: a place seen for the first time is looked up by sdrdsp.
                    **(await asyncio.to_thread(described)),
                    "stations": stations(),
                    "backup": str(backup) if backup else None,
                }

            @app.delete("/api/location")
            def forget_location():
                if locked:
                    raise HTTPException(
                        403, "the position is locked (sdrbox serve --lock-location)"
                    )
                removed = own.clear()
                moved(config_now())
                return {**described(), "removed": removed, "stations": stations()}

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
