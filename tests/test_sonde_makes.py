"""Weather balloons of the other makes (sdrdsp.sonde): Graw DFM, Meteomodem M10 and M20."""

import csv
import dataclasses
import json
import math
import os
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import sigmf_io
from sdrdsp.inventions import live, radiosonde
from sdrdsp.sonde import dfm, meteomodem, receiver, rs41, scan, synth

RATE = 48_000
WHEN = 1_798_000_010.0  # ten seconds later a new minute begins


def _sent(**changes) -> synth.Balloon:
    return synth.Balloon(
        **{"serial": "514835", "lat": 46.7, "lon": 7.2, "alt": 12_345.0, "time": WHEN, **changes}
    )


# -- Graw DFM -------------------------------------------------------------


def _dfm(balloon, seconds, **how):
    return [dfm.read(raw) for raw in synth.dfm_frames(balloon, seconds, **how)]


def _dfm_flight(balloon, seconds, memory=None, **how):
    frames = _dfm(balloon, seconds, **how)
    return dfm.flight([(i * dfm.PERIOD_S, f) for i, f in enumerate(frames)], memory)


def test_a_dfm_frame_survives_a_wrong_bit_in_some_codewords():
    raw = synth.dfm_frames(_sent(), 1)[0]
    bits = np.unpackbits(np.frombuffer(raw, np.uint8))
    for block, words in ((2, 1), (9, 4), (22, 4)):  # bytes: settings, first and second data
        bits[8 * block : 8 * block + words] ^= 1  # the first bit of some interleaved words
    f = dfm.read(np.packbits(bits).tobytes())
    assert f.repaired == 9
    assert dataclasses.replace(f, repaired=0) == dfm.read(raw)


def test_a_dfm_packet_with_more_repairs_than_noise_would_need_is_left_out():
    raw = synth.dfm_frames(_sent(), 1)[0]
    bits = np.unpackbits(np.frombuffer(raw, np.uint8))
    bits[8 * 9 : 8 * 9 + 5] ^= 1
    assert dfm.read(np.packbits(bits).tobytes()).packets == dfm.read(raw).packets[1:]
    bits[8 * 22 : 8 * 22 + 5] ^= 1
    assert dfm.read(np.packbits(bits).tobytes()) is None


def test_two_wrong_bits_in_a_codeword_lose_only_that_packet():
    raw = synth.dfm_frames(_sent(), 1)[0]
    bits = np.unpackbits(np.frombuffer(raw, np.uint8))
    bits[8 * 9] ^= 1
    bits[8 * 9 + 13] ^= 1
    f = dfm.read(np.packbits(bits).tobytes())
    whole = dfm.read(raw)
    assert f.packets == whole.packets[1:]
    assert f.setting == whole.setting


@pytest.mark.parametrize("kind, model", [("DFM-06", "DFM-06"), ("DFM-09", "DFM-09")])
def test_a_dfm_says_who_and_where_it_is(kind, model):
    b = _sent(east_ms=12.0, north_ms=-5.0, climb_ms=5.2)
    flight = _dfm_flight(b, 16, kind=kind)
    assert flight["serial"] == "514835" and flight["model"] == model
    assert (flight["lat"], flight["lon"]) == pytest.approx((46.7, 7.2), abs=0.005)
    first = flight["track"][0]
    assert (first["lat"], first["lon"]) == pytest.approx((46.7, 7.2), abs=1e-4)
    assert first["alt_m"] == pytest.approx(12_345, abs=1)
    assert first["climb_ms"] == pytest.approx(5.2, abs=0.1)
    assert first["wind_ms"] == pytest.approx(13.0, abs=0.1)
    assert first["wind_from_deg"] == pytest.approx(292.6, abs=0.2)
    assert first["time"] == pytest.approx(WHEN, abs=0.01)
    assert flight["phase"] == "climbing" and flight["satellites"] == 9
    assert flight["encrypted"] is False
    assert flight["battery_v"] == (4.2 if kind == "DFM-09" else None)
    json.dumps(flight, allow_nan=False)


