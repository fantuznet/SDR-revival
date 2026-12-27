"""The shared APRS parser (sdrdsp/aprsparse.py, also sdrbox/src/sdrbox/aprsparse.py).

Vectors follow the APRS Protocol Reference 1.0.1 and the 1.1/1.2 addenda;
the Mic-E and compressed ones come from sdrdsp's own encoders.
"""

import functools
import shutil
import subprocess
import sys
import wave

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from sdrdsp import aprsparse as ap
from sdrdsp.inventions import aprs


def P(info, dst="APRS", path=(), src="N0X"):
    return ap.parse(src, dst, list(path), info)


def test_plain_position_with_course_speed_and_negative_altitude():
    p = P("!4903.50N/07201.75W>088/036 Hello /A=-00012")
    assert (p["kind"], p["symbol"]) == ("position", "/>")
    assert p["lat"] == pytest.approx(49 + 3.5 / 60) and p["lon"] == pytest.approx(-(72 + 1.75 / 60))
    assert p["course"] == 88 and p["speed_kmh"] == pytest.approx(36 * 1.852, abs=0.1)
    assert p["alt_m"] == pytest.approx(-12 * 0.3048, abs=0.1) and p["comment"] == "Hello"


@pytest.mark.parametrize(
    "info, hidden, lat, lon",
    [
        ("!4903.5 N/07201.7 W-", 1, 49 + 3.55 / 60, -(72 + 1.75 / 60)),
        ("!4903.  N/07201.  W-", 2, 49 + 3.5 / 60, -(72 + 1.5 / 60)),
        ("!490 .  N/0720 .  W-", 3, 49 + 5 / 60, -(72 + 5 / 60)),
        ("!49  .  N/072  .  W-", 4, 49.5, -72.5),
        # The longitude takes the latitude's ambiguity even when sent in full.
        ("!4903.  N/07201.75W-", 2, 49 + 3.5 / 60, -(72 + 1.5 / 60)),
    ],
)
def test_position_ambiguity_is_the_middle_of_the_box(info, hidden, lat, lon):
    p = P(info)
    assert p["ambiguity"] == hidden
    assert p["lat"] == pytest.approx(lat, abs=1e-6) and p["lon"] == pytest.approx(lon, abs=1e-6)


def test_ambiguity_with_a_space_inside_the_digits_is_not_a_position():
    assert P("!49 3.50N/07201.75W-")["kind"] == "unknown"


def test_phg_rng_and_dao():
    phg = P("!4903.50N/07201.75W#PHG5132")["phg"]
    assert phg == {"power_w": 25, "height_m": 6.1, "gain_db": 3, "direction_deg": 90}
    assert P("!4903.50N/07201.75W#RNG0050")["range_km"] == pytest.approx(80.5, abs=0.1)
    d = P("!4903.50N/07201.75W>!W12! fine")
    assert d["lat"] == pytest.approx(49 + 3.501 / 60, abs=1e-6)
    assert d["lon"] == pytest.approx(-(72 + 1.752 / 60), abs=1e-6)
    assert d["comment"] == "fine"


def test_compressed_course_speed_range_and_overlay():
    body = aprs.enc_compressed(46.5, 7.0, "a#")  # numeric overlay 0 sent as "a"
    c = P("!" + body[:10] + "{?!")
    assert c["symbol"] == "0#" and c["range_km"] == pytest.approx(2 * 1.08**30 * 1.609344, abs=0.1)
    m = P("=" + body[:10] + "7P!")
    assert m["course"] == (ord("7") - 33) * 4 and m["speed_kmh"] > 0
    a = P("!" + aprs.enc_compressed(46.5, 7.0, "/O", alt_ft=12000.0))
    assert a["alt_m"] == pytest.approx(12000 * 0.3048, rel=0.01)


