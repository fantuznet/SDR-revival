"""What several passes tell about a satellite (made-up orbits and measurements)."""

import io
import json
import math
import random
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from helpers import orbit_elements
from test_satdoppler import CATALOG, EPOCH, FREQ, OWN, PLACE, Sky

from sdrbox import satdoppler, satorbit, satpass, satpictures

pytest.importorskip("sgp4")


def orbit_of(**more):
    return satpass.Orbit.from_omm({**orbit_elements("LASARSAT", 62391, 3, EPOCH), **more})


TRUE = orbit_of()


def passes(true, days=2.0, least=20, error=60.0, every=12, seed=1, late=0.0):
    """What the box measures when the satellite flies along `true`."""
    dice = random.Random(seed)
    out = []
    for p in satpass.passes(true, PLACE, EPOCH, EPOCH + timedelta(days=days), least):
        sent = FREQ + dice.uniform(-300, 300)  # its transmitter drifts from pass to pass
        looks = []
        for s in range(0, int((p.los - p.aos).total_seconds()), every):
            when = p.aos + timedelta(seconds=s)
            if true.elevation(PLACE, when) > 5:
                hz = sent * (1 + true.doppler(PLACE, when)) + dice.gauss(0, error)
                looks.append((float(s), hz, error))
        out.append(satorbit.Seen(p.aos + timedelta(seconds=late), looks))
    return out


def far(a, b, when):
    return math.dist(a.teme(when), b.teme(when))


def test_a_poor_orbit_gets_better_from_the_passes():
    # As after a launch: 15 s wrong at first, 10 s more each day, and a plane that is off.
    n = TRUE.satrec.no_kozai
    poor = satorbit.moved(TRUE, (-15 * n / 60, -10 * n / 60 / 1440, 0.0004, -0.0015))
    seen = passes(TRUE)
    assert len(seen) >= 4
    got = satorbit.correct(poor, PLACE, seen)
    last = seen[-1].began
    assert far(poor, TRUE, last) > 200 and far(got.orbit, TRUE, last) < 30
    assert far(got.orbit, TRUE, last + timedelta(days=1)) < 40 < far(poor, TRUE, last)
    assert got.before_hz > 500 and got.after_hz == pytest.approx(60, abs=15)
    late = 15 + 10 * TRUE.age_days(last)
    assert got.ahead_s == pytest.approx(late, abs=1.5) and got.ahead_error_s < 1
    assert got.better and abs(got.told_after_s) < 1.5 < 15 < abs(got.told_before_s)
    text = " ".join(satorbit.words(got))
    assert "ahead of its published orbit" in text and "keep it" not in text
    # The lines that come out are the same orbit.
    name, one, two = satorbit.tle(got.orbit).splitlines()
    again = satpass.Orbit.from_tle(name, one, two)
    assert again.catnr == 62391 and far(again, got.orbit, last) < 1


def test_a_good_orbit_is_left_alone():
    got = satorbit.correct(TRUE, PLACE, passes(TRUE, seed=3))
    assert not got.better and abs(got.ahead_s) < 3 * got.ahead_error_s + 0.3
    assert "keep it" in satorbit.words(got)[-1]


def test_two_passes_are_too_few():
    with pytest.raises(satorbit.NotEnough, match="it needs 3"):
        satorbit.correct(TRUE, PLACE, passes(TRUE)[:2])
    with pytest.raises(satorbit.NotEnough):
        satorbit.correct(TRUE, PLACE, [])


def test_solving():
    x, inverse = satorbit._solve([[0.0, 2.0], [4.0, 1.0]], [2.0, 5.0])
    assert x == [1.0, 1.0] and inverse[0][0] == pytest.approx(-0.125)
    with pytest.raises(satorbit.NotEnough):
        satorbit._solve([[1.0, 2.0], [2.0, 4.0]], [1.0, 2.0])


# --------------------------------------------------------------------------- it turns


def signal(period, half, seconds=420, noise=1.0, seed=1, gaps=0.2):
    dice = random.Random(seed)
    out = []
    for t in range(seconds):
        if dice.random() < gaps:
            continue
        slow = 12 - 6 * ((t - seconds / 2) / seconds * 2) ** 2  # nearer in the middle
        up = half * math.cos(math.tau * t / period) if period else 0.0
        out.append(satdoppler.Look(t + 0.5, 0.0, 30.0, slow + up + dice.gauss(0, noise), 500))
    return out


