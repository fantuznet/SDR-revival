"""Where every signal of a recorded pass was (sdrdsp/doppler.py), on made-up passes."""

import json
import struct
import zlib

import numpy as np
import pytest

from sdrdsp import afsk, doppler, downlink, g3ruh, sigmf_io
from sdrdsp.__main__ import main

RATE = 125_000
FM = 48_000
MIDDLE = 437.6e6
SECONDS = 60
STEP = 5.0
SHARE = 2.2e-5 * np.tanh(-(np.arange(0, SECONDS + STEP, STEP) - 30) / 15)  # 19 kHz in all


def burst(frames: int = 2) -> np.ndarray:
    data = [afsk.ax25_frame("N0CALL", "CQ", f"telemetry {k} " + "x" * 60) for k in range(frames)]
    wave = g3ruh.modulate(data, FM)
    return 3000 * wave / np.abs(wave).max()


def sky(bursts=(), carriers=(), offset=25e3, snr=0.0, noise=1.0, seed=2) -> np.ndarray:
    """Bursts at 9600 baud `offset` from the middle with the shift of SHARE, `snr` dB
    over the noise in 12.5 kHz, and steady carriers (offset, dB)."""
    rng = np.random.default_rng(seed)
    t = np.arange(SECONDS * RATE) / RATE
    x = noise * (rng.normal(size=t.size) + 1j * rng.normal(size=t.size)) / np.sqrt(2)
    path = (MIDDLE + offset) * downlink.Doppler(STEP, SHARE).path(t) + offset * t
    wave = burst()
    for start in bursts:
        a = round(start * RATE)
        n = min(t.size - a, wave.size * RATE // FM)
        turns = np.interp(np.arange(n) / RATE, np.arange(wave.size) / FM, np.cumsum(wave) / FM)
        amp = np.sqrt(10 ** (snr / 10) * 12_500 / RATE)
        x[a : a + n] += amp * np.exp(2j * np.pi * np.mod(turns + path[a : a + n], 1))
    for hz, db in carriers:
        x += np.sqrt(10 ** (db / 10) * 12_500 / RATE) * np.exp(2j * np.pi * np.mod(hz * t, 1))
    return (x / 12).astype(np.complex64)


def record(folder, samples, rate=RATE):
    return sigmf_io.write_samples(folder / "pass", samples, rate, MIDDLE, "ci16_le")


def at(t: float, offset: float = 25e3) -> float:
    return offset + (MIDDLE + offset) * float(np.interp(t, np.arange(SHARE.size) * STEP, SHARE))


def test_two_tones_are_one_signal_between_them():
    """Slow data sends two lines; neither is where the satellite's frequency is."""
    line = [10.0, 0, 30.0, 12.0, 300]
    two = [[10.0, -1200.0, *line[2:]], [10.1, 1210.0, *line[2:]]]
    (middle,) = doppler._pairs(two)
    assert middle[0] == pytest.approx(10.05) and abs(middle[1] - 5) < 1
    assert 2400 < middle[4] < 3100
    # Too far apart, at different times, not alike, or wide: two signals.
    for other in (
        [10.0, 9000.0, *line[2:]],
        [12.0, 1200.0, *line[2:]],
        [10.0, 1200.0, 30.0, 25.0, 300],
        [10.0, 1200.0, 30.0, 12.0, 4000],
    ):
        assert doppler._pairs([two[0], other]) == []


def test_a_transmitter_far_from_the_middle_is_seen(tmp_path):
    """The two of the ISS are 137 kHz to each side of one recording of 500 kHz (#627)."""
    rate, seconds = 500_000, 12
    t = np.arange(seconds * rate) / rate
    rng = np.random.default_rng(4)
    x = (rng.normal(size=t.size) + 1j * rng.normal(size=t.size)) / np.sqrt(2)
    for hz in (-137_500, 137_500):
        x += 0.3 * np.exp(2j * np.pi * np.mod(hz * t - 100 * t**2, 1))
    got = doppler.measure(record(tmp_path, (x / 12).astype(np.complex64), rate))
    for hz in (-137_500, 137_500):
        near = [k for k in got["looks"] if abs(k[1] - (hz - 200 * k[0])) < 150]
        assert len(near) >= 10


def test_bursts_are_found_along_their_curve(tmp_path):
    starts = np.arange(3, 58, 6.0)
    got = doppler.measure(record(tmp_path, sky(starts, snr=-2.0)), tmp_path / "p.png")
    assert got["middle"] == MIDDLE and got["seconds"] == SECONDS
    errors = []
    for start in starts:
        near = [p for p in got["looks"] if 0 <= p[0] - start < 0.6 and abs(p[1] - at(p[0])) < 600]
        assert near, f"nothing at {start} s"
        best = max(near, key=lambda p: p[3])
        errors.append(best[1] - at(best[0]))
        assert abs(errors[-1]) < 5 * best[2] + 60
    assert np.sqrt(np.mean(np.square(errors))) < 150  # of a signal 14 kHz wide


def test_noise_and_steady_lines_give_next_to_nothing(tmp_path):
    samples = sky(carriers=[(-20e3, 5), (0.0, 25)])
    got = doppler.measure(record(tmp_path, samples))
    assert len(got["looks"]) < 6 and "picture" not in got


def test_a_silent_recording_and_a_short_one(tmp_path):
    zeros = np.zeros(RATE * 5, np.complex64)
    assert doppler.measure(record(tmp_path, zeros))["looks"] == []
    with pytest.raises(ValueError):
        doppler.measure(record(tmp_path, zeros[:200]))


def test_the_picture_says_where_it_is(tmp_path, capsys):
    meta = record(tmp_path, sky([20.0], snr=6.0))
    main(["doppler", str(meta), "--picture", str(tmp_path / "p.png"), "--json"])
    got = json.loads(capsys.readouterr().out)
    pic = got["picture"]
    blob = (tmp_path / "p.png").read_bytes()
    width, height = struct.unpack(">II", blob[16:24])
    assert (pic["width"], pic["height"]) == (width, height)
    size = blob.index(b"IDAT")
    raw = zlib.decompressobj().decompress(blob[size + 4 :])
    grey = np.frombuffer(raw, np.uint8).reshape(height, width + 1)[:, 1:]
    column = int(20.3 / pic["end_s"] * width)
    hz = np.linspace(pic["top_hz"], pic["bottom_hz"], height)
    bright = hz[grey[:, column] > 30]
    assert bright.size and abs(np.median(bright) - at(20.3)) < 2500


def test_words_for_people(tmp_path, capsys):
    main(["doppler", str(record(tmp_path, sky([10.0, 40.0], snr=8.0)))])
    out = capsys.readouterr().out
    assert "looks at signals in 60 s" in out and "437.63" in out
    with pytest.raises(SystemExit, match="sdrdsp doppler"):
        main(["doppler", str(tmp_path / "nothing.sigmf-meta")])
