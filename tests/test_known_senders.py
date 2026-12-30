"""Senders whose place is known, told by what they send (sdrdsp/known). All made up."""

import numpy as np
import pytest

from sdrdsp import beacons as ncdxf_list
from sdrdsp import dabcal, known, morse, sigmf_io
from sdrdsp.inventions import live
from sdrdsp.inventions._common import fft_filter
from sdrdsp.known import _tools, fmrepeaters, longwave, navaids, ncdxf, sky, tii
from sdrdsp.known import beacons as cw_beacons

T0 = 1_800_000_000.0  # the start of a round of the short-wave beacons


@pytest.fixture
def look(tmp_path):
    def ask(x, rate, hz, t0=T0, memory=None):
        meta = sigmf_io.write_samples(tmp_path / "look", np.asarray(x, np.complex64), rate, hz)
        return known.survey(str(meta), t0, memory)

    return ask


def noise(n, seed=1):
    r = np.random.default_rng(seed)
    return (r.normal(size=n) + 1j * r.normal(size=n)).astype(np.complex64)


def strong(snr_db, wide, rate):
    return 10 ** (snr_db / 20) * np.sqrt(2 * wide / rate)


# -- which kind stands where -------------------------------------------------


@pytest.mark.parametrize(
    "mhz, kind",
    [
        (0.0775, "time"), (0.06, "time"), (0.162, "time"), (14.1, "ncdxf"), (28.2, "ncdxf"),
        (28.25, "beacon"), (50.45, "beacon"), (113, "nav"), (137.5, "orbcomm"),
        (144.45, "beacon"), (145.7, "repeater"), (227.36, "dab"), (432.45, "beacon"),
        (439, "repeater"), (1296.9, "beacon"), (1537.1, "inmarsat"), (1626.27, "iridium"),
    ],
)  # fmt: skip
def test_the_frequency_says_what_to_look_for(mhz, kind):
    look = known.look_at(mhz * 1e6)
    assert look.kind == kind
    now = live.at(live.LIVE["known-senders"], mhz * 1e6)
    assert (now.rate, now.seconds, now.align) == (look.rate, look.seconds, look.align)


def test_a_frequency_without_known_senders_is_refused():
    with pytest.raises(ValueError, match="There are: DCF77"):
        known.look_at(100e6)
    assert live.at(live.LIVE["fm-stations"], 90e6) is live.LIVE["fm-stations"]


def test_places_of_locators():
    assert _tools.place_of("JN47PM") == pytest.approx((47.5208, 9.2917), abs=1e-3)
    assert _tools.place_of("JN47") == (47.5, 9.0)


# -- DAB+ --------------------------------------------------------------------


def test_the_codes_are_those_of_the_standard():
    # ETSI EN 300 401 table 40, as in ODR-DabMod's TII.cpp.
    assert len(tii.PATTERNS) == 70
    assert tii.PATTERNS[0] == (0, 0, 0, 0, 1, 1, 1, 1)
    assert tii.PATTERNS[35] == (1, 0, 0, 0, 0, 1, 1, 1)
    assert tii.PATTERNS[69] == (1, 1, 1, 1, 0, 0, 0, 0)
    assert tii._carriers(5)[:, 2].tolist() == [-768 + 10 + 96, -384 + 10 + 96, 1 + 106, 385 + 106]


@pytest.mark.parametrize("ppm, snr", [(0, 20), (3.3, 10), (-20, 6)])
def test_dab_transmitters_have_a_code_each(look, ppm, snr):
    hz = 227.36e6
    x = dabcal.synthesize(1.6, hz, ppm, snr)
    x = tii.add(x, [(12, 3, 0, 0), (45, 17, -1, 60)], -hz * ppm * 1e-6)
    got = look(x, dabcal.RATE, hz)
    assert got["block"] == "12C" and got["ensemble"]
    assert {(s["main"], s["sub"]) for s in got["senders"]} == {(12, 3), (45, 17)}
    first, second = sorted(got["senders"], key=lambda s: s["delay_us"])
    assert first["main"] == 12 and second["delay_us"] == pytest.approx(60, abs=25)
    assert first["level_db"] == pytest.approx(snr, abs=2.5)


