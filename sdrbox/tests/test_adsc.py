"""Synthetic libacars ADS-C reports throughout the map, place index and reception paths."""

from __future__ import annotations

import contextlib
import sqlite3

import pytest
from sdrbox.store import ALL_BOXES, Store, classify

from sdrbox import coverage, places, positions, reach3d, trafficmap

FIX = {"lat": 46.5, "lon": -7.25, "alt": 30000, "pos_accuracy_nm": 0.25}
HERE = places.Area.near(FIX["lat"], FIX["lon"], 2)
NOW = 1_800_000_000.0


def message(*tags, decoder="acarsdec", **fields):
    arinc = {"msg_type": "adsc_msg", "crc_ok": True, "adsc": {"err": False, "tags": list(tags)}}
    arinc.update(fields)
    if decoder == "acarsdec":
        return {"tail": "TEST01", "label": "H1", "libacars": {"arinc622": arinc}}
    frame = {"reg": ".TEST01", "flight": "TEST1", "arinc622": arinc}
    if decoder == "dumpvdl2":
        return {"vdl2": {"avlc": {"acars": frame}}}
    return {"hfdl": {"lpdu": {"hfnpdu": {"acars": frame}}}}


@pytest.mark.parametrize("decoder", ["acarsdec", "dumpvdl2", "dumphfdl"])
def test_acars_on_the_map_and_in_the_log_by_place(decoder):
    data = message(
        {"predicted_route": {"next": {"lat": 13, "lon": 10}}},
        {"basic_report": FIX},
        decoder=decoder,
    )
    with contextlib.closing(Store(":memory:")) as store:
        store.add("air", data, NOW, decoder)
        for indexed in (False, True):
            if indexed:
                assert store.index_places("messages") == 1
            found = store.search(kind="acars", area=HERE)
            assert found["total"] == 1
            [track] = trafficmap.build_tracks(found["items"])["other"]
            assert track["id"] == "acars:TEST01"
            assert track["adsc"] == {"below_nm": 0.25}
            assert track["points"] == [[NOW, 46.5, -7.25, 9144]]
            assert found["items"][0]["data"] == data


@pytest.mark.parametrize(
    "name",
    [
        "basic_report",
        "emerg_basic_report",
        "lat_dev_change_event",
        "vspd_chg_event",
        "alt_range_event",
        "wpt_change_event",
    ],
)
def test_only_current_aircraft_reports_count(name):
    data = message(None, {"fixed_projection": {"lat": 10, "lon": 20}}, {name: FIX})
    pos = positions.position_of("acars", data)
    assert pos["lat"] == 46.5 and pos["lon"] == -7.25 and pos["alt_m"] == 9144
    assert positions.position_of("acars", {"lat": 4, "lon": -7, "alt": 1200})["alt_m"] == 1200


@pytest.mark.parametrize(
    "tag",
    [
        {"predicted_route": FIX},
        {"fixed_projection": FIX},
        {"intermediate_projection": FIX},
        {"anything": {"basic_report": FIX}},
        {"basic_report": []},
        {"basic_report": {"lat": 5}},
        {"basic_report": FIX | {"lat": False}},
        {"basic_report": FIX | {"lon": float("inf")}},
        {"basic_report": FIX | {"lat": 10**400}},
        {"basic_report": FIX | {"lat": -91}},
        {"basic_report": FIX | {"lon": 181}},
        {"basic_report": FIX | {"lat": 0, "lon": 0}},
        {"basic_report": FIX | {"pos_accuracy_nm": -1}},
    ],
)
def test_routes_missing_fixes_and_bad_coordinates_stay_off_the_map(tag):
    assert positions.position_of("acars", message(tag)) is None


def test_only_well_formed_bounded_adsc_trees_are_read():
    good = {"basic_report": FIX}
    for data in (
        {"libacars": []},
        {"libacars": {"arinc622": []}},
        message(adsc=[]),
        message(adsc={"tags": good}),
        message(good, crc_ok=False),
        message(good, msg_type="adsc_disconnect_request"),
        message(adsc={"tags": [good], "err": True}),
        message(*([{}] * positions.MAX_ADSC_TAGS), good),
    ):
        assert positions.position_of("acars", data) is None
    assert positions.position_of("ism", message(good)) is None
    assert positions.position_of("acars", message({"basic_report": FIX | {"alt": "?"}})) == {
        "lat": FIX["lat"],
        "lon": FIX["lon"],
        "adsc": {"below_nm": 0.25},
    }


def test_imported_report_with_icao_stays_out_of_direct_coverage():
    data = message({"basic_report": FIX}) | {"icao": "ABC123"}
    kind, ident, _ = classify(data)
    assert (kind, ident) == ("acars", "TEST01")
    assert positions.position_of(kind, data)["adsc"]["below_nm"] == 0.25
    assert not positions.heard_direct(kind, data)
    assert reach3d.received(kind, data) is None


