"""Live spectrum view: sdrdsp spectrum feeds shared between pages, leases, API."""

import asyncio
import base64
import json
import os
import subprocess
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import PY, wait_for
from sdrbox.commands import Settings
from sdrbox.inventory import SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import spectrum as sp

STATIONS = {
    "devices": {
        "rtl": {"match": {"driver": "rtlsdr", "serial": "1"}, "options": {"biastee": True}},
        "far": {"match": {"driver": "rtlsdr", "serial": "2"}},
        "blade": {"match": {"driver": "bladerf", "serial": "b"}},
        "gone": {"match": {"driver": "airspy", "serial": "x"}},
    },
    "stations": {
        "aprs": {"device": "rtl", "run": "decoder", "decoder": "direwolf", "freq": "144.8M",
                 "autostart": False},
        "ism": {"device": "far", "run": "decoder", "decoder": "rtl_433", "freq": "433.92M",
                "rate": "1M", "autostart": False},
    },
}  # fmt: skip
DEVICES = [
    {"driver": "rtlsdr", "serial": "1"},
    {"driver": "rtlsdr", "serial": "2", "remote": "tcp://pi:55132"},
    {"driver": "bladerf", "serial": "b"},
]

# Stands in for `sdrdsp spectrum`: a start line with its own argv, then rows.
FAKE = r"""
import json, sys, time
argv = sys.argv[1:]
if "--fail" in argv:
    print("sdrdsp: the radio sends no samples", file=sys.stderr); sys.exit(1)
print(json.dumps({"type": "start", "frequency": 1e8, "sample_rate": 2.4e6, "bins": 4,
                  "fps": 10, "source": "x", "argv": argv}), flush=True)
n = int(argv[argv.index("--rows") + 1]) if "--rows" in argv else 10**9
for i in range(n):
    print(json.dumps({"type": "row", "t": i, "min_db": -90, "max_db": -20, "data": "AAAA"}),
          flush=True)
    time.sleep(0.02)
print(json.dumps({"type": "end", "reason": "end of recording"}), flush=True)
"""


def fake_popen(argv, **kw):
    return subprocess.Popen([PY, "-c", FAKE, *argv], **kw)


@pytest.fixture
def setup(tmp_path):
    rec = tmp_path / "data" / "recordings"
    rec.mkdir(parents=True)
    meta = {"global": {"core:datatype": "cf32_le", "core:sample_rate": 1e6, "core:version": "1.0.0"},
            "captures": [{"core:sample_start": 0, "core:frequency": 144.6e6}], "annotations": []}  # fmt: skip
    (rec / "cap.sigmf-meta").write_text(json.dumps(meta))
    (rec / "cap.sigmf-data").write_bytes(bytes(8 * 1000))
    settings = Settings(data_dir=tmp_path / "data", sdrdsp_dir=Path("/opt/box"),
                        sdrdsp_python="python3")  # fmt: skip
    m = Manager(cfg.parse(STATIONS), SimulatedBackend(DEVICES), settings,
                supervisor=Supervisor(LeaseManager(), backoff=(0.05,)))  # fmt: skip
    ext = sp.SpectrumExtension(m, popen=fake_popen, linger=0.2, simulate=False, max_feeds=3)
    ext.attach(m)
    yield m, ext
    ext.stop()
    m.shutdown()


def drain(viewer, until="row", timeout=5.0):
    end = time.time() + timeout
    seen = []
    while time.time() < end:
        item = viewer.get(0.1)
        if item:
            seen.append(item)
            if item[0] == until:
                return seen
    raise AssertionError(f"no {until} event; got {seen}")


