"""The weather balloon decoder (sdrdsp.sonde): RS41 frames, positions, wind, temperature."""

import dataclasses
import itertools
import json
import math
import os
import wave
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import geo, sigmf_io
from sdrdsp.inventions import live, radiosonde
from sdrdsp.inventions._common import rounded
from sdrdsp.sonde import demo, receiver, reedsolomon, rs41, scan, synth

HOME = (46.5, 7.0)
RATE = 48_000


# -- Reed-Solomon ---------------------------------------------------------


def test_reed_solomon_repairs_up_to_twelve_symbols():
    r = np.random.default_rng(1)
    word = reedsolomon.encode(r.integers(0, 256, 231, dtype=np.uint8))
    assert len(word) == 255
    for errors in (0, 1, 5, 12):
        bad = word.copy()
        at = r.choice(255, errors, replace=False)
        bad[at] ^= r.integers(1, 256, errors, dtype=np.uint8)
        fixed, count = reedsolomon.correct(bad)
        assert count == errors
        assert (fixed == word).all()


def test_reed_solomon_says_when_there_are_too_many_errors():
    r = np.random.default_rng(2)
    word = reedsolomon.encode(r.integers(0, 256, 231, dtype=np.uint8))
    for _ in range(20):
        bad = word.copy()
        bad[r.choice(255, 40, replace=False)] ^= 0x5A
        assert reedsolomon.correct(bad)[1] is None


# -- frames ---------------------------------------------------------------


def _sent(**changes) -> synth.Balloon:
    return synth.Balloon(
        **{"serial": "S1234567", "lat": 46.7, "lon": 7.2, "alt": 12_345.0, **changes}
    )


def _read(balloon, number=100):
    return rs41.read(synth.frame(balloon, number))


def test_a_frame_gives_position_height_wind_and_time():
    b = _sent(east_ms=12.0, north_ms=-5.0, climb_ms=5.2, time=1_798_000_000.0)
    f = _read(b, 4711)
    assert (f.serial, f.number, f.repaired) == ("S1234567", 4711, 0)
    assert f.lat == pytest.approx(46.7, abs=1e-6)
    assert f.lon == pytest.approx(7.2, abs=1e-6)
    assert f.alt == pytest.approx(12_345, abs=0.05)
    assert f.climb == pytest.approx(5.2, abs=0.02)
    assert f.speed == pytest.approx(13.0, abs=0.02)
    # The balloon drifts with the wind: south-east, so the wind is from the north-west.
    assert f.heading == pytest.approx(math.degrees(math.atan2(12, -5)), abs=0.1)
    assert f.time == pytest.approx(1_798_000_000.0, abs=0.001)
    assert f.satellites == 9
    assert f.battery == pytest.approx(2.7)
    assert not f.encrypted and not f.descending and f.flying


def test_the_newer_position_block_reads_the_same():
    old, new = _read(_sent(climb_ms=-9.0)), _read(_sent(climb_ms=-9.0, firmware="new"))
    assert new.lat == old.lat and new.lon == old.lon and new.alt == old.alt
    assert new.climb == old.climb and new.time == pytest.approx(old.time, abs=0.01)
    assert new.satellites == old.satellites


def test_damaged_bytes_are_repaired_and_counted():
    raw = bytearray(synth.frame(_sent(), 7))
    for i in range(20):  # ten in each of the two interleaved words
        raw[60 + i] ^= 0xA5
    f = rs41.read(bytes(raw))
    assert f.repaired == 20
    assert f.lat == pytest.approx(46.7, abs=1e-6)


def test_past_repair_only_blocks_with_a_good_checksum_count():
    raw = bytearray(synth.frame(_sent(), 7))
    at = 57 + 44  # behind the status block: measurements and GPS information
    for i in range(80):
        raw[at + i] ^= 0xA5
    f = rs41.read(bytes(raw))
    assert f.repaired is None
    assert f.serial == "S1234567"  # the status block is whole
    assert f.lat == pytest.approx(46.7, abs=1e-6)  # and so is the position block
    assert f.time is None and f.counts is None


def test_a_frame_without_a_serial_number_is_no_frame():
    raw = bytearray(synth.frame(_sent(), 7))
    for i in range(len(raw) - 8):
        raw[8 + i] ^= 0xA5
    assert rs41.read(bytes(raw)) is None
    assert rs41.read(b"") is None
    assert rs41.read(bytes(320)) is None


def test_no_position_before_the_gps_has_a_fix():
    raw = synth.frame(_sent(fix=False), 7)
    f = rs41.read(raw)
    assert f.serial == "S1234567"
    assert f.lat is None and f.alt is None and f.speed is None


