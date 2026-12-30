"""Senders that never move (reachfixed.py): made-up transmitters around a made-up
place, with a made-up loss on the way, counted by hand."""

import base64
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.invent import PanelError
from sdrbox.reachparts import Decode
from sdrbox.store import Store
from test_reception import DAY, HOME, Terrain, box

from sdrbox import coverage, reachfixed, reception

NOW = 1_780_000_000.0
SEEN = NOW - 3600
JOB = "job@nesdr"  # an experiment on that radio


class Panel(Terrain):
    """Answers for the lists and the ways like sdrdsp.rfmap.fixed: `known` is on the
    lists, and the way to a place costs what `bent` says for its direction."""

    def __init__(self, known=(), bent=lambda az: 0.0, echo=None):
        super().__init__()
        self.known, self.bent, self.echo = list(known), bent, echo

    def way(self, lat, lon, hz):
        km, az = coverage.distance_km(*HOME, lat, lon), coverage.bearing_deg(*HOME, lat, lon)
        extra = self.bent(az)
        return {"km": round(km, 2), "az": round(az % 360, 1), "free": 100.0, "bent": extra,
                "scattered": 60.0 if extra else None, "direct": not extra, "ground_m": 500}  # fmt: skip

    def __call__(self, args, timeout=0):
        if args[0] == "reception-land":
            self.calls.append(args)
            if self.echo is None:
                raise PanelError("No terrain tiles for this place.")
            table = base64.b64encode(bytes([self.echo]) * (4 * 8)).decode()
            return {"radius_km": 200.0, "rings": 8, "ring_m": 500.0, "heights": None,
                    "ways": {"azimuths": 4, "echo": table}}  # fmt: skip
        if args[0] != "reception-fixed":
            return super().__call__(args, timeout)
        self.calls.append(args)
        text = next((a.split("=", 1)[1] for a in args if a.startswith("--points=")), "")
        points = [[float(v) for v in p.split(",")] for p in text.split(";") if p]
        senders = [s | self.way(s["lat"], s["lon"], s["hz"]) for s in self.known]
        return {
            "senders": senders if "--folder" in args else [],
            "points": [self.way(*p[:3]) for p in points],
        }


def at(az, km):
    lat, lon = coverage.destination(*HOME, az, km)
    return round(lat, 5), round(lon, 5)


def listed(name, hz, az=0.0, km=20.0, kind="fm", dbm=60.0, code=None, site=None, credit=None):
    lat, lon = at(az, km)
    return {"kind": kind, "hz": round(hz), "name": name, "site": site, "code": code, "lat": lat,
            "lon": lon, "power_dbm": dbm, "credit": credit}  # fmt: skip


def scan(name, freq, found, rate=2.4e6, seconds=3.0, **more):
    """One block of an experiment, as the message store keeps it."""
    key = {"fm-stations": "stations", "dmr": "channels", "tetra": "carriers"}[name]
    return {"event": "invent", "name": name, "freq": freq, "rate": rate, "seconds": seconds,
            "result": {key: found, **more}}  # fmt: skip


def fm(hz, level=40.0, pi="A123", name="One", **more):
    return {"frequency_hz": hz, "level_db": level, "pi": pi, "name": name, **more}


def engine(rows=(), panel=None, path=None, now=NOW):
    store = Store(":memory:")
    for ts, station, data, *kind in rows:
        store.add(station, data, ts, *kind)
    return reception.Reception(box(store), path, panel=panel or Panel(), clock=lambda: now)


def part(eng):
    return next(p for p in eng.parts if p.name == "fixed")


def told(eng, days=30, setup=None, device=None):
    eng.catch_up(HOME)
    assert eng.parts.faults() == []
    return part(eng).senders(days, setup, device)


def states(out):
    return {s["name"]: s["state"] for s in out["senders"]}


def band(out, kind="fm"):
    return next(b for b in out["bands"] if b["kind"] == kind)


# ---------------------------------------------------------------- what was heard