def test_plan_for_radios_recordings_and_simulation(setup):
    _m, ext = setup
    _, argv, params = ext.plan("device:rtl", {})
    assert argv[:6] == ["env", "PYTHONPATH=/opt/box", "python3", "-m", "sdrdsp", "spectrum"]
    assert argv[6:] == ["--source", "rtlsdr:serial=1", "--freq", "144800000", "--rate",
                        "2400000", "--bins", "1024", "--fps", "10", "--setting", "biastee=true"]  # fmt: skip
    assert params["device_key"] == "rtlsdr:1" and not params["simulated"]
    assert params["gain"] == "auto" and params["average"] == 4
    _, argv, params = ext.plan("device:far", {"freq": "145.5M", "gain": "20", "bins": "512"})
    assert "rtlsdr:serial=2,remote=tcp://pi:55132" in argv
    assert argv[argv.index("--rate") + 1] == "1000000"  # the station's rate
    assert argv[-6:] == ["--bins", "512", "--fps", "10", "--gain", "20"]
    assert params["gain"] == 20.0  # the page shows a fixed gain, so levels compare
    _, argv, params = ext.plan("device:rtl", {"average": "16", "gain": "-5"})
    assert argv[argv.index("--average") + 1] == "16" and params["average"] == 16
    assert argv[argv.index("--gain") + 1] == "-5"
    cid = ext.catalog.scan()[0]["id"]
    key, argv, params = ext.plan(f"capture:{cid}", {"fps": "5"})
    assert key == f"capture:{cid}" and "--loop" in argv and params["label"] == "cap"
    assert argv[argv.index("--source") + 1].startswith("file:") and "device_key" not in params
    ext._simulate = True
    _, argv, params = ext.plan("device:blade", {})
    assert "--simulate" in argv and "--source" not in argv and params["simulated"]
    # Every made-up radio but the first hears the same band in its own way.
    seen = [ext.plan(f"device:{name}", {})[1][-2:] for name, r in _m.resolved.items() if r.device]
    assert "--vary" not in seen[0] and all(tail[0] == "--vary" for tail in seen[1:])
    assert argv[argv.index("--freq") + 1] == "433920000"


def test_plan_of_a_signal_meter(setup):
    _, ext = setup
    _, argv, _ = ext.plan("device:far", {"freq": "145.75M", "near": "145.5M:100k"})
    assert argv[argv.index("--near") + 1] == "145500000:100000"
    # Not the station's 1 MS/s: every meter sees the same band width.
    assert argv[argv.index("--rate") + 1] == "2400000"
    _, argv, _ = ext.plan("device:far", {"freq": "145.75M", "near": "145.5M:100k", "rate": "2M"})
    assert argv[argv.index("--rate") + 1] == "2000000"


def test_plan_follows_the_radios_boards_clock_and_rates(tmp_path):
    """A bladeRF with an XB-200 shows 2 m, an Airspy with a SpyVerter shows
    HF through it, the RTL's ppm reaches the view, and each radio is offered
    only rates its driver takes (an Airspy at 2.4 MS/s silently keeps 10)."""
    conf = cfg.parse({
        "devices": {
            "blade": {"match": {"driver": "bladerf", "serial": "b"}, "options": {"xb200": "auto"}},
            "spy": {"match": {"driver": "airspy", "serial": "a"}, "upconverter": "spyverter"},
            "rtl": {"match": {"driver": "rtlsdr", "serial": "1"}, "ppm": 1.5},
        },
        "stations": {},
    })  # fmt: skip
    devs = [{"driver": "bladerf", "serial": "b"}, {"driver": "airspy", "serial": "a"},
            {"driver": "rtlsdr", "serial": "1"}]  # fmt: skip
    m = Manager(
        conf,
        SimulatedBackend(devs),
        Settings(data_dir=tmp_path),
        supervisor=Supervisor(LeaseManager()),
    )
    ext = sp.SpectrumExtension(m, popen=fake_popen, simulate=False)
    try:
        _, argv, _ = ext.plan("device:blade", {"freq": "144.8M"})
        assert argv[argv.index("--freq") + 1] == "144800000" and "xb200=auto" in argv
        _, argv, _ = ext.plan("device:spy", {"freq": "7.1M", "rate": "2.5M"})
        assert argv[argv.index("--upconverter") + 1] == "120000000"
        _, argv, _ = ext.plan("device:spy", {"freq": "100M", "rate": "2.5M"})
        assert "--upconverter" not in argv  # VHF goes straight in, as the stations do
        _, argv, _ = ext.plan("device:rtl", {"freq": "100M"})
        assert argv[argv.index("--ppm") + 1] == "1.5"
        devices = {d["name"]: d for d in ext.sources()["devices"]}
        assert devices["blade"]["min_freq"] == 60e3
        assert devices["spy"]["min_freq"] < 1e6
        assert 2.4e6 not in devices["spy"]["rates"] and 2.5e6 in devices["spy"]["rates"]
        assert max(devices["rtl"]["rates"]) <= 3.2e6
    finally:
        ext.stop()
        m.shutdown()


