"""The antenna meter, from a made-up ground station and what flies around it."""

from types import SimpleNamespace

import pytest
from sdrbox.adsbmeter import Meter, sentence

from sdrbox import adsb, adsbmeter, cli


def station(now, level=-27.7, begun=0.0, **more):
    row = {"hex": "4b3fff", "type": "adsb_icao_nt", "messages": int(now - begun), "seen": 0.4}
    return {**row, "rssi": level, **more}


def feed(meter, rows, since, until):
    for t in range(since, until):
        meter.add([("roof", {"aircraft": rows(t)})], float(t))
    return meter.read(float(until - 1))


def test_a_ground_station_shows_what_moving_the_antenna_does():
    meter = Meter()
    got = feed(meter, lambda t: [station(t)], 0, 10)
    assert got["senders"] == [] and "no steady" in sentence(got)
    assert not meter.set_zero(9.0)
    got = feed(meter, lambda t: [station(t)], 10, 40)
    (one,) = got["senders"]
    assert one["level"] == -27.7 and 55 <= one["a_minute"] <= 65 and got["change"] is None
    assert meter.set_zero(39.0)
    got = feed(meter, lambda t: [station(t, -24.7)], 40, 60)
    assert got["change"] == 3.0 and sentence(got).startswith(" +3.0 dB")


def test_after_zero_a_silent_sender_is_said_and_not_forgotten():
    meter = Meter()
    feed(meter, lambda t: [station(t)], 0, 40)
    meter.set_zero(39.0)
    got = feed(meter, lambda t: [], 40, 400)
    assert got["senders"][0]["level"] is None and got["change"] is None
    assert got["senders"][0]["silent_s"] >= 300 and "worse" in sentence(got)
    got = feed(meter, lambda t: [station(t, -30.7)], 400, 410)
    assert got["change"] == -3.0


@pytest.mark.parametrize(
    "row",
    [
        {"type": "adsb_icao", "alt_baro": 30000},
        {"type": "mode_s"},  # an aircraft that says nothing about itself may still fly
        {"type": "adsb_icao_nt", "alt_baro": 1200},
    ],
)
def test_what_may_fly_is_no_measure(row):
    assert feed(Meter(), lambda t: [station(t, **row)], 0, 60)["senders"] == []


def test_a_parked_aircraft_counts_until_it_rolls():
    meter = Meter()

    def rows(t):
        north = 0.0 if t < 60 else (t - 60) * 1e-4  # 11 m a second
        return [station(t, type="adsb_icao", alt_baro="ground", lat=46.9 + north, lon=7.4)]

    assert len(feed(meter, rows, 0, 60)["senders"]) == 1
    assert feed(meter, rows, 60, 90)["senders"] == []


def test_a_receiver_that_begins_anew_and_rows_that_are_nonsense():
    meter = Meter()
    feed(meter, lambda t: [station(t)], 0, 40)
    got = feed(meter, lambda t: [station(t, begun=40.0)], 41, 80)
    assert got["senders"][0]["a_minute"] > 0
    bad = [None, 5, {}, {"hex": 3}, station(1, level="x"), station(1, messages=None)]
    meter.add([("roof", {"aircraft": bad}), ("b", None), ("c", {"aircraft": 1})], 81.0)
    assert len(meter.read(81.0)["senders"]) == 1


def test_memory_stays_small():
    meter = Meter()
    rows = [station(1, hex=f"{k:06x}") for k in range(1000)]
    meter.add([("roof", {"aircraft": rows})], 1.0)
    assert len(meter._senders) == adsbmeter.MOST
    meter.add([], 1000.0)
    assert not meter._senders


def test_on_the_command_line(tmp_path, monkeypatch, capsys):
    now = [1000.0]
    clock = SimpleNamespace(time=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
    monkeypatch.setattr(adsbmeter, "time", clock)
    monkeypatch.setattr(adsb, "read_json", lambda p: {"aircraft": [station(now[0])]})
    stations = tmp_path / "stations.yaml"
    stations.write_text("devices: {}\nstations: {}\n")
    (tmp_path / "aircraft.json").write_text("{}")
    args = ["--config", str(stations), "adsb", "meter", "--seconds", "60"]
    args += ["--source", f"roof={tmp_path}"]
    assert cli.main(args) == 0
    assert "+0.0 dB   -27.7 dBFS" in capsys.readouterr().out
    monkeypatch.setattr(adsb, "read_json", lambda p: None)
    assert cli.main(args) == 1
    assert "No ground station" in capsys.readouterr().out
