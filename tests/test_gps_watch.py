"""GPS interference watch: what the accuracy that aircraft report says about an area."""

import json

import pytest

from sdrdsp.inventions import gps_watch

HOME = (46.5, 7.0)
T0 = 1_766_620_800  # a full hour


def plane(n, lat=46.6, lon=7.1, **fields):
    return {
        "hex": f"4b{n:04x}", "type": "adsb_icao", "version": 2, "nac_p": 9, "nic": 8,
        "alt_baro": 30000, "gs": 420, "seen_pos": 1.0, "lat": lat, "lon": lon, **fields,
    }  # fmt: skip


def snap(*aircraft, at=0):
    return {"now": T0 + at, "aircraft": list(aircraft)}


POOR = {"nac_p": 0, "nic": 0}


def test_a_quiet_sky_is_fine():
    res = gps_watch.survey([snap(*(plane(n) for n in range(12)))], HOME)
    assert (res["state"], res["aircraft"], res["low"], res["percent"]) == ("fine", 12, 0, 0.0)
    (area,) = res["areas"]
    assert (area["aircraft"], area["level"]) == (12, "none")


def test_aircraft_that_lose_accuracy_in_one_area_mean_interference():
    """All fly well in the west and lose GPS in the east."""
    west = [plane(n, lon=6.0) for n in range(8)]
    east = [plane(n, lon=8.5, alt_baro=20000 + 1000 * n, **POOR) for n in range(8)]
    res = gps_watch.survey([snap(*west), snap(*east, at=900)], HOME)
    assert res["state"] == "interference" and res["changed"] == 8
    worst = res["areas"][0]
    assert (worst["low"], worst["changed"], worst["level"]) == (8, 8, "high")
    assert worst["percent"] == pytest.approx(87.5)  # 100 * (8 - 1) / 8, as gpsjam.org counts
    assert worst["lowest_ft"] == 20000
    assert worst["km"] == pytest.approx(115, abs=30) and worst["direction"] in ("E", "NE", "SE")
    assert res["areas"][1]["level"] == "none"


def test_old_equipment_is_not_interference():
    """Aircraft that never report better are counted, but do not raise the alarm."""
    good = [plane(n) for n in range(20)]
    old = [plane(100 + n, nac_p=6, nic=6) for n in range(4)]
    res = gps_watch.survey([snap(*good, *old), snap(*good, *old, at=600)], HOME)
    assert (res["low"], res["changed"]) == (4, 0)
    assert res["areas"][0]["level"] == "high" and res["state"] == "watch"
    assert "equipment" in res["verdict"]


def test_one_aircraft_with_a_fault_is_not_an_area():
    good = [plane(n) for n in range(9)]
    res = gps_watch.survey([snap(*good, plane(50)), snap(*good, plane(50, **POOR), at=60)], HOME)
    assert res["changed"] == 1
    assert res["areas"][0]["level"] == "none" and res["state"] == "fine"


def test_when_nobody_hears_gps_no_aircraft_has_to_change():
    res = gps_watch.survey([snap(*(plane(n, **POOR) for n in range(6)))], HOME)
    assert res["changed"] == 0 and res["state"] == "interference"


@pytest.mark.parametrize(
    "fields",
    [
        {"version": 0},  # accuracy is a guess of the decoder
        {"version": None},
        {"alt_baro": "ground"},
        {"mlat": ["lat", "lon"]},  # position from the ground stations' clocks
        {"tisb": ["lat", "lon"]},
        {"type": "tisb_icao"},
        {"nac_p": None},
        {"seen_pos": 300},
        {"lat": None},
        {"lat": 95.0},
        {"hex": None},
    ],
)
def test_reports_that_say_nothing_about_gps_are_left_out(fields):
    res = gps_watch.survey([snap(plane(1, **{**POOR, **fields}))], HOME)
    assert (res["aircraft"], res["low"], res["areas"]) == (0, 0, [])
    assert res["state"] == "unknown"