def test_an_encrypted_sonde_is_named_and_left_alone():
    f = _read(_sent(encrypted=True))
    assert f.encrypted
    assert f.serial == "S1234567"
    assert f.lat is None and f.time is None and f.counts is None


def test_extended_frames_with_an_ozone_sensor():
    raw = synth.frame(_sent(xdata=b"0501ABCDEF0123456789"), 7)
    assert len(raw) == rs41.EXTENDED
    f = rs41.read(raw)
    assert f.lat == pytest.approx(46.7, abs=1e-6)
    assert f.repaired == 0


def test_any_content_behind_a_good_checksum_is_read_without_trouble():
    r = np.random.default_rng(3)
    for i in range(300):
        whole = bytearray(synth.frame(_sent(firmware=("old", "new")[i % 2]), i))
        out = b""
        for kind, data in rs41.blocks(bytes(whole)).items():
            junk = r.integers(0, 256, len(data), np.uint8)
            junk[r.random(len(data)) < 0.3] = (0, 255)[i % 2]
            data = data[:10] + junk[10:].tobytes() if kind == rs41.STATUS else junk.tobytes()
            out += synth.block(kind, data)
        whole[rs41.BLOCKS_AT : rs41.BLOCKS_AT + len(out)] = out
        f = rs41.read(rs41.protect(bytes(whole)))
        assert f.serial == "S1234567"
        json.dumps(rs41.flight([f]), allow_nan=False)


# -- one flight out of many frames ----------------------------------------


def test_a_flight_collects_model_frequency_and_temperature():
    b = _sent(temperature=-41.3, frequency=404_500_000)
    frames = [_read(b, n) for n in range(1000, 1000 + rs41.PAGES)]
    flight = rs41.flight(frames)
    assert flight["model"] == "RS41-SGP"
    assert flight["sent_frequency_hz"] == 404_500_000
    assert flight["temperature_c"] == pytest.approx(-41.3, abs=0.2)
    assert flight["frames"] == rs41.PAGES


def test_no_temperature_without_the_calibration():
    flight = rs41.flight([_read(_sent(), n) for n in (0, 1, 2, 3, 4)])  # pages 0 to 4
    assert flight["temperature_c"] is None
    assert flight["model"] == "RS41"


def test_a_watch_remembers_calibration_between_blocks():
    memory: dict = {}
    b = _sent(temperature=3.0)
    for n in range(0, rs41.PAGES):
        flight = rs41.flight([_read(b, n)], memory)
    assert flight["frames"] == 1
    assert flight["temperature_c"] == pytest.approx(3.0, abs=0.2)
    assert flight["model"] == "RS41-SGP"


def test_the_memory_of_a_long_watch_stays_small():
    memory: dict = {}
    for n in range(3 * rs41.MAX_REMEMBERED):
        rs41.flight([_read(_sent(serial=f"S{n:07d}"), 3)], memory)
    assert len(memory) <= rs41.MAX_REMEMBERED


def test_the_flight_says_where_the_wind_comes_from():
    flight = rs41.flight([_read(_sent(east_ms=10.0, north_ms=0.0))])
    assert flight["wind_ms"] == pytest.approx(10, abs=0.1)
    assert flight["wind_from_deg"] == pytest.approx(270, abs=0.2)


def test_the_track_is_thinned():
    first = _read(_sent())
    frames = [dataclasses.replace(first, alt=300.0 + 5 * n, number=n) for n in range(1500)]
    track = rs41.flight(frames)["track"]
    assert len(track) <= rs41.MAX_TRACK
    assert track[0]["alt_m"] == 300 and track[-1]["alt_m"] == 300 + 5 * 1499


# -- the signal -----------------------------------------------------------


@pytest.mark.parametrize("drift_ppm", [0, 60, -60])
@pytest.mark.parametrize("offset_hz", [0, 1500])
def test_frames_come_out_of_the_signal(drift_ppm, offset_hz):
    frames = [synth.frame(_sent(), n) for n in (5, 6, 7)]
    x = synth.modulate(frames, RATE, snr_db=20, offset_hz=offset_hz, drift_ppm=drift_ppm, seed=3)
    got = receiver.frames(x, RATE)
    assert [b.raw for b in got] == frames
    assert [rs41.read(b.raw).number for b in got] == [5, 6, 7]
    assert np.diff([b.at for b in got]) == pytest.approx([1.0, 1.0], abs=0.002)
    assert [b.centre for b in got] == pytest.approx([offset_hz] * 3, abs=60)


