"""3D reception map: from where, how high and how far this antenna really hears.

Every stored decode that says where its sender is (aircraft, ships, APRS,
radiosondes, sensors with a GPS) is a point in space that one of the radios
received. Seen from the antenna each has a direction (azimuth and elevation)
and a distance. This module keeps them, long after the message store has
dropped the messages, as counts in small cells around the antenna, and turns
them into

    points     where receptions came from, with their path (below)
    dome       the level per direction compared with an antenna that hears
               equally well all round
    sectors    reach per 10 degrees against what the terrain allows, and
               against what an even antenna of this quality would reach
    helper     what limits each weak direction (terrain, or something close
               to the antenna) and where a directional antenna would help
    change     before and after "I moved or changed the antenna"
    plan       what another height or place would see over the terrain
    trend      level and covered area over time, and a warning when they fall
    live       what is received right now, seen the same way

The path of each reception compares the target's elevation with the terrain
skyline in that direction (sdrdsp.propagation.sight, 4/3 earth):

    direct     clear line of sight, first Fresnel zone 60 % open
    edge       grazing the terrain or a little behind it: bending over the
               edge explains the signal (single knife edge, under 20 dB)
    beyond     well below the skyline: reflected off a mountain or building,
               scattered, or carried by a temperature inversion
    unknown    no usable height for the target

    GET  /api/reception?days=30&kind=&device=&setup=&survey=
    GET  /api/reception/site              terrain relief around the antenna
    GET  /api/reception/path?lat=&lon=..  one point: profile, ridges, reflectors
    GET  /api/reception/plan?height=15&lat=&lon=  another height or place
    GET  /api/reception/trend             level and area per day, week, month
    GET  /api/reception/live?trail=900    senders heard in the last minutes
    GET  /api/reception/layer?days=30     points for the traffic map (204: none)
    POST /api/reception/setup             {"label": ..}: the antenna changed now
    POST /api/reception/restart           forget all, read the stored decodes again

Receive only, and read from the message store: nothing here tunes a radio.
"""

from __future__ import annotations

import contextlib
import json
import math
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from . import coverage, reachplan
from .airheight import AirHeights, undulation
from .reach3d import (
    ALT,
    DEG,
    FREQS,
    GROUND_KINDS,
    KINDS,
    KM,
    LABELS,
    LAT,
    LEVEL,
    LEVELS,
    LON,
    LOSS,
    PATHS,
    N,
    Place,
    Sight,
    analyse,
    change,
    classify,
    el_bin,
    elevation,
    ground_key,
    merge,
    received,
    share_of,
    sky_dots,
)

SCAN_IDS = 5000  # message ids read per step
TICK_S = 120.0
SITE_CHECK_S = 60.0
SITE_RETRY_S = 1800.0
MOVED_KM = 0.1  # further than this: another site, a new antenna setup
DAILY_DAYS = 8  # older days are merged into weeks,
WEEKLY_DAYS = 35  # and older weeks into 4-week blocks
MAX_CELLS = 500_000  # about 60 MB, and a few seconds to read on a Raspberry Pi
MAX_SETUPS = 50
MAX_GROUNDS = 50_000
MAX_DAYS = 3650
MAX_LABEL = 80
HEIGHTS_PER_CALL = 400
NO_HOME = "Set the box position first: RF map → Pick a spot…, then Save as position."
MAX_PLAN_KM = 300.0
TREND_S = 1800.0  # an answer over all kept blocks is good for this long
HEALTH_S = 6 * 3600.0
# How old the last position of a sender may be to count as live.
LIVE_S = {"adsb": 60.0, "ais": 900.0, "other": 300.0, "aprs": 3600.0, "ism": 3600.0,
          "acars": 1800.0}  # fmt: skip
MAX_TRAIL_S = 3600.0
MAX_LIVE = 500
LIVE_ROWS = 4000
TRAIL_POINTS = 60
LAYER_ALTS = (1500, 3000, 10_000)  # m above the sea: outlines for the traffic map
DEFAULT_AGL = 5.0  # what coverage.antenna() assumes until the survey is answered


class ReceptionError(ValueError):
    pass


# ---------------------------------------------------------------- storage


def block(day: int, today: int) -> int:
    """The first day of the time block a day's cells are kept in."""
    month, week = day // 28 * 28, day // 7 * 7
    if today - (month + 27) > WEEKLY_DAYS:
        return month
    if today - (week + 6) > DAILY_DAYS:
        return week
    return day