def test_heard_and_not_heard_and_never_looked_for():
    known = [
        listed("One", 98.1e6, code="A123"),
        listed("Two", 98.7e6, az=90),
        listed("Three", 104.3e6, az=180),  # no slice reached it
        listed("Edge", 99.15e6, az=270),  # at the deaf edge of the slice
    ]
    eng = engine([(SEEN, JOB, scan("fm-stations", 98e6, [fm(98.103e6)]))], Panel(known))
    out = told(eng)
    assert states(out) == {"One": "heard", "Two": "missing", "Three": "never", "Edge": "never"}
    b = band(out)
    assert (b["known"], b["due"], b["due_heard"], b["odd"]) == (4, 2, 1, 0)
    assert b["count"]["never"] == 2 and b["device"] == "nesdr"
    assert (b["looks"], b["seconds"], b["last"]) == (1, 3, SEEN)
    one = next(s for s in out["senders"] if s["name"] == "One")
    assert (one["n"], one["level"], one["ts"], one["way"]) == (1, 40.0, SEEN, "direct")
    # Sorted by what is worth attention: the missing one first.
    assert out["senders"][0]["name"] == "Two"
    eng.close()


def test_reading_twice_counts_once_and_restart_reads_again():
    eng = engine([(SEEN, JOB, scan("fm-stations", 98e6, [fm(98.1e6)]))],
                 Panel([listed("One", 98.1e6, code="A123")]))  # fmt: skip
    for _ in range(3):
        out = told(eng)
    assert out["senders"][0]["n"] == 1 and band(out)["looks"] == 1
    eng.restart()
    out = told(eng)
    assert out["senders"][0]["n"] == 1 and band(out)["looks"] == 1
    eng.close()


def test_what_should_arrive_by_hand():
    # 60 dBm + 2 dB - 100 dB free - 30 dB bent = -68 dBm.
    eng = engine([(SEEN, JOB, scan("fm-stations", 98e6, []))],
                 Panel([listed("One", 100e6)], bent=lambda az: 30.0))  # fmt: skip
    [one] = told(eng)["senders"]
    # Noise at 100 MHz: 72.5 - 27.7 x 2 = 17.1 dB, with 6 dB of the receiver 17.4 dB,
    # over -174 dBm/Hz in 200 kHz (53 dB): -103.6 dBm. So 35.6 dB, and FM wants 25.
    assert reachfixed.noise_dbm("fm", 100e6) == pytest.approx(-103.6, abs=0.1)
    assert one["margin"] == 11 and one["extra_db"] == 30 and one["way"] == "bent"
    eng.close()


def test_the_cheapest_way_is_the_way():
    bent = {"direct": False, "bent": 40.0, "scattered": 50.0}
    assert reachfixed.cheapest(bent, None) == ("bent", 40.0)
    assert reachfixed.cheapest(bent, 35.0) == ("reflected", 35.0)
    assert reachfixed.cheapest(bent | {"bent": 70.0}, 60.0) == ("scattered", 50.0)
    free = {"direct": True, "bent": 1.0, "scattered": None}
    assert reachfixed.cheapest(free, 20.0) == ("direct", 1.0)


def test_reflections_come_from_the_table_of_the_wide_terrain():
    table = [255] * 32
    table[1 * 8 + 0], table[1 * 8 + 7] = 21, 33  # to the east, near and 200 km away
    land = {"rings": 8, "ring_m": 500.0, "radius_km": 200.0,
            "ways": {"azimuths": 4, "echo": base64.b64encode(bytes(table)).decode()}}  # fmt: skip
    echoes = reachfixed.Echoes(land)
    assert echoes.at(90, 0.0) == 21.0 and echoes.at(80, 200.0) == 33.0
    assert echoes.at(90, 20.0) is None and echoes.at(0, 200.0) is None  # nothing there
    assert echoes.at(90, 900.0) is None and reachfixed.Echoes(None).at(90, 0.0) is None
    eng = engine([(SEEN, JOB, scan("fm-stations", 98e6, []))],
                 Panel([listed("One", 98.1e6)], bent=lambda az: 45.0, echo=30))  # fmt: skip
    [one] = told(eng)["senders"]
    assert (one["way"], one["extra_db"]) == ("reflected", 30)
    eng.close()


def test_hidden_uncertain_and_heard_although_hidden():
    # To the south 60 dB in the way, to the west 35 dB, elsewhere nothing.
    bent = lambda az: 60.0 if 135 < az < 225 else 35.0 if az > 225 and az < 315 else 0.0  # noqa: E731
    known = [listed("South", 98.1e6, az=180), listed("West", 98.5e6, az=270),
             listed("Odd", 97.5e6, az=170, code="B1"), listed("North", 97.9e6, az=0)]  # fmt: skip
    rows = [(SEEN, JOB, scan("fm-stations", 98e6, [fm(97.5e6, pi="B1")]))]
    out = told(eng := engine(rows, Panel(known, bent)))
    assert states(out) == {
        "North": "missing", "Odd": "heard", "West": "unsure", "South": "hidden"
    }  # fmt: skip
    b = band(out)
    assert (b["due"], b["due_heard"], b["odd"]) == (1, 0, 1)
    assert [s["name"] for s in out["senders"][:2]] == ["North", "Odd"]
    eng.close()


