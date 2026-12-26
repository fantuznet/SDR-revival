"""What the Doppler shift of a pass tells about the satellite (made-up measurements)."""

import json
import math
import random
from datetime import UTC, datetime, timedelta

import pytest
from helpers import orbit_elements

from sdrbox import satcatalog, satdoppler, satpass

pytest.importorskip("sgp4")

PLACE = satpass.Location(46.5, 7.0, 0)
EPOCH = datetime(2026, 12, 27, 16, 0, tzinfo=UTC)
FREQ = 436.925e6
OWN = satcatalog.Satellite("LASARSAT", 62391, (satcatalog.Downlink(FREQ, ("fsk", "cw")),))
CATALOG = satcatalog.Catalog((OWN,))


def elements(count: int = 400) -> list[dict]:
    """The expected satellite and many others in made-up orbits."""
    dice = random.Random(5)
    out = [orbit_elements("LASARSAT", 62391, 3, EPOCH)]
    for k in range(count):
        row = orbit_elements(f"MADE-UP {k}", 70000 + k, 3, EPOCH)
        row.update(
            MEAN_MOTION=dice.uniform(14.6, 15.5),
            INCLINATION=dice.choice([97.5, 97.8, 98.2, 51.6, 64.5, 82.5]),
            RA_OF_ASC_NODE=dice.uniform(0, 360),
            ARG_OF_PERICENTER=dice.uniform(0, 360),
            MEAN_ANOMALY=dice.uniform(0, 360),
            ECCENTRICITY=dice.uniform(0, 0.003),
        )
        out.append(row)
    return out


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    path = tmp_path_factory.mktemp("sky") / "sky.json"
    path.write_text(json.dumps(elements()))
    return satpass.ElementSource(file=path)


@pytest.fixture(scope="module")
def pass_(source):
    orbit = source.orbits(["LASARSAT"])["LASARSAT"]
    found = satpass.passes(orbit, PLACE, EPOCH, EPOCH + timedelta(days=3), 30)
    return found[0]


@pytest.fixture(scope="module")
def seconds(pass_):
    return (pass_.los - pass_.aos).total_seconds()


@pytest.fixture(scope="module")
def sky(source, pass_, seconds):
    doc = satdoppler.gather(source, CATALOG, PLACE, pass_.aos, seconds, OWN)
    return json.loads(json.dumps(doc))  # as it comes back from orbits.json


@pytest.fixture(scope="module")
def other(source, pass_, seconds, sky):
    """A satellite that was high enough for ten minutes, and nobody expected."""
    names = {c["name"] for c in sky["curves"]}
    middle = pass_.aos + timedelta(seconds=seconds / 2)
    ups = [
        o for o in source.group("any")
        if o.name in names and o.name != "LASARSAT" and o.elevation(PLACE, middle) > 25
    ]  # fmt: skip
    return ups[0]


class Sky:
    """The looks that `sdrdsp doppler` would give."""

    def __init__(self, pass_, seconds, seed=1):
        self.start, self.seconds, self.dice = pass_.aos, seconds, random.Random(seed)
        self.looks: list[list[float]] = []

    def signal(self, orbit, sent, every, begin=10.0, late=0.0, error=60.0):
        t = begin
        while t < self.seconds:
            when = self.start + timedelta(seconds=t)
            if orbit.elevation(PLACE, when) > 4:
                share = orbit.doppler(PLACE, when - timedelta(seconds=late))
                hz = sent * (1 + share) - FREQ + self.dice.gauss(0, error)
                self.looks.append([round(t, 2), round(hz, 1), error, 9.0, 8000])
            t += every
        return self

    def strays(self, count):
        for _ in range(count):
            t, hz = self.dice.uniform(0, self.seconds), self.dice.uniform(-6e4, 6e4)
            self.looks.append([round(t, 2), round(hz, 1), self.dice.uniform(50, 300), 6.0, 4000])
        return self

    def ground(self, hz):
        for t in range(5, int(self.seconds), 20):
            self.looks.append([float(t), hz + self.dice.gauss(0, 20), 30.0, 12.0, 500])
        return self

    def doc(self):
        return {"middle": FREQ, "seconds": self.seconds, "looks": sorted(self.looks)}


def test_the_expected_satellite_with_all_that_follows(source, pass_, seconds, sky):
    own = source.orbits(["LASARSAT"])["LASARSAT"]
    made = Sky(pass_, seconds).signal(own, FREQ + 700, 30, late=-1.5).strays(20)
    got = satdoppler.report(made.doc(), sky)
    (t,) = got["tracks"]
    assert t["satellite"] == "LASARSAT" and t["expected"] and t["sure"]
    assert t["offset_hz"] == pytest.approx(700, abs=60)
    assert t["ppm"] == pytest.approx(1.6, abs=0.15)
    assert t["early_s"] == pytest.approx(1.5, abs=3 * t["early_error_s"] + 0.05)
    assert t["every_s"] == 30
    nearest = min(
        own.distance(PLACE, pass_.aos + timedelta(seconds=s)) for s in range(int(seconds))
    )
    assert t["orbit_km"] == pytest.approx(nearest, abs=3)
    assert t["nearest_km"] == pytest.approx(nearest, abs=15)
    assert t["nearest_s"] == pytest.approx((pass_.max_at - pass_.aos).total_seconds() - 1.5, abs=8)
    assert 10e3 < t["moved_hz"] < 21e3
    # The curve that is drawn goes through what was measured.
    for look in t["looks"]:
        near = min(t["curve"], key=lambda c: abs(c[0] - look[0]))
        assert abs(near[1] - look[1]) < 900
    assert len(json.dumps(satdoppler.brief(got))) < 1500


