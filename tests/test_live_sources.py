"""tools/check_live_sources.py: an outage is a warning, an unreadable answer a failure."""

import http.client
import importlib.util
import io
import json
import socket
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("yaml")
SPEC = importlib.util.spec_from_file_location(
    "check_live_sources",
    Path(__file__).resolve().parent.parent / "tools" / "check_live_sources.py",
)
live = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(live)


def http_error(code):
    return urllib.error.HTTPError("https://example.org/", code, "x", {}, io.BytesIO())


def wrapped(cause):
    """As the fetchers report it: a ValueError `from None` keeps its context."""
    try:
        try:
            raise cause
        except Exception:
            raise ValueError("the register's server did not answer") from None
    except ValueError as exc:
        return exc


@pytest.mark.parametrize(
    "exc",
    [
        TimeoutError("timed out"),
        ConnectionResetError(104, "reset"),
        urllib.error.URLError(socket.gaierror(-3, "no address")),
        http.client.IncompleteRead(b"x"),
        EOFError(),
        http_error(503),
        http_error(429),
        wrapped(http_error(502)),
        wrapped(TimeoutError()),
    ],
)
def test_an_unreachable_or_busy_provider_is_an_outage(exc):
    assert live.outage(exc)


@pytest.mark.parametrize(
    "exc",
    [
        ValueError("no usable transmitters"),
        json.JSONDecodeError("x", "y", 0),
        KeyError("kp"),
        http_error(404),  # the address moved: the box's fetcher is out of date
        wrapped(http_error(410)),
    ],
)
def test_an_answer_we_cannot_read_is_a_failure(exc):
    assert not live.outage(exc)


def test_fixed_http_diagnostics():
    assert live.http_outage("HearHam returned HTTP 503")
    assert live.http_outage("HearHam returned HTTP 429")
    assert not live.http_outage("HearHam returned HTTP 404")
    assert not live.http_outage("something else")


def test_report_fails_on_failures_and_when_nothing_was_read():
    rep = live.Report()
    rep.error("a", "", "timed out", True)
    rep.derived("summary", 0, "", "INCOMPLETE", True)
    assert rep.code() == 1  # everything was down: nothing was checked
    rep.add("b", 3, "", "ok")
    assert rep.code() == 0 and rep.down == ["a"]
    rep.error("c", "", "bad JSON", False)
    assert rep.code() == 1
    empty = live.Report()
    empty.add("b", 3, "", "ok")
    empty.add("kp", 0, "", "EMPTY", False)
    assert empty.code() == 1


@pytest.fixture
def world(monkeypatch):
    """Every provider answers, except where a test says otherwise."""
    monkeypatch.setattr("sys.argv", ["check", "--skip-dem", "--skip-overpass"])
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(live.sources, "SOURCES", ("usgs", "kp"))
    monkeypatch.setattr(live.sources, "fetch", lambda src, *a, **k: [{"t": 1, "value": 2.0}])
    monkeypatch.setattr(live.spacewx, "refresh", lambda *a, **k: {"kp": {"error": None}})
    monkeypatch.setattr(live.spacewx, "load", lambda *a, **k: {})
    monkeypatch.setattr(
        live.spacewx,
        "summary",
        lambda *a, **k: {
            "indices": {"sfi": 120, "ssn": 80, "kp": 2.0, "xray": {}},
            "forecast": {"kp_max": 3},
            "geomag": {"field": {"compass": "3 E"}, "dst": {"dst": -5}, "solar_wind": {"speed": 400}},
            "weather": {"now": {"text": "clear"}},
        },
    )  # fmt: skip
    monkeypatch.setattr(live.hamdownlinks, "_fetch", lambda norad: "[]")
    monkeypatch.setattr(live.hamdownlinks, "_parse", lambda norad, raw: {"downlinks": [{}]})
    feed = SimpleNamespace(timed_out=False, error=None, returncode=0, stdout='{"sites": [{}]}')
    monkeypatch.setattr(live, "bounded_run", lambda *a, **k: feed)
    monkeypatch.setattr(live.registers, "REGISTERS", {})
    return SimpleNamespace(monkeypatch=monkeypatch, feed=feed)


def test_all_sources_fine(world, capsys):
    assert live.main() == 0
    assert "::warning::" not in capsys.readouterr().out


@pytest.mark.parametrize("error", ["could not download the HearHam directory", "HearHam returned HTTP 502"])  # fmt: skip
def test_hearham_outage_does_not_fail_the_run(world, capsys, error):
    """Both failed runs of issue 281."""
    world.feed.returncode, world.feed.stdout = 1, json.dumps({"error": error})
    assert live.main() == 0
    assert "::warning::HearHam could not be reached" in capsys.readouterr().out


def test_unreadable_hearham_answer_fails_the_run(world, capsys):
    world.feed.returncode = 1
    world.feed.stdout = json.dumps({"error": "invalid HearHam directory"})
    assert live.main() == 1
    assert "FAILED: worker or response validation failed" in capsys.readouterr().out


def test_an_unreachable_space_weather_product_is_not_an_incomplete_summary(world, capsys):
    def refresh(cache, get, **k):
        try:
            get("https://example.org/")
        except Exception as exc:
            return {"kp": {"error": f"{type(exc).__name__}: {exc}"[:300]}}

    world.monkeypatch.setattr(live.spacewx, "refresh", refresh)
    world.monkeypatch.setattr(
        live.spacewx, "_http_get", lambda url: (_ for _ in ()).throw(TimeoutError("timed out"))
    )
    summary = live.spacewx.summary()
    summary["indices"]["kp"] = None
    world.monkeypatch.setattr(live.spacewx, "summary", lambda *a, **k: summary)
    assert live.main() == 0
    out = capsys.readouterr().out
    assert "INCOMPLETE" in out and "::warning::spacewx kp" in out


def test_quiet_sources_may_be_empty_but_not_unreadable(world):
    world.monkeypatch.setattr(
        live.sources, "fetch", lambda src, *a, **k: [] if src == "usgs" else [{"t": 1, "value": 1}]
    )
    assert live.main() == 0

    def broken(src, *a, **k):
        if src == "usgs":
            raise KeyError("features")
        return [{"t": 1, "value": 1}]

    world.monkeypatch.setattr(live.sources, "fetch", broken)
    assert live.main() == 1