def test_a_station_under_a_stronger_one_is_not_missing():
    known = [
        listed("Strong", 98.1e6, code="A1", dbm=70),
        listed("Same", 98.1e6, az=90, dbm=50),
        listed("Beside", 98.2e6, az=180, dbm=50),  # 100 kHz off, 20 dB weaker
        listed("Next", 98.2e6, az=270, dbm=63),  # only 7 dB weaker than the strong one
        listed("Far off", 98.5e6, az=10, dbm=50),
    ]
    rows = [(SEEN, JOB, scan("fm-stations", 98e6, [fm(98.1e6, pi="A1")]))]
    out = told(eng := engine(rows, Panel(known)))
    assert states(out) == {
        "Strong": "heard", "Same": "masked", "Beside": "masked", "Next": "missing",
        "Far off": "missing",
    }  # fmt: skip
    assert band(out)["count"]["masked"] == 2 and band(out)["due"] == 3
    eng.close()


def test_a_name_without_a_list_places_the_station_roughly_or_not_at_all():
    said = {"transmitter": "Made-up Hill", "credit": "Made-up register", "km": 40.0}
    rows = [(SEEN, JOB, scan("fm-stations", 98e6, [
        fm(98.1e6, pi="C1", name="Placed", bearing_deg=90.0, **said),
        fm(98.5e6, pi="C2", name="Country", bearing_deg=90.0, at_least=True, **said),
        fm(98.7e6, pi="C3", name="Unknown"),
    ]))]  # fmt: skip
    out = told(eng := engine(rows))
    [s] = out["senders"]
    assert (s["name"], s["site"], s["rough"]) == ("Placed", "Made-up Hill", True)
    assert s["km"] == pytest.approx(40, abs=0.05) and s["az"] == pytest.approx(90, abs=0.1)
    assert out["unplaced"] == 2 and out["credits"] == ["Made-up register"]
    # A place that is only about right gives no level to compare.
    assert "against" not in s
    eng.close()


def test_the_same_programme_code_on_another_frequency_is_another_sender():
    known = [listed("A", 98.1e6, code="A123"), listed("B", 98.5e6, az=90, code="A123")]
    rows = [(SEEN, JOB, scan("fm-stations", 98e6, [fm(98.5e6)]))]
    eng = engine(rows, Panel(known))
    assert states(told(eng)) == {"A": "missing", "B": "heard"}
    eng.close()


def test_a_scan_that_left_signals_out_is_no_look():
    rows = [(SEEN, JOB, scan("fm-stations", 98e6, [fm(98.1e6)], capped=True))]
    known = [listed("One", 98.1e6, code="A123"), listed("Two", 98.7e6)]
    eng = engine(rows, Panel(known))
    assert told(eng)["looked"] is False
    eng.close()
    rows.append((SEEN, JOB, scan("fm-stations", 105e6, [])))
    out = told(eng := engine(rows, Panel(known)))
    assert states(out) == {"One": "heard", "Two": "never"}
    eng.close()


# ---------------------------------------------------------------- repeaters


def dmr(hz, level=20.0, cc=1, kind="repeater"):
    return {"frequency_hz": hz, "level_db": level, "colour_code": cc, "type": kind}


def test_a_repeater_is_missing_only_after_an_hour_of_listening():
    known = [listed("DEMO-R1", 438.5e6, kind="dmr", dbm=None),
             listed("DEMO-R2", 438.6e6, az=90, kind="dmr", dbm=None)]  # fmt: skip
    rows = [(SEEN, JOB, scan("dmr", 438.5e6, [], seconds=3500.0))]
    out = told(eng := engine(rows, Panel(known)))
    assert set(states(out).values()) == {"few"} and band(out, "dmr")["due"] == 0
    eng.close()
    rows.append((SEEN + 9, JOB, scan("dmr", 438.5e6, [dmr(438.5012e6)], seconds=200.0)))
    out = told(eng := engine(rows, Panel(known)))
    assert states(out) == {"DEMO-R1": "heard", "DEMO-R2": "missing"}
    assert (band(out, "dmr")["due"], band(out, "dmr")["power"]) == (2, False)
    eng.close()


