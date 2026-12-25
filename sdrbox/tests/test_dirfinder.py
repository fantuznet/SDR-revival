"""Bearings from a KrakenSDR page and a Doppler unit's serial line, without either unit."""

import http.server
import os
import sys
import threading
import time
import urllib.request
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.config import Config, ConfigError

from sdrbox import config, dirfinder, foxhunt

FREQ = 145.5e6
HOME = {"lat": 46.2, "lon": 6.1}
QUIET = "0, " * 5 + "0"


def page(stamp, bearing=30.0, quality=8.0, freq=FREQ, lat=47.0, lon=8.0, heading=90.0):
    """A line as krakensdr_doa writes it (kraken_sdr_signal_processor.py, 2026-12)."""
    return (
        f"{stamp}, {bearing}, {quality}, -41.5, {freq}, UCA, 436, NOCALL, "
        f"{lat}, {lon}, {heading}, {heading}, GPS, R, R, R, R, {QUIET} \n"
    )


@pytest.mark.parametrize(
    ("section", "kind", "target"),
    [
        ({"kraken": "192.168.1.30"}, "kraken", "http://192.168.1.30:8081/DOA_value.html"),
        ({"kraken": "kraken.lan:9000"}, "kraken", "http://kraken.lan:9000/DOA_value.html"),
        ({"kraken": "[fd00::5]"}, "kraken", "http://[fd00::5]:8081/DOA_value.html"),
        (
            {"kraken": "https://df.lan/x/DOA_value.html"},
            "kraken",
            "https://df.lan/x/DOA_value.html",
        ),
        ({"serial": "/dev/ttyUSB0"}, "serial", "/dev/ttyUSB0"),
    ],
)
def test_where_the_finder_is(section, kind, target):
    f = dirfinder.parse(section)
    assert (f.kind, f.target) == (kind, target) and f.min_quality == dirfinder.MIN_QUALITY[kind]


@pytest.mark.parametrize(
    "section",
    [
        "192.168.1.30", {"kraken": "a", "serial": "/dev/ttyS0"}, {"baud": 4800}, {"kraken": ""},
        {"kraken": "ftp://x"}, {"kraken": "x:port"}, {"kraken": "http://me:pw@x"},
        {"kraken": "x", "baud": 4800}, {"kraken": "x", "colour": 1}, {"serial": "/etc/passwd"},
        {"serial": "/dev/../etc/passwd"}, {"serial": "/dev/ttyS0", "baud": 1234},
        {"serial": "/dev/ttyS0", "heading": "north"}, {"kraken": "x", "min_quality": -1},
    ],
)  # fmt: skip
def test_a_bad_section_is_refused_by_the_check(section):
    with pytest.raises(ValueError, match="direction_finder:"):
        dirfinder.parse(section)
    with pytest.raises(ConfigError, match="direction_finder:"):
        config.parse({"devices": {}, "stations": {}, "direction_finder": section})


def test_no_section_is_no_finder():
    assert dirfinder.parse(None) is dirfinder.parse(False) is None


def test_agrelo_lines():
    assert dirfinder.agrelo("%123/7\r") == (123.0, 7)
    assert dirfinder.agrelo("%360/8/42") == (0.0, 8)  # with a signal level
    assert dirfinder.agrelo("005/0") == (5.0, 0)
    for bad in ("%361/5", "%12/5", "%123/15", "$GPRMC,1", "", "%123/5x", "%１23/5"):
        assert dirfinder.agrelo(bad) is None


def sentence(body):
    check = 0
    for c in body.encode():
        check ^= c
    return f"${body}*{check:02X}"


def test_gps_sentences_on_the_same_line():
    moving = sentence("GPRMC,123519,A,4807.038,N,01131.000,W,022.4,084.4,230394,003.1,W")
    lat, lon, course = dirfinder.rmc(moving)
    assert (round(lat, 4), round(lon, 4), course) == (48.1173, -11.5167, 84.4)
    parked = sentence("GNRMC,123519,A,4807.038,S,01131.000,E,000.4,084.4,230394,003.1,W")
    lat, _, course = dirfinder.rmc(parked)
    assert lat < 0 and course is None  # a parked receiver makes the course up
    for bad in (
        moving[:-2] + "00",
        sentence("GPRMC,123519,V,4807.038,N,01131.000,E,1,1,1"),
        sentence("GPRMC,123519,A,9907.038,N,01131.000,E,1,1,1"),
        sentence("GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9"),
        "$GPRMC",
    ):
        assert dirfinder.rmc(bad) is None


