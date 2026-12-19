"""Synthetic public directory records, no network or attached radio."""

import io
import json
import urllib.error
from email.message import Message

import pytest

from sdrdsp.rfmap import hearham


def row(**changes):
    return {
        "callsign": "TEST-1 ",
        "latitude": 46.5,
        "longitude": 7.0,
        "frequency": 145_625_000,
        "offset": -600_000,
        "mode": "FM ",
        "operational": 1,
        "restriction": "",
        **changes,
    }


def feed(*entries):
    return json.dumps(entries, ensure_ascii=False, indent=1).encode()


def test_streamed_names_and_multiple_modes():
    class SmallReads(io.BytesIO):
        def read(self, size):
            return super().read(min(size, 7))

    data = feed(
        row(description='Text }, { [ ] \\ " ü'),
        row(callsign="test-1", mode="DMR", latitude=46.500001),
        row(mode="FM"),
        row(frequency=439_500_000),
    )
    first, second = hearham._parse(SmallReads(data), len(data))
    assert first == dict(name="TEST-1", lat=46.5, lon=7.0, freq=145_625_000, mode="FM/DMR")
    assert second == {**first, "freq": 439_500_000, "mode": "FM"}


def test_ignore_inactive_restricted_or_unusable_entries():
    entries = [
        row(operational=0),
        row(operational=True),
        row(restriction=" CLOSED "),
        row(restriction=None),
        row(frequency=0),
        row(frequency=145.625),
        row(latitude=True),
        row(longitude=181),
        row(latitude=0, longitude=0),
        row(mode="x" * 25),
        row(callsign="??"),
        row(callsign="a" * 65),
        row(callsign="B\u202e2"),
        {},
    ]
    with pytest.raises(ValueError, match="no usable"):
        hearham._parse(io.BytesIO(feed(*entries)))
    assert len(hearham._parse(io.BytesIO(feed(*entries, row())))) == 1


@pytest.mark.parametrize(
    "tail",
    [
        b"",
        b"]x",
        b",]",
        b"{}",
        b",[]]",
        b',{"n":' + b"[" * 2000,
        b',{"x":"\xff"}]',
        b',{ "operational": 0, "operational": 1 }]',
        b',{"latitude":NaN}]',
        b",{x}]",
    ],
)
def test_malformed_tail_rejects_entire_response(tail):
    with pytest.raises(ValueError):
        hearham._parse(io.BytesIO(feed(row())[:-1] + tail))


def test_byte_row_and_count_limits(monkeypatch):
    data = feed(row())
    monkeypatch.setattr(hearham, "MAX_BYTES", len(data))
    assert len(hearham._parse(io.BytesIO(data))) == 1
    with pytest.raises(ValueError, match="exceeds"):
        hearham._parse(io.BytesIO(data + b" "))
    monkeypatch.setattr(hearham, "MAX_BYTES", len(data) * 3)
    monkeypatch.setattr(hearham, "MAX_ROWS", 1)
    with pytest.raises(ValueError, match="too many"):
        hearham._parse(io.BytesIO(feed(row(), row())))
    monkeypatch.setattr(hearham, "MAX_ROW_BYTES", 20)
    with pytest.raises(ValueError, match="record too large"):
        hearham._parse(io.BytesIO(data))


@pytest.mark.parametrize(
    ("status", "mime", "encoding", "length"),
    [
        (200, "application/json", "identity", None),
        (206, "application/json", "identity", None),
        (200, "text/html", "identity", None),
        (200, "application/json", "gzip", None),
        (200, "application/json", "identity", 10),
        (200, "application/json", "identity", "invalid"),
        (200, "application/json", "identity", hearham.MAX_BYTES + 1),
    ],
)
def test_fixed_endpoint_and_response_limits(monkeypatch, status, mime, encoding, length):
    response = io.BytesIO(feed(row()))
    response.status = status
    response.headers = Message()
    response.headers["Content-Type"] = mime + "; charset=UTF-8"
    response.headers["Content-Encoding"] = encoding
    if length is not None:
        response.headers["Content-Length"] = str(length)

    class Opener:
        def __init__(self, handler):
            assert handler.redirect_request() is None

        def open(self, request, timeout):
            assert request.full_url == "https://hearham.com/api/repeaters/v1"
            assert request.data is None
            assert request.get_header("Accept-encoding") == "identity"
            assert timeout == hearham.IO_TIMEOUT
            return response

    monkeypatch.setattr(hearham.urllib.request, "build_opener", Opener)
    if status == 200 and mime == "application/json" and encoding == "identity" and length is None:
        assert hearham.download()[0]["freq"] == 145_625_000
    else:
        with pytest.raises(ValueError):
            hearham.download()
    assert response.closed


