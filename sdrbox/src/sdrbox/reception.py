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
    land       the terrain up to 200 km around, and the ways a signal from a
               station on the ground takes from every place on it
    space      the covered space as a body: how far and how often aircraft are
               heard at every height, what is missed and why (reachmiss.py)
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
    GET  /api/reception/space?days=30&..  the covered space by height, what is missed and why
    GET  /api/reception/site              terrain relief around the antenna
    GET  /api/reception/land?other=10&height=9  the country around, for any band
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

from . import coverage, moving, reachkml, reachmiss, reachparts, reachplan
from .airheight import AirHeights, undulation
from .fileio import read_only_uri
from .positions import Senders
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
    STORED,
    N,
    Place,
    Sight,
    analyse,
    ceiling_of,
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
from .tracks import freq_of

SCAN_IDS = 5000  # message ids read per step
TICK_S = 120.0
SITE_CHECK_S = 60.0
SITE_RETRY_S = 1800.0
MOST_TRIPS = 200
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
MAX_SPOTS_KM = 20.0
MAX_SPOTS = 6
SPOT_FACTS = ("ground_m", "high_km2", "low_km2", "ground_pct")
LADDER_FACTS = ("height_m", "high_km2", "low_km2", "ground_pct", "same_pct", "free_pct")
TREND_S = 1800.0  # an answer over all kept blocks is good for this long
HEALTH_S = 6 * 3600.0
# How old the last position of a sender may be to count as live.
LIVE_S = {"adsb": 300.0, "ground": 300.0, "ais": 900.0, "other": 300.0, "aprs": 3600.0, "ism": 3600.0,
          "acars": 1800.0}  # fmt: skip
