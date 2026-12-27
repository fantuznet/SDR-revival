"""trunk-id: the name of a radio system from its waveform, on weak and on idle channels too."""

import numpy as np
import pytest

from sdrdsp.dmr import synth as dmr
from sdrdsp.inventions import trunk_id
from sdrdsp.inventions._common import fft_filter
from sdrdsp.tetra import synth as tetra
from sdrdsp.tetrapol import phy
from sdrdsp.tetrapol import synth as tetrapol

RATE = 96_000
UNCLEAR = "unclear"


def _noise(seconds=4.0, seed=1):
    r = np.random.default_rng(seed)
    n = int(seconds * RATE)
    return (r.normal(size=n) + 1j * r.normal(size=n)) / np.sqrt(2)


def _named(x, rate=RATE, width=25e3):
    return trunk_id.identify(fft_filter(x, rate, -width / 2, width / 2), rate)


def _weak(kind, snr_db, seconds=4.0):
    """A made-up signal in noise, snr_db over the noise in 25 kHz."""
    x, rate = trunk_id.simulate(kind, 1, seconds, snr_db=200)
    x = x[: int(seconds * RATE)]
    level = np.mean(np.abs(x) ** 2) * 10 ** (-snr_db / 10) * rate / 25e3
    return x + _noise(len(x) / RATE) * np.sqrt(level)


@pytest.mark.parametrize("seconds", [0.1, 1.0, 5.0])
@pytest.mark.parametrize("width", [12.5e3, 25e3, 96e3])
def test_noise_is_no_radio_system(width, seconds):
    for seed in range(5):
        got = _named(_noise(seconds, seed), width=width)
        assert got["system"].startswith(UNCLEAR) and got["confidence"] == "low"


@pytest.mark.parametrize("kind", trunk_id.KINDS)
def test_a_weak_signal_is_named_right_or_not_at_all(kind):
    got = _named(_weak(kind, 10))
    assert got["system"].startswith(trunk_id.KINDS[kind]), got
    for snr_db in (8, 6, 4, 2, 0, -5):
        got = _named(_weak(kind, snr_db))
        assert got["system"].startswith((trunk_id.KINDS[kind], UNCLEAR)), (snr_db, got)


def test_a_channel_at_rest_repeats_one_frame_of_any_kind():
    r = np.random.default_rng(5)
    for snr_db in (30, 14):
        for _ in range(10):
            frame = r.integers(0, 2, 160).astype(np.uint8)
            x = phy.modulate(np.tile(frame, 40))  # 0.8 s
            level = 10 ** (-snr_db / 10) * phy.WORK_RATE / 8000 / 2
            x = x + (r.normal(size=len(x)) + 1j * r.normal(size=len(x))) * np.sqrt(level)
            assert _named(x, phy.WORK_RATE)["system"].startswith("TETRAPOL")


def test_a_tone_is_a_carrier_and_a_whistle_no_data():
    t = np.arange(RATE) / RATE
    x = np.exp(2j * np.pi * 300 * t) + 0.1 * _noise(1.0)
    assert _named(x)["system"] == "a carrier without modulation"
    whistle = np.exp(1j * 1.5 * np.sin(2 * np.pi * 1500 * t)) + 0.1 * _noise(1.0)
    assert not _named(whistle)["system"].startswith("MPT1327")


def test_a_strong_signal_that_fades_is_not_called_weak():
    t = np.arange(4 * RATE) / RATE
    r = np.random.default_rng(2)
    voice = fft_filter(r.normal(size=len(t)), RATE, 300, 3000)
    x = np.exp(2j * np.pi * np.cumsum(1500 * voice / np.std(voice)) / RATE)
    x = x * (1 + 0.8 * np.sin(2 * np.pi * 3 * t)) + 0.35 * _noise()
    got = _named(x)
    assert got["system"] == "analogue FM" and got["envelope_variation"] > trunk_id.WEAK


@pytest.mark.parametrize("snr_db", [30, 10, 5])
@pytest.mark.parametrize("offset_hz", [0, -1500])
def test_a_tetra_base_station_is_known_by_its_symbol_clock(snr_db, offset_hz):
    cell = tetra.Cell()
    x = tetra.iq(tetra.slot_bits(cell, 4.0), 144_000.0, offset_hz, snr_db)
    got = _named(x, 144_000)
    assert got["system"].startswith("TETRA ") and got["confidence"] == "high"


@pytest.mark.parametrize("used", [1.0, 0.5, 0.0])
def test_a_tetrapol_channel_is_known_whether_it_is_in_use_or_not(used):
    """An idle channel repeats its frames: lines at every 50 Hz, also at 4800 and at 100 Hz."""
    hz = 392e6
    for snr_db, off in ((40, 0), (14, 700), (8, -700)):
        x = tetrapol.scene([tetrapol.Carrier(hz + off, used=used)], hz, RATE, 4.0, snr_db)
        got = _named(x)
        assert got["system"].startswith("TETRAPOL"), (snr_db, got)
        assert got["symbol_rate"] == pytest.approx(8000, abs=2)


@pytest.mark.parametrize("slots", [("voice", "voice"), ("control", "voice"), ("idle", "idle")])
def test_a_dmr_repeater_is_data_at_4800_symbols_a_second_also_when_idle(slots):
    hz, rate = 460e6, 2.5 * RATE
    channel = dmr.Channel(freq_hz=hz, slots=slots)
    for snr_db in (30, 15):
        got = _named(dmr.scene([channel], hz, rate, 3.0, snr_db), rate)
        assert "DMR repeater" in got["system"], (snr_db, got)
    got = _named(dmr.scene([channel], hz, rate, 3.0, 6), rate)
    assert got["system"].startswith(UNCLEAR)