def test_kraken_page_adds_the_heading_and_skips_broken_lines():
    rows = dirfinder.kraken(page(1000) + "nan, x\n" + page(1000, bearing=350, heading=20, freq=1e8))
    assert [r["bearing"] for r in rows] == [120.0, 10.0]
    assert rows[0]["freq"] == FREQ and rows[0]["lat"] == 47.0
    assert dirfinder.kraken(page("nan") + page(1, lat=91)) == []
    with pytest.raises(dirfinder.FinderError, match="Kraken App"):
        dirfinder.kraken("<DATA>\n<DOA>12</DOA></DATA>")


def test_mean_crosses_north():
    s = [dirfinder.Sample(b, 5) for b in (350, 10, 0)]
    bearing, spread = dirfinder.mean(s)
    assert (round(bearing) % 360, round(spread)) == (0, 8)
    assert dirfinder.mean([dirfinder.Sample(0, 5), dirfinder.Sample(180, 5)])[1] > 90
    # A good bearing outweighs a poor one.
    assert dirfinder.mean([dirfinder.Sample(90, 9), dirfinder.Sample(120, 1)])[0] < 95


KRAKEN = dirfinder.Finder("kraken", "http://kraken/x", min_quality=3)


def pages(*texts):
    left = list(texts)
    return lambda url: left.pop(0) if len(left) > 1 else left[0]


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(dirfinder, "POLL", 0.01)


def test_only_lines_that_change_are_a_bearing(quick):
    get = pages(page(1, bearing=200), page(2, bearing=28), page(3, bearing=32))
    r = dirfinder.take(KRAKEN, FREQ, HOME, seconds=0.1, get=get)
    assert r["bearing"] == 120.0  # 30 from the array, which points east; the old 200 left out
    assert (r["lat"], r["lon"], r["where"]) == (47.0, 8.0, "finder")
    assert r["note"].startswith("2 of 2 bearings, ±2°") and foxhunt.clean(r)["where"] == "finder"
    with pytest.raises(dirfinder.FinderError, match="no signal"):
        dirfinder.take(KRAKEN, FREQ, HOME, seconds=0.05, get=pages(page(1)))


def test_a_kraken_without_a_position_uses_the_box(quick):
    get = pages(page(1), page(2, lat=0.0, lon=0.0, heading=0))
    mounted = dirfinder.Finder("kraken", "x", heading=-45, min_quality=3)
    r = dirfinder.take(mounted, FREQ, HOME, seconds=0.05, get=get)
    assert r["bearing"] == 345.0 and r["lat"] == HOME["lat"] and r["where"] == "box"
    get = pages(page(1), page(2, lat=0.0, lon=0.0))
    assert "lat" not in dirfinder.take(KRAKEN, FREQ, None, seconds=0.05, get=get)


@pytest.mark.parametrize(
    ("texts", "why"),
    [
        ((page(1), page(2, freq=433e6)), "listens on 433.0000 MHz"),
        ((page(1), page(2, quality=1.2)), "quality 1.2 at best"),
        ((page(1), page(2, bearing=0), page(3, bearing=180)), "do not agree"),
        (("", ""), "No bearing from the KrakenSDR"),
    ],
)
def test_no_bearing_says_why(quick, texts, why):
    with pytest.raises(dirfinder.FinderError, match=why):
        dirfinder.take(KRAKEN, FREQ, HOME, seconds=0.05, get=pages(*texts))


@pytest.fixture
def served():
    """A web server that answers like the KrakenSDR's, with a new time each time."""
    state = SimpleNamespace(count=0, answer=lambda n: (200, page(n)))

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            state.count += 1
            code, text = state.answer(state.count)
            self.send_response(code)
            if code == 302:
                self.send_header("Location", "http://127.0.0.1:1/other")
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.address = f"127.0.0.1:{server.server_port}"
    yield state
    server.shutdown()
    server.server_close()


