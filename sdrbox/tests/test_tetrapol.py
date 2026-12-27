"""TETRAPOL in the networks view: channel numbers get frequencies, cells and channels a place."""

import random

import pytest

from sdrbox import dmr_heard, fleetnode, netdemo, netplan, networks, tetra, tetrapol

NOW = 1_800_000_000.0
FIRST, STEP = 360_000_000, 10_000  # where channel 0 of the made-up network lies


def _hz(number):
    return FIRST + STEP * number


# -- which frequency is a number ---------------------------------------------------


def test_numbers_get_the_rule_that_most_of_them_fit():
    handed = [(3105, 41), (3111, 42), (3140, 43), (3200, 44)]
    near = [3000, 3055, 3300]
    traffic = [(_hz(n), code) for n, code in handed[:3]] + [(_hz(3107), 9), (_hz(3108), 42)]
    controls = [_hz(3055), _hz(3300), _hz(3001)]
    rule = tetrapol.numbering(handed, near, controls, traffic)
    assert (rule.first_hz, rule.step_hz, rule.fits) == (FIRST, STEP, 5)
    assert rule.hz(3200) == _hz(3200) and rule.number(_hz(3200) + 700) == 3200


@pytest.mark.parametrize("step", tetrapol.STEPS_HZ)
def test_a_rule_is_found_whatever_else_is_on_the_air(step):
    """Fifteen carriers of others, and a radio that is some hundred hertz wrong. Now and then
    another place fits half as well: then there is no rule, and never a wrong one."""
    found = 0
    for seed in range(20):
        r = random.Random(seed)
        named = r.sample(range(2000, 2500), 12)
        air = [360e6 + step * n + r.uniform(-900, 900) for n in named[:7]]
        air += [360e6 + step * r.randrange(2000, 2500) for _ in range(15)]
        rule = tetrapol.numbering([], named, air, [])
        assert rule is None or (rule.first_hz, rule.step_hz) == (360_000_000, step), seed
        found += rule is not None
    assert found >= 15


def test_too_little_or_undecided_gives_no_rule():
    assert tetrapol.numbering([], [], [], []) is None
    two = [(3105, 41), (3111, 42)]
    assert tetrapol.numbering(two, [], [], [(_hz(n), code) for n, code in two]) is None
    # A carrier with another scrambling code is another channel.
    three = [*two, (3140, 43)]
    assert tetrapol.numbering(three, [], [], [(_hz(n), 99) for n, _ in three]) is None
    # Every fifth channel of a band that is full: two places fit nearly the same.
    full = [_hz(n) for n in range(3000, 3100)]
    assert tetrapol.numbering([], range(3020, 3060, 5), full, []) is None


# -- rows -----------------------------------------------------------------------------


def _line(hz, carriers, rate=2.4e6):
    head = {"event": "invent", "name": "tetrapol", "freq": hz, "rate": rate, "seconds": 2.5}
    return {**head, "result": {"carriers": carriers}}


def _raw(*lines):
    """What the reader of the box makes of (station, line)."""
    rows, scans = {}, []
    for k, (station, line) in enumerate(lines):
        when = NOW - 100 + k
        half = line["rate"] / 2
        scans.append(
            {"station": station, "freq": line["freq"], "low_hz": line["freq"] - half,
             "high_hz": line["freq"] + half, "time": when, "scans": 1, "seconds": 2.5}
        )  # fmt: skip
        for row in tetrapol._sightings(line["result"], when, station):
            assert tetrapol._add(rows, row)
    return {"rows": list(rows.values()), "seen": scans, "scans": len(scans), "capped": False}


def _view(raw):
    return networks.build(None, None, lambda st: st.rpartition("@")[2], None, raw)[0]


def _scene(*centres, rate=2.4e6):
    """What a radio hears of the demo's network, slice after slice."""
    return [
        ("netwatch@one", _line(hz, netdemo.result("tetrapol", hz, rate, "one")["carriers"], rate))
        for hz in centres
    ]


def test_a_carrier_is_one_row_however_exactly_it_was_measured():
    cell = {**netdemo.POL_CARRIERS[0], "level_db": 12.0}
    off = {**cell, "frequency_hz": cell["frequency_hz"] - 1900, "traffic_share": 0.35}
    raw = _raw(("a@x", _line(391e6, [cell])), ("a@y", _line(391e6, [off])))
    (row,) = raw["rows"]
    assert row["frequency_hz"] == 391_050_000 and set(row["radios"]) == {"a@x", "a@y"}
    assert row["traffic_share"] == 0.45 and row["granted"] == {
        (3105 + 30, 41): 4, (3070, 42): 2, (3385, 43): 2,
    }  # fmt: skip


