"""A station that decoded something all day long, every day, and is silent now."""

from types import SimpleNamespace

import pytest
from sdrbox.store import Store

from sdrbox import silence

NOW = 1_800_000_000.0
DAY = 86400.0


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "messages.db")
    yield s
    s.close()


def fill(store, station, days, gaps=()):
    """A message every two minutes from two hours before to two hours after this hour."""
    rows = []
    for day in days:
        for i in range(-60, 61):
            at = NOW - day * DAY - 1800 + i * 120
            if at < NOW - (0 if day else 4000) and not any(a <= at < b for a, b in gaps):
                rows.append((station, {"n": i}, at, None))
    store.add_many(rows)


def said(store, **job):
    job = {"state": "running", "started_at": NOW - DAY, **job}
    return silence.check({"ism": SimpleNamespace(**job)}, store.heard, NOW)


def test_a_steady_station_that_fell_silent_is_told(store):
    fill(store, "ism", range(6))
    (r,) = said(store)
    assert (r.device, r.check, r.status) == ("ism", "silent", "WARN")
    assert "5 of the last 7 days" in r.detail
    assert not said(store, started_at=NOW - 600)  # it has only begun
    assert not said(store, state="restarting")  # that is another problem
    store.add("ism", {"n": 1}, NOW - 60)
    assert not said(store)


def test_quiet_bands_and_new_stations_are_left_alone(store):
    fill(store, "ism", range(3))  # two days only
    assert not said(store)
    at = NOW - 4 * DAY
    fill(store, "ism", range(3, 7), gaps=[(at - 3600, at)])
    assert not said(store)  # one of the days had the same silence


def test_now_and_then_is_not_steady(store):
    gaps = [(NOW - d * DAY - 2400, NOW - d * DAY - 1200) for d in range(7)]
    fill(store, "ism", range(7), gaps=gaps)
    assert not said(store)
