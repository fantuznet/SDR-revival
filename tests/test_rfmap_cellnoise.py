"""RF map: the noise of lines and plants over whole cells, not at their middles only."""

import math

import numpy as np
import pytest

from sdrdsp.rfmap import cellnoise, linenoise, model

LAT, LON = 46.5, 7.0
KX, KY = 111_320.0 * math.cos(math.radians(LAT)), 110_574.0


def ll(x, y):
    """[lat, lon] of a spot x metres east and y metres north of the middle of the map."""
    return [LAT + y / KY, LON + x / KX]


def line(*points, kind="power_line", kv=20.0):
    return {"kind": kind, "kv": kv, "points": [ll(*p) for p in points]}


def over(lines, half=250.0, freq=7e6, side=5):
    """Average, upper end and middle of side x side cells, in dB over thermal noise."""
    x = np.arange(-(side // 2), side // 2 + 1) * 2 * half
    (got,) = cellnoise.over_cells(lines, model._local(LAT, LON), x, x[::-1], half, [freq])
    return [10 * np.log10(p) for p in (got.average, got.upper, got.middle)]


def measured_by_foot(kind, kv, distance, half, freq, steps=500):
    """Mean power in dB over the cell in the middle, from steps x steps spots."""
    at = ((np.arange(steps) + 0.5) / steps * 2 - 1) * half
    x, y = np.meshgrid(at, at)
    level = linenoise.estimate(kind, kv, distance(x, y), freq)[1]
    return 10 * math.log10((10 ** (level / 10)).mean())


@pytest.mark.parametrize("half", [35.0, 250.0, 670.0])
@pytest.mark.parametrize("freq", [7e6, 145e6])
def test_the_average_over_a_cell_is_right(half, freq):
    mid = 2, 2
    # A line north to south, 0.3 half cells east of the middle.
    average = over([line((0.3 * half, -1e5), (0.3 * half, 1e5))], half, freq)[0]
    walk = measured_by_foot("power_line", 20, lambda x, y: abs(x - 0.3 * half), half, freq)
    assert average[mid] == pytest.approx(walk, abs=0.1)
    # A line that cuts the corner, at 45 degrees.
    average = over([line((-1e5, 1e5 + half), (1e5 + half, -1e5))], half, freq)[0]
    walk = measured_by_foot(
        "power_line", 20, lambda x, y: abs(x + y - half) / math.sqrt(2), half, freq
    )
    assert average[mid] == pytest.approx(walk, abs=0.6)
    # A turbine somewhere in the cell.
    average = over([line((0.6 * half, -0.4 * half), kind="wind_turbine")], half, freq)[0]
    walk = measured_by_foot(
        "wind_turbine", 0, lambda x, y: np.hypot(x - 0.6 * half, y + 0.4 * half), half, freq
    )
    assert average[mid] == pytest.approx(walk, abs=0.4)


def test_no_line_falls_between_the_cells():
    """Wherever a line runs in a cell of 500 m, the map has the same noise in all."""
    totals, middles = [], []
    for east in range(-250, 251, 50):
        average, upper, middle = over([line((east, -1e5), (east, 1e5))], 250.0, 7e6, 9)
        totals.append(10 * math.log10((10 ** (average[4] / 10)).sum()))
        middles.append(middle[4].max())
        assert upper[4].max() == pytest.approx(
            linenoise.line_noise_db("power_line", 20, 0, 7e6) + linenoise.SPARKING.up, abs=0.1
        )
    assert max(totals) - min(totals) < 0.1
    assert max(middles) - min(middles) > 15  # what the map showed before


def test_the_level_at_a_place_is_that_of_the_middle_of_a_cell_there():
    fence = [ll(*p) for p in ((400, 400), (700, 400), (700, 600), (400, 600), (400, 400))]
    lines = [
        line((-900, -700), (300, 100), (1200, 900)),
        line((-900, 500), (900, 520)),
        line((200, -400), kind="wind_turbine"),
        line((-300, 650), kind="wind_turbine"),
        {"kind": "substation", "kv": 110.0, "points": [ll(550, 500)], "outline": [fence]},
        line((0, -1000), (0, 1000), kind="rail", kv=0),
    ]
    x = np.arange(-20, 21) * 50.0
    xy = model._local(LAT, LON)
    for freq in (7e6, 145e6):
        (cells,) = cellnoise.over_cells(lines, xy, x, x[::-1], 25.0, [freq])
        px, py = np.meshgrid(x, x[::-1])
        places = cellnoise.at_places(lines, xy, px, py, freq).reshape(px.shape)
        assert 10 * np.log10(places) == pytest.approx(10 * np.log10(cells.middle), abs=0.01)
    assert cellnoise.at_places([], xy, [0.0], [0.0], 7e6).tolist() == [0.0]


def test_a_coarse_map_is_the_average_of_a_fine_one():
    lines = [line((-900, -700), (300, 100), (1200, 900)), line((200, -400), kind="wind_turbine")]
    fine, coarse = over(lines, 50.0, 7e6, 25)[0], over(lines, 250.0, 7e6, 5)[0]
    blocks = (10 ** (fine / 10)).reshape(5, 5, 5, 5).mean((1, 3))
    assert 10 * np.log10(blocks) == pytest.approx(coarse, abs=0.6)


def test_a_line_drawn_in_pieces_is_one_line_and_two_plants_are_two():
    whole = over([line((-2000, 40), (2000, 40))])
    pieces = over([line((x, 40), (x + 100, 40)) for x in range(-2000, 2000, 100)])
    for a, b in zip(whole, pieces, strict=True):
        assert a == pytest.approx(b, abs=0.05)
    # Every track of a railway is a way of its own, and one train makes the noise.
    tracks = [line((-2000, y), (2000, y), kind="railway") for y in (40, 45, 50)]
    assert over(tracks)[0][2, 2] == pytest.approx(over(tracks[1:2])[0][2, 2], abs=0.8)
    turbine = line((30, 20), kind="wind_turbine")
    assert over([turbine] * 2)[0] == pytest.approx(over([turbine])[0] + 3.01, abs=0.01)


def test_the_upper_end_is_the_loudest_spot_of_the_cell():
    average, upper, middle = over([line((140, -1e5), (140, 1e5))])
    assert (upper > average).all() and (upper > middle).all()
    # The cell next door starts 110 m from the line.
    source, level = linenoise.estimate("power_line", 20, 110.0, 7e6)
    assert upper[2, 3] == pytest.approx(level + source.up, abs=1)


def test_a_named_spot_counts_its_own_distance():
    """The centre of the map stands 200 m from a line, and the middle of a quiet
    place never lies under one unnoticed."""
    m = model.build(model.Scene(lines=[line((200, -1e5), (200, 1e5))]), LAT, LON, 7e6, 5000, 21)
    noise = model.at_middle(m)[1]
    exact = 10 ** (linenoise.estimate("power_line", 20, 200.0, 7e6)[1] / 10)
    floor = 10 ** (model.fam_db("quiet rural", 7e6) / 10) + 1
    assert noise[10, 10] == pytest.approx(10 * math.log10(exact + floor), abs=0.1)
    assert m.noise_db[10, 10] > noise[10, 10] + 3  # its cell holds the line itself
    under = model.build(model.Scene(lines=[line((0, -1e5), (0, 1e5))]), LAT, LON, 7e6, 5000, 21)
    only = np.zeros(under.score.shape, bool)
    only[10, 10] = True
    (place,) = model.suggest(under, 1, mask=only)
    assert place["noise_db"] == pytest.approx(float(model.at_middle(under)[1][10, 10]))
    assert place["noise_db"] > under.noise_db[10, 10] + 3 and place["score"] <= under.score[10, 10]


def test_the_bands_of_the_strip_are_the_ones_of_the_map(tmp_path):
    """The strip takes the distances once for all bands: each band as if built alone."""
    scene = model.Scene(lines=[line((100, -1e5), (100, 1e5)), line((900, 0), kind="wind_turbine")])
    freqs = [3.6e6, 145e6]
    for f, noise in zip(freqs, model.lines_over(scene, LAT, LON, freqs, 5000, 21), strict=True):
        together = model.build(scene, LAT, LON, f, 5000, 21, lines=noise)
        np.testing.assert_allclose(
            together.noise_db, model.build(scene, LAT, LON, f, 5000, 21).noise_db
        )
