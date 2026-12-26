"""sdrdsp steady: the noise, the carriers that never stop, and where they come from.

All signals here are made up. The strengths and the 67 ppm are those of a real case
(issue 413): a 10 MHz clock heard at 1089.93 MHz by a stick with a cheap crystal.
"""

import json
import types

import numpy as np
import pytest

from sdrdsp import steady
from sdrdsp.__main__ import main

RATE = 2.4e6
SIGMA2 = 2e-5  # power of the noise


@pytest.fixture(autouse=True)
def short(monkeypatch):
    """A quarter of the length: the same bins, fewer of them averaged."""
    monkeypatch.setattr(steady, "SAMPLES", steady.SIZE * steady.LOOKS * 2)
    monkeypatch.setattr(steady, "COMB_SAMPLES", steady.SIZE * steady.COMB_LOOKS * 2)


def air(tones=(), own=(), keyed=(), sigma2=SIGMA2, clip=None):
    """A radio: `tones` on the air (Hz, power), `own` at a place of its band, `keyed` on and off."""

    def grab(tuned, count):
        rng = np.random.default_rng(int(tuned) % 9973)
        x = rng.normal(0, np.sqrt(sigma2 / 2), (count, 2)).astype(np.float32).view(np.complex64)
        x = x[:, 0].copy()
        t = np.arange(count) / RATE
        for offset, power, on in (
            *((f - tuned, p, 1.0) for f, p in tones),
            *((f, p, 1.0) for f, p in own),
            *((f - tuned, p, np.sin(2 * np.pi * 9 * t) > 0) for f, p in keyed),
        ):
            if abs(offset) < RATE / 2:
                x += (np.sqrt(power) * on * np.exp(2j * np.pi * offset * t)).astype(np.complex64)
        if clip:
            x = np.clip(x.real, -clip, clip) + 1j * np.clip(x.imag, -clip, clip)
        return x

    return grab


def test_the_noise_is_measured_per_hertz_and_a_line_by_its_share():
    row = steady.measure(air([(1089.93e6, SIGMA2)]), 1090e6, RATE)
    assert row["floor_dbfs_hz"] == pytest.approx(10 * np.log10(SIGMA2 / RATE), abs=0.3)
    (line,) = row["carriers"]
    assert line["freq"] == pytest.approx(1089.93e6, abs=5) and line["from"] == "outside"
    assert line["noise_pct"] == pytest.approx(100, abs=8)  # as strong as all the noise
    # Next to the noise of 12.5 kHz it stands 10 log(2.4 M / 12.5 k) higher.
    assert line["channel_db"] == pytest.approx(22.8, abs=0.5)
    assert row["span"][0] < 1089e6 < 1090e6 < row["span"][1] and row["clip_pct"] == 0


def test_one_percent_of_the_noise_is_found_and_plain_noise_gives_nothing():
    (line,) = steady.measure(air([(145.2e6, 0.01 * SIGMA2)]), 145e6, RATE)["carriers"]
    assert line["noise_pct"] == pytest.approx(1, abs=0.2)
    assert steady.measure(air(), 145e6, RATE)["carriers"] == []


def test_the_radios_own_line_moves_along_and_a_mirrored_one_is_its_work_too():
    row = steady.measure(air([(145.1e6, 1e-6)], own=[(300e3, 1e-6)]), 145e6, RATE)
    assert {(round(c["freq"] / 1e3), c["from"]) for c in row["carriers"]} == {
        (145100, "outside"), (145060, "radio"),
    }  # fmt: skip
    first = [{"offset": -100e3, "power": 1.0}]
    mirrored = [{"offset": -100e3 + 89e3, "power": 1.0}]
    assert steady.compare(first, mirrored, 89e3, RATE)[0]["from"] == "radio"
    assert steady.compare(first, [{"offset": 5e3, "power": 1.0}], 89e3, RATE) == []


def test_what_comes_and_goes_is_no_steady_carrier():
    # Off for 55 ms at a time: some of the looks do not hold it.
    row = steady.measure(air(keyed=[(145.1e6, 1e-6)]), 145e6, RATE)
    assert all(abs(c["freq"] - 145.1e6) > 1e3 or c["noise_pct"] < 6 for c in row["carriers"])
    looks = np.full((steady.LOOKS, steady.SIZE), 1e-9)
    looks[:, 40000] = 1e-6
    assert len(steady.lines(looks, RATE)) == 1
    looks[3, 40000] = 1e-9  # one look without it is enough
    assert steady.lines(looks, RATE) == []


def test_a_full_converter_and_one_that_hears_only_itself():
    loud = steady.measure(air([(145.1e6, 4.0)], clip=1.0), 145e6, RATE, bits=8)
    assert loud["clip_pct"] > 10 and loud["adc_limited"] is False
    deaf = steady.measure(air(sigma2=2 * (2 / 256) ** 2 / 12), 145e6, RATE, bits=8)
    assert deaf["adc_limited"] is True


def leak(ppm, first=100, last=120, power=0.2 * SIGMA2):
    return [(n * 10e6 * (1 + ppm * 1e-6), power) for n in range(first, last)]


@pytest.mark.parametrize("ppm", [-67.0, 0.0, 31.4])
def test_a_10_mhz_reference_shows_at_its_multiples(ppm):
    row = steady.measure(air(leak(ppm)), 1090e6, RATE, reference=10e6)
    comb = row["comb"]
    assert comb["verdict"] == "yes" and comb["ppm"] == pytest.approx(ppm, abs=0.1)
    assert len(comb["found"]) == 6 and 1090e6 in comb["looked_at"] and comb["chance"] < 1e-6
    (line,) = row["carriers"]
    assert line["multiple"] == 109


