"""Every band and source in one list (reachbands.py): made-up stations, transmitters
and logs around a made-up place, counted by hand."""

import itertools
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.config import Station
from sdrbox.invent import PanelError
from sdrbox.reachbands import (
    RISE,
    SOURCES,
    WAYS,
    Tally,
    band_of,
    findings,
    gain_words,
    jobs_of,
    rise_of,
    span_words,
    spans,
    way_of,
    weak_ways,
)
from sdrbox.store import Store
from test_reachfixed import JOB, Panel, fm, listed, scan
from test_reception import DAY, HOME, Terrain, aircraft, box

from sdrbox import coverage, reachbands, reception, trafficmap

NOW = 1_780_000_000.0
SEEN = NOW - 3600


def engine(rows=(), panel=None, clock=None, path=None, **more):
    store = Store(":memory:")
    for ts, station, data, *kind in rows:
        store.add(station, data, ts, *kind)
    return reception.Reception(
        box(store, **more), path, panel=panel or Panel(), clock=clock or (lambda: NOW)
    )


def part(eng):
    return next(p for p in eng.parts if p.name == "bands")


def told(eng, days=30, setup=None):
    eng.catch_up(HOME)
    out = part(eng).answer(days, setup)
    assert eng.parts.faults() == []
    json.dumps(out)
    return out


def row(out, band, device=None):
    return next(r for r in out["rows"] if r["band"] == band and device in (None, r["device"]))


def source(out, name, device=None):
    return next(
        s for r in out["rows"] if device in (None, r["device"]) for s in r["sources"]
        if s["id"] == name
    )  # fmt: skip


def idle(out):
    return {i["id"]: i["state"] for i in out["idle"]}


# ---------------------------------------------------------------- bands and directions


def test_every_source_has_a_band_of_its_own_frequency():
    assert all(band_of(s.hz) for s in SOURCES.values())
    assert band_of(1090e6).id == "1090" and band_of(438.8e6).id == "70cm"
    assert band_of(100e6).id == "fm" and band_of(108e6).id == "air" and band_of(300e6) is None
    edges = sorted((b.low, b.high) for b in reachbands.BANDS)
    assert all(a[1] <= b[0] for a, b in itertools.pairwise(edges))  # none overlaps


def test_directions_and_heights():
    assert (way_of(0), way_of(29.9), way_of(30), way_of(359.9), way_of(360)) == (0, 0, 1, 11, 0)
    assert [rise_of(d) for d in (-3, 4.9, 5, 20, 45, 90)] == [0, 0, 1, 2, 3, 3]
    assert len(RISE) == 5


def test_directions_beside_each_other_are_one():
    assert spans([6, 7]) == [(180, 240)]
    assert spans([11, 0, 1]) == [(330, 60)]
    assert spans([0, 5, 6, 11]) == [(330, 30), (150, 210)]
    assert spans([11]) == [(330, 0)] and spans(range(WAYS)) == [(0, 360)] and spans([]) == []
    assert span_words([6, 7]) == "Between 180° and 240° (S to WSW)"
    assert span_words([11]) == "Between 330° and 360° (NNW to N)"
    assert (
        span_words([1, 6])
        == "Between 30° and 60° (NNE to ENE) and between 180° and 210° (S to SSW)"
    )


def ways(**at):
    """12 even directions, with others at some of them: w6={"heard": 1}."""
    out = [{"n": 9, "due": 10, "heard": 9, "km": 9.0, "db": None, "limit": None}
           for _ in range(WAYS)]  # fmt: skip
    for k, v in at.items():
        out[int(k[1:])] |= v
    return out


def test_a_weak_direction():
    assert weak_ways("fm", ways()) == ([], list(range(WAYS)))
    assert weak_ways("fm", ways(w6={"heard": 5}))[0] == [6]
    weak, fine = weak_ways("fm", ways(w6={"heard": 7}))  # not clearly: it says nothing
    assert weak == [] and 6 not in fine and len(fine) == 11
    assert weak_ways("fm", ways(w6={"db": -6.0}))[0] == [6]
    # Too few that should be heard there: neither weak nor fine.
    weak, fine = weak_ways("fm", ways(w6={"due": 1, "heard": 0}))
    assert weak == [] and 6 not in fine
    # A hill there: it is not the antenna.
    weak, fine = weak_ways("aircraft", ways(w6={"heard": 0, "limit": "terrain"}))
    assert weak == [] and 6 not in fine
    # What says nothing about the sender's place, or hangs on the ionosphere, does not judge.
    assert weak_ways("wspr", ways(w6={"heard": 0})) == ([], [])
    # With two or three directions there is no usual one.
    few = [w if i < 3 else w | {"due": 0} for i, w in enumerate(ways(w0={"heard": 0}))]
    assert weak_ways("fm", few)[0] == []


# ---------------------------------------------------------------- which radio listens to what


def station(run="decoder", decoder=None, freq=None, gain=None, **extra):
    return Station("s", "rtl", run, freq=freq, gain=gain, decoder=decoder, extra=extra)


