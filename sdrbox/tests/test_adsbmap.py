"""Does the aircraft map (tar1090 container) run, and does it get the traffic?"""

import http.server
import json
import threading
import time
from typing import ClassVar

import pytest

from sdrbox import adsbmap


@pytest.fixture
def web():
    """A stand-in for the map's web server; set `answer` to what it sends."""

    class Handler(http.server.BaseHTTPRequestHandler):
        answer = (200, b"{}")
        paths: ClassVar[list[str]] = []

        def do_GET(self):
            Handler.paths.append(self.path)
            code, body = Handler.answer
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Handler.port = server.server_address[1]
    yield Handler
    server.shutdown()
    server.server_close()


def doc(now, messages, aircraft=0):
    planes = [{"hex": f"{i:06x}"} for i in range(aircraft)]
    return (200, json.dumps({"now": now, "messages": messages, "aircraft": planes}).encode())


def test_a_map_that_draws_the_traffic_is_running(web):
    watch = adsbmap.MapWatch(web.port)
    web.answer = doc(1000.0, 50, aircraft=3)
    watch.check(1000.0, merged_messages=200)
    web.answer = doc(1030.0, 90, aircraft=4)
    watch.check(1030.0, merged_messages=240)
    assert watch.report()["state"] == "running" and watch.report()["aircraft"] == 4
    assert watch.problem() is None
    assert set(web.paths) == {"/data/aircraft.json"}


def test_no_map_is_said_without_a_warning():
    # The map is optional: nothing listens where it would.
    watch = adsbmap.MapWatch(1)
    watch.check(1000.0, merged_messages=200)
    assert watch.report()["state"] == "off"
    assert watch.problem() is None


def test_a_map_that_misses_the_traffic_is_a_problem(web):
    # An old BEASTPORT in adsb/.env, or a firewall between container and host.
    watch = adsbmap.MapWatch(web.port)
    web.answer = doc(1000.0, 0)
    watch.check(1000.0, merged_messages=200)
    assert watch.report()["state"] == "running"  # one look cannot tell
    web.answer = doc(1030.0, 0)
    watch.check(1030.0, merged_messages=900)
    assert watch.report()["state"] == "no data"
    assert "06-adsb.sh" in watch.problem()
    web.answer = doc(1060.0, 40)
    watch.check(1060.0, merged_messages=1500)
    assert watch.report()["state"] == "running" and watch.problem() is None


def test_a_quiet_sky_or_a_restarted_receiver_is_no_problem(web):
    watch = adsbmap.MapWatch(web.port)
    # A message or two may reach the map just after it was asked.
    looks = ((1000.0, 500), (1030.0, 500), (1060.0, 505), (1090.0, 3), (1120.0, None), (1150.0, 9))
    for now, merged in looks:
        web.answer = doc(now, 70)
        watch.check(now, merged_messages=merged)
        assert watch.report()["state"] == "running", now


def test_a_map_whose_receiver_stopped_is_a_problem(web):
    web.answer = doc(1000.0, 70)
    watch = adsbmap.MapWatch(web.port)
    watch.check(1500.0, merged_messages=200)
    assert watch.report()["state"] == "stale"
    assert "docker restart tar1090" in watch.problem()


@pytest.mark.parametrize(
    "answer",
    [
        (404, b"no"),
        (200, b"<html>"),
        (200, b"[1]"),
        (200, b'{"now": "x"}'),
        (200, b'{"now": NaN, "messages": 1}'),
        (200, b'{"now": 1, "messages": 1, "aircraft": 7}'),
        (200, b"[" * 100_000),
    ],
)
def test_an_answer_that_is_not_the_map_is_reported(web, answer):
    web.answer = answer
    watch = adsbmap.MapWatch(web.port)
    watch.check(1000.0, merged_messages=200)
    assert watch.report()["state"] == "not a map"
    assert str(web.port) in watch.problem()


def test_the_answer_is_bounded(web, monkeypatch):
    monkeypatch.setattr(adsbmap, "MAX_BYTES", 100)
    web.answer = doc(1000.0, 5, aircraft=50)
    watch = adsbmap.MapWatch(web.port)
    watch.check(1000.0, merged_messages=200)
    assert watch.report()["state"] == "not a map"


def test_a_server_that_never_finishes_costs_one_timeout(monkeypatch):
    import socket

    monkeypatch.setattr(adsbmap, "TIMEOUT", 0.3)
    with socket.create_server(("127.0.0.1", 0)) as listener:

        def drip():
            conn, _ = listener.accept()
            with conn:
                conn.sendall(b"HTTP/1.0 200 OK\r\n\r\n")
                for _ in range(40):  # a byte now and then resets a socket timeout
                    try:
                        conn.sendall(b" ")
                    except OSError:
                        return
                    time.sleep(0.1)

        threading.Thread(target=drip, daemon=True).start()
        watch = adsbmap.MapWatch(listener.getsockname()[1])
        start = time.monotonic()
        watch.check(1000.0, merged_messages=200)
    assert time.monotonic() - start < 1.5
    assert watch.report()["state"] == "not a map"


def test_the_map_is_asked_twice_a_minute(web):
    watch = adsbmap.MapWatch(web.port)
    web.paths.clear()
    web.answer = doc(1000.0, 1)
    for now in range(1000, 1060, 2):
        watch.poll(float(now), lambda: 5)
    assert len(web.paths) == 2
