"""The live check's outage policy, using only local responses and fake workers."""

import errno
import http.client
import io
import json
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tools import check_live_sources as live

PRIVATE = "untrusted | remote detail"
FIXTURES = Path(__file__).parent / "fixtures" / "spacewx"


def http_error(code):
    return urllib.error.HTTPError("https://example.invalid", code, PRIVATE, {}, None)


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """No provider can be reached. Exercise the parsers' actual transport wrappers."""
    from sdrbox import processio

    def unreachable(*args, **kwargs):
        raise urllib.error.URLError(PRIVATE)

    def worker(argv, **kwargs):
        name = {"rfmap-hearham": "HearHam", "rfmap-oevsv": "ÖVSV"}[argv[-1]]
        assert kwargs["timeout"] == 45
        assert kwargs["stdout_limit"] == 8 << 20 and kwargs["stderr_limit"] == 4096
        reply = json.dumps({"error": f"could not download the {name} directory"})
        return processio.ProcessOutput(1, reply, PRIVATE)

    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.delenv("SDRDSP_OVERPASS", raising=False)
    monkeypatch.setattr(sys, "argv", ["check_live_sources.py"])
    monkeypatch.setattr(urllib.request, "urlopen", unreachable)
    monkeypatch.setattr(live, "bounded_run", worker)
    monkeypatch.setattr(
        processio,
        "bounded_run",
        lambda *a, **kw: processio.ProcessOutput(live.hamdownlinks.UNAVAILABLE, "", PRIVATE),
    )
    return summary


def test_all_sources_offline_warn_and_continue(offline, capsys):
    assert live.main() == 0
    log = capsys.readouterr().out
    assert PRIVATE not in log and "FAILED" not in log and "EMPTY" not in log
    assert log in offline.read_text()
    for name in [
        *live.sources.SOURCES,
        *("spacewx " + n for n in (*live.spacewx.SOURCES, *live.spacewx.LOCAL_SOURCES)),
        "SatNOGS ISS",
        "HearHam",
        "ÖVSV",
        "place search",
        "AGCOM extract of Milan",
        *("register " + n for n, r in live.registers.REGISTERS.items() if "url" in r),
        *(url.split("/")[2] for url in live.rf.OVERPASS_SERVERS),
        "copernicus GLO-90",
    ]:
        assert any(
            line.startswith(f"| {name} |") and "WARN" in line for line in log.splitlines()
        ), name


@pytest.mark.parametrize("code,expected", [(408, 0), (429, 0), (503, 0), (404, 1)])
def test_register_wrapped_http_error(offline, monkeypatch, code, expected):
    urls = tuple(r["url"] for r in live.registers.REGISTERS.values() if "url" in r)

    def open_request(request, **kwargs):
        if getattr(request, "full_url", "").startswith(urls):
            raise http_error(code)
        raise ConnectionRefusedError(PRIVATE)

    monkeypatch.setattr(urllib.request, "urlopen", open_request)
    assert live.main() == expected
    rows = [line for line in offline.read_text().splitlines() if line.startswith("| register ")]
    assert rows and all(("FAILED" if expected else "WARN") in row for row in rows)
    assert PRIVATE not in offline.read_text()


@pytest.mark.parametrize("code,said", [(403, "WARN: unavailable (HTTP 403"), (404, "FAILED")])
def test_acma_may_refuse_a_runner(offline, monkeypatch, code, said):
    """Its register can come by hand then. A page that is gone is another matter."""
    ours = (live.registers.ACMA, live.registers.ACMA_DATA)

    def open_request(request, **kwargs):
        if getattr(request, "full_url", "") in ours:
            raise http_error(code)
        raise ConnectionRefusedError(PRIVATE)

    monkeypatch.setattr(urllib.request, "urlopen", open_request)
    assert live.main() == (code == 404)
    row = next(r for r in offline.read_text().splitlines() if "au-broadcast" in r)
    assert said in row and PRIVATE not in row


def test_an_unknown_table_names_its_columns_in_the_log(offline, monkeypatch):
    """So that who corrects the reader learns them. Letters and digits only."""

    def fetch(folder, ident):
        if ident == "au-broadcast":
            raise live.registers.OtherFormat(
                "Its columns:", ["Call sign", "::error::<b>|x", "Max. ERP"]
            )
        raise ConnectionRefusedError(PRIVATE)

    monkeypatch.setattr(live.registers, "fetch", fetch)
    assert live.main() == 1
    row = next(r for r in offline.read_text().splitlines() if "au-broadcast" in r)
    assert row.endswith("| FAILED: OtherFormat. It holds Call sign, error b x, Max ERP |")


