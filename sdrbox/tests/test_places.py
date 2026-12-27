"""The index by place of the message log (places.py): what a search near a point finds,
and that the index says the same as the messages whatever happened to the file."""

import contextlib
import math
import random
import sqlite3
import threading

import pytest
from sdrbox.places import Area, PlaceFiller, cell_of
from sdrbox.positions import distance_km
from sdrbox.store import ALL_BOXES, Store

from sdrbox import places

HERE = (46.5, 7.0)
T0 = 1_800_000_000.0


def aircraft(lat, lon, ident="4b1805"):
    return {"hex": ident, "lat": lat, "lon": lon, "alt_baro": 30000}


def frame(lat, lon):
    """An APRS packet: its place is in its text."""
    ns, ew = "N" if lat >= 0 else "S", "E" if lon >= 0 else "W"
    lat, lon = abs(lat), abs(lon)
    where = f"{int(lat):02d}{lat % 1 * 60:05.2f}{ns}/{int(lon):03d}{lon % 1 * 60:05.2f}{ew}"
    return {"src": "N0CALL-9", "dst": "APRS", "info": f"!{where}>test"}


@pytest.fixture
def path(tmp_path):
    return tmp_path / "m.db"


@pytest.fixture
def store(path):
    s = Store(path)
    yield s
    s.close()


def fill(store, rows=places.STEP_ROWS):
    """Look at every message that waits; how many that were."""
    done = 0
    for table in places.TABLES:
        while n := store.index_places(table, rows=rows):
            done += n
    return done


def before_the_index(path):
    """The file as sdrbox 0.25.0 left it."""
    with contextlib.closing(sqlite3.connect(path)) as db:
        for (name,) in db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall():
            db.execute(f"DROP TRIGGER {name}")
        for table in ("places", "box_places", "placed"):
            db.execute(f"DROP TABLE {table}")
        db.commit()


def idents(found):
    return [m["ident"] for m in found["items"]]


# -- areas ----------------------------------------------------------------


def test_an_area_round_a_point_is_a_circle():
    area = Area.near(*HERE, 50)
    assert area.holds(*HERE) and area.holds(46.5, 7.64)  # 49 km east
    assert not area.holds(46.5, 7.67)  # 51 km
    corner = (area.south + 0.01, area.west + 0.01)
    assert distance_km(HERE, corner) > 50 and not area.holds(*corner)


@pytest.mark.parametrize(
    ("lat", "lon", "km"),
    [(46.5, 7.0, 0.1), (46.5, 7.0, 120), (0.0, 179.9, 300), (-33.0, -179.99, 40), (78.2, 15.6, 500),
     (89.5, 0.0, 200), (-90.0, 0.0, 30)],
)  # fmt: skip
def test_the_cells_of_an_area_hold_every_place_in_it(lat, lon, km):
    area, r = Area.near(lat, lon, km), random.Random(7)
    whole, cut = area.cells() or ((), None)
    for _ in range(2000):
        # Any way and distance from there: also over the date line and across the pole.
        far, way = km * 1.3 * r.random() / 6371.0088, r.uniform(0, 2 * math.pi)
        la = math.radians(lat)
        to = math.asin(math.sin(la) * math.cos(far) + math.cos(la) * math.sin(far) * math.cos(way))
        east = math.atan2(
            math.sin(way) * math.sin(far) * math.cos(la),
            math.cos(far) - math.sin(la) * math.sin(to),
        )
        spot = (math.degrees(to), (lon + math.degrees(east) + 540) % 360 - 180)
        inside = distance_km((lat, lon), spot) <= km
        assert area.holds(*spot) == inside or abs(distance_km((lat, lon), spot) - km) < 0.003
        if cut is None:
            continue
        if inside:
            assert cell_of(*spot) in whole or cell_of(*spot) in cut
        else:
            assert cell_of(*spot) not in whole
    assert not set(whole) & set(cut or ())