def test_hand_radios_and_other_colour_codes_are_not_the_repeater():
    known = [listed("DEMO-R1", 438.5e6, kind="dmr", code=3)]
    found = [dmr(438.5e6, cc=3, kind="simplex"), dmr(438.3e6, cc=5)]
    rows = [(SEEN, JOB, scan("dmr", 438.5e6, found, seconds=4000.0))]
    out = told(eng := engine(rows, Panel(known)))
    assert states(out) == {"DEMO-R1": "missing"} and out["unplaced"] == 1
    eng.close()
    # Another network on its channel: the repeater may be off, or under it.
    rows = [(SEEN, JOB, scan("dmr", 438.5e6, [dmr(438.5e6, cc=5)], seconds=4000.0))]
    out = told(eng := engine(rows, Panel(known)))
    assert states(out) == {"DEMO-R1": "unsure"} and out["unplaced"] == 1
    eng.close()


def test_nothing_from_the_networks_of_the_authorities():
    found = [{"frequency_hz": 392.5e6, "level_db": 40.0, "tetra": True, "name": "X"},
             {"frequency_hz": 430.4e6, "level_db": 30.0, "tetra": True},
             {"frequency_hz": 430.6e6, "level_db": 30.0, "tetra": False}]  # fmt: skip
    rows = [(SEEN, JOB, scan("tetra", 392e6, found[:1], seconds=9000.0)),
            (SEEN, JOB, scan("tetra", 379e6, [], seconds=9000.0)),  # it reaches over 380 MHz
            (SEEN, JOB, scan("tetra", 430.5e6, found[1:], seconds=9000.0))]  # fmt: skip
    eng = engine(rows, Panel([listed("DEMO-T1", 430.4e6, kind="tetra", dbm=None)]))
    out = told(eng)
    assert states(out) == {"DEMO-T1": "heard"} and out["unplaced"] == 0
    for table, column in (("fixed_heard", "hz"), ("fixed_looks", "low")):
        got = part(eng).rows(eng.history(), table, f"SELECT {column} FROM {table}")
        assert [hz > 400e6 for (hz,) in got] == [True]
    eng.close()


# ---------------------------------------------------------------- digipeaters, base stations


def packet(src, path=(), lat=None, info=None):
    text = info or (f"!{lat}/00700.00E#" if lat else ">on the air")
    return {"src": src, "path": list(path), "info": text, "to": "APRS"}


def test_digipeaters_stand_where_their_beacon_puts_them():
    rows = [
        (SEEN, "aprs", packet("DEMO-1", lat="4642.00N"), "direwolf"),  # 22 km north
        (SEEN + 1, "aprs", packet("DEMO-9", ["DEMO-1*", "WIDE2-1"]), "direwolf"),
        (SEEN + 2, "aprs", packet("DEMO-9", ["DEMO-1*", "WIDE2-1"]), "direwolf"),
        # Only the other one heard this one, and its beacon came the same way.
        (SEEN + 3, "aprs", packet("DEMO-9", ["DEMO-2", "DEMO-1*"]), "direwolf"),
        (SEEN + 4, "aprs", packet("DEMO-2", ["DEMO-1*"], lat="4612.00N"), "direwolf"),
        # A name is all that is known of this one.
        (SEEN + 5, "aprs", packet("DEMO-9", ["DEMO-3*"]), "direwolf"),
        # A gateway passes on what it has from the internet: nobody was heard.
        (SEEN + 6, "aprs", packet("DEMO-1", info="}DEMO-4>APRS,DEMO-5*:>x"), "direwolf"),
    ]
    out = told(eng := engine(rows))
    assert states(out) == {"DEMO-1": "heard", "DEMO-2": "missing"} and out["unplaced"] == 1
    one = next(s for s in out["senders"] if s["name"] == "DEMO-1")
    assert (one["n"], one["hz"]) == (4, 144_800_000)
    assert one["km"] == pytest.approx(22.2, abs=0.1) and "level" not in one
    b = band(out, "aprs")
    assert (b["due"], b["due_heard"], b["low_hz"]) == (2, 1, 144_800_000)
    # The DEMO-9 that talks through them is no digipeater, and stays out.
    assert len(out["senders"]) == 2
    eng.close()