def test_a_weak_signal_is_still_repaired():
    frames = [synth.frame(_sent(), n) for n in range(10)]
    x = synth.modulate(frames, RATE, snr_db=8, seed=4)
    read = [rs41.read(b.raw) for b in receiver.frames(x, RATE)]
    whole = [f for f in read if f and f.repaired is not None]
    assert len(whole) >= 9
    assert sum(f.repaired for f in whole) > 0  # there was something to repair


def test_mirrored_spectrum_and_extended_frames():
    raw = synth.frame(_sent(xdata=b"0501ABCDEF0123456789"), 9)
    x = synth.modulate([raw], RATE, snr_db=20, seed=5)
    assert [b.raw for b in receiver.frames(x.conj(), RATE)] == [raw]


def test_nothing_in_noise_and_silence():
    r = np.random.default_rng(6)
    noise = (r.normal(size=RATE * 5) + 1j * r.normal(size=RATE * 5)).astype(np.complex64)
    assert receiver.frames(noise, RATE) == []
    assert receiver.frames(np.zeros(RATE, np.complex64), RATE) == []
    assert receiver.frames(np.zeros(10, np.complex64), RATE) == []


# -- a whole band slice ---------------------------------------------------


@pytest.fixture(scope="module")
def band(tmp_path_factory):
    """Two balloons, and other signals the scan must not mistake for one."""
    rate, centre = 1_024_000, 403_000_000
    first = _sent(frequency=402_700_000, east_ms=20.0, climb_ms=5.0)
    second = _sent(serial="T7654321", lat=46.2, lon=6.1, alt=28_000, frequency=403_300_000,
                   climb_ms=-25.0)  # fmt: skip
    x = synth.scene([first, second], centre, rate, 6.0, snr_db=22, seed=7)
    path = tmp_path_factory.mktemp("band") / "band"
    return sigmf_io.write_samples(path, x, rate, centre)


def test_the_scan_finds_every_balloon(band):
    res = scan.survey(band)
    assert [s["serial"] for s in res["sondes"]] == ["S1234567", "T7654321"]
    a, b = res["sondes"]
    assert a["frequency_hz"] == pytest.approx(402_700_000, abs=100)
    assert b["frequency_hz"] == pytest.approx(403_300_000, abs=100)
    assert a["frames"] >= 5 and b["frames"] >= 5
    assert a["phase"] == "climbing" and b["phase"] == "falling"
    assert (a["lat"], a["lon"]) == pytest.approx((46.7, 7.2), abs=0.002)
    assert res["note"] == ""
    json.dumps(res, allow_nan=False)


def test_a_long_recording_is_read_in_pieces(tmp_path, monkeypatch):
    b = _sent(frequency=403_000_000, climb_ms=5.0)
    x = synth.scene([b], 403e6, RATE, 14.0, snr_db=22, seed=8)
    meta = sigmf_io.write_samples(tmp_path / "long", x, RATE, 403e6)
    whole = scan.survey(meta)
    monkeypatch.setattr(scan, "PIECE_S", 3.0)
    pieces = scan.survey(meta)
    assert whole["sondes"][0]["frames"] == 14
    # Every frame once, also those on the edge of a piece.
    assert pieces["sondes"][0]["frames"] == 14
    assert pieces["sondes"][0]["track"] == whole["sondes"][0]["track"]


def test_an_empty_band_says_what_to_try(tmp_path):
    x = synth.scene([], 403e6, 256_000, 2.5, snr_db=20, seed=9)
    meta = sigmf_io.write_samples(tmp_path / "empty", x, 256_000, 403e6)
    res = scan.survey(meta)
    assert res["sondes"] == []
    assert "twice a day" in res["note"]


@pytest.mark.parametrize("most", [0, 33])
def test_the_number_of_signals_is_bounded(band, most):
    with pytest.raises(ValueError, match="1 to"):
        scan.survey(band, most)


def test_too_short_a_recording(tmp_path):
    meta = sigmf_io.write_samples(tmp_path / "s", np.zeros(4800, np.complex64), RATE, 403e6)
    with pytest.raises(ValueError, match="2 s"):
        scan.survey(meta)


def test_the_self_test_passes():
    res = demo.demo()
    assert res["ok"], res["checks"]


# -- the experiment -------------------------------------------------------


def test_the_experiment_reads_a_recording(band):
    res = radiosonde.run(str(band), {})
    assert res["count"] == 2 and res["frequency_hz"] == 403_000_000
    assert len(res["sondes"][0]["track"]) >= 5
    with pytest.raises(ValueError, match="whole number"):
        radiosonde.run(str(band), {"max": "many"})


