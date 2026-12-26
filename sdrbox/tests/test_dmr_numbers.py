"""Which frequency is behind a DMR channel number: every source, and which one wins."""

import bisect
import random

import pytest

from sdrbox import dmr_heard, dmr_numbers, monitors, netplan

NET = ("small", 31)
FIVE, SIX, SEVEN = ({"model": "small", "net": 31, "site": s} for s in (5, 6, 7))
CONTROL = 439_100_000


def row(hz, system=FIVE, control=False, last=1.0, **more):
    """One merged channel, as dmr_heard keeps it."""
    ch = {
        "frequency_hz": hz, "level_db": 20.0, "type": "tier3", "colour_code": 3, "system": system,
        "control_channel": control, "makers": [], "encryption": None, "slots": [], **more,
    }  # fmt: skip
    return dmr_heard._sighting(ch, last, "one")


def near(site, channel):
    return {**site, "channel": channel, "online": True}


def found(*rows, given=None):
    return dmr_numbers.places(list(rows), given)[NET]


def test_a_neighbour_that_is_heard_gives_its_number_away():
    five = row(CONTROL, control=True, neighbours=[near(SIX, 44), near(SEVEN, 45)])
    got = found(five, row(458_900_300, SIX, control=True), row(458_000_000, SIX))
    assert got.places == {44: {"frequency_hz": 458_900_300, "by": ["neighbour"]}}
    assert got.hz(44) == 458_900_300 and got.hz(45) is None and got.hz(None) is None
    assert got.view() == {"named": 2, "placed": 1, "rule": None, "disputed": []}
    # Two control channels at that site: nobody can say which one is meant.
    two = row(458_925_000, SIX, control=True)
    assert not found(five, row(458_900_300, SIX, control=True), two).places


def test_a_site_names_its_own_control_channel():
    own = [{"channel": 12, "colour_code": 3, "active": True}]
    assert found(row(CONTROL, control=True, own_control_channels=own)).hz(12) == CONTROL
    gone = {"channel": 13, "colour_code": 3, "active": False}
    assert found(row(CONTROL, control=True, own_control_channels=[*own, gone])).hz(13) is None
    # Another colour code, or two in use, or a second control channel heard: not certain.
    other = [{"channel": 12, "colour_code": 7, "active": True}]
    assert not found(row(CONTROL, control=True, own_control_channels=other)).places
    both = [*own, {**gone, "active": True}]
    assert not found(row(CONTROL, control=True, own_control_channels=both)).places
    second = row(CONTROL + 50_000, control=True)
    assert not found(row(CONTROL, control=True, own_control_channels=own), second).places


def test_the_surer_source_wins_and_a_contradiction_is_told():
    plan = [{"channel": 44, "frequency_hz": 458_912_500}]
    five = row(CONTROL, control=True, neighbours=[near(SIX, 44)], channel_plan=plan)
    six = row(458_912_800, SIX, control=True)
    got = found(five, six)  # the neighbour is where the plan says
    assert got.places[44] == {"frequency_hz": 458_912_500, "by": ["plan", "neighbour"]}
    assert not got.disputed
    got = found(five, row(458_950_000, SIX, control=True))
    assert got.hz(44) == 458_912_500
    assert got.view()["disputed"] == [{"channel": 44, "hz": [458_912_500, 458_950_000]}]
    # Your own list comes before what the box works out by itself.
    got = found(
        row(CONTROL, control=True, neighbours=[near(SIX, 44)]), six, given={NET: {44: 458_000_000}}
    )
    assert got.hz(44) == 458_000_000 and got.places[44]["by"] == ["given"]
    # Two sites that name different numbers for one neighbour are both right or both wrong.
    seven = row(457_000_000, SEVEN, control=True, neighbours=[near(SIX, 46)])
    assert found(five, six, seven).hz(46) == 458_912_800
    # One number for two neighbours cannot be.
    odd = row(CONTROL, control=True, neighbours=[near(SIX, 44), near(SEVEN, 44)])
    got = found(odd, six, row(457_000_000, SEVEN, control=True))
    assert got.hz(44) is None and got.disputed[44] == [457_000_000, 458_912_800]


