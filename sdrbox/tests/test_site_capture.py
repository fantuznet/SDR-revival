"""tools/site_capture.py: real receptions for the website, without the address."""

import importlib.util
import json
import math
import random
import sqlite3
import sys
from pathlib import Path

import pytest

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
        ((DAY + i % 4) * 86400.0 + i, name, "adsb", d["hex"], d["flight"], "", json.dumps(d))
        for name, seeds in (("adsb", range(12)), ("adsb-blade", range(20, 25)))
        for i, d in enumerate(f for seed in seeds for f in flights(seed=seed))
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
        f"location: {{lat: {HOME[0]}, lon: {HOME[1]}}}\ndevices: {{}}\nstations: {{}}\n",
        encoding="utf-8",
    )
    return path


def made(messages, stations, tmp_path):
    out = tmp_path / "coverage.json"
    before = messages.read_bytes()
    args = ["coverage", "--messages", str(messages), "--stations", str(stations)]
    heard = ["--heard", "RTL-SDR=adsb,other", "--heard", "bladeRF x115=adsb-blade"]
    assert site_capture.main([*args, *heard, "--out", str(out)]) == 0
    assert messages.read_bytes() == before
    return out


def test_the_file_holds_squares_and_nothing_else(messages, stations, tmp_path, capsys):
    out = made(messages, stations, tmp_path)
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert set(doc) == site_capture.COVERAGE
    assert [c["radio"] for c in doc["captures"]] == ["RTL-SDR", "bladeRF x115"]
    rtl, blade = doc["captures"]
    assert rtl["days"] == 4 and rtl["month"] == "2026-12"
    assert rtl["receptions"] > blade["receptions"]
    text = out.read_text(encoding="utf-8") + capsys.readouterr().out
    for secret in (str(HOME[0]), str(HOME[1]), "4b00", "SWR", "N0CALL", "adsb", "rssi"):
        assert secret not in text, secret
    for la, lo, layer, step in rtl["squares"] + blade["squares"]:
        assert layer >= 3  # nothing low
        assert step >= 0
        spot = tuple(doc["spot"])
        assert site_capture.distance_km(spot, site_capture.middle_of([la, lo])) >= 25
    assert site_capture.main(["check", str(out)]) == 0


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


def test_a_square_needs_two_aircraft():
    spot = [46.224, 6.12]
    alone = [(47.0 + i / 10, 7.0, 11_000.0, "a", DAY) for i in range(60)]
    with pytest.raises(site_capture.CaptureError, match="too little"):
        site_capture.capture(alone * 50, spot, "Airspy R2")
    pairs = [
        (45.0 + i / 40, 7.0 + i % 3, 11_000.0, who, DAY) for i in range(200) for who in "ab" * 5
    ]
    got = site_capture.capture(pairs, spot, "Airspy R2")
    assert {s[3] for s in got["squares"]} <= {2, 3}


def step(label, floor, usable=True, **more):
    return {"label": label, "floor_dbfs_hz": floor, "usable": usable, "peak_dbfs": -20.0, **more}


def test_gain_sweeps_lose_the_serial_number(tmp_path, capsys):
    sweep = [step(f"{g} dB", -130.0 + g / 2, g < 40) for g in range(0, 50, 5)]
    tuned = {"steps": sweep, "label": "35 dB", "tuned_at": DAY * 86400.0}
    tuning = {
        "policy": {},
        "radios": {
            "airspy:a74068c82f531693": {
                "bands": {
                    "2m": tuned | {"traffic": {"15 dB": {}}},
                    "70cm|xb200": tuned,
                    "~300M": tuned,
                    "hf|up120M": tuned,
                    "fm": tuned | {"steps": sweep[:2]},
                }
            },
            "sdrplay:123": {"bands": {"2m": {"steps": sweep}}},
        },
        "applied": {"adsb": {"label": "15 dB"}},
    }
    source, out = tmp_path / "tuning.json", tmp_path / "gain.json"
    source.write_text(json.dumps(tuning), encoding="utf-8")
    assert site_capture.main(["gain", "--tuning", str(source), "--out", str(out)]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert [(t["radio"], t["band"], t["through"], len(t["steps"])) for t in doc["tunes"]] == [
        ("Airspy R2", "2m", "", 10),
        ("Airspy R2", "70cm", "xb200", 10),
    ]
    assert doc["tunes"][0]["steps"][0] == ["0 dB", -130.0, True]
    assert "a740" not in out.read_text(encoding="utf-8") + capsys.readouterr().out
    doc["tunes"][0]["steps"][0][0] = "a74068c82f531693"
    with pytest.raises(site_capture.CaptureError, match="name"):
        site_capture.check(doc)


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda d: d.update(home=[46.2, 6.1]), "unknown"),
        (lambda d: d.update(spot=[46.22173, 6.11231]), "spot"),
        (lambda d: d.update(spot=[46.19, 6.15]), "outside"),
        (lambda d: d["captures"][0].update(receptions=123_456), "rounded"),
        (lambda d: d["captures"][0].update(radio="airspy:a74068c82f531693"), "radio"),
        (lambda d: d["captures"][0].update(seen="12:31"), "unknown"),
        (lambda d: d["captures"][1]["squares"].append([462, 40, 10, 3]), "distance"),
        (lambda d: d["captures"][1]["squares"].append([475, 46, 0, 3]), "height"),
        (lambda d: d["captures"][1]["squares"].append([475.21, 46, 5, 3]), "square"),
        (lambda d: d["captures"][1]["squares"].append([475, 46, 5, 3, "SWR12"]), "square"),
    ],
)
def test_anything_else_is_refused(messages, stations, tmp_path, change, why):
    doc = json.loads(made(messages, stations, tmp_path).read_text(encoding="utf-8"))
    change(doc)
    with pytest.raises(site_capture.CaptureError, match=why):
        site_capture.check(doc)


def test_the_published_files_are_fit_to_publish():
    files = sorted((ROOT / "site" / "captures").glob("*"))
    if not files:
        pytest.skip("no real captures on the website yet")
    for path in files:
        site_capture.check(json.loads(path.read_text(encoding="utf-8")))