def test_a_beacon_heard_before_it_repeated_anything_still_gives_the_place():
    rows = [(SEEN, "aprs", packet("DEMO-1", lat="4642.00N"), "direwolf")]
    eng = engine(rows)
    assert told(eng)["senders"] == []  # a station like any other so far
    eng.manager.message_store.add("aprs", packet("DEMO-9", ["DEMO-1*"]), SEEN + 60, "direwolf")
    assert states(told(eng)) == {"DEMO-1": "heard"}
    eng.close()


def test_a_digipeater_that_drives_about_is_no_test_signal():
    rows = [
        (SEEN, "aprs", packet("DEMO-9", ["DEMO-1*"]), "direwolf"),
        (SEEN + 1, "aprs", packet("DEMO-1", lat="4642.00N"), "direwolf"),
        (SEEN + 600, "aprs", packet("DEMO-1", lat="4650.00N"), "direwolf"),
    ]
    eng = engine(rows)
    assert told(eng)["senders"] == []
    eng.close()


def ais(mmsi, lat, repeat=0, kind=4, **more):
    return {"mmsi": mmsi, "type": kind, "lat": lat, "lon": 7.0, "repeat": repeat, **more}


def test_base_stations_of_the_coast_and_no_ships():
    rows = [
        (SEEN, "aprs", ais(2_000_001, 46.7, signalpower=-30.0), "ais-catcher"),
        (SEEN + 1, "aprs", ais(2_000_002, 46.3, repeat=1), "ais-catcher"),  # relayed
        (SEEN + 2, "aprs", ais(200_000_003, 46.6, kind=1), "ais-catcher"),
        (SEEN + 3, "aprs", ais(2_000_004, 0.0) | {"lon": 0.0}, "ais-catcher"),
    ]
    out = told(eng := engine(rows))
    assert states(out) == {"2000001": "heard", "2000002": "missing"}
    assert out["senders"][1]["level"] == -30.0 and band(out, "ais")["due_heard"] == 1
    eng.close()


# ---------------------------------------------------------------- levels and directions


def ring(levels, step=45):
    """A station every `step` degrees, and one scan that heard each at its level."""
    known = [listed(f"S{i}", 88.1e6 + 2e5 * i, az=step * i + 1, code=f"C{i}")
             for i in range(len(levels))]  # fmt: skip
    found = [fm(88.1e6 + 2e5 * i, level=v, pi=f"C{i}") for i, v in enumerate(levels)]
    return known, [(SEEN, JOB, scan("fm-stations", 92e6, found, rate=10e6))]


def test_levels_are_told_against_the_middle_of_their_band():
    known, rows = ring([40, 41, 42, 43, 20])
    out = told(eng := engine(rows, Panel(known)))
    # All arrive alike by the terrain, so the middle, 41 dB, is the usual level.
    # The noise falls a little from one end of the band to the other, some 0.1 dB.
    against = {s["name"]: s["against"] for s in out["senders"]}
    want = {"S0": -1.0, "S1": 0.0, "S2": 1.0, "S3": 2.0, "S4": -21.0}
    assert against == pytest.approx(want, abs=0.15)
    assert out["senders"][0]["name"] == "S4"  # the weakest first
    assert all(s["against"] is None for s in band(out)["sectors"])  # one each is no direction
    eng.close()


def test_the_loss_on_the_way_is_no_weakness_of_the_antenna():
    known, rows = ring([40, 40, 40, 40, 20])
    # The last one stands to the south behind a hill of 20 dB.
    out = told(eng := engine(rows, Panel(known, bent=lambda az: 20.0 if az > 170 else 0.0)))
    assert all(abs(s["against"]) <= 0.15 for s in out["senders"])
    eng.close()


def test_four_levels_say_nothing():
    known, rows = ring([40, 41, 42, 43])
    out = told(eng := engine(rows, Panel(known)))
    assert all("against" not in s for s in out["senders"]) and band(out)["levels"] == 0
    eng.close()


def test_a_weak_direction_shows_with_three_of_its_senders():
    known, rows = ring([40] * 6 + [28, 30, 32], step=10)
    for i, s in enumerate(known[6:]):  # the weak ones to the west
        s["lat"], s["lon"] = at(265 + 5 * i, 20)
    out = told(eng := engine(rows, Panel(known)))
    west = band(out)["sectors"][6]
    assert (west["az"], west["due"], west["heard"], west["levels"]) == (270, 3, 3, 3)
    assert west["against"] == pytest.approx(-10, abs=0.25)  # -12, -10 and -8 dB
    assert sum(s["due"] for s in band(out)["sectors"]) == 9
    eng.close()