def test_numbers_on_one_grid_give_the_others():
    plan = [{"channel": n, "frequency_hz": 450_000_000 + 12_500 * n} for n in (100, 101, 260)]
    granted = [{"channel": 300, "times": 4}, {"channel": 2000, "times": 1}]
    got = found(row(CONTROL, control=True, channel_plan=plan, granted=granted))
    assert got.rule == {"base_hz": 450_000_000, "step_hz": 12_500, "fits": 3, "of": 3}
    assert got.places[300] == {"frequency_hz": 453_750_000, "by": ["rule"]}
    assert got.hz(2000) is None  # 20 MHz from everything known
    # Two are no grid, and neither are three that a table was filled with by hand.
    assert found(row(CONTROL, control=True, channel_plan=plan[1:], granted=granted)).rule is None
    odd = [{"channel": n, "frequency_hz": hz} for n, hz in
           ((11, 451_112_500), (12, 455_287_500), (13, 452_962_500), (21, 458_037_500))]  # fmt: skip
    assert found(row(CONTROL, control=True, channel_plan=odd, granted=granted)).rule is None
    # Measured frequencies are a little off, and one site may use another base.
    rough = {n: 450_006_250 + 12_500 * n + d for n, d in ((3, 400), (8, -700), (40, 900), (77, 0))}
    rule = dmr_numbers._rule({**rough, 90: 460_000_000})
    assert rule == {"base_hz": 450_006_250, "step_hz": 12_500, "fits": 4, "of": 5}


def test_your_own_list_in_the_stations_file():
    raw = {"31 (small)": {206: "438.2125M", 44: 458.9e6}, "7 ( tiny )": {1: "440M"}}
    assert dmr_numbers.parse_plans(raw) == {
        NET: {206: 438_212_500, 44: 458_900_000}, ("tiny", 7): {1: 440_000_000},
    }  # fmt: skip
    conf = netplan.parse_conf({"plans": raw, "follow": False}, [])
    assert conf.plans[NET][206] == 438_212_500 and conf.follow is False
    assert netplan.parse_conf(None, []).follow is True
    for bad, why in (
        ([1], "mapping"),
        ({"31": {1: "440M"}}, "as the panel does"),
        ({"31 (medium)": {1: "440M"}}, "as the panel does"),
        ({"31 (small)": ["440M"]}, "channel numbers"),
        ({"31 (small)": {0: "440M"}}, "1 to 4094"),
        ({"31 (small)": {True: "440M"}}, "1 to 4094"),
        ({"31 (small)": {1: "lots"}}, "bad frequency"),
        ({"31 (small)": {1: "2.4G"}}, "30 MHz"),
    ):
        with pytest.raises(netplan.PlanError, match=why):
            netplan.parse_conf({"plans": bad}, [])
    with pytest.raises(netplan.PlanError, match="follow is true or false"):
        netplan.parse_conf({"follow": "yes"}, [])

    class Config:
        sections = {"netwatch": {"plans": raw}}  # noqa: RUF012

    assert netplan.given_plans(Config())[NET][44] == 458_900_000
    Config.sections = {"netwatch": {"plans": [1]}}
    assert netplan.given_plans(Config()) == {} == netplan.given_plans(None)


# --- calls that begin when a number is handed out ---------------------------


def carrier(k):
    return 438_000_000 + 25_000 * k


def _site(seed, seconds, carriers, gap_s, short=False):
    """Grants [(time, number, slot)] and the calls [(from, to)] of each carrier and slot.
    Carrier k has the number 200 + k. A call has turns with pauses, and is announced again."""
    rng = random.Random(seed)
    grants, use = [], {(k, s): [] for k in range(carriers) for s in (1, 2)}
    free = dict.fromkeys(use, 0.0)
    t = 0.0
    while (t := t + rng.expovariate(1 / gap_s)) < seconds:
        if not (idle := [key for key, since in free.items() if since < t]):
            continue
        key = rng.choice(idle)
        at = t + rng.uniform(0.1, 0.5)
        told = [t, t + 0.06]
        for _ in range(1 if short else rng.randint(1, 4)):
            end = at + (rng.uniform(0.3, 2) if short else rng.uniform(1.5, 8))
            use[key].append((at, end))
            at = end + rng.uniform(0.6, 4)
        while not short and told[-1] + 3 < end:
            told.append(told[-1] + rng.uniform(1, 3))
        free[key] = end + 3
        grants += [(when, 200 + key[0], key[1]) for when in told]
    return sorted(grants), use