def test_a_dfm_that_sends_its_height_over_the_sea():
    flight = _dfm_flight(_sent(east_ms=0.0, north_ms=10.0, climb_ms=-9.0), 3, mode=3)
    first = flight["track"][0]
    assert (first["lat"], first["lon"], first["alt_m"]) == pytest.approx((46.7, 7.2, 12_345), abs=1)
    assert first["wind_from_deg"] == 180 and first["climb_ms"] == -9
    assert flight["phase"] == "falling"


@pytest.mark.parametrize("kind", ["DFM-06", "DFM-09"])
def test_the_dfm_thermistor_gives_the_air_temperature(kind):
    for celsius in (-60.0, -5.0, 21.0):
        flight = _dfm_flight(_sent(temperature=celsius), 16, kind=kind)
        assert flight["temperature_c"] == pytest.approx(celsius, abs=0.3)


def test_a_dfm_without_its_number_yet_still_has_a_place():
    flight = _dfm_flight(_sent(), 2)
    assert flight["serial"] is None and flight["model"] == "DFM"
    assert flight["lat"] == pytest.approx(46.7, abs=1e-3)


def test_a_watch_puts_the_dfm_number_together_over_several_blocks():
    memory: dict = {}
    frames = _dfm(_sent(), 20)
    for i in range(0, len(frames), 11):  # blocks of two and a half seconds
        flight = dfm.flight(
            [(j * dfm.PERIOD_S, f) for j, f in enumerate(frames[i : i + 11])], memory
        )
    assert flight["serial"] == "514835" and flight["model"] == "DFM-09"
    assert flight["temperature_c"] is not None


def test_a_dfm_before_the_fix_has_no_place():
    flight = _dfm_flight(_sent(fix=False), 3)
    assert flight["lat"] is None and flight["track"] == []


def test_a_wrong_dfm_place_far_from_all_others_is_left_out():
    """The DFM sends no checksum over its packets, only the Hamming code."""
    frames = [(i * dfm.PERIOD_S, f) for i, f in enumerate(_dfm(_sent(), 8))]
    for i, (at, f) in enumerate(frames):
        for n, packet in enumerate(f.packets):
            if packet & 15 == 2 and 12 < i < 17:
                wrong = list(f.packets)
                wrong[n] = packet ^ (1 << 45)
                frames[i] = (at, dataclasses.replace(f, packets=tuple(wrong)))
    track = dfm.flight(frames)["track"]
    assert len(track) == 7
    assert all(p["lat"] == pytest.approx(46.7, abs=0.01) for p in track)


# -- Meteomodem M10 and M20 -----------------------------------------------


@pytest.mark.parametrize("kind, serial", [("M10", "803-2-10732"), ("M20", "911-2-00269")])
def test_a_meteomodem_frame_gives_serial_place_and_wind(kind, serial):
    b = _sent(serial=serial, east_ms=12.0, north_ms=-5.0, climb_ms=5.2, temperature=-43.0)
    f = meteomodem.read(synth.meteomodem_frame(b, 200, kind))
    assert (f.serial, f.model, f.number) == (serial, kind, 200)
    assert (f.lat, f.lon) == pytest.approx((46.7, 7.2), abs=2e-6)
    assert f.alt == pytest.approx(12_345, abs=0.02)
    assert f.climb == pytest.approx(5.2, abs=0.01)
    assert f.speed == pytest.approx(13.0, abs=0.01)
    assert f.heading == pytest.approx(math.degrees(math.atan2(12, -5)), abs=0.1)
    assert f.time == pytest.approx(WHEN, abs=0.001)
    assert f.temperature == pytest.approx(-43, abs=0.3)
    assert f.satellites == (9 if kind == "M10" else None)


def test_the_newer_m10_with_another_gps_receiver():
    b = _sent(serial="803-2-10732", lat=-46.7, lon=-7.2, climb_ms=-12.0)
    f = meteomodem.read(synth.meteomodem_frame(b, 3, "M10+"))
    assert (f.serial, f.model) == ("803-2-10732", "M10")
    assert (f.lat, f.lon) == pytest.approx((-46.7, -7.2), abs=1e-6)
    assert f.climb == pytest.approx(-12, abs=0.01)
    assert f.time == pytest.approx(WHEN, abs=0.001)


