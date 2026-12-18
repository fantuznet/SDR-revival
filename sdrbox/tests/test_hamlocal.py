"""Local HAM matches use real station coordinates and independent evidence."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sdrbox.store import Store

from sdrbox import hamlocal

NOW = 1_800_000_000.0
SITE = dict(name="HB9ABC", freq=145625000, mode="FM", lat=46.1, lon=6.1)
POINT = dict(lat=46, lon=6, source="box", freq=145625000, floor_db=-80.5, time=NOW - 300)


def snapshot(folder, rows, name="repeaters"):
    (folder / f"{name}.json").write_text(json.dumps(rows))


@pytest.fixture
def station(tmp_path):
    db = Store(":memory:")
    args = SimpleNamespace(rfmap_dir=str(tmp_path))
    manager = SimpleNamespace(
        settings=SimpleNamespace(location=(46, 6), demo=False), message_store=db
    )
    yield args, manager, NOW
    db.close()


def test_nearest_across_date_line_and_bounds(station, tmp_path):
    station[1].settings.location = (0, 179.9)
    snapshot(
        tmp_path,
        [
            dict(SITE, lon=-179.9, lat=0),
            dict(SITE, lon=-179, lat=0),  # outside 100 km
            dict(SITE, lon=180.1, lat=0),  # invalid despite radius
            dict(SITE, lon=-179.95, lat=0, freq=True),
            *[dict(SITE, lat=i / 100, lon=179.9) for i in reversed(range(25, 90))],
        ],
    )
    result = hamlocal.nearby(*station)
    assert result["total"] == 66
    sites = result["sites"]
    assert len(sites) == 64
    assert sites[0] == dict(
        name="HB9ABC", freq=145625000, mode="FM", km=22.24, bearing=90, heard=[]
    )
    assert sites[-1]["km"] < 100
    assert sites == sorted(sites, key=lambda s: s["km"])


def test_local_heard_calls(station, tmp_path):
    db = station[1].message_store
    snapshot(
        tmp_path, [dict(SITE, name=name) for name in ["Hb9Abc", "F1ABC", "W1XXX", "K1ZZ", "Tower"]]
    )
    for src, age in [
        ("hb9abc-15", 15),
        ("F1ABC-16", 20),
        ("F1ABC/P", 20),
        ("W1XXX-1", 86401),
        ("K1ZZ", -5),
    ]:
        db.add("aprs", {"src": src, "info": "test"}, NOW - age, "direwolf")
    db.add("aprs", {"src": "W1XXX", "simulated": True}, NOW, "direwolf")
    db.add("aprs", {"src": "K1ZZ"}, NOW, "direwolf", run_id=3)
    sites = hamlocal.nearby(*station, wspr_calls={"HB9ABC", "F1ABC/M", "TOWER"})["sites"]
    heard = {s["name"]: s["heard"] for s in sites}
    assert heard == {"Hb9Abc": ["APRS", "WSPR"], "F1ABC": [], "W1XXX": [], "K1ZZ": [], "Tower": []}


def test_aprs_limit(station, tmp_path, monkeypatch):
    snapshot(tmp_path, [SITE])
    monkeypatch.setattr(hamlocal, "MAX_APRS", 1)
    db = station[1].message_store
    db.add("aprs", {"src": "HB9ABC"}, NOW - 10, "direwolf")
    db.add("aprs", {"src": "K1ABC"}, NOW, "direwolf")
    result = hamlocal.nearby(*station)
    assert "latest 1" in result["note"]
    assert not result["sites"][0]["heard"]


def test_latest_real_survey_same_centre_only(station, tmp_path):
    snapshot(tmp_path, [SITE, dict(SITE, name="F1ABC", freq=145675000)])
    bad = [
        dict(simulated=True),
        dict(source="import"),
        dict(freq=145625001),
        dict(lat=48),
        dict(floor_db=float("nan")),
        dict(time=NOW + 30),
    ]
    snapshot(
        tmp_path,
        [
            POINT,
            dict(POINT, time=NOW - 400),
            *[dict({**POINT, "time": NOW}, **override) for override in bad],
            {k: v for k, v in POINT.items() if k != "time"},
        ],
        "measurements",
    )
    other, site = hamlocal.nearby(*station)["sites"]
    assert site["heard"] == []
    assert site["survey"] == {"time": NOW - 300, "floor_db": -80.5}
    assert "survey" not in other
    station[1].settings.demo = True
    result = hamlocal.nearby(*station, wspr_calls={"HB9ABC"})
    assert "Simulation" in result["note"]
    assert all(not s["heard"] and "survey" not in s for s in result["sites"])


def test_no_location_or_optional_module(station, tmp_path, monkeypatch):
    assert "Import" in hamlocal.nearby(*station)["note"]
    station[0].rfmap_dir = None
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    monkeypatch.setenv("SDRDSP_CONTEXT", str(tmp_path))
    (tmp_path / "rfmap").mkdir()
    snapshot(tmp_path / "rfmap", [SITE])
    result = hamlocal.nearby(*station)
    assert result["total"] == 1 and result["note"] == ""
    monkeypatch.setitem(sys.modules, "sdrdsp.context.store", None)
    assert "sdrdsp" in hamlocal.nearby(*station)["note"]
    station[1].settings.location = None
    assert "position" in hamlocal.nearby(*station)["note"]


def test_damaged_and_oversized_snapshots(station, tmp_path, monkeypatch):
    snapshot(tmp_path, [SITE])
    (tmp_path / "measurements.json").write_text("{")
    result = hamlocal.nearby(*station)
    assert result["total"] == 1 and "survey unavailable" in result["note"]
    monkeypatch.setattr(hamlocal, "MAX_DIRECTORY_BYTES", 10)
    assert "Could not read" in hamlocal.nearby(*station)["note"]


def test_symlink_outside_snapshot_folder(station, tmp_path):
    folder = tmp_path / "rfmap"
    folder.mkdir()
    station[0].rfmap_dir = str(folder)
    snapshot(tmp_path, [SITE])
    try:
        (folder / "repeaters.json").symlink_to(tmp_path / "repeaters.json")
    except OSError:
        pytest.skip("symlinks unavailable")
    assert hamlocal.nearby(*station)["total"] == 0
