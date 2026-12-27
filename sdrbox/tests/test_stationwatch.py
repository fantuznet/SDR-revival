"""The station watch: states from the network view, and a quiet station that alerts."""

from __future__ import annotations

import itertools
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.store import Store

from sdrbox import alerts, dmr_heard, netdemo, networks, stationwatch, tetra, tetrapol

# The demo scene's channels (sdrbox/netdemo.py).
DMR_CONTROL = 439_100_000
TETRA_MAIN = 420_112_500
POL_CELL = 391_050_000


def demo_view(now):
    """A combined view built from the made-up scene, as the box builds it live."""
    store = Store(":memory:")
    for sl in (["tetra:420.3M"], ["dmr:438.8M"], ["tetrapol:392M"]):
        given = {"command": "netwatch", "slices": sl, "search": [], "rate": 2_400_000, "dwell": 10}
        for line in itertools.islice(netdemo.lines("hackrf", given, clock=lambda: now), 0, 400):
            if line:
                store.add("netwatch@hackrf", line, now)
    raw = {
        name: mod.new_reader().raw(store, 24.0, now + 2)
        for name, mod in (("tetra", tetra), ("dmr", dmr_heard), ("tetrapol", tetrapol))
    }
    store.close()
    return networks.build(raw["tetra"], raw["dmr"], lambda s: "hackrf", None, raw["tetrapol"])


# -- parsing --------------------------------------------------------------------------------


def test_parse_entry_good_and_bad():
    e = stationwatch.parse_entry("dmr", "439.1M", "Home")
    assert e == {"system": "dmr", "hz": 439_100_000, "name": "Home"}
    assert stationwatch.parse_entry("TETRA", "420.1125M")["system"] == "tetra"
    with pytest.raises(stationwatch.WatchError):
        stationwatch.parse_entry("fm", "439.1M")
    with pytest.raises(stationwatch.WatchError):
        stationwatch.parse_entry("dmr", "not a frequency")
    with pytest.raises(stationwatch.WatchError):
        stationwatch.parse_entry("dmr", "5G")  # outside 30 MHz - 1 GHz


# -- states from the view -------------------------------------------------------------------


def test_states_on_air_quiet_and_nobody_listening():
    now = time.time()
    view, looks = demo_view(now)
    entries = [
        {"system": "dmr", "hz": DMR_CONTROL, "name": "Home"},
        {"system": "tetra", "hz": TETRA_MAIN, "name": None},
        {"system": "dmr", "hz": 430_000_000, "name": "Nowhere"},  # no radio covers it
    ]
    by_id = {
        s["id"]: s for s in stationwatch.judge(entries, view, looks, 600.0, now + 2)["stations"]
    }
    home = by_id[f"dmr:{DMR_CONTROL}"]
    assert home["state"] == stationwatch.ON_AIR
    assert home["level_db"] is not None and home["error_rate"] is not None and home["listening"]
    assert by_id[f"tetra:{TETRA_MAIN}"]["state"] == stationwatch.ON_AIR
    nowhere = by_id["dmr:430000000"]
    assert nowhere["state"] == stationwatch.NOT_LISTENING and not nowhere["listening"]

    # The heard channels that are not on the list are offered for quick adding.
    available = stationwatch.judge(entries, view, looks, 600.0, now + 2)["available"]
    assert any(a["system"] == "tetrapol" for a in available)
    assert not any(a["id"] == f"dmr:{DMR_CONTROL}" for a in available)


def _one_channel_view(system, hz, last, state=networks.HEARD):
    """A view with one channel, heard at `last`, for the state tests."""
    ch = {
        "frequency_hz": hz,
        "state": state,
        "last": last,
        "read_share": 0.95,
        "load": 0.1,
        "encryption": None,
        "site": None,
        "role": None,
        "radios": [{"device": "hackrf", "level_db": -72.0}],
    }
    return {"networks": [{"system": system, "channels": [ch]}], "others": []}


def _looks_at(system, hz, when):
    """A `Looks` holding one radio that looked at `hz` at time `when`."""
    seen = {
        system: [
            {
                "station": "netwatch@hackrf",
                "freq": hz,
                "low_hz": hz - 50_000,
                "high_hz": hz + 50_000,
                "time": when,
                "scans": 1,
                "seconds": 10.0,
            }
        ]
    }
    return networks.Looks(seen, lambda s: "hackrf")


def test_a_just_heard_station_is_not_falsely_quiet_without_a_look_since():
    # The station was heard at the most recent look and no radio has looked since
    # (a long netwatch round, or a schedule borrowed the radio). It must NOT alert
    # as quiet quiet_after later: nobody has had the chance to not-hear it.
    heard_at = 10_000.0
    view = _one_channel_view("dmr", DMR_CONTROL, last=heard_at)
    looks = _looks_at("dmr", DMR_CONTROL, when=heard_at)  # the only look was when it was heard
    entry = {"system": "dmr", "hz": DMR_CONTROL, "name": "Home"}
    row = stationwatch.state_of(entry, view, looks, 600.0, heard_at + 700)
    assert row["state"] != stationwatch.QUIET
    assert row["state"] == stationwatch.NOT_LISTENING


def test_a_watched_station_goes_quiet_when_a_radio_listened_past_it():
    # The station was heard at T; a radio then kept listening well past quiet_after
    # and heard nothing. That is a real quiet alert.
    heard_at = 10_000.0
    now = heard_at + 700
    view = _one_channel_view("dmr", DMR_CONTROL, last=heard_at)
    looks = _looks_at("dmr", DMR_CONTROL, when=now)  # a fresh look, 700 s after last heard
    entry = {"system": "dmr", "hz": DMR_CONTROL, "name": "Home"}
    row = stationwatch.state_of(entry, view, looks, 600.0, now)
    assert row["state"] == stationwatch.QUIET and row["listening"]