@pytest.mark.parametrize(
    "source,q,match,status",
    [
        ("device:nope", {}, "unknown device", 404),
        ("device:gone", {}, "gone", 409),
        ("capture:nope", {}, "no capture", 404),
        ("thing:x", {}, "source must be", 400),
        ("device:blade", {"freq": "100M"}, "outside the bladerf range", 400),
        ("device:rtl", {"rate": "50M"}, "rate must be", 400),
        ("device:rtl", {"bins": "1000"}, "bins must be", 400),
        ("device:rtl", {"fps": "100"}, "fps must be", 400),
        ("device:rtl", {"bins": "many"}, "bins must be", 400),
        ("device:rtl", {"fps": "fast"}, "fps must be", 400),
        ("device:rtl", {"fps": "nan"}, "fps must be", 400),
        ("device:rtl", {"freq": "abc"}, "frequency", 400),
        ("device:rtl", {"gain": "loud"}, "gain", 400),
        ("device:rtl", {"gain": "nan"}, "gain must be auto", 400),
        ("device:rtl", {"gain": "inf"}, "gain must be auto", 400),
        ("device:rtl", {"gain": "500"}, "gain must be auto", 400),
        ("device:rtl", {"near": "145.5M"}, "near: FREQ:SPAN", 400),
        ("device:rtl", {"near": "x:100k"}, "near: FREQ:SPAN", 400),
        ("device:rtl", {"near": "145.5M:nan"}, "near", 400),
        ("device:rtl", {"near": "145.5M:5k"}, "near: the span must be", 400),
        ("device:rtl", {"average": "0"}, "average must be", 400),
        ("device:rtl", {"average": "64"}, "average must be", 400),
        ("device:rtl", {"average": "lots"}, "average must be", 400),
    ],
)
def test_plan_rejects(setup, source, q, match, status):
    _, ext = setup
    with pytest.raises(sp.SpectrumError, match=match) as e:
        ext.plan(source, q)
    assert e.value.status == status


def test_feed_is_shared_takes_the_lease_and_stops_after_the_last_page(setup):
    m, ext = setup
    feed, a = ext.open("device:rtl", {})
    assert m.leases.holder("rtlsdr:1") == sp.OWNER
    kinds = [k for k, _ in drain(a)]
    assert kinds[0] == "start"
    feed2, b = ext.open("device:rtl", {})
    assert feed2 is feed
    start = drain(b, "start")
    assert json.loads(start[0][1])["label"] == "rtl"  # late pages get the header first
    assert ext.status()["feeds"][0]["viewers"] == 2
    ext.close(feed, a)
    time.sleep(0.4)
    assert feed.proc.poll() is None  # one page still watches
    ext.close(feed, b)
    assert wait_for(lambda: feed.proc.poll() is not None and not ext.feeds, 5)
    assert m.leases.holder("rtlsdr:1") is None


def test_viewer_budget_is_atomic_and_released(setup):
    _m, ext = setup
    ext.max_viewers = 1
    feed, viewer = ext.open("device:rtl", {})
    with pytest.raises(sp.SpectrumError, match="1 spectrum viewers already open") as error:
        ext.open("device:rtl", {})
    assert error.value.status == 429
    ext.close(feed, viewer)
    ext.close(feed, viewer)  # cleanup is deliberately idempotent
    feed2, viewer2 = ext.open("device:rtl", {})
    assert feed2 is feed
    ext.close(feed2, viewer2)


def test_page_coming_back_within_linger_keeps_the_feed(setup):
    _, ext = setup
    feed, a = ext.open("device:rtl", {})
    drain(a)
    ext.close(feed, a)
    feed2, b = ext.open("device:rtl", {})
    time.sleep(0.4)
    assert feed2 is feed and feed.proc.poll() is None
    ext.close(feed, b)