def block_days(day: int, today: int) -> int:
    """How many days the block that starts on `day` covers."""
    if today - (day // 28 * 28 + 27) > WEEKLY_DAYS:
        return 28
    return 7 if today - (day // 7 * 7 + 6) > DAILY_DAYS else 1


class History:
    """Cells per antenna setup and time block, in SQLite next to the messages."""

    COLUMNS = "n, who, level, levels, loss, km, lat, lon, alt, deg, ts"

    def __init__(self, path: str | Path, read_only: bool = False):
        self.path = str(path)
        self._lock = threading.RLock()
        self.version = 0  # changes with every write: what a cached answer was made from
        if read_only:
            uri = Path(self.path).resolve().as_uri() + "?mode=ro"
            self._db = sqlite3.connect(uri, uri=True, check_same_thread=False)
            return
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        with self._lock:
            if self.path != ":memory:":
                self._db.execute("PRAGMA busy_timeout=5000")
                self._db.execute("PRAGMA journal_mode=WAL")
                self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS setups (
                    id INTEGER PRIMARY KEY, started REAL NOT NULL, label TEXT NOT NULL,
                    lat REAL NOT NULL, lon REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cells (
                    setup INTEGER NOT NULL, day INTEGER NOT NULL, kind TEXT NOT NULL,
                    device TEXT NOT NULL, az INTEGER NOT NULL, el INTEGER NOT NULL,
                    rng INTEGER NOT NULL, path TEXT NOT NULL,
                    n INTEGER NOT NULL, who INTEGER NOT NULL, level REAL NOT NULL,
                    levels INTEGER NOT NULL, loss REAL NOT NULL, km REAL NOT NULL,
                    lat REAL NOT NULL, lon REAL NOT NULL, alt REAL NOT NULL,
                    deg REAL NOT NULL, ts REAL NOT NULL,
                    PRIMARY KEY (setup, day, kind, device, az, el, rng, path)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS grounds (
                    lat REAL NOT NULL, lon REAL NOT NULL, m REAL, PRIMARY KEY (lat, lon)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS facts (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                """
            )

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextlib.contextmanager
    def _write(self):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            self.version += 1

    # -- facts: the cursor into the message store and the like
    def fact(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._db.execute("SELECT value FROM facts WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_facts(self, **facts: Any) -> None:
        with self._write() as db:
            self._facts(db, facts)

    @staticmethod
    def _facts(db, facts: dict) -> None:
        db.executemany(
            "INSERT INTO facts VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [(k, json.dumps(v)) for k, v in facts.items()],
        )

    # -- antenna setups
    def setups(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, started, label, lat, lon FROM setups ORDER BY id"
            ).fetchall()
            counts = dict(self._db.execute("SELECT setup, sum(n) FROM cells GROUP BY setup"))
        out = []
        for i, (sid, started, label, lat, lon) in enumerate(rows):
            until = rows[i + 1][1] if i + 1 < len(rows) else None
            out.append(
                {"id": sid, "started": started, "until": until, "label": label,
                 "lat": lat, "lon": lon, "receptions": counts.get(sid) or 0}
            )  # fmt: skip
        return out

    def add_setup(self, started: float, label: str, home: tuple[float, float]) -> int:
        with self._write() as db:
            sid = db.execute(
                "INSERT INTO setups (started, label, lat, lon) VALUES (?, ?, ?, ?)",
                (started, label, home[0], home[1]),
            ).lastrowid
            old = db.execute(
                "SELECT id FROM setups ORDER BY id DESC LIMIT -1 OFFSET ?", (MAX_SETUPS,)
            ).fetchall()
            for (gone,) in old:
                db.execute("DELETE FROM cells WHERE setup = ?", (gone,))
                db.execute("DELETE FROM setups WHERE id = ?", (gone,))
        return sid

    def clear(self) -> None:
        with self._write() as db:
            for table in ("cells", "setups", "grounds", "facts"):
                db.execute(f"DELETE FROM {table}")

    # -- cells
    def add(self, batch: dict[int, dict[tuple, list]], facts: dict | None = None) -> None:
        """Add {setup: {(day, kind, device, az, el, range, path): values}}, and
        move the cursor in the same transaction: a crash never counts a decode
        twice."""
        with self._write() as db:
            db.executemany(
                f"INSERT INTO cells (setup, day, kind, device, az, el, rng, path, {self.COLUMNS})"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT DO UPDATE SET n = n + excluded.n, who = who | excluded.who,"
                " level = level + excluded.level, levels = levels + excluded.levels,"
                " loss = loss + excluded.loss,"
                " lat = CASE WHEN excluded.km > km THEN excluded.lat ELSE lat END,"
                " lon = CASE WHEN excluded.km > km THEN excluded.lon ELSE lon END,"
                " alt = CASE WHEN excluded.km > km THEN excluded.alt ELSE alt END,"
                " deg = CASE WHEN excluded.km > km THEN excluded.deg ELSE deg END,"
                " ts = CASE WHEN excluded.km > km THEN excluded.ts ELSE ts END,"
                " km = max(km, excluded.km)",
                [(sid, *key, *v) for sid, cells in batch.items() for key, v in cells.items()],
            )
            self._facts(db, facts or {})

    def cells(self, setup: int, since_day: int | None = None, kind: str | None = None,
              device: str | None = None) -> dict[tuple, list]:  # fmt: skip
        """{(kind, device, az, el, range, path): values} over the time blocks."""
        where, params = ["setup = ?"], [setup]
        for name, value, op in (("day", since_day, ">="), ("kind", kind, "="),
                                ("device", device, "=")):  # fmt: skip
            if value is not None:
                where.append(f"{name} {op} ?")
                params.append(value)
        out: dict[tuple, list] = {}
        with self._lock:  # row by row: years of blocks never sit in memory at once
            for r in self._db.execute(
                f"SELECT kind, device, az, el, rng, path, {self.COLUMNS} FROM cells"
                f" WHERE {' AND '.join(where)}",
                params,
            ):
                merge(out, r[:6], r[6:])
        return out

    def blocks(self, setup: int, kind: str, device: str) -> Iterable[tuple[int, dict]]:
        """(first day, cells) of every time block of one radio and band."""
        with self._lock:
            days = [d for (d,) in self._db.execute(
                "SELECT DISTINCT day FROM cells WHERE setup = ? AND kind = ? AND device = ?"
                " ORDER BY day", (setup, kind, device),
            )]  # fmt: skip
        for day in days:
            out: dict[tuple, list] = {}
            with self._lock:
                for r in self._db.execute(
                    f"SELECT kind, device, az, el, rng, path, {self.COLUMNS} FROM cells"
                    " WHERE setup = ? AND day = ? AND kind = ? AND device = ?",
                    (setup, day, kind, device),
                ):
                    merge(out, r[:6], r[6:])
            yield day, out

    def compact(self, today: int) -> int:
        """Merge old days into weeks and old weeks into months; returns the
        number of cells left. Over the limit, the oldest blocks go."""
        with self._lock:
            days = self._db.execute("SELECT DISTINCT setup, day FROM cells").fetchall()
        for setup, day in days:
            target = block(day, today)
            if target == day:
                continue
            with self._write() as db:
                rows = db.execute(
                    f"SELECT kind, device, az, el, rng, path, {self.COLUMNS} FROM cells"
                    " WHERE setup = ? AND day IN (?, ?)",
                    (setup, day, target),
                ).fetchall()
                got: dict[tuple, list] = {}
                for r in rows:
                    merge(got, tuple(r[:6]), r[6:])
                db.execute(
                    "DELETE FROM cells WHERE setup = ? AND day IN (?, ?)", (setup, day, target)
                )
                db.executemany(
                    "INSERT INTO cells (setup, day, kind, device, az, el, rng, path,"
                    f" {self.COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [(setup, target, *key, *v) for key, v in got.items()],
                )
        while True:
            with self._lock:
                count = self._db.execute("SELECT count(*) FROM cells").fetchone()[0]
                oldest = self._db.execute("SELECT min(day) FROM cells").fetchone()[0]
            if count <= MAX_CELLS:
                return count
            with self._write() as db:
                db.execute("DELETE FROM cells WHERE day = ?", (oldest,))

    def spots(self, setup: int) -> set[tuple[float, float]]:
        """Where the senders on the ground stand (ground_key), for their heights."""
        marks = ",".join("?" * len(GROUND_KINDS))
        with self._lock:
            rows = self._db.execute(
                f"SELECT DISTINCT kind, lat, lon FROM cells WHERE setup = ? AND kind IN ({marks})",
                (setup, *GROUND_KINDS),
            ).fetchall()
        return {ground_key(*r) for r in rows}

    def reclassify(self, setup: int, place: Place, grounds: dict) -> None:
        """The terrain changed (tiles were downloaded, the antenna height was
        corrected): judge every cell again by its furthest reception."""
        with self._lock:
            days = self._db.execute("SELECT DISTINCT day FROM cells WHERE setup = ?", (setup,))
            days = [day for (day,) in days]
        for day in days:
            self._reclassify_day(setup, day, place, grounds)

    def _reclassify_day(self, setup: int, day: int, place: Place, grounds: dict) -> None:
        with self._write() as db:
            got: dict[tuple, list] = {}
            for r in db.execute(
                f"SELECT kind, device, az, el, rng, path, {self.COLUMNS} FROM cells"
                " WHERE setup = ? AND day = ?",
                (setup, day),
            ):
                kind, device = r[:2]
                v = list(r[6:])
                sight, agl = place.sight(device)
                alt = None if r[5] == "unknown" else v[ALT]
                ground = grounds.get(ground_key(kind, v[LAT], v[LON]))
                alt, known = place.height(kind, alt, ground, sight.terrain)
                az = coverage.bearing_deg(*place.home, v[LAT], v[LON])
                deg = elevation(v[KM], alt - place.ground_m - agl)
                path, lost = "unknown", 0.0
                if known:
                    path, lost = classify(sight, az, v[KM], deg, FREQS[kind])
                v[ALT], v[DEG], v[LOSS] = round(alt, 1), round(deg, 3), lost * v[N]
                merge(got, (kind, device, r[2], el_bin(deg), r[4], path), v)
            db.execute("DELETE FROM cells WHERE setup = ? AND day = ?", (setup, day))
            db.executemany(
                f"INSERT INTO cells (setup, day, kind, device, az, el, rng, path, {self.COLUMNS})"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(setup, day, *key, *v) for key, v in got.items()],
            )

    # -- ground heights already asked for
    def grounds(self, keys: Iterable[tuple[float, float]]) -> dict[tuple[float, float], Any]:
        out = {}
        with self._lock:
            for la, lo in keys:
                row = self._db.execute(
                    "SELECT m FROM grounds WHERE lat = ? AND lon = ?", (la, lo)
                ).fetchone()
                if row:
                    out[(la, lo)] = row[0]
        return out

    def add_grounds(self, found: dict[tuple[float, float], float | None]) -> None:
        with self._write() as db:
            if db.execute("SELECT count(*) FROM grounds").fetchone()[0] > MAX_GROUNDS:
                db.execute("DELETE FROM grounds")
            db.executemany(
                "INSERT OR REPLACE INTO grounds VALUES (?, ?, ?)",
                [(la, lo, m) for (la, lo), m in found.items()],
            )

    def forget_grounds(self) -> None:
        with self._write() as db:
            db.execute("DELETE FROM grounds")


# ---------------------------------------------------------------- the engine


class Reception:
    """Reads the message store in the background, a few thousand rows at a
    time, and answers the dashboard from the summary it keeps."""

    def __init__(self, manager: Any, path: str | Path | None = None, panel=None, clock=time.time):
        from .invent import sdrdsp_json

        self.manager = manager
        self.path = path
        self.panel = panel or sdrdsp_json
        self.clock = clock
        self.note: str | None = None  # why nothing is collected
        self.terrain_note: str | None = None  # why there is no terrain
        self._open = threading.Lock()
        self._history: History | None = None
        self._work = threading.RLock()  # one of: reading, new site, new setup
        self._site: dict | None = None
        self._place: Place | None = None
        self._places = 0  # changes with the terrain and the heights
        self._heights: dict[str, float] | None = None
        self._checked = self._asked = -math.inf
        self._caught_up = False
        self._compacted = 0
        self._answers: OrderedDict[tuple, dict] = OrderedDict()
        self.air = AirHeights()
        self._usual: dict[tuple[str, str], float] = {}  # level at 1 km, for live senders
        self._planning = threading.Lock()  # one comparison at a time: it costs seconds
        self._plans: OrderedDict[tuple, dict] = OrderedDict()
        self._trend: tuple[float, tuple, dict] | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    # -- facts ----------------------------------------------------------------
    @property
    def demo(self) -> bool:
        return bool(getattr(getattr(self.manager, "settings", None), "demo", False))

    def home(self) -> tuple[float, float] | None:
        here = getattr(getattr(self.manager, "settings", None), "location", None)
        if here:
            return float(here[0]), float(here[1])
        return (46.5, 7.0) if self.demo else None

    def store(self):
        return getattr(self.manager, "message_store", None)

    def history(self) -> History:
        with self._open:
            if self._history is None:
                where = self.path
                if self.demo:
                    where = ":memory:"
                elif where is None:
                    beside = str(getattr(self.store(), "path", ":memory:"))
                    where = (
                        ":memory:"
                        if beside == ":memory:"
                        else Path(beside).with_name("reception.db")
                    )
                self._history = History(where)
            return self._history

    def read_only(self, home: tuple[float, float]) -> None:
        """Answer from a summary another process keeps, with its terrain."""
        self._history = History(self.path, read_only=True)
        kept = self._history.fact("site")
        self._put_place(home, self.heights(), kept["site"] if kept else None)

    def close(self) -> None:
        with self._open:
            if self._history is not None:
                self._history.close()
                self._history = None

    def antenna(self, device: str) -> dict:
        """The antenna on a radio as answered in the antenna survey; an all-round
        one at 5 m until then (`answered` says which)."""
        survey = getattr(self.manager, "antenna_survey", None)
        setup = survey.folder.last_setup() if survey else None
        for r in (setup or {}).get("receivers") or []:
            if isinstance(r, dict) and r.get("device") == device:
                with contextlib.suppress(ValueError):
                    return coverage.antenna(r.get("antenna")) | {"answered": True}
        if self.demo:
            return coverage.antenna({"type": "collinear", "height_m": 9}) | {"answered": True}
        return coverage.antenna({}) | {"answered": False}

    def height_of(self, device: str) -> float:
        return float(self.antenna(device)["height_m"])

    def heights(self) -> dict[str, float]:
        """Antenna height (m above the ground) per radio."""
        return {d: self.height_of(d) for d in self.radios()}

    def radios(self) -> list[str]:
        return list(getattr(self.manager, "resolved", None) or {})

    def device_of(self, station: str) -> str | None:
        """The radio a station's decodes came from; None for one that is not
        at this antenna site (a radio on an edge node)."""
        find = getattr(self.manager, "station", None)
        st = find(station) if find else None
        device = st.device if st is not None and st.device else station.rpartition("@")[2]
        r = (getattr(self.manager, "resolved", None) or {}).get(device)
        if r is not None and r.device is not None and r.device.remote:
            return None
        return device

    # -- the site: terrain and where the antenna stands -------------------------
    def _terrain_args(self, what: str, home: tuple[float, float], *more: str) -> list[str]:
        demo = []
        if self.demo:
            here = self.home() or home
            demo = ["--demo", f"--demo-at={here[0]:.9f},{here[1]:.9f}"]
        return [what, "--lat", f"{home[0]:.9f}", "--lon", f"{home[1]:.9f}", *more, *demo]

    @staticmethod
    def _stamp(folder: str | None) -> list:
        """Changes when terrain tiles are added or removed."""
        out = []
        for p in ([Path(folder), Path(folder) / "dashboard-glo30"]) if folder else ():
            with contextlib.suppress(OSError):
                out.append(p.stat().st_mtime_ns)
        return out

    def _ground_setting(self) -> float:
        loc = (getattr(getattr(self.manager, "config", None), "sections", None) or {}).get(
            "location"
        )
        return (coverage._num(loc.get("alt")) if isinstance(loc, dict) else None) or 0.0

    def _put_place(
        self, home: tuple[float, float], heights: dict[str, float], site: dict | None
    ) -> None:
        lines = (site or {}).get("sight") or {}
        self._site = site
        self._places += 1
        self._heights = heights
        self._place = Place(
            home,
            float(site["ground_m"]) if site else self._ground_setting(),
            {h: Sight(lines.get(f"{h:g}"), h) for h in _levels(heights)},
            lambda device: heights.get(device, DEFAULT_AGL),
        )

    def refresh_site(self, home: tuple[float, float], force: bool = False) -> None:
        """Read the terrain again when the box moved, an antenna height was
        answered, or tiles were downloaded; then judge the cells again."""
        now = time.monotonic()
        heights = self.heights()
        if (
            not force
            and self._place is not None
            and self._place.home == home
            and self._heights == heights
            and now - self._checked < SITE_CHECK_S
        ):
            return
        self._checked = now
        hist = self.history()
        kept = hist.fact("site")
        key = [round(home[0], 6), round(home[1], 6), heights]
        if kept and "cover" not in kept["site"]:
            kept = None  # kept by an earlier version
        if kept and kept["key"] == key and kept["stamp"] == self._stamp(kept["site"]["dem_dir"]):
            if self._site is None or self._heights != heights or self._place.home != home:
                self._put_place(home, heights, kept["site"])
            self.terrain_note = _tiles_note(kept["site"])
            return
        same = self._place is not None and self._place.home == home
        if same and self._site is None and not force and now - self._asked < SITE_RETRY_S:
            if self._heights != heights:
                self._put_place(home, heights, None)
            return
        self._asked = now
        from .invent import PanelError

        try:
            site = self.panel(
                self._terrain_args(
                    "reception-site", home, "--agl", ",".join(f"{h:g}" for h in _levels(heights))
                ),
                300.0,
            )
            if coverage._num(site.get("ground_m")) is None or not site.get("sight"):
                raise PanelError("no terrain in the answer")
        except PanelError as exc:
            self.terrain_note = str(exc)
            self._put_place(home, heights, None)
            return
        self.terrain_note = _tiles_note(site)
        self._put_place(home, heights, site)
        setups = hist.setups()
        if setups and coverage.distance_km(*home, setups[-1]["lat"], setups[-1]["lon"]) <= MOVED_KM:
            hist.forget_grounds()
            for s in setups:
                if coverage.distance_km(*home, s["lat"], s["lon"]) <= MOVED_KM and s["receptions"]:
                    hist.reclassify(s["id"], self._place, self.grounds_of(hist.spots(s["id"])))
        # Last: after a crash in between, all of it is judged again.
        hist.set_facts(site={"key": key, "stamp": self._stamp(site.get("dem_dir")), "site": site})

    def grounds_of(self, keys: set[tuple[float, float]]) -> dict[tuple[float, float], Any]:
        """Ground heights by ground_key, from the terrain tiles (kept)."""
        if self._site is None or not keys:
            return {}
        hist = self.history()
        out = hist.grounds(keys)
        todo = sorted(keys - set(out))
        from .invent import PanelError

        for i in range(0, len(todo), HEIGHTS_PER_CALL):
            part = todo[i : i + HEIGHTS_PER_CALL]
            points = ";".join(f"{la},{lo}" for la, lo in part)
            try:
                got = self.panel(
                    self._terrain_args("reception-heights", self._place.home, f"--points={points}"),
                    120.0,
                )["heights"]
                found = dict(zip(part, got, strict=True))
            except (PanelError, KeyError, ValueError):
                break  # not kept: asked again the next time these are needed
            hist.add_grounds(found)
            out.update(found)
        return out

    # -- setups ----------------------------------------------------------------
    def ensure_setup(self, home: tuple[float, float]) -> dict:
        """The antenna setup receptions count for now. The first one takes
        everything the message store still holds."""
        hist = self.history()
        setups = hist.setups()
        if setups and coverage.distance_km(*home, setups[-1]["lat"], setups[-1]["lon"]) <= MOVED_KM:
            return setups[-1]
        started, label = (self.clock(), "New place") if setups else (0.0, "First setup")
        hist.add_setup(started, label, home)
        return hist.setups()[-1]

    def new_setup(self, label: Any) -> dict:
        home = self.home()
        if home is None:
            raise ReceptionError(NO_HOME)
        text = " ".join(str(label or "").split())[:MAX_LABEL]
        with self._work:
            if self.demo:
                self._fill_demo(home)
            else:
                self.ensure_setup(home)
            # Decodes not read yet find their setup by their own time.
            hist = self.history()
            text = text or f"Setup {len(hist.setups()) + 1}"
            hist.add_setup(self.clock(), text, home)
            return hist.setups()[-1]

    def restart(self) -> dict:
        """Forget the summary and read what the message store still holds."""
        with self._work:
            self.history().clear()
            self._caught_up = False
            self._place = self._site = None
        self._wake.set()
        return {"ok": True}

    # -- reading the message store ----------------------------------------------
    def step(self, home: tuple[float, float], span: int = SCAN_IDS) -> bool:
        """Read one slice of the store; False once it has caught up."""
        store = self.store()
        if store is None:
            return False
        with self._work:
            self.refresh_site(home)
            return self._step(store, home, span)

    def _step(self, store: Any, home: tuple[float, float], span: int) -> bool:
        hist = self.history()
        self.ensure_setup(home)
        setups = hist.setups()
        cursor, last_ts = hist.fact("cursor", 0), hist.fact("last_ts", 0.0)
        rows, upto, newest = store.scan(cursor, span, KINDS)
        if newest < cursor:
            # Another message database: its ids start again. What was read
            # before is known by its time.
            hist.set_facts(cursor=0, skip_until=last_ts)
            return newest > 0
        skip = hist.fact("skip_until", 0.0)
        got = []
        for _, ts, station, kind, ident, text in rows:
            last_ts = max(last_ts, ts)
            if ts <= skip:
                continue
            try:
                data = json.loads(text)
            except ValueError:
                continue
            r = received(kind, data) if isinstance(data, dict) else None
            device = self.device_of(station) if r else None
            if device is not None:
                got.append((ts, station, device, kind, ident or station, r))
        keys = {ground_key(g[3], g[5]["lat"], g[5]["lon"]) for g in got if g[3] in GROUND_KINDS}
        grounds = self.grounds_of(keys)
        batch: dict[int, dict[tuple, list]] = {}
        for ts, station, device, kind, ident, r in got:
            here = next((s for s in reversed(setups) if s["started"] <= ts), None)
            if here is None or (here["id"] != setups[-1]["id"] and coverage.distance_km(
                *home, here["lat"], here["lon"]
            ) > MOVED_KM):  # fmt: skip
                continue  # from an earlier place, whose terrain is gone
            if r["freq"] is None and kind not in ("adsb", "ais"):
                r["freq"] = self._tuned(station)
            if kind == "adsb":
                self._true_height(r, ts, learn=True)
            ground = grounds.get(ground_key(kind, r["lat"], r["lon"]))
            cell = self._place.cell(r, kind, device, ident, ts, ground)
            if cell:
                merge(batch.setdefault(here["id"], {}), (int(ts // 86400), *cell[0]), cell[1])
        if batch or upto > cursor:
            hist.add(batch, {"cursor": upto, "last_ts": last_ts})
        return upto < newest

    def _true_height(self, r: dict, ts: float, learn: bool = False) -> None:
        """An aircraft's height above the sea, like the terrain (airheight.py)."""
        baro, geom = r.get("baro_m"), r.get("geom_m")
        if learn and baro is not None and geom is not None:
            self.air.learn(ts, baro, geom)
        alt = self.air.above_sea(ts, r["lat"], r["lon"], baro, geom)
        if alt is not None:
            r["alt_m"] = alt

    def _tuned(self, station: str) -> float | None:
        find = getattr(self.manager, "station", None)
        st = find(station) if find else None
        freq = coverage._num(getattr(st, "freq", None))
        return freq if freq and 1e6 <= freq <= 1e11 else None

    def catch_up(self, home: tuple[float, float], pause: float = 0.0) -> None:
        while not self._stop.is_set():
            began = time.monotonic()
            more = self.step(home)
            if not more:
                self._caught_up = True
                break
            if pause:  # leave the store and the CPU to the decoders
                self._stop.wait(max(pause, 2 * (time.monotonic() - began)))
        today = int(self.clock() // 86400)
        if self._compacted != today:
            self.history().compact(today)
            self._compacted = today

    def tick(self) -> None:
        home = self.home()
        if home is None:
            self.note = "The box position is not set: RF map → Pick a spot, or `location:`."
            return
        if self.demo:
            self.note = None
            return
        if self.store() is None:
            self.note = "Decodes are not stored (sdrbox serve --no-store), so there is no history."
            return
        self.catch_up(home, pause=0.02)
        self.note = None

    def _loop(self) -> None:
        self._stop.wait(5.0)  # let the stations start first
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as exc:  # a full disk must not end the feature
                self.note = f"Not collecting: {exc}"
            self._wake.wait(TICK_S)
            self._wake.clear()

    def start(self) -> None:
        if self._thread is None and not self.demo:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="reception", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(10)
            self._thread = None
        self.close()

    # -- answers -----------------------------------------------------------------
    def _fill_demo(self, home: tuple[float, float]) -> None:
        with self._work:
            hist = self.history()
            setups = hist.setups()
            if setups and (setups[0]["lat"], setups[0]["lon"]) == home:
                return
            self.refresh_site(home, force=True)
            names = [*self.radios(), "demo-1090", "demo-vhf"]
            from .receptiondemo import Demo

            demo = Demo(home, self._place, (names[0], names[1]), self.clock(), self._demo_heights)
            site = hist.fact("site")
            demo.fill(hist)
            if site:
                hist.set_facts(site=site)

    def _demo_heights(self, points: list[tuple[float, float]]) -> dict:
        return self.grounds_of({ground_key("aprs", *p) for p in points})

    def _ready(self) -> tuple[tuple[float, float], History]:
        home = self.home()
        if home is None:
            raise ReceptionError(NO_HOME)
        if self.demo:
            self._fill_demo(home)
        elif self._place is None or self._place.home != home:
            with self._work:
                self.refresh_site(home)
        return home, self.history()

    def site(self) -> dict:
        """The land to draw under the receptions."""
        home, _ = self._ready()
        if self._site is None and time.monotonic() - self._asked > SITE_CHECK_S:
            with self._work:  # tiles may just have been downloaded on this page
                self.refresh_site(home, force=True)
        site = self._site
        return {
            "home": {"lat": home[0], "lon": home[1]},
            "ground_m": round(self._place.ground_m, 1),
            "terrain": site is not None,
            "note": self.terrain_note,
            "relief": site["relief"] if site else None,
            # Per antenna height: how high above the ground something has to be
            # to be in direct sight, on the relief's grid.
            "cover": site.get("cover") if site else None,
            "demo": self.demo,
        }

    def path_to(self, lat: float, lon: float, alt: float | None, freq: float, device: str) -> dict:
        """One received point: how its signal can have come here."""
        home, _ = self._ready()
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or not 1e6 <= freq <= 1e11:
            raise ReceptionError("not a place and frequency")
        if self._site is None:
            raise ReceptionError(self.terrain_note or "No terrain tiles for this place.")
        args = ["--agl", f"{self._place.height_of(device):g}", "--to-lat", f"{lat:.6f}",
                "--to-lon", f"{lon:.6f}", "--freq", f"{freq:.0f}"]  # fmt: skip
        if alt is not None:
            args += ["--to-alt", f"{alt:.1f}"]
        return self.panel(self._terrain_args("reception-path", home, *args), 120.0)

    def _survey_cells(self, sid: str) -> tuple[dict[tuple, list], Place, dict]:
        """The receptions of one finished antenna survey."""
        from .survey import SurveyError

        survey = getattr(self.manager, "antenna_survey", None)
        if survey is None:
            raise ReceptionError("There are no antenna surveys here.")
        try:
            run = survey.folder.load(sid)
        except SurveyError as exc:
            raise ReceptionError(str(exc)) from None
        if run.get("state") != "done":
            raise ReceptionError("That survey has not finished.")
        origin = survey._origin(run)
        home = (float(origin[0]), float(origin[1]))
        until = run.get("listened_until") or run.get("finished") or run["ends"]
        obs = survey.observations(run, until, live=True)
        mapping = survey._station_map(run, obs)
        heights = {
            r["device"]: float(r["antenna"]["height_m"])
            for r in run["setup"]["receivers"]
            if r.get("antenna")
        }
        here = self._place
        flat = run.get("demo") or coverage.distance_km(*home, *here.home) > MOVED_KM
        place = Place(
            home,
            here.ground_m if not flat else float(run.get("ground_m") or 0.0),
            {} if flat else here.sights,
            lambda d: heights.get(d, DEFAULT_AGL),
        )
        keys = {ground_key(o["kind"], o["lat"], o["lon"]) for o in obs if o["kind"] in GROUND_KINDS}
        grounds = {} if flat else self.grounds_of(keys)
        cells: dict[tuple, list] = {}
        for o in obs:
            device = mapping.get(o.get("station"))
            if device is None or not o["direct"] or (o["kind"] == "adsb" and o["alt_m"] is None):
                continue
            r = {"lat": o["lat"], "lon": o["lon"], "alt_m": o["alt_m"], "level": o.get("rssi"),
                 "freq": None}  # fmt: skip
            ground = grounds.get(ground_key(o["kind"], o["lat"], o["lon"]))
            got = place.cell(r, o["kind"], device, o["ident"], o["ts"], ground)
            if got:
                merge(cells, *got)
        if not cells:
            raise ReceptionError(
                "The message store no longer holds the decodes of that survey, or none had a "
                "usable position."
            )
        return cells, place, run

    def answer(self, days: int = 30, kind: str | None = None, device: str | None = None,
               setup: int | None = None, survey: str | None = None) -> dict:  # fmt: skip
        """Everything the 3D panel draws. days=0: all that is kept."""
        home, hist = self._ready()
        now = self.clock()
        today = int(now // 86400)
        key = (
            hist.version,
            days,
            kind,
            device,
            setup,
            survey,
            today,
            self._places,
            json.dumps([self.antenna(d) for d in self.radios()]),
        )
        with self._open:
            if key in self._answers:
                self._answers.move_to_end(key)
                return self._answers[key] | {"collecting": self.collecting()}
        setups = hist.setups()
        listed = [{k: s[k] for k in ("id", "started", "until", "label", "receptions")}
                  for s in setups]  # fmt: skip
        before = None
        if survey:
            cells, place, run = self._survey_cells(survey)
            if kind or device:
                cells = {k: v for k, v in cells.items()
                         if (not kind or k[0] == kind) and (not device or k[1] == device)}  # fmt: skip
            out = analyse(cells, place, self._survey_antenna(run))
            out["survey"] = {"id": run["id"], "name": run["name"], "started": run["started"]}
        else:
            index = len(setups) - 1
            if setup is not None:
                index = next((i for i, s in enumerate(setups) if s["id"] == setup), -1)
                if index < 0:
                    raise ReceptionError("no such antenna setup")
            place = self._place
            cells: dict[tuple, list] = {}
            if index >= 0:
                here = setups[index]
                if coverage.distance_km(*home, here["lat"], here["lon"]) > MOVED_KM:
                    place = Place((here["lat"], here["lon"]), 0.0, {}, self.height_of)
                # An ended setup counts back from its end.
                last = int((here["until"] or now) // 86400)
                since = block(last - days + 1, today) if days else None
                cells = hist.cells(here["id"], since, kind, device)
                if index > 0:
                    old = setups[index - 1]
                    if coverage.distance_km(here["lat"], here["lon"], old["lat"], old["lon"]) <= MOVED_KM:  # fmt: skip
                        before = old
            out = analyse(cells, place, self.antenna)
            out["setup"] = setups[index]["id"] if index >= 0 else None
            if index == len(setups) - 1 and not kind and not device:
                self._usual = {(s["kind"], s["device"]): s["usual_db"] for s in out["sources"]
                               if s["usual_db"] is not None}  # fmt: skip
            if before is not None and out["judged"]:
                j = out["judged"]
                since = block(int(before["until"] // 86400) - days + 1, today) if days else None
                then = analyse(hist.cells(before["id"], since, j["kind"], j["device"]), place,
                               self.antenna)  # fmt: skip
                out["change"] = change(out, then, before["label"])
        out.setdefault("change", None)
        sight, agl = place.sight(out["judged"]["device"] if out["judged"] else "")
        out.update(
            days=days,
            now=now,
            setups=listed,
            demo=self.demo,
            terrain=sight.terrain,
            antenna_m=agl,
            skyline=sight.skyline(),
            terrain_note=self.terrain_note,
            sky=None if survey else self._sky(now - days * 86400 if days else 0.0, setups),
            collecting=self.collecting(),
        )
        with self._open:
            self._answers[key] = out
            while len(self._answers) > 6:
                self._answers.popitem(last=False)
        return out

    @staticmethod
    def _survey_antenna(run: dict) -> Callable[[str], dict]:
        known = {r["device"]: r["antenna"] for r in run["setup"]["receivers"] if r.get("antenna")}
        return lambda d: known.get(d, coverage.antenna({})) | {"answered": d in known}

    def collecting(self) -> dict:
        return {
            "on": self.note is None,
            "note": self.note,
            "caught_up": self._caught_up or self.demo,
            "air": self._air_state(),
        }

    def _air_state(self) -> dict | None:
        """How far pressure altitudes are off at cruise height right now."""
        home = self.home()
        off = None if self.demo or home is None else self.air.offset(self.air.newest, 10_000.0)
        if off is None:
            return None
        return {"at_10km_m": round(off - undulation(*home)), "samples": self.air.samples}

    # -- another height or place ----------------------------------------------------
    def plan(self, height: float, lat: float | None = None, lon: float | None = None) -> dict:
        """What the antenna would see over the terrain from another height above
        the ground, here or somewhere else, against where it stands now."""
        home, _ = self._ready()
        if self._site is None:
            raise ReceptionError(self.terrain_note or "No terrain tiles for this place.")
        if not 0.5 <= height <= reachplan.MAX_HEIGHT_M:
            raise ReceptionError(f"The height must be 0.5 to {reachplan.MAX_HEIGHT_M:.0f} m.")
        at = home if lat is None or lon is None else (lat, lon)
        away = coverage.distance_km(*home, *at)
        if away > MAX_PLAN_KM:
            raise ReceptionError(f"That place is more than {MAX_PLAN_KM:.0f} km away.")
        if away < 0.03:  # the same terrain cell
            at, away = home, 0.0
        got = self.answer(30)
        judged = got["judged"]
        height_now = self._place.height_of(judged["device"] if judged else "")
        key = (home, at, round(height, 1), height_now, self._places,
               json.dumps(judged))  # fmt: skip
        with self._open:
            if key in self._plans:
                return self._plans[key]
        if not self._planning.acquire(blocking=False):
            raise ReceptionError("Another comparison is still running. Try again in a moment.")
        try:
            heights = reachplan.ladder(height, height_now)
            site = self.panel(
                self._terrain_args(
                    "reception-site", at, "--agl", ",".join(f"{h:g}" for h in heights)
                ),
                300.0,
            )
        finally:
            self._planning.release()
        aircraft = judged and judged["kind"] == "adsb"
        high = float((judged["ceiling_m"] if aircraft else None) or reachplan.AIRLINER_M)
        low = self._place.ground_m + reachplan.LOW_M
        share = min(1.0, (share_of(got["sectors"]) if aircraft else None) or 1.0)

        def view(site: dict, h: float) -> dict:
            name = f"{h:g}"
            return reachplan.view(site["sight"][name], (site.get("cover") or {}).get(name),
                                  float(site["ground_m"]), h, high, low, share)  # fmt: skip

        then = view(site, round(height, 1))
        here = site if not away else self._site
        name = round(height_now, 1)
        if f"{name:g}" not in here["sight"]:
            raise ReceptionError("The terrain around the antenna is still being read.")
        now = view(here, name)
        blocked = (got["helper"] or {}).get("blocked") or []
        shadow = next((r for r in blocked if (r.get("up_to_deg") or 90) < 60), None)
        out = {
            "lat": at[0],
            "lon": at[1],
            "away_km": round(away, 2),
            "azimuth": round(coverage.bearing_deg(*home, *at)) if away else None,
            "high_m": round(high),
            "low_m": round(low),
            "share_pct": round(100 * share),
            "now": now,
            "then": then,
            "ladder": [
                {k: v[k] for k in ("height_m", "high_km2", "low_km2", "ground_pct")}
                for v in (view(site, h) for h in heights)
            ],
            "cells": site["relief"]["cells"],
            "radius_km": site["relief"]["radius_km"],
            "cover": (site.get("cover") or {}).get(f"{round(height, 1):g}"),
            "terrain_note": _tiles_note(site),
            **reachplan.compare(now, then, away, shadow),
        }
        with self._open:
            self._plans[key] = out
            while len(self._plans) > 12:
                self._plans.popitem(last=False)
        return out

    # -- over time ------------------------------------------------------------------
    def trend(self, max_age: float = TREND_S) -> dict:
        """Level and area per time block, for the radio and band that show the
        antenna best, over all its setups at this place."""
        home, hist = self._ready()
        setups = [
            s for s in hist.setups()
            if coverage.distance_km(*home, s["lat"], s["lon"]) <= MOVED_KM
        ]  # fmt: skip
        ids, kept = tuple(s["id"] for s in setups), self._trend
        if kept and kept[1] == ids and time.monotonic() - kept[0] < max_age:
            return kept[2]
        judged = self.answer(30)["judged"]
        out: dict[str, Any] = {"judged": judged, "blocks": [], "setups": [], "warning": None}
        if judged is None or not setups:
            return out
        today = int(self.clock() // 86400)
        rows = reachplan.trend(
            (s["id"], day * 86400.0, block_days(day, today), cells)
            for s in setups
            for day, cells in hist.blocks(s["id"], judged["kind"], judged["device"])
        )
        for r in rows:
            r["open"] = r["start"] // 86400 + r["days"] > today  # still filling
        out["blocks"] = rows
        used = {r["setup"] for r in rows}
        out["setups"] = [
            {"id": s["id"], "label": s["label"], "started": s["started"]}
            for s in setups if s["id"] in used
        ]  # fmt: skip
        out["warning"] = reachplan.warning(rows, setups[-1]["id"])
        self._trend = (time.monotonic(), ids, out)
        return out

    def health(self) -> list:
        """For the periodic health check, and so for alerts: the antenna."""
        from .health import Result

        if self.demo or not self._caught_up or self.home() is None:
            return []
        got = self.trend(HEALTH_S)
        if not got["blocks"]:
            return []
        name, bad = got["judged"]["device"], got["warning"]
        if bad:
            return [Result(name, "antenna", "WARN", bad["text"])]
        return [Result(name, "antenna", "PASS", "level and reach as before")]

    # -- right now ------------------------------------------------------------------
    def live(self, trail: float = 0.0) -> dict:
        """Every sender heard in the last minutes, placed like the history:
        direction, height, and the path its signal took."""
        home, hist = self._ready()
        now = self.clock()
        trail = max(0.0, min(trail, MAX_TRAIL_S))
        if not self._usual:
            self.answer(30)
        rows = self._live_rows(now, trail)
        keys = {ground_key(k, r["lat"], r["lon"]) for _, _, k, _, _, r in rows if k in GROUND_KINDS}
        grounds = hist.grounds(keys)
        senders: dict[tuple, dict] = {}
        for ts, device, kind, ident, label, r in sorted(rows, key=lambda x: x[0]):
            ground = grounds.get(ground_key(kind, r["lat"], r["lon"]))
            cell = self._place.cell(r, kind, device, ident, ts, ground)
            if cell is None:
                continue
            path, v = cell[0][5], cell[1]
            az = coverage.bearing_deg(*home, r["lat"], r["lon"])
            s = senders.setdefault((kind, device, ident), {"trail": []})
            s["trail"].append([round(az, 1), v[KM], round(v[ALT]), path])
            usual = self._usual.get((kind, device))
            against = None if usual is None or not v[LEVELS] else round(v[LEVEL] - usual, 1)
            s.update(
                id=f"{kind}:{device}:{ident}", ident=ident, kind=kind, device=device,
                label=label or s.get("label"), lat=round(r["lat"], 5), lon=round(r["lon"], 5),
                alt_m=round(v[ALT]), km=v[KM], azimuth=round(az, 1), elevation=round(v[DEG], 2),
                path=path, against_db=against, ts=round(ts, 1),
            )  # fmt: skip
        out = [s for s in senders.values() if now - s["ts"] <= LIVE_S[s["kind"]]]
        out.sort(key=lambda s: -s["ts"])
        for s in out:
            step = max(1, math.ceil(len(s["trail"]) / TRAIL_POINTS))
            s["trail"] = s["trail"][::-1][::step][::-1] if trail else []
        counts = {p: sum(s["path"] == p for s in out) for p in PATHS}
        return {"time": now, "senders": out[:MAX_LIVE], "heard": len(out), "paths": counts,
                "demo": self.demo}  # fmt: skip

    def _live_rows(self, now: float, trail: float) -> list[tuple]:
        """(time, radio, kind, ident, label, reception), any order."""
        if self.demo:
            from .receptiondemo import live_rows

            names = [*self.radios(), "demo-1090"]
            return live_rows(self.home(), self._place, names[0], now, trail)
        from .trafficmap import adsb_paths, live_aircraft

        items = live_aircraft(adsb_paths(self.manager), now)
        store = self.store()
        if store is not None:
            for kinds, back in (("adsb", trail), ("ais,aprs,other,ism,acars", 3600.0)):
                if back:
                    items += store.search(kind=kinds, since=now - back, limit=LIVE_ROWS)["items"]
        out = []
        for it in items:
            kind, data = it["kind"], it.get("data")
            r = received(kind, data) if kind in LABELS and isinstance(data, dict) else None
            device = self.device_of(it["station"]) if r else None
            if device is None:
                continue
            if r["freq"] is None and kind not in ("adsb", "ais"):
                r["freq"] = self._tuned(it["station"])
            if kind == "adsb":
                self._true_height(r, it["time"])
            ident = it.get("ident") or it["station"]
            out.append((it["time"], device, kind, ident, it.get("label"), r))
        return out

    def _sky(self, since: float, setups: list[dict]) -> dict | None:
        """The GPS panel's snapshots since the antenna was last changed."""
        since = max(since, setups[-1]["started"] if setups else 0.0)
        if self.demo:
            ant = coverage.antenna({"type": "collinear", "height_m": 9})
            return sky_dots(coverage.demo_sky(ant, self.clock() - 7200, 7200))
        path = getattr(getattr(self.manager, "gps", None), "results", None)
        if path is None:
            return None
        from .gps import _result_tail

        entries = []
        for line in _result_tail(Path(path)):
            with contextlib.suppress(ValueError):
                e = json.loads(line)
                if (
                    isinstance(e, dict)
                    and not e.get("simulated")
                    and (coverage._num(e.get("time")) or 0) >= since
                ):
                    entries.append(e)
        return sky_dots(entries)

    def layer(self, days: int = 30) -> dict | None:
        """Received points and the reach ring for the traffic map."""
        if self.home() is None:
            return None
        got = self.answer(days)
        if not got["points"]["rows"]:
            return None
        home = (got["home"]["lat"], got["home"]["lon"])
        sight, agl = self._place.sight(got["judged"]["device"])
        base = self._place.ground_m + agl
        return {
            "home": got["home"],
            "terrain": sight.terrain,
            # How far the terrain lets aircraft at some heights be seen.
            "limits": [
                {
                    "alt_m": alt,
                    "polygon": coverage.polygon(
                        home, [sight.reach(a + 1, alt - base) for a in range(0, 360, 2)], 2
                    ),
                }
                for alt in LAYER_ALTS
                if alt > base + 300
            ],
            "days": days,
            "judged": got["judged"],
            "points": got["points"],
            "polygon": coverage.polygon(
                home, [s["reach_km"] for s in got["sectors"]], coverage.STEP_DEG
            ),
            "demo": got["demo"],
        }


def _levels(heights: dict[str, float]) -> list[float]:
    """The antenna heights to make sight lines for (sdrdsp takes 8 at a time)."""
    return sorted(set(heights.values()) or {DEFAULT_AGL})[:8]


def _tiles_note(site: dict) -> str | None:
    if site.get("missing_tiles"):
        return (
            f"{site['missing_tiles']} terrain tiles within 50 km are missing: hills there are "
            "taken as sea. Download them in RF map → Terrain tiles."
        )
    if site.get("has_voids"):
        return "Some elevation samples within 50 km are missing."
    return None


# ---------------------------------------------------------------- dashboard


def make_extension(args, config, manager):
    from .extensions import Extension

    class ReceptionPanel(Extension):
        name = "reception"
        script = "reception.js"
        page = "spectrum"

        def __init__(self):
            self.engine = Reception(manager)

        def attach(self, manager) -> None:
            manager.reception = self.engine
            checks = getattr(manager, "health_checks", None)
            if checks is not None:
                checks.append(self.engine.health)

        def start(self) -> None:
            self.engine.start()

        def stop(self) -> None:
            self.engine.stop()

        def routes(self, app):
            import asyncio

            from fastapi import HTTPException, Query, Request, Response

            from .invent import PanelError

            eng = self.engine

            async def ask(work, *a, **k):
                try:
                    return await asyncio.to_thread(work, *a, **k)
                except ReceptionError as exc:
                    raise HTTPException(409, str(exc)) from None
                except PanelError as exc:
                    raise HTTPException(503, str(exc)) from None

            def known_kind(kind: str | None) -> str | None:
                if kind and kind not in KINDS:
                    raise HTTPException(400, f"kind must be one of {', '.join(KINDS)}")
                return kind or None

            @app.get("/api/reception")
            async def reception(
                days: int = Query(30, ge=0, le=MAX_DAYS),
                kind: str | None = None,
                device: str | None = Query(None, max_length=80),
                setup: int | None = None,
                survey: str | None = Query(None, max_length=80),
            ):
                known_kind(kind)
                if eng.home() is None:  # a box that is new, not an error
                    return {"home": None, "note": NO_HOME}
                return await ask(
                    eng.answer, days, known_kind(kind), device or None, setup, survey or None
                )

            @app.get("/api/reception/site")
            async def site():
                return await ask(eng.site)

            @app.get("/api/reception/path")
            async def path(
                lat: float,
                lon: float,
                kind: str = "adsb",
                alt: float | None = Query(None, ge=-500, le=60_000),
                device: str = Query("", max_length=80),
            ):
                freq = FREQS[known_kind(kind) or "adsb"]
                return await ask(eng.path_to, lat, lon, alt, freq, device)

            @app.get("/api/reception/plan")
            async def plan(
                height: float = Query(ge=0.5, le=reachplan.MAX_HEIGHT_M),
                lat: float | None = Query(None, ge=-89, le=89),
                lon: float | None = Query(None, ge=-180, le=180),
            ):
                return await ask(eng.plan, height, lat, lon)

            @app.get("/api/reception/trend")
            async def trend():
                return await ask(eng.trend)

            @app.get("/api/reception/live")
            async def live(trail: float = Query(0, ge=0, le=MAX_TRAIL_S)):
                return await ask(eng.live, trail)

            @app.get("/api/reception/layer")
            async def layer(days: int = Query(30, ge=0, le=MAX_DAYS)):
                got = await ask(eng.layer, days)
                # Nothing yet is a normal answer for maps that ask (no console error).
                return Response(status_code=204) if got is None else got

            async def setup(request: Request):
                try:
                    body = await request.json()
                except ValueError:
                    raise HTTPException(400, "body must be JSON") from None
                if not isinstance(body, dict):
                    raise HTTPException(400, "body must be a JSON object")
                return await ask(eng.new_setup, body.get("label"))

            # `from __future__ import annotations`: FastAPI needs the real class.
            setup.__annotations__["request"] = Request
            app.post("/api/reception/setup")(setup)

            @app.post("/api/reception/restart")
            async def restart():
                return await ask(eng.restart)

    return ReceptionPanel()


# ---------------------------------------------------------------- CLI


def _print(res: dict, out) -> None:
    for s in res["sources"]:
        p = s["paths"]
        out.write(
            f"{s['label']} on {s['device']}: {s['receptions']:,} receptions, furthest "
            f"{s['furthest_km']:.0f} km; {p['direct']:,} direct, {p['edge']:,} over an edge, "
            f"{p['beyond']:,} beyond the terrain\n"
        )
    for tip in res["helper"]["tips"] if res["helper"] else []:
        out.write(f"- {tip}\n")


def cmd_reception(args, out) -> int:
    """What the running service has collected; reads only."""
    from types import SimpleNamespace

    from . import config as cfg
    from .commands import location_of
    from .store import default_path
    from .survey import Folder, default_dir

    conf = cfg.load(args.config)
    home = location_of(conf.sections)
    if home is None:
        out.write("error: no location: in the stations file\n")
        return 2
    path = default_path(conf, args.db).with_name("reception.db")
    if not path.exists():
        out.write("Nothing collected yet (sdrbox serve does, from the stored decodes).\n")
        return 1
    manager = SimpleNamespace(
        settings=SimpleNamespace(demo=False, location=home),
        config=conf,
        resolved=dict.fromkeys(conf.devices),
        antenna_survey=SimpleNamespace(folder=Folder(default_dir(None))),
    )
    try:
        eng = Reception(manager, path)
        eng.read_only(home)
        res = eng.answer(args.days)
    except sqlite3.OperationalError as exc:
        out.write(f"error: cannot read {path}: {exc} (try sudo)\n")
        return 1
    if args.json:
        out.write(json.dumps(res) + "\n")
    elif not res["sources"]:
        out.write(f"No receptions with a position in the last {args.days} days.\n")
    else:
        _print(res, out)
    eng.close()
    return 0 if res["sources"] else 1


def add_commands(sub) -> None:
    p = sub.add_parser(
        "reception", help="where this antenna really hears, from the kept receptions"
    )
    p.add_argument("--days", type=int, default=30, help="how far back (0: everything kept)")
    p.add_argument("--json", action="store_true", help="what the 3D panel draws")
    p.add_argument("--db", help="message database the receptions are kept beside")
    p.set_defaults(func=cmd_reception)