@pytest.mark.parametrize(
    ("st", "want"),
    [
        (station(decoder="readsb"), [("aircraft", 1090e6)]),
        (station(decoder="ais-catcher", freq=162_000_000), [("ships", 162e6)]),
        (station(decoder="rtl_433", freq=868_300_000), [("sensors", 868.3e6)]),
        (station(decoder="multimon", freq=439_987_500), [("", 439.9875e6)]),
        (station(decoder="multimon"), []),  # no frequency known
        (station("sdrdsp", command="invent", name="tetra", freq=420_000_000), [("tetra", 420e6)]),
        (station("sdrdsp", command="invent", name="other", freq=98_000_000), [("", 98e6)]),
        (station("sdrdsp", command="rx", freq=145_500_000), [("", 145.5e6)]),
        (station("sdrdsp", command="record", freq=137_900_000), [("sat", 137.9e6)]),
        (station("sdrdsp", command="adsb"), [("aircraft", 1090e6)]),
        (station("sdrdsp", command="netwatch", slices=["tetra:420M"], search=["tetra+dmr:460M"]),
         [("tetra", 420e6), ("dmr+tetra", 460e6)]),
        (station("sdrdsp", command="netwatch", slices=["nonsense"]), []),
    ],
)  # fmt: skip
def test_what_a_station_listens_to(st, want):
    got = jobs_of(st, lambda s: s.freq)
    assert [("+".join(sorted(j.split("+"))), hz) for j, hz in got] == want


def test_the_gain_in_words():
    assert gain_words(station(gain=40.2), {"label": "LNA 7, VGA 12"}) == "LNA 7, VGA 12"
    assert gain_words(station(gain=40.2), None) == "40.2 dB"
    assert gain_words(station(), {}) == "automatic"


class Running:
    """Stations that run, and a clock to turn."""

    def __init__(self, **stations):
        self.now = NOW
        self.jobs = {
            n: SimpleNamespace(state="running", started_at=NOW, device=st.device)
            for n, st in stations.items()
        }
        self.gains = SimpleNamespace(_applied=lambda name: None)
        self.eng = engine(
            clock=lambda: self.now,
            supervisor=SimpleNamespace(jobs=lambda: dict(self.jobs)),
            extensions={"gain": self.gains},
        )
        self.eng.manager.station = stations.get
        self.eng.catch_up(HOME)

    def after(self, seconds):
        self.now += seconds
        self.eng.parts_tick()
        assert self.eng.parts.faults() == []

    def on(self):
        rows = self.eng.history().rows(
            "bands_on", "SELECT device, band, job, gain, sum(seconds) FROM bands_on"
            " GROUP BY device, band, job, gain"
        )  # fmt: skip
        return {tuple(r[:4]): round(r[4]) for r in rows}


def test_time_is_counted_by_band_and_gain():
    box_ = Running(a=Station("a", "rtl", "decoder", decoder="readsb", gain=42.1),
                   b=Station("b", "pi-rtl", "decoder", decoder="readsb"))  # fmt: skip
    box_.eng.manager.resolved["pi-rtl"].device.remote = "pi:1234"  # another antenna site
    for _ in range(5):
        box_.after(120)
    assert box_.on() == {("rtl", "1090", "aircraft", "42.1 dB"): 600}
    box_.gains._applied = lambda name: {"label": "38.6 dB"}
    box_.after(120)
    out = told(box_.eng)
    r = row(out, "1090")
    assert r["seconds"] == 720 and r["device"] == "rtl" and r["sources"] == []
    assert r["gains"] == [{"gain": "42.1 dB", "seconds": 600}, {"gain": "38.6 dB", "seconds": 120}]
    assert r["first"] == NOW and r["last"] == NOW + 720
    # Half a quarter of an hour without an aircraft says nothing yet.
    assert idle(out)["aircraft"] == "short" and idle(out)["ships"] == "never"
    # The box slept: a look stands for some minutes, never for the night.
    box_.after(30_000)
    assert sum(box_.on().values()) == 720 + 240
    for _ in range(10):
        box_.after(120)
    assert idle(told(box_.eng))["aircraft"] == "silent"
    box_.eng.close()


def test_a_job_that_ends_between_two_looks_counts():
    box_ = Running(a=Station("a", "rtl", "decoder", decoder="readsb"))
    box_.now += 45
    part(box_.eng).count("a", stopped=True)
    del box_.jobs["a"]
    box_.after(60)
    assert box_.on() == {("rtl", "1090", "aircraft", "automatic"): 45}
    box_.eng.close()


def test_a_radio_that_goes_round_shares_its_time():
    st = Station("a", "rtl", "sdrdsp", extra={"command": "netwatch",
                                              "slices": ["tetra:420M", "tetra+dmr:460M"]})  # fmt: skip
    box_ = Running(a=st)
    box_.after(120)
    on = {(b, "+".join(sorted(j.split("+")))): s for (_, b, j, _), s in box_.on().items()}
    assert on == {("uhf", "tetra"): 60, ("uhf2", "dmr+tetra"): 60}
    book = told(box_.eng)
    assert idle(book)["tetra"] == "short" and idle(book)["dmr"] == "short"
    assert next(i for i in book["idle"] if i["id"] == "tetra")["seconds"] == 120
    box_.eng.close()


def test_the_panel_counts_a_station_that_stops(monkeypatch):
    heard = {}
    manager = SimpleNamespace(settings=SimpleNamespace(demo=False, location=HOME),
                              subscribe=lambda event, fn: heard.setdefault(event, fn))  # fmt: skip
    ext = reception.make_extension(SimpleNamespace(wspr_log="/x/w.txt"), None, manager)
    ext.attach(manager)
    assert [Path(p) for p in ext.bands.logs] == [Path("/x/w.txt"), Path(trafficmap.FT8_LOG)]
    seen = []
    monkeypatch.setattr(ext.bands, "count", lambda name, **k: seen.append((name, k)))
    heard["stopped"]("adsb")
    assert seen == [("adsb", {"stopped": True})]
    monkeypatch.setattr(ext.bands, "count", lambda name, **k: 1 / 0)
    heard["stopped"]("adsb")  # stopping a station never fails here


