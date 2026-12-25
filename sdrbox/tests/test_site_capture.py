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


# --------------------------------------------------------------- waterfalls


def recorded(tmp_path, freq=227.36e6, rate=2_000_000, seconds=62, tone=300e3, keyed=False):
    """A recording: noise and one tone beside the centre, on and off every 60 ms if keyed."""
    np = pytest.importorskip("numpy")
    base = tmp_path / "rec"
    rng = np.random.default_rng(1)
    n = int(rate * seconds)
    with (tmp_path / "rec.sigmf-data").open("wb") as fh:
        for start in range(0, n, 2_000_000):
            t = np.arange(start, min(n, start + 2_000_000)) / rate
            x = rng.normal(0, 3, (len(t), 2))
            on = (t // 0.06) % 2 if keyed else 1
            x[:, 0] += 40 * on * np.cos(2 * np.pi * tone * t)
            x[:, 1] += 40 * on * np.sin(2 * np.pi * tone * t)
            fh.write(np.clip(np.round(x), -127, 127).astype("i1").tobytes())
    (tmp_path / "rec.sigmf-meta").write_text(
        json.dumps(
            {
                "global": {
                    "core:datatype": "ci8",
                    "core:sample_rate": rate,
                    "core:hw": "HackRF One serial 0000000000000000a74068c82f531693",
                    "core:description": "roof antenna at 12 Example Street",
                },
                "captures": [{"core:frequency": freq, "core:datetime": "2026-12-20T18:31:07Z"}],
            }
        )
    )
    return base


def waterfall(base, out, *more, radio="HackRF One", kind="dab", gain="LNA 16, VGA 20"):
    cmd = ["waterfall", "--recording", str(base), "--radio", radio, "--kind", kind, "--gain", gain]
    return site_capture.main([*cmd, "--out", str(out), *more])


def test_a_waterfall_holds_a_picture_and_four_words(tmp_path, capsys):
    np = pytest.importorskip("numpy")
    out = tmp_path / "waterfall.json"
    assert waterfall(recorded(tmp_path, rate=400_000, tone=30e3), out, "--width", "200k") == 0
    text = out.read_text(encoding="utf-8")
    (w,) = json.loads(text)["waterfalls"]
    assert set(w) == site_capture.WATERFALL
    assert [w[k] for k in ("radio", "kind", "month", "gain", "khz", "seconds")] == [
        *("HackRF One", "dab", "2026-12", "LNA 16, VGA 20"),
        *(200, 62),
    ]
    for private in ("227", "18:31", "12-20", "Example", "a74068"):
        assert private not in text.replace(w["data"], "") + capsys.readouterr().out
    picture = np.frombuffer(site_capture.base64.b64decode(w["data"]), "u1")
    picture = picture.reshape(w["rows"], w["cols"])
    # The tone stands 30 of 100 kHz right of the middle, in every row.
    where = picture.argmax(axis=1) / w["cols"]
    assert np.allclose(where, 0.65, atol=0.02)
    assert w["seconds"] / w["rows"] >= 0.5
    # A second radio joins the file, the same one again takes its own place.
    base = tmp_path / "rec"
    assert waterfall(base, out, "--width", "200k", radio="Airspy R2") == 0
    assert waterfall(base, out, "--width", "200k", gain="LNA 8, VGA 20") == 0
    both = json.loads(out.read_text(encoding="utf-8"))["waterfalls"]
    assert [(x["radio"], x["gain"][:6]) for x in both] == [
        ("Airspy R2", "LNA 16"),
        ("HackRF One", "LNA 8,"),
    ]
    assert site_capture.main(["check", str(out)]) == 0


def test_morse_cannot_be_read_from_a_beacon(tmp_path):
    """60 ms dots: with a row of half a second every row looks the same."""
    np = pytest.importorskip("numpy")
    out = tmp_path / "waterfall.json"
    base = recorded(tmp_path, freq=144.43e6, rate=100_000, tone=2e3, keyed=True)
    assert waterfall(base, out, kind="beacon") == 0
    (w,) = json.loads(out.read_text(encoding="utf-8"))["waterfalls"]
    picture = np.frombuffer(site_capture.base64.b64decode(w["data"]), "u1")
    tone = picture.reshape(w["rows"], w["cols"]).max(axis=1).astype(float)
    step = (w["high_db"] - w["low_db"]) / 255
    assert np.ptp(tone) * step < 4  # dB


@pytest.mark.parametrize(
    ("freq", "kind", "more", "why"),
    [
        (147.4e6, "dab", (), "signals meant for everybody"),  # pagers
        (108.05e6, "fm", (), "signals meant for everybody"),  # reaches into the airband
        (145.5e6, "beacon", (), "signals meant for everybody"),  # people talking
        (227.36e6, "dab", ("--freq", "231M"), "not in the recording"),
        (227.36e6, "dab", ("--start", "10"), "at least 60 s"),
    ],
)
def test_only_signals_for_everybody_leave_the_box(tmp_path, capsys, freq, kind, more, why):
    base = recorded(tmp_path, freq=freq, rate=400_000, tone=1e3, seconds=61)
    out = tmp_path / "waterfall.json"
    width = ("--width", "300k") if kind == "dab" else ()
    assert waterfall(base, out, *width, *more, kind=kind) == 1
    assert why in capsys.readouterr().err and not out.exists()


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda w: w.update(mhz=227.36), "unknown"),
        (lambda w: w.update(month="2026-12-20"), "month"),
        (lambda w: w.update(kind="pager"), "kind"),
        (lambda w: w.update(radio="a74068c82f531693"), "radio"),
        (lambda w: w.update(gain="a74068c82f531693"), "gain"),
        (lambda w: w.update(rows=200), "picture"),
        (lambda w: w.update(data=w["data"] + "\nHB9XYZ"), "picture"),
        (lambda w: w.update(seconds=61.52), "seconds"),
        (lambda w: w.update(low_db="home"), "levels"),
    ],
)
def test_anything_else_in_a_waterfall_is_refused(change, why):
    rows, cols = 120, 256
    w = {"radio": "Airspy R2", "kind": "dab", "month": "2026-12", "gain": "15 dB", "khz": 2000}
    w |= {"seconds": 60, "rows": rows, "cols": cols, "low_db": -90.0, "high_db": -40.0}
    w["data"] = site_capture.base64.b64encode(bytes(rows * cols)).decode()
    doc = {"format": 1, "waterfalls": [w]}
    site_capture.check(doc)
    change(w)
    with pytest.raises(site_capture.CaptureError, match=why):
        site_capture.check(doc)