@pytest.mark.parametrize("site,said", [("Monte", "| 1 |"), ("", "FAILED: ValueError")])
def test_the_italian_reader_is_checked_on_an_open_extract(offline, monkeypatch, site, said):
    table = (
        "TIPO;UBICAZIONE;CANALE;BOUQUET;ERP MAX H;ERP MAX V;FREQUENZA;LAT;LONG\n"
        f"FM;{site};;RADIO;30;--;92,4;45.5;9.2\n"
    )

    def open_request(request, **kwargs):
        if getattr(request, "full_url", None) == live.MILAN:
            return io.BytesIO((table if site else "<html>").encode())
        raise ConnectionRefusedError(PRIVATE)

    monkeypatch.setattr(urllib.request, "urlopen", open_request)
    assert live.main() == (not site)
    row = next(r for r in offline.read_text().splitlines() if r.startswith("| AGCOM"))
    assert said in row


def test_quiet_feeds_and_independent_failures(offline, monkeypatch, capsys):
    def fetch(name, *args, **kwargs):
        if name == "kp":
            return []
        raise OSError(errno.ENETUNREACH, PRIVATE)

    def get_json(url):
        if url == live.sources.URL_KC2G:
            raise ValueError(PRIVATE)
        if "fdsnws/event" in url:
            return {"features": []}
        raise TimeoutError

    monkeypatch.setattr(live.sources, "fetch", fetch)
    monkeypatch.setattr(live.sources, "get_json", get_json)
    monkeypatch.setattr(live.rf, "fetch_overpass", lambda *a, **kw: {"unexpected": PRIVATE})
    monkeypatch.setattr(live.hamdownlinks, "_fetch", lambda _: PRIVATE)
    assert live.main() == 1
    log = capsys.readouterr().out
    assert PRIVATE not in log and log in offline.read_text()
    rows = {line.split("|")[1].strip(): line for line in log.splitlines()}
    assert "ok" in rows["usgs"] and "ok" in rows["emsc"]
    assert "EMPTY" in rows["kp"] and "WARN" in rows["f107"]
    assert "FAILED" in rows["ionosonde"] and "FAILED" in rows["SatNOGS ISS"]
    for url in live.rf.OVERPASS_SERVERS:
        assert "FAILED" in rows[url.split("/")[2]]
    assert "WARN" in rows["copernicus GLO-90"]


@pytest.mark.parametrize("source,expected", [("ionosonde", 0), ("f107", 1)])
def test_restricted_feed_has_same_result_in_both_checks(offline, monkeypatch, source, expected):
    url = live.spacewx.SOURCES[source][0]

    def open_request(request, **kwargs):
        if getattr(request, "full_url", None) == url:
            raise http_error(403)
        raise ConnectionRefusedError(PRIVATE)

    monkeypatch.setattr(urllib.request, "urlopen", open_request)
    assert live.main() == expected
    log = offline.read_text()
    assert PRIVATE not in log
    for name in (source, f"spacewx {source}"):
        row = next(line for line in log.splitlines() if line.startswith(f"| {name} |"))
        assert ("FAILED" if expected else "WARN: unavailable (HTTP 403") in row


@pytest.mark.parametrize("bad", [None, "usgs", "emsc", "ionosonde"])
def test_quiet_arrays_are_valid_but_error_objects_fail(offline, monkeypatch, bad):
    def open_request(request, **kwargs):
        url = getattr(request, "full_url", "")
        if url == live.sources.URL_KC2G:
            source, data = "ionosonde", []
        elif "fdsnws/event" in url:
            source = "usgs" if "usgs" in url else "emsc"
            data = {"type": "FeatureCollection", "features": []}
        else:
            raise ConnectionRefusedError(PRIVATE)
        if source == bad:
            data = {"error": PRIVATE}
        return io.BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(urllib.request, "urlopen", open_request)
    assert live.main() == int(bad is not None)
    log = offline.read_text()
    assert PRIVATE not in log
    for name in ("usgs", "emsc", "ionosonde", "spacewx ionosonde"):
        row = next(line for line in log.splitlines() if line.startswith(f"| {name} |"))
        assert ("FAILED" if name.removeprefix("spacewx ") == bad else "ok") in row