@pytest.mark.parametrize("redirect", [True, False])
def test_network_errors_do_not_expose_response_body(monkeypatch, redirect):
    body = io.BytesIO(b"untrusted response")

    class Opener:
        def open(self, request, timeout):
            if redirect:
                raise urllib.error.HTTPError(request.full_url, 302, "moved", {}, body)
            raise TimeoutError

    monkeypatch.setattr(hearham.urllib.request, "build_opener", lambda handler: Opener())
    with pytest.raises(ValueError, match="HearHam"):
        hearham.download()
    if redirect:
        assert body.closed


def test_cache_automatic_directory_and_manual_precedence(tmp_path, monkeypatch):
    from sdrdsp import panel
    from sdrdsp.rfmap import store

    listings = hearham._parse(io.BytesIO(feed(row(), row(frequency=439500000), row(latitude=35))))
    monkeypatch.setattr(hearham, "download", lambda: listings)
    sites = panel._answer(type("Request", (), {"what": "rfmap-hearham"})())["sites"]
    f = tmp_path / "hearham.json"
    f.write_text(json.dumps(sites))

    def view(latitude=46.5, demo=False):
        return panel.rfmap(145e6, latitude, 7, 15000, 21, 3, 1000, tmp_path, demo)

    area = view()
    assert area["source"] == "none" and not area["emitters"]
    assert [r["source"] for r in area["repeaters"]["sites"]] == ["hearham", "hearham"]
    assert view(35)["repeaters"]["total"] == 1
    assert view(demo=True)["repeaters"]["total"] == 0
    store.import_text(
        tmp_path, "repeaters", "callsign,lat,lon,freq_mhz,mode\ntest-1,46.5,7,145.625,CW\n"
    )
    manual, auto = view()["repeaters"]["sites"]
    assert manual["mode"] == "CW" and auto["source"] == "hearham"
    assert store.remove(tmp_path, "repeaters")
    assert view()["repeaters"] == area["repeaters"]


def test_bad_cache_is_ignored(tmp_path, monkeypatch):
    f = tmp_path / "hearham.json"
    for body in [b"broken", b"{}", b"[null,{},123]", b"\xff"]:
        f.write_bytes(body)
        assert not list(hearham.cached(tmp_path))
    rows = hearham._parse(io.BytesIO(feed(row())))
    f.write_text(json.dumps(rows))
    assert len(list(hearham.cached(tmp_path))) == 1
    monkeypatch.setattr(hearham, "MAX_ROWS", 0)
    assert not list(hearham.cached(tmp_path))
    monkeypatch.setattr(hearham, "CACHE_BYTES", 2)
    assert not list(hearham.cached(tmp_path))


def test_exact_output_survives_a_dense_map(tmp_path, monkeypatch):
    from sdrdsp import panel
    from sdrdsp.rfmap import repeaters

    monkeypatch.setattr(repeaters, "MAX_MARKERS", 2)
    records = [
        dict(name="TEST", freq=freq, lat=lat, lon=7, mode="FM")
        for freq, lat in [(145000000, 46.51), (145100000, 46.52), (439500000, 46.55)]
    ]
    (tmp_path / "hearham.json").write_text(json.dumps(records))
    view = panel.rfmap(439500000, 46.5, 7, 15000, 21, 3, 1000, tmp_path, False)
    assert view["repeaters"]["total"] == 3
    assert [s["freq"] for s in view["repeaters"]["sites"]] == [439500000, 145000000]