def test_mic_e_message_altitude_status_and_radio_suffix():
    dest, info = aprs.enc_mic_e(46.95, 7.45, 40, 123)
    p = P(info + ']"4T}On the road=', dst=dest)
    assert p["kind"] == "position" and p["mic_e"] == "Off Duty"
    assert p["lat"] == pytest.approx(46.95, abs=1e-4) and p["lon"] == pytest.approx(7.45, abs=1e-4)
    assert p["course"] == 123 and p["speed_kmh"] == pytest.approx(74.1, abs=0.1)
    assert p["alt_m"] == ap._b91('"4T') - 10000 and p["comment"] == "On the road"
    y = P(info + "`Yaesu_%\r", dst=dest)  # Yaesu: two-character radio type at the end
    assert y["comment"] == "Yaesu"
    dest0, info0 = aprs.enc_mic_e(46.95, 7.45, msg=0)
    assert P(info0, dst=dest0)["mic_e"] == "Emergency"
    dest6, info6 = aprs.enc_mic_e(46.95, 7.45, msg=6)
    assert P(info6, dst=dest6)["mic_e"] == "En Route"


def test_mic_e_as_dire_wolf_prints_it():
    """Lines of the real Dire Wolf 1.7 about made-up stations: 9 degrees east is <0x7f>."""
    p = ap.parse_line("[0.3] HB9XAA>T5PPV0,WIDE1-1:`<0x7f>\\+l;D>/<0x0a>")
    assert (p["lat"], p["symbol"], p["course"]) == (45.01, "/>", 140)
    assert p["lon"] == pytest.approx(9.0692, abs=1e-4) and p["speed_kmh"] == 5.6  # 3 knots
    p = ap.parse_line("[0.2] HB9XAB>T5PSV0,WIDE1-1:`<0x7f>X3p<0x1c>f>/]Hello<0x1c>you=<0x0d>")
    assert (p["course"], p["speed_kmh"], p["comment"]) == (74, 74.1, "Hello you")
    assert p["lon"] == pytest.approx(9.0038, abs=1e-4)


@pytest.mark.skipif(
    sys.platform == "win32" or not (shutil.which("direwolf") and shutil.which("gen_packets")),
    reason="needs Dire Wolf reading standard input",
)
def test_mic_e_through_the_real_dire_wolf(tmp_path):
    """Its own gen_packets sends them, it prints them, and the box must find the places again."""
    sent = {}
    for i, lon in enumerate((9.19, 8.5005, 7.45, 100.02, 0.5, 9.9983)):
        for k, (knots, course) in enumerate(((0, 7), (190, 350), (43, 100))):
            sent[f"HB9X{chr(65 + i)}{chr(65 + k)}"] = 46.95, lon, knots, course
    lines = []
    for call, place in sent.items():
        dest, info = aprs.enc_mic_e(*place)
        text = "".join(c if " " <= c <= "~" else f"<0x{ord(c):02x}>" for c in info)
        lines.append(f"{call}>{dest},WIDE1-1:{text}\n")
    (tmp_path / "sent.txt").write_text("".join(lines))
    # A copy without KISS and AGW ports, so that tests can run side by side.
    (tmp_path / "dw.conf").write_text(
        "ADEVICE stdin null\nCHANNEL 0\nMODEM 1200\nAGWPORT 0\nKISSPORT 0\n"
    )
    run = functools.partial(
        subprocess.run, cwd=tmp_path, check=True, capture_output=True, timeout=60
    )
    run(["gen_packets", "-r", "48000", "-o", "sent.wav", "sent.txt"])
    with wave.open(str(tmp_path / "sent.wav")) as wav:
        audio = wav.readframes(wav.getnframes())
    # A second of silence: at the end of its input Dire Wolf leaves at once, and writes "End of
    # file" into the middle of a packet that it is still printing.
    audio += bytes(2 * 48000)
    out = run(["direwolf", "-c", "dw.conf", "-r", "48000", "-t", "0", "-"], input=audio).stdout
    got = {}
    for line in out.decode(errors="replace").splitlines():
        if line.startswith("[0") and (p := ap.parse_line(line)):
            got[p["from"]] = p
    assert got.keys() == sent.keys()
    for call, (lat, lon, knots, course) in sent.items():
        p = got[call]
        assert (p["lat"], p["lon"]) == pytest.approx((lat, lon), abs=1e-4), (call, p)
        assert p["speed_kmh"] == pytest.approx(knots * 1.852, abs=0.1) and p["course"] == course