@pytest.mark.parametrize("period", [7.3, 23.0, 61.0])
def test_how_fast_a_satellite_turns(period):
    turn, half = satorbit.turning(signal(period, 3.0))
    assert turn == pytest.approx(period, rel=0.03) and half == pytest.approx(3.0, abs=0.4)


def test_a_steady_signal_does_not_turn():
    assert [satorbit.turning(signal(None, 0, seed=s)) for s in range(25)] == [None] * 25
    assert satorbit.turning(signal(20.0, 3.0, seconds=80)) is None  # too short to say
    # One fade in one half of the pass is no turning.
    fade = [
        satdoppler.Look(p.t, 0.0, 30.0, p.db - (6 if 100 < p.t < 130 else 0), 500)
        for p in signal(None, 0)
    ]
    assert satorbit.turning(fade) is None
    assert satorbit.turning([]) is None


# ----------------------------------------------------------------------- over the weeks


def note(day, hz, sunlit=1.0, name="A", **more):
    t = {"satellite": name, "sure": True, "offset_hz": hz, "ppm": hz / 437, "sunlit": sunlit}
    at = EPOCH + timedelta(days=day)
    return {"time": at.isoformat(), "doppler": [{**t, **more}]}


def test_the_frequency_over_the_weeks():
    drifts = [note(d, 100 + 10 * d + (d % 2) * 8) for d in range(0, 29, 2)]
    [row] = satorbit.weeks(reversed(drifts))
    assert row["satellite"] == "A" and len(row["points"]) == 15
    assert "by +70 Hz a week" in row["said"]
    [row] = satorbit.weeks([note(d, 100 + (-1) ** d * 15) for d in range(20)])
    assert "steady" in row["said"]
    both = [note(d, 200 if d % 2 else 80, float(d % 2)) for d in range(8)]
    assert "+120 Hz in the sun against the shadow" in satorbit.weeks(both)[0]["said"]
    unsure = [note(1, 5, sure=False), {"time": "x"}, note(2, 7, name="B", sunlit=None)]
    assert [r["said"] for r in satorbit.weeks(unsure)] == ["1 pass, +7 Hz from its frequency"]


# -------------------------------------------------------------------- weather satellites


def test_the_middle_of_a_wide_signal_checks_the_radios_clock():
    p = satpass.passes(TRUE, PLACE, EPOCH, EPOCH + timedelta(days=1), 25)[0]
    sent, middle = 137.9e6 + 210, 137.9e6 - 3000
    track = []
    for s in range(60, int((p.los - p.aos).total_seconds()) - 60):
        share = TRUE.doppler(PLACE, p.aos + timedelta(seconds=s + 2.0))
        track.append([s, sent * (1 + share) - middle + random.Random(s).gauss(0, 6)])
    followed = {"centre": middle, "track": track}
    row = satorbit.carrier(followed, TRUE, PLACE, p.aos, 137.9e6)
    assert row["offset_hz"] == pytest.approx(210, abs=5) and row["ppm"] == pytest.approx(
        1.5, abs=0.1
    )
    assert row["early_s"] == pytest.approx(2.0, abs=0.3) and 0 <= row["sunlit"] <= 1
    # So it counts among the satellites that say how far off the radio is.
    n = {"recording": "x/20261227T160000Z_airspy_137.9MHz_meteor.sigmf-meta", "doppler": [row]}
    assert satdoppler.across([n])[0]["satellites"] == 1
    assert "+1.5 ppm" in " ".join(satdoppler.sentences(row))
    assert satorbit.carrier({"centre": middle, "track": track[:3]}, TRUE, PLACE, p.aos, 1e8) is None
    level = {"centre": middle, "track": [[s, 100.0 * (s % 7)] for s in range(300)]}
    assert satorbit.carrier(level, TRUE, PLACE, p.aos, 137.9e6) is None


def test_a_weather_pass_keeps_its_curve(tmp_path):
    d = satpictures.Decoder(tmp_path)
    how = satpictures.Decode(pipeline="meteor_m2-x_lrpt", freq=None)
    asked = []
    d.carrier = lambda *a: asked.append(a) or {"satellite": "METEOR-M2-4", "ppm": 1.0}
    n = {"id": "x", "satellite": "METEOR-M2-4"}
    followed = {"centre": 137_897_000.0, "track": [[1, 2]]}
    assert d._carrier(n, {"followed": followed}, EPOCH, how) == [
        {"satellite": "METEOR-M2-4", "ppm": 1.0}
    ]
    assert asked[0][3] == 137_900_000
    kept = {**n, "doppler": [{"ppm": 2.0}]}
    assert d._carrier(kept, {"followed": {"before": True}}, EPOCH, how) == [{"ppm": 2.0}]
    assert d._carrier(kept, {}, EPOCH, how) == [{"ppm": 2.0}]

    def broken(*a):
        raise satpass.SatError("no internet")

    d.carrier = broken
    assert d._carrier(n, {"followed": followed}, EPOCH, how) == []


