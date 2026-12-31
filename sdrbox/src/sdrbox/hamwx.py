"""Ham info panel: space weather, band outlook, sun, satellite passes and the box's own numbers.

What a radio amateur checks before (and while) operating, on one card:

    solar flux, sunspots, Kp/A, X-ray class, protons,    `sdrdsp spacewx` (NOAA SWPC,
    NOAA R/S/G scales, alerts, 3-day forecast            cached, works offline)
    HF/VHF band outlook for 24 h, MUF/LUF, foF2          sdrdsp propagation model
    sunrise, sunset, grey line, aurora odds              computed for `location:`
    upcoming satellite passes                            orbital elements (sgp4)
    decodes per band and hour, ADS-B aircraft,           the message store and the
    WSPR spots per band, APRS stations                   WSPR / APRS logs
    repeaters and beacons around the box                 HearHam, ÖVSV and CSV lists
    HF beacons sending now                               sdrdsp.beacons, from the clock
    references (band plans, rules, services)             static/hamwx.js

The regular snapshot never waits on external services. A background thread
refreshes the space weather (each source at its own pace, see
sdrdsp.spacewx.SOURCES), the passes and the statistics, and the API hands
out the latest snapshot at once with the time each part was made. With no
network the panel shows the cached copy and says how old it is.

    GET  /api/hamwx            the latest snapshot
    GET  /api/hamwx/repeaters.csv       the nearby repeaters for CHIRP
    POST /api/hamwx/refresh    refresh weather (at most once a minute)
    POST /api/hamwx/downlinks/{norad}   optional SatNOGS DB lookup for a listed pass

Settings in the stations file (all optional):

    ham:
      satellites: [ISS, SO-50]   # passes to show (default ISS + scheduled satellites)
      min_elevation: 10          # degrees
      observatory: FUR           # INTERMAGNET magnetometer (default: the nearest)

The position comes from the stations file's `location:` or, set from the
dashboard, /var/lib/sdrbox/location.yaml (sdrbox.location); after a change the
panel fetches the weather and the observatory for the new place at once.
"""

from __future__ import annotations

import contextlib
import math
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from . import callprefixes, faults, hamdownlinks, hamlocal, moving, online, regions
from .coverage import distance_km
from .invent import PanelError, Slot, sdrdsp_json
from .paths import native

SPACEWX_DIR = native("/var/lib/sdrbox/spacewx")
SPACEWX_EVERY_S = 120.0  # sdrdsp only fetches the sources that are due
STATS_EVERY_S = 60.0
PASSES_EVERY_S = 600.0
FORCE_MIN_S = 60.0
# The project's made-up example point, used (and labelled) when the stations
# file has no `location:`: the global indices still make sense there.
EXAMPLE_POINT = (46.5, 7.0)

# What a station's frequency is called on the panel: ham bands (IARU Region 1)
# and the services the box usually decodes. (low Hz, high Hz, name)
BANDS: tuple[tuple[float, float, str], ...] = (
    (135.7e3, 137.8e3, "2200 m"),
    (472e3, 479e3, "630 m"),
    (1.81e6, 2.0e6, "160 m"),
    (3.5e6, 3.8e6, "80 m"),
    (5.3515e6, 5.3665e6, "60 m"),
    (7.0e6, 7.2e6, "40 m"),
    (10.1e6, 10.15e6, "30 m"),
    (14.0e6, 14.35e6, "20 m"),
    (18.068e6, 18.168e6, "17 m"),
    (21.0e6, 21.45e6, "15 m"),
    (24.89e6, 24.99e6, "12 m"),
    (28.0e6, 29.7e6, "10 m"),
    (50.0e6, 52.0e6, "6 m"),
    (70.0e6, 70.5e6, "4 m"),
    (87.5e6, 108e6, "FM broadcast"),
    (108e6, 137e6, "Airband"),
    (137e6, 138e6, "Weather satellites"),
    (144e6, 146e6, "2 m"),
    (156e6, 163e6, "Marine VHF / AIS"),
    (169.4e6, 169.8125e6, "Pagers 169 MHz"),
    (430e6, 440e6, "70 cm"),
    (433.05e6, 434.79e6, "ISM 433"),
    (446e6, 446.2e6, "PMR446"),
    (863e6, 870e6, "SRD 868"),
    (1030e6, 1030e6, "Mode S up"),
    (1090e6, 1090e6, "ADS-B"),
    (1240e6, 1300e6, "23 cm"),
    (1420e6, 1421e6, "Hydrogen line"),
    (1525e6, 1559e6, "L-band satellites"),
)