def test_radios_that_answer_are_left_out():
    up = {**netdemo.POL_CARRIERS[2], "direction": "up", "level_db": 5.0}
    assert _raw(("a@x", _line(391e6, [up])))["rows"] == []


def test_a_cell_places_its_channels_and_neighbours():
    view = _view(_raw(*_scene(391e6, 393.7e6)))
    (net,) = view["networks"]
    assert net["id"] == "99-1" and view["others"] == []
    assert net["numbers"] == {
        "named": 7, "placed": 7, "rule": {"step_hz": 10_000, "fits": 6}, "disputed": [],
    }  # fmt: skip
    ch = {c["frequency_hz"]: c for c in net["channels"]}
    assert {hz: c["state"] for hz, c in ch.items()} == {
        391_050_000: "heard", 393_450_000: "heard", 391_350_000: "heard", 390_700_000: "heard",
        393_850_000: "heard", 391_650_000: "heard", 394_650_000: "covered",
    }  # fmt: skip
    lost = ch[394_650_000]
    assert lost["neighbour"] and lost["number"] == 3465 and lost["number_by"] == ["rule"]
    told = ch[391_350_000]
    assert told["site"] == "3-2-5" and told["handed_out"] == 2 and told["number"] == 3135
    assert told["encryption"].startswith("encrypted") and ch[393_450_000]["encryption"] is None
    kept = ch[391_650_000]
    assert kept["use"] == "data" and kept["number"] == 3165 and kept["site"] == "3-2-5"
    assert not kept["handed_out"] and kept["role"] == "traffic" and "use" not in told
    sites = {s["id"]: s for s in net["sites"]}
    assert set(sites) == {"3-2-5", "3-2-6", "channel 3465"}
    assert sites["3-2-5"]["location_area"] == 7 and not sites["channel 3465"]["heard"]
    assert sites["3-2-5"]["names"] == ["3-2-6", "channel 3465"]
    assert sites["3-2-6"]["named_by"] == ["3-2-5"]


def test_cells_of_another_network_do_not_blur_the_rule():
    """Six cells that name each other, and five of another network 200 kHz higher."""
    base, numbers = netdemo.POL_CARRIERS[1], [3012, 3031, 3055, 3074, 3090, 3111]
    ours = [
        {**base, "frequency_hz": _hz(n), "site": f"1-1-{n}", "level_db": 9.0,
         "neighbours": [m for m in numbers if m != n]} for n in numbers
    ]  # fmt: skip
    theirs = [
        {**base, "frequency_hz": _hz(n + 20), "network": "98-2", "site": f"1-1-{n}",
         "level_db": 9.0, "neighbours": []} for n in numbers[:5]
    ]  # fmt: skip
    view = _view(_raw(("a@x", _line(_hz(3060), [*ours, *theirs]))))
    net = next(n for n in view["networks"] if n["id"] == "99-1")
    assert net["numbers"]["rule"] == {"step_hz": 10_000, "fits": 6}
    assert {c["number"] for c in net["channels"]} == set(numbers)


def test_without_a_rule_a_number_stays_a_number():
    view = _view(_raw(*_scene(391.05e6, rate=100e3)))  # the cell alone
    (net,) = view["networks"]
    assert net["numbers"]["placed"] == 0 and net["numbers"]["rule"] is None
    states = {c.get("number"): c["state"] for c in net["channels"]}
    assert states == {None: "heard"} | dict.fromkeys(
        (3070, 3135, 3385, 3345, 3465, 3165), "no frequency"
    )
    # Then a planner has nowhere to send a radio, and says nothing of it.
    targets = networks.targets(view, networks.build(None, None, str)[1])
    assert [round(t.hz) for t in targets if t.system == "tetrapol"] == [391_050_000]


@pytest.mark.parametrize("how", ["granted", "neighbours", "own"])
def test_a_number_from_one_broken_message_costs_no_slice(how):
    """Outside of the band a channel has to be named twice, or heard. Inside, once is enough."""
    lines = _scene(391e6, 393.7e6)

    def planned(*more):
        view = _view(_raw(*lines, *more))
        looks = networks.build(None, None, str, None, _raw(*lines))[1]
        band = netplan.parse_bands(["tetrapol-390"])
        return {round(t.hz) for t in networks.targets(view, looks, band)}

    def named(number):
        said = {"granted": [number, 45, 1, 1, 0], "neighbours": number, "own": [number, 45, "data"]}
        cell = {**netdemo.POL_CARRIERS[0], "level_db": 20.0, how: [said[how]]}
        return "netwatch@one", _line(391e6, [cell])

    before, out, inside = planned(), _hz(211), _hz(3222)
    assert netdemo.POL_CELL in before and not before & {out, inside}
    assert planned(named(211)) == before
    assert planned(named(211), named(211)) == before | {out}
    assert planned(named(3222)) == before | {inside}
    heard = {"frequency_hz": out, "kind": "traffic", "scrambling_code": 45, "level_db": 9.0}
    assert planned(named(211), ("netwatch@one", _line(out, [heard]))) == before | {out}


