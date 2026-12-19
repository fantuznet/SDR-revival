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
    assert hamlocal.nearby(*station)["total"] == 1
    station[0].rfmap_dir = str(tmp_path)
    assert hamlocal.rfmap_folder(station[0]) == tmp_path
    station[0].rfmap_dir = None
    monkeypatch.delenv("SDRDSP_CONTEXT")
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


def test_hearham_without_import_and_after_moving(station, tmp_path):
    snapshot(tmp_path, [SITE, dict(SITE, name="REMOTE", lat=5), dict(SITE, freq=False)], "hearham")
    snapshot(tmp_path, [POINT], "measurements")
    result = hamlocal.nearby(*station, wspr_calls={"HB9ABC"})
    assert result["total"] == 1 and not result["note"]
    (site,) = result["sites"]
    assert site["source"] == "hearham" and site["heard"] == ["WSPR"]
    assert site["survey"]["floor_db"] == -80.5

    station[1].settings.location = (5, 6)
    (other,) = hamlocal.nearby(*station)["sites"]
    assert other["name"] == "REMOTE" and "survey" not in other


def test_csv_precedence_and_combined_nearest_limit(station, tmp_path):
    snapshot(tmp_path, [dict(SITE, name="hb9abc", mode="DMR", lon=6.100001)])
    snapshot(tmp_path, [SITE, *[dict(SITE, freq=145000000 + i) for i in range(75)]], "hearham")
    result = hamlocal.nearby(*station)
    assert result["total"] == 76 and len(result["sites"]) == 64
    # The manual listing takes precedence for duplicates, even if slightly further away.
    assert all(s["source"] == "hearham" for s in result["sites"])
    snapshot(tmp_path, [SITE, dict(SITE, freq=145700000)], "hearham")
    first, second = hamlocal.nearby(*station)["sites"]
    assert first["source"] == "hearham" and first["freq"] == 145700000
    assert second["name"] == "hb9abc" and second["mode"] == "DMR" and "source" not in second


@pytest.mark.parametrize("broken", ["repeaters", "hearham"])
def test_corrupt_directory_does_not_hide_other_source(station, tmp_path, broken):
    for name in ("repeaters", "hearham"):
        snapshot(tmp_path, [SITE], name)
    (tmp_path / f"{broken}.json").write_text("[")
    result = hamlocal.nearby(*station)
    assert result["total"] == 1 and "Could not read" in result["note"]
    assert (result["sites"][0].get("source") == "hearham") == (broken == "repeaters")


def test_bounded_hearham_and_no_source_spoofing(station, tmp_path, monkeypatch):
    snapshot(tmp_path, [dict(SITE, name="LOCAL", source="hearham")])
    snapshot(tmp_path, [SITE, SITE], "hearham")
    monkeypatch.setattr(hamlocal, "MAX_HEARHAM", 1)
    result = hamlocal.nearby(*station)
    (site,) = result["sites"]
    assert site["name"] == "LOCAL" and "source" not in site
    assert "HearHam" in result["note"]


def test_relative_directory_uses_rf_map_worker_cwd(station, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(tmp_path))
    monkeypatch.setenv("SDRDSP_CONTEXT", "station-data")
    args = station[0]
    args.rfmap_dir = None
    assert hamlocal.rfmap_folder(args) == tmp_path / "station-data" / "rfmap"
    args.rfmap_dir = "my-map"
    assert hamlocal.rfmap_folder(args) == tmp_path / "my-map"
    monkeypatch.setitem(sys.modules, "sdrdsp.context.store", None)
    with pytest.raises(ImportError):
        hamlocal.rfmap_folder(args)