def test_retune_restarts_for_everyone(setup):
    _, ext = setup
    feed, a = ext.open("device:rtl", {})
    drain(a)
    feed2, b = ext.open("device:rtl", {"freq": "145M"})
    assert feed2 is not feed
    kinds = [k for k, _ in drain(a, "end")]
    assert "end" in kinds
    assert "--freq" in feed2.argv and "145000000" in feed2.argv
    ext.close(feed2, b)


def test_station_start_preempts_the_view(setup):
    m, ext = setup
    _feed, a = ext.open("device:rtl", {})
    drain(a)
    m.settings = replace(m.settings, demo=True)  # stand-in decoders, no real direwolf
    m.start_station("aprs")
    seen = drain(a, "end")
    assert json.loads(seen[-1][1])["reason"] == "station aprs started on this radio"
    assert m.leases.holder("rtlsdr:1") == "aprs"
    with pytest.raises(sp.SpectrumError, match="in use by station aprs") as e:
        ext.open("device:rtl", {})
    assert e.value.status == 409
    src = {d["name"]: d for d in ext.sources()["devices"]}
    assert not src["rtl"]["ok"] and "aprs" in src["rtl"]["why"] and src["rtl"]["station"] == "aprs"


def test_free_preempts_and_other_holders_block(setup):
    m, ext = setup
    _feed, a = ext.open("device:far", {})
    drain(a)
    m.free_device("far")
    assert json.loads(drain(a, "end")[-1][1])["reason"] == "the radio was freed"
    m.leases.acquire("bladerf:b", "tdoa")
    with pytest.raises(sp.SpectrumError, match="held by tdoa"):
        ext.open("device:blade", {})
    assert {d["name"]: d for d in ext.sources()["devices"]}["blade"]["why"] == "held by tdoa"


def test_simulated_views_never_take_radios(setup):
    m, ext = setup
    ext._simulate = True
    m.settings = replace(m.settings, demo=True)  # stand-in decoders, no real direwolf
    m.start_station("aprs")
    feed, a = ext.open("device:rtl", {})  # the stand-in station keeps running
    drain(a)
    assert m.leases.holder("rtlsdr:1") == "aprs"
    m.start_station("aprs")  # restart: the simulated view is left alone
    assert feed.proc.poll() is None
    ext.close(feed, a)


def test_errors_reach_the_page_and_limits(setup):
    m, ext = setup
    ext.popen = lambda argv, **kw: fake_popen([*argv, "--fail"], **kw)
    _feed, a = ext.open("device:rtl", {})
    seen = drain(a, "error")
    assert "no samples" in json.loads(seen[-1][1])["error"]
    assert wait_for(lambda: m.leases.holder("rtlsdr:1") is None, 5)
    ext.popen = fake_popen
    opened = [ext.open(s, {}) for s in ("device:rtl", "device:far", "device:blade")]
    with pytest.raises(sp.SpectrumError, match="already run") as e:
        ext.open(f"capture:{ext.catalog.scan()[0]['id']}", {})
    assert e.value.status == 429
    for f, v in opened:
        ext.close(f, v)

    def broken(argv, **kw):
        raise OSError("no such file")

    ext.stop()
    assert wait_for(lambda: not ext.feeds, 5)
    ext.popen = broken
    with pytest.raises(sp.SpectrumError, match="cannot run sdrdsp"):
        ext.open("device:rtl", {})
    assert m.leases.holder("rtlsdr:1") is None


@pytest.mark.parametrize("pipe", ["stdout", "stderr"])
def test_unterminated_spectrum_child_line_is_bounded_and_killed(setup, pipe):
    _m, ext = setup
    target = "sys.stdout.buffer" if pipe == "stdout" else "sys.stderr.buffer"
    code = (
        "import sys,time\n"
        f"{target}.write(b'x' * ({sp.MAX_OUTPUT_LINE_BYTES} + 1))\n"
        f"{target}.flush()\n"
        "time.sleep(60)\n"
    )
    ext.popen = lambda argv, **kwargs: subprocess.Popen([PY, "-c", code], **kwargs)
    feed, viewer = ext.open("device:rtl", {})
    error = json.loads(drain(viewer, "error")[-1][1])["error"]
    assert f"sdrdsp {pipe} line exceeded {sp.MAX_OUTPUT_LINE_BYTES} bytes" == error
    assert wait_for(lambda: feed.proc.poll() is not None and not ext.feeds, 5)
    ext.close(feed, viewer)