_PROFILE = {"SRD 868": "ism868", "FM broadcast": "fm"}  # whose edges they have


def bands_for(config: Any) -> tuple[tuple[float, float, str], ...]:
    """BANDS as they are in the station's country (regions.py)."""
    changed = regions.bands(config) if config is not None else {}
    if not changed:
        return BANDS
    out = []
    for low, high, name in BANDS:
        pid = _PROFILE.get(name, name.replace(" ", "").lower())
        if pid in changed:
            if changed[pid] is None:
                continue
            low, high = changed[pid][2:]
        out.append((low, high, name))
    # ISM before 33 cm: they share 902-928 MHz, and sensors are what a box decodes.
    new = {"ism915": "ISM 915", "33cm": "33 cm", "1.25m": "1.25 m", "wxradio": "Weather radio"}
    return (*out, *((*changed[pid][2:], name) for pid, name in new.items() if changed.get(pid)))


def planner_country(config: Any) -> str | None:
    """Whose amateur bands the outlook covers: the licence's country, else the
    first region's. None (the plan of Region 1) with a code that is no country's."""
    if config is None:
        return None
    try:
        lic = regions.licence(config)
        plan = regions.plan(config)
    except ValueError:  # `sdrbox check` says what is wrong
        return None
    code = lic["country"] if lic else plan.country
    if code in callprefixes.KNOWN:
        return code
    return f"ITU{plan.itu_region}" if plan.itu_region != 1 else None


def licence_class(config: Any) -> list[str]:
    """What tells sdrdsp the licence class: `licence: class:`, or a call sign that shows it."""
    lic = regions.licence(config) or {}  # planner_country has read it: no mistake left
    out: list[str] = []
    for key, flag in (("class", "--class"), ("callsign", "--callsign")):
        value = lic.get(key, "").strip()
        if value and not value.startswith("-") and len(value) <= 16:
            out += [flag, value]
    return out


def band_of(freq: float | None, table: tuple[tuple[float, float, str], ...] = BANDS) -> str:
    if not freq:
        return "other"
    hits = [b for b in table if b[0] - 1e3 <= freq <= b[1] + 1e3]
    if not hits:
        return "other"
    return min(hits, key=lambda b: b[1] - b[0])[2]  # the narrowest name wins (ISM in 70 cm)


