"""The fast FFTs, filters and correlations give what the plain formulas give."""

from __future__ import annotations

import io

import numpy as np
import pytest

from sdrdsp import fastfft, iqscan
from sdrdsp.dmr import decoder, link
from sdrdsp.tetra import coding, phy

RNG = np.random.default_rng(20261225)


def noise(*shape) -> np.ndarray:
    return (RNG.normal(size=shape) + 1j * RNG.normal(size=shape)).astype(np.complex64)


@pytest.fixture(params=["scipy", "numpy"])
def engine(request, monkeypatch):
    """Both engines: the dashboard's own Python may have no scipy."""
    if request.param == "scipy":
        pytest.importorskip("scipy.fft")
    else:
        monkeypatch.setattr(fastfft, "backend", lambda: (np.fft, {}))
    fastfft._chosen.cache_clear()
    yield request.param
    fastfft._chosen.cache_clear()


def test_transforms_match_numpy_and_stay_in_single_precision(engine):
    x = noise(3, 960)
    for got, want in (
        (fastfft.fft(x), np.fft.fft(x)),
        (fastfft.ifft(x, axis=0), np.fft.ifft(x, axis=0)),
        (fastfft.rfft(x.real), np.fft.rfft(x.real)),
    ):
        assert got.dtype == np.complex64
        np.testing.assert_allclose(got, want, atol=1e-4 * np.abs(want).max())
    power = fastfft.power(x)
    assert power.dtype == np.float32
    np.testing.assert_allclose(power, np.abs(np.fft.fft(x)) ** 2, rtol=1e-3, atol=1e-2)


def test_transforms_leave_their_input_alone(engine):
    x = noise(4, 256)
    before = x.copy()
    fastfft.power(x)
    fastfft.ifft(x)
    np.testing.assert_array_equal(x, before)


def test_double_precision_stays_double(engine):
    x = noise(512).astype(complex)
    assert fastfft.fft(x).dtype == np.complex128
    np.testing.assert_allclose(fastfft.fft(x), np.fft.fft(x), atol=1e-10)


def test_thread_count_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("SDRDSP_FFT_THREADS", "3")
    assert fastfft.threads() == 3
    monkeypatch.setenv("SDRDSP_FFT_THREADS", "0")
    assert fastfft.threads() == 1
    monkeypatch.delenv("SDRDSP_FFT_THREADS")
    assert 1 <= fastfft.threads() <= 4


@pytest.mark.parametrize("samples, taps", [(1000, 65), (1000, 64), (20, 65)])
def test_filter_same_is_convolve_same(samples, taps):
    x, h = noise(samples), RNG.normal(size=taps)
    np.testing.assert_allclose(fastfft.filter_same(x, h), np.convolve(x, h, mode="same"), atol=1e-5)
    np.testing.assert_array_equal(
        fastfft.filter_same(x.real, h), np.convolve(x.real, h, mode="same")
    )


def test_rm3014_batch_decodes_like_one_by_one():
    bits = RNG.integers(0, 2, (50, 14), dtype=np.uint8)
    soft = np.array([2.0 * coding.rm3014_encode(b) - 1 for b in bits])
    for row in soft:  # three wrong bits: within what the code repairs
        row[RNG.choice(30, 3, replace=False)] *= -1
    got, errors = coding.rm3014_decode_many(soft)
    np.testing.assert_array_equal(got, bits)
    np.testing.assert_array_equal(errors, 3)
    for row, want in zip(soft, bits, strict=True):
        one, count = coding.rm3014_decode(row)
        assert count == 3 and one.dtype == np.uint8
        np.testing.assert_array_equal(one, want)


def test_symbol_means_match_a_sparse_filter():
    hz = 2000 * RNG.normal(size=3000)
    count = 24
    kernel = np.zeros((count - 1) * decoder.SPS + 1)
    kernel[:: decoder.SPS] = 1 / count
    mean, variance = decoder._symbol_means(hz, count)
    want = np.correlate(hz, kernel, "valid")
    np.testing.assert_allclose(mean, want, atol=1e-6)
    np.testing.assert_allclose(variance, np.correlate(hz**2, kernel, "valid") - want**2, atol=1e-3)


@pytest.mark.parametrize("start", range(500, 508))  # every timing phase
@pytest.mark.parametrize("polarity", [1, -1])
def test_dmr_sync_word_is_found_where_it_is(start, polarity):
    pattern = next(iter(link.SYNC.values()))
    # Noise of its own: with the shared one it hangs on which tests ran before in this process.
    noise_hz = 100 * np.random.default_rng([start, polarity > 0]).normal(size=3000)
    hz = noise_hz + 150  # a radio slightly off
    at = start + decoder.SPS * np.arange(len(pattern))
    hz[at] += polarity * 1944 * pattern
    hits = decoder._hits(hz, pattern, *decoder._symbol_means(hz, len(pattern)))
    assert hits, "no sync word found"
    sample, level, offset = max(hits, key=lambda hit: hit[1])
    assert sample == start
    assert level == pytest.approx(1944, abs=100)  # a size, whatever the polarity
    assert offset == pytest.approx(150, abs=60)


def test_dmr_recording_shorter_than_a_sync_word_is_no_channel():
    assert decoder._read(np.zeros(24 * decoder.SPS - 1)) is None


@pytest.mark.parametrize("offset_hz", [0, 31_000, -400_000, 470_000])
@pytest.mark.parametrize("out_rate", [36_000, 144_000])
def test_band_from_spectrum_shifts_and_resamples(offset_hz, out_rate):
    rate, n = 1_000_000, 50_000
    tone = offset_hz + 5_000
    x = np.exp(2j * np.pi * tone / rate * np.arange(n))
    y = phy.band_from_spectrum(np.fft.fft(x), rate, offset_hz, out_rate)
    want = np.exp(2j * np.pi * 5_000 / out_rate * np.arange(len(y)))
    assert len(y) == round(n * out_rate / rate)
    np.testing.assert_allclose(y, want, atol=1e-6)


def test_extract_does_not_depend_on_how_many_blocks_go_at_once(monkeypatch):
    rate, count = 2_000_000, 700_000
    t = np.arange(count) / rate
    signal = 0.3 * np.exp(2j * np.pi * 250_000 * t) + 0.3 * np.exp(-2j * np.pi * 612_500 * t)
    raw = (signal + 0.01 * noise(count)).astype(np.complex64).tobytes()

    def cut():
        channels, out_rate, centres = iqscan.extract(
            io.BytesIO(raw), 0, count, "cf32_le", rate, [250_000, -612_500]
        )
        return channels, out_rate, centres

    together, out_rate, centres = cut()
    monkeypatch.setattr(iqscan, "MAX_STACK", 1)
    one_by_one, *_ = cut()
    np.testing.assert_allclose(together, one_by_one, atol=1e-5)
    for channel, centre, offset in zip(together, centres, [250_000, -612_500], strict=True):
        middle = channel[200:-200]
        steps = np.angle(middle[1:] * middle[:-1].conj())
        assert steps.mean() * out_rate / (2 * np.pi) == pytest.approx(offset - centre, abs=5)
        assert np.abs(middle).mean() == pytest.approx(0.3, rel=0.03)
        # No seam between blocks: the phase advances evenly all the way.
        assert np.abs(steps - steps.mean()).max() < 0.2
