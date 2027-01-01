"""The NCDXF/IARU schedule against the times that NCDXF publishes."""

import json
import re

import pytest

from sdrdsp import __main__ as cli
from sdrdsp import beacons

NOON = 1_798_286_400  # 2026-12-26 12:00:00 UTC, the start of a three-minute cycle


@pytest.mark.parametrize(
    "call,starts",
    [
        ("4U1UN", [0, 10, 20, 30, 40]),
        ("VE8AT", [10, 20, 30, 40, 50]),
        ("OA4B", [160, 170, 0, 10, 20]),
        ("YV5B", [170, 0, 10, 20, 30]),
    ],
)
def test_published_start_times(call, starts):
    calls = [b[0] for b in beacons.BEACONS]
    for band, start in enumerate(starts):
        for second in (start, start + 9.9, start + 180, start + 86400):
            assert calls[beacons.sending(NOON + second)[band]] == call
        assert calls[beacons.sending(NOON + start - 0.1)[band]] != call


def test_every_beacon_has_its_turn_and_its_place():
    calls = [b[0] for b in beacons.BEACONS]
    assert len(set(calls)) == 18 and beacons.CYCLE_S == 180 and set(calls) >= beacons.OFF_AIR
    for band in range(5):
        assert {beacons.sending(NOON + s)[band] for s in range(0, 180, 10)} == set(range(18))
    v = beacons.view((46.5, 7.0), NOON + 7)
    at = {b["call"]: b for b in v["beacons"]}
    # Finland, New Zealand (nearly the other side of the Earth), Madeira.
    assert at["OH2B"]["km"] == pytest.approx(1920, abs=60) and 25 < at["OH2B"]["bearing"] < 40
    assert 18_500 < at["ZL6B"]["km"] < 20_015
    assert at["CS3B"]["km"] == pytest.approx(2550, abs=60) and 235 < at["CS3B"]["bearing"] < 250
    assert v["now"][0] == {"freq": 14_100_000, "call": "4U1UN", "left_s": 3.0}
    assert all("km" not in b for b in beacons.view(None, NOON)["beacons"])


def test_command(capsys, monkeypatch):
    argv = ["sdrdsp", "beacons", "--lat", "46.5", "--lon", "7", "--at", "2026-12-26T12:00:05Z"]
    monkeypatch.setattr("sys.argv", argv)
    cli.main()
    text = capsys.readouterr().out
    assert "14.100 MHz  4U1UN" in text and "reported off the air" in text
    assert "next in 5 s: VE8AT" in text and "2:50" not in text
    monkeypatch.setattr("sys.argv", [*argv, "--all"])
    cli.main()
    assert "2:50  YV5B" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", [*argv, "--json"])
    cli.main()
    v = json.loads(capsys.readouterr().out)
    assert [n["call"] for n in v["now"]] == ["4U1UN", "YV5B", "OA4B", "LU4AA", "CS3B"]


def test_units_and_locator(capsys, monkeypatch):
    argv = ["sdrdsp", "beacons", "--locator", "JN36", "--at", "2026-12-26T12:00:05Z"]

    def said(*more):
        monkeypatch.setattr("sys.argv", [*argv, *more])
        cli.main()
        return capsys.readouterr().out

    km, miles = said("--units", "km"), said("--units", "miles")
    assert " km " in km and " mi " not in km and " mi " in miles and " km " not in miles
    far = [int(re.search(r"(\d+) (?:km|mi) ", text)[1]) for text in (km, miles)]
    assert far[1] == pytest.approx(far[0] / 1.609344, abs=1)
    monkeypatch.setattr("sdrdsp.site.units", lambda: "miles")  # what the stations file says
    assert said() == miles
    assert said("--json") == said("--json", "--units", "km")  # data stay in km


def test_command_without_a_position(capsys, monkeypatch):
    def nowhere(*_args):
        raise SystemExit("no position")

    monkeypatch.setattr("sdrdsp.site.resolve", nowhere)
    monkeypatch.setattr("sys.argv", ["sdrdsp", "beacons", "--at", "2026-12-26T12:00:05"])
    cli.main()
    out = capsys.readouterr().out
    assert "4U1UN" in out and " km " not in out


def test_the_note_about_silent_beacons_ends_by_itself():
    noted = beacons.view(None, NOON)
    assert sum(b["off"] for b in noted["beacons"]) == len(beacons.OFF_AIR)
    later = beacons.view(None, NOON + 200 * 86400)
    assert not any(b["off"] for b in later["beacons"]) and later["status_date"] is None
    assert "status of" not in beacons.text_report(later, NOON + 200 * 86400)