def test_a_box_may_lie_across_the_date_line():
    area = Area(-10, 170, 10, -170)
    assert area.holds(0, 175) and area.holds(0, -175) and area.holds(0, 180)
    assert not area.holds(0, 160) and not area.holds(0, -160) and not area.holds(11, 175)
    whole, cut = area.cells()
    assert {cell_of(0, 179.9), cell_of(0, -179.9), cell_of(0, 180)} <= {*whole, *cut}
    assert cell_of(0, 160) not in {*whole, *cut} and cell_of(0, 175) in whole


def test_everywhere_is_every_place_and_nothing_less():
    assert places.EVERYWHERE.everywhere
    assert all(places.EVERYWHERE.holds(*p) for p in ((90, 180), (-90, -180), (0, 0)))
    assert places.read_area(inside="-90,-180,90,180").everywhere
    for less in ("-89.9,-180,90,180", "-90,-180,90,179.9", "-90,-179.9,90,180"):
        assert not places.read_area(inside=less).everywhere
    assert not Area.near(89.9, 0, 2000).everywhere


def test_half_the_world_has_too_many_cells_to_name():
    assert Area(-60, -180, 60, 180).cells() is None


@pytest.mark.parametrize(
    ("near", "km", "inside", "want"),
    [
        (None, None, None, None),
        ("46.5, 7", 20, None, Area.near(46.5, 7.0, 20)),
        ("46.5,7", None, None, Area.near(46.5, 7.0, places.DEFAULT_KM)),
        ("jn36mm", 5, None, Area.near(46.520833, 7.041667, 5)),
        ("box", 5, None, Area.near(46.5, 7.0, 5)),
        (None, None, "46,6,47,8", Area(46, 6, 47, 8)),
        (None, None, "-20,170,10,190", Area(-20, 170, 10, -170)),
        (None, None, "-85,-300,85,300", Area(-85, -180, 85, 180)),
    ],
)
def test_reading_an_area(near, km, inside, want):
    assert places.read_area(near, km, inside, HERE) == want


@pytest.mark.parametrize(
    ("near", "km", "inside", "here", "says"),
    [
        ("Bern", 5, None, HERE, "not a place"),
        ("JN36", 5, None, HERE, "at least 6"),
        ("91,7", 5, None, HERE, "not a place"),
        ("nan,7", 5, None, HERE, "not a place"),
        ("46.5,7", 0, None, HERE, "km"),
        ("46.5,7", math.nan, None, HERE, "km"),
        ("46.5,7", 5000, None, HERE, "km"),
        ("box", 5, None, None, "location"),
        (None, 5, None, HERE, "near"),
        ("46.5,7", 5, "46,6,47,8", HERE, "either"),
        (None, None, "47,6,46,8", HERE, "south,west,north,east"),
        (None, None, "46,6,47", HERE, "south,west,north,east"),
        (None, None, "46,6,47,inf", HERE, "south,west,north,east"),
    ],
)
def test_an_area_that_cannot_be_read(near, km, inside, here, says):
    with pytest.raises(ValueError, match=says):
        places.read_area(near, km, inside, here)


# -- searching ------------------------------------------------------------


def test_search_near_a_point(store):
    store.add("adsb", aircraft(46.52, 7.03, "aaaaaa"), T0, "readsb")
    store.add("adsb", aircraft(47.9, 9.0, "bbbbbb"), T0 + 1, "readsb")
    store.add("aprs", frame(46.45, 6.95), T0 + 2, "direwolf")
    store.add("pager", {"protocol": "POCSAG1200", "address": 1, "message": "46.5, 7.0"}, T0 + 3)
    area = Area.near(*HERE, 20)
    for _ in range(2):  # just stored, then from the index
        found = store.search(area=area)
        assert found == {**found, "total": 2} and idents(found) == ["N0CALL-9", "aaaaaa"]
        assert "complete_since" not in found
        assert idents(store.search(area=area, kind="adsb")) == ["aaaaaa"]
        assert store.search(area=area, q="n0call")["total"] == 1
        assert store.search(area=area, q="bbbbbb") == {"total": 0, "items": []}
        assert idents(store.search(area=area, until=T0 + 2)) == ["aaaaaa"]
        assert idents(store.search(area=area, since=T0 + 1)) == ["N0CALL-9"]
        assert idents(store.search(area=area, station="aprs")) == ["N0CALL-9"]
        assert store.export_csv(area=area).count("\n") == 3
        fill(store)


