"""The dashboard never needs the network to test catalogue behavior."""

import io
import json
import threading
import urllib.error
import urllib.request
import urllib.response
from concurrent.futures import ThreadPoolExecutor
from email.message import Message

import pytest

from sdrbox import hamdownlinks as ham
from sdrbox import processio

ISS = 25544
ACTIVE = {
    "norad_cat_id": ISS,
    "alive": True,
    "status": "active",
    "unconfirmed": False,
    "description": "Mode V APRS",
    "downlink_low": 145_825_000,
    "downlink_high": None,
    "mode": "AFSK",
    "uplink_low": 145_200_000,
}


def test_confirmed_exact_downlinks_only():
    bad = [
        {"norad_cat_id": ISS + 1},
        {"norad_cat_id": str(ISS)},
        {"norad_cat_id": float(ISS)},
        {"status": "inactive"},
        {"alive": 1},
        {"unconfirmed": True},
        {"unconfirmed": 0},
        {"downlink_low": None},
        {"downlink_low": True},
        {"downlink_low": "145800000"},
        {"downlink_low": 1e8},
        {"downlink_low": 1},
        {"downlink_low": ham.MAX_HZ + 1},
        {"downlink_high": ham.MAX_HZ + 1},
        {"downlink_high": 145_800_000},
        {"downlink_high": []},
    ]
    rows = [None, [], {}, {**ACTIVE, "downlink_high": ACTIVE["downlink_low"]}]
    rows.extend({**ACTIVE, "mode": str(i), **row} for i, row in enumerate(bad))
    chosen = {**ACTIVE, "service": "Amateur", "mode": "afsk", "description": "APRS"}
    band = {**ACTIVE, "downlink_high": 145_900_000, "mode": "FM"}
    rows.extend([chosen, band])
    data = ham._parse(ISS, json.dumps(rows))
    assert data["norad"] == ISS and isinstance(data["fetched"], float)
    assert data["downlinks"] == [
        {"freq": 145_825_000, "high": None, "mode": "afsk", "description": "APRS"},
        {"freq": 145_825_000, "high": 145_900_000, "mode": "FM", "description": "Mode V APRS"},
    ]


def test_how_far_off_observers_found_a_transmitter():
    rows = [
        {**ACTIVE, "downlink_low": 437_150_000 + k, "downlink_drift": drift}
        for k, drift in enumerate((-8006, 0, None, "5", True, ham.MAX_DRIFT + 1))
    ]
    got = ham._parse(ISS, json.dumps(rows))["downlinks"]
    assert [d.get("drift_hz") for d in got] == [-3500, None, None, None, None, None]


def test_missing_confirmation_and_empty_set():
    row = dict(ACTIVE)
    del row["unconfirmed"]
    data = ham._parse(ISS, json.dumps([row]))
    assert data["downlinks"] == [] and "No confirmed" in data["note"]


def test_list_and_text_limits_with_amateur_priority():
    rows = [{**ACTIVE, "downlink_low": 100_000_000 + i} for i in range(ham.MAX_ROWS)]
    rows[-1].update(service="Amateur", description="\ud800\u202e\n" + "a" * 500, mode="b" * 200)
    data = ham._parse(ISS, json.dumps(rows))
    assert len(data["downlinks"]) == ham.MAX_DOWNLINKS
    first = data["downlinks"][0]
    assert first["freq"] == rows[-1]["downlink_low"]
    assert first["description"].isprintable() and len(first["description"]) <= 120
    assert len(first["mode"]) == 24 and "Showing" in data["note"]
    json.dumps(data, ensure_ascii=False).encode()
    with pytest.raises(ValueError):
        ham._parse(ISS, json.dumps([*rows, ACTIVE]))


def fake_transport(monkeypatch, payload=b"[]", status=200, **headers):
    calls = []
    real_opener = urllib.request.build_opener
    meta = Message()
    for k, v in {"Content-Type": "application/json", **headers}.items():
        meta[k] = v
    stream = io.BytesIO(payload)

    class FakeHTTPS(urllib.request.HTTPSHandler):
        def https_open(self, req):
            calls.append((req.full_url, req.timeout))
            assert len(calls) == 1, "redirect followed"
            response = urllib.response.addinfourl(stream, meta, req.full_url, code=status)
            response.msg = "test"
            return response

    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        lambda handler: real_opener(handler, FakeHTTPS(), urllib.request.ProxyHandler({})),
    )
    return calls, stream


def test_only_fixed_host_and_no_redirects(monkeypatch):
    calls, stream = fake_transport(monkeypatch, status=302, Location="https://other.invalid/")
    with pytest.raises(urllib.error.HTTPError):
        ham._download(ISS)
    assert stream.closed
    assert calls == [
        ("https://db.satnogs.org/api/transmitters/?satellite__norad_cat_id=25544&format=json", 5)
    ]