@pytest.mark.parametrize(
    "code,reply,options,expected",
    [
        (1, {"error": live.hearham.DOWNLOAD_ERROR}, {}, "WARN"),
        (1, {"error": "HearHam returned HTTP 429"}, {}, "WARN"),
        (1, {"error": "HearHam returned HTTP 502"}, {}, "WARN"),
        (-9, None, {"timed_out": True, "error": PRIVATE}, "WARN"),
        (1, {"error": "HearHam returned HTTP 404"}, {}, "FAILED"),
        (1, {"error": live.hearham.DOWNLOAD_ERROR}, {"error": PRIVATE}, "FAILED"),
        (1, {"error": PRIVATE}, {}, "FAILED"),
        (0, {"sites": PRIVATE}, {}, "FAILED"),
        (0, None, {}, "FAILED"),
        (0, {"sites": []}, {}, "EMPTY"),
        (0, {"sites": [{"name": PRIVATE, "input": 1}]}, {}, "0 beacons, 1 with an input"),
    ],
)
def test_directory_workers(offline, monkeypatch, code, reply, options, expected):
    from sdrbox.processio import ProcessOutput

    def worker(argv, **kwargs):
        # The same reply from the Austrian worker, which names its own source.
        text = json.dumps(reply, ensure_ascii=False) if reply else PRIVATE
        if argv[-1] == "rfmap-oevsv":
            text = text.replace("HearHam", "ÖVSV")
        return ProcessOutput(code, text, PRIVATE, **options)

    monkeypatch.setattr(live, "bounded_run", worker)
    assert live.main() == int(expected in ("FAILED", "EMPTY"))
    log = offline.read_text()
    assert PRIVATE not in log
    for name in ("HearHam", "ÖVSV"):
        assert expected in next(line for line in log.splitlines() if line.startswith(f"| {name} |"))


@pytest.mark.parametrize(
    "exc,temporary",
    [
        (http_error(503), True),
        (http_error(429), True),
        (http_error(403), False),
        (ConnectionResetError(), True),
        (http.client.IncompleteRead(b"partial"), True),
        (ValueError(PRIVATE), False),
    ],
)
def test_satnogs_worker_exit(monkeypatch, exc, temporary):
    from sdrbox import processio

    def download(_):
        raise exc

    monkeypatch.setattr(live.hamdownlinks, "_download", download)
    monkeypatch.setenv("SDRBOX_SATNOGS_NORAD", "25544")
    code = live.hamdownlinks._worker()
    assert code == (live.hamdownlinks.UNAVAILABLE if temporary else 1)
    monkeypatch.setattr(
        processio, "bounded_run", lambda *a, **kw: processio.ProcessOutput(code, "", PRIVATE)
    )
    with pytest.raises(ConnectionError if temporary else ValueError):
        live.hamdownlinks._fetch(25544)
    with pytest.raises(LookupError, match="SatNOGS"):
        live.hamdownlinks.Catalogue().lookup(25544)


@pytest.mark.parametrize("bad", [None, "forecast", "dst", "ionosonde"])
def test_spacewx_outage_skips_only_its_own_checks(monkeypatch, bad):
    get_fixture = live.spacewx.fixture_getter(FIXTURES)

    class Clock:
        @staticmethod
        def now(tz):
            return datetime(2026, 12, 15, 12, 30, tzinfo=UTC)

    def get(url):
        if url == live.spacewx.SOURCES["sw_wind"][0]:
            raise http_error(503)
        if bad and url == live.spacewx.SOURCES[bad][0]:
            return "[]" if bad == "dst" else PRIVATE
        return get_fixture(url)

    monkeypatch.setattr(live, "datetime", Clock)
    monkeypatch.setattr(live.spacewx, "_http_get", get)
    rows = []
    assert bool(live._spacewx(rows)) == bool(bad)
    assert PRIVATE not in str(rows)
    results = {name: detail for name, _, _, detail in rows}
    assert "WARN" in results["spacewx sw_wind"]
    assert "503" in results["spacewx sw_wind"]
    assert "SFI 152" in results["spacewx summary"]
    if bad:
        assert any("FAILED" in detail for detail in results.values())