def box_stats(
    store: Any,
    stations: dict,
    now: float,
    hours: int = 24,
    table: tuple[tuple[float, float, str], ...] = BANDS,
) -> dict | None:
    """Decodes per hour for the last `hours`, by kind and by band, from the message store."""
    if store is None or not hasattr(store, "hourly"):
        return None
    start = int(now // 3600) * 3600 - (hours - 1) * 3600
    rows = store.hourly(start)
    slots = [start + 3600 * i for i in range(hours)]
    index = {h: i for i, h in enumerate(slots)}
    kinds: dict[str, list[int]] = {}
    bands: dict[str, dict] = {}
    aircraft = [0] * hours
    for r in rows:
        i = index.get(int(r["hour"]))
        if i is None:
            continue
        kinds.setdefault(r["kind"], [0] * hours)[i] += r["n"]
        st = stations.get(r["station"])
        name = band_of(getattr(st, "freq", None), table)
        b = bands.setdefault(name, {"band": name, "count": 0, "stations": set(), "kinds": set()})
        b["count"] += r["n"]
        b["stations"].add(r["station"])
        b["kinds"].add(r["kind"])
        if r["kind"] == "adsb":
            aircraft[i] += r["idents"]
    band_rows = sorted(
        (
            {**b, "stations": sorted(b["stations"]), "kinds": sorted(b["kinds"])}
            for b in bands.values()
        ),
        key=lambda b: -b["count"],
    )
    total = sum(sum(v) for v in kinds.values())
    busiest = max(range(hours), key=lambda i: sum(v[i] for v in kinds.values())) if total else None
    return {
        "hours": slots,
        "kinds": kinds,
        "bands": band_rows,
        "aircraft_per_hour": aircraft,
        "total_24h": total,
        "busiest_hour": slots[busiest] if busiest is not None else None,
    }


def radio_stats(
    wspr_log: Path, aprs_log: Path, now: float, *, wspr_calls: set[str] | None = None
) -> dict | None:
    """WSPR spots per band and per hour, APRS stations and packets, from the decoder logs."""
    from .radiolog import _modules, tail_lines

    mods = _modules()
    if mods is None:
        return None
    wspr, aprs = mods
    out: dict = {}
    lines = tail_lines(wspr_log)
    if lines:
        spots = [s for s in (wspr.parse_all_wspr(ln, "", "") for ln in lines) if s]
        recent = [s for s in spots if 0 <= now - s["time"] <= 86400]
        if wspr_calls is not None:
            wspr_calls.update(s["tx_call"].upper() for s in recent if len(s["tx_call"]) <= 24)
        per_band: dict[str, dict] = {}
        for s in recent:
            b = per_band.setdefault(wspr.band(s["mhz"]), {"spots": 0, "calls": set()})
            b["spots"] += 1
            b["calls"].add(s["tx_call"])
        out["wspr"] = {
            "spots_24h": len(recent),
            "spots_total": len(spots),
            "bands": {
                k: {"spots": v["spots"], "stations": len(v["calls"])}
                for k, v in sorted(per_band.items(), key=lambda kv: -kv[1]["spots"])
            },
        }
    lines = tail_lines(aprs_log)
    if lines:
        res = aprs.stations(lines, None)
        out["aprs"] = {"stations": res["stations"], "packets": sum(res["packets"].values())}
    return out or None


def make_extension(args, config, manager):
    from .extensions import Extension

    settings = getattr(manager, "settings", None)
    sections = getattr(config, "sections", None) or {}
    ham = sections.get("ham") if isinstance(sections.get("ham"), dict) else {}
    explicit = getattr(args, "spacewx_dir", None)
    if explicit:
        cache_dir = Path(explicit)
    elif getattr(settings, "demo", False):
        cache_dir = Path(tempfile.gettempdir()) / "sdrbox-spacewx"
    else:
        cache_dir = SPACEWX_DIR
    from_dir = getattr(args, "spacewx_from_dir", None)
    offline = bool(getattr(args, "spacewx_offline", False))
    allow_lookup = not (
        offline
        or from_dir
        or getattr(settings, "demo", False)
        or getattr(args, "simulate", None) is not None
    )
    wspr_log = Path(getattr(args, "wspr_log", None) or native("/var/lib/sdrbox/wspr/ALL_WSPR.TXT"))
    aprs_log = Path(getattr(args, "aprs_log", None) or native("/var/lib/sdrbox/aprs/packets.log"))
    observatory = getattr(args, "magnetic_observatory", None) or (
        ham.get("observatory") if ham else None
    )

    class HamInfo(Extension):
        name = "hamwx"
        script = "hamwx.js"
        page = "ham"

        def __init__(self):
            self.lock = threading.Lock()
            self.spacewx: dict | None = None
            self.spacewx_error: str | None = None
            self.spacewx_at = 0.0
            self.stats: dict | None = None
            self.radio: dict | None = None
            self.nearby: dict | None = None
            self.catalogue = hamdownlinks.Catalogue()
            self.stats_at = 0.0
            self.passes: list[dict] = []
            self.passes_note: str | None = None
            self.passes_at = 0.0
            self.last_force = 0.0
            self._force = threading.Event()
            self._moved = threading.Event()
            self._stop = threading.Event()
            self._asking = Slot()  # so that stop() can end a question that still waits
            self._thread: threading.Thread | None = None
            self.busy = False
            self._asked_for: tuple[float, float] | None = None  # where a moving station was

        # -- work (background thread only) ---------------------------------
        def location(self) -> tuple[float, float] | None:
            # Read each time: the position can change from the dashboard.
            loc = getattr(getattr(manager, "settings", None), "location", None)
            return tuple(loc) if loc else None

        def point(self) -> tuple[float, float]:
            return self.location() or EXAMPLE_POINT

        def moved(self, where) -> None:
            """New position: weather, observatory and passes for the new place. A station
            that moves says so every 100 m: here only every 10 km."""
            asked, on = self._asked_for, moving.under_way(manager) is not None
            if on and where and asked and distance_km(*where, *asked) < moving.PLAN_KM:
                return
            self._asked_for = where
            with self.lock:
                self.passes_at = 0.0
                self.passes = []
                self.nearby = None
            self._moved.set()
            self._force.set()

        def update_spacewx(self, offline_now: bool = False, force: bool = False) -> None:
            lat, lon = self.point()
            argv = ["hamwx", "--lat", str(lat), "--lon", str(lon), "--cache", str(cache_dir)]
            if observatory:
                argv += ["--observatory", observatory]
            if country := planner_country(getattr(manager, "config", None)):
                argv += ["--country", country, *licence_class(manager.config)]
                if self.location():  # abroad: what both countries allow
                    argv.append("--stands-here")
            if moving.follows(manager):
                argv += ["--coarse", str(moving.COARSE_DEG)]
            if offline or offline_now or (online.off() and not force):
                argv.append("--offline")
            if force:
                argv.append("--force")
            if from_dir:
                argv += ["--from-dir", str(from_dir)]
            self.busy = True
            try:
                res = sdrdsp_json(argv, timeout=150, slot=self._asking, owner=self._stop)
                with self.lock:
                    self.spacewx, self.spacewx_error = res, None
                    self.spacewx_at = time.time()
            except PanelError as exc:
                with self.lock:
                    self.spacewx_error = str(exc)
                    self.spacewx_at = time.time()
            finally:
                self.busy = False

        def update_stats(self) -> None:
            now = time.time()
            store = getattr(manager, "message_store", None)
            stations = getattr(getattr(manager, "config", None), "stations", {}) or {}
            try:
                table = bands_for(getattr(manager, "config", None))
                stats = box_stats(store, stations, now, table=table)
            except Exception as exc:  # a locked or broken database must not stop the panel
                stats = {"error": str(exc)}
            calls: set[str] = set()
            try:
                radio = radio_stats(wspr_log, aprs_log, now, wspr_calls=calls)
            except Exception as exc:
                radio = {"error": str(exc)}
            location = self.location()
            try:
                nearby = hamlocal.nearby(args, manager, now, wspr_calls=calls)
            except Exception:  # Keep other panels available if a local source fails.
                nearby = {"sites": [], "total": 0, "note": "Local repeater data unavailable."}
            with self.lock:
                self.stats, self.radio, self.stats_at = stats, radio, now
                self.nearby = nearby if self.location() == location else None

        def update_passes(self) -> None:
            now = time.time()
            location = self.location()
            if not location:
                with self.lock:
                    self.passes, self.passes_at = [], now
                    self.passes_note = "add `location: {lat, lon}` to the stations file"
                return
            try:
                conf = getattr(manager, "config", None) or config
                passes, note = predict_passes(conf, location, ham, now)
            except Exception as exc:
                passes, note = [], f"pass prediction failed: {exc}"
            with self.lock:
                if self.location() == location:
                    self.passes, self.passes_note, self.passes_at = passes, note, now

        def _loop(self) -> None:
            # The cached copy first (instant, no network), then a real refresh.
            with faults.guard(manager, "hamwx", "the stored copy cannot be shown"):
                self.update_spacewx(offline_now=True)
                self.update_stats()
            # Not the time of day: somebody may set the clock, back as well.
            next_wx = next_passes = -math.inf
            next_stats = time.monotonic() + STATS_EVERY_S
            while not self._stop.is_set():
                now = time.monotonic()
                force = self._force.is_set()
                if self._moved.is_set():
                    # Only the new place's sources are due; the global ones stay cached.
                    self._moved.clear()
                    self._force.clear()
                    force = False
                    next_wx = next_stats = next_passes = -math.inf
                with faults.guard(manager, "hamwx", "space weather and passes grow old"):
                    if now >= next_stats:
                        next_stats = now + STATS_EVERY_S
                        self.update_stats()
                    if force or now >= next_wx:
                        self._force.clear()
                        next_wx = now + SPACEWX_EVERY_S
                        self.update_spacewx(force=force)
                    if now >= next_passes:
                        next_passes = now + PASSES_EVERY_S
                        self.update_passes()
                wait = max(1.0, min(next_wx, next_stats, next_passes) - time.monotonic())
                self._force.wait(wait)

        def attach(self, manager) -> None:
            from .location import listeners

            listeners(manager).append(self.moved)

        def start(self) -> None:
            self._thread = threading.Thread(target=self._loop, name="hamwx", daemon=True)
            self._thread.start()

        def stop(self) -> None:
            self._stop.set()
            self._force.set()
            self._asking.cancel()
            if self._thread:
                self._thread.join(5)

        # -- API ------------------------------------------------------------
        def snapshot(self) -> dict:
            now = time.time()
            with self.lock:
                return {
                    "now": now,
                    "has_location": self.location() is not None,
                    "point": list(self.point()),
                    "spacewx": self.spacewx,
                    "spacewx_error": self.spacewx_error,
                    "spacewx_at": self.spacewx_at or None,
                    "busy": self.busy,
                    "stats": self.stats,
                    "radio": self.radio,
                    "nearby": self.nearby,
                    "beacons": hamlocal.hf_beacons(self.location(), now),
                    "can_lookup_downlinks": allow_lookup,
                    "stats_at": self.stats_at or None,
                    "passes": self.passes,
                    "passes_note": self.passes_note,
                    "passes_at": self.passes_at or None,
                    "offline": offline,
                }

        def routes(self, app):
            from fastapi import HTTPException
            from fastapi.responses import Response

            @app.get("/api/hamwx")
            def hamwx():
                return self.snapshot()

            @app.get("/api/hamwx/repeaters.csv")
            def repeaters_csv():
                with self.lock:
                    sites = (self.nearby or {}).get("sites") or []
                return Response(
                    hamlocal.chirp_csv(sites),
                    media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="repeaters-chirp.csv"'},
                )

            @app.post("/api/hamwx/downlinks/{norad}")
            def downlinks(norad: int):
                if not allow_lookup:
                    raise HTTPException(
                        403, "SatNOGS lookup is disabled in offline and demo modes."
                    )
                with self.lock:
                    # The route selects a pass. Only use its catalogue ID from
                    # the loaded orbital elements when contacting the provider.
                    selected = next((p for p in self.passes if p.get("norad") == norad), None)
                    if selected is None:
                        raise HTTPException(404, "Choose a satellite from the current pass list.")
                # Never hold the dashboard snapshot lock across a remote request.
                try:
                    return self.catalogue.lookup(selected["norad"])
                except LookupError as exc:
                    raise HTTPException(503, str(exc)) from exc

            @app.post("/api/hamwx/refresh")
            def hamwx_refresh():
                now = time.time()
                if now - self.last_force < FORCE_MIN_S:
                    wait = FORCE_MIN_S - (now - self.last_force)
                    raise HTTPException(429, f"refreshed a moment ago; try again in {wait:.0f} s")
                self.last_force = now
                self._force.set()
                return {"queued": True}

    return HamInfo()


def predict_passes(
    config, location, ham: dict, now: float, hours: float = 24
) -> tuple[list, str | None]:
    """Next passes of the ham satellites and every scheduled satellite (needs sgp4)."""
    from datetime import UTC, datetime, timedelta

    from . import satpass, scheduler

    try:
        satpass._sgp4_api()
    except Exception:
        return [], "install sgp4 (pip install 'sdrbox[sat]') for satellite passes"
    names = [str(n) for n in (ham.get("satellites") or ["ISS"])]
    with contextlib.suppress(Exception):
        # A list of amateur satellites has its own panel, "Satellites worth recording".
        plans = scheduler.parse_schedules(config)
        names += [n for s in plans if not s.tune for n in s.satellites]
    names = list(dict.fromkeys(names))
    src = scheduler.element_source(config)
    orbits = src.orbits(names)
    raw = (getattr(config, "sections", None) or {}).get("location") or {}
    loc = satpass.Location(float(location[0]), float(location[1]), float(raw.get("alt", 0) or 0))
    start = datetime.fromtimestamp(now, UTC)
    min_el = float(ham.get("min_elevation", 10))
    out = []
    for name, orbit in orbits.items():
        for p in satpass.passes(orbit, loc, start, start + timedelta(hours=hours), min_el):
            out.append(
                {
                    "satellite": name,
                    "norad": orbit.catnr,
                    "aos": p.aos.isoformat(),
                    "los": p.los.isoformat(),
                    "max_elevation": p.max_elevation,
                    "minutes": round(p.duration.total_seconds() / 60, 1),
                }
            )
    out.sort(key=lambda p: p["aos"])
    missing = [n for n in names if n not in orbits]
    note = f"no orbital elements for {', '.join(missing)}" if missing else None
    return out[:12], note


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--spacewx-dir",
        help=f"space weather cache for the Ham info panel (default {SPACEWX_DIR})",
    )
    parser.add_argument(
        "--spacewx-offline",
        action="store_true",
        help="Ham info panel: never fetch space weather, show the cached copy",
    )
    parser.add_argument(
        "--magnetic-observatory",
        metavar="CODE",
        help="Ham info panel: INTERMAGNET observatory for the local magnetometer (default nearest)",
    )
    parser.add_argument(
        "--spacewx-from-dir",
        help="Ham info panel: saved SWPC responses instead of the network (demos, tests)",
    )