def test_an_ensemble_without_codes_names_nobody(look):
    got = look(dabcal.synthesize(1.2, 227.36e6, 1.0, 15), dabcal.RATE, 227.36e6)
    assert got["ensemble"] and got["senders"] == []
    got = look(noise(int(1.2 * dabcal.RATE)), dabcal.RATE, 227.36e6)
    assert not got["ensemble"] and got["senders"] == []


def test_two_transmitters_with_one_comb_stay_unnamed():
    x = tii.add(dabcal.synthesize(1.6, 227.36e6, 0, 20), [(12, 3, 0, 0), (45, 3, 0, 0)])
    assert tii.codes(x, 0.0) == []


def test_a_radio_that_does_not_do_2048(look):
    x = tii.add(dabcal.synthesize(1.6, 227.36e6, 0, 20), [(12, 3, 0, 0)])
    x = x[: 409600 * 7]
    got = look(_tools.bring_to(x, dabcal.RATE, 2.5e6), 2.5e6, 227.36e6)
    assert [(s["main"], s["sub"]) for s in got["senders"]] == [(12, 3)]


def test_beside_a_block(look):
    with pytest.raises(ValueError, match="middle of a DAB"):
        look(noise(1000), dabcal.RATE, 226.5e6)


# -- VOR and ILS -------------------------------------------------------------


def air(sent, rate=1.2e6, centre=113.3e6, seconds=10, extra=0.0):
    n = int(rate * seconds)
    x = noise(n)
    t = np.arange(n) / rate
    for mhz, system, name, snr, start in sent:
        m = np.repeat(
            navaids.simulate(system, name, 48e3, seconds, start=start), round(rate / 48e3)
        )
        x += (strong(snr, 25e3, rate) * m * np.exp(2j * np.pi * (mhz * 1e6 - centre + 800) * t))\
            .astype(np.complex64)  # fmt: skip
    return x + extra * np.exp(2j * np.pi * 250e3 * t), rate, centre


def test_vor_and_ils_with_their_names(look):
    memory = {}
    got = look(*air([(113.5, "VOR", "ZUE", 20, 1.5), (112.9, "VOR", "FRI", 10, 2),
                     (113.75, "ILS", "IZH", 12, 1.5), (113.1, "VOR", "ABC", 8, 7)], extra=0.5),
               memory=memory)  # fmt: skip
    said = {s["frequency_hz"]: (s["system"], s["name"]) for s in got["senders"]}
    assert said == {
        113_500_000: ("VOR", "ZUE"),
        112_900_000: ("VOR", "FRI"),
        113_750_000: ("ILS", "IZH"),
        113_100_000: ("VOR", None),  # the look has cut its name in two
    }  # and the plain carrier on 113.55 is nobody
    levels = {s["frequency_hz"]: s["level_db"] for s in got["senders"]}
    assert levels[113_500_000] == pytest.approx(20, abs=1.5)
    assert all(abs(s["error_hz"] - 800) < 5 for s in got["senders"])
    later = look(*air([(113.5, "VOR", "ZUE", 20, 7)]), memory=memory)
    assert later["senders"][0]["name"] == "ZUE"  # as an earlier look has read


def test_the_list_of_vors():
    some = navaids.places()
    assert len(some) > 3000
    zue = [p for p in some if p[0] == "ZUE" and 47 < p[3] < 48]
    assert [p[2] for p in zue] == [110_050_000]
    assert all(108e6 <= p[2] < 118e6 and -90 <= p[3] <= 90 and -180 <= p[4] <= 180 for p in some)


# -- amateur beacons ---------------------------------------------------------


def beacon(x, rate, text, off, snr, shift=0.0, carrier_s=8, wpm=14):
    env = morse.envelope(text, wpm, rate)
    key = np.concatenate([env, np.zeros(int(rate)), np.ones(int(carrier_s * rate)),
                          np.zeros(int(rate))])  # fmt: skip
    key = np.resize(key, x.size)
    if shift:  # the frequency jumps, and the sender stays on
        turn, amp = np.cumsum(off + shift * key) / rate, 1.0
    else:
        turn, amp = off * np.arange(x.size) / rate, key
    x += (strong(snr, 500, rate) * amp * np.exp(2j * np.pi * turn)).astype(np.complex64)