# ---------------------------------------------------------------- the sources


def test_aircraft_are_heard_or_missed_in_sight():
    store = Store(":memory:")
    aircraft(store, 400, SEEN)
    eng = reception.Reception(box(store), panel=Terrain(), clock=lambda: NOW)
    eng.catch_up(HOME)
    watched = {  # way, km, minutes there, minutes heard, path
        (0, 60.0, 40, 38, "direct"), (18, 60.0, 40, 40, "direct"),
        (36, 60.0, 40, 6, "direct"), (54, 60.0, 40, 39, "direct"),
        (54, 290.0, 40, 0, "direct"), (54, 60.0, 40, 0, "beyond"),  # too far, behind a hill
    }  # fmt: skip
    cells = {("adsb", "rtl", az, 10, k, path): [n, 1, 0.0, got, 0.0, km, 46.6, 7.1, 9000.0, 9.0, SEEN]
             for k, (az, km, n, got, path) in enumerate(sorted(watched))}  # fmt: skip
    real = eng.history().cells
    eng.history().cells = lambda *a, table="cells": cells if table == "watched" else real(*a)
    s = source(told(eng), "aircraft")
    assert (s["due"], s["heard"], s["n"], s["whom"]) == (160, 123, 400, "aircraft")
    assert 100 < s["within_km"] < 290 and s["rise"] == [[0, 0], [123, 160], [0, 0], [0, 0]]
    assert s["weak"] == [6] and {0, 9} <= set(s["fine"])
    assert s["ways"][3]["limit"] == "terrain" and 3 not in s["fine"]  # the hill there
    # -15 dBFS wherever they were: as if at 1 km, and from there to 100 km.
    assert s["unit"] == "dBFS at 100 km" and -20 < s["level"] < 0
    eng.close()


def test_transmitters_that_are_due_and_those_without_a_place():
    known = [listed("One", 98.1e6, az=10, code="A123"), listed("Two", 98.7e6, az=100)]
    found = [fm(98.1e6, 40.0), fm(97.5e6, 22.0, pi="F00D", name="Far")]
    out = told(
        engine([(SEEN, JOB, scan("fm-stations", 98e6, found, seconds=2400.0))], Panel(known))
    )
    r, s = row(out, "fm"), source(out, "fm")
    assert r["device"] == "nesdr" and r["seconds"] == 2400 and r["gains"] == []
    assert (s["due"], s["heard"], s["who"], s["unplaced"], s["n"]) == (2, 1, 2, 1, 2)
    assert s["ways"][0] == {"n": 1, "due": 1, "heard": 1, "km": 20.0, "db": None, "limit": None}
    assert s["ways"][3]["due"] == 1 and s["ways"][3]["heard"] == 0
    assert s["level"] == 22.0 and s["unit"] == "dB over the noise" and s["last"] == SEEN
    assert "fm" not in idle(out)


def test_the_same_band_on_another_radio_is_another_row():
    one = scan("fm-stations", 98e6, [fm(98.1e6, 40.0)], seconds=100.0)
    two = scan("fm-stations", 98e6, [fm(98.1e6, 20.0)], seconds=50.0)
    out = told(engine([(SEEN, JOB, one), (SEEN, "job@rtl", two)],
                      Panel([listed("One", 98.1e6, code="A123")])))  # fmt: skip
    assert [r["device"] for r in out["rows"] if r["band"] == "fm"] == ["nesdr", "rtl"]
    assert source(out, "fm", "nesdr")["level"] == 40 and source(out, "fm", "rtl")["level"] == 20
    assert source(out, "fm", "rtl")["due"] == 0  # judged for the radio that listened most


def test_networks_of_the_authorities_are_counted_and_not_listed():
    """A carrier of 380 to 400 MHz: how many and how strong, never where it sends."""
    found = [{"frequency_hz": 399.1e6 + k * 1e5, "level_db": 10.0 + k, "direction": "down",
              "network": "secret", "scrambling_code": 31323} for k in range(5)]  # fmt: skip
    found.append({"frequency_hz": 389.1e6, "level_db": 3.0, "direction": "up"})  # a radio: left out
    block = {"event": "invent", "name": "tetrapol", "freq": 399.3e6, "seconds": 30.0,
             "result": {"carriers": found}}  # fmt: skip
    eng = engine([(SEEN, JOB, block), (SEEN + 60, JOB, block)])
    out = told(eng)
    r, s = row(out, "gov"), source(out, "tetrapol")
    assert (s["who"], s["unplaced"], s["n"], s["level"], s["ways"]) == (5, 5, 10, 12.0, None)
    assert r["seconds"] == 60 and s["km"] is None
    text = json.dumps(out)
    assert "secret" not in text and "399" not in text and "31323" not in text
    # A look that found none: somebody listened.
    empty = block | {"result": {"carriers": []}, "seconds": 3000.0}
    assert idle(told(engine([(SEEN, JOB, empty)])))["tetrapol"] == "silent"
    eng.close()


