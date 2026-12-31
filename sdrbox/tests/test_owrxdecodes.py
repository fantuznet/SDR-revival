"""OpenWebRX+'s reports become the messages of the box's own decoders.

data/openwebrx-mqtt.json was printed by the parsers of OpenWebRX+ 1.2.134 (the version of
openwebrx/docker-compose.yml) from made-up decodes.
"""

import json
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sdrbox.owrxdecodes import MODES, convert, parse, when
from sdrbox.positions import position_of
from sdrbox.sensors import readings
from sdrbox.store import classify

REPORTS = json.loads((Path(__file__).parent / "data/openwebrx-mqtt.json").read_text())
NOW = 1798655010.0


def of(mode: str, n: int = 0) -> dict:
    return convert(mode, [r for r in REPORTS if r["mode"] == mode][n])


def test_every_report_is_understood_and_sorted():
    got = [(r["mode"], *classify(convert(r["mode"], r))) for r in REPORTS]
    assert [(mode, kind, ident) for mode, kind, ident, _ in got] == [
        ("ISM", "ism", "18"),
        ("ACARS", "acars", "HB-JMA"),
        ("HFDL", "acars", "LX88"),
        ("VDL2", "acars", "HB-JMA"),
        ("VDL2", "acars", "4B187A"),
        ("ADSB", "adsb", "4b187a"),
        ("UAT", "adsb", "a1b2c3"),
        ("SONDE", "other", "V1234567"),
        ("APRS", "aprs", "HB9ABC-9"),
        ("APRS", "aprs", "HB9ABC-7"),
        ("AIS", "ais", "269057341"),
        ("FT8", "ham", "EA7MJ"),
        ("WSPR", "ham", "G8AXA"),
    ]
    assert got[-2][3] == "FT8 IM66 CQ EA7MJ IM66"


def test_units_are_those_of_the_box():
    ship = of("AIS")
    assert ship["speed"] == 7.0 and ship["course"] == 270  # knots: OpenWebRX+ gives km/h
    assert position_of("ais", ship)["speed_kmh"] == pytest.approx(13.0, abs=0.1)
    plane = of("ADSB")
    assert (plane["gs"], plane["alt_geom"], plane["rssi"], plane["r"]) == (451, 35450, -12.3,
                                                                           "HB-JMA")  # fmt: skip
    assert position_of("adsb", plane)["alt_m"] == 10805
    assert of("UAT")["flight"] == "N12345"
    balloon = of("SONDE")
    assert (balloon["alt"], balloon["vel_h"], balloon["freq"]) == (18234.5, 21.3, 404_500_000)
    assert balloon["temperature_c"] == -61.2 and balloon["model"] == "RS41-SGP"
    assert of("FT8")["freq"] == 14.074508 and of("FT8")["snr"] == -15
    assert of("WSPR")["dbm"] == 33 and of("WSPR")["locator"] == "JO01"


def test_the_box_reads_positions_as_from_its_own_decoders():
    car = position_of("aprs", of("APRS"))
    assert (round(car["lat"], 4), round(car["lon"], 4)) == (47.0417, 7.3)
    mic_e = position_of("aprs", of("APRS", 1))  # the place is in the destination there
    assert (round(mic_e["lat"], 4), round(mic_e["lon"], 3)) == (47.1643, -12.129)
    # The ADS-C report inside a VDL2 message, and a place that an aircraft told by HFDL.
    adsc = position_of("acars", of("VDL2"))
    assert (adsc["lat"], adsc["lon"], adsc["adsc"]["below_nm"]) == (47.1, 8.2, 0.25)
    assert position_of("acars", of("HFDL"))["lat"] == 48.12


def test_a_sensor_reads_as_from_rtl_433():
    sensor = of("ISM")
    assert readings(sensor) == {"temp": 21.4, "humidity": 44.0, "pressure": 953.1}
    assert "mode" not in sensor and "timestamp" not in sensor


def test_what_is_never_read():
    client = {"mode": "CLIENT", "ip": "192.0.2.7", "state": "ChatMessage", "message": "hello"}
    assert parse("openwebrx/CLIENT", "openwebrx", json.dumps(client).encode()) is None
    page = {"mode": "POCSAG", "address": "1", "message": "private"}
    assert parse("openwebrx/POCSAG", "openwebrx", json.dumps(page).encode()) is None
    for topic in ("openwebrx", "openwebrx/x/FT8", "other/FT8", "openwebrxx/FT8"):
        assert parse(topic, "openwebrx", b"{}") is None
    for odd in (b"", b"[]", b"[" * 50_000, b"\xff", b"NaN"):
        assert parse("openwebrx/FT8", "openwebrx", odd) is None
    assert parse("a/b/ft8", "a/b", b"{}") == ("FT8", {})


def test_the_time_is_checked():
    assert when("FT8", {"timestamp": (NOW - 30) * 1000}, NOW) == NOW - 30
    for odd in (None, 0, "x", (NOW + 86400) * 1000, (NOW - 86400) * 1000):
        assert when("FT8", {"timestamp": odd}, NOW) == NOW
    # An APRS packet carries the time of its sender.
    assert when("APRS", {"timestamp": (NOW - 30) * 1000}, NOW) == NOW


FIELDS = sorted({k for r in REPORTS for k in r} | {"object", "lat", "lon"})
anything = st.recursive(
    st.none() | st.booleans() | st.floats() | st.integers() | st.text(max_size=20),
    lambda x: st.lists(x, max_size=3) | st.dictionaries(st.text(max_size=6), x, max_size=3),
    max_leaves=5,
)


@given(
    st.sampled_from(sorted(MODES)),
    st.dictionaries(st.sampled_from(FIELDS), anything, max_size=8),
    st.integers(0, len(REPORTS) - 1),
)
def test_odd_fields_never_break_it(mode, odd, n):
    for report in (odd, {**REPORTS[n], **odd}):
        data = convert(mode, report)
        when(mode, report, NOW)
        if data is not None:
            kind, _, _ = classify(data)
            position_of(kind, data)
            json.dumps(data)


def test_spots_reach_the_map_and_the_callsign_log(tmp_path):
    from sdrbox.callsigns import Callsigns, WsprLog
    from sdrbox.store import Store
    from sdrbox.trafficmap import ham_spots

    store = Store(tmp_path / "m.db")
    for ts in (NOW - 60, NOW - 30, NOW - 3000):  # the first two in one quarter of an hour
        store.add("OpenWebRX+", of("FT8"), ts)
    store.add("OpenWebRX+", of("WSPR"), NOW - 20)
    rows = store.rows("ham", 0)
    (new, _old) = sorted(ham_spots(rows, wspr=False), key=lambda s: -s["time"])
    assert (new["call"], new["locator"], new["band"], new["mode"]) == (
        "EA7MJ",
        "IM66",
        "20m",
        "FT8",
    )
    (beacon,) = ham_spots(rows, wspr=True)
    assert (beacon["call"], beacon["dbm"], beacon["snr"]) == ("G8AXA", 33, -24)

    class Notes:
        def load(self):
            return {}

    log = Callsigns(lambda: store, WsprLog(None), Notes(), None)
    table = {e["call"]: e for e in log.table(86400, now=NOW)["calls"]}
    assert table["EA7MJ"]["count"] == 3 and table["EA7MJ"]["sources"] == ["ft8"]
    assert table["EA7MJ"]["bands"] == ["20m"] and table["G8AXA"]["sources"] == ["wspr"]
    heard = log.history("EA7MJ", 86400, now=NOW)["items"]
    assert len(heard) == 3 and heard[0]["text"].endswith("CQ EA7MJ IM66")