class _Job:
    """Prints like `sdrdsp netwatch`: a block with calls or grants, or one every 30 seconds."""

    def __init__(self, timing, station, freq, rate):
        self.timing, self.station, self.freq, self.rate = timing, station, freq, rate
        self.silent, self.last = [], -99.0

    def block(self, end, channels, t):
        busy = any(c.get("grant_times") or any(s["in_use"] for s in c["slots"]) for c in channels)
        if not busy and t - self.last < 30:
            self.silent.append(end)
            return
        silent = [[e - 2.5 - end, e - end] for e in self.silent]
        event = {"t": end, "seconds": 2.5, "rate": self.rate, "freq": self.freq,
                 "watch": {"blocks": len(silent) + 1, "silent": silent}}  # fmt: skip
        self.timing.note(event, {"channels": channels}, self.station, end)
        self.silent, self.last = [], t


def _matches(grants, use, seconds, visible, roams=False, lost=0.1, seed=1):
    """What an hour of blocks says about each carrier, as the store's reader works it out."""
    rng, timing = random.Random(seed), dmr_numbers.Timing()
    times = [g[0] for g in grants]
    one = _Job(timing, "one", 438.5e6, 4e6)
    stays, visits = _Job(timing, "stays", CONTROL, 200e3), _Job(timing, "visits", 438.2e6, 1.2e6)
    for k in range(int(seconds / 2.5)):
        a, b = 2.5 * k, 2.5 * k + 2.5
        told = grants[bisect.bisect_left(times, a) : bisect.bisect_left(times, b)]
        told = [[round(t - a, 2), n, s] for t, n, s in told if rng.random() > lost]
        control = {"frequency_hz": CONTROL, "system": FIVE, "control_channel": True,
                   "slots": [], "grant_times": told}  # fmt: skip
        traffic = [
            {"frequency_hz": carrier(c) + rng.randint(-300, 300), "system": FIVE,
             "control_channel": False,
             "slots": [{"slot": str(s), "in_use": [[max(0, x - a), min(2.5, y - a)]
                                                   for x, y in use[c, s] if y > a and x < b]}
                       for s in (1, 2)]}
            for c in visible
        ]  # fmt: skip
        if not roams:
            one.block(b, [control, *traffic], b)
            continue
        stays.block(b, [control], b)
        if a % 60 < 10:  # another radio comes by for ten seconds a minute, its clock a bit late
            visits.block(b + 0.08, traffic, b)
    rows = [row(carrier(c)) for c in visible]
    timing.finish(rows)
    return [r["matches"] for r in rows]


@pytest.mark.parametrize(
    ("hours", "gap_s", "short", "roams", "lost"),
    [(1, 60, False, False, 0.1), (1, 6, False, False, 0.1), (1, 1, True, False, 0.0),
     (1, 15, False, False, 0.5), (3, 15, False, True, 0.1)],
)  # fmt: skip
def test_calls_show_which_carrier_a_number_is(hours, gap_s, short, roams, lost):
    grants, use = _site(7, hours * 3600, 4, gap_s, short)
    got = _matches(grants, use, hours * 3600, [0, 2, 3], roams, lost)
    assert [dmr_numbers.by_timing(m)[0] for m in got] == [200, 202, 203]
    _, explained, calls = dmr_numbers.by_timing(got[0])
    assert calls >= dmr_numbers.MIN_CALLS and 0.3 * calls <= explained <= calls


@pytest.mark.parametrize("seed", range(4))
def test_no_number_is_guessed_when_the_right_one_was_never_read(seed):
    """The other numbers are handed out now and then as well, also just before a call here."""
    grants, use = _site(seed, 3 * 3600, 4, 4 + 6 * seed)
    grants = [g for g in grants if g[1] < 202]
    got = _matches(grants, use, 3 * 3600, [2, 3], seed=seed)
    assert [dmr_numbers.by_timing(m) for m in got] == [None, None]


def test_a_carrier_that_is_always_busy_or_a_number_always_handed_out_says_nothing():
    always = [(t / 2, 200, 1) for t in range(7200)]
    use = {(0, 1): [(0.0, 3600.0)], (0, 2): []}
    (got,) = _matches(always, use, 3600, [0])
    assert 0 not in got and dmr_numbers.by_timing(got) is None
    use = {(0, 1): [(10.0 * k + 1.1, 10.0 * k + 5) for k in range(360)], (0, 2): []}
    (got,) = _matches(always, use, 3600, [0], lost=0.0)
    assert got[0][0] > 50 and dmr_numbers.by_timing(got) is None  # by chance it is always so
    assert dmr_numbers.by_timing({}) is None and dmr_numbers.by_timing({0: [9]}) is None