def wspr_line(when, call, loc, snr, dbm, mhz=14.0971):
    return f"{when} {snr:3d}  0.3  {mhz:.6f}  {call} {loc} {dbm}  0  1  0\n"


def test_the_logs_of_short_wave_are_read_once(tmp_path, monkeypatch):
    import time as clock

    now = clock.mktime((2026, 6, 1, 12, 0, 0, 0, 0, 0))
    stamp = lambda ago: clock.strftime("%y%m%d %H%M", clock.gmtime(now - ago))  # noqa: E731
    log = tmp_path / "ALL_WSPR.TXT"
    log.write_text(
        wspr_line(stamp(3600), "G4ABC", "IO91", -18, 37)
        + wspr_line(stamp(1800), "K1JT", "FN20", -27, 23)
        + wspr_line(stamp(1700), "DL1ZZ", "JO62", -8, 30, 7.0401)
    )
    eng = engine(clock=lambda: now, supervisor=SimpleNamespace(jobs=dict))
    bands = part(eng)
    bands.logs = (log, tmp_path / "none")
    eng.catch_up(HOME)
    for step in range(3):  # looks in between do not read them again
        bands._read_logs -= 10_000 * (step == 2)
        eng.parts_tick()
    out = told(eng)
    s = source(out, "wspr")
    twenty = next(s for s in row(out, "20m", "WSPR spots")["sources"])
    # As if each had sent with 1 W (30 dBm): -25 and -20 dB.
    assert (twenty["n"], twenty["who"], twenty["level"]) == (2, 2, -25.0)
    assert 5500 < twenty["km"] < 6700 and twenty["ways"][way_of(295)]["n"] == 1
    assert row(out, "40m")["log"] is True and row(out, "40m")["antenna"] is None
    assert s["weak"] == [] and s["due"] == 0  # the ionosphere decides, not the antenna
    assert idle(out)["ft8"] == "never"
    with log.open("a") as fh:
        fh.write(wspr_line(stamp(0), "OH6XX", "KP22", -12, 37))
    now += 1200
    eng.parts_tick()
    assert next(s for s in row(told(eng), "20m")["sources"])["n"] == 3
    eng.close()


def ham(ts, call, locator, mhz=14.0745, mode="FT8", snr=-10, **more):
    data = {"type": "ham_spot", "callsign": call, "locator": locator, "mode": mode, "freq": mhz}
    return ts, "OpenWebRX+", data | {"snr": snr} | more, "ham"


def test_the_spots_of_openwebrx_count_without_a_log(tmp_path):
    eng = engine([
        ham(NOW - 3000, "K1ABC", "FN42"),
        ham(NOW - 2985, "K1ABC", "FN42"),  # the same quarter of an hour
        ham(NOW - 2000, "DL1ZZ", "JO62", 7.0745, snr=-4),
        ham(NOW - 1900, "DL2ZZ", None, 7.0745),  # sent no locator
        ham(NOW - 1800, "G4ABC", "IO91", 14.0971, "WSPR", -18, dbm=37),
        ham(NOW - 200_000, "G4OLD", "IO91"),  # before the last day
    ], supervisor=SimpleNamespace(jobs=dict))  # fmt: skip
    for _step in range(3):
        part(eng)._read_logs = -1e9
        eng.catch_up(HOME)
        eng.parts_tick()
    out = told(eng)
    assert source(out, "ft8")["n"] == 1 and row(out, "20m", "FT8 spots")["log"] is True
    assert [s["n"] for s in row(out, "40m")["sources"]] == [1]
    wspr = source(out, "wspr")
    assert (wspr["n"], wspr["level"]) == (1, -25.0)  # as if sent with 1 W
    assert "OpenWebRX+" in SOURCES["ft8"].start and "OpenWebRX+" in SOURCES["wspr"].start
    eng.close()


@pytest.mark.parametrize("first", ["log", "messages"])
def test_a_spot_in_the_log_and_the_messages_counts_once(tmp_path, first):
    """Whichever of the two the box reads first, also when the other one follows later."""
    import time as clock

    log = tmp_path / "ALL.TXT"
    stamp = clock.strftime("%y%m%d_%H%M%S", clock.gmtime(NOW - 60))
    now = [NOW]
    store_row = ham(NOW - 58, "K1ABC", "FN42")
    eng = engine([store_row] if first == "messages" else [], clock=lambda: now[0],
                 supervisor=SimpleNamespace(jobs=dict))  # fmt: skip
    line = f"{stamp}    14.074 Rx FT8    -12  0.1 1234 CQ K1ABC FN42\n"
    log.write_text(line if first == "log" else "")
    part(eng).logs = (tmp_path / "none", tmp_path)
    eng.catch_up(HOME)
    eng.parts_tick()
    assert source(told(eng), "ft8")["n"] == 1
    log.write_text(line)
    if first == "log":
        eng.store().add(store_row[1], store_row[2], store_row[0], "ham")
    eng.store().add(*(lambda r: (r[1], r[2], r[0], r[3]))(ham(NOW - 50, "K2ABC", "FN42")))
    now[0] += 700
    eng.parts_tick()
    got = source(told(eng), "ft8")
    assert (got["n"], got["who"]) == (2, 2)
    eng.close()


