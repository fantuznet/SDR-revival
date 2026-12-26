"""RF map: the noise floor against ITU-R P.372, with thermal noise once."""

import math

import pytest

from sdrdsp.rfmap import linenoise, model

LAT, LON = 46.5, 7.0


@pytest.mark.parametrize(
    "surroundings, mhz, db",
    [
        # ITU-R P.372-18, table 1, by hand: c - d log f.
        ("city", 1, 76.8), ("city", 10, 49.1), ("city", 100, 21.4),
        ("residential", 1, 72.5), ("residential", 10, 44.8), ("residential", 100, 17.1),
        ("rural", 1, 67.2), ("rural", 10, 39.5), ("rural", 100, 11.8),
        ("quiet rural", 1, 53.6), ("quiet rural", 10, 25.0),
    ],
)  # fmt: skip
def test_man_made_noise_is_the_one_of_p372(surroundings, mhz, db):
    assert model.fam_db(surroundings, mhz * 1e6) == pytest.approx(db, abs=0.05)


def test_galactic_noise_is_the_one_of_p372():
    # 52 - 23 log f, from three times foF2 on.
    for mhz, db in ((21, 21.6), (30, 18.0), (50, 12.9), (100, 6.0)):
        assert model.galactic_db(mhz * 1e6) == pytest.approx(db, abs=0.1)
    # "Not observed at frequencies lower than foF2", and less than the formula up to 3 foF2.
    assert model.galactic_db(3.6e6) == model.galactic_db(model.FOF2_HZ) == linenoise.SILENT
    assert 10 < model.galactic_db(14e6) < 52 - 23 * math.log10(14)


def test_the_floor_holds_thermal_noise_once_and_nothing_that_is_not_there():
    quiet = model.build(model.Scene(), LAT, LON, 1090e6, 4000, 11)
    assert (quiet.category == model.CATEGORY_CODE["quiet rural"]).all()
    # Nothing but thermal noise on UHF: 0 dB, where three kinds of nothing once made 4.8 dB.
    assert quiet.noise_db == pytest.approx(0, abs=0.1)
    assert (quiet.score == 1).all()
    # What is as strong as thermal noise doubles it.
    assert model._total_db(1.0) == pytest.approx(3.01, abs=0.01)
    # A field without lines is as noisy as the man-made and the galactic noise there.
    field = model.build(model.Scene(), LAT, LON, 14.2e6, 4000, 11)
    parts = [0, model.fam_db("quiet rural", 14.2e6), model.galactic_db(14.2e6)]
    assert field.noise_db[5, 5] == pytest.approx(
        10 * math.log10(sum(10 ** (p / 10) for p in parts))
    )
    assert (field.lines_db == 0).all() and (field.manmade_db >= 0).all()