def wander(seed, n=600):
    r = random.Random(seed)
    for k in range(n):
        lat, lon = HERE[0] + r.gauss(0, 0.8), HERE[1] + r.gauss(0, 1.2)
        kind = r.choice(["adsb", "adsb", "aprs", "pager"])
        if kind == "adsb":
            data = aircraft(round(lat, 6), round(lon, 6), f"{k % 40:06x}")
        elif kind == "aprs":
            data = frame(lat, lon)
        else:
            data = {"protocol": "POCSAG1200", "address": k, "message": "x"}
        yield (kind, data, T0 + k * 10 - r.choice([0, 0, 0, 55]), None)


def test_the_index_and_the_messages_say_the_same(store):
    """Every state of the index gives what reading all messages gives."""
    rows, r = list(wander(3)), random.Random(4)
    for start in range(0, len(rows), 150):
        store.add_many(rows[start : start + 150])
        if start % 300:
            store.index_places("messages", rows=100)
        everything = store.search(limit=1000)["items"]
        for _ in range(12):
            area = Area.near(
                HERE[0] + r.gauss(0, 0.5), HERE[1] + r.gauss(0, 0.5), r.choice([5, 60])
            )
            if (shape := r.random()) < 0.4:
                area = Area(area.south, area.west, area.north, area.east)
            elif shape < 0.6:
                area = places.EVERYWHERE
            kind = r.choice([None, "adsb", "aprs,pager"])
            since, until = T0 + r.uniform(0, 3000), T0 + r.uniform(3000, 6000)
            want = [
                m["id"]
                for m in everything
                if (pos := places.position_of(m["kind"], m["data"]))
                and area.holds(pos["lat"], pos["lon"])
                and since <= m["time"] < until
                and (kind is None or m["kind"] in kind.split(","))
            ]
            got = store.search(area=area, kind=kind, since=since, until=until, limit=30, offset=2)
            assert (got["total"], [m["id"] for m in got["items"]]) == (len(want), want[2:32])


def test_messages_of_other_boxes_have_places_too(store):
    def of(box, *spots):
        rows = [
            {"time": T0 + k, "station": "adsb", "kind": "adsb", "ident": ident, "label": None,
             "data": aircraft(lat, lon, ident)}
            for k, (ident, lat, lon) in enumerate(spots)
        ]  # fmt: skip
        store.add_from_box(box, rows, "db", len(rows), T0)

    store.add("adsb", aircraft(46.5, 7.01, "cccccc"), T0 + 9, "readsb")
    of("attic", ("aaaaaa", 46.51, 7.0), ("dddddd", 50.0, 7.0))
    of("hill", ("eeeeee", 46.49, 7.0))
    area = Area.near(*HERE, 20)
    for _ in range(2):
        assert idents(store.search(area=area)) == ["cccccc"]
        assert idents(store.search(area=area, box="attic")) == ["aaaaaa"]
        assert idents(store.search(area=area, box=ALL_BOXES)) == ["cccccc", "eeeeee", "aaaaaa"]
        assert store.export_csv(area=area, box=ALL_BOXES).count("\n") == 4
        fill(store)


def test_a_store_in_memory(path):
    store = Store(":memory:")
    store.add_many(list(wander(5, 50)))
    before = store.search(area=Area.near(*HERE, 80))
    assert fill(store) == 50 and before["total"] > 5
    assert store.search(area=Area.near(*HERE, 80)) == before
    store.close()


# -- filling the index -----------------------------------------------------


