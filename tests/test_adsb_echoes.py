"""`sdrdsp adsb-sync echoes`: signals that took a longer way to one receiver."""

import json

import numpy as np
import pytest

from sdrdsp import echoes, mlat, tdoa
from sdrdsp.__main__ import main

# Made-up positions, two receivers 9 km apart.
NODES = """
[nodes.home]
lat = 47.0
lon = 8.0
alt = 450
[nodes.hill]
lat = 47.06
lon = 8.08
alt = 800
"""
THIRD = '[nodes.lake]\nlat = 46.95\nlon = 8.1\nalt = 430\nbeast = "h:1"\n'


@pytest.fixture
def nodes_file(tmp_path):
    f = tmp_path / "nodes.toml"
    f.write_text(NODES)
    return f


@pytest.fixture
def setup(nodes_file):
    return tdoa.load_setup(nodes_file, least=2)


def simulate(setup, echo=None, **kw):
    kw = {"seconds": 90, "aircraft": 8, "radius_km": (15, 60), **kw}
    return mlat.simulate(setup, echo=echo, **kw)[0]


def test_two_receivers_find_the_longer_way_and_who_heard_it(setup):
    for node, extra in (("home", 900.0), ("hill", 2500.0)):
        found = echoes.find(simulate(setup, {node: (0x4B0000, 30, 60, extra)}), setup)
        assert len(found.echoes) == 1
        e = found.echoes[0]
        assert (e.node, e.address) == (node, "4B0000")
        assert e.extra_m == pytest.approx(extra, abs=60)
        assert 25 <= e.seconds <= 31 and e.messages > 40
        assert e.extra_m > 3 * e.limit_m  # far more than position errors explain
        assert found.noise_ns["hill"] < 250


def test_nothing_is_claimed_for_direct_signals(setup):
    for seed in range(4):
        found = echoes.find(simulate(setup, seed=seed), setup)
        assert found.echoes == [] and found.compared > 500


def test_an_error_of_the_reported_position_is_no_echo(setup):
    """An aircraft that reports itself 100 m off and 300 m low, like many do."""
    heard = simulate(setup, position_error_m=(70.0, 70.0, 300.0))
    assert echoes.find(heard, setup).echoes == []


def test_a_single_late_message_is_no_echo(setup):
    heard = simulate(setup, {"home": (0x4B0000, 30.0, 30.6, 3000.0)})
    assert echoes.find(heard, setup).echoes == []


def test_a_crystal_that_warms_up_is_no_echo(setup):
    """Its rate moves by 0.3 ppm over the recording: 13 µs against a straight line."""
    heard = simulate(setup, {"hill": (0x4B0111, 40, 70, 1500.0)}, warming_ppm=0.3)
    found = echoes.find(heard, setup).echoes
    assert [(e.node, e.address) for e in found] == [("hill", "4B0111")]
    assert found[0].extra_m == pytest.approx(1500, abs=100)


def test_with_a_third_receiver_the_others_name_the_late_one(nodes_file):
    nodes_file.write_text(NODES + THIRD)
    three = tdoa.load_setup(nodes_file)
    for node in ("home", "lake"):
        found = echoes.find(simulate(three, {node: (0x4B0222, 20, 70, 1200.0)}), three).echoes
        assert [(e.node, e.address) for e in found] == [(node, "4B0222")]


def test_too_few_aircraft_to_compare_with(setup):
    with pytest.raises(ValueError, match="at least two other aircraft"):
        echoes.find(simulate(setup, aircraft=2), setup)
    with pytest.raises(ValueError, match="no position frame"):
        echoes.find([], setup)


def test_the_limit_counts_only_what_the_geometry_lets_through():
    a, b = np.array([0.0, 0, 0]), np.array([9000.0, 0, 0])
    beyond = echoes.position_limit_m(np.array([60_000.0, 0, 0]), a, b)
    between = echoes.position_limit_m(np.array([4_500.0, 0, 3000.0]), a, b)
    assert beyond < 5 and between > 150


def test_the_command(nodes_file, tmp_path, capsys):
    f = tmp_path / "frames.jsonl"
    sim = ["adsb-sync", "simulate", str(nodes_file), str(f), "--seconds", "60"]
    main([*sim, "--echo", "home:1500"])
    capsys.readouterr()
    main(["adsb-sync", "echoes", str(nodes_file), str(f)])
    got = json.loads(capsys.readouterr().out)
    assert got["event"] == "adsb_echoes" and got["compared"] > 100
    (e,) = got["echoes"]
    assert e["node"] == "home" and e["extra_m"] == pytest.approx(1500, abs=100)
    assert {"lat", "lon", "alt_m", "distance_km", "bearing_deg"} <= set(e)
    main(["adsb-sync", "echoes", str(nodes_file), str(f), "--markdown"])
    text = capsys.readouterr().out
    assert "| home |" in text and "prop reflectors" in text
    with pytest.raises(SystemExit, match="NODE:METRES"):
        main([*sim, "--echo", "nowhere:12"])
    main(sim)
    main(["adsb-sync", "echoes", str(nodes_file), str(f), "--markdown"])
    assert "No longer way" in capsys.readouterr().out


def test_three_metre_pair_only_measures_the_difference(nodes_file):
    nodes_file.write_text(
        NODES.replace("47.06", "47.000027").replace("8.08", "8.0").replace("800", "450")
    )
    pair = tdoa.load_setup(nodes_file, least=2)
    both = dict.fromkeys(("home", "hill"), (0x4B0000, 30, 60, 900.0))
    assert not echoes.find(simulate(pair, both), pair).echoes
    both["hill"] = (0x4B0000, 30, 60, 300.0)
    (late,) = echoes.find(simulate(pair, both), pair).echoes
    assert late.node == "home"
    assert late.extra_m == pytest.approx(600, abs=60)