def test_beacons_by_their_call(look):
    rate = 64e3
    x = noise(int(45 * rate))
    beacon(x, rate, "HB9HB/B JN37OE", -20e3, 8)
    beacon(x, rate, "DB0JW JO30DU", 12.3e3, 18, shift=400)
    beacon(x, rate, "F5ZSF F5ZSF", 5e3, 3)
    x += 0.4 * np.exp(2j * np.pi * -7e3 * np.arange(x.size) / rate)  # only a carrier
    memory = {"F5ZSF": {"locator": "IN88GS", "lat": 48.77, "lon": -3.46}}
    got = look(x, rate, 144.45e6, memory=memory)
    said = {s["call"]: (s["frequency_hz"], s["locator"]) for s in got["senders"]}
    assert set(said) == {"HB9HB", "DB0JW", "F5ZSF"}
    assert said["HB9HB"][1] == "JN37OE" and abs(said["HB9HB"][0] - 144_430_000) < 20
    assert said["DB0JW"][1] == "JO30DU"
    assert said["F5ZSF"][1] == "IN88GS"  # which another look has read
    hb = next(s for s in got["senders"] if s["call"] == "HB9HB")
    assert (hb["lat"], hb["lon"]) == pytest.approx((47.19, 7.21), abs=0.01)
    assert hb["level_db"] == pytest.approx(8, abs=2)


def test_what_a_beacon_said():
    assert cw_beacons.who(["HB9HB/B JN37OE"]) == ("HB9HB", "JN37OE")
    assert cw_beacons.who(["VVV DE OE3XMB", "OE3XMB JN77"]) == ("OE3XMB", "JN77")
    assert cw_beacons.who(["TEST TEST", "EEE"]) == (None, None)


# -- the short-wave beacons ----------------------------------------------------