def test_accuracy_belongs_only_to_the_report_that_declared_it():
    for extra in ({}, {"pos_accuracy_nm": 0}, {"pos_accuracy_nm": 2.5}):
        data = message({"basic_report": {"lat": 45, "lon": -7} | extra})
        assert positions.position_of("acars", data)["adsc"] == {"below_nm": None}
    report = {
        "kind": "acars",
        "ident": "TEST01",
        "time": NOW,
        "data": message({"basic_report": FIX}),
    }
    newer = report | {"time": NOW + 1, "data": {"lat": 45, "lon": -7}}
    [track] = trafficmap.build_tracks([newer, report])["other"]
    assert "adsc" not in track


def test_adsc_is_not_a_direct_reception_even_when_adsb_also_heard_the_plane():
    data = message({"basic_report": FIX})
    assert not positions.heard_direct("acars", data)
    assert reach3d.received("acars", data) is None
    assert not coverage.position("acars", data | FIX)["direct"]
    known = positions.Senders()
    known.learn(NOW, "adsb", {"r": "TEST01", "lat": 46.8, "lon": 7, "alt_baro": 31000})
    assert known.find(NOW, "acars", {"tail": "TEST01", "text": "test"}) is not None
    assert known.find(NOW, "acars", data) is None


def test_a_wrapped_report_uses_bounded_registration_or_flight_fields():
    data = message({"basic_report": FIX}, decoder="dumpvdl2")
    frame = data["vdl2"]["avlc"]["acars"]
    frame["reg"] = "X" * (positions.MAX_ADSC_CODE + 1)
    assert classify(data) == ("acars", "TEST1", "TEST1")
    assert positions.position_of("other", data)["ident"] == "TEST1"
    frame["crc_ok"] = False
    assert positions.position_of("acars", data) is None
    assert classify({"vdl2": {"avlc": {"other": FIX}}}) == ("other", None, None)


def test_an_interrupted_upgrade_rolls_back_the_cursors_and_marker():
    with contextlib.closing(Store(":memory:")) as store:
        db = store._db
        store.add("air", message({"basic_report": FIX}), NOW, "acarsdec")
        assert store.index_places("messages") == 1
        db.execute("DELETE FROM store_meta WHERE key = ?", (places.ADSC_INDEX,))
        db.execute(
            "CREATE TEMP TRIGGER stop_upgrade BEFORE UPDATE OF low ON placed"
            " WHEN OLD.source = 'box_messages' BEGIN SELECT RAISE(ABORT, 'interrupted'); END"
        )
        with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
            places.setup(db)
        assert store.index_places("messages") == 0
        assert not db.execute(
            "SELECT 1 FROM store_meta WHERE key = ?", (places.ADSC_INDEX,)
        ).fetchone()
        db.execute("DROP TRIGGER stop_upgrade")
        places.setup(db)
        assert store.index_places("messages") == 1


def test_existing_places_survive_and_old_adsc_reports_are_picked_up_once(tmp_path, monkeypatch):
    path = tmp_path / "messages.db"
    own = message({"basic_report": FIX})
    old = message({"basic_report": FIX}, decoder="dumphfdl")
    with contextlib.closing(Store(path)) as store:
        store.add("air", own, NOW, "acarsdec")
        store.add("sea", {"mmsi": 12, "lat": 46.5, "lon": -7.25}, NOW + 1, "ais")
        row = {
            "time": NOW,
            "station": "hf",
            "kind": "other",
            "ident": None,
            "label": None,
            "data": old,
        }
        store.add_from_box("test", [row], "db", 1, NOW)
        with monkeypatch.context() as mp:
            mp.setattr(places, "position_of", lambda kind, data: data if kind == "ais" else None)
            for table in places.TABLES:
                assert store.index_places(table)
        assert store.search(area=HERE, box=ALL_BOXES)["total"] == 1
        store._db.execute("DELETE FROM store_meta WHERE key = ?", (places.ADSC_INDEX,))
    with contextlib.closing(Store(path)) as store:
        current = store.search(area=HERE, box=ALL_BOXES)
        assert current["total"] == 1 and current["complete_since"] == NOW + 1
        with monkeypatch.context() as mp:
            mp.setattr(places, "position_of", lambda *_: pytest.fail("already indexed"))
            assert store.index_places("messages", rows=1) == 1
    with contextlib.closing(Store(path)) as store:
        for table in places.TABLES:
            assert store.index_places(table, rows=1) == 1
            assert store.index_places(table) == 0
        found = store.search(area=HERE, box=ALL_BOXES)
        assert found["total"] == 3 and "complete_since" not in found
        [track] = trafficmap.build_tracks(store.search(area=HERE, box="test")["items"])["other"]
        assert track["ident"] == "TEST01"
        assert reach3d.received("other", old) is None