def test_spectrum_stderr_tail_has_line_and_count_caps(setup):
    _m, ext = setup
    code = (
        "import sys\nfor i in range(20): print(str(i) + 'x' * 5000, file=sys.stderr)\nsys.exit(1)\n"
    )
    ext.popen = lambda argv, **kwargs: subprocess.Popen([PY, "-c", code], **kwargs)
    feed, viewer = ext.open("device:rtl", {})
    drain(viewer, "error")
    assert len(feed._err) == sp.STDERR_LINES
    assert all(len(line) <= sp.STDERR_LINE_CHARS for line in feed._err)
    assert wait_for(lambda: not ext.feeds, 5)
    ext.close(feed, viewer)


def test_recording_end_is_passed_on(setup):
    _, ext = setup
    ext.popen = lambda argv, **kw: fake_popen([*argv, "--rows", "2"], **kw)
    cid = ext.catalog.scan()[0]["id"]
    _feed, a = ext.open(f"capture:{cid}", {})
    seen = drain(a, "end")
    assert [k for k, _ in seen].count("row") == 2
    assert json.loads(seen[-1][1])["reason"] == "end of recording"
    assert wait_for(lambda: not ext.feeds, 5)


def test_slow_page_loses_old_rows_only():
    v = sp.Viewer()
    for i in range(sp.QUEUE_ROWS + 10):
        v.put("row", str(i))
    first = v.get(0.1)
    assert first == ("row", "10")


def test_sources_lists_radios_and_recordings(setup):
    _, ext = setup
    res = ext.sources()
    devs = {d["name"]: d for d in res["devices"]}
    assert devs["rtl"]["ok"] and devs["rtl"]["freq"] == 144.8e6
    assert devs["rtl"]["stations"] == [{"name": "aprs", "freq": 144800000}]
    assert devs["far"]["rate"] == 1e6 and devs["blade"]["freq"] == 433.92e6
    assert not devs["gone"]["ok"] and not devs["gone"]["present"]
    assert res["captures"][0]["name"] == "cap" and res["captures"][0]["sample_rate"] == 1e6
    assert res["simulated"] is False and 1024 in res["bins"] and max(res["bins"]) == 16384
    bands = {b["id"]: b for b in res["bands"]}
    assert (bands["2m"]["start"], bands["2m"]["stop"]) == (144e6, 146e6)
    assert bands["40m"]["group"] == "Shortwave" and bands["2m"]["group"] == "Amateur"
    assert all(0 < b["start"] < b["stop"] <= 6e9 and b["label"] for b in res["bands"])
    # Somebody who looks for Polycom does not know that it is TETRAPOL.
    polycom = next(b for b in res["bands"] if "Polycom" in b["label"])
    assert (polycom["start"], polycom["stop"]) == (390e6, 395e6)
    assert {"tetra-420", "dmr-uhf"} <= {
        b["id"] for b in res["bands"] if b["group"] == polycom["group"]
    }


def test_the_finest_row_fits_the_line_limit():
    """A row is one JSON line with a byte per bin in base64."""
    row = {"type": "row", "t": 123456.789, "min_db": -123.4, "max_db": -100.1,
           "floor_dbfs_hz": -170.1234, "peak_dbfs": -100.1234,
           "data": base64.b64encode(bytes(max(sp.BINS))).decode()}  # fmt: skip
    assert len(json.dumps(row)) < sp.MAX_OUTPUT_LINE_BYTES * 0.9


def test_api(setup):
    _m, ext = setup
    app = FastAPI()
    ext.routes(app)
    c = TestClient(app)
    assert c.get("/api/spectrum/sources").json()["devices"]
    r = c.get("/api/spectrum/stream", params={"source": "device:nope"})
    assert r.status_code == 404 and "unknown device" in r.json()["detail"]
    with c.stream("GET", "/api/spectrum/stream", params={"source": "device:rtl", "once": 1}) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        body = "".join(r.iter_text())
    assert "event: start" in body and "event: row" in body
    assert '"label": "rtl"' in body
    # The feed may close between the two reads: compare the shape, not the moment.
    assert set(c.get("/api/spectrum").json()) == set(ext.status())
    assert wait_for(lambda: not ext.feeds, 5)