def test_a_second_satellite_gets_its_name(source, pass_, seconds, sky, other):
    own = source.orbits(["LASARSAT"])["LASARSAT"]
    made = Sky(pass_, seconds, 3).signal(own, FREQ, 30).signal(other, FREQ - 31e3, 60, 25)
    got = satdoppler.report(made.strays(20).ground(20e3).doc(), sky)
    assert [t["satellite"] for t in got["tracks"]] == ["LASARSAT", other.name]
    second = got["tracks"][1]
    assert not second["expected"] and second["sure"] and second["every_s"] == 60
    assert second["freq"] == pytest.approx(FREQ - 31e3, abs=150)
    assert "offset_hz" not in second  # nobody knows where it should be
    assert got["compared"] == len(sky["curves"]) > 20 and got["known"] == 401


def test_one_that_no_list_has_is_said_to_be_unknown(source, pass_, seconds, sky, other):
    less = {**sky, "curves": [c for c in sky["curves"] if c["name"] != other.name]}
    made = Sky(pass_, seconds, 4).signal(other, FREQ - 20e3, 25).strays(10)
    (t,) = satdoppler.report(made.doc(), less)["tracks"]
    assert t["satellite"] is None
    assert t["freq"] == pytest.approx(FREQ - 20e3, abs=1500)
    near = min(
        range(int(seconds)), key=lambda s: other.distance(PLACE, pass_.aos + timedelta(seconds=s))
    )
    assert t["nearest_s"] == pytest.approx(near, abs=20)
    assert "none of those" in satdoppler.sentences(t)[0]


def test_the_frequency_tells_twins_apart(source, pass_, seconds, sky, other):
    """Two satellites of one launch: the same curve but for a second."""
    twin = next(c for c in sky["curves"] if c["name"] == other.name)
    twins = {**sky, "curves": [*sky["curves"], {**twin, "name": "TWIN", "norad": 99001}]}
    made = Sky(pass_, seconds, 5).signal(other, FREQ - 31e3, 40)
    (alone,) = satdoppler.report(made.doc(), twins)["tracks"]
    assert not alone["sure"] and "but also" in satdoppler.sentences(alone)[0]
    asked = []

    def lookup(norad):
        asked.append(norad)
        row = {"freq": round(FREQ - 31e3 + 400), "mode": "FSK", "description": "Mode U TLM"}
        return [row] if norad == 99001 else [{"freq": 145_900_000, "mode": "FM"}]

    (t,) = satdoppler.report(made.doc(), twins, lookup)["tracks"]
    assert set(asked) >= {99001, other.catnr} and len(asked) <= satdoppler.MAX_ASKED
    assert t["satellite"] == "TWIN" and t["sure"]
    assert t["sender"] == "Mode U TLM FSK" and t["offset_hz"] == pytest.approx(-400, abs=100)


def test_the_expected_satellite_is_doubted_only_for_a_reason(source, pass_, seconds, sky):
    mine = next(c for c in sky["curves"] if c["name"] == "LASARSAT")
    twins = {**sky, "curves": [*sky["curves"], {**mine, "name": "TWIN", "norad": 99001}]}
    own = source.orbits(["LASARSAT"])["LASARSAT"]
    made = Sky(pass_, seconds, 6).signal(own, FREQ + 200, 30).doc()
    for sends, sure in ((145.9e6, True), (FREQ + 1e3, False)):
        rows = [{"freq": sends, "mode": "FSK"}]
        (t,) = satdoppler.report(made, twins, lambda norad, rows=rows: rows)["tracks"]
        assert t["satellite"] == "LASARSAT" and t["sure"] is sure
        assert ("but also TWIN" in satdoppler.sentences(t)[0]) is not sure


def test_few_bursts_count_when_the_satellite_is_known_to_send_there(
    source, pass_, seconds, sky, other
):
    """Four or five bursts could be chance. Not at a frequency where one is known to send,
    also when observers note that it is really 3.5 kHz lower."""
    made = Sky(pass_, seconds, 2).signal(other, FREQ - 31e3, 150, 40).strays(80)
    assert satdoppler.report(made.doc(), sky)["tracks"] == []

    def lookup(norad):
        row = {"freq": round(FREQ - 27.5e3), "drift_hz": -3500, "mode": "FSK", "description": "TLM"}
        return [row] if norad == other.catnr else []

    (t,) = satdoppler.report(made.doc(), sky, lookup)["tracks"]
    assert t["satellite"] == other.name and t["sender"] == "TLM FSK" and t["moments"] <= 6
    assert abs(t["offset_hz"]) < 200


