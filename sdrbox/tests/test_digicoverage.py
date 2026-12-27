"""The gated digital coverage view: the permit gate that guards it (slice 1)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import digicoverage
from sdrdsp.calls import permit

DMR_HZ = 439_100_000.0


def _test_grant(channels=()):
    return permit.Grant("test", who="HB9XYZ", reason="coverage test", channels=tuple(channels))


@pytest.fixture
def ext():
    return digicoverage.make_extension(SimpleNamespace(), None, SimpleNamespace(extensions={}))


def _client(ext):
    app = FastAPI()
    ext.routes(app)
    return TestClient(app, raise_server_exceptions=False)


def test_without_test_mode_the_grant_is_none(monkeypatch):
    monkeypatch.setattr(permit, "test_mode", lambda now=None: None)
    assert digicoverage._grant() is None


def test_the_permanent_switch_alone_does_not_unlock_the_view(monkeypatch):
    # test_mode returns the permanent grant? No: test_mode only ever returns a test grant or
    # None. But guard against a non-test kind slipping through all the same.
    monkeypatch.setattr(permit, "test_mode", lambda now=None: permit.Grant("permanent", who="a"))
    assert digicoverage._grant() is None


def test_a_broken_switch_file_opens_nothing(monkeypatch):
    def boom(now=None):
        raise permit.NotAllowed("the file has a mistake")

    monkeypatch.setattr(permit, "test_mode", boom)
    assert digicoverage._grant() is None


def test_an_active_test_grant_unlocks_the_view(monkeypatch):
    monkeypatch.setattr(permit, "test_mode", lambda now=None: _test_grant())
    grant = digicoverage._grant()
    assert grant is not None and grant.kind == "test"


def test_view_state_locked_says_why_and_shows_no_data():
    state = digicoverage.view_state(None)
    assert state["unlocked"] is False
    assert "test mode" in state["why"]
    assert "who" not in state and "channels" not in state  # nothing about any radio


def test_view_state_unlocked_names_the_operator_and_the_limit():
    state = digicoverage.view_state(_test_grant(channels=(DMR_HZ,)))
    assert state["unlocked"] is True
    assert state["who"] == "HB9XYZ" and state["reason"] == "coverage test"
    assert state["channels"] == [DMR_HZ]


def test_the_state_endpoint_is_open_and_reports_locked(ext, monkeypatch):
    monkeypatch.setattr(permit, "test_mode", lambda now=None: None)
    body = _client(ext).get("/api/coverage/digital/state").json()
    assert body == {"unlocked": False, "why": digicoverage.LOCKED}


def test_the_data_endpoint_is_403_while_locked(ext, monkeypatch):
    monkeypatch.setattr(permit, "test_mode", lambda now=None: None)
    resp = _client(ext).get("/api/coverage/digital")
    assert resp.status_code == 403


def test_the_data_endpoint_opens_with_test_mode_and_carries_the_grant(ext, monkeypatch):
    monkeypatch.setattr(permit, "test_mode", lambda now=None: _test_grant())
    resp = _client(ext).get("/api/coverage/digital")
    assert resp.status_code == 200
    body = resp.json()
    assert body["grant"]["unlocked"] is True and body["grant"]["who"] == "HB9XYZ"
    assert body["placed"] == [] and body["radios"] == []  # no radio data in slice 1
