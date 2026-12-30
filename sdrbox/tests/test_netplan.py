"""Dividing DMR and TETRA networks between radios: who stays, who follows, what is searched."""

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sdrbox.netplan import (
    BANDS,
    CENTRE_CLEAR_HZ,
    MAX_SLICES,
    RATES,
    Band,
    PlanError,
    Radio,
    Slice,
    Target,
    better,
    check_station,
    parse_band,
    parse_bands,
    parse_conf,
    parse_slice,
    plan,
)

ALL = ((24e6, 1766e6),)


def radio(name="rtl", driver="rtlsdr", ranges=ALL):
    return Radio(name, ranges, RATES[driver])


def control(mhz, system="tetra", **levels):
    return Target(system, mhz * 1e6, "control", f"control {mhz}", levels)


def channel(mhz, system="tetra"):
    return Target(system, mhz * 1e6, "channel", f"channel {mhz}")


def test_two_radios_one_stays_and_one_follows():
    got = plan(
        [radio("a"), radio("b")], [control(420.1), channel(426.7)], [parse_band("tetra-420")]
    )
    (stay,) = got.looks["a"]
    assert stay.role == "stay" and stay.holds(control(420.1))
    follow, *search = got.looks["b"]
    assert follow.role == "follow" and follow.labels == ("channel 426.7",)
    assert {x.role for x in search} == {"search"}
    # Nobody searches where a radio listens anyway.
    assert not any(x.holds(control(420.1)) or x.holds(channel(426.7)) for x in search)
    assert got.fields("a", 10.0) == {
        "command": "netwatch",
        "slices": [stay.text()],
        "dwell": 10.0,
    }
    check_station(got.fields("b", 10.0))


def test_the_radio_that_hears_a_control_channel_best_stays_with_it():
    radios = [radio("a"), radio("b"), radio("wide", "bladerf")]
    got = plan(radios, [control(420.1, a=12.0, b=25.0, wide=24.0)], [])
    # b and wide are within one step of 6 dB: the narrow one stays, the wide one roams.
    assert [x.role for x in got.looks["b"]] == ["stay"]
    assert "stay" not in {x.role for name in ("a", "wide") for x in got.looks[name]}


def test_a_radio_that_has_not_tried_yet_may_stay_and_a_deaf_one_not():
    radios, heard = [radio("a"), radio("wide", "bladerf")], {"wide": 24.0}
    fresh = Target("tetra", 420.1e6, "control", "", heard)
    assert [x.role for x in plan(radios, [fresh], []).looks["a"]] == ["stay"]
    deaf = Target("tetra", 420.1e6, "control", "", heard, frozenset({"a"}))
    old, new = plan(radios, [fresh], []), plan(radios, [deaf], [])
    assert [x.role for x in new.looks["wide"]] == ["stay"]
    assert better(old, new, [deaf])


def test_the_control_channel_at_work_comes_first():
    quiet = Target("tetra", 420.1e6, "control", "", {"a": 40.0})
    busy = Target("tetra", 428.4e6, "control", "", {"a": 10.0}, hands_out=True)
    got = plan([radio("a"), radio("b")], [quiet, busy], [])
    assert got.stayed_with(busy) and got.visited(quiet) and not got.stayed_with(quiet)


def test_one_radio_alone_visits_everything():
    got = plan([radio()], [control(420.1), control(456.2, "dmr")], [parse_band("dmr-70cm")])
    roles = [x.role for x in got.looks["rtl"]]
    assert roles == ["follow", "follow", "search"]
    assert got.visited(control(420.1)) and not got.stayed_with(control(420.1))


def test_one_slice_can_hold_both_systems():
    got = plan([radio()], [control(438.4), channel(438.7, "dmr")], [])
    (look,) = got.looks["rtl"]
    assert look.systems == ("tetra", "dmr") and look.text().startswith("tetra+dmr:438.")
    assert all(abs(x - look.hz) >= CENTRE_CLEAR_HZ for x in (438.4e6, 438.7e6))


def test_a_channel_does_not_sit_in_the_middle_of_a_slice():
    got = plan([radio()], [control(420.1)], [])
    assert CENTRE_CLEAR_HZ <= abs(got.looks["rtl"][0].hz - 420.1e6) < 100e3


def test_what_no_radio_reaches_is_said():
    low = radio("low", ranges=((24e6, 300e6),))
    got = plan([low], [control(420.1)], [])
    assert [t.hz for t in got.missed] == [420.1e6] and got.looks["low"] == ()


