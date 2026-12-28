"""Synthetic, in-memory SigMF windows from free-running receivers."""

from io import BytesIO

import numpy as np
import pytest

from sdrdsp.bearing_monitor import measure

CENTRE = 145_000_000
RATE = 96000
COUNT = 8192


def _tone(hz, rate=RATE, count=COUNT):
    return np.exp(2j * np.pi * hz * np.arange(count) / rate)


def _noise(count=COUNT):
    rng = np.random.default_rng(78)
    return 0.02 * (rng.normal(size=count) + 1j * rng.normal(size=count))


def _float_iq(samples):
    return BytesIO(samples.astype("<c8").tobytes())


@pytest.mark.parametrize(
    ("rate", "count", "offset"), [(96000, 8192, -10000), (2_400_000, 24000, 101000)]
)
def test_strongest_resolved_peak_with_dc_and_noise(rate, count, offset):
    x = 0.25 + 0.4 * _tone(offset + 1234, rate, count)
    x += 0.1 * _tone(offset - 310, rate, count) + _noise(count)
    result = measure(_float_iq(x), "cf32_le", 0, count, rate, CENTRE, CENTRE + offset, 2000)
    assert result["detected"] is True
    assert result["offset_hz"] == pytest.approx(1234, abs=0.01 * rate / count)
    assert result["level_dbfs"] == pytest.approx(20 * np.log10(0.4), abs=0.1)


def test_rtl_unsigned_windows_track_changed_offsets_within_wide_search():
    shifts = [-6200, -90, 5300]
    x = np.concatenate([0.25 * _tone(18000 + shift) + _noise() for shift in shifts])
    iq = np.column_stack((x.real, x.imag))
    f = BytesIO(np.rint(127.5 * (1 + iq)).astype("u1").tobytes())
    for i, shift in enumerate(shifts):
        result = measure(f, "cu8", i * COUNT, COUNT, RATE, CENTRE, CENTRE + 18000, 6500)
        assert result["detected"] is True
        assert result["offset_hz"] == pytest.approx(shift, abs=0.2)
        assert result["level_dbfs"] == pytest.approx(-12.04, abs=0.1)


def test_rtl_drift_within_one_window_and_clipping():
    rate, count = 2_400_000, 120000
    t = np.arange(count) / rate
    # Linear drift from +4900 to +5100 Hz over the same 50 ms window.
    phase = 2 * np.pi * (124900 * t + 100 * t**2 / t[-1])
    x = 0.25 * np.exp(1j * phase)
    raw = np.rint(127.5 * (1 + np.column_stack((x.real, x.imag)))).astype("u1")
    args = ("cu8", 0, count, rate, CENTRE, CENTRE + 120000, 6500)
    result = measure(BytesIO(raw.tobytes()), *args)
    assert result["detected"] is True
    assert result["offset_hz"] == pytest.approx(5000, abs=1)
    raw[-1, 0] = 255
    clipped = measure(BytesIO(raw.tobytes()), *args)
    assert clipped["detected"] is False
    assert "clipped" in clipped["reason"]


@pytest.mark.parametrize(
    ("datatype", "dtype", "scale"), [("ci16_le", "<i2", 32767), ("ci8", "i1", 127)]
)
def test_signed_iq_levels(datatype, dtype, scale):
    x = 0.5 * _tone(-18250)
    data = np.rint(scale * np.column_stack((x.real, x.imag))).astype(dtype)
    result = measure(BytesIO(data.tobytes()), datatype, 0, COUNT, RATE, CENTRE, CENTRE - 18000)
    assert result["offset_hz"] == pytest.approx(-250, abs=0.2)
    assert result["level_dbfs"] == pytest.approx(-6.02, abs=0.1)


@pytest.mark.parametrize(
    "samples",
    [
        np.zeros(COUNT),
        np.full(COUNT, 0.2j),
        _noise(),
        _noise() + 0.0003 * _tone(18000),
        0.5 * _tone(20520),  # Outside the band, with sidelobes inside.
        1.1 * _tone(18000),
        np.full(COUNT, np.nan),
    ],
    ids=["silent", "dc", "noise", "weak", "sidelobe", "clipped", "invalid"],
)
def test_misses_never_report_a_level_or_shift(samples):
    result = measure(_float_iq(samples), "cf32_le", 0, COUNT, RATE, CENTRE, CENTRE + 18000)
    assert result["detected"] is False
    assert result["reason"]
    assert result["level_dbfs"] is result["offset_hz"] is None


@pytest.mark.parametrize(
    ("offset", "search", "error"),
    [(2530, 2500, "DC"), (-100, 2500, "DC"), (-45500, 2500, "sampled band"), (12000, 0, "search")],
)
def test_check_full_search_band_before_read(offset, search, error):
    with pytest.raises(ValueError, match=error):
        measure(BytesIO(), "cf32_le", 0, COUNT, RATE, CENTRE, CENTRE + offset, search)


def test_bounds_and_truncation():
    with pytest.raises(ValueError, match="262144"):
        measure(BytesIO(), "cf32_le", 0, 262145, RATE, CENTRE, CENTRE + 18000)
    with pytest.raises(ValueError, match="incomplete sample window"):
        measure(BytesIO(), "cu8", 0, COUNT, RATE, CENTRE, CENTRE + 18000)