# ---------------------------------------------------------------- nothing, periods, places


def test_nothing_was_looked_for_yet():
    panel = Panel([listed("One", 98.1e6)])
    out = told(eng := engine([], panel))
    assert out["looked"] is False and out["senders"] == [] and out["bands"] == []
    assert panel.count("reception-fixed") == 0  # and nothing was worked out for it
    eng.close()
    # It listened, but no list says who stands around.
    out = told(eng := engine([(SEEN, JOB, scan("fm-stations", 98e6, [fm(98.1e6)]))]))
    assert out["looked"] is True and out["senders"] == [] and out["unplaced"] == 1
    eng.close()


def test_period_setup_and_radio():
    known = [listed("One", 98.1e6, code="A123")]
    rows = [(NOW - 20 * DAY, JOB, scan("fm-stations", 98e6, [fm(98.1e6, level=30.0)])),
            (SEEN, JOB, scan("fm-stations", 98e6, [])),
            (SEEN, "job@rtl", scan("fm-stations", 98e6, [fm(98.1e6, level=50.0)], seconds=1.0))]  # fmt: skip
    eng = engine(rows, Panel(known))
    assert states(told(eng, 30)) == {"One": "heard"} and states(told(eng, 7)) == {"One": "missing"}
    # Two radios may have two antennas: the one that listened longer, or the one asked for.
    assert band(told(eng, 7))["device"] == "nesdr"
    out = told(eng, 7, device="rtl")
    assert out["senders"][0]["level"] == 50.0 and band(out)["device"] == "rtl"
    assert told(eng, 7, device="none")["looked"] is False
    eng.clock = lambda: NOW + 100
    first = eng.history().setups()[0]["id"]
    eng.new_setup("on the mast")
    eng.clock = lambda: NOW + 9000
    scans = scan("fm-stations", 98e6, [])
    eng.manager.message_store.add(JOB, scans, NOW + 5000)
    assert states(told(eng)) == {"One": "missing"}
    assert states(told(eng, setup=first)) == {"One": "heard"}
    eng.close()


def test_the_lists_are_asked_again_only_when_something_changed():
    panel = Panel([listed("One", 98.1e6)])
    eng = engine([(SEEN, JOB, scan("fm-stations", 98e6, []))], panel)
    told(eng)
    told(eng, 7)
    assert panel.count("reception-fixed") == 1
    [asked] = [a for a in panel.calls if a[0] == "reception-fixed"]
    assert asked[asked.index("--folder") + 1] == "default"
    eng.close()