def test_the_part_not_seen_for_longest_is_searched_first():
    bands = [parse_band("tetra-420")]
    first = plan([radio()], [], bands).looks["rtl"]
    seen = {(x.systems, round(x.hz)): 100.0 + k for k, x in enumerate(first)}
    del seen[first[3].systems, round(first[3].hz)]
    again = plan([radio()], [], bands, seen).looks["rtl"]
    assert [x.hz for x in again[:3]] == [first[3].hz, first[0].hz, first[1].hz]


def gaps(got, bands, system):
    """The parts of the bands that no slice holds. Less than 1 Hz is rounding."""
    slices = sorted((x.low, x.high) for xs in got.looks.values() for x in xs if system in x.systems)
    out = []
    for b in bands:
        at = b.low
        for low, high in slices if system in b.systems else ():
            if at < low < b.high:
                out.append((at, low))
            at = max(at, high)
        if at < b.high and system in b.systems:
            out.append((at, b.high))
    return [(low, high) for low, high in out if high - low >= 1]


WIDE = "dmr:136M-200M"  # with an HF+ more slices than one radio takes
HF = Radio("hf", ((9e3, 31e6), (64e6, 260e6)), RATES["airspyhf"])


def test_the_rest_of_a_band_that_is_too_wide_is_named():
    bands = [parse_band(WIDE)]
    got = plan([HF], [], bands)
    assert len(got.looks["hf"]) == MAX_SLICES
    assert list(got.later) == gaps(got, bands, "dmr") and got.unreached == ()
    assert plan([HF, radio()], [], bands).later == ()


def test_the_next_plan_searches_the_rest_first():
    bands = [parse_band(WIDE)]
    first = plan([HF], [], bands)
    seen = {(x.systems, round(x.hz)): 100.0 for x in first.looks["hf"]}
    again = plan([HF], [], bands, seen)
    assert all(any(x.holds(channel(lo / 1e6 + 0.1, "dmr")) for x in again.looks["hf"])
               for lo, _ in first.later)  # fmt: skip
    assert len(again.looks["hf"]) == MAX_SLICES and again.later != first.later


def test_a_band_that_no_radio_reaches_is_named():
    got = plan([HF], [], [parse_band("tetra:250M-270M"), parse_band("tetra-420")])
    assert got.unreached == ((260e6, 270e6), (420e6, 431e6)) and got.later == ()


def test_a_search_slice_is_tuned_inside_the_range_of_its_radio():
    looks = plan([HF], [], [parse_band("tetra:259M-262M")]).looks["hf"]
    assert looks and all(HF.reaches(x.hz) for x in looks)


def test_slices_of_a_search_leave_nothing_out_between_them():
    # The usable part of an RTL-SDR, 1.92 MHz, is no multiple of the 12.5 kHz raster.
    bands = [parse_band("dmr-vhf")]
    got = plan([radio()], [control(161.044, "dmr")], bands)
    assert any(x.holds(channel(169.725, "dmr")) for x in got.looks["rtl"])
    assert gaps(got, bands, "dmr") == []


def test_an_hf_plus_searches_the_whole_vhf_band_with_its_narrow_view():
    bands = [parse_band("dmr-vhf")]
    got = plan([Radio("hf", ((9e3, 31e6), (64e6, 260e6)), RATES["airspyhf"])], [], bands)
    assert len(got.looks["hf"]) <= MAX_SLICES
    assert gaps(got, bands, "dmr") == []


def test_a_strip_between_two_followed_slices_is_searched():
    bands = [parse_band("dmr:150M-153M")]
    got = plan([radio()], [control(151.0, "dmr"), control(152.925, "dmr")], bands)
    low, high = got.of("rtl", "follow")
    assert 0 < high.low - low.high < 12_500  # a channel fits in there
    assert gaps(got, bands, "dmr") == []


def test_a_radio_with_nothing_left_listens_along():
    got = plan([radio("a"), radio("b"), radio("c")], [], [parse_band("dmr-446")])
    centres = {x.hz for looks in got.looks.values() for x in looks}
    assert all(got.looks.values()) and len(centres) == 1


