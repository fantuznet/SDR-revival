"""RF map store: areas got once on demand and kept, imports merged, coverage."""

import json
from pathlib import Path

import pytest

from sdrdsp import panel
from sdrdsp.rfmap import cli, store

FIX = Path(__file__).resolve().parent / "fixtures" / "rfmap"


def box(lat, lon, r):
    return dict(
        zip(("south", "west", "north", "east"), store.bbox_around(lat, lon, r), strict=True)
    )


def overpass():
    return json.loads((FIX / "overpass.json").read_text())


def test_fetch_keeps_one_area_with_its_box(tmp_path):
    asked = []

    def fetcher(box):
        asked.append(box)
        return overpass()

    meta = store.fetch_area(tmp_path, 46.5, 7.0, 15_000, fetcher, now=1000.0)
    assert asked and asked[0] == pytest.approx(store.bbox_around(46.5, 7.0, 15_000))
    assert meta["id"] == "46.500n_7.000e_15km" and meta["counts"]["emitters"] == 6
    assert (tmp_path / "areas" / "46.500n_7.000e_15km.json").is_file()
    kept = store.areas(tmp_path)
    assert [a["id"] for a in kept] == [meta["id"]]
    # Too big a radius is clamped to what Overpass answers; nonsense refused.
    big = store.fetch_area(tmp_path, 10.0, -20.0, 500_000, fetcher)
    assert big["radius_m"] == store.MAX_RADIUS_M and big["id"].endswith("w_40km")
    with pytest.raises(ValueError):
        store.fetch_area(tmp_path, 95, 0, 1000, fetcher)
    with pytest.raises(ValueError):
        store.fetch_area(tmp_path, 46, 7, 1000, lambda box: {"remark": "timeout"})


def test_coverage_and_scene_use_only_overlapping_areas(tmp_path):
    store.fetch_area(tmp_path, 46.5, 7.0, 15_000, lambda b: overpass(), now=0.0)
    inside = box(46.5, 7.0, 10_000)
    cov = store.coverage(tmp_path, inside, now=86400 * 100)
    assert cov["fraction"] == 1.0 and cov["age_days"] == 100.0 and cov["stale"]
    half = box(46.5, 7.2, 15_000)
    assert 0.2 < store.coverage(tmp_path, half)["fraction"] < 0.8
    far = {"south": 10, "west": 10, "north": 11, "east": 11}
    assert store.coverage(tmp_path, far) == {
        "fraction": 0.0,
        "areas": [],
        "age_days": None,
        "stale": False,
    }
    assert cli.load_scene(tmp_path, far).lines == []
    assert len(cli.load_scene(tmp_path, inside).lines) == 4


def test_neighbouring_areas_share_elements_once(tmp_path):
    store.fetch_area(tmp_path, 46.5, 7.0, 15_000, lambda b: overpass())
    store.fetch_area(tmp_path, 46.52, 7.02, 15_000, lambda b: overpass())
    assert len(store.areas(tmp_path)) == 2
    assert len(store.overpass_elements(tmp_path)["elements"]) == len(overpass()["elements"])


def test_older_single_file_still_counts(tmp_path):
    (tmp_path / "overpass.json").write_text(json.dumps(overpass()))
    (old,) = store.areas(tmp_path)
    assert old["id"] == "overpass" and old["south"] == pytest.approx(46.4)
    assert len(cli.load_scene(tmp_path).areas) == 3
    assert store.remove(tmp_path, "overpass") and store.areas(tmp_path) == []


def test_imports_add_up_and_can_replace(tmp_path):
    text = (FIX / "transmitters.csv").read_text()
    first = store.import_text(tmp_path, "transmitters", text)
    assert first["added"] == first["total"] == 3
    # The same file again adds nothing new; a different one adds to it.
    assert store.import_text(tmp_path, "transmitters", text)["total"] == 3
    extra = "name,lat,lon,freq_mhz,erp_kw,kind\nother,46.6,7.1,99.0,1,fm\n"
    assert store.import_text(tmp_path, "transmitters", extra)["total"] == 4
    assert store.import_text(tmp_path, "transmitters", extra, replace=True)["total"] == 1
    wifi = store.import_text(tmp_path, "wigle", (FIX / "wigle.csv").read_text())
    assert wifi["file"] == "wifi.json"
    assert all(
        set(r) == {"lat", "lon", "count"} for r in json.loads((tmp_path / "wifi.json").read_text())
    )
    area = store.import_text(tmp_path, "overpass", json.dumps(overpass()))
    assert area["file"].startswith("areas/import_") and area["added"] > 0
    assert store.summary(tmp_path)["imports"] == {"transmitters": 1, "wifi": wifi["total"]}
    with pytest.raises(ValueError, match="import type"):
        store.import_text(tmp_path, "nope", "")
    with pytest.raises(ValueError, match="not"):
        store.import_text(tmp_path, "overpass", "<html>")
    with pytest.raises(ValueError, match="no transmitters"):
        store.import_text(tmp_path, "transmitters", "a,b\n1,2\n")
    with pytest.raises(ValueError, match="nothing the RF map uses"):
        store.import_text(
            tmp_path,
            "overpass",
            json.dumps({"elements": [{"type": "node", "id": 1, "lat": 1, "lon": 1}]}),
        )
    assert store.remove(tmp_path, "transmitters") and not store.remove(tmp_path, "transmitters")
    with pytest.raises(ValueError):
        store.remove(tmp_path, "../../etc")