# -------------------------------------------------------------- those that nobody knows


class Lists:
    """CelesTrak with a list of what was launched lately."""

    def __init__(self, known, new):
        self.errors = []
        self.lists = {satdoppler.GROUP: known, satdoppler.NEW: new}

    def group(self, name):
        return self.lists[name]

    def orbits(self, names):
        return {}


def test_a_signal_without_an_orbit_is_looked_for_among_the_new_ones():
    new = orbit_of(OBJECT_NAME="OBJECT C", NORAD_CAT_ID=99100)
    crowd = [orbit_of(OBJECT_NAME=f"STARLINK-{k}", NORAD_CAT_ID=99200 + k) for k in range(3)]
    p = satpass.passes(new, PLACE, EPOCH, EPOCH + timedelta(days=2), 35)[0]
    seconds = (p.los - p.aos).total_seconds()
    made = Sky(p, seconds).signal(new, FREQ - 20e3, 20)
    doc = satdoppler.gather(Lists([], [new, *crowd]), CATALOG, PLACE, p.aos, seconds, OWN)
    assert [c["name"] for c in doc["new"]] == ["OBJECT C"] and doc["curves"] == []
    [t] = satdoppler.report(made.doc(), json.loads(json.dumps(doc)))["tracks"]
    assert t["satellite"] == "OBJECT C" and t["new"] and not t["expected"]
    assert any("last 30 days" in s for s in satdoppler.sentences(t))
    # Not among them either: when it may come again.
    [t] = satdoppler.report(made.doc(), {**doc, "new": []})["tracks"]
    assert t["satellite"] is None and t["again_s"] - t["nearest_s"] == pytest.approx(5700, abs=400)
    assert any("one round later" in s for s in satdoppler.sentences(t))


# -------------------------------------------------------------------------- the command


def test_the_command(tmp_path, monkeypatch):
    n = TRUE.satrec.no_kozai
    poor = satorbit.moved(TRUE, (-15 * n / 60, 0.0, 0.0, 0.0))
    (tmp_path / "poor.tle").write_text(satorbit.tle(poor))
    conf = tmp_path / "stations.yaml"
    conf.write_text("devices: {}\nstations: {}\nlocation: {lat: 46.5, lon: 7.0, alt: 0}\n")
    data = tmp_path / "data"
    seen = passes(TRUE)
    away = passes(TRUE, seed=9)[0]  # one that was heard from another place

    def keep(k, p, place):
        folder = data / satpictures.FOLDER / f"{p.began:%Y%m%dT%H%M%SZ}_{k}"
        (folder / "signals").mkdir(parents=True)
        brief = {"satellite": "LASARSAT", "sure": True, "offset_hz": 100, "ppm": 0.2}
        (folder / "pass.json").write_text(json.dumps({
            "id": folder.name, "satellite": "LASARSAT", "time": p.began.isoformat(),
            "kind": "signals", "state": "done", "pictures": [], "doppler": [brief]}))  # fmt: skip
        track = {"satellite": "LASARSAT", "sure": True,
                 "looks": [[t, hz - FREQ, e, 9.0] for t, hz, e in p.looks]}  # fmt: skip
        (folder / "signals" / "doppler.json").write_text(
            json.dumps({"middle": FREQ, "tracks": [track]}))  # fmt: skip
        (folder / "orbits.json").write_text(json.dumps({"place": place}))

    for k, p in enumerate(seen):
        keep(k, p, [46.5, 7.0, 0])
    keep("away", away, [47.5, 7.0, 0])

    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return (EPOCH + timedelta(days=3)).astimezone(tz or UTC)

    monkeypatch.setattr(satpictures, "datetime", Now)

    def run(what, **more):
        out = io.StringIO()
        args = SimpleNamespace(config=conf, data=data, satellite=what, out=None,
                               tle_file=tmp_path / "poor.tle", **more)  # fmt: skip
        return satpictures.cmd_orbit(args, out), out.getvalue()

    code, text = run("LASARSAT")
    assert code == 0, text
    assert f"{len(seen)} passes" in text and "\n1 62391U" in text
    code, text = run("NOBODY")
    assert code == 2 and "NOBODY" in text
