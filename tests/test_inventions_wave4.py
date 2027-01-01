"""Wave 4 inventions (time of flight, ionosphere, self-tests, fun) and the fuzzer.

Every run() reads the real input format (SigMF, CSV, WAV, aircraft.json),
the physics helpers agree with published values, and the fuzzer finds no
crash in any experiment or parser: the crashes it found when it was written
are fixed, and this keeps them fixed.
"""

import json
import math
import wave
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import sigmf_io
from sdrdsp.inventions import (
    band_music,
    echo_tof,
    faraday,
    fuzz,
    gain_linearity,
    gps_tof,
    johnson_noise,
    moon_echo,
    radio_check,
    sky_bingo,
    talk_o_meter,
)
from sdrdsp.inventions.cli import cmd_invent, finite_problem


class A:
    def __init__(self, action, name="all", input=None, set=None):
        self.action, self.name, self.input, self.set = action, name, input, set
        self.seed, self.verbose, self.json = 1, False, False


def _sigmf(tmp, name, x, rate, freq, **meta):
    base = tmp / name
    sigmf_io.write_samples(base, np.asarray(x, np.complex64), rate, freq, **meta)
    return str(base) + ".sigmf-meta"


# ------------------------------------------------------------------ physics helpers


def test_gps_codes_match_the_specification():
    # IS-GPS-200 table 3-Ia: first 10 chips (octal)
    first = {1: 0o1440, 2: 0o1620, 3: 0o1710, 4: 0o1744, 10: 0o1504, 29: 0o1127}
    for prn, octal in first.items():
        chips = gps_tof.ca_code(prn)[:10]
        bits = int("".join("1" if c < 0 else "0" for c in chips), 2)
        assert bits == octal, prn
    a, b = gps_tof.ca_code(1), gps_tof.ca_code(2)
    assert abs(np.dot(a, a)) == 1023 and abs(np.dot(a, b)) <= 65  # Gold code cross-correlation
    with pytest.raises(ValueError):
        gps_tof.ca_code(40)


def test_moon_position_matches_meeus():
    # Meeus, Astronomical Algorithms, example 47.a: 1992 April 12, 0h TD
    lon, lat, r = moon_echo.moon_ecliptic(2448724.5)
    assert math.degrees(lon) == pytest.approx(133.1627, abs=0.05)
    assert math.degrees(lat) == pytest.approx(-3.2291, abs=0.05)
    assert r / 1000 == pytest.approx(368409.7, abs=100)
    t = datetime(2026, 12, 16, tzinfo=UTC).timestamp()
    assert 7.0e8 < moon_echo.path_m(t) < 8.2e8  # GRAVES -> Moon -> here
    assert abs(moon_echo.doppler(t)) < 600  # Hz at 143 MHz


def test_faraday_tecu_per_fade_scales_with_frequency():
    assert faraday.tecu_per_fade(145.9e6) == pytest.approx(6.28, abs=0.05)
    assert faraday.tecu_per_fade(437e6) / faraday.tecu_per_fade(145.9e6) == pytest.approx(
        (437 / 145.9) ** 2
    )


# ------------------------------------------------------------------ run() on real formats


def test_gps_tof_run_from_a_recording(tmp):
    x, rate, truth = gps_tof.simulate(3, ms=40)
    p = _sigmf(tmp, "gps", x, rate, gps_tof.L1)
    res = gps_tof.run(p, {"skip": 0.001})
    assert {s["prn"] for s in res["satellites"]} == {t["prn"] for t in truth}
    assert res["satellites"][0]["range_mod_km"] < 300
    low = _sigmf(tmp, "slow", x[:20000], 1e6, gps_tof.L1)
    with pytest.raises(ValueError, match="too low"):
        gps_tof.run(low, {})
    # a capture tuned a quarter of the rate above L1 (as an RTL-SDR live run did)
    shift = rate / 4
    moved = x * np.exp(-2j * np.pi * shift * np.arange(len(x)) / rate)
    quarter = gps_tof.run(_sigmf(tmp, "quarter", moved, rate, gps_tof.L1 + shift), {"skip": 0.001})
    assert {s["prn"] for s in quarter["satellites"]} == {t["prn"] for t in truth}
    off = _sigmf(tmp, "off", x, rate, 1090e6)
    with pytest.raises(ValueError, match=r"1575\.42"):
        gps_tof.run(off, {})