def test_a_carrier_nobody_can_read_counts_only_where_a_cell_names_its_channel():
    """It repeats one frame, as a free channel does, but the frame fits no code."""
    lines = _scene(391e6)

    def seen(hz):
        odd = {"frequency_hz": hz + 40, "level_db": 30.0, "repeats": True, "traffic_share": 0.0}
        view = _view(_raw(*lines, ("netwatch@one", _line(394e6, [odd]))))
        (net,) = view["networks"]
        return view["others"], [c for c in net["channels"] if c["frequency_hz"] == hz]

    others, (named,) = seen(393_850_000)  # handed out by the cell, and not heard in the scene
    assert others == [] and named["state"] == "heard" and named["number"] == 3385
    assert named["scrambling_code"] is None and named["traffic_share"] == 0.0
    assert seen(_hz(3222)) == ([], [])  # nobody named this one: perhaps another system
    others, (cell,) = seen(394_650_000)  # a neighbour cell never repeats one frame only
    assert others == [] and cell["state"] == "covered"
    # One that was read before and then repeats a frame like that is still the same channel.
    others, (kept,) = seen(391_350_000)
    assert kept["scrambling_code"] == 41 and kept["heard"] == 2 and kept["role"] == "traffic"


def test_a_neighbour_that_is_too_weak_to_name_itself_keeps_its_number():
    weak = {**netdemo.POL_CARRIERS[1], "network": None, "site": None, "location_area": None}
    lines = _scene(391e6, 393.7e6)
    carriers = lines[1][1]["result"]["carriers"]
    lines[1][1]["result"]["carriers"] = [
        {**weak, "level_db": 3.0} if c["frequency_hz"] == weak["frequency_hz"] else c
        for c in carriers
    ] + [{**netdemo.POL_CARRIERS[2], "frequency_hz": 393_000_000, "level_db": 4.0}]
    view = _view(_raw(*lines))
    (net,) = view["networks"]
    near = next(c for c in net["channels"] if c.get("number") == 3345)
    assert near["state"] == "heard" and near["role"] == "control"
    assert near["site"] == "channel 3345"
    (other,) = view["others"]  # nobody hands it out: whose it is stays open
    assert other["frequency_hz"] == 393_000_000 and other["system"] == "tetrapol"


def test_a_second_control_channel_and_one_that_nobody_claims():
    cell = {**netdemo.POL_CARRIERS[0], "level_db": 12.0}
    own = [[3165, 44, "control"]]
    others = [{**c, "level_db": 9.0} for c in netdemo.POL_CARRIERS[1:]]
    lost = {**others[-1], "frequency_hz": 392_000_000, "scrambling_code": 50}
    view = _view(_raw(("a@x", _line(392.2e6, [{**cell, "own": own}, *others, lost], 5e6))))
    (net,), (other,) = view["networks"], view["others"]
    kept = next(c for c in net["channels"] if c.get("number") == 3165)
    assert kept["use"] == "more control" and kept["frequency_hz"] == 391_650_000
    assert other["frequency_hz"] == 392_000_000 and other["use"] == "data"


def test_what_calls_say_of_encryption():
    assert tetrapol.encryption({}) is None
    assert tetrapol.encryption({(1, 2, "encrypted"): 3}).startswith("encrypted")
    assert tetrapol.encryption({(1, 2, "clear"): 3}).startswith("clear")
    both = {(1, 2, "clear"): 3, (4, 2, "encrypted"): 1}
    assert tetrapol.encryption(both).startswith("mixed")


# -- around it ---------------------------------------------------------------------------


def test_the_band_is_there_and_off_by_default():
    band = next(b for b in netplan.BANDS if "tetrapol" in b.systems)
    assert band.id == "tetrapol-390" and band.id not in netplan.DEFAULT_BANDS
    assert list(netplan.parse_bands(["tetrapol-390"])) == [band]
    look = netplan.parse_slice("tetra+tetrapol:391.5M")
    assert look.systems == ("tetra", "tetrapol") and str(look) == "tetra+tetrapol:391.5M"


def test_every_system_has_a_reader_with_the_same_ways_in():
    for module in (tetra, dmr_heard, tetrapol):
        reader = module.new_reader()
        assert callable(reader.raw) and callable(module.reader)


def test_a_block_in_words_for_the_fleet():
    line = {**_line(391e6, [{}, {}]), "freq": 391e6}
    assert fleetnode._experiment(line) == "TETRAPOL at 391 MHz: 2 carriers"
