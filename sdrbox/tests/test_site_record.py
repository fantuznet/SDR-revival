"""tools/site_record.py: the demo box that the website plays back."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from sdrbox import satpass

pytest.importorskip("sgp4")
TOOLS = Path(__file__).resolve().parents[2] / "tools"
METEOR = ("METEOR-M2-3", "METEOR-M2-4")


@pytest.fixture
def site_record(monkeypatch):
    monkeypatch.syspath_prepend(str(TOOLS))
    import site_record

    return site_record


def _passes(site_record, elements, start, end):
    orbits = satpass.ElementSource(file=elements).orbits(METEOR)
    place = satpass.Location(*site_record.site_day.HOME, 450)
    return [p for name in METEOR for p in satpass.passes(orbits[name], place, start, end, 20)]


def test_no_satellite_takes_the_radio_while_the_demo_is_recorded(site_record, tmp_path):
    """A pass began while the demo's owner used the Airspy: "it records, wait for that".
    The whole browser suite of a release was red (0.25.2)."""
    rows = json.loads(site_record.ELEMENTS.read_text())
    day = datetime.fromisoformat(next(r["EPOCH"] for r in rows)).replace(tzinfo=UTC)
    met = _passes(site_record, site_record.ELEMENTS, day, day + timedelta(days=1))
    assert len(met) >= 4  # by the saved elements, with nothing done about it
    for p in met:
        for begins_in in (1, 15, 30):  # minutes after the recording starts
            now = p.aos - timedelta(minutes=begins_in)
            elements = site_record._elements(tmp_path, now)
            assert _passes(site_record, elements, now, now + timedelta(minutes=30)) == []
            assert _passes(
                site_record, elements, now, now + timedelta(days=1)
            )  # still some to show


def test_these_are_the_satellites_that_the_demo_records(site_record):
    conf = yaml.safe_load(site_record.EXAMPLE_STATIONS.read_text())
    on = [s for s in conf["schedules"].values() if s.get("enabled", True)]
    named = [name for s in on for name in s.get("satellites", [])]
    assert tuple(named) == METEOR == site_record.METEOR
