"""Where the messages of the log were sent from: an index by place beside them.

A message says where its sender is in many ways (positions.py), so SQLite cannot look
for a place in the log by itself. This index keeps the place of each message that has
one, in a table that is about a twentieth of the log: a search near a point or inside
the visible part of the map reads that instead of every message.

    places      messages of this box        placed   what of each table was looked at:
    box_places  those of other boxes                 every number from low to high

The index is made from the messages afterwards, and storing one costs nothing more. One
thread of the service (PlaceFiller) reads the new ones once there are enough of them to
be worth a write, and then the ones from before, newest first, until the whole log has
been read: after an update, after an older sdrbox stored some, after a power cut. How far
it came is written together with the places, so a stop at any moment loses at most the
step it was in. A search reads the newest messages, which are not in the index yet, by
itself, and says from when on it is complete while older ones are missing.

Two triggers in the database take out the place of a deleted message, whoever deletes
it. SQLite gives the number of the last message again once that one is deleted: they
then also set back `high`, and `turn` tells a step that was reading at that moment.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from collections.abc import Callable, Iterator
from dataclasses import astuple, dataclass
from functools import cached_property, lru_cache
from typing import TYPE_CHECKING, Any, NamedTuple

from . import safejson
from .positions import distance_km, maidenhead, position_of

if TYPE_CHECKING:
    from .store import Store

TABLES = {"messages": "places", "box_messages": "box_places"}
ADSC_INDEX = "places_adsc"  # store_meta: existing messages scheduled for the new reader
UNITS = 100_000  # a degree in the index: whole numbers, to about a metre
CELL = 25_000  # a quarter of a degree, about 28 km from north to south
COLUMNS = 360 * UNITS // CELL
MAX_CELLS = 8192  # a larger area is looked for without them
DEFAULT_KM = 10.0
MAX_KM = 2000.0
KM_PER_DEGREE = 111.195

STEP_ROWS = 2000  # a decoder waits at most until this many places are written
STEP_BYTES = 8 << 20  # of messages in memory in one step
STEP_PAUSE = 0.05  # between two steps, for a decoder that wants to store something
TURN_SECONDS = 1.0  # of every five: the rest is for the decoders
NEW_ROWS = 2000  # new messages are worth a write from this many on, a search reads fewer itself
NEW_EVERY = 600.0  # or after this time


def _units(degrees: float) -> int:
    return round(degrees * UNITS)


def _spot(lat: float, lon: float) -> tuple[int, int]:
    """A place in the units of the index; the date line is always its western side."""
    lat, lon = _units(lat), _units(lon)
    return lat, -180 * UNITS if lon == 180 * UNITS else lon


def _cell(lat: int, lon: int) -> int:
    return (lat + 90 * UNITS) // CELL * 2048 + (lon + 180 * UNITS) // CELL % COLUMNS


def cell_of(lat: float, lon: float) -> int:
    """The square of the grid that a place is in."""
    return _cell(*_spot(lat, lon))


@dataclass(frozen=True)
class Area:
    """A part of the map, across the date line when `west` is greater than `east`, or
    the circle of `km` kilometres round `middle` in it."""

    south: float
    west: float
    north: float
    east: float
    middle: tuple[float, float] | None = None
    km: float | None = None

    @classmethod
    def near(cls, lat: float, lon: float, km: float) -> Area:
        high = km / KM_PER_DEGREE * 1.001  # a little wider: `km` decides
        south, north = lat - high, lat + high
        if south <= -90 or north >= 90:  # a pole is in it, and with it every longitude
            return cls(max(south, -90), -180, min(north, 90), 180, (lat, lon), km)
        ratio = math.sin(math.radians(high)) / math.cos(math.radians(lat))
        wide = math.degrees(math.asin(ratio)) * 1.001 if ratio < 1 else 180
        if wide >= 180:
            return cls(south, -180, north, 180, (lat, lon), km)
        west, east = ((x + 180) % 360 - 180 for x in (lon - wide, lon + wide))
        return cls(south, west, north, east, (lat, lon), km)

    @cached_property
    def everywhere(self) -> bool:
        """The whole world: every message that has a place is in it."""
        return self.middle is None and self._limits == (
            -90 * UNITS,
            -180 * UNITS,
            90 * UNITS,
            180 * UNITS,
        )

    @cached_property
    def _limits(self) -> tuple[int, int, int, int]:
        south, west = _spot(self.south, self.west)
        north, east = _units(self.north), _units(self.east)
        return south, west, north, east

    def _holds(self, lat: int, lon: int) -> bool:
        south, west, north, east = self._limits
        if not south <= lat <= north:
            return False
        if not (west <= lon <= east if west <= east else lon >= west or lon <= east):
            return False
        return self.middle is None or _km(lat, lon, *self.middle) <= self.km

    def holds(self, lat: float, lon: float) -> bool:
        return self._holds(*_spot(lat, lon))

    def cells(self) -> tuple[list[int], list[int]] | None:
        """The squares of the grid that are wholly in the area, and those that its edge
        cuts. None: too many to name."""
        south, west, north, east = self._limits
        east += 360 * UNITS if west > east else 0
        rows = range((south + 90 * UNITS) // CELL, (north + 90 * UNITS) // CELL + 1)
        columns = range((west + 180 * UNITS) // CELL, (east + 180 * UNITS) // CELL + 1)
        if len(rows) * len(columns) > MAX_CELLS:
            return None
        whole, cut = set(), set()
        for row in rows:
            low = row * CELL - 90 * UNITS
            for column in columns:
                left = column * CELL - 180 * UNITS
                high, right = low + CELL - 1, left + CELL - 1
                inside = low >= south and high <= north and left >= west and right <= east
                if inside and self.middle is not None:
                    # The point of a square that is farthest away is one of its corners.
                    inside = all(
                        _km(lat, lon, *self.middle) <= self.km
                        for lat in (low, high)
                        for lon in (left, right)
                    )
                (whole if inside else cut).add(_cell(low, left))
        return sorted(whole), sorted(cut - whole)


EVERYWHERE = Area(-90.0, -180.0, 90.0, 180.0)


def read_area(
    near: str | None = None,
    km: float | None = None,
    inside: str | None = None,
    here: tuple[float, float] | None = None,
) -> Area | None:
    """The area that a question names, or None. `near`: "lat,lon", a locator or "box"
    (`here`, where this box stands), with `km` round it. `inside`: "south,west,north,east"."""
    if inside:
        if near:
            raise ValueError("either near a place or inside an area, not both")
        return _inside(inside)
    if not near:
        if km is not None:
            raise ValueError("km goes with near, the place it is measured from")
        return None
    km = DEFAULT_KM if km is None else float(km)
    if not 0 < km <= MAX_KM:
        raise ValueError(f"km is a distance up to {MAX_KM:g}, not {km:g}")
    return Area.near(*_place(near.strip(), here), km)


def _place(text: str, here: tuple[float, float] | None) -> tuple[float, float]:
    if text.lower() == "box":
        if here is None:
            raise ValueError("the stations file has no location: for this box")
        return here
    if found := maidenhead(text):
        if len(text) < 6:
            raise ValueError(f"the locator {text!r} is a large square: at least 6 characters")
        return found["lat"], found["lon"]
    try:
        lat, lon = (float(x) for x in text.split(","))
    except ValueError:
        lat = lon = math.nan
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError(f"not a place: {text!r} (lat,lon in degrees, a locator, or box)")
    return lat, lon


def _inside(text: str) -> Area:
    try:
        south, west, north, east = (float(x) for x in text.split(","))
        if not (
            all(map(math.isfinite, (south, west, north, east))) and south < north and west < east
        ):
            raise ValueError
    except ValueError:
        raise ValueError(f"an area is south,west,north,east in degrees, not {text!r}") from None
    south, north = max(south, -90.0), min(north, 90.0)
    if east - west >= 360:
        return Area(south, -180.0, north, 180.0)
    # A map that was moved round the world counts on beyond 180 degrees.
    return Area(south, (west + 180) % 360 - 180, north, (east + 180) % 360 - 180)


# -- in the database --------------------------------------------------------

SCHEMA = "".join(
    f"""
    CREATE TABLE IF NOT EXISTS {places} (
        id INTEGER PRIMARY KEY,      -- of the message
        cell INTEGER NOT NULL,
        ts REAL NOT NULL,
        kind TEXT NOT NULL,
        lat INTEGER NOT NULL,        -- 1/{UNITS} degree
        lon INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS {places}_cell ON {places}(cell, ts, kind);
    CREATE TRIGGER IF NOT EXISTS {places}_gone AFTER DELETE ON {table} BEGIN
        DELETE FROM {places} WHERE id = OLD.id;
        UPDATE placed SET
            low = min(low, coalesce((SELECT max(id) FROM {table}), 0) + 1),
            high = min(high, coalesce((SELECT max(id) FROM {table}), 0)),
            turn = turn + 1
        WHERE source = '{table}' AND OLD.id > coalesce((SELECT max(id) FROM {table}), 0);
    END;
    """
    for table, places in TABLES.items()
)


def setup(db: sqlite3.Connection) -> None:
    """The tables of the index. In a database that has messages already, nothing of it
    is made yet: that takes minutes on a small computer (PlaceFiller)."""
    db.executescript(
        "CREATE TABLE IF NOT EXISTS placed (source TEXT PRIMARY KEY, low INTEGER NOT NULL,"
        " high INTEGER NOT NULL, turn INTEGER NOT NULL);" + SCHEMA
    )
    if db.execute("SELECT count(*) FROM placed").fetchone()[0] < len(TABLES):
        for table in TABLES:
            db.execute(
                f"INSERT OR IGNORE INTO placed SELECT '{table}', coalesce(max(id), 0) + 1,"
                f" coalesce(max(id), 0), 0 FROM {table}"
            )
    # ADS-C adds positions to messages that the old reader already examined. Keep
    # existing places visible and let the bounded backwards pass fill the gaps.
    # The marker and both cursors move together, even if two programs open at once.
    if not db.execute("SELECT 1 FROM store_meta WHERE key = ?", (ADSC_INDEX,)).fetchone():
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "INSERT OR IGNORE INTO store_meta VALUES (?, '1')", (ADSC_INDEX,)
            ).rowcount:
                db.execute("UPDATE placed SET low = high + 1, turn = turn + 1")


def _km(lat: int, lon: int, *middle: float) -> float:
    return distance_km((lat / UNITS, lon / UNITS), middle)


def _spot_of(kind: str, data: str) -> tuple[int, int] | None:
    try:
        pos = position_of(kind, safejson.loads(data))
    except Exception:  # one odd message must not end the index where it stands
        return None
    return _spot(pos["lat"], pos["lon"]) if pos else None


@lru_cache(16)
def _area(text: str) -> Area:
    *box, middle, km = json.loads(text)
    return Area(*box, tuple(middle) if middle else None, km)


def _place_in(kind: str, data: str, area: str) -> bool:
    spot = _spot_of(kind, data)
    return spot is not None and _area(area)._holds(*spot)


def functions(db: sqlite3.Connection) -> None:
    """What the questions here ask of Python, on a connection that is to answer them."""
    db.create_function("place_km", 4, _km, deterministic=True)
    db.create_function("place_in", 3, _place_in, deterministic=True)


MOST_FAR = 20_000  # places looked at for the farthest one: many relayed ones may come first


def from_far(
    db: sqlite3.Connection,
    kind: str,
    since: float,
    until: float,
    here: tuple[float, float],
    most_km: float,
) -> Iterator[tuple[int, float]]:
    """(number of the message, distance) in the index, from the farthest place inwards.

    Square by square: the places in a square are read only when none of a farther square
    can be farther away, so of a long log only the edge is read."""
    half = CELL / 2
    corner = math.hypot(half, half) / UNITS * KM_PER_DEGREE  # from the middle, at the equator
    squares = []
    for (cell,) in db.execute(
        "SELECT cell FROM places WHERE ts >= ? AND ts < ? AND kind = ? GROUP BY cell",
        (since, until, kind),
    ):
        row, column = divmod(cell, 2048)
        middle = (row * CELL + half) / UNITS - 90, (column * CELL + half) / UNITS - 180
        squares.append((distance_km(middle, here) + corner, cell))
    squares.sort()
    found: list[tuple[float, int]] = []
    given = 0
    while (squares or found) and given < MOST_FAR:
        if found and (not squares or found[-1][0] >= squares[-1][0]):
            km, number = found.pop()
            given += 1
            yield number, km
            continue
        edge, cell = squares.pop()
        if edge - 2 * corner > most_km:
            continue
        found += [
            (km, r[0])
            for r in db.execute(
                "SELECT id, lat, lon FROM places WHERE cell = ? AND ts >= ? AND ts < ? AND kind = ?",
                (cell, since, until, kind),
            )
            if (km := distance_km((r[1] / UNITS, r[2] / UNITS), here)) <= most_km
        ]
        found.sort()


def _edge(area: Area) -> tuple[str, list]:
    """The condition that the place in a row of the index is in the area."""
    if area.everywhere:
        return "", []
    south, west, north, east = area._limits
    either = "AND" if west <= east else "OR"
    sql = f" AND lat BETWEEN ? AND ? AND (lon >= ? {either} lon <= ?)"
    if area.middle is None:
        return sql, [south, north, west, east]
    middle = [*area.middle, area.km]
    return f"{sql} AND place_km(lat, lon, ?, ?) <= ?", [south, north, west, east, *middle]


def _of(kinds: list[str], column: str = "kind") -> str:
    return f" AND {column} IN ({','.join('?' * len(kinds))})" if kinds else ""


def among(area: Area, table: str, kinds: list[str]) -> tuple[str, list]:
    """The condition that a message `m` of `table`, of one of these kinds, came from the
    area, and its values. It asks the index about one message after the other, so a search
    that reads the messages by time ends as soon as its page is full, and reads only those
    that are on it."""
    edge, limits = _edge(area)
    # CASE: of "a AND b" SQLite may ask b first, and that reads the message.
    sql = (
        f"(EXISTS (SELECT 1 FROM {TABLES[table]} WHERE id = m.id{_of(kinds)}{edge})"
        f" OR CASE WHEN m.id > (SELECT high FROM placed WHERE source = '{table}')"
        f" THEN place_in(m.kind, m.data, ?){_of(kinds, 'm.kind')} ELSE 0 END)"
    )
    return sql, [*kinds, *limits, json.dumps(astuple(area)), *kinds]


def count(
    db: sqlite3.Connection,
    area: Area,
    table: str,
    kinds: list[str],
    since: float | None = None,
    until: float | None = None,
) -> int:
    """How many messages of `table`, of these kinds and that time, came from the area.
    By the squares of the grid: without looking at any other message. From everywhere: by
    their time, as the squares would then be all there are, from any time."""
    sql, values = "", []
    for sign, t in ((">=", since), ("<", until)):
        if t is not None:
            sql += f" AND ts {sign} ?"
            values.append(t)
    sql, values = sql + _of(kinds), values + kinds
    index, (edge, limits) = TABLES[table], _edge(area)
    found, whole, cut = 0, (), ()
    if area.everywhere:
        found += db.execute(
            f"SELECT count(*) FROM {table} m"
            f" WHERE EXISTS (SELECT 1 FROM {index} WHERE id = m.id){sql}",
            values,
        ).fetchone()[0]
    else:
        whole, cut = area.cells() or ((), None)
    if whole:
        cells = ",".join(map(str, whole))
        found += db.execute(
            f"SELECT count(*) FROM {index} WHERE cell IN ({cells}){sql}", values
        ).fetchone()[0]
    if cut is None or cut:
        cells = "1" if cut is None else f"cell IN ({','.join(map(str, cut))})"
        found += db.execute(
            f"SELECT count(*) FROM {index} WHERE {cells}{sql}{edge}", [*values, *limits]
        ).fetchone()[0]
    return (
        found
        + db.execute(
            f"SELECT count(*) FROM {table}"
            f" WHERE id > (SELECT high FROM placed WHERE source = '{table}')"
            f"{sql.replace(' ts ', ' +ts ').replace(' kind ', ' +kind ')} AND place_in(kind, data, ?)",
            [*values, json.dumps(astuple(area))],
        ).fetchone()[0]
    )


def complete_since(db: sqlite3.Connection, table: str) -> float | None:
    """The time of the newest message that was not looked at yet because it is older than
    the index; None when it knows the whole log."""
    found = db.execute(
        f"SELECT ts FROM {table} WHERE id < (SELECT low FROM placed WHERE source = '{table}')"
        " ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return found[0] if found else None


# -- filling it ---------------------------------------------------------------


class Step(NamedTuple):
    table: str
    before: tuple[int, int, int]  # low, high and turn when it began
    low: int
    high: int
    places: list[tuple[int, int, int, int]]  # cell, lat, lon, number
    looked: int


def look(db: sqlite3.Connection, table: str, rows: int | None = None, new: int = 1) -> Step | None:
    """The places of the next messages: the new ones if there are `new` of them, else
    those before the index. None when none are left."""
    before = db.execute("SELECT low, high, turn FROM placed WHERE source = ?", (table,)).fetchone()
    low, high, _ = before
    newest = db.execute(f"SELECT max(id) FROM {table}").fetchone()[0] or 0
    up = newest - high >= max(1, new)
    # An update that only adds places need not decode and rewrite known ones.
    data_column = "m.data"
    if not up:
        known = f"SELECT 1 FROM {TABLES[table]} p WHERE p.id = m.id"
        data_column = f"CASE WHEN NOT EXISTS ({known}) THEN m.data END"
    found = db.execute(
        f"SELECT id, kind, {data_column} FROM {table} m WHERE id {'> ? ORDER BY id' if up else '< ? ORDER BY id DESC'}"
        " LIMIT ?",
        (high if up else low, STEP_ROWS if rows is None else rows),
    )
    places, looked, size, number = [], 0, 0, None
    for number, kind, data in found:
        looked += 1
        if data is None:
            continue
        size += len(data)
        if spot := _spot_of(kind, data):
            places.append((_cell(*spot), *spot, number))
        if size >= STEP_BYTES:
            break
    if number is None:
        return None
    if not up:
        places.reverse()  # written in rising order they take a third less room
    return Step(table, tuple(before), low if up else number, number if up else high, places, looked)


def keep(db: sqlite3.Connection, step: Step) -> bool:
    """Write what a step found and how far it came, in the transaction of the caller.
    False when another program was faster, or the numbers begin again: the messages are
    then looked at anew."""
    now = db.execute("SELECT low, high, turn FROM placed WHERE source = ?", (step.table,))
    if tuple(now.fetchone()) != step.before:
        return False
    db.executemany(  # from the message: one that was deleted since then gets none
        f"INSERT OR REPLACE INTO {TABLES[step.table]}(id, cell, ts, kind, lat, lon)"
        f" SELECT id, ?, ts, kind, ?, ? FROM {step.table} WHERE id = ?",
        step.places,
    )
    db.execute(
        "UPDATE placed SET low = ?, high = ? WHERE source = ?", (step.low, step.high, step.table)
    )
    return True


class PlaceFiller:
    """Keeps the index of one store up to date. One thread takes the turns."""

    def __init__(
        self,
        store: Store,
        wait: Callable[[float], Any] = time.sleep,
        tick: Callable[[], float] = time.monotonic,
    ):
        self.store = store
        self.wait = wait
        self.tick = tick
        self._due = -math.inf

    def turn(self) -> int:
        """Look at as many messages as one turn has time for; 0 when none are left."""
        now, looked = self.tick(), 0
        due = now >= self._due
        for table in TABLES:
            new = 1 if due else NEW_ROWS
            while n := self.store.index_places(table, new=new):
                looked += n
                new = NEW_ROWS  # or a busy box would never come to the old ones
                if self.tick() - now >= TURN_SECONDS or self.wait(STEP_PAUSE):
                    return looked  # no time left, or the service stops
        if due:
            self._due = now + NEW_EVERY
        return looked
