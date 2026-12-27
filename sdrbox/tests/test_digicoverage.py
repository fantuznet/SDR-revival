"""The gated digital coverage view: the permit gate that guards it (slice 1)."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import digicoverage
from sdrdsp.calls import permit
from sdrdsp.dmr import coding, link

DMR_HZ = 439_100_000.0
POLYCOM_HZ = 391_050_000.0  # inside 380-400 MHz


def _test_grant(channels=()):
    return permit.Grant("test", who="HB9XYZ", reason="coverage test", channels=tuple(channels))


def _voice_lc(source: int, flco: int = 0, encrypted: bool = False) -> np.ndarray:
    """A DMR voice full LC with a known source radio, as the gated reader sees one."""
    lc = np.zeros(72, np.uint8)
    lc[2:8] = coding.int_bits(flco, 6)  # 0 group, 3 individual, 4 talker alias
    lc[16:24] = coding.int_bits(0x40 if encrypted else 0, 8)  # privacy bit at lc[17]
    lc[48:72] = coding.int_bits(source, 24)
    return lc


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


# --- the gated terminal-ID reader (slice 2) -----------------------------------


def test_a_clear_call_gives_its_source_only_inside_test_mode(monkeypatch):
    lc = _voice_lc(0x112233)
    monkeypatch.setattr(permit, "test_mode", lambda now=None: None)
    assert digicoverage.terminal_id(lc, DMR_HZ) is None  # no test mode: nothing read
    monkeypatch.setattr(permit, "test_mode", lambda now=None: _test_grant())
    assert digicoverage.terminal_id(lc, DMR_HZ) == 0x112233


def test_the_grant_must_cover_the_channel(monkeypatch):
    far = DMR_HZ + 1_000_000  # well past NEAR_HZ
    monkeypatch.setattr(permit, "test_mode", lambda now=None: _test_grant(channels=(far,)))
    assert digicoverage.terminal_id(_voice_lc(0x112233), DMR_HZ) is None
    monkeypatch.setattr(permit, "test_mode", lambda now=None: _test_grant(channels=(DMR_HZ,)))
    assert digicoverage.terminal_id(_voice_lc(0x112233), DMR_HZ) == 0x112233


def test_the_polycom_band_is_never_read_whatever_the_switch(monkeypatch):
    # A test grant that even names the Polycom channel does not open it.
    monkeypatch.setattr(permit, "test_mode", lambda now=None: _test_grant(channels=(POLYCOM_HZ,)))
    assert digicoverage.terminal_id(_voice_lc(0x112233), POLYCOM_HZ) is None


def test_an_encrypted_call_is_not_read(monkeypatch):
    monkeypatch.setattr(permit, "test_mode", lambda now=None: _test_grant())
    assert digicoverage.terminal_id(_voice_lc(0x112233, encrypted=True), DMR_HZ) is None


def test_a_talker_alias_lc_has_no_call_source(monkeypatch):
    monkeypatch.setattr(permit, "test_mode", lambda now=None: _test_grant())
    assert digicoverage.terminal_id(_voice_lc(0x112233, flco=4), DMR_HZ) is None


def test_the_reader_does_not_reach_into_link_parse_lc_result():
    # source_address and parse_lc read the same LC without either touching the other.
    lc = _voice_lc(0x0A0B0C)
    assert link.parse_lc(lc) == {"privacy": False, "fid": 0}
    assert link.source_address(lc) == 0x0A0B0C