def test_a_damaged_meteomodem_frame_is_dropped():
    for kind in ("M10", "M20"):
        raw = synth.meteomodem_frame(_sent(serial="803-2-10732"), 5, kind)
        for at in (0, 1, 20, len(raw) - 1):
            bad = bytearray(raw)
            bad[at] ^= 0x10
            assert meteomodem.read(bytes(bad)) is None
    assert meteomodem.read(b"") is None and meteomodem.read(bytes(120)) is None


@pytest.mark.parametrize("kind", ["M10", "M20"])
def test_a_meteomodem_before_the_fix_has_no_place(kind):
    f = meteomodem.read(synth.meteomodem_frame(_sent(serial="803-2-10732", fix=False), 5, kind))
    assert f.serial == "803-2-10732"
    assert f.lat is None and f.alt is None and f.time is None


def test_the_m20_pressure_sensor():
    b = _sent(serial="911-2-00269", pressure=226.3)
    flight = meteomodem.flight([meteomodem.read(synth.meteomodem_frame(b, 1, "M20"))])
    assert flight["pressure_hpa"] == pytest.approx(226.3, abs=0.1)
    without = meteomodem.read(synth.meteomodem_frame(_sent(serial="911-2-00269"), 1, "M20"))
    assert without.pressure is None


# -- the signals ----------------------------------------------------------


@pytest.mark.parametrize("drift_ppm", [0, 80, -80])
@pytest.mark.parametrize("mirrored", [False, True])
def test_dfm_frames_come_out_of_the_signal(drift_ppm, mirrored):
    frames = synth.dfm_frames(_sent(), 3)
    x = synth.dfm_signal(frames, 3.2, snr_db=20, offset_hz=900, drift_ppm=drift_ppm, seed=3)
    got = dfm.listen(receiver.Signal(x.conj() if mirrored else x, RATE))
    assert [f for _, _, f in got] == [dfm.read(raw) for raw in frames]
    assert np.diff([at for at, _, _ in got]) == pytest.approx(dfm.PERIOD_S, abs=0.001)
    assert [hz for _, hz, _ in got] == pytest.approx([-900 if mirrored else 900] * len(got), abs=80)


@pytest.mark.parametrize("kind, serial", [("M10", "803-2-10732"), ("M20", "911-2-00269")])
@pytest.mark.parametrize("drift_ppm", [0, 80, -80])
def test_meteomodem_frames_come_out_of_the_signal(kind, serial, drift_ppm):
    frames = [synth.meteomodem_frame(_sent(serial=serial), n, kind) for n in (5, 6, 7)]
    x = synth.meteomodem_signal(frames, kind, snr_db=20, drift_ppm=drift_ppm, seed=3)
    for signal in (x, x.conj()):
        got = meteomodem.listen(receiver.Signal(signal, RATE))
        assert [f.number for _, _, f in got] == [5, 6, 7]
        assert [f.serial for _, _, f in got] == [serial] * 3
        assert np.diff([at for at, _, _ in got]) == pytest.approx([1.0, 1.0], abs=0.002)


def test_weak_signals_of_the_other_makes():
    frames = synth.dfm_frames(_sent(), 10)
    x = synth.dfm_signal(frames, 10.2, snr_db=8, seed=4)
    got = [f for _, _, f in dfm.listen(receiver.Signal(x, RATE))]
    assert len(got) >= 0.95 * len(frames) and sum(f.repaired for f in got) > 0
    frames = [synth.meteomodem_frame(_sent(serial="803-2-10732"), n, "M10") for n in range(20)]
    x = synth.meteomodem_signal(frames, "M10", snr_db=16, seed=4)
    assert len(meteomodem.listen(receiver.Signal(x, RATE))) >= 18