RECEIVING_S = 60.0  # an aircraft receiver that wrote nothing for longer is not running
MAX_TRAIL_S = 3600.0
MAX_LIVE = 500
LIVE_ROWS = 4000
TRAIL_POINTS = 60
MAX_SAT_PASSES = 60
LAYER_ALTS = (1500, 3000, 10_000)  # m above the sea: outlines for the traffic map
OTHER_M = (0.5, 200.0)  # antenna of the station at the other end, above its ground
FREQ_RANGE = (30e6, 6e9)  # below it the ionosphere carries signals further
MAX_BANDS = 12
LAND_WAIT_S = 180.0
SITE_VERSION = 2  # sight lines past 50 km; a site kept by an older version is read again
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
    # cells: receptions. watched: minutes an aircraft was there (n), whether it was
    # heard (levels) or not, for what the antenna misses (reachmiss.py).
    TABLES = ("cells", "watched")

    def __init__(self, path: str | Path, read_only: bool = False, parts: Iterable = ()):
        self.path = str(path)
        self.more = tuple(t for part in parts for t in part.tables)  # tables of the parts
        self._lock = threading.RLock()
        self.version = 0  # changes with every write: what a cached answer was made from
        if read_only:
            uri = read_only_uri(self.path)
            self._db = sqlite3.connect(uri, uri=True, check_same_thread=False)
            kept = self._db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            self._kept = {name for (name,) in kept}
            return
        self._kept = {*self.TABLES, *self.more}
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        with self._lock:
            if self.path != ":memory:":
                self._db.execute("PRAGMA busy_timeout=5000")
                self._db.execute("PRAGMA journal_mode=WAL")
                self._db.execute("PRAGMA synchronous=NORMAL")
            for table in self.TABLES:
                self._db.execute(
                    f"""CREATE TABLE IF NOT EXISTS {table} (
                    setup INTEGER NOT NULL, day INTEGER NOT NULL, kind TEXT NOT NULL,
                    device TEXT NOT NULL, az INTEGER NOT NULL, el INTEGER NOT NULL,
                    rng INTEGER NOT NULL, path TEXT NOT NULL,
                    n INTEGER NOT NULL, who INTEGER NOT NULL, level REAL NOT NULL,
                    levels INTEGER NOT NULL, loss REAL NOT NULL, km REAL NOT NULL,
                    lat REAL NOT NULL, lon REAL NOT NULL, alt REAL NOT NULL,
                    deg REAL NOT NULL, ts REAL NOT NULL,
                    PRIMARY KEY (setup, day, kind, device, az, el, rng, path)
                ) WITHOUT ROWID"""
                )
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS setups (
                    id INTEGER PRIMARY KEY, started REAL NOT NULL, label TEXT NOT NULL,
                    lat REAL NOT NULL, lon REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS grounds (
                    lat REAL NOT NULL, lon REAL NOT NULL, m REAL, PRIMARY KEY (lat, lon)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS facts (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                """
            )
            for part in parts:
                self._db.executescript(part.schema)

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

    def save(self, work: Callable[[Any], None], **facts: Any) -> None:
        """Rows of a part (reachparts.py) and its facts, in one transaction."""
        with self._write() as db:
            work(db)
            self._facts(db, facts)

    def rows(self, table: str, sql: str, params: tuple = ()) -> list[tuple]:
        """The answer to a question about one table; empty where it is missing: read
        only, and written by an older version."""
        if table not in self._kept:
            return []
        with self._lock:
            return self._db.execute(sql, params).fetchall()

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
                for table in (*self.TABLES, *self.more):
                    db.execute(f"DELETE FROM {table} WHERE setup = ?", (gone,))
                db.execute("DELETE FROM setups WHERE id = ?", (gone,))
        return sid

    def clear(self) -> None:
        with self._write() as db:
            for table in (*self.TABLES, *self.more, "setups", "grounds", "facts"):
                db.execute(f"DELETE FROM {table}")

    # -- cells
    def add(self, batch: dict[int, dict[tuple, list]], facts: dict | None = None,
            table: str = "cells", more: Callable[[Any], None] | None = None) -> None:  # fmt: skip
        """Add {setup: {(day, kind, device, az, el, range, path): values}}, and
        move the cursor in the same transaction: a crash never counts a decode
        twice. `more` writes the rows that go with it."""
        with self._write() as db:
            db.executemany(
                f"INSERT INTO {table} (setup, day, kind, device, az, el, rng, path, {self.COLUMNS})"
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
            if more:
                more(db)
            self._facts(db, facts or {})

    def cells(self, setup: int, since_day: int | None = None, kind: str | None = None,
              device: str | None = None, table: str = "cells") -> dict[tuple, list]:  # fmt: skip
        """{(kind, device, az, el, range, path): values} over the time blocks."""
        if table not in self._kept:  # read only, and written by an older version
            return {}
        where, params = ["setup = ?"], [setup]
        for name, value, op in (("day", since_day, ">="), ("kind", kind, "="),
                                ("device", device, "=")):  # fmt: skip
            if value is not None:
                where.append(f"{name} {op} ?")
                params.append(value)
        out: dict[tuple, list] = {}
        with self._lock:  # row by row: years of blocks never sit in memory at once
            for r in self._db.execute(
                f"SELECT kind, device, az, el, rng, path, {self.COLUMNS} FROM {table}"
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
        return sum(self._compact(today, table) for table in self.TABLES)

    def _compact(self, today: int, table: str) -> int:
        with self._lock:
            days = self._db.execute(f"SELECT DISTINCT setup, day FROM {table}").fetchall()
        for setup, day in days:
            target = block(day, today)
            if target == day:
                continue
            with self._write() as db:
                rows = db.execute(
                    f"SELECT kind, device, az, el, rng, path, {self.COLUMNS} FROM {table}"
                    " WHERE setup = ? AND day IN (?, ?)",
                    (setup, day, target),
                ).fetchall()
                got: dict[tuple, list] = {}
                for r in rows:
                    merge(got, tuple(r[:6]), r[6:])
                db.execute(
                    f"DELETE FROM {table} WHERE setup = ? AND day IN (?, ?)", (setup, day, target)
                )
                db.executemany(
                    f"INSERT INTO {table} (setup, day, kind, device, az, el, rng, path,"
                    f" {self.COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [(setup, target, *key, *v) for key, v in got.items()],
                )
        while True:
            with self._lock:
                count = self._db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                oldest = self._db.execute(f"SELECT min(day) FROM {table}").fetchone()[0]
            if count <= MAX_CELLS:
                return count
            with self._write() as db:
                db.execute(f"DELETE FROM {table} WHERE day = ?", (oldest,))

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
        for table in self.TABLES:
            with self._lock:
                days = self._db.execute(
                    f"SELECT DISTINCT day FROM {table} WHERE setup = ?", (setup,)
                ).fetchall()
            for (day,) in days:
                self._reclassify_day(setup, day, place, grounds, table)

    def _reclassify_day(self, setup: int, day: int, place: Place, grounds: dict,
                        table: str) -> None:  # fmt: skip
        with self._write() as db:
            got: dict[tuple, list] = {}
            for r in db.execute(
                f"SELECT kind, device, az, el, rng, path, {self.COLUMNS} FROM {table}"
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
            db.execute(f"DELETE FROM {table} WHERE setup = ? AND day = ?", (setup, day))
            db.executemany(
                f"INSERT INTO {table} (setup, day, kind, device, az, el, rng, path, {self.COLUMNS})"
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
        self.rfmap_dir: str | None = None  # registers and repeater lists (reachfixed.py)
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
        self.senders = Senders()  # those whose messages do not say where they are
        self.watch = reachmiss.Watch()  # aircraft that were there and not heard
        self.parts = reachparts.Clockwork(self)  # hours, counts, .. in modules of their own
        self._spaces: OrderedDict[tuple, dict] = OrderedDict()
        self._trips: list[list[float | None]] = []  # [from, to] under way (moving.py)
        self._usual: dict[tuple[str, str], float] = {}  # level at 1 km, for live senders
        self._planning = threading.Lock()  # one comparison at a time: it costs seconds
        self._plans: OrderedDict[tuple, dict] = OrderedDict()
        self._landing = threading.Lock()  # one reading of the wide terrain at a time
        self._relief: tuple[tuple, str] | None = None  # its heights: one for all antennas
        self._lands: OrderedDict[tuple, dict] = OrderedDict()
        self._trend: tuple[float, tuple, dict] | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    # -- facts ----------------------------------------------------------------
    @property
    def places(self) -> int:
        """Changes with the terrain and the heights of the antennas."""
        return self._places

    @property
    def demo(self) -> bool:
        return bool(getattr(getattr(self.manager, "settings", None), "demo", False))

    def home(self) -> tuple[float, float] | None:
        here = moving.standing(self.manager)  # not where a station under way is now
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
                self._history = History(where, parts=self.parts)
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
        for name in ("", "dashboard-glo30", "dashboard-glo90") if folder else ():
            with contextlib.suppress(OSError):
                out.append((Path(folder) / name).stat().st_mtime_ns)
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
        key = [SITE_VERSION, round(home[0], 6), round(home[1], 6), heights]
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
            self.history().set_facts(trips=self._trips)
            self.watch = reachmiss.Watch()
            for part in self.parts:
                part.reset()
            self._caught_up = False
            # The terrain is asked for again. Until it is here the old one stays: a page
            # that is just being worked out needs one.
            self._checked = self._asked = -math.inf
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
            for part in self.parts:
                part.fault = None  # tried again, like the map itself after a full disk
            more = self._step(store, home, span)
            # Behind the receptions, whose heights by GPS it needs.
            more = more or self._watch_step(store, home, span)
            return self._parts_step(store, home, span) or more

    def _step(self, store: Any, home: tuple[float, float], span: int) -> bool:
        hist = self.history()
        self.ensure_setup(home)
        setups = hist.setups()
        cursor, last_ts = hist.fact("cursor", 0), hist.fact("last_ts", 0.0)
        rows, upto, newest = store.scan(cursor, span, STORED)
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
            r, who = self._placed(ts, kind, ident or station, data)
            device = self.device_of(station) if r else None
            if device is not None:
                got.append((ts, station, device, r["kind"], who, r))
        keys = {ground_key(g[3], g[5]["lat"], g[5]["lon"]) for g in got if g[3] in GROUND_KINDS}
        grounds = self.grounds_of(keys)
        batch: dict[int, dict[tuple, list]] = {}
        for ts, station, device, kind, ident, r in got:
            here = self._setup_at(setups, home, ts)
            if here is None:
                continue
            if r["freq"] is None and kind not in ("adsb", "ground", "ais"):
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

    def _parts_step(self, store: Any, home: tuple[float, float], span: int) -> bool:
        """The same slice of the store for the parts that read decodes, each with a
        cursor of its own: a part that is new starts with what is still there."""
        more = False
        for part in self.parts:
            if part.kinds:
                more |= bool(self.parts.one(part, lambda p: self._part_step(p, store, home, span)))
        return more

    def _part_step(self, part: Any, store: Any, home: tuple[float, float], span: int) -> bool:
        hist, key = self.history(), f"part_{part.name}"
        state = hist.fact(key) or {"cursor": 0, "ts": 0.0, "skip": 0.0}
        rows, upto, newest = store.scan(state["cursor"], span, part.kinds)
        if newest < state["cursor"]:  # another message database
            hist.set_facts(**{key: {"cursor": 0, "ts": state["ts"], "skip": state["ts"]}})
            return newest > 0
        got, last = [], state["ts"]
        for _, ts, station, kind, ident, text in rows:
            last = max(last, ts)
            device = self.device_of(station) if ts > state["skip"] else None
            if device is None:
                continue
            try:
                data = json.loads(text)
            except ValueError:
                continue
            if isinstance(data, dict):
                got.append(reachparts.Decode(ts, station, device, kind, ident or "", data))
        setups = hist.setups()

        def setup_at(ts: float) -> int | None:
            here = self._setup_at(setups, home, ts)
            return here["id"] if here else None

        if got:
            part.read(got, setup_at)
        if upto > state["cursor"]:
            hist.save(part.write, **{key: {"cursor": upto, "ts": last, "skip": state["skip"]}})
        return upto < newest

    def _placed(self, ts: float, kind: str, ident: str, data: Any) -> tuple[dict | None, str]:
        """(reception, who sent it): from the decode itself, or from what else is
        known about the one that was heard."""
        if not isinstance(data, dict):
            return None, ident
        self.senders.learn(ts, kind, data)
        r = received(kind, data)
        if r is None and (found := self.senders.find(ts, kind, data)):
            ident, pos = found
            r = {"kind": kind, "lat": pos["lat"], "lon": pos["lon"], "alt_m": pos.get("alt_m"),
                 "level": None, "freq": freq_of(data)}  # fmt: skip
        return r, ident

    def _setup_at(self, setups: list[dict], home: tuple[float, float], ts: float) -> dict | None:
        """The antenna setup of that time; None for one at an earlier place, whose
        terrain is gone, and for a time when the station was under way."""
        if any(began <= ts <= (ended or math.inf) for began, ended in self._trips):
            return None
        here = next((s for s in reversed(setups) if s["started"] <= ts), None)
        if here is None or here["id"] == setups[-1]["id"]:
            return here
        away = coverage.distance_km(*home, here["lat"], here["lon"])
        return None if away > MOVED_KM else here

    def _watch_step(self, store: Any, home: tuple[float, float], span: int) -> bool:
        """Follow the aircraft of the store through the minutes they were there,
        heard or not (reachmiss.py). With a cursor of its own: after an update it
        starts with what the store still holds."""
        hist = self.history()
        setups = hist.setups()
        cursor, last_ts = hist.fact("watched", 0), hist.fact("watched_ts", 0.0)
        rows, upto, newest = store.scan(cursor, span, ("adsb",))
        if newest < cursor:  # another message database
            hist.set_facts(watched=0, watched_skip=last_ts)
            return newest > 0
        skip = hist.fact("watched_skip", 0.0)
        found: list[tuple[str, str, reachmiss.Fix, bool]] = []
        for _, ts, station, _, ident, text in rows:
            last_ts = max(last_ts, ts)
            if ts <= skip:
                continue
            try:
                data = json.loads(text)
            except ValueError:
                continue
            device = self.device_of(station) if isinstance(data, dict) and ident else None
            if device is None:
                continue
            r, fix = received("adsb", data), None
            if r is not None and r["kind"] == "adsb":
                self._true_height(r, ts)
                fix = reachmiss.fix_of(ts, r, data)
            found += [(device, ident, *f) for f in self.watch.add(ts, device, ident, fix)]
        found += [(device, ident, f, False) for device, ident, gone in self.watch.ended()
                  for f in gone]  # fmt: skip
        batch: dict[int, dict[tuple, list]] = {}
        for device, ident, f, heard in found:
            here = self._setup_at(setups, home, f.ts)
            if here is None:
                continue
            r = {"lat": f.lat, "lon": f.lon, "alt_m": f.alt, "level": None, "freq": None}
            cell = self._place.cell(r, "adsb", device, ident, f.ts, None)
            if cell:
                cell[1][LEVELS] = int(heard)
                self._minute(here["id"], device, ident, f, heard, cell)
                merge(batch.setdefault(here["id"], {}), (int(f.ts // 86400), *cell[0]), cell[1])
        if batch or upto > cursor:
            hist.add(batch, {"watched": upto, "watched_ts": last_ts}, "watched", self._minutes)
        return upto < newest

    def _minute(self, setup: int, device: str, ident: str, fix: Any, heard: bool,
                cell: tuple) -> None:  # fmt: skip
        self.parts.each(lambda part: part.minute(setup, device, ident, fix, heard, cell))

    def _minutes(self, db: Any) -> None:
        """The parts write what the minutes told them, each of them all or nothing."""

        def write(part: Any) -> None:
            db.execute("SAVEPOINT part")
            try:
                part.write(db)
            except BaseException:
                db.execute("ROLLBACK TO part")
                raise
            finally:
                db.execute("RELEASE part")

        self.parts.each(write)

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
            hist = self.history()
            hist.compact(today)
            self.parts.each(lambda part: hist.save(lambda db: part.compact(db, today)))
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
        self._trips = self.history().fact("trips", [])
        self._keep_trips()
        if why := moving.under_way(self.manager):
            self.note = why
            return
        self.catch_up(home, pause=0.02)
        self.parts_tick()
        self.note = None

    def _keep_trips(self) -> None:
        """The times under way go into the summary: messages are read later, also after a
        restart, and those from the road belong to no place."""
        known = {began: ended for began, ended in [*self._trips, *moving.trips(self.manager)]}
        if moving.under_way(self.manager) is None:
            now = self.clock()  # one that a restart cut off
            known = {began: ended or now for began, ended in known.items()}
        trips = [[began, known[began]] for began in sorted(known)][-MOST_TRIPS:]
        if trips != self._trips:
            self._trips = trips
            self.history().set_facts(trips=trips)

    def parts_tick(self) -> None:
        """What the parts note about now; kept in the history like the rest."""
        now, hist = self.clock(), self.history()

        def tick(part: Any) -> None:
            if type(part).tick is not reachparts.Part.tick:
                part.tick(now)
                hist.save(part.write)

        with self._work:
            self.parts.each(tick)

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
            ids = demo.fill(hist)
            for part in self.parts:  # made up as well: a fault here is one to see
                part.reset()
                part.demo(demo, ids)
                hist.save(part.write)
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

    def site(self, fresh: bool = False) -> dict:
        """The land to draw under the receptions. fresh: tiles were just
        downloaded, look at the folder again."""
        home, _ = self._ready()
        waited = time.monotonic() - self._asked > SITE_CHECK_S
        if not self.demo and (fresh or (self._site is None and waited)):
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
            "sight_km": site.get("sight_km", site["relief"]["radius_km"]) if site else None,
            "demo": self.demo,
        }

    def land(self, height: float, other: float, relief: bool = True) -> dict:
        """The country around an antenna `height` metres up, and how a signal
        gets here from a station `other` metres above the ground on any place
        of it (sdrdsp.propagation.land). relief=False: without the heights, for
        one who has them already."""
        home, _ = self._ready()
        if self._site is None:
            raise ReceptionError(self.terrain_note or "No terrain tiles for this place.")
        if not all(OTHER_M[0] <= v <= OTHER_M[1] for v in (height, other)):
            raise ReceptionError("Antenna heights must be 0.5 to 200 m above the ground.")
        if not self._landing.acquire(timeout=LAND_WAIT_S):
            raise ReceptionError("The terrain is still being read. Try again in a moment.")
        try:
            place = (home, self._places)
            key = (*place, round(height, 1), round(other, 1))
            got = self._lands.get(key)
            if got is None:
                known = self._relief is not None and self._relief[0] == place
                args = ["--agl", f"{key[2]:g}", "--other", f"{key[3]:g}"]
                got = self.panel(
                    self._terrain_args(
                        "reception-land", home, *args, *(["--no-heights"] if known else [])
                    ),
                    300.0,
                )
                heights = got.pop("heights", None)
                if heights is not None:
                    self._relief = (place, heights)
                self._lands[key] = got
                while len(self._lands) > 4:
                    self._lands.popitem(last=False)
            self._lands.move_to_end(key)
            heights = self._relief[1] if self._relief else None
        finally:
            self._landing.release()
        facts = {k: v for k, v in got.items() if k != "dem_dir"}
        return facts | {
            "home": {"lat": home[0], "lon": home[1]},
            "place": self._places,
            "heights": heights if relief else None,
        }

    def path_to(self, lat: float, lon: float, alt: float | None, freq: float, device: str,
                agl: float | None = None, bands: Iterable[float] = ()) -> dict:  # fmt: skip
        """One received point: how its signal can have come here. alt: metres
        above the sea; without it a station on the ground, its antenna agl
        metres up. bands: frequencies to work the way along the ground out for."""
        home, _ = self._ready()
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or not 1e6 <= freq <= 1e11:
            raise ReceptionError("not a place and frequency")
        if self._site is None:
            raise ReceptionError(self.terrain_note or "No terrain tiles for this place.")
        args = ["--agl", f"{self._place.height_of(device):g}", "--to-lat", f"{lat:.6f}",
                "--to-lon", f"{lon:.6f}", "--freq", f"{freq:.0f}"]  # fmt: skip
        if alt is not None:
            args += ["--to-alt", f"{alt:.1f}"]
        elif agl is not None:
            args += ["--to-agl", f"{agl:g}"]
        if bands:
            args += ["--bands", ",".join(f"{f:.0f}" for f in bands)]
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
            index, place, since = self._period(home, setups, setup, days)
            cells: dict[tuple, list] = {}
            if index >= 0:
                here = setups[index]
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
                since = block(int(before["until"] // 86400) - days, today) if days else None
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

    def _period(self, home: tuple[float, float], setups: list[dict], setup: int | None,
                days: int) -> tuple[int, Place, int | None]:  # fmt: skip
        """(which of the setups, its place, first day) of a question."""
        index = len(setups) - 1
        if setup is not None:
            index = next((i for i, s in enumerate(setups) if s["id"] == setup), -1)
            if index < 0:
                raise ReceptionError("no such antenna setup")
        if index < 0:
            return index, self._place, None
        here, place = setups[index], self._place
        if coverage.distance_km(*home, here["lat"], here["lon"]) > MOVED_KM:
            place = Place((here["lat"], here["lon"]), 0.0, {}, self.height_of)
        # That many full days and the one that runs: a period of one day must not be
        # empty after midnight. An ended setup counts back from its end.
        now = self.clock()
        last, today = int((here["until"] or now) // 86400), int(now // 86400)
        return index, place, block(last - days, today) if days else None

    # -- the shape of it ------------------------------------------------------------
    def space(self, days: int = 30, kind: str | None = None, device: str | None = None,
              setup: int | None = None) -> dict:  # fmt: skip
        """The covered space as a body: how far aircraft are heard at every height,
        how often, what is missed and why, and the reach of the other bands."""
        home, hist = self._ready()
        got = self.answer(days, kind, device, setup)
        key = (hist.version, days, kind, device, setup, int(self.clock() // 3600), self._places,
               json.dumps(got["judged"]))  # fmt: skip
        with self._open:
            if key in self._spaces:
                self._spaces.move_to_end(key)
                return self._spaces[key]
        setups = hist.setups()
        index, place, since = self._period(home, setups, setup, days)
        out: dict[str, Any] = {"judged": got["judged"], "heights": [], "possible": [], "far": None,
                               "missed": None, "watched": None, "outlines": [], "low": None,
                               "sats": self._sats(days, setups[index] if index >= 0 else None)}  # fmt: skip
        if index >= 0 and got["judged"]:
            out |= self._body(hist, setups[index]["id"], since, got, place, kind, device)
        with self._open:
            self._spaces[key] = out
            while len(self._spaces) > 4:
                self._spaces.popitem(last=False)
        return out

    def _body(self, hist: History, setup: int, since: int | None, got: dict, place: Place,
              kind: str | None, device: str | None) -> dict:  # fmt: skip
        cells = hist.cells(setup, since, kind, device)
        sources: dict[tuple[str, str], dict[tuple, list]] = {}
        for k, v in cells.items():
            sources.setdefault((k[0], k[1]), {})[k] = v

        def top_of(source: tuple[str, str]) -> float:
            sight, agl = place.sight(source[1])
            top = ceiling_of(sources[source], source[0], sight, place.ground_m)
            return place.ground_m + agl if top is None else top

        out: dict[str, Any] = {"outlines": reachmiss.outlines(sources, top_of)}
        flying = [kv for kv in cells.items() if kv[0][0] == "adsb"]
        if flying:
            out["low"] = reachmiss.lowest(flying)
        judged = got["judged"]
        if judged["kind"] != "adsb":
            return out
        source = ("adsb", judged["device"])
        sight, agl = place.sight(source[1])
        base, top = place.ground_m + agl, top_of(source)
        heights = reachmiss.heights_for(place.ground_m, top)
        out["heights"] = heights
        out["possible"] = [
            [round(sight.reach((a + 0.5) * reachmiss.AZ_DEG, h - base), 1)
             for a in range(reachmiss.AZ_N)] for h in heights
        ]  # fmt: skip
        out["far"] = reachmiss.furthest(sources[source], sight, base, heights)
        watched = hist.cells(setup, since, *source, table="watched")
        out["watched"] = {
            "minutes": sum(v[N] for v in watched.values()),
            "enough": reachmiss.ENOUGH_MIN,
        }
        out["missed"] = reachmiss.judge(watched, place, source[1], top)
        return out

    def _sats(self, days: int, setup: dict | None) -> list[dict]:
        """Where the satellites of recorded passes were while they were heard, and
        while they were not (satdoppler.py): the sky as the VHF and UHF antenna has it."""
        data = getattr(getattr(self.manager, "settings", None), "data_dir", None)
        if data is None or setup is None:
            return []
        from .satpictures import Decoder

        since = max(setup["started"], self.clock() - days * 86400 if days else 0.0)
        decoder = Decoder(Path(data))
        return reachmiss.passes_seen(decoder.passes(MAX_SAT_PASSES), decoder.doppler, since)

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
        } | ({"faults": faults} if (faults := self.parts.faults()) else {})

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
        height_now, high, low, share = self._yardstick(got)
        hour = int(self.clock() // 3600)  # what was heard goes into it
        key = (at, round(height, 1), height_now, self._places, hour, json.dumps(got["judged"]))
        with self._open:
            if key in self._plans:
                return self._plans[key]
        heard, unsure = self._heard(got, away)
        heights = reachplan.ladder(height, height_now)
        site = self._plan_run(
            self._terrain_args("reception-site", at, "--agl", ",".join(f"{h:g}" for h in heights))
        )

        def view(site: dict, h: float) -> dict:
            name, ground = f"{h:g}", float(site["ground_m"])
            out = reachplan.view(site["sight"][name], (site.get("cover") or {}).get(name),
                                 ground, h, high, low, share)  # fmt: skip
            if heard:
                out |= heard.share(at, ground + h, Sight(site["sight"][name], h))
            return out

        height = round(height, 1)
        name, base = f"{height:g}", float(site["ground_m"]) + height
        ladder = {h: view(site, h) for h in heights}
        then = ladder[height]
        now = ladder[round(height_now, 1)] if not away else self._view_now(got)
        if heard and away:
            now |= heard.share(*heard.here)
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
            "ladder": [{k: v[k] for k in LADDER_FACTS if k in v} for v in ladder.values()],
            "heard": heard.report(at, base, Sight(site["sight"][name], height), high)
            if heard
            else None,
            "unsure": unsure,  # why nobody can say how often
            "cells": site["relief"]["cells"],
            "radius_km": site["relief"]["radius_km"],
            "cover": (site.get("cover") or {}).get(name),
            "terrain_note": _tiles_note(site),
            **reachplan.compare(now, then, away, shadow),
        }
        return self._keep_plan(key, out)

    def _heard(self, got: dict, away: float) -> tuple[reachplan.Heard | None, str | None]:
        """What says how often aircraft would be heard at a place `away` km from here,
        or why nobody can say."""
        judged, setup = got["judged"], got.get("setup")
        if away > reachplan.AROUND_KM:
            return None, (
                f"How often aircraft would be heard there cannot be said: the place is {away:.0f} km "
                "away, and other aircraft fly around it than the ones watched from here."
            )
        if not judged or judged["kind"] != "adsb" or setup is None:
            return None, "How often aircraft would be heard is not known: none were heard yet."
        hist = self.history()
        _, place, since = self._period(self.home(), hist.setups(), setup, got["days"])
        cells = hist.cells(setup, since, "adsb", judged["device"], table="watched")
        if not reachmiss.enough(cells):
            n = sum(v[N] for v in cells.values())
            return None, (
                f"How often aircraft would be heard cannot be said yet: {n} minutes of aircraft were "
                f"watched, and it takes {reachmiss.ENOUGH_MIN} from {reachmiss.ENOUGH_AIRCRAFT} "
                "aircraft. Until then only the terrain counts."
            )
        one_way = judged["antenna"]["pattern"] == "directional"
        return reachplan.Heard(cells, place, judged["device"], one_way), None

    def _yardstick(self, got: dict) -> tuple[float, float, float, float]:
        """What places are compared with: the antenna's height above the ground
        now, the heights of airliners and low aircraft above the sea, and the
        part of the possible range this antenna reaches."""
        judged = got["judged"]
        aircraft = judged and judged["kind"] == "adsb"
        return (
            self._place.height_of(judged["device"] if judged else ""),
            float((judged["ceiling_m"] if aircraft else None) or reachplan.AIRLINER_M),
            self._place.ground_m + reachplan.LOW_M,
            min(1.0, (share_of(got["sectors"]) if aircraft else None) or 1.0),
        )

    def _view_now(self, got: dict) -> dict:
        """What the antenna sees where it stands."""
        height, high, low, share = self._yardstick(got)
        name = f"{round(height, 1):g}"
        if name not in self._site["sight"]:
            raise ReceptionError("The terrain around the antenna is still being read.")
        return reachplan.view(self._site["sight"][name], (self._site.get("cover") or {}).get(name),
                              float(self._site["ground_m"]), height, high, low, share)  # fmt: skip

    def _plan_run(self, args: list[str]) -> dict:
        """One terrain job at a time: they take seconds and much memory."""
        if not self._planning.acquire(blocking=False):
            raise ReceptionError("Another comparison is still running. Try again in a moment.")
        try:
            return self.panel(args, 300.0)
        finally:
            self._planning.release()

    def _keep_plan(self, key: tuple, out: dict) -> dict:
        with self._open:
            self._plans[key] = out
            while len(self._plans) > 12:
                self._plans.popitem(last=False)
        return out

    def spots(self, height: float, within_km: float) -> dict:
        """The places nearby with the widest view at that height above the
        ground, best first, against the antenna as it stands."""
        home, _ = self._ready()
        if self._site is None:
            raise ReceptionError(self.terrain_note or "No terrain tiles for this place.")
        if not 0.5 <= height <= reachplan.MAX_HEIGHT_M:
            raise ReceptionError(f"The height must be 0.5 to {reachplan.MAX_HEIGHT_M:.0f} m.")
        if not 0.5 <= within_km <= MAX_SPOTS_KM:
            raise ReceptionError(f"The search goes from 0.5 to {MAX_SPOTS_KM:.0f} km.")
        got = self.answer(30)
        height, within_km = round(height, 1), round(within_km, 1)
        height_now, high, low, share = self._yardstick(got)
        hour = int(self.clock() // 3600)
        key = (
            "spots",
            height,
            within_km,
            height_now,
            self._places,
            hour,
            json.dumps(got["judged"]),
        )
        with self._open:
            if key in self._plans:
                return self._plans[key]
        now, (heard, unsure) = self._view_now(got), self._heard(got, within_km)
        found = self._plan_run(
            self._terrain_args(
                "reception-spots",
                home,
                "--agl",
                f"{height:g}",
                "--within",
                f"{within_km:g}",
                "--alt",
                f"{low:.0f}",
            )
        )
        rows = []
        for s in found["spots"]:
            v = reachplan.view(s["sight"], s["cover"], s["ground_m"], height, high, low, share)
            at, base = (s["lat"], s["lon"]), float(s["ground_m"]) + height
            rows.append(
                {k: v[k] for k in SPOT_FACTS}
                | (heard.share(at, base, Sight(s["sight"], height)) if heard else {})
                | {
                    "lat": s["lat"],
                    "lon": s["lon"],
                    "km": round(coverage.distance_km(*home, s["lat"], s["lon"]), 2),
                    "azimuth": round(coverage.bearing_deg(*home, s["lat"], s["lon"])),
                    "high_pct": round(reachplan.percent(now["high_km2"], v["high_km2"]), 1),
                    "low_pct": round(reachplan.percent(now["low_km2"], v["low_km2"]), 1),
                }
            )
        rows.sort(key=lambda r: -r["low_km2"])
        return self._keep_plan(
            key,
            {
                "height_m": height,
                "within_km": within_km,
                "high_m": round(high),
                "low_m": round(low),
                "now": {k: now[k] for k in SPOT_FACTS} | {"height_m": now["height_m"]},
                "spots": rows[:MAX_SPOTS],
                "heard_pct": round(heard.now_pct, 1) if heard else None,  # as it stands
                "unsure": unsure,
                "terrain_note": _tiles_note(found),
            },
        )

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
        # One that landed or took off a minute ago is there once, as it was heard last.
        once: dict[tuple, dict] = {}
        for s in out:
            aircraft = s["kind"] in ("adsb", "ground")
            once.setdefault(("adsb" if aircraft else s["kind"], s["device"], s["ident"]), s)
        out = list(once.values())
        for s in out:
            step = max(1, math.ceil(len(s["trail"]) / TRAIL_POINTS))
            s["trail"] = s["trail"][::-1][::step][::-1] if trail else []
        counts = {p: sum(s["path"] == p for s in out) for p in PATHS}
        quiet = {} if out or self.demo else self._why_quiet(now)
        return {"time": now, "senders": out[:MAX_LIVE], "heard": len(out), "paths": counts,
                "demo": self.demo, **quiet}  # fmt: skip

    def _why_quiet(self, now: float) -> dict:
        """What to say when nothing is heard: whether an aircraft receiver runs at all
        (None: there is no station for it), and when the last aircraft was heard."""
        from .trafficmap import adsb_paths

        paths, fresh = adsb_paths(self.manager), False
        for path in paths.values():
            with contextlib.suppress(OSError):  # rewritten every second, also without traffic
                fresh = fresh or now - path.stat().st_mtime <= RECEIVING_S
        store = self.store()
        rows = store.search(kind="adsb", since=now - 86400, limit=1)["items"] if store else []
        return {"receiving": fresh if paths else None, "last": rows[0]["time"] if rows else None}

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
            ident = it.get("ident") or it["station"]
            r, ident = self._placed(it["time"], kind, ident, data) if kind in LABELS else (None, "")
            device = self.device_of(it["station"]) if r else None
            if device is None:
                continue
            kind = r["kind"]
            if r["freq"] is None and kind not in ("adsb", "ground", "ais"):
                r["freq"] = self._tuned(it["station"])
            if kind == "adsb":
                self._true_height(r, it["time"])
            out.append((it["time"], device, kind, ident, it.get("label"), r))
        return out

    def _sky(self, since: float, setups: list[dict]) -> dict | None:
        """The GPS panel's snapshots since the antenna was last changed."""
        entries = self._sky_entries(max(since, setups[-1]["started"] if setups else 0.0))
        return sky_dots(entries)

    def _sky_entries(self, since: float) -> list[dict]:
        if self.demo:
            ant = coverage.antenna({"type": "collinear", "height_m": 9})
            return coverage.demo_sky(ant, self.clock() - 7200, 7200)
        path = getattr(getattr(self.manager, "gps", None), "results", None)
        if path is None:
            return []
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
        return entries

    def _limits(self, got: dict) -> list[dict]:
        """How far the terrain lets aircraft at some heights be seen."""
        home = (got["home"]["lat"], got["home"]["lon"])
        sight, agl = self._place.sight(got["judged"]["device"])
        base = self._place.ground_m + agl
        return [
            {
                "alt_m": alt,
                "polygon": coverage.polygon(
                    home, [sight.reach(a + 1, alt - base) for a in range(0, 360, 2)], 2
                ),
            }
            for alt in LAYER_ALTS
            if alt > base + 300
        ]

    def kml(self, days: int = 30, kind: str | None = None, device: str | None = None,
            setup: int | None = None) -> str:  # fmt: skip
        """The map as a file for Google Earth. It holds the exact position."""
        got = self.answer(days, kind, device, setup)
        if not got["points"]["rows"]:
            raise ReceptionError("There are no receptions in this period.")
        moved = (got["home"]["lat"], got["home"]["lon"]) != self._place.home
        space = self.space(days, kind, device, setup)
        shapes = (space["missed"] or {}).get("shapes")
        return reachkml.document(got, [] if moved else self._limits(got), shapes, space["heights"])

    def layer(self, days: int = 30) -> dict | None:
        """Received points and the reach ring for the traffic map."""
        if self.home() is None:
            return None
        got = self.answer(days)
        if not got["points"]["rows"]:
            return None
        home = (got["home"]["lat"], got["home"]["lon"])
        return {
            "home": got["home"],
            "terrain": self._place.sight(got["judged"]["device"])[0].terrain,
            "limits": self._limits(got),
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
    from .trafficmap import log_paths

    class ReceptionPanel(Extension):
        name = "reception"
        script = "reception.js"
        page = "spectrum"

        def __init__(self):
            self.engine = Reception(manager)
            self.engine.rfmap_dir = getattr(args, "rfmap_dir", None)
            self.bands = next(p for p in self.engine.parts if p.name == "bands")
            self.bands.logs = log_paths(args)

        def attach(self, manager) -> None:
            manager.reception = self.engine
            subscribe = getattr(manager, "subscribe", None)
            if subscribe is not None:
                subscribe("stopped", self._stopped)
            checks = getattr(manager, "health_checks", None)
            if checks is not None:
                checks.append(self.engine.health)

        def _stopped(self, station: str) -> None:
            """The time of a job that ends between two looks at what is running."""
            if self.engine.note is None and not self.engine.demo:
                with contextlib.suppress(Exception):  # stopping it must not fail here
                    self.bands.count(station, stopped=True)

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

            @app.get("/api/reception/space")
            async def space(
                days: int = Query(30, ge=0, le=MAX_DAYS),
                kind: str | None = None,
                device: str | None = Query(None, max_length=80),
                setup: int | None = None,
            ):
                return await ask(eng.space, days, known_kind(kind), device or None, setup)

            for part in eng.parts:
                part.routes(app, ask)

            @app.get("/api/reception/site")
            async def site(fresh: bool = False):
                return await ask(eng.site, fresh)

            @app.get("/api/reception/land")
            async def land(
                height: float = Query(ge=OTHER_M[0], le=OTHER_M[1]),
                other: float = Query(10.0, ge=OTHER_M[0], le=OTHER_M[1]),
                relief: bool = True,
            ):
                return await ask(eng.land, height, other, relief)

            @app.get("/api/reception/path")
            async def path(
                lat: float,
                lon: float,
                kind: str = "adsb",
                alt: float | None = Query(None, ge=-500, le=60_000),
                device: str = Query("", max_length=80),
                agl: float | None = Query(None, ge=OTHER_M[0], le=OTHER_M[1]),
                freq: float | None = Query(None, ge=FREQ_RANGE[0], le=FREQ_RANGE[1]),
                bands: str = Query("", max_length=200),
            ):
                try:
                    also = [float(f) for f in bands.split(",") if f.strip()]
                except ValueError:
                    raise HTTPException(400, "bands must be frequencies in Hz") from None
                if len(also) > MAX_BANDS or not all(
                    FREQ_RANGE[0] <= f <= FREQ_RANGE[1] for f in also
                ):
                    raise HTTPException(400, f"up to {MAX_BANDS} bands from 30 MHz to 6 GHz")
                at = freq or FREQS[known_kind(kind) or "adsb"]
                return await ask(eng.path_to, lat, lon, alt, at, device, agl, also)

            @app.get("/api/reception/plan")
            async def plan(
                height: float = Query(ge=0.5, le=reachplan.MAX_HEIGHT_M),
                lat: float | None = Query(None, ge=-89, le=89),
                lon: float | None = Query(None, ge=-180, le=180),
            ):
                return await ask(eng.plan, height, lat, lon)

            @app.get("/api/reception/spots")
            async def spots(
                height: float = Query(ge=0.5, le=reachplan.MAX_HEIGHT_M),
                within: float = Query(5, ge=0.5, le=MAX_SPOTS_KM),
            ):
                return await ask(eng.spots, height, within)

            @app.get("/api/reception/trend")
            async def trend():
                return await ask(eng.trend)

            @app.get("/api/reception/live")
            async def live(trail: float = Query(0, ge=0, le=MAX_TRAIL_S)):
                return await ask(eng.live, trail)

            @app.get("/api/reception/kml")
            async def kml(
                days: int = Query(30, ge=0, le=MAX_DAYS),
                kind: str | None = None,
                device: str | None = Query(None, max_length=80),
                setup: int | None = None,
            ):
                text = await ask(eng.kml, days, known_kind(kind), device or None, setup)
                day = time.strftime("%Y-%m-%d")
                return Response(
                    text,
                    media_type="application/vnd.google-earth.kml+xml",
                    headers={
                        "Content-Disposition": f'attachment; filename="reception-3d-{day}.kml"',
                        "Cache-Control": "no-store",
                    },
                )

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


def _print_missed(missed: dict, out) -> None:
    all_, gone = missed["there"], missed["there"] - missed["heard"]
    out.write(
        f"Aircraft that were there: {100 * missed['heard'] / all_:.0f} % of {all_:,} minutes heard, "
        f"half of the airliners up to {missed['half']['km']:.0f} km (median direction)\n"
    )
    why = sorted(missed["reasons"].items(), key=lambda kv: -kv[1])
    if gone:
        parts = (f"{reachmiss.WORDS[k]} {100 * n / gone:.0f} %" for k, n in why if n)
        out.write(f"Missed: {', '.join(parts)}\n")
    for step in missed["more"]:
        out.write(
            f"{step['db']} dB more signal: half up to {step['half']['km']:.0f} km, "
            f"{100 * (missed['heard'] + step['minutes']) / all_:.0f} % heard\n"
        )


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


HEARD_NOTE = (
    "* of the aircraft minutes: with the weak sides the antenna has now / with nothing beside it\n"
)


def _more(pct: float) -> str:
    return f"{1 + pct / 100:.0f} times" if pct >= 200 else f"{pct:+.0f} %"


def _would_hear(v: dict) -> str:
    """How often aircraft would be heard: with the weak sides of now, and without."""
    both = (v.get("same_pct"), v.get("free_pct"))
    return " / ".join(f"{p:.0f} %" for p in both if p is not None) or "-"


def _print_plan(plan: dict, out) -> None:
    words = plan["heard"]["words"] if plan["heard"] else plan["unsure"]
    out.write(f"{words}\n{plan['verdict']}\n\n")
    out.write(
        f"{'antenna':>9} {'heard*':>13} {'airliners':>13} {'low aircraft':>13} {'ground in sight':>16}\n"
    )
    for v in plan["ladder"]:
        seen = "-" if v["ground_pct"] is None else f"{v['ground_pct']:.1f} %"
        out.write(
            f"{v['height_m']:>7g} m {_would_hear(v):>13} {v['high_km2']:>9,.0f} km² "
            f"{v['low_km2']:>9,.0f} km² {seen:>16}\n"
        )
    out.write(HEARD_NOTE)


def _print_spots(found: dict, out) -> None:
    out.write(
        f"Widest views within {found['within_km']:g} km, antenna {found['height_m']:g} m up, "
        f"against {found['now']['height_m']:g} m at the box. By terrain only.\n\n"
    )
    out.write(
        f"{'place':<20} {'away':>12} {'ground':>8} {'airliners':>10} {'low aircraft':>13} "
        f"{'heard*':>13}\n"
    )
    for s in found["spots"]:
        away = f"{s['km']:.1f} km {coverage.compass(s['azimuth'])}"
        out.write(
            f"{s['lat']:.5f}, {s['lon']:<9.5f} {away:>12} {s['ground_m']:>6.0f} m "
            f"{_more(s['high_pct']):>10} {_more(s['low_pct']):>13} {_would_hear(s):>13}\n"
        )
    now = found["heard_pct"]
    out.write(HEARD_NOTE + (f"  Heard as it stands: {now:.0f} %.\n" if now is not None else ""))


def _parse_place(text: str) -> tuple[float, float]:
    """LAT,LON in degrees, or a locator of at least 6 characters."""
    from .positions import maidenhead

    found = maidenhead(text) if len(text.strip()) >= 6 else None
    if found:
        return found["lat"], found["lon"]
    try:
        lat, lon = (float(x) for x in text.split(","))
    except ValueError:
        lat = lon = math.nan
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ReceptionError(f"not a place: {text!r} (LAT,LON in degrees, or a locator)")
    return lat, lon


def _other_place(eng: Reception, args, out) -> int:
    """`--height`, `--at` and `--spots`: what another height or place would do."""
    at = _parse_place(args.at) if args.at else (None, None)
    height = args.height if args.height is not None else eng.answer(30)["antenna_m"]
    if args.spots is not None:
        got, show = eng.spots(height, args.spots), _print_spots
    else:
        got, show = eng.plan(height, *at), _print_plan
    if args.json:
        out.write(json.dumps(got) + "\n")
        return 0
    show(got, out)
    if got["terrain_note"]:
        out.write(f"\n{got['terrain_note']}\n")
    return 0


def _bands(eng: Reception, args, out) -> int:
    """Every source on every band (reachbands.py)."""
    from .reachbands import lines

    part = next(p for p in eng.parts if p.name == "bands")
    found = part.answer(args.days)
    if args.json:
        out.write(json.dumps(found) + "\n")
    else:
        out.writelines(f"{line}\n" for line in lines(found))
    return 0 if found["rows"] else 1


def cmd_reception(args, out) -> int:
    """What the running service has collected; reads only."""
    from types import SimpleNamespace

    from . import config as cfg
    from .commands import location_of
    from .invent import PanelError
    from .store import default_path
    from .survey import Folder, default_dir

    if args.spots is not None and args.at:
        out.write("error: --spots searches around the box, it does not go with --at\n")
        return 2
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
    eng = Reception(manager, path)
    try:
        eng.read_only(home)
        if args.height is not None or args.at or args.spots is not None:
            return _other_place(eng, args, out)
        if args.kml:
            text = eng.kml(args.days)
            Path(args.kml).write_text(text, encoding="utf-8")
            out.write(f"Wrote {args.kml}. It holds the exact position of the antenna.\n")
            return 0
        if args.bands:
            return _bands(eng, args, out)
        res = eng.answer(args.days)
        missed = eng.space(args.days)["missed"]
    except sqlite3.OperationalError as exc:
        out.write(f"error: cannot read {path}: {exc} (try sudo)\n")
        return 1
    except (ReceptionError, PanelError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    finally:
        eng.close()
    if args.json:
        kept = {k: v for k, v in (missed or {}).items() if k not in ("points", "shapes")}
        out.write(json.dumps(res | {"missed": kept or None}) + "\n")
    elif not res["sources"]:
        out.write(f"No receptions with a position in the last {args.days} days.\n")
    else:
        _print(res, out)
        if missed:
            _print_missed(missed, out)
    return 0 if res["sources"] else 1


def add_commands(sub) -> None:
    p = sub.add_parser(
        "reception", help="where this antenna really hears, from the kept receptions"
    )
    p.add_argument("--days", type=int, default=30, help="how far back (0: everything kept)")
    p.add_argument("--json", action="store_true", help="the numbers, as the 3D panel gets them")
    p.add_argument("--bands", action="store_true",
                   help="every band and source: heard, missed, time listened, gain")  # fmt: skip
    p.add_argument("--height", type=float, metavar="M",
                   help="what the antenna would see from M metres above the ground")  # fmt: skip
    p.add_argument("--at", metavar="PLACE",
                   help="the same somewhere else: LAT,LON or a locator (--at=-33.9,18.4)")  # fmt: skip
    p.add_argument("--spots", type=float, metavar="KM",
                   help="the places with the widest view within KM kilometres")  # fmt: skip
    p.add_argument("--kml", metavar="FILE", help="write the map as a file for Google Earth")
    p.add_argument("--db", help="message database the receptions are kept beside")
    p.set_defaults(func=cmd_reception)
