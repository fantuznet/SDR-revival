"""9600 baud packets (sdrdsp/g3ruh.py) and Morse beacons (sdrdsp/cw.py) of satellites."""

import difflib
import os
import wave
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import afsk, afsk_rx, cw, g3ruh, morse

RATE = 48_000
SAMPLES = Path(os.environ.get("SDR_SAMPLES", "/nonexistent"))
real = pytest.mark.skipif(not SAMPLES.is_dir(), reason="needs scripts/ci/recordings.sh")
FRAMES = [afsk.ax25_frame("N0CALL", "CQ", f"telemetry {i:03d} {'x' * 7 * i}") for i in range(12)]


def through_radio(audio: np.ndarray, noise_db: float | None, seed=1) -> np.ndarray:
    """FM audio of a 9600 baud signal after a 12.5 kHz receiver; dB per bit (Eb/N0)."""
    rng = np.random.default_rng(seed)
    iq = np.exp(2j * np.pi * np.cumsum(3000 * audio) / RATE)
    if noise_db is not None:
        sigma = np.sqrt(RATE / 9600 * 10 ** (-noise_db / 10) / 2)
        iq = iq + sigma * (rng.normal(size=iq.size) + 1j * rng.normal(size=iq.size))
    f = np.abs(np.fft.fftfreq(iq.size, 1 / RATE))
    iq = np.fft.ifft(np.fft.fft(iq) * np.clip((7000 - f) / 1500, 0, 1))
    return (np.angle(iq[1:] * np.conj(iq[:-1])) * RATE / 2 / np.pi / 3000).astype(np.float32)


# -- packets --------------------------------------------------------------------


@pytest.mark.parametrize("ppm, sign", [(0, 1), (300, -1), (-300, 1)])
def test_every_packet_of_a_clear_signal(ppm, sign):
    """Whatever the transmitter's clock and the side the frequency moves to."""
    audio = g3ruh.modulate(FRAMES, RATE * (1 + ppm * 1e-6))
    got = g3ruh.decode_audio(sign * through_radio(audio, 16) + 0.2, RATE, t0=100.0)
    assert [r["frame"] for r in got] == [f[:-2] for f in FRAMES]
    assert not any(r["repaired"] for r in got)
    assert got[0]["src"] == "N0CALL" and got[0]["info"].startswith("telemetry 000")
    assert 100 < got[0]["time"] < got[-1]["time"] < 100 + audio.size / RATE


def test_weak_packets_and_no_false_ones():
    audio = np.concatenate([g3ruh.modulate(FRAMES, RATE)] * 3)
    got = [r["frame"] for r in g3ruh.decode_audio(through_radio(audio, 11.5), RATE)]
    assert len(got) >= 33
    assert set(got) <= {f[:-2] for f in FRAMES}
    noise = through_radio(np.zeros(40 * RATE, np.float32), -40)
    assert g3ruh.decode_audio(noise, RATE) == []


def test_slower_packets_and_a_missing_end():
    assert len(g3ruh.decode_audio(g3ruh.modulate(FRAMES[:3], RATE, 4800), RATE, 4800)) == 3
    # The transmitter stops with the last check byte, before the closing flag.
    one = g3ruh.modulate(FRAMES[:1], RATE, gap_s=0.05)
    bits = len(afsk._hdlc_bits(FRAMES[0], flags=40))
    flags = bits - len(afsk._hdlc_bits(FRAMES[0], flags=0)) - 40 * 8
    assert flags == 0
    end = round(0.05 * RATE + (bits - _closing(FRAMES[0])) * RATE / 9600)
    one[end:] = 0
    (got,) = g3ruh.decode_audio(through_radio(one, 25), RATE)
    assert got["frame"] == FRAMES[0][:-2]


def _closing(frame: bytes) -> int:
    """Bits behind the frame: _hdlc_bits closes it with flags."""
    text = "".join(map(str, afsk._hdlc_bits(frame, flags=40)))
    n = 0
    while text.endswith("01111110"):
        text, n = text[:-8], n + 8
    return n


def test_a_name_with_a_hyphen_counts_for_satellites_only():
    def address(name, last):
        return bytes(ord(c) << 1 for c in name.ljust(6)) + bytes([0x60 | last])

    body = address("GS-H20", 0) + address("KOYO", 1) + b"\x03\xf0hello"
    assert afsk_rx.ax25_decode(body) is None
    assert afsk_rx.ax25_decode(body, afsk_rx.NAME)["dst"] == "GS-H20"


@real
@pytest.mark.parametrize("name, src, count", [("koyo.wav", "KOYOSC", 3), ("us01.wav", "CQ", 1)])
def test_published_satellite_packets(name, src, count):
    with wave.open(str(SAMPLES / name), "rb") as w:
        rate = w.getframerate()
        audio = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
    got = g3ruh.decode_audio(audio, rate)
    assert [r["src"] for r in got] == [src] * count


# -- Morse ------------------------------------------------------------------------

TEXT = "DE RS44 RS44 UBAT 14.2V TEMP 21C DE RS44"


def keyed(text: str, wpm: float, offset: float, drift: float = 0.0) -> np.ndarray:
    env = morse.envelope(text, wpm, cw.RATE)
    env = np.concatenate((np.zeros(24_000), env, np.zeros(24_000)))
    t = np.arange(env.size) / cw.RATE
    return env * np.exp(2j * np.pi * (offset * t + drift * t * t / 2))


def noisy(x: np.ndarray, db: float, seed=1) -> np.ndarray:
    """With noise, `db` below the carrier in 500 Hz."""
    rng = np.random.default_rng(seed)
    sigma = np.sqrt(cw.RATE / 500 * 10 ** (-db / 10) / 2)
    return x + sigma * (rng.normal(size=x.size) + 1j * rng.normal(size=x.size))


@pytest.mark.parametrize("wpm, db", [(12, 0), (20, 2), (30, 5)])
def test_a_beacon_anywhere_in_the_channel(wpm, db):
    (got,) = cw.decode(noisy(keyed(TEXT, wpm, -1700, drift=3), db))
    assert got["text"] == TEXT and got["wpm"] == pytest.approx(wpm, abs=1)
    assert got["time"] == pytest.approx(3, abs=0.2)
    assert got["offset_hz"] == pytest.approx(-1700 + 3 * (3 + got["seconds"] / 2), abs=25)


def test_a_fading_beacon_keeps_most_of_its_letters():
    x = keyed(TEXT, 20, 500)
    x = x * (0.65 + 0.35 * np.sin(2 * np.pi * np.arange(x.size) / cw.RATE / 9))
    (got,) = cw.decode(noisy(x, 9))
    assert difflib.SequenceMatcher(None, got["text"], TEXT, False).ratio() > 0.9


def test_noise_carriers_and_data_are_no_morse():
    rng = np.random.default_rng(4)
    n = 60 * int(cw.RATE)
    t = np.arange(n) / cw.RATE
    quiet = noisy(np.zeros(n), 0)
    steady = 40 * np.exp(2j * np.pi * 500 * t)
    fsk = 40 * np.exp(2j * np.pi * np.cumsum(np.repeat(rng.integers(0, 2, n // 8) - 0.5, 8)) / 8)
    blink = (np.sin(2 * np.pi * 3 * t) > -0.3).astype(float)
    for x in (0, steady, steady * (np.sin(t) > 0), steady * blink, fsk * (np.sin(9 * t) > 0)):
        assert cw.decode(quiet + x) == []