def test_an_older_database_is_read_newest_first_and_goes_on_after_a_stop(path):
    store = Store(path)
    store.add_many([("adsb", aircraft(*HERE, f"{k:06x}"), T0 + k, "readsb") for k in range(1000)])
    store.close()
    before_the_index(path)

    store = Store(path)
    area = Area.near(*HERE, 5)
    assert store.search(area=area) == {"total": 0, "items": [], "complete_since": T0 + 999}
    store.add("adsb", aircraft(*HERE, "ffffff"), T0 + 1000, "readsb")  # goes on receiving
    assert idents(store.search(area=area)) == ["ffffff"]
    assert store.index_places("messages", rows=300) == 1  # the new one before the old ones
    assert store.index_places("messages", rows=300) == 300
    found = store.search(area=area)
    assert found["total"] == 301 and found["complete_since"] == T0 + 699
    assert "complete_since" not in store.search(area=area, since=T0 + 700)
    store.close()  # as a power cut: nothing is written at the end

    store = Store(path)
    assert fill(store, 300) == 700
    assert store.search(area=area)["total"] == 1001
    assert "complete_since" not in store.search(area=area)
    assert fill(store) == 0
    store.close()


def test_a_step_that_fails_leaves_no_trace(store, monkeypatch):
    store.add_many(list(wander(1, 100)))
    before = store.search(area=Area.near(*HERE, 80))
    keep = places.keep

    def stops(db, step):
        keep(db, step)
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(places, "keep", stops)
    with pytest.raises(sqlite3.OperationalError):
        store.index_places("messages")
    monkeypatch.undo()
    store.add("adsb", aircraft(*HERE), T0 + 5000, "readsb")
    assert store.search(area=Area.near(*HERE, 80))["total"] == before["total"] + 1
    assert fill(store) == 101


def test_messages_that_an_older_sdrbox_stored(path):
    store = Store(path)
    store.add_many(list(wander(1, 50)))
    fill(store)
    store.close()
    with contextlib.closing(sqlite3.connect(path)) as db:  # knows nothing of places
        db.execute(
            "INSERT INTO messages(ts, station, kind, ident, text, data)"
            " VALUES (?, 'adsb', 'adsb', 'ffffff', '', '{\"lat\": 46.5, \"lon\": 7.0}')",
            (T0 + 9999,),
        )
        db.execute("DELETE FROM messages WHERE id <= 10")
        db.commit()
    store = Store(path)
    area = Area.near(*HERE, 500)
    found = store.search(area=area, limit=1000)
    assert found["items"][0]["ident"] == "ffffff"
    assert min(m["id"] for m in found["items"]) > 10
    assert fill(store) == 1
    assert store.search(area=area, limit=1000) == found
    store.close()


@pytest.mark.parametrize("filled", [False, True])
def test_a_deleted_message_leaves_its_place_and_its_number(store, filled):
    area = Area.near(*HERE, 5)
    store.add_many([("adsb", aircraft(*HERE, f"{k:06x}"), T0 + k, "readsb") for k in range(20)])
    if filled:
        fill(store)
    assert store.drop_oldest(5) == 5
    assert store.search(area=area)["total"] == 15
    assert store.purge(T0 + 100) == 15  # all of them: the numbers begin again
    assert store.search(area=area) == {"total": 0, "items": []}
    store.add("adsb", aircraft(50.0, 9.0, "aaaaaa"), T0 + 200, "readsb")
    store.add("adsb", aircraft(*HERE, "bbbbbb"), T0 + 201, "readsb")
    assert idents(store.search(area=area)) == ["bbbbbb"]
    assert fill(store) == 2
    assert idents(store.search(area=area)) == ["bbbbbb"]


def test_a_number_given_again_while_a_step_reads(store):
    store.add_many([("adsb", aircraft(*HERE), T0 + k, "readsb") for k in range(3)])
    with store._reading() as db:
        step = places.look(db, "messages")
    store.purge(T0 + 10)
    store.add_many([("adsb", aircraft(50.0, 9.0), T0 + k, "readsb") for k in range(3)])
    assert places.keep(store._db, step) is False
    assert store.search(area=Area.near(*HERE, 5))["total"] == 0
    assert fill(store) == 3
    assert store.search(area=Area.near(*HERE, 5))["total"] == 0
    assert store.search(area=Area.near(50.0, 9.0, 5))["total"] == 3


def test_a_message_deleted_while_a_step_reads(store):
    store.add_many([("adsb", aircraft(*HERE), T0 + k, "readsb") for k in range(9)])
    with store._reading() as db:
        step = places.look(db, "messages")
    store.drop_oldest(4)
    assert places.keep(store._db, step) is True
    assert store.search(area=Area.near(*HERE, 5))["total"] == 5