@pytest.mark.parametrize(
    "payload,headers",
    [
        (b"[]", {"Content-Length": str(ham.MAX_BYTES + 1)}),
        (b"[]", {"Content-Length": "3"}),
        (b"[]", {"Content-Encoding": "gzip"}),
        (b"[]", {"Content-Type": "text/html"}),
        (b"x" * (ham.MAX_BYTES + 1), {}),
        (b"\xff", {}),
    ],
)
def test_invalid_http_response_closes_stream(monkeypatch, payload, headers):
    _, stream = fake_transport(monkeypatch, payload, **headers)
    with pytest.raises(ValueError):
        ham._download(ISS)
    assert stream.closed


def test_exact_size_accepted(monkeypatch):
    payload = b"[]".ljust(ham.MAX_BYTES)
    _, stream = fake_transport(monkeypatch, payload)
    assert ham._download(ISS) == payload
    assert stream.closed


@pytest.mark.parametrize("bad", [0, True, 1.0, "25544", None, 1_000_000_000])
def test_bad_input_never_launches_worker(monkeypatch, bad):
    monkeypatch.setattr(ham, "_fetch", lambda _: pytest.fail("attempted lookup"))
    with pytest.raises(LookupError, match="NORAD"):
        ham.Catalogue().lookup(bad)


@pytest.mark.parametrize(
    "response",
    [
        processio.ProcessOutput(1, "[]", "private"),
        processio.ProcessOutput(0, "[]", "private", timed_out=True),
        processio.ProcessOutput(0, "[]", "private", error="overflow"),
        processio.ProcessOutput(0, '{"detail":"private"}', ""),
        processio.ProcessOutput(0, "[not JSON]", ""),
        processio.ProcessOutput(0, "[" * 5000 + "]" * 5000, ""),
        OSError("private"),
    ],
)
def test_worker_bounds_safe_failure_and_retry(monkeypatch, response):
    calls = []
    now = [100.0]
    monkeypatch.setattr(ham, "monotonic", lambda: now[0])

    def fake(argv, *, env, timeout, stdout_limit, stderr_limit):
        assert argv == [ham.sys.executable, "-I", "-S", ham.__file__]
        assert env["SDRBOX_SATNOGS_NORAD"] == str(ISS) and timeout == 10
        assert stdout_limit == ham.MAX_BYTES and stderr_limit == 4096
        calls.append(argv)
        if len(calls) == 1:
            if isinstance(response, OSError):
                raise response
            return response
        return processio.ProcessOutput(0, "[]", "")

    monkeypatch.setattr(processio, "bounded_run", fake)
    catalogue = ham.Catalogue()
    with pytest.raises(LookupError, match="SatNOGS") as exc:
        catalogue.lookup(ISS)
    assert "private" not in str(exc.value)
    now[0] += ham.FAILURE_COOLDOWN - 1
    with pytest.raises(LookupError, match="Wait"):
        catalogue.lookup(42)
    now[0] += 1
    assert catalogue.lookup(ISS)["downlinks"] == []
    assert len(calls) == 2


def test_cache_expiration_isolation_and_lru(monkeypatch):
    calls = []
    now = [0.0]
    monkeypatch.setattr(ham, "monotonic", lambda: now[0])

    def fetch(i):
        calls.append(i)
        return json.dumps([{**ACTIVE, "norad_cat_id": i}])

    monkeypatch.setattr(ham, "_fetch", fetch)
    catalogue = ham.Catalogue()
    first = catalogue.lookup(1)
    first["downlinks"].clear()
    assert catalogue.lookup(1)["downlinks"]
    with pytest.raises(LookupError, match="Wait"):
        catalogue.lookup(2)
    for i in range(2, ham.MAX_SATELLITES + 1):
        now[0] += ham.COOLDOWN
        catalogue.lookup(i)
    catalogue.lookup(1)
    now[0] += ham.COOLDOWN
    catalogue.lookup(ISS)
    assert catalogue.lookup(1)["downlinks"] and calls.count(1) == 1
    now[0] += ham.COOLDOWN
    catalogue.lookup(2)
    assert calls.count(2) == 2
    now[0] = ham.TTL
    catalogue.lookup(1)
    assert calls.count(1) == 2


def test_concurrent_miss_fails_fast_but_cached_results_work(monkeypatch):
    started, release = threading.Event(), threading.Event()

    def fetch(norad):
        if norad == ISS:
            started.set()
            assert release.wait(4)
        return "[]"

    monkeypatch.setattr(ham, "_fetch", fetch)
    monkeypatch.setattr(ham, "COOLDOWN", 0)
    catalogue = ham.Catalogue()
    cached = catalogue.lookup(1)
    with ThreadPoolExecutor(max_workers=1) as executor:
        running = executor.submit(catalogue.lookup, ISS)
        try:
            assert started.wait(2)
            with pytest.raises(LookupError, match="progress"):
                catalogue.lookup(2)
            assert catalogue.lookup(1) == cached
        finally:
            release.set()
        assert running.result(timeout=2)["norad"] == ISS
    assert catalogue.lookup(2)["norad"] == 2


def test_brackets_inside_descriptions_do_not_consume_nesting_budget():
    description = 'Mode "A" \\ ' + "[{" * ham.MAX_DEPTH
    data = ham._parse(ISS, json.dumps([{**ACTIVE, "description": description}]))
    assert data["downlinks"][0]["description"] == description