def test_the_page_over_http(quick, served, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")  # never asked
    finder = dirfinder.parse({"kraken": served.address})
    assert dirfinder.take(finder, FREQ, HOME, seconds=0.1)["bearing"] == 120.0
    served.answer = lambda n: (200, "x" * (dirfinder.MAX_PAGE + 1))
    with pytest.raises(dirfinder.FinderError, match="too long"):
        dirfinder.take(finder, FREQ, HOME, seconds=0.1)
    for code in (302, 404):
        served.answer = lambda n, code=code: (code, "")
        with pytest.raises(dirfinder.FinderError, match=str(code)):
            dirfinder.take(finder, FREQ, HOME, seconds=0.1)
    with pytest.raises(dirfinder.FinderError, match="does not answer"):
        dirfinder.fetch("http://127.0.0.1:1/x")


def test_a_page_slower_than_the_window_is_still_read_twice(quick):
    # One look only says what was there before: it can never be a bearing.
    get = pages(page(1), page(2))
    assert dirfinder.take(KRAKEN, FREQ, HOME, seconds=0, get=get)["bearing"] == 120.0


def test_the_certificates_are_loaded_once(quick, served, monkeypatch):
    built, real = [], urllib.request.build_opener
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: built.append(1) or real(*a))
    dirfinder._opener.cache_clear()
    for _ in range(3):
        dirfinder.fetch(f"http://{served.address}/")
    assert len(built) == 1


@pytest.fixture
def port():
    pty = pytest.importorskip("pty")
    ours, theirs = pty.openpty()
    stop = threading.Event()

    def feed(*lines):
        def run():
            while not stop.wait(0.02):
                for line in lines:
                    os.write(ours, line.encode() + b"\r\n")

        threading.Thread(target=run, daemon=True).start()

    yield SimpleNamespace(path=os.ttyname(theirs), feed=feed)
    stop.set()
    time.sleep(0.05)
    os.close(ours)
    os.close(theirs)


def test_a_doppler_unit_on_a_serial_port(port):
    finder = dirfinder.parse({"serial": port.path, "heading": 10})
    with pytest.raises(dirfinder.FinderError, match="No bearing from the Doppler finder"):
        dirfinder.take(finder, FREQ, HOME, seconds=0.1)
    port.feed("%090/7", "garbage", "%091/8/55", "%270/1")
    r = dirfinder.take(finder, FREQ, HOME, seconds=0.3)
    assert 100 <= r["bearing"] <= 101 and r["where"] == "box"
    assert r["radio"] == "Doppler finder"


def test_a_doppler_unit_with_a_gps_while_driving(port):
    port.feed(
        sentence("GPRMC,123519,A,4700.000,N,00800.000,E,020.0,180.0,230394,003.1,W"), "%090/7"
    )
    r = dirfinder.take(dirfinder.parse({"serial": port.path}), FREQ, HOME, seconds=0.3)
    # Driving south, the fox on the right-hand side: west.
    assert abs(r["bearing"] - 270) < 40 and (r["lat"], r["where"]) == (47.0, "finder")


def test_a_missing_or_wrong_port(tmp_path):
    refused = [("/dev/ttyNOSUCH9", "Cannot open"), ("/dev/null", "no serial port")]
    if sys.platform == "win32":  # the box says so there, whatever the port
        refused = [("/dev/ttyUSB0", "needs Linux")]
    for path, why in refused:
        with pytest.raises(dirfinder.FinderError, match=why):
            dirfinder.take(dirfinder.parse({"serial": path}), FREQ, HOME, seconds=0.1)