def _panel(tmp_path, *argv):
    import contextlib
    import io

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = panel.main([*argv, "--dir", str(tmp_path)])
    return rc, json.loads(out.getvalue())


def test_panel_map_says_what_data_is_missing(tmp_path, monkeypatch):
    rc, m = _panel(
        tmp_path, "rfmap", "--lat", "46.5", "--lon", "7.0", "--radius", "10k", "--cells", "21"
    )
    # Nothing made up: no data means no map, said so.
    assert rc == 0 and m["source"] == "none" and m["needs_data"] and m["sites"] == []
    assert m["data"]["fraction"] == 0.0 and "Nothing known" in m["note"]
    store.fetch_area(tmp_path, 46.5, 7.2, 15_000, lambda b: overpass())
    rc, m = _panel(
        tmp_path, "rfmap", "--lat", "46.5", "--lon", "7.0", "--radius", "15k", "--cells", "21"
    )
    assert m["source"] == "store" and not m["needs_data"] and "covers" in m["note"]
    rc, m = _panel(tmp_path, "rfmap", "--cells", "21")
    assert m["source"] == "none" and "No position" in m["note"] and m["data"] is None
    rc, m = _panel(tmp_path, "rfmap", "--cells", "21", "--demo")
    assert m["source"] == "demo" and len(m["sites"]) == 5  # the made-up town on purpose
    # The data panel: coverage, the query for an offline box, get and forget.
    rc, d = _panel(tmp_path, "rfmap-data", "--lat", "46.5", "--lon", "7.2")
    assert rc == 0 and d["coverage"]["fraction"] == 1.0 and len(d["areas"]) == 1
    rc, q = _panel(tmp_path, "rfmap-query", "--lat", "46.5", "--lon", "7.0", "--radius", "5k")
    assert "[out:json]" in q["query"] and "power" in q["query"]
    rc, e = _panel(tmp_path, "rfmap-fetch")
    assert rc != 0 and "position" in e["error"]
    monkeypatch.setattr(store.sources, "fetch_overpass", lambda box: overpass())
    rc, f = _panel(tmp_path, "rfmap-fetch", "--lat", "46.5", "--lon", "7.0", "--radius", "5k")
    assert rc == 0 and f["fetched"]["radius_m"] == 5000 and len(f["areas"]) == 2

    def offline(box):
        raise OSError("Network is unreachable")

    monkeypatch.setattr(store.sources, "fetch_overpass", offline)
    rc, e = _panel(tmp_path, "rfmap-fetch", "--lat", "46.5", "--lon", "7.0")
    assert rc != 0 and "online" in e["error"]
    rc, g = _panel(tmp_path, "rfmap-forget", f["fetched"]["id"])
    assert g["removed"] and len(g["areas"]) == 1
    csv = tmp_path / "t.csv"
    csv.write_text((FIX / "transmitters.csv").read_text())
    rc, i = _panel(tmp_path, "rfmap-import", "transmitters", str(csv))
    assert rc == 0 and i["added"] == 3 and i["imports"]["transmitters"] == 3
    rc, e = _panel(tmp_path, "rfmap-import", "wigle", str(csv))
    assert rc != 0 and "no wigle records" in e["error"]


def test_what_is_kept_survives_a_file_that_could_not_be_read(monkeypatch, tmp_path):
    """The dashboard writes it while a command reads it, on Windows. It counted as empty,
    and the new measurement was written back alone."""
    from sdrdsp import boxpaths

    def point(n):
        return {"lat": 46.2, "lon": 6.1 + n / 100, "freq": 100e6, "floor_db": -90.0, "time": n}

    store.add_points(tmp_path, [point(1)])
    real, left = Path.read_text, [0]

    def busy(self, *args, **kwargs):
        if self.name == "measurements.json" and left[0]:
            left[0] -= 1
            raise PermissionError(13, "in use")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", busy)
    left[0] = 3
    monkeypatch.setattr(boxpaths, "WINDOWS", False)
    with pytest.raises(PermissionError):  # better than to go on without the first
        store.add_points(tmp_path, [point(2)])
    monkeypatch.setattr(boxpaths, "WINDOWS", True)
    assert store.add_points(tmp_path, [point(2)]) == 2
    (tmp_path / "measurements.json").write_text('[{"lat"')
    assert store.add_points(tmp_path, [point(3)]) == 1
    assert (tmp_path / "measurements.json.broken").read_text() == '[{"lat"'