def test_lost_gps_is_placed_where_it_was_last_good():
    """The ADS-B decoder marks an aircraft whose position stopped or lost all accuracy."""
    gone = {"nac_p": None, "nic": None, "lat": None, "lon": None}
    lost = [plane(n, **gone, gpsOkBefore=T0 + 30.0, gpsOkLat=47.4, gpsOkLon=7.1) for n in range(3)]
    before = [plane(n, lat=46.6) for n in range(3)]
    res = gps_watch.survey([snap(*before), snap(*lost, at=200)], HOME)
    assert (res["lost"], res["changed"]) == (3, 3)
    assert res["areas"][0]["lat"] == pytest.approx(47.4, abs=0.4)
    assert res["areas"][0]["lost"] == 3 and res["state"] == "interference"


def test_few_aircraft_are_no_statistic():
    res = gps_watch.survey([snap(plane(1), plane(2, **POOR))], HOME)
    assert res["areas"][0]["level"] == "too few aircraft"
    assert res["state"] == "unknown"


def test_hour_by_hour():
    good = [plane(n) for n in range(10)]
    poor = [plane(n, **POOR) for n in range(5)] + good[5:]
    res = gps_watch.survey([snap(*good), snap(*poor, at=3700), snap(*good, at=7300)], HOME)
    assert [(h["aircraft"], h["low"]) for h in res["hours"]] == [(10, 0), (10, 5), (10, 0)]
    assert res["hours"][1]["percent"] == pytest.approx(40.0)
    assert res["hours"][0]["from"] == T0 and res["from"] == T0 and res["to"] == T0 + 7300


def test_positions_that_jump_are_counted():
    """A false GPS signal moves aircraft faster than they can fly."""
    a = [plane(n, lat=46.6) for n in range(3)]
    b = [plane(n, lat=46.6 + 0.1) for n in range(2)] + [plane(2, lat=49.0)]
    res = gps_watch.survey([snap(*a), snap(*b, at=60)], HOME)
    assert res["jumped"] == 1


def test_without_a_home_there_are_no_distances():
    res = gps_watch.survey([snap(*(plane(n) for n in range(6)))])
    assert "km" not in res["areas"][0] and "direction" not in res["areas"][0]


def test_no_aircraft_is_named():
    res = gps_watch.survey([snap(*(plane(n, flight="TST123", **POOR) for n in range(6)))], HOME)
    text = json.dumps(res)
    assert "TST123" not in text and "4b0001" not in text


def test_what_is_kept_has_a_limit(monkeypatch):
    monkeypatch.setattr(gps_watch, "MAX_AIRCRAFT", 5)
    monkeypatch.setattr(gps_watch, "MAX_AREAS", 2)
    aircraft = [plane(n, lat=40 + n) for n in range(9)]
    res = gps_watch.survey([snap(*aircraft)], HOME)
    assert res["aircraft"] == 5 and len(res["areas"]) == 2 and res["capped"]


def test_run_reads_what_the_decoder_writes(tmp_path):
    snaps = [snap(*(plane(n) for n in range(7)), at=t) for t in (0, 5)]
    (tmp_path / "aircraft.json").write_text(json.dumps(snaps[0]))
    log = tmp_path / "log.jsonl"
    log.write_text("\n".join(json.dumps(s) for s in snaps) + "\n{broken")
    one = gps_watch.run(str(tmp_path / "aircraft.json"), {"home": "46.5:7.0"})
    many = gps_watch.run(str(log), {})
    assert one["aircraft"] == many["aircraft"] == 7
    assert "km" in one["areas"][0]
    (tmp_path / "x.json").write_text("{}")
    with pytest.raises(ValueError, match="no aircraft snapshots"):
        gps_watch.run(str(tmp_path / "x.json"), {})
    with pytest.raises(ValueError, match="cell"):
        gps_watch.run(str(log), {"cell": "0"})


def test_demo_checks_itself():
    res = gps_watch.demo(3)
    assert res["ok"] and res["state"] == "interference"
