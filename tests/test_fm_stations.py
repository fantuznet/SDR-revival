"""The FM station finder: every station in a band slice, by name, and how far away it is."""

import json

import numpy as np
import pytest

from sdrdsp import fmscan, rds, sigmf_io
from sdrdsp.inventions import fm_stations

HOME = (46.5, 7.0)
RATE, CENTRE = 1_024_000, 98_000_000


def _groups(pi: int, name: str, ecc: int | None = None, kind: int = 10) -> list:
    text = name.ljust(8)
    out = [
        [pi, kind << 5 | i, 0xE0E0, ord(text[2 * i]) << 8 | ord(text[2 * i + 1])] for i in range(4)
    ]
    if ecc:
        out += [[pi, 1 << 12 | kind << 5, ecc, 0]]
    return out


def _station(pi, name, ecc=None, seconds=3.0):
    groups = _groups(pi, name, ecc)
    need = int(seconds * rds.BIT_RATE / 104) + 1
    return rds.encode((groups * (need // len(groups) + 1))[:need])


@pytest.fixture(scope="module")
def band(tmp_path_factory):
    sent = [
        fmscan.Sent(97_700_000, _station(0x4001, "SWISS A", 0xE1), 0.0),
        fmscan.Sent(97_900_000, None, -12.0),  # a station without RDS beside it
        fmscan.Sent(98_250_000, _station(0xE201, "RNE 1", 0xE2), -20.0),
    ]
    x = fmscan.scene(sent, CENTRE, RATE, 3.0, snr_db=45, seed=1)
    path = tmp_path_factory.mktemp("fm") / "band"
    return sigmf_io.write_samples(path, x, RATE, CENTRE)


def test_every_station_with_its_name(band):
    res = fmscan.survey(band)
    assert [(s["frequency_hz"], s["name"], s["pi"]) for s in res["stations"]] == [
        (97_700_000, "SWISS A", "4001"),
        (97_900_000, None, None),
        (98_250_000, "RNE 1", "E201"),
    ]
    a, b, c = res["stations"]
    assert a["countries"] == ["CH"] and c["countries"] == ["ES"]
    assert a["type"] == "Pop music" and a["stereo"] and b["stereo"]
    assert a["level_db"] > b["level_db"] > c["level_db"]
    assert all(s["km"] is None and s["distant"] is None for s in res["stations"])  # no position set
    json.dumps(res, allow_nan=False)


def test_a_station_from_far_away_is_pointed_out(band):
    res = fmscan.survey(band, home=HOME)
    near, _, far = res["stations"]
    assert near["distant"] is False
    assert far["distant"] is True and far["at_least"] is True
    assert 300 < far["km"] < 900  # Spain is at least that far from the made-up position
    assert res["distant"] == [
        {"name": "RNE 1", "frequency_hz": 98_250_000, "countries": ["ES"], "km": far["km"]}
    ]


TOWER = {"kind": "fm", "lat": 46.55, "lon": 7.9, "name": "Tower A", "eirp_dbm": 70.0, "source": "ch-broadcast"}  # fmt: skip


def test_the_register_names_the_transmitter(band):
    towers = [
        {**TOWER, "stations": [[97_700_000, "Swiss A", None], [103_000_000, "Swiss B", None]]},
        # The same programme on the same channel, further away and stronger.
        {**TOWER, "lat": 47.4, "lon": 9.4, "name": "Tower B", "eirp_dbm": 72.0,
         "stations": [[97_700_000, "Swiss A", None]]},
        {**TOWER, "name": "Other", "stations": [[97_700_000, "Something else", "4999"]]},
    ]  # fmt: skip
    a = fmscan.survey(band, home=HOME, emitters=towers)["stations"][0]
    assert a["transmitter"] == "Tower A"
    assert a["km"] == pytest.approx(69, abs=2) and a["bearing_deg"] == pytest.approx(85, abs=3)
    assert a["at_least"] is False and a["distant"] is False


def test_a_register_code_decides_over_the_name():
    towers = [
        {**TOWER, "name": "By name", "stations": [[97_700_000, "Swiss A", "4002"]]},
        {**TOWER, "name": "By code", "stations": [[97_700_000, "Renamed since", "4001"]]},
    ]
    heard = {"frequency_hz": 97_700_000, "pi": "4001", "name": "SWISS A", "countries": ["CH"]}
    assert fmscan.origin(heard, HOME, towers)["transmitter"] == "By code"
    # Neither code nor name, but the only transmitter of that country on the channel.
    heard |= {"pi": "4003", "name": "OTHER"}
    only = [{**TOWER, "stations": [[97_700_000, "La Premiere", None]]}]
    assert fmscan.origin(heard, HOME, only)["transmitter"] == "Tower A"
    assert fmscan.origin({**heard, "countries": ["FR"]}, HOME, only)["transmitter"] is None


def test_codes_have_american_meanings_in_america(tmp_path):
    code = rds.call_code("KTST")
    sent = [
        fmscan.Sent(97_700_000, _station(int(code, 16), "THE WAVE")),
        fmscan.Sent(98_300_000, _station(0xC123, "CANADA A"), -6.0),
    ]
    x = fmscan.scene(sent, CENTRE, RATE, 3.0, snr_db=45, seed=2)
    path = sigmf_io.write_samples(tmp_path / "band", x, RATE, CENTRE)
    tower = TOWER | {"lat": 47.7, "lon": -122.3, "source": "us-broadcast"}
    tower["stations"] = [[97_700_000, "KTST-FM", code]]
    near, north = fmscan.survey(path, home=(47.6, -122.3), emitters=[tower])["stations"]
    assert near["countries"] == ["US"] and north["countries"] == ["CA"]
    assert near["type"] == "Country"  # the number that says pop music in Europe
    assert near["transmitter"] == "Tower A" and near["km"] == 11 and not near["distant"]
    # Such large countries have no "at least so far": nothing is claimed.
    assert north["km"] is None and north["distant"] is None
    # The same recording heard in Europe.
    assert "US" not in fmscan.survey(path, home=HOME)["stations"][0]["countries"]


def test_countries_without_an_extended_code_take_the_nearest():
    # First digit E without more: Romania, Spain, Sweden. All far from the Alps.
    far = fmscan.origin(
        {"frequency_hz": 98e6, "pi": "E123", "name": "X", "countries": ["RO", "ES", "SE"]}, HOME, []
    )
    assert far["distant"] is True and far["at_least"] is True
    # D is Germany or Serbia: Germany can be near.
    near = fmscan.origin(
        {"frequency_hz": 98e6, "pi": "D123", "name": "X", "countries": ["DE", "RS"]}, HOME, []
    )
    assert near["distant"] is False


def test_no_distance_is_better_than_at_least_0_km():
    said = {"frequency_hz": 98e6, "pi": "F123", "name": "X", "countries": ["FR"]}
    near = fmscan.origin(said, HOME, [])
    assert (near["km"], near["at_least"], near["distant"]) == (None, False, False)


def test_countries_reach_at_least_to_their_capitals():
    """The circle of every country holds a few of its far corners."""
    corners = {
        "CH": [(46.0, 8.95), (46.2, 6.1), (47.7, 8.6)], "FR": [(42.0, 9.0), (48.4, -4.8), (51.0, 2.4)],
        "IT": [(35.5, 12.6), (45.7, 7.0), (40.1, 18.5)], "DE": [(54.9, 8.4), (47.5, 10.3), (51.2, 15.0)],
        "ES": [(39.9, 4.2), (43.4, -8.4), (36.0, -5.6)], "GB": [(60.4, -1.2), (50.1, -5.5), (52.5, 1.7)],
        "AT": [(47.4, 9.7), (48.2, 16.4)], "HR": [(42.6, 18.2), (45.5, 13.6)], "SE": [(67.9, 20.2), (55.6, 13.0)],
        "NO": [(70.7, 23.7), (58.1, 8.0)], "GR": [(35.2, 26.1), (39.6, 19.9)], "UA": [(48.6, 22.3), (48.5, 39.3)],
        "PL": [(54.4, 18.6), (49.5, 22.2)], "RO": [(44.2, 28.6), (47.7, 22.5)], "TR": [(41.0, 29.0), (37.6, 43.7)],
    }  # fmt: skip
    for code, places in corners.items():
        assert all(fmscan.at_least_km(place, code) == 0 for place in places), code


def test_a_station_on_the_edge_of_the_slice_is_left_to_the_next(tmp_path):
    """Its strongest part inside the slice is not its frequency."""
    sent = [fmscan.Sent(CENTRE - RATE / 2 + 88_000, _station(0x4001, "EDGE", seconds=1.5))]
    x = fmscan.scene(sent, CENTRE, RATE, 1.5, snr_db=45, seed=5)
    res = fmscan.survey(sigmf_io.write_samples(tmp_path / "x", x, RATE, CENTRE))
    assert res["stations"] == []


def test_no_station_in_an_empty_band(tmp_path):
    x = fmscan.scene([], CENTRE, RATE, 1.0, snr_db=30, seed=2)
    res = fmscan.survey(sigmf_io.write_samples(tmp_path / "x", x, RATE, CENTRE))
    assert res["stations"] == [] and "87.5" in res["note"]


@pytest.mark.parametrize(
    "rate, freq, message", [(48_000, 98e6, "240 kS/s"), (256_000, 145e6, "87.5")]
)
def test_input_that_cannot_work(tmp_path, rate, freq, message):
    meta = sigmf_io.write_samples(tmp_path / "x", np.zeros(rate, np.complex64), rate, freq)
    with pytest.raises(ValueError, match=message):
        fmscan.survey(meta)


def test_the_experiment(band, tmp_path):
    folder = tmp_path / "rfmap"
    folder.mkdir()
    emitters = [
        {**TOWER, "bands": [[97.55e6, 97.85e6]], "stations": [[97_700_000, "Swiss A", None]]}
    ]
    (folder / "register_ch-broadcast.json").write_text(
        json.dumps({"id": "ch-broadcast", "time": 1, "sites": 1, "emitters": emitters})
    )
    res = fm_stations.run(str(band), {"home": "46.5:7.0", "registers": str(folder)})
    assert res["count"] == 3
    assert res["stations"][0]["transmitter"] == "Tower A"
    assert len(res["distant"]) == 1
    # A nearer limit makes more stations distant.
    res = fm_stations.run(str(band), {"home": "46.5:7.0", "registers": str(folder), "far": "50"})
    assert len(res["distant"]) == 2
    for opts in ({"home": "nowhere"}, {"far": "x"}, {"max": "0"}):
        with pytest.raises(ValueError):
            fm_stations.run(str(band), opts)


def test_the_self_test():
    res = fm_stations.demo()
    assert res["ok"], res["checks"]