def test_two_programs_fill_the_same_index(path):
    first = Store(path)
    first.add_many(list(wander(8, 900)))
    second = Store(path)
    stores = [first, second]
    workers = [threading.Thread(target=fill, args=(s, 20)) for s in stores]
    for w in workers:
        w.start()
    for k in range(20):
        first.add("adsb", aircraft(*HERE, f"{k:06x}"), T0 + 9000 + k, "readsb")
    for w in workers:
        w.join(30)
    fill(first)
    with first._reading() as db:
        assert db.execute("SELECT count(*) FROM places").fetchone()[0] == sum(
            places.position_of(m["kind"], m["data"]) is not None
            for m in first.search(limit=1000)["items"]
        )
    for s in stores:
        s.close()


def test_one_step_reads_no_more_than_fits_in_memory(store, monkeypatch):
    monkeypatch.setattr(places, "STEP_BYTES", 5000)
    data = {**aircraft(*HERE), "note": "x" * 2000}
    store.add_many([("adsb", data, T0 + k, "readsb") for k in range(10)])
    assert store.index_places("messages") == 3
    assert fill(store) == 7


# -- the turns of the service ----------------------------------------------


class Clock:
    now = 0.0

    def __call__(self):
        return self.now

    def wait(self, seconds):
        self.now += seconds


def test_the_filler_leaves_most_of_the_time_to_the_decoders(store, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(places, "STEP_ROWS", 10)
    monkeypatch.setattr(places, "NEW_ROWS", 10)
    index = store.index_places

    def slow(*args, **kwargs):
        clock.now += 0.4
        return index(*args, **kwargs)

    monkeypatch.setattr(store, "index_places", slow)
    store.add_many(list(wander(2, 100)))
    filler = PlaceFiller(store, clock.wait, clock)
    filler.turn()
    assert places.TURN_SECONDS <= clock.now < places.TURN_SECONDS + 0.5
    turns = 1
    while filler.turn():
        turns += 1
    assert turns < 10 and store.index_places("messages") == 0


def test_the_filler_waits_until_a_step_is_worth_a_write(store, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(places, "NEW_ROWS", 50)
    filler = PlaceFiller(store, clock.wait, clock)
    filler.turn()
    store.add_many(list(wander(2, 49)))
    assert filler.turn() == 0
    store.add("adsb", aircraft(*HERE), T0, "readsb")
    assert filler.turn() == 50
    store.add("adsb", aircraft(*HERE), T0, "readsb")
    assert filler.turn() == 0
    clock.now += places.NEW_EVERY
    assert filler.turn() == 1


def test_new_messages_do_not_keep_the_filler_from_the_old_ones(store, monkeypatch):
    """A busy box stores something in every pause between two steps."""
    monkeypatch.setattr(places, "STEP_ROWS", 10)
    store.add_many(list(wander(2, 100)))
    store._db.execute("UPDATE placed SET low = 101, high = 100")  # all from before the index
    clock = Clock()

    def wait(seconds):
        clock.wait(seconds)
        store.add("adsb", aircraft(*HERE), T0 + 9000, "readsb")

    PlaceFiller(store, wait, clock).turn()
    assert store.places_known_from() is None


def test_a_search_reads_no_message_that_is_in_the_index(store, monkeypatch):
    """Only those on its page. SQLite may ask the conditions of a search in any order."""
    store.add_many(list(wander(2, 300)))
    fill(store)
    monkeypatch.setattr(places, "_spot_of", lambda *_: 1 / 0)
    area = Area.near(*HERE, 80)
    assert store.search(area=area)["total"] > 50
    assert store.search(area=area, kind="adsb,aprs", since=T0 + 500)["total"] > 30
    assert store.search(area=area, station="aprs")["total"] > 10
    assert store.search(area=places.EVERYWHERE, kind="adsb,pager")["total"] > 50
    assert store.search(area=area, box=ALL_BOXES)["total"] > 50