@pytest.mark.parametrize("seed", range(6))
def test_chance_makes_no_satellite(pass_, seconds, sky, seed):
    made = Sky(pass_, seconds, seed).strays(25).ground(-12e3).ground(100.0)
    assert satdoppler.report(made.doc(), sky)["tracks"] == []


def test_an_empty_recording(sky, seconds):
    got = satdoppler.report({"middle": FREQ, "seconds": seconds, "looks": []}, sky)
    assert got["tracks"] == [] and got["left"] == 0


def test_a_low_pass_does_not_pretend(source, sky):
    """When the curve hardly bends, the time and the frequency cannot both be told."""
    curve = satdoppler.Curve("FLAT", -60, 60, [1.2e-5 - 2e-8 * k for k in range(14)])
    looks = [
        satdoppler.Look(30.0 * k, FREQ * (1 + curve.at(30.0 * k)) + 500, 60, 9, 4000)
        for k in range(8)
    ]
    got = satdoppler.fit(looks, curve, FREQ, early=40)
    assert got is not None and got.early_error > 1.9
    assert satdoppler.closest(got, FREQ, 900) is None


@pytest.mark.parametrize(
    ("starts", "period"),
    [
        ([12 + 30 * k for k in range(9)], 30),
        ([12 + 30 * k for k in (0, 1, 3, 4, 6, 7)], 30),
        ([5, 17, 80, 95, 140, 210], None),
        ([1, 31, 61], None),
    ],
)
def test_how_often_a_beacon_sends(starts, period):
    looks = [satdoppler.Look(t + d, 0, 60, 9, 4000) for t in starts for d in (0, 0.5)]
    assert satdoppler.every(looks) == period


def test_curves_are_smooth_between_their_values():
    curve = satdoppler.Curve("A", -60, 5, [math.tanh(-(k * 5 - 260) / 60) for k in range(80)])
    for t in (0.0, 2.5, 101.3, 199.9, 244.0):
        assert curve.at(t) == pytest.approx(math.tanh(-(t + 60 - 260) / 60), abs=2e-4)
    assert curve.nearest() == pytest.approx(200, abs=0.1)
    assert curve.at(-500) == curve.share[0] and curve.at(9999) == curve.share[-1]
    for bad in (("A", 0, 0, [1, 2]), ("A", 0, 5, [1])):
        with pytest.raises(ValueError):
            satdoppler.Curve(*bad)


def note(satellite, ppm, early, radio="airspy", **more):
    track = {"satellite": satellite, "ppm": ppm, "early_s": early, "age_days": 1, "sure": True}
    name = f"recordings/x/20261227T160000Z_{radio}_436.9MHz_x.sigmf-meta"
    return {"recording": name, "doppler": [{**track, **more}]}


def test_what_several_satellites_say_about_the_radio():
    notes = [
        note("A", 1.4, 0.8),
        note("A", 1.6, 0.8),
        note("B", 2.1, 0.7),
        note("C", 0.9, 0.9),
        note("D", 30.0, 0.8, sure=False),
        note("E", 1.0, 0.0, radio="rtl"),
        {"recording": "recordings/old.sigmf-meta"},
    ]
    airspy, rtl = satdoppler.across(notes)
    assert airspy["radio"] == "airspy" and airspy["satellites"] == 3 and airspy["passes"] == 4
    assert airspy["ppm"] == 1.5 and 0.1 < airspy["ppm_error"] < 1
    assert airspy["early_s"] == 0.8 and "ppm" not in rtl
    assert "+1.5" in satdoppler.radio_words(airspy)
    assert "0.8 s early" in satdoppler.radio_words(airspy)
    assert "from 3 satellites on" in satdoppler.radio_words(rtl)
    assert satdoppler.across([]) == []


def test_the_list_of_all_satellites_is_asked_for_twice_a_day(tmp_path):
    calls = []

    def fetch(url):
        calls.append(url)
        return json.dumps([*elements(5), {"OBJECT_NAME": "BROKEN"}])

    source = satpass.ElementSource(cache_dir=tmp_path, fetch=fetch)
    assert len(source.group("satnogs")) == 6 and len(source.group("satnogs")) == 6
    assert len(calls) == 1 and "GROUP=satnogs" in calls[0] and "FORMAT=JSON" in calls[0]
    broken = satpass.ElementSource(fetch=lambda url: "No GP data found")
    assert broken.group("satnogs") == [] and broken.errors


def test_satnogs_is_asked_by_number_and_may_be_silent(monkeypatch):
    from sdrbox import hamdownlinks

    def answer(self, norad):
        if norad == 1:
            raise LookupError("no")
        return {"downlinks": [{"freq": 437e6, "mode": "FM", "description": ""}]}

    monkeypatch.setattr(hamdownlinks.Catalogue, "lookup", answer)
    rests = []
    lookup = satdoppler.transmitters(rests.append)
    assert lookup(1) == [] and lookup(2)[0]["freq"] == 437e6
    assert len(rests) == 2 and min(rests) >= hamdownlinks.COOLDOWN
