"""WiFi on the RF map: honest counts, no identities kept, and never "0" for "unknown"."""

import contextlib
import gzip
import io
import json
import math
import re
import urllib.error

import numpy as np
import pytest

from sdrdsp import panel
from sdrdsp.rfmap import cli, model, sources, store, wifi

HEAD = "MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,AltitudeMeters,AccuracyMeters,Type"
LAT, LON = 46.5, 7.0


def wigle(*rows, app=True):
    first = "WigleWifi-1.4,appRelease=2.8,model=x\n" if app else ""
    lines = [
        f"{mac},made-up,[WPA2],2026-12-01 10:00:00,{ch},{rssi},{lat},{lon},500,5,{kind}"
        for mac, ch, rssi, lat, lon, kind in rows
    ]
    return first + "\n".join([HEAD, *lines]) + "\n"


def square(lat, lon, half_m):
    s, w, n, e = store.bbox_around(lat, lon, half_m)
    return [[s, w], [s, e], [n, e], [n, w], [s, w]]


class Reply(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _panel(folder, *argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = panel.main([*argv, "--dir", str(folder)])
    return rc, json.loads(out.getvalue())


# --- reading an export ------------------------------------------------------


def test_a_network_heard_many_times_counts_once_where_it_was_strongest():
    text = wigle(
        ("00:00:5e:00:00:01", 6, -88, 46.500, 7.000, "WIFI"),
        ("00:00:5E:00:00:01", 6, -51, 46.503, 7.004, "WIFI"),
        ("00:00:5e:00:00:01", 6, -70, 46.501, 7.002, "WIFI"),
        ("00:00:5e:00:00:02", 36, -60, 46.503, 7.004, "WIFI"),
        ("00:00:5e:00:00:03", 0, -60, 46.503, 7.004, "BLE"),
        ("00:00:5e:00:00:04", 1, -60, 0, 0, "WIFI"),  # no GPS fix yet
        ("00:00:5e:00:00:05", 1, -60, 99, 7, "WIFI"),
    )
    assert sources.parse_wigle_csv(text) == [(46.503, 7.004), (46.503, 7.004)]


def app_export(*rows):
    """What the app writes today (its ObservationUploader.java): WiGLE CSV 1.6, printed by
    Apache Commons CSV, which quotes commas, quotes, CR and LF, and no other character."""

    def cell(value):
        text = str(value)
        return '"{}"'.format(text.replace('"', '""')) if re.search('[,"\r\n]', text) else text

    head = 'WigleWifi-1.6,appRelease=2.99,"model=made, up",release=15,device=x,display=x,board=x,'
    columns = "MAC,SSID,AuthMode,FirstSeen,Channel,Frequency,RSSI,CurrentLatitude,CurrentLongitude"
    out = [head + "brand=x,star=Sol,body=3,subBody=0", columns + ",AltitudeMeters,AccuracyMeters,RCOIs,MfgrId,Type"]  # fmt: skip
    for mac, name, mhz, kind in rows:
        values = [mac, name, "[WPA3-SAE-CCMP][ESS]", "2026-12-26 11:00:00", 5, mhz, -61, 46.503, 7.004,
                  612.4000244140625, 3.9000000953674316, "", "", kind]  # fmt: skip
        out.append(",".join(map(cell, values)))
    return "\n".join(out) + "\n"


def test_the_export_of_todays_app(tmp_path):
    odd = [
        "plain",
        "",
        'a, "b"',
        "two\nlines",
        "cr\rhere",
        "a\u2028b",
        "a\x85b",
        "a\x0b\x1c\x00b",
        "📡 é",
    ]
    rows = [(f"00:00:5e:00:53:{i:02x}", name, 2437, "WIFI") for i, name in enumerate(odd)]
    others = ("BT", "BLE", "GSM", "WCDMA", "CDMA", "LTE", "NR", "NFC")
    rows += [(f"99901_1234_{i}", "Made-up", "", kind) for i, kind in enumerate(others)]
    path = tmp_path / "WigleWifi_20261226120000.csv.gz"
    path.write_bytes(gzip.compress(app_export(*rows).encode()))
    assert sources.parse_wigle_csv(wifi.read_export(path)) == [(46.503, 7.004)] * len(odd)


def test_a_damaged_export_is_refused_in_words():
    text = (
        app_export(("00:00:5e:00:53:01", "x", 2437, "WIFI"))
        + '00:00:5e:00:53:02,"'
        + "x\n" * 99_999
    )
    with pytest.raises(ValueError, match="damaged"):
        sources.parse_wigle_csv(text)


def test_rows_without_an_address_still_count():
    text = "CurrentLatitude,CurrentLongitude\n46.5,7.0\n46.5,7.0\n"
    assert len(sources.parse_wigle_csv(text)) == 2


def test_wifi_import_shares_the_limit_with_unidentified_rows(monkeypatch):
    monkeypatch.setattr(wifi, "MAX_NETWORKS", 2)
    no_id = ("", 6, -60, LAT, LON, "WIFI")
    first = ("00:00:5e:00:00:01", 6, -80, LAT, LON, "WIFI")
    stronger = ("00:00:5e:00:00:01", 6, -40, LAT + 1, LON, "WIFI")
    other = ("00:00:5e:00:00:02", 6, -50, LAT, LON, "WIFI")
    # A stronger reading of an existing network still fits at capacity.
    assert sources.parse_wigle_csv(wigle(first, no_id, stronger)) == [(LAT + 1, LON), (LAT, LON)]
    for rows in ((first, no_id, other), (first, other, no_id), (no_id, no_id, no_id)):
        with pytest.raises(ValueError, match="more than 2 networks"):
            sources.parse_wigle_csv(wigle(*rows))


def test_an_export_as_the_app_writes_it_is_compressed(tmp_path):
    path = tmp_path / "WigleWifi_20261201.csv.gz"
    path.write_bytes(gzip.compress(wigle(("00:00:5e:00:00:01", 6, -50, LAT, LON, "WIFI")).encode()))
    assert cli.cmd_rfmap(
        type("A", (), dict(action="import", inputs=["wigle", str(path)], dir=str(tmp_path / "c"),
                           replace=False))()
    ) == 0  # fmt: skip
    rows = json.loads((tmp_path / "c" / "rfmap" / "wifi.json").read_text())
    assert rows == [{"lat": 46.5, "lon": 7.0, "count": 1}]
    rc, res = _panel(tmp_path / "p", "rfmap-import", "wigle", str(path))
    assert rc == 0 and res["added"] == 1


def test_a_compressed_file_cannot_unpack_without_limit(tmp_path):
    path = tmp_path / "bomb.csv.gz"
    path.write_bytes(gzip.compress(b"0" * 5_000_000))
    with pytest.raises(ValueError, match="more than 1 MB"):
        wifi.read_export(path, limit=1_000_000)
    path.write_bytes(b"\x1f\x8bnot really gzip")
    with pytest.raises(ValueError, match="damaged"):
        wifi.read_export(path)


def test_importing_again_keeps_the_higher_count(tmp_path):
    def walk(n):
        return wigle(*[(f"00:00:5e:00:01:{i:02x}", 6, -60, LAT, LON, "WIFI") for i in range(n)])

    store.import_text(tmp_path, "wigle", walk(9))
    # A shorter second walk past the same place does not make networks disappear.
    store.import_text(tmp_path, "wigle", walk(4))
    assert [r["count"] for r in json.loads((tmp_path / "wifi.json").read_text())] == [9]
    store.import_text(tmp_path, "wigle", walk(4), replace=True)
    assert [r["count"] for r in json.loads((tmp_path / "wifi.json").read_text())] == [4]


# --- the map ----------------------------------------------------------------


def build(scene, freq=2.45e9, radius=10_000, cells=41):
    return model.build(scene, LAT, LON, freq, radius, cells)


def at(m, lat, lon):
    return np.unravel_index(np.argmin(np.abs(m.lat - lat) + np.abs(m.lon - lon)), m.lat.shape)


def test_nothing_known_is_not_zero():
    m = build(model.Scene())
    assert np.isnan(m.wifi_per_km2).all() and np.isnan(m.wifi_counted).all()
    assert m.inband_dbm.max() <= -199  # and no made-up signal either


def test_land_use_gives_a_typical_density_where_nobody_counted():
    town = {"kind": "residential", "ring": square(LAT, LON, 2000)}
    m = build(model.Scene(areas=[town]))
    here, field = at(m, LAT, LON), at(m, LAT + 0.085, LON)
    assert m.wifi_per_km2[here] == model.WIFI_TYPICAL["residential"]
    assert m.wifi_per_km2[field] <= model.WIFI_TYPICAL["rural"]
    assert np.isnan(m.wifi_counted).all()  # said to be an estimate
    # So 2.4 GHz no longer calls a town as quiet as the fields.
    assert m.score[here] < m.score[field] - 0.2
    # Other bands are not touched by WiFi.
    assert build(model.Scene(areas=[town]), 145e6).inband_dbm.max() <= -199


def test_land_use_says_nothing_outside_the_fetched_area():
    town = {"kind": "residential", "ring": square(LAT, LON, 1000)}
    box = store.bbox_around(LAT, LON, 3000)
    m = build(model.Scene(areas=[town], covered=[box]))
    assert m.wifi_per_km2[at(m, LAT, LON)] > 0
    assert np.isnan(m.wifi_per_km2[at(m, LAT + 0.08, LON)])


def test_a_counted_tile_fills_its_area_and_keeps_its_total():
    # 4 km x 4 km with 1600 networks: 100 per km2 everywhere in it.
    tile = {"lat": LAT, "lon": LON, "count": 1600, "area_km2": 16.0}
    m = build(model.Scene(wifi=[tile]), cells=101)
    inside = ~np.isnan(m.wifi_counted)
    assert inside.sum() * (m.cell_m / 1000) ** 2 == pytest.approx(16, rel=0.1)
    assert m.wifi_per_km2[inside] == pytest.approx(np.full(inside.sum(), 100.0))
    assert np.isnan(m.wifi_per_km2[at(m, LAT + 0.06, LON)])


def test_a_tile_is_spread_over_the_houses_in_it():
    tile = {"lat": LAT, "lon": LON, "count": 5000, "area_km2": 64.0}
    town = {"kind": "residential", "ring": square(LAT, LON, 1000)}
    m = build(model.Scene(wifi=[tile], areas=[town]), cells=101)
    inside = ~np.isnan(m.wifi_counted)
    assert m.wifi_counted[at(m, LAT, LON)] > 10 * m.wifi_counted[at(m, LAT + 0.03, LON)]
    total = m.wifi_counted[inside].sum() * (m.cell_m / 1000) ** 2
    assert total == pytest.approx(5000, rel=0.1)


def test_a_tile_without_networks_is_not_proof_of_silence():
    # Nobody may have walked there: the estimate stays, nothing is "counted".
    tile = {"lat": LAT, "lon": LON, "count": 0, "area_km2": 16.0}
    town = {"kind": "residential", "ring": square(LAT, LON, 2000)}
    m = build(model.Scene(wifi=[tile], areas=[town]))
    assert np.isnan(m.wifi_counted).all()
    assert m.wifi_per_km2[at(m, LAT, LON)] == model.WIFI_TYPICAL["residential"]


def test_counted_points_raise_the_estimate_but_never_lower_it():
    town = {"kind": "residential", "ring": square(LAT, LON, 2000)}
    km2 = (2 * 10_000 / 40 / 1000) ** 2
    few = {"lat": LAT, "lon": LON, "count": 5}
    m = build(model.Scene(wifi=[few], areas=[town]))
    here = at(m, LAT, LON)
    assert m.wifi_counted[here] == pytest.approx(5 / km2)
    assert m.wifi_per_km2[here] == model.WIFI_TYPICAL["residential"]
    many = build(model.Scene(wifi=[{**few, "count": 2000}], areas=[town]))
    assert many.wifi_per_km2[here] == pytest.approx(2000 / km2)
    # A point inside a counted tile is part of its total, not added to it.
    both = build(model.Scene(wifi=[few, {"lat": LAT, "lon": LON, "count": 1600, "area_km2": 16.0}]))
    assert both.wifi_per_km2[here] == pytest.approx(100, rel=0.2)


def test_the_panel_says_what_was_counted_and_what_is_estimated(tmp_path):
    argv = ["rfmap", "--lat", "46.5", "--lon", "7.0", "--freq", "2450M", "--cells", "21"]
    area = {"elements": [
        {"type": "way", "id": 1, "tags": {"landuse": "residential"},
         "geometry": [{"lat": a, "lon": b} for a, b in square(LAT, LON, 1500)]}]}  # fmt: skip
    _, m = _panel(tmp_path, *argv)
    assert m["wifi"]["basis"] == "none"
    assert all(v is None for row in m["layers"]["wifi_per_km2"] for v in row)
    store.fetch_area(tmp_path, LAT, LON, 15_000, lambda box: area)
    _, m = _panel(tmp_path, *argv)
    assert m["wifi"] == {"basis": "estimated", "cells": 0, "networks": 0, "tiles": 0}
    assert m["layers"]["wifi_per_km2"][10][10] > 100
    store.add_wifi_count(tmp_path, LAT, LON, 7)
    _, m = _panel(tmp_path, *argv)
    assert m["wifi"] == {"basis": "both", "cells": 1, "networks": 7, "tiles": 0}
    assert m["layers"]["wifi_counted"][10][10] > 0


# --- this box's own card ----------------------------------------------------


def test_one_count_at_a_place_keeps_the_highest(tmp_path):
    assert store.add_wifi_count(tmp_path, 46.50012, 7.0, 12)["count"] == 12
    assert store.add_wifi_count(tmp_path, 46.50008, 7.0, 8)["count"] == 12
    assert store.add_wifi_count(tmp_path, 46.50008, 7.0, 15)["count"] == 15
    rows = json.loads((tmp_path / "wifi.json").read_text())
    assert rows == [{"lat": 46.5, "lon": 7.0, "count": 15}]
    for bad in ((91, 7, 1), (46, 7, -1), (46, 7, 100_000), (float("nan"), 7, 1)):
        with pytest.raises(ValueError):
            store.add_wifi_count(tmp_path, *bad)
    rc, res = _panel(tmp_path, "rfmap-wifi-count", "--lat", "46.5", "--lon", "7.0", "--count", "31")
    assert rc == 0 and res["wifi_count"]["count"] == 31


# --- WiGLE ------------------------------------------------------------------


def answer(total=42, **more):
    return Reply(json.dumps({"success": True, "totalResults": total, **more}).encode())


def test_tiles_are_asked_from_the_centre_out():
    asked = []

    def opener(req, timeout=0):
        asked.append(req.full_url)
        return answer()

    got = sources.wigle_counts((46.4, 6.9, 46.6, 7.1), 3, "me", "secret", opener)
    assert len(got) == 9 and got[0]["lat"] == pytest.approx(46.5)
    assert "secret" not in "".join(asked)


@pytest.mark.parametrize(
    ("reply", "says"),
    [
        (lambda: urllib.error.HTTPError("u", 401, "no", {}, None), "API name or token"),
        (lambda: urllib.error.HTTPError("u", 429, "no", {}, None), "limit"),
        (lambda: urllib.error.HTTPError("u", 500, "no", {}, None), "500"),
        (lambda: urllib.error.URLError("offline"), "reach WiGLE"),
        (lambda: Reply(b'{"success": false, "message": "too many queries today"}'), "limit"),
        (lambda: Reply(b'{"success": false, "message": "x"}'), "refused"),
        (lambda: Reply(b'{"success": true}'), "unexpected"),
        (lambda: Reply(b"<html>"), "unexpected"),
    ],
)
def test_a_refusal_keeps_the_tiles_already_counted(reply, says):
    calls = []

    def opener(req, timeout=0):
        calls.append(1)
        if len(calls) < 3:
            return answer(7)
        r = reply()
        if isinstance(r, Exception):
            raise r
        return r

    with pytest.raises(sources.WigleError, match=says) as err:
        sources.wigle_counts((46.4, 6.9, 46.6, 7.1), 2, "me", "secret", opener)
    assert [t["count"] for t in err.value.tiles] == [7, 7]
    assert "secret" not in str(err.value)


def test_a_second_run_asks_only_for_the_missing_tiles(tmp_path):
    asked = []

    def limited(req, timeout=0):
        asked.append(req.full_url)
        if len(asked) == 3:
            raise urllib.error.HTTPError(req.full_url, 429, "no", {}, None)
        return answer(5)

    first = store.fetch_wigle(tmp_path, LAT, LON, 5000, 2, "me", "t", limited, now=0.0)
    assert first["tiles"] == 2 and first["wanted"] == 4 and "limit" in first["error"]
    second = store.fetch_wigle(tmp_path, LAT, LON, 5000, 2, "me", "t", limited, now=86400.0)
    assert second["tiles"] == 4 and second["error"] is None and len(asked) == 5
    # After a month the counts are asked again.
    store.fetch_wigle(tmp_path, LAT, LON, 5000, 2, "me", "t", limited, now=40 * 86400.0)
    assert len(asked) == 9
    rows = json.loads((tmp_path / "wifi_tiles.json").read_text())
    assert len(rows) == 4 and all("netid" not in r and "ssid" not in r for r in rows)
    assert store.summary(tmp_path)["imports"] == {"wifi_tiles": 4}
    assert store.remove(tmp_path, "wifi_tiles") and store.summary(tmp_path)["imports"] == {}


def test_own_walks_survive_a_wigle_download(tmp_path):
    store.add_wifi_count(tmp_path, LAT, LON, 12)
    store.fetch_wigle(tmp_path, LAT, LON, 5000, 1, "me", "t", lambda r, timeout=0: answer(900))
    sc = cli.load_scene(tmp_path)
    assert sorted(w["count"] for w in sc.wifi) == [12, 900]


def test_panel_takes_the_token_from_the_environment_only(tmp_path, monkeypatch):
    where = ["--lat", "46.5", "--lon", "7.0", "--radius", "5k", "--tiles", "1"]
    monkeypatch.delenv("WIGLE_API_NAME", raising=False)
    monkeypatch.delenv("WIGLE_API_TOKEN", raising=False)
    rc, res = _panel(tmp_path, "rfmap-wigle", *where)
    assert rc != 0 and "API name" in res["error"]
    monkeypatch.setenv("WIGLE_API_NAME", "me")
    monkeypatch.setenv("WIGLE_API_TOKEN", "secret")
    monkeypatch.setattr(sources.urllib.request, "urlopen", lambda r, timeout=0: answer(640))
    rc, res = _panel(tmp_path, "rfmap-wigle", *where)
    assert rc == 0 and res["wigle"]["networks"] == 640 and res["imports"] == {"wifi_tiles": 1}
    assert "secret" not in json.dumps(res) + "".join(
        p.read_text() for p in tmp_path.rglob("*.json")
    )


def test_old_tile_files_still_fill_their_area(tmp_path):
    # wigle-api used to write its tiles over wifi.json.
    (tmp_path / "wifi.json").write_text(
        json.dumps([{"lat": LAT, "lon": LON, "count": 1600, "area_km2": 16.0}])
    )
    m = build(cli.load_scene(tmp_path), cells=41)
    assert m.wifi_per_km2[at(m, LAT + 0.01, LON)] == pytest.approx(100)
    assert math.isfinite(m.wifi_per_km2[at(m, LAT, LON)])


def test_a_slow_wigle_keeps_what_it_has_before_the_dashboard_gives_up():
    clock = [0.0]

    def slow(req, timeout=0):
        clock[0] += 25
        return answer(3)

    with pytest.raises(sources.WigleError, match="slowly") as err:
        sources.wigle_counts(
            (46.4, 6.9, 46.6, 7.1), 5, "me", "secret", slow, clock=lambda: clock[0]
        )
    assert 1 < len(err.value.tiles) < 25 and clock[0] <= 280