def test_short_wave_beacons_by_the_clock(look):
    heard = {"OH2B": 25, "CS3B": 10, "4X6TU": 0}
    got = look(ncdxf.simulate(T0, 180, 14_100_000, heard, off=-60, late=0.5), 8000, 14.1e6)
    assert got["slots"] == 18
    steps = {s["call"]: s["steps"] for s in got["senders"]}
    assert set(steps) == set(heard)
    assert steps["OH2B"] == 4 and steps["CS3B"] == 3 and steps["4X6TU"] <= 2
    one = next(s for s in got["senders"] if s["call"] == "OH2B")
    assert one["clock_s"] == pytest.approx(0.5, abs=0.1) and one["watts"] == 0.1
    # The place in the round is the one of the timetable.
    slot = int(one["time"] // 10)
    assert ncdxf_list.BEACONS[ncdxf_list.sending(slot * 10)[0]][0] == "OH2B"


def test_noise_and_a_wrong_clock_name_no_beacon(look):
    assert look(ncdxf.simulate(T0, 180, 14_100_000, {}), 8000, 14.1e6)["senders"] == []
    x = ncdxf.simulate(T0, 180, 14_100_000, {"OH2B": 20, "ZS6DN": 20})
    assert look(x, 8000, 14.1e6, t0=T0 + 40)["senders"] == []  # 40 s off: other calls are due


def test_the_clock_of_a_recording(tmp_path):
    x = ncdxf.simulate(T0, 60, 14_100_000, {})
    meta = sigmf_io.write_samples(tmp_path / "x", x, 8000, 14.1e6)
    if sigmf_io.read_meta(meta).get("datetime"):
        assert known.survey(str(meta))["slots"] >= 5


# -- time senders --------------------------------------------------------------


@pytest.mark.parametrize(
    "name, hz", [("DCF77", 77.5e3), ("MSF", 60e3), ("WWVB", 60e3), ("JJY", 60e3), ("JJY", 40e3),
                 ("ALS162", 162e3)],
)  # fmt: skip
def test_time_senders_by_the_shape_of_a_second(look, name, hz):
    got = look(longwave.simulate(name, 14, hz=hz), 8000, hz)
    assert [s["name"] for s in got["senders"]] == [name]
    assert got["senders"][0]["level_db"] == pytest.approx(14, abs=2)
    assert got["senders"][0]["error_hz"] == pytest.approx(3, abs=0.5)


@pytest.mark.parametrize("hz", [77.5e3, 60e3, 162e3, 40e3])
def test_a_power_supply_is_no_time_sender(look, hz):
    x = noise(8000 * 40, 5)
    assert look(x, 8000, hz)["senders"] == []
    t = np.arange(x.size) / 8000
    assert look(x + 3 * np.exp(2j * np.pi * 5 * t), 8000, hz)["senders"] == []
    blinks = (t % 1.0) > 0.2  # the same length every second
    assert look(x + 5 * blinks * np.exp(2j * np.pi * 5 * t), 8000, hz)["senders"] == []


# -- FM repeaters --------------------------------------------------------------


def test_fm_repeaters_by_their_tone(look):
    rate, wide = 1.2e6, 25
    r = np.random.default_rng(3)
    n = int(2 * rate)
    x = noise(n)
    for off, tone, snr in ((-300e3, 88.5, 20), (100e3, 123.0, 12), (300e3, None, 20)):
        a = np.arange(n // wide) / (rate / wide)
        voice = fft_filter(r.normal(size=a.size), rate / wide, 300, 3000)
        dev = 1500 * voice / np.std(voice) + (500 * np.sin(2 * np.pi * tone * a) if tone else 0)
        turn = np.cumsum(off + np.repeat(dev, wide)) / rate
        x[: turn.size] += (strong(snr, 12.5e3, rate) * np.exp(2j * np.pi * turn))\
            .astype(np.complex64)  # fmt: skip
    got = look(x, rate, 439e6)
    assert [(s["frequency_hz"], s["tone"]) for s in got["senders"]] == [
        (438_700_000, 88.5), (439_100_000, 123.0), (439_300_000, None)]  # fmt: skip
    assert got["without_tone"] == 1 and not got["capped"]
    assert look(noise(n), rate, 439e6)["senders"] == [] and fmrepeaters.MOST > 10


# -- satellites ----------------------------------------------------------------


def test_orbcomm_signals_with_their_doppler_shift(look):
    rate = 400e3
    x = sky.simulate("orbcomm", rate, 12, [(lambda t: -100e3 + 2500 - 40 * t, 10), (120e3, 20)])
    x += 0.5 * np.exp(2j * np.pi * 50e3 * np.arange(x.size) / rate)  # only a carrier
    got = look(x, rate, 137.4e6)
    assert got["t0"] == T0 and len(got["senders"]) == 2
    moving = min(got["senders"], key=lambda s: s["frequency_hz"])
    for t, hz in moving["track"]:
        assert hz == pytest.approx(137.3e6 + 2500 - 40 * t, abs=120)


def test_iridium_bursts(look):
    one, two = [0.3, 1.1, 2.0, 3.3], [0.7, 2.5]
    x = sky.simulate("iridium", 250e3, 4, [(lambda t: 20e3 - 80 * t, 12, one), (-31e3, 7, two)])
    got = look(x, 250e3, 1626.27e6)
    assert got["bursts"] == 6
    high = [s for s in got["senders"] if s["frequency_hz"] > 1626.27e6]
    assert [s["time"] for s in high] == pytest.approx(one, abs=0.004)
    assert all(abs(s["frequency_hz"] - (1626.29e6 - 80 * s["time"])) < 200 for s in high)
    assert look(noise(1_000_000), 250e3, 1626.27e6)["senders"] == []
    steady = noise(1_000_000) + np.exp(2j * np.pi * 9e3 * np.arange(1_000_000) / 250e3)
    assert look(steady, 250e3, 1626.27e6)["senders"] == []


def test_inmarsat_by_its_common_channel(look):
    got = look(sky.simulate("inmarsat", 48e3, 5, [(700, 6)]), 48e3, 1537.1e6)
    (one,) = got["senders"]
    assert one["frequency_hz"] == 1_537_100_000 and one["error_hz"] == pytest.approx(700, abs=10)
    assert one["regions"] == [{"name": "Indian Ocean", "lon": 25.0}]
    assert one["level_db"] == pytest.approx(6, abs=1.5)
    both = look(sky.simulate("inmarsat", 48e3, 5, [(0, 6)]), 48e3, 1541.45e6)["senders"][0]
    assert [r["lon"] for r in both["regions"]] == [-54.0, 143.0]  # which, the horizon decides
    n = 5 * 48000
    tone = noise(n) + np.exp(2j * np.pi * 500 * np.arange(n) / 48e3)
    assert look(tone, 48e3, 1537.1e6)["senders"] == []
    assert look(sky.simulate("orbcomm", 48e3, 5, [(700, 15)]), 48e3, 1537.1e6)["senders"] == []