def test_echo_tof_run_and_cable_mode(tmp):
    x, rate, _ = echo_tof.simulate(2, seconds=0.4, paths=((50e-6, 0.3),))
    p = _sigmf(tmp, "dab", x, rate, 227.36e6)
    res = echo_tof.run(p, {"length": "10", "vf": "0.66"})
    assert res["echoes"][0]["delay_us"] == pytest.approx(50, abs=0.2)
    assert res["echoes"][0]["extra_path_km"] == pytest.approx(14.99, abs=0.1)
    assert res["velocity_factor"] == pytest.approx(10 / 50e-6 / 299_792_458, rel=0.01)
    assert "speed_of_light_ms" in res
    noise = _sigmf(tmp, "noise", np.zeros(400_000) + 1e-3, rate, 227.36e6)
    with pytest.raises(ValueError, match="no wideband signal"):
        echo_tof.run(noise, {})


def test_moon_echo_run_uses_the_recording_time(tmp):
    x, rate, t0, tuned = moon_echo.simulate(2, seconds=60, rate=4000.0)
    start = datetime.fromtimestamp(t0, UTC)
    p = _sigmf(tmp, "graves", x, rate, tuned, start=start)
    res = moon_echo.run(p, {"home": "46.5:7.0"})
    assert res["found"] and abs(res["residual_hz"]) <= 1.5
    assert res["time_of_flight_s"] == pytest.approx(2.5, abs=0.15)
    with pytest.raises(ValueError, match="home"):
        moon_echo.run(p, {})
    far = _sigmf(tmp, "far", x, rate, 145e6, start=start)
    with pytest.raises(ValueError, match="outside"):
        moon_echo.run(far, {"home": "46.5:7.0"})


def test_faraday_csv_and_iq(tmp):
    t, lvl, truth = faraday.simulate(4)
    csv = tmp / "pass.csv"
    csv.write_text("t,level\n" + "\n".join(f"{a},{b}" for a, b in zip(t, lvl, strict=True)))
    res = faraday.run(str(csv), {"freq": "145.9e6"})
    assert abs(res["fades"] - truth["fades"]) <= 2
    # IQ: a carrier whose amplitude follows the simulated level, drifting in Doppler
    rate = 4000.0
    amp = np.repeat(10 ** (lvl / 20), int(rate * 0.25))
    n = len(amp)
    drift = 2 * np.pi * np.cumsum(500 + 2 * np.arange(n) / rate) / rate
    rng = np.random.default_rng(1)
    x = amp * np.exp(1j * drift) + 0.001 * (rng.normal(size=n) + 1j * rng.normal(size=n))
    p = _sigmf(tmp, "pass", x, rate, 145.9e6)
    res = faraday.run(p, {})
    assert abs(res["fades"] - truth["fades"]) <= 2 and res["freq_mhz"] == pytest.approx(145.9)


def test_johnson_noise_csv_with_recordings(tmp):
    rng = np.random.default_rng(2)
    rows = ["temp_c,recording"]
    for tc in (0.0, 25.0, 95.0):
        x = math.sqrt((tc + 273.15 + 300) / 2e3) * (
            rng.normal(size=400_000) + 1j * rng.normal(size=400_000)
        )
        rows.append(f"{tc},{Path(_sigmf(tmp, f'r{int(tc)}', x * 1e-2, 2.5e6, 100e6)).name}")
    csv = tmp / "noise.csv"
    csv.write_text("\n".join(rows))
    res = johnson_noise.run(str(csv), {})
    assert res["receiver_noise_temp_k"] == pytest.approx(300, rel=0.25)
    assert res["zero_crossing_c"] < -273.15
    csv.write_text("temp_c,power_db\n20,-60\n20.5,-60")
    with pytest.raises(ValueError, match="two temperatures"):
        johnson_noise.run(str(csv), {})


def test_radio_check_run_and_no_carrier(tmp):
    x, rate, centre, true, _ = radio_check.simulate(5, seconds=0.3)
    p = _sigmf(tmp, "carrier", x, rate, centre)
    res = radio_check.run(p, {"ref": str(true)})
    assert res["ppm"] == pytest.approx(1.2, abs=0.05)
    # The simulated radio has the DC spike of any zero-IF receiver: no fault.
    assert res["dc_spike_dbfs"] == pytest.approx(-39.4, abs=0.5)
    assert set(res["checks"].values()) == {"pass"} and res["verdict"] == "pass"
    assert "hint" in radio_check.run(p, {})
    quiet = _sigmf(tmp, "quiet", 1e-3 * np.random.default_rng(1).normal(size=200_000), rate, centre)
    with pytest.raises(ValueError, match="no clear carrier"):
        radio_check.run(quiet, {})


def _carrier(level_db, noise=1e-7, dc_db=None, rate=2.5e6, seconds=0.5, seed=1):
    r = np.random.default_rng(seed)
    n = int(rate * seconds)
    x = 10 ** (level_db / 20) * np.exp(2j * np.pi * 200e3 * np.arange(n) / rate)
    if dc_db is not None:
        x = x + 10 ** (dc_db / 20)
    return x + math.sqrt(noise / 2) * (r.normal(size=n) + 1j * r.normal(size=n)), rate