def test_lines_at_other_places_are_no_reference():
    rng = np.random.default_rng(5)
    others = [(float(f), 1e-6) for f in rng.uniform(1.055e9, 1.125e9, 60)]
    row = steady.measure(air(others, own=[(-400e3, 1e-6)]), 1090e6, RATE, reference=10e6)
    assert row["comb"]["verdict"] == "no" and row["comb"]["found"] == []
    assert row["comb"]["ppm"] is None and "multiple" not in json.dumps(row)


def test_the_radios_own_line_cannot_pass_for_a_multiple():
    # Wherever it stands, it is found at another distance from each multiple.
    for offset in (330e3, 400e3, 425e3, 490e3, 600e3):
        row = steady.measure(air(own=[(offset, 1e-6)]), 1090e6, RATE, reference=10e6)
        assert row["comb"]["verdict"] == "no", offset


def test_many_lines_make_chance_likely():
    looks = [(n, [n * 10e6 * (1 + 20e-6)], 2.1e6) for n in (108, 109, 110)]
    few = steady.comb(looks, 10e6)
    crowd = [(n, f + [n * 10e6 + k * 9e3 for k in range(-100, 100)], w) for n, f, w in looks]
    many = steady.comb(crowd, 10e6)
    assert few["verdict"] == "yes" and few["chance"] < many["chance"] and many["verdict"] == "no"
    two = steady.comb([*looks[:2], (110, [], 2.1e6), (107, [], 2.1e6)], 10e6)
    assert two["verdict"] == "likely" and len(two["found"]) == 2


def test_multiples_that_can_say_something():
    near = steady.multiples(1090e6, 10e6, lambda f: f < 1.1e9)
    assert near[0] == 109 and 110 not in near and len(near) == 6
    # The stick's own 28.8 MHz has a multiple at 1440 MHz: left out.
    assert 144 not in steady.multiples(1440e6, 10e6, lambda f: True, own=28.8e6)
    assert steady.multiples(3e6, 10e6, lambda f: f > 1e9)[0] == 101
    with pytest.raises(ValueError, match="between 1 and 1000 MHz"):
        steady.multiples(1090e6, 100, lambda f: True)


def test_a_dead_radio_is_an_error_not_silence():
    for bad in (np.zeros(steady.SAMPLES, np.complex64), np.ones(100, np.complex64)):
        with pytest.raises(ValueError, match="too short, silent"):
            steady.measure(lambda f, n, bad=bad: bad, 145e6, RATE)


def test_the_command_on_the_made_up_radio(capsys):
    main(["steady", "simulate", "--freq", "1090M"])
    row = json.loads(capsys.readouterr().out)
    assert row["event"] == "steady" and row["comb"]["ppm"] == pytest.approx(-67, abs=0.2)
    assert {c["from"] for c in row["carriers"]} == {"outside", "radio"}
    main(["steady", "simulate", "--freq", "145M", "--comb", "off"])
    assert "comb" not in json.loads(capsys.readouterr().out)
    with pytest.raises(SystemExit, match="needs a radio"):
        main(["steady", "file:x.cf32", "--freq", "145M"])


def radio(monkeypatch, **stats):
    from sdrdsp import bench

    seen = []

    def stream(args, tuned, rate, gain, settings, seconds, keep=0):
        seen.append((args, tuned, rate, gain, dict(settings)))
        got = {"rate_configured": rate, "errors": 0, "overflows": 0, "timeouts": 0,
               "gain_stages": "LNA=5", **stats}  # fmt: skip
        return types.SimpleNamespace(**got), air()(tuned, keep)

    monkeypatch.setattr(bench, "stream_soapy", stream)
    return seen


def test_the_command_on_a_radio(monkeypatch, capsys):
    seen = radio(monkeypatch)
    argv = ["steady", "rtlsdr:serial=7", "--freq", "1090M", "--setting", "biastee=false"]
    main(argv)
    row = json.loads(capsys.readouterr().out)
    assert row["gain"] == 30.0 and row["gain_stages"] == "LNA=5" and "adc_limited" in row
    assert "7" in str(seen[0][0]) and seen[0][4]["biastee"] == "false"
    assert len(seen) == 8 and all(24e6 < s[1] < 1.766e9 for s in seen)


@pytest.mark.parametrize(
    ("stats", "words"),
    [
        ({"overflows": 3}, "samples were lost"),
        ({"rate_configured": 2.0e6}, "the driver took"),
        ({"rate_configured": None}, "the driver took"),
    ],
)
def test_lost_samples_or_another_rate_give_no_result(monkeypatch, capsys, stats, words):
    radio(monkeypatch, **stats)
    with pytest.raises(SystemExit, match=words):
        main(["steady", "rtlsdr", "--freq", "145M"])
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("more", "words"),
    [
        (["--gain", "99"], "gains must be"),
        (["--setting", "x"], "KEY=VALUE"),
        (["--rate", "50k"], ""),
        (["--freq", "3G"], ""),
        (["--comb", "100"], "reference must be"),
    ],
)
def test_what_the_command_refuses(monkeypatch, capsys, more, words):
    radio(monkeypatch)
    with pytest.raises(SystemExit, match=words):
        main(["steady", "rtlsdr", "--freq", "145M", *more])
    assert capsys.readouterr().out == ""