def test_no_make_hears_a_balloon_in_noise():
    r = np.random.default_rng(6)
    noise = (r.normal(size=RATE * 20) + 1j * r.normal(size=RATE * 20)).astype(np.complex64)
    for make in (dfm, meteomodem):
        assert make.listen(receiver.Signal(noise, RATE)) == []
        assert make.listen(receiver.Signal(np.zeros(RATE, np.complex64), RATE)) == []
        assert make.listen(receiver.Signal(np.zeros(10, np.complex64), RATE)) == []


# -- a band with every make ------------------------------------------------


@pytest.fixture(scope="module")
def band(tmp_path_factory):
    rate, centre = 1_024_000, 403_000_000
    sent = [
        _sent(frequency=402_620_000),
        _sent(serial="803-2-10732", lat=47.5, lon=8.5, frequency=402_800_000),
        synth.Balloon("S1234567", frequency=403_010_000),
        _sent(serial="911-2-00269", lat=45.9, lon=6.4, frequency=403_330_000, climb_ms=-20.0),
    ]
    x = synth.scene(sent, centre, rate, 16.0, snr_db=22, seed=7, kinds=("DFM-09", "M10", "", "M20"))
    path = tmp_path_factory.mktemp("makes") / "band"
    return sigmf_io.write_samples(path, x, rate, centre), sent


def test_the_scan_finds_every_make(band):
    meta, sent = band
    res = scan.survey(meta)
    assert [s["serial"] for s in res["sondes"]] == [b.serial for b in sent]
    assert [s["model"] for s in res["sondes"]] == ["DFM-09", "M10", "RS41", "M20"]
    for s, b in zip(res["sondes"], sent, strict=True):
        assert s["frequency_hz"] == pytest.approx(b.frequency, abs=300)
        assert (s["lat"], s["lon"]) == pytest.approx((b.lat, b.lon), abs=0.004)
        assert s["temperature_c"] is None or s["temperature_c"] == pytest.approx(-50, abs=0.5)
    assert [s["frames"] for s in res["sondes"]][1:] == [16, 16, 16]
    json.dumps(res, allow_nan=False)


def test_pieces_count_every_frame_once(band, monkeypatch):
    meta, _ = band
    whole = scan.survey(meta)
    monkeypatch.setattr(scan, "PIECE_S", 3.7)
    assert scan.survey(meta)["sondes"] == whole["sondes"]


def test_a_live_dfm_reaches_the_map_once_its_number_is_known():
    frames = synth.dfm_frames(_sent(), 18)
    x = synth.dfm_signal(frames, 18.0, snr_db=22, seed=9)
    size = round(2.5 * RATE)
    blocks = [(x[at : at + size], RATE, 403e6) for at in range(0, len(x) - size, size)]
    out: list[dict] = []
    live.run_iq("radiosonde", radiosonde, iter(blocks), {}, emit=out.append)
    told = [m for m in out if m["event"] == "radiosonde"]
    assert 0 < len(told) < len(blocks)
    assert {m["serial"] for m in told} == {"514835"}
    assert told[-1]["lat"] == pytest.approx(46.7, abs=0.01)


# -- RS41 humidity and pressure --------------------------------------------


def test_rs41_humidity_and_pressure():
    b = synth.Balloon(temperature=-12.0, humidity=63.0, pressure=512.0)
    frames = [rs41.read(synth.frame(b, n)) for n in range(rs41.PAGES)]
    flight = rs41.flight(frames)
    assert flight["temperature_c"] == pytest.approx(-12, abs=0.2)
    assert flight["humidity_pct"] == pytest.approx(63, abs=1)
    assert flight["pressure_hpa"] == pytest.approx(512, abs=0.5)
    dry = rs41.flight(frames[:40])  # a part of the calibration is missing
    assert dry["humidity_pct"] is None and dry["pressure_hpa"] is None


def test_an_rs41_without_a_pressure_sensor_says_so():
    frames = [rs41.read(synth.frame(synth.Balloon(), n)) for n in range(rs41.PAGES)]
    flight = rs41.flight(frames)
    assert flight["pressure_hpa"] is None and flight["humidity_pct"] is not None