@pytest.mark.parametrize(("dc_db", "verdict"), [(-60, "pass"), (-30, "pass"), (-10, "warn")])
def test_radio_check_counts_the_dc_spike_against_full_scale(dc_db, verdict):
    # Issue 313: against the noise of one 38 Hz bin every HackRF warned.
    res = radio_check.check(*_carrier(-20, dc_db=dc_db), 100e6)
    assert res["dc_spike_dbfs"] == pytest.approx(dc_db, abs=0.5)
    assert res["checks"]["dc_spike_dbfs"] == res["verdict"] == verdict


def test_radio_check_says_what_a_weak_carrier_cannot_show():
    # The noise, not the radio, sets both figures here: neither a pass nor a warning.
    res = radio_check.check(*_carrier(-70, noise=1e-6), 100e6)
    assert res["checks"]["phase_noise_10k"] == res["checks"]["image_rejection_db"] == "unknown"
    assert res["verdict"] == "incomplete" and "stronger" in res["hint"]


@pytest.mark.parametrize(
    ("level_db", "verdict"), [(-58, "incomplete"), (-45, "incomplete"), (-20, "pass")]
)
def test_radio_check_blames_no_8_bit_radio_for_a_weak_carrier(level_db, verdict):
    # Issue 313, seen on a HackRF: I rests near a whole step of the converter, Q between two.
    x, rate = _carrier(level_db, noise=(0.3 / 128) ** 2)
    x = x * 128 + 1.9 - 4.5j
    res = radio_check.check((np.round(x.real) + 1j * np.round(x.imag)) / 128, rate, 100e6)
    assert res["verdict"] == verdict
    if verdict == "incomplete":
        assert res["image_rejection_db"] < 30 and res["checks"]["image_rejection_db"] == "unknown"
        assert "more gain" in res["hint"]