def test_a_new_plan_has_to_be_worth_the_restart():
    radios, bands = [radio("a"), radio("b")], [parse_band("tetra-420")]
    one = [control(420.1)]
    old = plan(radios, one, bands)
    assert better(None, old, one)
    assert not better(old, plan(radios, one, bands), one)
    # Something new inside a slice that is visited anyway changes nothing.
    near = [*one, channel(420.5)]
    assert not better(old, plan(radios, near, bands), near)
    far = [*one, channel(426.7)]
    new = plan(radios, far, bands)
    assert better(old, new, far)
    assert better(new, plan(radios, one, bands), one)  # and gone again: a shorter round
    assert better(old, plan(radios[:1], one, bands), one)


radios_st = st.lists(
    # An HF+ ends at 260 MHz, below most of these targets and bands.
    st.sampled_from(sorted(set(RATES) - {"airspyhf"})), min_size=1, max_size=5
).map(lambda kinds: [radio(f"r{k}", kind) for k, kind in enumerate(kinds)])  # fmt: skip
targets_st = st.lists(
    st.builds(
        Target,
        st.sampled_from(["tetra", "dmr"]),
        st.integers(136_000, 921_000).map(lambda k: k * 1e3),
        st.sampled_from(["control", "channel", "announced"]),
        deaf=st.frozensets(st.sampled_from(["r0", "r1", "r2"])),
    ),
    max_size=60,
)


@given(radios_st, targets_st, st.lists(st.sampled_from(BANDS), max_size=4, unique=True))
def test_every_target_is_visited_and_every_band_searched(radios, targets, bands):
    got = plan(radios, targets, bands)
    assert set(got.looks) == {r.name for r in radios}
    assert all(got.visited(t) for t in targets) and not got.missed
    staying = [name for name, looks in got.looks.items() if any(x.role == "stay" for x in looks)]
    assert len(staying) < len(radios)  # one radio is always left to roam
    assert all(len(got.looks[name]) == 1 for name in staying)
    if not got.later:
        assert gaps(got, bands, "tetra") == gaps(got, bands, "dmr") == []
    for looks in got.looks.values():
        assert sum(x.role != "search" for x in looks) <= MAX_SLICES
        assert sum(x.role == "search" for x in looks) <= MAX_SLICES
        for x in looks:
            assert parse_slice(x.text()) == Slice(x.systems, x.hz)


def test_no_radio_is_no_plan():
    with pytest.raises(PlanError, match="no radio"):
        plan([], [], [])


def test_bands_by_name_or_your_own():
    assert [b.id for b in parse_bands(None)] == ["tetra-420", "dmr-70cm"]
    own = parse_band("tetra+dmr:460M-462.5M")
    assert own == Band(
        "tetra+dmr:460M-462.5M", "TETRA+DMR 460-462.5 MHz", 460e6, 462.5e6, ("tetra", "dmr")
    )
    for bad in ("tetra", "tetra-999", "fm:88M-108M", "tetra:430M-420M", "tetra:1M-2M", "dmr:a-b"):
        with pytest.raises(PlanError):
            parse_band(bad)
    with pytest.raises(PlanError, match="at most"):
        parse_bands([f"tetra:{400 + k}M-{401 + k}M" for k in range(20)])


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        ({}, "needs slices"),
        ({"slices": "tetra:420M"}, "is a list"),
        ({"slices": ["fm:98M"]}, "bad slice"),
        ({"slices": ["tetra:lots"]}, "bad frequency"),
        ({"slices": ["tetra:14M"]}, "between 30 MHz"),
        ({"slices": ["tetra:420M"], "dwell": 1}, "2.5 to 3600"),
        ({"search": ["tetra:420M"], "dwell": "long"}, "number of seconds"),
        ({"slices": ["tetra:420M"] * 65}, "at most 64"),
    ],
)
def test_station_keys_are_checked(raw, why):
    with pytest.raises(PlanError, match=why):
        check_station(raw)


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        ([], "expected a mapping"),
        ({"radio": ["a"]}, "unknown key radio"),
        ({"radios": ["b"]}, "unknown device 'b'"),
        ({"radios": "a"}, "list of device names"),
        ({"autostart": True}, "needs radios"),
        ({"autostart": "yes", "radios": ["a"]}, "true or false"),
        ({"bands": ["x"]}, "unknown band"),
        ({"dwell": 0.1}, "2.5 to 3600"),
    ],
)
def test_section_is_checked(raw, why):
    with pytest.raises(PlanError, match=why):
        parse_conf(raw, ["a"])


def test_section():
    conf = parse_conf({"radios": ["a", "a"], "bands": ["tetra-460"], "autostart": True}, ["a"])
    assert conf.radios == ("a",) and conf.autostart and conf.dwell == 10
    assert parse_conf(None, []).bands == parse_bands(None)