def test_a_carrier_has_one_number():
    """Timing does not give a second one to a carrier whose number is known."""
    sure = {0: [40], 77: [38, 90.0, 40, 40]}
    five = row(CONTROL, control=True, channel_plan=[{"channel": 206, "frequency_hz": carrier(1)}])
    timed, other = row(carrier(1)), row(carrier(5))
    timed["matches"], other["matches"] = sure, {0: [40], 78: [30, 60.0, 30, 28], 79: [2, 1.0, 9, 4]}
    got = found(five, timed, other)
    assert got.hz(77) is None
    assert got.places[78] == {"frequency_hz": carrier(5), "by": ["timing"], "calls": [30, 40]}
    # Handed out, and most times nothing followed there: another carrier's number.
    other["matches"] = {0: [40], 78: [30, 60.0, 30, 12]}
    assert found(five, other).hz(78) is None


def test_counts_of_several_hours_add_up():
    a, b = {0: [3], 206: [2, 5.0, 4, 4]}, {0: [4], 206: [3, 6.5, 4, 3], 44: [1, -1.0, 2, 0]}
    assert dmr_numbers.merge_matches(a, b) == {0: [7], 206: [5, 11.5, 8, 7], 44: [1, -1.0, 2, 0]}
    assert a[0] == [3]  # finished hours stay as they are
    assert dmr_numbers.by_timing(dmr_numbers.merge_matches(a, b)) == (206, 5, 7)


def test_spans():
    s = dmr_numbers.Spans([(5, 6), (0, 1), (1.05, 2)], join=0.1)
    assert s.spans == [(0, 2), (5, 6)] and s.length() == 3
    assert s.holds(0.5, 1.9) and not s.holds(1.5, 5.5) and not s.holds(-1, 0.5)
    assert s.touches(2, 3) and s.touches(4, 5) and not s.touches(3, 4) and not s.touches(-2, -1)


def test_the_store_reader_compares_blocks(tmp_path):
    """From stored lines of two radios to a number with a frequency."""
    from sdrbox.store import Store

    store, now = Store(tmp_path / "messages.db"), 1_800_000_000.0
    grants, use = _site(3, 1800, 2, 8)
    base = now - 5000
    for k in range(720):
        a, b = 2.5 * k, 2.5 * k + 2.5
        told = [[round(t - a, 2), n, s] for t, n, s in grants if a <= t < b]
        slots = [
            {"slot": str(s), "voice_bursts": 1, "data_bursts": 0, "encryption": None,
             "in_use": [[max(0, x - a), min(2.5, y - a)] for x, y in use[0, s] if y > a and x < b]}
            for s in (1, 2)
        ]  # fmt: skip
        common = {"level_db": 20, "type": "tier3", "colour_code": 3, "system": FIVE, "makers": [],
                  "encryption": None}  # fmt: skip
        channels = [
            {**common, "frequency_hz": CONTROL, "control_channel": True, "grant_times": told,
             "granted": [{"channel": n, "times": 1} for n in {g[1] for g in told}], "slots": []},
            {**common, "frequency_hz": carrier(0), "control_channel": False, "slots": slots},
        ]  # fmt: skip
        for station, ch, hz in (("a", channels[0], CONTROL), ("b", channels[1], carrier(0))):
            line = {"event": "invent", "name": "dmr", "t": base + b, "freq": hz, "rate": 1e6,
                    "seconds": 2.5, "result": {"channels": [ch]}}  # fmt: skip
            store.add(station, line, base + b)
    reader = dmr_heard.Heard()
    raw = reader.raw(store, 2, now)
    got = dmr_numbers.places(raw["rows"])[NET]
    assert got.hz(200) == carrier(0) and got.places[200]["by"] == ["timing"]
    assert got.hz(201) is None and 201 in got.asked
    assert not raw["capped"] and {s["seconds"] for s in raw["seen"]} == {1800.0}
    shown = reader.read(store, 2, now)
    assert all("matches" not in ch and "own" not in ch for ch in shown["channels"])
    # The hours the history reads are the ones the panels have read.
    hour = int((now - 3700) // monitors.HOUR_S)
    assert reader.hour(store, hour)["rows"] is reader._done[hour]["rows"]
    store.close()