# -- real balloons --------------------------------------------------------

SAMPLES = Path(os.environ.get("SDR_SAMPLES", "/nonexistent"))
real = pytest.mark.skipif(not SAMPLES.is_dir(), reason="SDR_SAMPLES: see scripts/ci/recordings.sh")


def _survey(tmp_path, name, rate):
    path = SAMPLES / name
    if path.suffix == ".wav":  # 8 bit stereo, I and Q
        raw = np.fromfile(path, np.uint8)[44:].astype(np.float32) - 127.5
        x = raw.reshape(-1, 2) @ np.array([1, 1j], np.complex64)
    else:
        x = np.fromfile(path, np.complex64)
    return scan.survey(sigmf_io.write_samples(tmp_path / "band", x, rate, 403e6))["sondes"]


@real
@pytest.mark.parametrize(
    "name, rate, model, serial, lat, lon, alt",
    [
        # Two in flight on 2015-03-17, one falling. The places at 13:09:52 are what rs1729's
        # own decoder read (iq/wavIQ.c).
        ("dfmIQ.wav", 100_000, "DFM-06", "314377", 50.0260194, 7.7033832, 7763.78),
        ("dfmIQ.wav", 100_000, "DFM-06", "219892", 49.8793662, 7.5075404, 12700.0),
        # radiosonde_auto_rx's sample, on the ground near Adelaide.
        ("sonde_dfm09_96k.cf32", 96_000, "DFM-09", "637797", -34.7207, 138.6928, 104),
    ],
)
def test_published_dfm_recordings(tmp_path, name, rate, model, serial, lat, lon, alt):
    sondes = _survey(tmp_path, name, rate)
    assert len(sondes) == (2 if model == "DFM-06" else 1)
    (s,) = (s for s in sondes if s["serial"] == serial)
    assert (s["make"], s["model"]) == ("Graw", model)
    near = min(s["track"], key=lambda p: abs(p["alt_m"] - alt))
    assert (near["lat"], near["lon"]) == pytest.approx((lat, lon), abs=1e-4)
    assert near["alt_m"] == pytest.approx(alt, abs=2)
    times = [p["time"] for p in s["track"]]
    # A place every second. Now and then the sonde repeats or skips one, for the reference too.
    assert set(np.diff(times)) <= {0, 1, 2} and times[-1] - times[0] >= len(times) - 2 >= 16
    if model == "DFM-06":
        assert near["time"] == 1_426_597_792


@real
def test_published_m10_recording(tmp_path):
    (s,) = _survey(tmp_path, "sonde_m10_96k.cf32", 96_000)
    assert (s["make"], s["model"], s["serial"]) == ("Meteomodem", "M10", "803-2-10732")
    assert s["lat"] is None and s["temperature_c"] == pytest.approx(23.6, abs=0.3)  # no fix yet


@real
def test_published_m20_recording(tmp_path):
    (s,) = _survey(tmp_path, "sonde_m20_96k.cf32", 96_000)
    assert (s["make"], s["model"], s["serial"]) == ("Meteomodem", "M20", "911-2-00269")
    assert (s["lat"], s["lon"]) == pytest.approx((-34.7208, 138.6928), abs=1e-3)
    assert s["track"][0]["time"] == 1_658_539_066 and s["track"][0]["alt_m"] == 93
    assert s["pressure_hpa"] == pytest.approx(1010.5, abs=0.5)


@real
def test_published_rs41_humidity():
    """SondeFox's calibration tables and measurements of two real flights."""
    with open(SAMPLES / "flight_vectors.csv", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 8
    for row in rows:
        table = (SAMPLES / f"cal_blob_{row['serial']}.bin").read_bytes()
        pages = {i: table[16 * i : 16 * i + 16] for i in range(rs41.PAGES)}
        counts = tuple(int(row[f"m{i}"]) for i in range(12))
        got = rs41.humidity(counts, pages, None, float(row["altitude_m"]))
        assert got == pytest.approx(float(row["expected_rh_pct"]), abs=1.5), row
