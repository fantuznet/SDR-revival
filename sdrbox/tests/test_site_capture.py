"""tools/site_capture.py: real receptions for the website, without the address."""

import importlib.util
import json
import math
import random
import sqlite3
import sys
from pathlib import Path

import pytest

from sdrbox.reach3d import Place, received
from sdrbox.reception import History

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("site_capture", ROOT / "tools" / "site_capture.py")
site_capture = importlib.util.module_from_spec(spec)
sys.modules["site_capture"] = site_capture
spec.loader.exec_module(site_capture)

PLACE = "Geneva, right bank"
HOME = (46.2217, 6.1123)  # made up: a point in the middle of the district
DAY = 20_800


def flights(home=HOME, count=900, seed=3):
    """Aircraft all round, most of them high; some low and near."""
    rng = random.Random(seed)
    for i in range(count):
        km, az = rng.uniform(3, 260), rng.uniform(0, 2 * math.pi)
        yield {
            "hex": f"4b{i % 60:04x}",
            "flight": f"SWR{i % 60}",
            "lat": home[0] + km * math.cos(az) / 111.2,
            "lon": home[1] + km * math.sin(az) / 77.0,
            "alt_baro": rng.choice([1500, 12_000, 31_000, 36_000, 38_000]),
            "rssi": -20.0,
        }


@pytest.fixture
def messages(tmp_path):
    path = tmp_path / "messages.db"
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY, ts REAL, station TEXT, kind TEXT,"
        " ident TEXT, label TEXT, text TEXT, data TEXT)"
    )
    rows = [
        ((DAY + i % 4) * 86400.0 + i, "adsb", "adsb", d["hex"], d["flight"], "", json.dumps(d))
        for i, d in enumerate(f for seed in range(12) for f in flights(seed=seed))
    ]
    rows.append((DAY * 86400.0, "aprs", "aprs", "N0CALL", "", "", '{"lat": 46.3, "lon": 6.2}'))
    rows.append((DAY * 86400.0, "adsb", "adsb", "4b0001", "", "", "not json"))
    db.executemany(
        "INSERT INTO messages (ts, station, kind, ident, label, text, data)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    db.commit()
    db.close()
    return path


@pytest.fixture
def stations(tmp_path):
    path = tmp_path / "stations.yaml"
    path.write_text(
        f"location: {{lat: {HOME[0]}, lon: {HOME[1]}}}\ndevices: {{}}\nstations: {{}}\n"
    )
    return path


def made(messages, stations, tmp_path):
    out = tmp_path / "coverage.json"
    before = messages.read_bytes()
    args = ["--messages", str(messages), "--stations", str(stations)]
    assert site_capture.main([*args, "--radio", "Airspy R2", "--out", str(out)]) == 0
    assert messages.read_bytes() == before
    return out


def test_the_file_holds_squares_and_nothing_else(messages, stations, tmp_path, capsys):
    out = made(messages, stations, tmp_path)
    doc = json.loads(out.read_text())
    assert set(doc) == site_capture.KEYS
    assert doc["days"] == 4 and doc["month"] == "2026-12"
    text = out.read_text() + capsys.readouterr().out
    for secret in (str(HOME[0]), str(HOME[1]), "4b00", "SWR", "N0CALL", "adsb", "rssi"):
        assert secret not in text, secret
    for la, lo, layer, step in doc["squares"]:
        assert layer >= 3  # nothing low
        assert step >= 0
        spot = tuple(doc["spot"])
        assert site_capture.distance_km(spot, site_capture.middle_of([la, lo])) >= 25
    assert site_capture.main(["--check", str(out)]) == 0


def test_the_spot_is_in_its_district_and_away_from_the_antenna():
    rng = random.Random(1)
    spots = [tuple(site_capture.draw_spot(PLACE, HOME, rng)) for _ in range(300)]
    assert len(set(spots)) > 100
    for spot in spots:
        assert site_capture.inside(spot, site_capture.SPOTS[PLACE])
        assert site_capture.distance_km(spot, HOME) >= site_capture.AWAY_KM
    with pytest.raises(site_capture.CaptureError, match="not in the region") as err:
        site_capture.draw_spot(PLACE, (47.006, 8.005), rng)
    assert "47" not in str(err.value) and "km" not in str(err.value)


def test_a_square_needs_three_aircraft():
    heard = [(47.0 + i / 10, 7.0, 11_000.0, 50, 0b11, DAY) for i in range(60)]
    with pytest.raises(site_capture.CaptureError, match="too little"):
        site_capture.make(heard, HOME, PLACE, "Airspy R2", random.Random(1))
    heard = [(45.0 + i / 40, 7.0 + i % 3, 11_000.0, 50, 0b111, DAY) for i in range(200)]
    doc = site_capture.make(heard, HOME, PLACE, "Airspy R2", random.Random(1))
    assert {s[3] for s in doc["squares"]} <= {3, 4, 5}


def test_the_reception_summary_gives_the_same_kind_of_file(tmp_path):
    path = tmp_path / "reception.db"
    hist = History(path)
    sid = hist.add_setup(0.0, "First setup", HOME)
    place = Place(HOME, 400.0, {}, lambda device: 5.0)
    for seed in range(12):
        for d in flights(seed=seed):
            r = received("adsb", d)
            got = r and place.cell(r, "adsb", "airspy", d["hex"], DAY * 86400.0 + seed, None)
            if got:
                key, values = got
                hist.add({sid: {(DAY + seed % 3, *key): values}})
    hist.close()
    out = tmp_path / "coverage.json"
    args = ["--reception", str(path), "--radio", "Airspy R2", "--out", str(out)]
    # A cell of the summary seldom holds three of these few aircraft: the
    # squares add the days and the cells up.
    assert site_capture.main(args) == 0
    assert site_capture.check(json.loads(out.read_text()))["days"] == 3


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda d: d.update(home=[46.2, 6.1]), "unknown"),
        (lambda d: d.update(spot=[46.22173, 6.11231]), "spot"),
        (lambda d: d.update(spot=[46.19, 6.15]), "outside"),
        (lambda d: d.update(receptions=123_456), "rounded"),
        (lambda d: d.update(radio="airspy:a74068c82f531693"), "radio"),
        (lambda d: d["squares"].append([462, 40, 10, 3]), "distance"),
        (lambda d: d["squares"].append([475, 46, 0, 3]), "height"),
        (lambda d: d["squares"].append([475.21, 46, 5, 3]), "square"),
        (lambda d: d["squares"].append([475, 46, 5, 3, "SWR12"]), "square"),
    ],
)
def test_anything_else_is_refused(messages, stations, tmp_path, change, why):
    doc = json.loads(made(messages, stations, tmp_path).read_text())
    change(doc)
    with pytest.raises(site_capture.CaptureError, match=why):
        site_capture.check(doc)


def test_the_published_file_is_fit_to_publish():
    path = ROOT / "site" / "captures" / "coverage.json"
    if not path.exists():
        pytest.skip("no real coverage on the website yet")
    site_capture.check(json.loads(path.read_text()))