def test_a_live_watch_prints_each_balloon_for_the_map():
    b = _sent(frequency=403_000_000, temperature=-20.0)
    blocks = []
    for i in range(2):  # calibration pages 3 to 6 are split over two blocks
        sent = [synth.frame(synth.moved(b, 3 * i + s), 2 + 3 * i + s) for s in range(3)]
        blocks.append((synth.modulate(sent, RATE, 22, seed=i), RATE, 403e6))
    out: list[dict] = []
    assert live.run_iq("radiosonde", radiosonde, iter(blocks), {}, emit=out.append) == 2
    assert [m["event"] for m in out] == ["invent", "radiosonde"] * 2
    first, second = out[1], out[3]
    assert {k: second[k] for k in ("type", "serial")} == {"type": "radiosonde", "serial": b.serial}
    assert (second["lat"], second["lon"]) == pytest.approx((46.7, 7.2), abs=0.002)
    assert second["alt"] == pytest.approx(12_345 + 25, abs=3)  # five seconds at 5 m/s
    assert second["freq"] == pytest.approx(403e6, abs=200)
    assert second["vel_h"] == pytest.approx(10, abs=0.1) and second["vel_v"] == pytest.approx(5)
    printed = json.loads(json.dumps(rounded(second)))
    assert (printed["lat"], printed["lon"]) == (second["lat"], second["lon"])  # to the metre
    assert first["temperature_c"] is None  # the watch still collects the calibration
    assert second["temperature_c"] == pytest.approx(-20, abs=0.2)
    assert "track" not in out[2]["result"]["sondes"][0]  # the stored lines are the track


def test_an_encrypted_sonde_never_reaches_the_map():
    sent = [synth.frame(_sent(encrypted=True), n) for n in range(3)]
    out: list[dict] = []
    x = synth.modulate(sent, RATE, 22, seed=1)
    live.run_iq("radiosonde", radiosonde, iter([(x, RATE, 403e6)]), {}, emit=out.append)
    assert [m["event"] for m in out] == ["invent"]
    assert out[0]["result"]["sondes"][0]["encrypted"] is True


# -- a real balloon -------------------------------------------------------

SAMPLES = Path(os.environ.get("SDR_SAMPLES", "/nonexistent"))
real = pytest.mark.skipif(not SAMPLES.is_dir(), reason="SDR_SAMPLES: see scripts/ci/recordings.sh")


def _recorded(name: str) -> list[bytes]:
    with wave.open(str(SAMPLES / name)) as w:
        kind, zero = (np.uint8, 128) if w.getsampwidth() == 1 else (np.int16, 0)
        audio = np.frombuffer(w.readframes(w.getnframes()), kind)[:: w.getnchannels()]
        return [b.raw for b in receiver.frames_in(audio.astype(float) - zero, w.getframerate())]


@real
@pytest.mark.parametrize(
    "name, serial, frames, degrees",
    [
        ("rs41pre_20150802.wav", "L1830070", 60, (-52, -50)),
        ("20140717_402MHz.wav", "K1930308", 120, (-45, -40)),
    ],
)
def test_published_recordings_of_real_balloons(name, serial, frames, degrees):
    read = [rs41.read(raw) for raw in _recorded(name)]
    assert len(read) == frames
    assert {f.serial for f in read} == {serial}
    assert [f.number - read[0].number for f in read] == list(range(frames))
    # Position and speed are separate fields. They have to agree with each other.
    for a, b in itertools.pairwise(read):
        moved = geo.Frame(a.lat, a.lon, a.alt).enu(b.lat, b.lon, b.alt)
        assert abs(moved[2] - (a.climb + b.climb) / 2) < 5
        assert abs(math.hypot(moved[0], moved[1]) - (a.speed + b.speed) / 2) < 5
        assert b.time - a.time == pytest.approx(1)
    flight = rs41.flight(read)
    assert flight["model"] == "RS41-SG"
    temperatures = [p["temperature_c"] for p in flight["track"]]
    assert degrees[0] < min(temperatures) and max(temperatures) < degrees[1]


@real
def test_a_published_encrypted_recording_bit_for_bit():
    """bazjo's recording comes with the frames another decoder read from it, not repaired."""
    other = [
        bytes.fromhex(line)
        for line in (SAMPLES / "RS41-SGM_N5140102_Zilog.txt").read_text().split()
    ]
    mine = _recorded("RS41-SGM_N5140102.wav")
    assert len(other) == 41
    # Each reading has a damaged byte or two. Repaired, both are the same to the last bit.
    assert mine != [raw[: rs41.FRAME] for raw in other]
    repaired = [rs41.correct(raw) for raw in mine]
    assert repaired != [(raw, 0) for raw in mine]
    assert [f for f, _ in repaired] == [rs41.correct(raw[: rs41.FRAME])[0] for raw in other]
    assert all(rs41.read(raw).encrypted and rs41.read(raw).lat is None for raw in mine)