def test_radio_check_refuses_a_station_that_carries_sound():
    rate, n = 2.5e6, 1_250_000
    sound = np.random.default_rng(2).normal(size=n // 100).repeat(100)
    phase = 2 * np.pi * np.cumsum(200e3 + 22e3 * sound) / rate
    noise = _carrier(-200)[0]
    with pytest.raises(ValueError, match="not a clean carrier"):
        radio_check.check(0.1 * np.exp(1j * phase) + noise, rate, 100e6)


def test_gain_linearity_csv(tmp):
    rows, truth = gain_linearity.simulate(3)
    csv = tmp / "steps.csv"
    csv.write_text("input_db,output_dbfs,gain\n" + "\n".join(f"{a},{b},{g}" for a, b, g in rows))
    res = gain_linearity.run(str(csv), {})
    assert set(res["settings"]) == {"lna10", "lna20"}
    assert res["settings"]["lna10"]["p1db_input_db"] == pytest.approx(truth["lna10"], abs=1.5)
    csv.write_text("a,b\nx,y\n")
    with pytest.raises(ValueError, match="no numeric rows"):
        gain_linearity.run(str(csv), {})


def test_talk_o_meter_wav_and_iq(tmp):
    rng = np.random.default_rng(3)
    audio = np.concatenate(
        [talk_o_meter._music(rng, 20, 16000), talk_o_meter._speech(rng, 20, 16000)]
    )
    w = tmp / "show.wav"
    with wave.open(str(w), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(16000)
        f.writeframes((np.clip(audio, -1, 1) * 30000).astype("<i2").tobytes())
    res = talk_o_meter.run(str(w), {})
    assert 35 <= res["talk_percent"] <= 65 and res["interruptions"] == 1
    iq, rate, _ = talk_o_meter.simulate(1, rate=200000.0, plan=(("talk", 30),))
    p = _sigmf(tmp, "fm", iq, rate, 98e6)
    assert talk_o_meter.run(p, {})["verdict"].startswith("a talk station")
    slow = _sigmf(tmp, "slow", iq[:100000], 48000, 98e6)
    with pytest.raises(ValueError, match="too low"):
        talk_o_meter.run(slow, {})


def test_sky_bingo_run_folder_and_damaged_values(tmp):
    snaps, *_ = sky_bingo.simulate(5)
    folder = tmp / "snaps"
    folder.mkdir()
    for i, s in enumerate(snaps):
        (folder / f"aircraft-{i:03d}.json").write_text(json.dumps(s))
    seed = 5
    res = sky_bingo.run(str(folder), {"card": str(seed), "home": "46.5:7.0"})
    assert res["bingo"] and res["card_seed"] == seed
    # strings where numbers belong are ignored, not trusted
    bad = {
        "aircraft": [{"alt_baro": "41000", "gs": "fast", "track": None, "category": 5, "flight": 7}]
    }
    assert sky_bingo.mark([bad], sky_bingo.card(1))["marked"] == 0
    empty = tmp / "none.jsonl"
    empty.write_text("not json\n")
    with pytest.raises(ValueError, match="no aircraft"):
        sky_bingo.run(str(empty), {})


def test_band_music_writes_a_wav(tmp):
    csv = tmp / "twom.csv"
    csv.write_text(band_music.simulate(2, sweeps=20))
    res = band_music.run(str(csv), {"beat": "0.1"})
    out = Path(res["wav"])
    assert out.name == "twom-music.wav" and out.exists()
    with wave.open(str(out)) as w:
        assert w.getnframes() == int(0.1 * band_music.AUDIO_RATE) * res["beats"]
    x = np.exp(2j * np.pi * 0.1 * np.arange(1_200_000))
    p = _sigmf(tmp, "fm", x, 1e6, 98e6)
    res = band_music.run(p, {"out": str(tmp / "fm.wav")})
    assert res["lead"]["note"] and (tmp / "fm.wav").exists()
    with pytest.raises(ValueError):
        band_music.run(str(csv), {"beat": "0"})


# ------------------------------------------------------------------ the fuzzer


def test_fuzz_finds_the_planted_bugs():
    res = fuzz.demo(3)
    assert res["ok"], res["crashes"]
    assert all(
        c["reproduce"].startswith("python3 -m sdrdsp invent run fuzz") for c in res["crashes"]
    )


def test_fuzz_targets_and_errors():
    assert "invent:meteors" in fuzz.targets("iq") and "parser:sub" in fuzz.targets("parsers")
    assert fuzz.targets("aprs,meteors") == ["parser:aprs", "invent:meteors"]
    with pytest.raises(ValueError, match="no fuzz target"):
        fuzz.targets("toaster")
    assert "invent:fuzz" not in fuzz.targets("all")


def test_fuzz_mutations_are_reproducible():
    import random

    a = [fuzz.mutate(random.Random(7), "1,2,3\n4,5,6\n") for _ in range(3)]
    b = [fuzz.mutate(random.Random(7), "1,2,3\n4,5,6\n") for _ in range(3)]
    assert a == b


@pytest.mark.parametrize("seed", [1, 2])
def test_fuzz_finds_no_crash_anywhere(seed):
    res = fuzz.fuzz("all", cases=25, seed=seed, timeout=30)
    assert res["counts"]["ok"] > 0 and res["counts"]["refused"] > 0
    assert not res["crashes"], json.dumps(res["crashes"], indent=1)[:4000]


def test_fuzz_through_the_cli(tmp, capsys):
    assert cmd_invent(A("run", "fuzz", "sub,aprs", ["cases=5", f"out={tmp}"])) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["targets"] == 2 and out["cases"] == 10
    assert cmd_invent(A("run", "fuzz", "toaster")) == 2
    assert "no fuzz target" in capsys.readouterr().err


# ------------------------------------------------------------------ crashes the fuzzer found


def test_fixed_crashes_stay_fixed(tmp):
    from sdrdsp.inventions import aircraft_weather, sidereal, spectrum_watch
    from sdrdsp.inventions._common import read_iq, rounded

    with pytest.raises(ValueError, match="no sweep lines"):
        spectrum_watch.parse("")
    # a recording with NaN samples, no frequency, an impossible rate
    p = _sigmf(tmp, "nan", np.full(1000, np.nan), 48000, 100e6)
    with pytest.raises(ValueError, match="NaN"):
        read_iq(p)
    meta = json.loads(Path(p).read_text())
    meta["captures"][0]["core:frequency"] = None
    meta["global"]["core:sample_rate"] = 0.5
    Path(p).write_text(json.dumps(meta))
    with pytest.raises(ValueError, match="sample rate"):
        read_iq(p)
    assert sigmf_io.read_meta(p)["frequency"] == 0.0
    # aircraft with text where numbers belong
    ac = [{"alt_baro": 30000, "gs": "450", "track": [1], "tas": 400, "true_heading": 90}]
    assert aircraft_weather.profile(ac)[0]["samples"] == 0
    # duplicate timestamps in a drift scan
    t, pw = sidereal.simulate(1, days=2, step=120.0)
    csv = tmp / "dup.csv"
    rows = [f"{a},{b}" for a, b in zip(t, pw, strict=True)]
    csv.write_text("\n".join(rows[:50] + rows[:50] + rows))
    assert isinstance(sidereal.run(str(csv), {}), dict)  # was a ZeroDivisionError
    assert rounded({"a": np.arange(3), "c": 1 + 2j}) == {"a": [0, 1, 2], "c": [1.0, 2.0]}
    assert finite_problem({"window": "inf"}) and not finite_problem({"home": "46.5:7.0"})
