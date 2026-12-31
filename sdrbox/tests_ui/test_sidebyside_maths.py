"""Side by side: what two radios hear, compared. The page's maths with signals known before."""

import numpy as np
import pytest
from test_dashboard import go, log_in, server  # noqa: F401
from test_dashboard_polish import browser_page

RATE, CENTRE = 2.4e6, 433.92e6


def spectrum(signals, gain_db=0.0, off=0.0, rate=RATE, bins=2048, centre=CENTRE, dc=0.0):
    """Power per Hz in each bin: a flat noise and carriers of (Hz from the middle, power).

    A power of 1000 is as much as 1 kHz of noise, whatever the radio's rate and bins are."""
    wide = rate / bins
    power = np.ones(bins)
    for hz, strength in signals:
        at = (hz + off) / wide + bins / 2
        i = int(np.floor(at))
        for j, share in ((i, 1 - (at - i)), (i + 1, at - i)):
            power[j] += strength * share / wide
    power[bins // 2] += dc
    return {"frequency": centre, "rate": rate, "power": (power * 10 ** (gain_db / 10)).tolist()}


BAND = [(-700e3, 3e5), (-250e3, 1e5), (300e3, 2e5), (610e3, 5e4)]


@pytest.fixture(scope="module")
def maths(server):  # noqa: F811
    with browser_page(server) as pg:
        log_in(pg)
        go(pg, "spectrum")
        pg.wait_for_function("() => window.sdrbox && sdrbox.sideMath")

        def ask(a, b):
            return pg.evaluate(
                """([a, b]) => {
                  const m = sdrbox.sideMath, r = m.compare(a, b);
                  return r && {...r, a: null, b: null, sum: m.summary(r.signals), say: m.verdict(r, "one", "two").join(" ")};
                }""",
                [a, b],
            )

        ask.page = pg
        yield ask


def test_gain_alone_is_no_difference(maths):
    res = maths(spectrum(BAND), spectrum(BAND, gain_db=23))
    assert [round((s["hz"] - CENTRE) / 1e3) for s in res["signals"]] == [-700, -250, 300, 610]
    assert all(abs(s["diff"]) < 0.05 for s in res["signals"])
    assert "No clear difference" in res["say"]


def test_the_better_antenna_is_measured_in_db(maths):
    weaker = [(hz, p * 10**-0.4) for hz, p in BAND]
    res = maths(spectrum(BAND), spectrum(weaker, gain_db=-11))
    assert res["sum"]["diff"] == pytest.approx(4, abs=0.1)
    assert "one hears the 4 signals that both have 4.0 dB better." in res["say"]


@pytest.mark.parametrize(
    ("rate", "bins"), [(2.4e6, 8192), (2.5e6, 2048), (10e6, 8192), (3e6, 1024)]
)
def test_other_rates_and_bins_read_the_same(maths, rate, bins):
    res = maths(spectrum(BAND), spectrum(BAND, rate=rate, bins=bins))
    assert res["sum"]["both"] == 4 and res["sum"]["onlyA"] == res["sum"]["onlyB"] == 0
    assert all(abs(s["diff"]) < 0.6 for s in res["signals"])


@pytest.mark.parametrize("off", [2600, -4100, 9400])
def test_a_crystal_that_is_off_still_meets_the_same_carriers(maths, off):
    res = maths(spectrum(BAND), spectrum(BAND, off=off))
    assert res["sum"]["both"] == 4 and res["sum"]["onlyA"] == res["sum"]["onlyB"] == 0
    assert res["shift"] == pytest.approx(off, abs=1200)
    assert all(abs(s["diff"]) < 0.3 for s in res["signals"])


def test_the_line_in_the_middle_is_the_radios_own(maths):
    res = maths(spectrum(BAND, dc=1e6), spectrum(BAND))
    assert all(abs(s["hz"] - CENTRE) > 100e3 for s in res["signals"])
    assert res["sum"]["both"] == 4


def test_what_only_one_hears_is_not_a_difference(maths):
    res = maths(spectrum(BAND), spectrum(BAND[:3]))
    assert res["sum"]["both"] == 3 and res["sum"]["onlyA"] == 1
    assert "1 signal was heard by one only." in res["say"]
    # Far apart, two different signals are never taken for one.
    res = maths(spectrum([(-700e3, 3e5)]), spectrum([(300e3, 3e5)]))
    assert res["sum"]["both"] == 0 and "No signal is heard by both." in res["say"]
    res = maths(spectrum([(300e3, 3e5)]), spectrum([(312.5e3, 3e5)]))  # the channel next to it
    assert res["sum"]["both"] == 0 and res["shift"] == 0


def test_a_silent_and_a_full_band_say_so(maths):
    res = maths(spectrum([]), spectrum([]))
    assert res["signals"] == [] and "No signal stands out" in res["say"]
    full = [(hz, 2e4) for hz in range(-600_000, 900_000, 1172)]
    assert "is a guess" in maths(spectrum(full), spectrum(full))["say"]
    # Bands that do not meet: nothing to compare.
    assert maths(spectrum(BAND), spectrum(BAND, centre=CENTRE + 5e6)) is None


def test_changing_the_cables_over_tells_antenna_from_radio(maths):
    """The antenna on A first is 5 dB better, and A is a 2 dB better radio than B."""

    def at(db):
        return spectrum([(hz, p * 10 ** (db / 10)) for hz, p in BAND])

    got = maths.page.evaluate(
        """([a, b, c, d]) => {
          const m = sdrbox.sideMath;
          return m.swapped(m.compare(a, b), m.compare(c, d));
        }""",
        [at(7), at(0), at(2), at(5)],
    )
    assert got["signals"] == 4
    assert got["antenna"] == pytest.approx(5, abs=0.1) and got["radio"] == pytest.approx(2, abs=0.1)


def test_a_short_signal_is_not_compared(maths):
    """A carrier that passes by lifts the average of the radio that looked in that moment."""
    seen = {"often": [1.0] * 1024 + [0.02] * 1024}
    res = maths({**spectrum(BAND), **seen}, {**spectrum(BAND), **seen})
    assert [round((s["hz"] - CENTRE) / 1e3) for s in res["signals"]] == [-700, -250]
    assert res["short"] == 2