def test_old_days_become_weeks_and_the_sums_stay(monkeypatch):
    rows = [(NOW - (200 + i) * DAY, JOB, scan("fm-stations", 98e6, [fm(98.1e6, level=30.0 + i)]))
            for i in range(20)]  # fmt: skip
    eng = engine(rows, Panel([listed("One", 98.1e6, code="A123")]))
    p, hist = part(eng), eng.history()

    def count():
        return p.rows(hist, "fixed_heard", "SELECT count(*) FROM fixed_heard")[0][0]

    for _ in range(2):
        out = told(eng, 365)
        assert count() == 2  # two blocks of four weeks, and doing it again changes nothing
        assert out["senders"][0]["n"] == 20 and out["senders"][0]["ts"] == NOW - 200 * DAY
        assert out["senders"][0]["level"] == pytest.approx(39.5)  # the mean of 30 to 49
        assert band(out)["looks"] == 20 and band(out)["seconds"] == 60
        hist.save(lambda db: p.compact(db, int(NOW // DAY)))
    monkeypatch.setattr(reachfixed, "MAX_ROWS", 1)
    hist.save(lambda db: p.compact(db, int(NOW // DAY)))
    assert count() == 1
    eng.close()


def test_a_long_list_is_cut_and_says_so(monkeypatch):
    monkeypatch.setattr(reachfixed, "MAX_SHOWN", 5)
    known = [listed(f"S{i}", 97.1e6 + 1e5 * i, az=17 * i) for i in range(12)]
    out = told(eng := engine([(SEEN, JOB, scan("fm-stations", 98e6, []))], Panel(known)))
    assert len(out["senders"]) == 5 and out["more"] == 7 and band(out)["known"] == 12
    eng.close()


def test_damaged_rows_do_no_harm():
    eng = engine(panel=Panel())
    eng.catch_up(HOME)
    p = part(eng)
    lost = [
        {"event": "invent", "name": "fm-stations", "result": {"stations": "x"}},
        {"event": "invent", "name": "fm-stations", "result": {"stations": [1, {}, {"pi": "A"}]}},
        {"event": "invent", "name": "dmr", "result": {"channels": None}, "freq": "x"},
        {"event": "invent", "name": "other", "result": {"stations": [fm(98e6)]}},
        {"event": "invent", "name": "fm-stations", "result": []},
        {"event": "job"},
    ]
    p.read([Decode(SEEN, JOB, "nesdr", "other", "", d) for d in lost], lambda ts: 1)
    p.read([Decode(SEEN, JOB, "nesdr", "aprs", "", {"path": "x"}),
            Decode(SEEN, JOB, "nesdr", "ais", "1", {"type": 4, "lat": "x"})], lambda ts: 1)  # fmt: skip
    p.read([Decode(SEEN, JOB, "nesdr", "other", "",
                   scan("fm-stations", 98e6, [fm(98e6)]))], lambda ts: None)  # fmt: skip
    assert p._heard == {} and {k[3] for k in p._looks} == {"aprs", "ais"}
    p.reset()
    assert p._looks == {}
    eng.close()


# ---------------------------------------------------------------- the demo


def test_the_demo_shows_a_weak_side_and_a_weak_band():
    # Its own loss for each direction; the made-up land of the demo is sdrdsp's.
    panel = Panel(bent=lambda az: 12.0)
    eng = reception.Reception(box(demo=True), panel=panel, clock=lambda: NOW)
    eng.catch_up(HOME)
    app = FastAPI()

    async def ask(work, *args):
        return work(*args)

    part(eng).routes(app, ask)
    c = TestClient(app)
    r = c.get("/api/reception/fixed?days=30")
    out = r.json()
    assert r.status_code == 200 and len(r.content) < 40_000 and out["demo"] and out["looked"]
    assert {b["kind"] for b in out["bands"]} == {"fm", "dmr", "aprs"}
    assert band(out)["count"]["never"] == 4 and band(out, "dmr")["count"]["never"] == 2
    against = {s["az"]: s["against"] for s in band(out)["sectors"]}
    assert against[225] < -5 < against[45]  # the metal roof to the south west
    assert all(s["name"].upper().startswith("DEMO") for s in out["senders"])
    assert json.dumps(out) == json.dumps(c.get("/api/reception/fixed?days=30").json())
    assert c.get("/api/reception/fixed?days=-1").status_code == 422
    eng.close()


# ---------------------------------------------------------------- senders that are always on


def look(kind, freq, found, rate=2.4e6, seconds=10.0, **more):
    """One block of the experiment known-senders."""
    return {"event": "invent", "name": "known-senders", "freq": freq, "rate": rate,
            "seconds": seconds, "result": {"kind": kind, "senders": found, **more}}  # fmt: skip


def test_vor_and_dab_transmitters_are_told_by_their_own_code():
    known = [
        listed("FRI Fribourg", 110.85e6, 200, 30, "nav", None, "FRI"),
        listed("WIL Willisau", 110.25e6, 90, 40, "nav", None, "WIL"),
        listed("GVA Geneva", 115.75e6, 230, 120, "nav", None, "GVA"),  # outside of the look
        listed("Hill", 227.36e6, 0, 20, "dab", 60.0, "12-3"),
        listed("Tower", 227.36e6, 90, 60, "dab", 60.0, "45-17"),
        listed("Town", 223.936e6, 90, 10, "dab", 60.0),  # its code is on no list
    ]
    rows = [
        (SEEN, JOB, look("nav", 110.5e6, [
            {"system": "VOR", "name": None, "frequency_hz": 110_850_000, "level_db": 30.0},
            {"system": "ILS", "name": "IBE", "frequency_hz": 110_100_000, "level_db": 20.0}])),
        (SEEN + 1, JOB, look("dab", 227.36e6, [
            {"main": 12, "sub": 3, "frequency_hz": 227_360_000, "level_db": -4.0},
            {"main": 7, "sub": 7, "frequency_hz": 227_360_000, "level_db": -9.0}], 2.048e6)),
        (SEEN + 2, JOB, look("dab", 223.936e6, [
            {"main": 1, "sub": 1, "frequency_hz": 223_936_000, "level_db": -4.0}], 2.048e6)),
    ]  # fmt: skip
    eng = engine(rows, Panel(known))
    out = told(eng)
    assert states(out) == {
        "FRI Fribourg": "heard", "WIL Willisau": "missing", "GVA Geneva": "never", "Hill": "heard",
        # Another one was heard on its block: perhaps it is under that one.
        "Tower": "unsure", "Town": "heard",
    }  # fmt: skip
    assert out["unplaced"] == 1  # 7-7, and not the ILS
    assert band(out, "nav")["due"] == 2 and band(out, "nav")["looks"] == 1
    eng.close()


def test_two_transmitters_without_a_code_cannot_be_told_apart():
    known = [listed(n, 223.936e6, az, 20, "dab") for n, az in (("Town", 90), ("Hill", 0))]
    eng = engine([(SEEN, JOB, look("dab", 223.936e6, [
        {"main": 1, "sub": 1, "frequency_hz": 223_936_000, "level_db": -4.0}], 2.048e6))],
        Panel(known))  # fmt: skip
    out = told(eng)
    assert states(out) == {"Town": "unsure", "Hill": "unsure"} and out["unplaced"] == 1
    eng.close()


def test_the_vor_are_told_only_after_somebody_looked_for_them():
    known = [listed("FRI Fribourg", 110.85e6, kind="nav", dbm=None, code="FRI"),
             listed("One", 98.1e6, code="A123")]  # fmt: skip
    eng = engine([(SEEN, JOB, scan("fm-stations", 98e6, [fm(98.1e6)]))], Panel(known))
    assert states(told(eng)) == {"One": "heard"}
    eng.close()


def test_beacons_by_their_call_and_bands_for_themselves():
    known = [
        listed("HB9F/B", 144.448e6, 10, 60, "beacon", None),
        listed("DB0XY", 432.44e6, 40, 70, "beacon", None),
        listed("F5ZZ/B", 144.41e6, 250, 90, "beacon", None),
    ]
    lat, lon = at(120, 80)
    heard = [
        {"call": "HB9F", "locator": None, "frequency_hz": 144_451_000, "level_db": 18.0},
        {"call": "I1ABC", "locator": "JN45AA", "lat": lat, "lon": lon,
         "frequency_hz": 144_440_300, "level_db": 9.0},
        {"call": "OK0XX", "locator": "JN79", "lat": 49.5, "lon": 15.0,
         "frequency_hz": 144_460_000, "level_db": 6.0},
    ]  # fmt: skip
    rows = [(SEEN, JOB, look("beacon", 144.45e6, heard, 250e3, 60.0)),
            (SEEN + 1, JOB, look("beacon", 432.45e6, [], 250e3, 60.0))]  # fmt: skip
    eng = engine(rows, Panel(known))
    out = told(eng)
    assert states(out) == {
        "HB9F/B": "heard", "DB0XY": "missing", "F5ZZ/B": "missing", "I1ABC": "heard",
    }  # fmt: skip
    assert out["unplaced"] == 1  # four characters of a locator are no place
    high = [(b["part"], b["known"], b["due_heard"]) for b in out["bands"] if b["kind"] == "beacon"]
    assert high == [(2, 3, 2), (3, 1, 0)]  # 2 m and 70 cm are two bands
    eng.close()


def test_an_fm_repeater_by_its_tone_and_nobody_else():
    known = [listed("R1", 145.7e6, 10, 20, "repeater", None, "88.5"),
             listed("R2", 145.6e6, 90, 20, "repeater", None),
             listed("R3", 145.65e6, 90, 20, "repeater", None)]  # fmt: skip
    heard = [{"frequency_hz": 145_700_000, "tone": 88.5, "level_db": 20.0},
             {"frequency_hz": 145_600_000, "tone": None, "level_db": 20.0},
             {"frequency_hz": 145_500_000, "tone": None, "level_db": 20.0}]  # fmt: skip
    eng = engine([(SEEN, JOB, look("repeater", 145.7e6, heard, seconds=2.5))], Panel(known))
    out = told(eng)
    # Somebody talks on 145.5 MHz: nothing about that is kept.
    assert states(out) == {"R1": "heard", "R2": "heard", "R3": "few"} and out["unplaced"] == 0
    eng.close()
    # Without its tone it is not the repeater.
    heard = [{"frequency_hz": 145_700_000, "tone": None, "level_db": 20.0}]
    eng = engine([(SEEN, JOB, look("repeater", 145.7e6, heard, seconds=2.5))], Panel(known))
    assert not any(s["n"] for s in told(eng)["senders"])
    eng.close()