def test_api_header_send_failure_releases_spectrum_viewer(setup):
    """A disconnect while sending headers must not bypass generator cleanup."""
    from starlette.requests import ClientDisconnect

    _m, ext = setup
    app = FastAPI()
    ext.routes(app)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/spectrum/stream",
        "raw_path": b"/api/spectrum/stream",
        "query_string": b"source=device%3Artl&once=true",
        "root_path": "",
        "headers": [(b"host", b"testserver")],
        "client": ("127.0.0.1", 1234),
        "server": ("127.0.0.1", 80),
    }

    async def call():
        async def receive():
            await asyncio.Event().wait()

        async def send(message):
            if message["type"] == "http.response.start":
                raise OSError("client disappeared")

        await app(scope, receive, send)

    with pytest.raises(ClientDisconnect):
        asyncio.run(call())
    assert ext._viewers == set()


def test_a_viewer_who_leaves_while_rows_flow_frees_the_radio(setup):
    """uvicorn says spec 2.4 and then drops what it sends to a closed
    connection without an error, so the stream itself has to ask."""
    _m, ext = setup
    app = FastAPI()
    ext.routes(app)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/spectrum/stream",
        "raw_path": b"/api/spectrum/stream",
        "query_string": b"source=device%3Artl",
        "root_path": "",
        "headers": [(b"host", b"testserver")],
        "client": ("127.0.0.1", 1234),
        "server": ("127.0.0.1", 80),
    }

    async def call():
        gone = asyncio.Event()

        async def receive():
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if b"event: row" in message.get("body", b""):
                gone.set()

        await asyncio.wait_for(app(scope, receive, send), 10)

    asyncio.run(call())
    assert ext._viewers == set()
    assert wait_for(lambda: not ext.feeds, 5)


def test_cancelled_open_eventually_releases_worker_result(setup):
    """Cancelling a to-thread waiter cannot orphan its later viewer/lease."""
    _m, ext = setup
    started, proceed, finished = threading.Event(), threading.Event(), threading.Event()
    real_open = ext.open

    def blocked_open(source, query):
        started.set()
        assert proceed.wait(5)
        result = real_open(source, query)
        finished.set()
        return result

    ext.open = blocked_open

    async def call():
        task = asyncio.create_task(ext.open_for_stream("device:rtl", {}))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        proceed.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await asyncio.to_thread(finished.wait, 5)
        for _ in range(100):
            if not ext._viewers:
                break
            await asyncio.sleep(0.01)
        assert ext._viewers == set()

    asyncio.run(call())
    assert wait_for(lambda: not ext.feeds, 5)


def test_extension_wiring():
    args = type("A", (), {"no_spectrum": True})()
    assert sp.make_extension(args, None, None) is None
    import argparse

    p = argparse.ArgumentParser()
    sp.add_serve_args(p)
    assert p.parse_args(["--no-spectrum"]).no_spectrum


def test_retune_keeps_the_radio_when_the_old_feed_exits_late(setup):
    """A retune reopens the radio under the same owner; the old feed's exit,
    whenever it comes, must not free the lease the new feed holds."""
    m, ext = setup
    old, a = ext.open("device:rtl", {})
    drain(a)
    new, b = ext.open("device:rtl", {"gain": "20"})  # retuned: a new feed
    assert new is not old
    drain(b)
    assert wait_for(lambda: old.done is not None, 5)
    old.on_exit(old)  # the old feed's exit arriving (again) after the retune
    assert m.leases.holder("rtlsdr:1") == sp.OWNER and new.proc.poll() is None
    ext.close(new, b)
    assert wait_for(lambda: m.leases.holder("rtlsdr:1") is None, 5)