def test_ft8_from_the_folder_of_wsjtx(tmp_path):
    line = "231114_221315    14.074 Rx FT8    -12  0.1 1234 CQ K1ABC FN42\n"
    (tmp_path / "ALL.TXT").write_text(line)
    notes = []
    [spot] = trafficmap.ft8_log_spots(tmp_path, 0, 2e9, notes)
    assert spot["call"] == "K1ABC" and notes == []
    assert trafficmap.wspr_log_spots(tmp_path / "none", 0, 2e9) == []


def sky(az, el, heard, prn=1):
    return {"prn": prn, "azimuth": az, "elevation": el, "heard": heard}


def test_low_satellites_do_not_make_the_north_weak():
    """At 46 degrees north the GPS satellites in the north stand low, and every antenna
    hears low ones worse."""

    def heard_in_the_north(low_heard):
        t = Tally("gps")
        for way in range(WAYS):
            az = way * 30 + 15
            if way in (0, 11):
                t.judge(az, 10, 40, low_heard)
            else:
                t.judge(az, 10, 20, 8)  # 40 % of the low ones
                t.judge(az, 60, 40, 39)
        return t.told()

    got = heard_in_the_north(15)
    assert got["weak"] == [] and {0, 11} <= set(got["fine"])
    assert heard_in_the_north(0)["weak"] == [0, 11]  # a wall there
    # Nothing at that height anywhere else: nobody can say.
    t = Tally("gps")
    for way in range(WAYS):
        t.judge(way * 30 + 15, 10 if way == 0 else 60, 40, 5 if way == 0 else 39)
    got = t.told()
    assert got["weak"] == [] and 0 not in got["fine"] and len(got["fine"]) == 11


def test_a_few_misses_can_be_chance():
    """Three aircraft are 30 minutes: that all of one were missed proves nothing."""
    t = Tally("aircraft")
    for way in range(WAYS):
        t.judge(way * 30 + 15, 3, 30, 12 if way == 6 else 21)
    assert t.told()["weak"] == []
    t = Tally("aircraft")
    for way in range(WAYS):
        t.judge(way * 30 + 15, 3, 600, 240 if way == 6 else 420)
    assert t.told()["weak"] == [6]


def test_gps_counts_what_stands_over_the_land(tmp_path):
    entry = {
        "time": SEEN, "device": "rtl",
        "satellites": [{"prn": 1, "cn0_dbhz": 44.0}, {"prn": 2, "cn0_dbhz": 40.0}],
        "sky": [sky(200, 60, True), sky(210, 30, True, 2), sky(300, 50, False, 3),
                sky(90, 6, False, 4), sky(200, 4, False, 5), {"prn": 6}],
    }  # fmt: skip
    path = tmp_path / "gps.jsonl"
    old = entry | {"time": NOW - 90 * DAY}
    path.write_text(
        "".join(json.dumps(e) + "\n" for e in (old, entry, entry | {"simulated": True}))
    )
    eng = engine(panel=Terrain(), gps=SimpleNamespace(results=path))
    s = source(told(eng), "gps", "rtl")
    # Behind the hill at 90° and near the horizon no antenna hears one.
    assert (s["due"], s["heard"], s["who"], s["n"]) == (3, 2, 2, 2)
    assert s["level"] in (40.0, 44.0) and s["unit"] == "dB-Hz" and s["km"] is None
    assert s["rise"] == [[0, 0], [0, 0], [1, 1], [1, 2]]
    assert s["ways"][6]["heard"] == 1 and s["ways"][10] == {
        "n": 0, "due": 1, "heard": 0, "km": None, "db": None, "limit": None}  # fmt: skip
    eng.close()


def test_satellites_of_recorded_passes(monkeypatch):
    dots = [[200, 3, 0, None], [200, 20, 1, 12.0], [200, 50, 1, 16.0], [200, 70, 0, None]]
    passes = [{"satellite": "X", "freq": 137.9e6, "time": SEEN, "device": "nesdr", "dots": dots},
              {"satellite": "Y", "freq": 435e6, "time": SEEN, "device": None, "dots": dots[:1]}]  # fmt: skip
    eng = engine()
    monkeypatch.setattr(eng, "_sats", lambda days, setup: passes)
    out = told(eng)
    s = source(out, "sat")
    assert (s["due"], s["heard"], s["n"], s["who"]) == (3, 2, 2, 1)
    assert s["rise"] == [[0, 0], [0, 0], [1, 1], [1, 2]] and row(out, "wx")["device"] == "nesdr"
    assert all(r["band"] != "70cm" for r in out["rows"])  # it never rose over the land


def test_sensors_are_on_the_band_the_radio_listened_to():
    eng = engine()
    bands = part(eng)
    book = reachbands.Book(bands, None, {"id": 1}, None, 0, 0, 1e18)
    assert book._sensors_hz("rtl") == 433.92e6
    book.on = {("868", "rtl"): {"seconds": 90.0}, ("70cm", "rtl"): {"seconds": 10.0}}
    assert book._sensors_hz("rtl") == 868.3e6 and book._sensors_hz("nesdr") == 433.92e6


# ---------------------------------------------------------------- before and after