def test_what_an_automatic_run_keeps():
    old = {"time": 0, "bearing": 359, "lat": 47.0, "lon": 8.0}
    keep = dirfinder.worth_keeping
    assert keep(None, old)
    assert not keep(old, {**old, "time": 10, "bearing": 2})
    assert keep(old, {**old, "time": 10, "bearing": 5})
    assert keep(old, {**old, "time": 10, "lat": 47.001})
    assert keep(old, {**old, "time": dirfinder.AUTO_REPEAT})
    assert keep(old, {"time": 10, "bearing": 359})
    assert not keep({"time": 0, "bearing": 1}, {"time": 10, "bearing": 1})


@pytest.fixture
def fox(tmp_path, monkeypatch, quick):
    monkeypatch.setattr(dirfinder, "AUTO_EVERY", 0.01)
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(tmp_path / "nowhere.yaml"))

    def make(section):
        conf = Config({}, {}, {"direction_finder": section, "location": HOME})
        manager = SimpleNamespace(config=conf, settings=SimpleNamespace(data_dir=tmp_path))
        ext = foxhunt.make_extension(SimpleNamespace(), conf, manager)
        app = FastAPI()
        ext.routes(app)
        return TestClient(app), ext

    return make


def test_the_panel_only_offers_what_is_configured(fox):
    client, _ = fox(None)
    assert client.get("/api/fox").json()["finder"] is None
    r = client.post("/api/fox/bearing", json={"freq": FREQ})
    assert r.status_code == 409 and "stations file" in r.json()["detail"]
    r = client.post("/api/fox/auto", json={"freq": FREQ, "on": True})
    assert r.status_code == 409


def wait_for(check):
    end = time.monotonic() + 10
    while not (value := check()):
        assert time.monotonic() < end
        time.sleep(0.02)
    return value


def test_bearings_by_button_and_by_themselves(fox, served, monkeypatch):
    real = dirfinder.take
    monkeypatch.setattr(dirfinder, "take", lambda *a, **k: real(*a, **{**k, "seconds": 0.05}))
    client, ext = fox({"kraken": served.address})
    assert client.get("/api/fox").json()["finder"] == {"name": "KrakenSDR", "auto": {"on": False}}
    r = client.post("/api/fox/bearing", json={"hunt": "park", "freq": FREQ})
    assert r.status_code == 200 and r.json()["saved"]["bearing"] == 120.0
    assert client.post("/api/fox/bearing", json={"hunt": "../x", "freq": FREQ}).status_code == 400
    assert client.post("/api/fox/bearing", json={"hunt": "park"}).status_code == 400
    with ext._finder_lock:
        assert client.post("/api/fox/bearing", json={"freq": FREQ}).status_code == 409

    def auto(on, **extra):
        body = {"hunt": "drive", "freq": FREQ, "on": on, **extra}
        return client.post("/api/fox/auto", json=body)

    assert auto("yes").status_code == auto(True, hunt="../x").status_code == 400
    served.answer = lambda n: (200, page(n, bearing=(n // 8) * 20))
    assert auto(True).json()["finder"]["auto"]["on"] is True
    kept = wait_for(lambda: (r := client.get("/api/fox?hunt=drive").json()["readings"])[2:] and r)
    assert len({r["bearing"] for r in kept}) >= 2
    served.answer = lambda n: (500, "")
    state = wait_for(
        lambda: (a := client.get("/api/fox?hunt=drive").json()["finder"]["auto"])["error"] and a
    )
    assert state["on"] and "500" in state["error"]
    off = auto(False).json()["finder"]["auto"]
    assert off["on"] is False and off["kept"] >= 3 and off["hunt"] == "drive"


def test_an_automatic_run_ends_by_itself(monkeypatch):
    monkeypatch.setattr(dirfinder, "AUTO_EVERY", 0)
    monkeypatch.setattr(dirfinder, "AUTO_KEEP", 3)
    bearings = iter(range(0, 3600, 30))
    run = dirfinder.Auto(lambda stop: {"bearing": next(bearings) % 360}, lambda r: r)
    wait_for(lambda: not run.running)
    assert run.state()["kept"] == 3 and "stopped by itself" in run.state()["ended"]

    def full(reading):
        raise OSError("No space left")

    broken = dirfinder.Auto(lambda stop: {"bearing": 1}, full)
    wait_for(lambda: not broken.running)
    assert "No space left" in broken.state()["error"]