def test_a_meter_reads_along_while_a_station_records(setup, tmp_path):
    """The radio stays with the recording: whoever turns the dish sees its level."""
    m, ext = setup
    m.config.stations["pass"] = cfg.parse(
        {**STATIONS, "stations": {"pass": {"device": "rtl", "run": "recorder", "freq": "1691M"}}}
    ).stations["pass"]
    started = time.time() - 5
    job = SimpleNamespace(name="pass", state="running", started_at=started, argv=["x", "metop-b"])
    m.supervisor.active_on = lambda key: [job] if key == "rtlsdr:1" else []
    asked = {"near": "1691M:441k"}
    row = next(d for d in ext.sources()["devices"] if d["name"] == "rtl")
    assert not row["ok"] and row["recording"] is None  # it has not written anything yet
    folder = tmp_path / "data" / "iq" / f"{datetime.now(UTC):%Y-%m-%d}"
    folder.mkdir(parents=True)

    def file(name, age=0.0):
        meta = {"global": {"core:datatype": "ci16_le", "core:sample_rate": 2.4e6},
                "captures": [{"core:frequency": 1691e6}]}  # fmt: skip
        (folder / f"{name}.sigmf-meta").write_text(json.dumps(meta))
        data = folder / f"{name}.sigmf-data"
        data.write_bytes(bytes(400))
        os.utime(data, (time.time() - age,) * 2)
        return folder / f"{name}.sigmf-meta"

    mine = file("20260101T000000Z_rtlsdr_1691.0000MHz_metop-b")
    file("20260101T000001Z_airspy_1691.0000MHz_other")  # another radio's
    file("20250101T000000Z_rtlsdr_1691.0000MHz_metop-b", age=3600)  # an earlier pass
    row = next(d for d in ext.sources()["devices"] if d["name"] == "rtl")
    assert row["recording"] == {"station": "pass", "freq": 1691e6, "rate": 2.4e6}
    key, argv, params = ext.plan("device:rtl", asked)
    assert key == "recording:rtl" and "device_key" not in params
    assert argv[argv.index("--source") + 1] == f"growing:{mine}"
    feed, viewer = ext.open("device:rtl", asked)  # no lease is taken from the station
    drain(viewer)
    ext.close(feed, viewer)
    # HRPT is wider than this recording: the meter takes the middle, and keeps some noise.
    _, argv, _ = ext.plan("device:rtl", {"near": "1691M:2.7M"})
    assert argv[argv.index("--near") + 1] == "1691000000:1680000"
    # The picture of the band is not read from a file that grows.
    assert "growing" not in " ".join(ext.plan("device:rtl", {})[1])
    job.state = "stopping"
    assert ext.plan("device:rtl", asked)[0] == "device:rtl"


def test_a_meter_for_a_wide_signal_takes_a_rate_that_holds_it(setup):
    _, ext = setup
    for near, rate in (("1691M:441k", "2400000"), ("1701.3M:3.5M", "5000000")):
        _, argv, _ = ext.plan("device:blade", {"freq": "1701.5M", "near": near})
        assert float(argv[argv.index("--rate") + 1]) >= float(rate)
    # A stick takes 2.4 MS/s and no more.
    _, argv, _ = ext.plan("device:rtl", {"freq": "1700.25M", "near": "1700M:2.7M"})
    assert argv[argv.index("--near") + 1] == "1700000000:1680000"


def test_two_panels_ask_for_the_sources_at_the_same_time(setup):
    """The Spectrum page asks twice as it opens. Only one may walk through the recordings, but both
    get the radios, and the recordings too."""
    _, ext = setup
    first = ext.sources()["captures"]
    assert first
    with ext.catalog._reserve_scan():  # the other one is at it
        res = ext.sources()
    assert res["devices"] and res["captures"] == first


def test_sources_wait_for_the_first_look_at_the_recordings(setup):
    _, ext = setup
    held, let_go = threading.Event(), threading.Event()

    def other():
        with ext.catalog._reserve_scan():
            held.set()
            let_go.wait(10)

    worker = threading.Thread(target=other)
    worker.start()
    assert held.wait(5)
    threading.Timer(0.2, let_go.set).start()
    try:
        assert ext.sources()["captures"]
    finally:
        let_go.set()
        worker.join(5)


def test_sources_do_not_wait_for_ever_for_the_recordings(setup, monkeypatch):
    _, ext = setup
    monkeypatch.setattr(sp, "CAPTURES_WAIT_S", 0.1, raising=False)
    with ext.catalog._reserve_scan():
        res = ext.sources()
        with pytest.raises(sp.SpectrumError) as busy:
            ext.plan("capture:unknown", {})
    assert res["devices"] and res["captures"] == []
    assert busy.value.status == 429