def two_setups(shift, n=5, gains=("40.2 dB", "40.2 dB"), where=HOME, spread=0.0):
    now = [NOW - 10 * DAY]
    eng = engine(clock=lambda: now[0])
    eng.catch_up(HOME)
    fixed, bands = (next(p for p in eng.parts if p.name == k) for k in ("fixed", "bands"))
    hist = eng.history()
    ids = [hist.setups()[0]["id"], hist.add_setup(NOW - 5 * DAY, "New roof", where)]
    for i, number in enumerate(ids):
        ts = NOW - (8 - 5 * i) * DAY
        at = (number, int(ts // DAY), "nesdr")
        for k in range(n):
            level = 20 + k + i * (shift + spread * (k - n // 2))
            fixed._note(at, "dmr", 438.5e6 + 25e3 * k, str(k), ts, 3, level)
        fixed._look(at, "dmr", 437e6, 440e6, ts, 60.0)
        bands._on[(*at, "70cm", "dmr", gains[i])] = [60.0, ts, ts + 60]
    hist.save(fixed.write)
    hist.save(bands.write)
    now[0] = NOW
    return eng


def change(eng):
    out = part(eng).answer(30)
    r = row(out, "70cm")
    eng.close()
    return r["change"], [f["text"] for f in out["findings"] if f["kind"] == "change"]


def test_steady_senders_before_and_after():
    """A repeater needs no known place to tell what a new antenna is worth."""
    got, [text] = change(two_setups(+4.0))
    assert got == {
        "n": 5,
        "db": 4.0,
        "from": 4.0,
        "to": 4.0,
        "than": "First setup",
        "other_gain": False,
    }
    assert text.startswith("70 cm on nesdr: the same 5 steady senders arrive 4 dB stronger than")
    got, [text] = change(two_setups(-3.0, gains=("40.2 dB", "33.8 dB")))
    assert got["other_gain"] and "3 dB weaker" in text and "not the antenna alone" in text
    got, [text] = change(two_setups(0.4))
    assert "as strong as with" in text
    got, [text] = change(two_setups(0.0, spread=3.0))
    assert "single ones between -6 and +6 dB" in text
    assert change(two_setups(4.0, n=3)) == (None, [])  # too few of them
    assert change(two_setups(4.0, where=(46.6, 7.0)))[0] is None  # at another place


# ---------------------------------------------------------------- what it says together


def judged(band, weak, fine, device="rtl", source="aircraft", **more):
    b = reachbands.BY_ID[band]
    return {"band": band, "short": b.short, "device": device, "seconds": 1000, "gains": [],
            "change": None, "sources": [{"id": source, "weak": weak, "fine": fine}], **more}  # fmt: skip


def test_one_band_or_several_are_weak_there():
    every = list(range(WAYS))
    rest = [w for w in every if w not in (6, 7)]
    both = [judged("1090", [6, 7], rest), judged("fm", [6, 7], rest)]
    [f] = findings(both)
    assert f["kind"] == "around" and f["ways"] == [6, 7]
    assert "Between 180° and 240° (S to WSW), FM radio and 1090 MHz are both weaker" in f["text"]
    [f] = findings([*both, judged("gps", [6, 7], rest)])
    assert "are all weaker" in f["text"]
    low = [judged("fm", [], every), judged("70cm", [], every)]
    [f] = findings([judged("1090", [6], rest), *low])
    assert (
        f["kind"] == "alone"
        and "1090 MHz is weaker than elsewhere, and FM radio and 70 cm are" in f["text"]
    )
    assert "stop high frequencies before low ones" in f["text"]
    [f] = findings([judged("1090", [6], rest), judged("fm", [], every)])
    assert "FM radio is not. A wall, a roof or trees stop high" in f["text"]
    [f] = findings([judged("fm", [6], rest), judged("1090", [], every)])
    assert "1090 MHz is not. So the antenna on that band" in f["text"]
    # Satellites overhead are heard over any wall: they do not clear it.
    for source, band in (("gps", "gps"), ("sat", "wx")):
        [f] = findings([judged("1090", [6], rest), judged(band, [], every, source=source)])
        assert "stays open" in f["text"]
    [f] = findings([judged("1090", [6], rest)])
    assert "stays open" in f["text"]
    [f] = findings([judged("1090", [], every), judged("fm", [], every)])
    assert f["kind"] == "even"
    assert findings([judged("1090", [], every)]) == [] and findings([]) == []


def test_two_gains_in_one_time_are_mixed():
    gains = [{"gain": "40 dB", "seconds": 600}, {"gain": "20 dB", "seconds": 380},
             {"gain": "10 dB", "seconds": 20}]  # fmt: skip
    [f] = findings([judged("1090", [], [], gains=gains)])
    assert f["kind"] == "gain" and "2 gains" in f["text"] and "10 dB" not in f["text"]


def test_a_level_against_the_rest_needs_two_senders():
    t = Tally("fm")
    t.off(10, -9.0)
    assert t.told()["weak"] == []
    t.off(20, -7.0)
    got = t.told()
    assert got["weak"] == [0] and got["ways"] is None and got["rise"] is None


# ---------------------------------------------------------------- keeping it


def test_old_days_become_weeks_and_nothing_is_lost(monkeypatch):
    eng = engine()
    eng.catch_up(HOME)
    bands, hist = part(eng), eng.history()
    number, today = hist.setups()[0]["id"], int(NOW // DAY)
    for back in range(60):
        day = today - back
        bands._on[number, day, "rtl", "1090", "aircraft", "40 dB"] = [
            10.0,
            day * DAY,
            day * DAY + 9,
        ]
        bands._far[number, day, "wspr", "20m", 3] = [1, 1 << (back % 60), -20.0, 1, 100.0 + back, day * DAY]  # fmt: skip
        bands._cell((number, day, "rtl"), 399_100_000, day * DAY, 1, 12.0, 5.0)
    hist.save(bands.write)
    before = told(eng, days=0)
    hist.save(lambda db: bands.compact(db, today))
    assert told(eng, days=0) == before
    for table in bands.tables:
        [(n,)] = hist.rows(table, f"SELECT count(*) FROM {table}")
        assert n < 25
    monkeypatch.setattr(reachbands, "MAX_ROWS", 3)
    hist.save(lambda db: bands.compact(db, today))
    assert hist.rows("bands_on", "SELECT count(*) FROM bands_on")[0][0] <= 3
    eng.close()


def test_a_period_and_an_older_setup():
    eng = two_setups(4.0)
    bands = part(eng)
    assert bands.answer(1)["rows"] == []  # nothing in the last day
    first = eng.history().setups()[0]["id"]
    out = bands.answer(30, first)
    assert out["setup"] == first and row(out, "70cm")["change"] is None
    assert source(out, "dmr")["level"] == 22.0
    with pytest.raises(reception.ReceptionError):
        bands.answer(30, 99)
    eng.close()


# ---------------------------------------------------------------- the page


@pytest.fixture
def demo():
    # A successful lookup populates the engine's demo history. Each test needs
    # its own first request, regardless of which calculator is available.
    eng = reception.Reception(box(None, demo=True), None, None, lambda: NOW)
    app = FastAPI()

    async def ask(fn, *args):
        return fn(*args)

    part(eng).routes(app, ask)
    with TestClient(app) as c:
        yield c
    eng.close()


def test_the_demo_without_the_program_that_does_the_sums(demo, monkeypatch):
    """Everything else is told, and what is missing and why. It is asked again next time."""
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", "no-such-python")
    out = demo.get("/api/reception/bands?days=30").json()
    assert "no-such-python not found" in out["without"]
    heard = {s["id"] for r in out["rows"] for s in r["sources"] if s["n"]}
    assert {"aircraft", "gps", "aprs", "sonde"} <= heard and not {"fm", "dmr"} & heard
    assert not {"fm", "dmr", "tetra", "digi", "base"} & set(idle(out))
    text = list(reachbands.lines(out))
    assert any("are not judged this time: no-such-python not found" in line for line in text)
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", "another-missing-python")
    retry = demo.get("/api/reception/bands?days=30").json()
    assert "another-missing-python not found" in retry["without"]


def test_the_list_without_the_senders_that_never_move():
    free = Panel([listed("One", 98.1e6)])

    def busy(args, timeout=0):
        if args[0] == "reception-fixed":
            raise PanelError("too many experiments still running, try again in a moment")
        return free(args, timeout)

    eng = engine([(SEEN, JOB, scan("fm-stations", 98e6, [fm(98.1e6)]))], panel=busy)
    out = told(eng)
    assert "too many experiments" in out["without"] and "fm" not in idle(out)
    eng.panel = free
    out = told(eng)  # asked again, not remembered
    assert out["without"] is None and source(out, "fm")["who"] == 1
    eng.close()


def test_the_demo_shows_every_kind_of_answer(demo, monkeypatch):
    pytest.importorskip("numpy")
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    r = demo.get("/api/reception/bands?days=30")
    assert r.status_code == 200 and len(r.content) < 60_000
    out = r.json()
    assert out["demo"] and len(out["rows"]) >= 9
    assert {f["kind"] for f in out["findings"]} == {"around", "alone", "change", "gain"}
    assert set(idle(out).values()) == {"never", "silent"}
    around = next(f for f in out["findings"] if f["kind"] == "around")
    assert set(around["ways"]) == {6, 7}  # the metal roof of the made-up station
    assert {"fm", "1090"} <= set(around["bands"])
    heard = {s["id"] for r in out["rows"] for s in r["sources"] if s["n"]}
    assert {"aircraft", "gps", "sat", "fm", "dmr", "digi", "aprs", "sonde", "wspr", "ft8",
            "tetrapol"} <= heard  # fmt: skip
    assert demo.get("/api/reception/bands?days=-1").status_code == 422


def test_a_box_without_a_setup_has_an_empty_list():
    eng = engine()
    out = part(eng).answer(30)
    assert out["rows"] == [] and out["findings"] == []
    assert set(idle(out)) == {k for k, s in SOURCES.items() if s.start}
    assert coverage.compass(0) == "N"
    eng.close()


# ---------------------------------------------------------------- senders that are always on


def look(kind, freq, found, rate=8000.0, seconds=60.0, **more):
    return {"event": "invent", "name": "known-senders", "freq": freq, "rate": rate,
            "seconds": seconds, "result": {"kind": kind, "senders": found, **more}}  # fmt: skip


def test_the_frequency_says_what_the_experiment_looks_for():
    def job(freq):
        return jobs_of(station("sdrdsp", command="invent", name="known-senders"), lambda s: freq)

    assert job(None) == [("nav", 113e6)]
    assert job(77.5e3) == [("time", 77.5e3)] and job(14.1e6) == [("ncdxf", 14.1e6)]
    assert job(227.36e6) == [("dab", 227.36e6)] and job(1626.27e6) == [("iridium", 1626.27e6)]
    assert job(144.45e6) == [("beacon", 144.45e6)] and job(145.7e6) == [("repeater", 145.7e6)]
    assert job(300e6) == [("", 300e6)]


def test_time_senders_and_short_wave_beacons():
    rows = [
        (SEEN, JOB, look("time", 77.5e3, [{"name": "DCF77", "level_db": 31.0}])),
        (SEEN + 60, JOB, look("time", 77.5e3, [])),
        (SEEN + 300, JOB, look("ncdxf", 14.1e6, [
            {"call": "OH2B", "lat": 60.3, "lon": 24.4, "steps": 4, "level_db": 20.0},
            {"call": "4X6TU", "lat": 32.05, "lon": 34.8, "steps": 1, "level_db": 2.0}],
            seconds=180.0)),
    ]  # fmt: skip
    out = told(engine(rows))
    dcf = source(out, "time")
    assert (dcf["n"], dcf["due"], dcf["heard"], dcf["who"], dcf["level"]) == (1, 2, 1, 1, 31.0)
    assert 200 < dcf["km"] < 600 and row(out, "lw")
    hf = source(out, "ncdxf")
    # The ionosphere decides what arrives: nothing is missed there.
    assert (hf["n"], hf["who"], hf["due"], hf["weak"]) == (2, 2, 0, [])
    assert hf["level"] in (0.0, 30.0) and hf["km"] > 2000
    assert {s for s in ("time", "ncdxf", "iridium") if s in idle(out)} == {"iridium"}


def test_satellites_are_told_when_their_orbits_are_there(monkeypatch):
    from sdrbox import knownsky

    eng = engine([
        (SEEN, JOB, look("iridium", 1626.27e6, [{}], 250e3, 20.0, t0=SEEN - 20)),
        (SEEN + 20, JOB, look("orbcomm", 137.5e6, [{}], 800e3, 20.0, t0=SEEN)),
        (SEEN + 40, JOB, look("inmarsat", 1541.45e6, [
            {"frequency_hz": 1_541_450_000, "level_db": 11.0}], 48e3, 6.0)),
    ])  # fmt: skip
    asked = []
    monkeypatch.setattr(part(eng), "_group", lambda name: asked.append(name) or ["an orbit"])
    points = [knownsky.Point("A", 100.0, 60.0, True, 12.0), knownsky.Point("B", 200.0, 40.0, False, None),
              knownsky.Point("C", 300.0, 1.0, False, None)]  # hardly above the land  # fmt: skip
    monkeypatch.setattr(knownsky, "iridium", lambda *a: points)
    monkeypatch.setattr(knownsky, "orbcomm", lambda *a: None)  # it fits none
    eng.catch_up(HOME)
    assert not asked  # reading asks no service
    part(eng).look_up(NOW)
    eng.history().save(part(eng).write)
    out = part(eng).answer(30)
    assert asked == ["iridium-NEXT", "orbcomm"]
    ring = source(out, "iridium")
    assert (ring["n"], ring["who"], ring["due"], ring["heard"], ring["level"]) == (1, 1, 2, 1, 12.0)
    assert ring["ways"][3]["heard"] == 1 and ring["ways"][6]["due"] == 1
    few = source(out, "orbcomm")
    assert (few["n"], few["due"], few["unplaced"], few["ways"]) == (1, 0, 1, None)
    still = source(out, "inmarsat")
    assert (still["n"], still["due"], still["heard"]) == (1, 1, 1)
    # Old days become weeks here too.
    eng.history().save(lambda db: part(eng).compact(db, int(NOW // 86400) + 60))
    assert source(part(eng).answer(0), "iridium")["due"] == 2


def test_without_a_network_the_orbits_are_not_asked_every_minute(monkeypatch):
    from sdrbox import scheduler

    asked = []

    class Source:
        def __init__(self):
            self.errors = []

        def group(self, name):
            asked.append(name)
            return []

    now = [NOW]
    eng = engine(clock=lambda: now[0])
    monkeypatch.setattr(scheduler, "element_source", lambda config: Source())
    eng.manager.config = object()
    assert part(eng)._group("orbcomm") == [] and part(eng)._group("orbcomm") == []
    now[0] += 3600
    part(eng)._group("orbcomm")
    assert len(asked) == 2


def test_vor_and_transmitters_of_dab_are_in_the_list():
    known = [listed("FRI Fribourg", 110.85e6, 200, 30, "nav", None, "FRI"),
             listed("WIL Willisau", 110.25e6, 90, 40, "nav", None, "WIL")]  # fmt: skip
    found = [{"system": "VOR", "name": "FRI", "frequency_hz": 110_850_000, "level_db": 30.0}]
    out = told(engine([(SEEN, JOB, look("nav", 110.5e6, found, 2.4e6, 10.0))], Panel(known)))
    vor = source(out, "nav")
    assert (vor["due"], vor["heard"], vor["who"], vor["counts"]) == (
        2, 1, 1, "looks that found one")  # fmt: skip
    assert row(out, "air")["seconds"] == 10


def test_a_silent_source_does_not_make_each_reading_longer():
    now = [NOW]
    eng = engine([], clock=lambda: now[0], supervisor=SimpleNamespace(jobs=dict))
    eng.catch_up(HOME)
    eng.parts_tick()
    asked, rows = [], eng.store().rows
    eng.store().rows = lambda *a, **k: asked.append(a[1]) or rows(*a, **k)
    for _day in range(5):
        now[0] += 86400
        asked.clear()
        part(eng).read_logs(now[0])
    assert now[0] - asked[0] <= 2 * 86400 + 900
    eng.close()