def test_mic_e_ambiguity_and_bad_destinations():
    dest, info = aprs.enc_mic_e(46.95, 7.45)  # 46 57.00 N, 7 27.00 E (longitude offset)
    one = P(info, dst=dest[:5] + "L")  # L: a hidden digit, flag clear (east)
    assert one["ambiguity"] == 1 and one["lat"] == pytest.approx(46 + 57.05 / 60, abs=1e-6)
    two = P(info, dst=dest[:4] + "ZL")  # Z: a hidden digit, flag set (the offset)
    assert two["ambiguity"] == 2 and two["lat"] == pytest.approx(46 + 57.5 / 60, abs=1e-6)
    assert two["lon"] == pytest.approx(7 + 27.5 / 60, abs=1e-6)
    assert P(info, dst=dest[:4] + "L" + dest[5])["kind"] == "unknown"  # hidden, then a digit
    assert ap.mic_e("SHORT", "`abc") is None
    assert ap.mic_e("AB!DEF", "`" + "x" * 8) is None
    assert P(info, dst="APRS")["kind"] == "unknown"


def test_objects_items_and_killed_ones():
    o = P(";LEADER   *092345z4903.50N/07201.75W>088/036")
    assert (o["kind"], o["object"], o["killed"], o["course"]) == ("object", "LEADER", False, 88)
    assert P(";LEADER   _092345z4903.50N/07201.75W>")["killed"] is True
    i = P(")AID #2!4903.50N/07201.75WA")
    assert (i["kind"], i["object"], i["killed"]) == ("item", "AID #2", False)
    assert P(")AID #2_4903.50N/07201.75WA")["killed"] is True
    assert P(";SHORT")["kind"] == "unknown"


def test_raw_gps_sentences():
    rmc = P("$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A")
    assert rmc["nmea"] == "RMC" and rmc["lat"] == pytest.approx(48.1173, abs=1e-4)
    assert rmc["lon"] == pytest.approx(11.5167, abs=1e-4) and rmc["course"] == 84
    assert rmc["speed_kmh"] == pytest.approx(22.4 * 1.852, abs=0.1)
    gga = P("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")
    assert gga["alt_m"] == 545.4
    assert P("$GPRMC,123519,V,,,,,,,230394,,*6A")["kind"] == "unknown"  # no fix
    assert P("$ULTW0000000001FF")["kind"] == "other"


def test_maidenhead_squares_as_positions_and_in_status():
    g = P("[JN36bk]home")
    assert (g["lat"], g["lon"], g["locator"]) == (46.4375, 6.125, "JN36bk")
    s = P(">IO91SX/G Net at 8")
    assert s["kind"] == "status" and s["locator"] == "IO91SX" and s["symbol"] == "/G"
    assert s["lat"] == pytest.approx(51.979, abs=1e-3) and s["comment"] == "Net at 8"
    t = P(">092345zNet tonight")
    assert (t["timestamp"], t["comment"]) == ("092345z", "Net tonight") and "lat" not in t


def test_weather_every_field():
    w = P("_10090556c220s004g005t077r001p002P003h50b09900L456wRSW")["weather"]
    assert w == {
        "wind_dir_deg": 220, "wind_kmh": 6.4, "gust_kmh": 8.0, "temp_c": 25.0,
        "rain_1h_mm": 0.3, "rain_24h_mm": 0.5, "rain_midnight_mm": 0.8, "humidity": 50,
        "pressure_hpa": 990.0, "luminosity_wm2": 456,
    }  # fmt: skip
    snow = P("@092345z4903.50N/07201.75W_220/004g005t-07h00b09900s001l012#123")
    assert snow["kind"] == "weather" and "course" not in snow and "comment" not in snow
    assert snow["weather"]["temp_c"] == pytest.approx(-21.7)
    assert snow["weather"]["snow_24h_cm"] == 2.5 and snow["weather"]["humidity"] == 100
    assert snow["weather"]["luminosity_wm2"] == 1012 and snow["weather"]["rain_counter"] == 123
    assert ap.weather(".../...g...t...") == {}