def test_quiet_after_rejects_nan_and_clamps():
    # A NaN (or inf) quiet_after would make now - last <= quiet_after false for ever,
    # so every station would read quiet (or never on air): reject it.
    assert stationwatch.StationWatch._quiet_after({"quiet_after": float("nan")}) == (
        stationwatch.DEFAULT_QUIET_AFTER_S
    )
    assert stationwatch.StationWatch._quiet_after({"quiet_after": float("inf")}) == (
        stationwatch.DEFAULT_QUIET_AFTER_S
    )
    lo, hi = stationwatch.QUIET_AFTER_RANGE
    assert stationwatch.StationWatch._quiet_after({"quiet_after": 1.0}) == lo
    assert stationwatch.StationWatch._quiet_after({"quiet_after": 10 * hi}) == hi


# -- the health check feeds the alerts --------------------------------------------------------


def _manager(view, looks, demo=False):
    coord = SimpleNamespace(heard=lambda hours: (view, looks, {}))
    netwatch_ext = SimpleNamespace(watch=coord)
    return SimpleNamespace(
        extensions={"netwatch": netwatch_ext},
        health_checks=[],
        settings=SimpleNamespace(demo=demo),
        config=SimpleNamespace(sections={}),
    )


def test_health_results_and_resolve(tmp_path, monkeypatch):
    now = time.time()
    view, looks = demo_view(now)
    manager = _manager(view, looks)
    ext = stationwatch.StationWatch(
        manager, manager.config, allow_edit=True, file_path=tmp_path / "sw.json"
    )
    ext.add("dmr", DMR_CONTROL, "Home")

    # On the air now: a passing health result, nothing alerts.
    results = [dataclass_to_dict(r) for r in ext.watcher.health()]
    assert results and all(r["status"] == "PASS" for r in results)

    s = alerts.Settings(ntfy="https://ntfy.example/x")
    sent = []
    alerter = alerts.Alerter(
        s, sender=lambda *a, **k: sent.append(a) or {"ntfy": "ok"}, clock=lambda: now
    )
    alerter.evaluate(results)
    assert not sent  # a PASS never alerts

    # The station falls silent while a radio keeps listening PAST it: a FAIL, so an alert
    # goes out. The view still shows it last heard ~now, but at now+700 a radio has looked
    # there again and not heard it -- a look after the last reception is what makes it quiet.
    stale_view, _ = demo_view(now)
    _, fresh_looks = demo_view(now + 700)
    ext.watcher._netwatch = lambda: SimpleNamespace(
        heard=lambda hours: (stale_view, fresh_looks, {})
    )
    monkeypatch.setattr(stationwatch.time, "time", lambda: now + 700)
    down = [dataclass_to_dict(r) for r in ext.watcher.health()]
    assert any(r["status"] == "FAIL" and r["check"] == "quiet" for r in down)
    alerter.clock = lambda: now + 700
    alerter.evaluate(down)
    assert sent and "new problem" in sent[-1][1]

    # Back on the air: a fresh view hears it again, so the alert resolves by itself.
    fresh_view, fresh_looks = demo_view(now + 700)
    ext.watcher._netwatch = lambda: SimpleNamespace(
        heard=lambda hours: (fresh_view, fresh_looks, {})
    )
    monkeypatch.setattr(stationwatch.time, "time", lambda: now + 702)
    back = [dataclass_to_dict(r) for r in ext.watcher.health()]
    assert all(r["status"] == "PASS" for r in back)
    alerter.clock = lambda: now + 702
    alerter.evaluate(back)
    assert "resolved" in sent[-1][1]


def dataclass_to_dict(r):
    return {"device": r.device, "check": r.check, "status": r.status, "detail": r.detail}


# -- the API --------------------------------------------------------------------------------


def test_api_add_remove_and_read_only(tmp_path):
    now = time.time()
    view, looks = demo_view(now)

    manager = _manager(view, looks)
    editable = stationwatch.StationWatch(
        manager, manager.config, allow_edit=True, file_path=tmp_path / "sw.json"
    )
    app = FastAPI()
    editable.routes(app)
    client = TestClient(app)

    assert client.get("/api/stationwatch").json()["stations"] == []
    added = client.post(
        "/api/stationwatch/add", json={"system": "dmr", "freq": "439.1M", "name": "Home"}
    )
    assert added.status_code == 200
    state = client.get("/api/stationwatch").json()
    assert len(state["stations"]) == 1 and state["stations"][0]["name"] == "Home"
    assert state["can_edit"] is True
    bad = client.post("/api/stationwatch/add", json={"system": "fm", "freq": "1M"})
    assert bad.status_code == 422
    client.post("/api/stationwatch/remove", json={"id": f"dmr:{DMR_CONTROL}"})
    assert client.get("/api/stationwatch").json()["stations"] == []

    # A read-only dashboard refuses to change the list.
    locked = stationwatch.StationWatch(
        _manager(view, looks), manager.config, allow_edit=False, file_path=tmp_path / "sw2.json"
    )
    app2 = FastAPI()
    locked.routes(app2)
    c2 = TestClient(app2)
    assert (
        c2.post("/api/stationwatch/add", json={"system": "dmr", "freq": "439.1M"}).status_code
        == 403
    )


def test_demo_seeds_a_few_stations(tmp_path):
    now = time.time()
    view, looks = demo_view(now)
    manager = _manager(view, looks, demo=True)
    ext = stationwatch.StationWatch(
        manager, manager.config, allow_edit=False, file_path=tmp_path / "sw.json"
    )
    ids = {e["system"] for e in ext.entries()}
    assert ids == {"dmr", "tetra", "tetrapol"}
