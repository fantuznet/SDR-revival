"""SSTV pictures out of FM audio (sdrdsp/sstv.py): made-up pictures, and one real recording."""

import math
import os
import struct
import wave
import zlib
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import sstv

RATE = 24_000
SAMPLES = Path(os.environ.get("SDR_SAMPLES", "/nonexistent"))
real = pytest.mark.skipif(not SAMPLES.is_dir(), reason="needs scripts/ci/recordings.sh")


def card(mode: sstv.Mode) -> np.ndarray:
    """Slow colour changes and a few hard edges, no letters."""
    y, x = np.mgrid[0 : mode.height, 0 : mode.width]
    red = x * 255 / (mode.width - 1)
    green = y * 255 / (mode.height - 1)
    blue = ((x // (mode.width // 8)) % 2) * 180 + 30
    return np.stack([red, green, blue], -1).astype(np.uint8)


def heard(hz: np.ndarray, noise_db: float, seed=1) -> np.ndarray:
    """FM audio of a tone after a receiver 12 kHz wide, `noise_db` over the noise in it."""
    rng = np.random.default_rng(seed)
    fm = sstv.sound(hz, RATE) * 3000
    iq = np.exp(2j * np.pi * np.cumsum(fm) / RATE)
    sigma = math.sqrt(RATE / 12_000 * 10 ** (-noise_db / 10) / 2)
    iq = iq + sigma * (rng.normal(size=iq.size) + 1j * rng.normal(size=iq.size))
    n = iq.size
    f = np.abs(np.fft.fftfreq(n, 1 / RATE))
    iq = np.fft.ifft(np.fft.fft(iq) * np.clip((6600 - f) / 1200, 0, 1))
    return np.angle(iq[1:] * np.conj(iq[:-1])).astype(np.float32)


def off(got: sstv.Picture, sent: np.ndarray) -> float:
    return float(np.abs(got.pixels.astype(int) - sent[: got.pixels.shape[0]]).mean())


@pytest.mark.parametrize("name", ["Robot 36", "Robot 72", "PD 120", "Martin 1", "Scottie 2"])
def test_a_picture_comes_back_with_its_mode_and_colours(name):
    mode = sstv.mode_named(name)
    sent = card(mode)
    hz = sstv.encode(sent, mode, RATE)
    quiet = np.full(RATE // 2, 1900.0)
    (got,) = sstv.decode(sstv.sound(np.concatenate((quiet, hz, quiet)), RATE), RATE)
    assert got.mode.name == name and got.header
    assert got.pixels.shape == (mode.height, mode.width, 3)
    assert got.share > 0.98
    assert off(got, sent) < 8


def test_a_weak_picture_is_whole_at_eight_decibels():
    mode = sstv.mode_named("Robot 36")
    sent = card(mode)
    (got,) = sstv.decode(heard(sstv.encode(sent, mode, RATE), 8), RATE)
    assert got.header and got.share > 0.95
    assert off(got, sent) < 40


def test_a_pass_that_begins_inside_a_picture_and_a_slow_clock():
    mode = sstv.mode_named("Robot 36")
    sent = card(mode)
    hz = sstv.encode(sent, mode, RATE)[round(12 * RATE) :]
    slow = np.interp(np.arange(round(hz.size * 1.0003)) / 1.0003, np.arange(hz.size), hz)
    (got,) = sstv.decode(sstv.sound(slow, RATE), RATE)
    assert not got.header and 0.6 < got.share < 0.72
    # The part that was sent, upright: a slanted one would be off by up to 12 pixels.
    part = sent[-got.pixels.shape[0] :].astype(int)
    assert np.abs(got.pixels.astype(int) - part).mean() < 14


def test_noise_speech_and_packets_are_no_pictures():
    rng = np.random.default_rng(2)
    n = 40 * RATE
    t = np.arange(n) / RATE
    noise = rng.normal(size=n).astype(np.float32)
    tones = np.sin(
        2 * np.pi * np.cumsum(np.repeat(rng.integers(0, 2, n // 20) * 1000 + 1200, 20)) / RATE
    )
    voice = np.sin(2 * np.pi * 150 * t + 4 * np.sin(2 * np.pi * 3 * t)) * (
        np.sin(2 * np.pi * 2 * t) > 0
    )
    for audio in (noise, tones.astype(np.float32), (voice + 0.05 * noise).astype(np.float32)):
        assert sstv.decode(audio, RATE) == []


def test_png_is_one_a_browser_reads():
    pixels = card(sstv.mode_named("Robot 36"))[:5, :7]
    data = sstv.png(pixels)
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", data[16:24]) == (7, 5)
    body = data[data.index(b"IDAT") + 4 :]
    size = struct.unpack(">I", data[data.index(b"IDAT") - 4 : data.index(b"IDAT")])[0]
    rows = np.frombuffer(zlib.decompress(body[:size]), np.uint8).reshape(5, 22)
    assert not rows[:, 0].any() and np.array_equal(rows[:, 1:].reshape(5, 7, 3), pixels)


@real
def test_a_published_martin_picture():
    with wave.open(str(SAMPLES / "m1.wav"), "rb") as w:
        rate, channels = w.getframerate(), w.getnchannels()
        audio = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32)[::channels]
    (got,) = sstv.decode(audio, rate)
    assert got.mode.name == "Martin 1" and got.header
    assert got.rows >= 250
    # Neighbouring lines of a real picture look alike; of noise they do not.
    grey = got.pixels.mean(axis=2)
    assert np.abs(np.diff(grey, axis=0)).mean() < 0.35 * grey.std()