def test_paths_count_only_rf_digipeaters():
    assert ap.path_info(["WIDE1-1", "qAR", "HB9IGT"]) == {
        "via": [], "digipeated": False, "igate": "HB9IGT"
    }  # fmt: skip
    net = ap.path_info(["TCPIP*", "qAC", "T2SWISS"])
    assert net["digipeated"] is False and net["internet"] is True
    assert ap.path_info(["HB9DIG*", "WIDE2-1", "qAR", "X"])["via"] == ["HB9DIG"]
    used = ap.path_info(["HB9DIG", "WIDE1*", "WIDE2-1"])
    assert used == {"via": ["HB9DIG"], "digipeated": True}


def test_third_party_is_unwrapped_once():
    p = P("}W1AW>APRS,TCPIP,HB9GW*:!4903.50N/07201.75W-", path=["WIDE2-1*"], src="HB9GW")
    assert p["from"] == "W1AW" and p["kind"] == "position"
    assert p["third_party"] == {"from": "HB9GW", "path": ["WIDE2-1*"]}
    assert p["digipeated"] is True and p["internet"] is True
    nested = P("}A>B:}C>D:!4903.50N/07201.75W-")
    assert nested["from"] == "A" and nested["kind"] == "other"


def test_status_telemetry_messages_queries_and_text_before_the_position():
    t = P("T#005,199,000,255,073,123,01101001")
    assert t == t | {"kind": "telemetry", "seq": "005", "bits": "01101001"}
    assert t["values"] == [199.0, 0.0, 255.0, 73.0, 123.0]
    assert P(":N0X      :PARM.Volt,Temp")["kind"] == "telemetry"
    m = P(":N0CALL   :hello{1")
    assert m["kind"] == "message" and "hello" not in str(m)
    assert P("?APRS?")["kind"] == "query" and P("<IGATE,MSG_CNT=1")["kind"] == "capabilities"
    assert P("Hi there !4903.50N/07201.75W-")["lat"] == pytest.approx(49.0583, abs=1e-4)
    assert P("!!0000005F00")["kind"] == "other"  # Ultimeter logging, not a position
    assert P("")["kind"] == "empty" and P("{whatever")["kind"] == "other"


def test_parse_line_and_bounds():
    p = ap.parse_line("[0.3] HB9X-9>APRS,WIDE1-1:!4903.50N/07201.75W-")
    assert p["from"] == "HB9X-9" and p["path"] == ["WIDE1-1"]
    assert ap.parse_line("not an aprs line") is None
    long = P("!4903.50N/07201.75W-" + "x" * 2000)
    assert len(long["comment"]) == ap.MAX_COMMENT
    many = ap.parse("N0X", "APRS", [f"D{i}*" for i in range(40)], ">x")
    assert len(many["path"]) == ap.MAX_PATH


@given(st.text(max_size=300), st.text(max_size=8))
@example("`" + "\x7f" * 8, "TVUWP0")
@example("!" + "\x21" * 13, "APRS")
@example("}}}}", "APRS")
@example(";" + "x" * 9 + "*" + "1" * 7, "APRS")
def test_parse_never_raises_and_positions_are_on_earth(info, dst):
    p = ap.parse("N0X", dst, ["WIDE1-1*", "qAR", "X"], info)
    assert isinstance(p, dict) and p["kind"]
    if "lat" in p:
        assert -90 <= p["lat"] <= 90 and -180 <= p["lon"] <= 180
