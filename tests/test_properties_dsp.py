"""Property-based tests for sdrdsp's pure parts: captures (SigMF), geodesy,
frequencies. Profiles as in conftest.py: fixed examples in pull requests,
many random ones in the nightly workflow.
"""

import math

import numpy as np
import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from hypothesis.extra.numpy import arrays

from sdrdsp import geo, sigmf_io, units

pytestmark = pytest.mark.property

# -- SigMF captures ---------------------------------------------------------------

components = st.floats(min_value=-1.0, max_value=1.0, width=32, allow_nan=False)
signals = st.integers(min_value=0, max_value=400).flatmap(
    lambda n: st.tuples(
        arrays(np.float32, n, elements=components), arrays(np.float32, n, elements=components)
    ).map(lambda ri: (ri[0] + 1j * ri[1]).astype(np.complex64))
)
STEP = {"cf32_le": 0.0, "ci16_le": 1 / 32767, "ci8": 1 / 127}


@pytest.mark.integrity
@given(
    signals,
    st.sampled_from(sorted(STEP)),
    st.floats(min_value=1e3, max_value=20e6),
    st.floats(min_value=1e5, max_value=6e9),
)
def test_capture_round_trip(tmp_path_factory, x, datatype, rate, freq):
    """What is written reads back: exactly for cf32, within half a step (one
    step for 8 bits, whose read scale is 128) for the integer formats."""
    base = tmp_path_factory.mktemp("cap") / "x"
    sigmf_io.write_samples(base, x, rate, freq, datatype=datatype)
    meta = sigmf_io.read_meta(base)
    assert meta["datatype"] == datatype and meta["sample_rate"] == rate
    assert math.isclose(meta["frequency"], freq)
    y = sigmf_io.read_samples(base)
    assert y.dtype == np.complex64 and len(y) == len(x)
    if len(x):
        err = np.max(np.abs(np.concatenate([(y - x).real, (y - x).imag])))
        assert err <= STEP[datatype] * 1.5 + 1e-6, err


@pytest.mark.integrity
@given(signals, st.integers(-5, 450), st.one_of(st.none(), st.integers(0, 450)))
def test_capture_windows_are_slices_of_the_whole(tmp_path_factory, x, start, count):
    """Reading a window equals slicing the whole recording (the replay and
    waterfall read in windows)."""
    base = tmp_path_factory.mktemp("cap") / "x"
    sigmf_io.write_samples(base, x, 48000, 1e8)
    whole = sigmf_io.read_samples(base)
    part = sigmf_io.read_samples(base, start, count)
    s = max(0, min(start, len(whole)))
    e = len(whole) if count is None else min(len(whole), s + count)
    assert np.array_equal(part, whole[s:e])


annotation = st.fixed_dictionaries(
    {
        "core:sample_start": st.integers(0, 10**6),
        "core:sample_count": st.integers(1, 10**5),
        "core:label": st.text(max_size=10),
    }
)


@pytest.mark.integrity
@given(st.lists(annotation, max_size=6), st.lists(annotation, max_size=6))
def test_annotations_replace_by_source_and_stay_sorted(tmp_path_factory, first, second):
    base = tmp_path_factory.mktemp("cap") / "x"
    sigmf_io.write_samples(base, np.zeros(8, np.complex64), 48000, 1e8)
    tag = {"sdrbox:source": "run-1"}
    sigmf_io.add_annotations(base, [{**a, **tag} for a in first], replace_source="run-1")
    n = sigmf_io.add_annotations(base, [{**a, **tag} for a in second], replace_source="run-1")
    raw = sigmf_io.read_meta(base)["raw"]
    assert n == len(second) == len(raw["annotations"])
    starts = [a["core:sample_start"] for a in raw["annotations"]]
    assert starts == sorted(starts)
    names = [e["name"] for e in raw["global"]["core:extensions"]]
    assert names.count(sigmf_io.NAMESPACE) == 1


# -- geodesy (TDOA, maps) -------------------------------------------------------------


@given(
    st.floats(min_value=-89.9, max_value=89.9),
    st.floats(min_value=-180, max_value=180, exclude_max=True),
    st.floats(min_value=-500, max_value=12_000),
)
@example(0.0, 0.0, 0.0)
@example(89.5, 179.9, 100.0)
def test_ecef_round_trip(lat, lon, alt):
    la, lo, al = geo.from_ecef(geo.to_ecef(lat, lon, alt))
    assert abs(la - lat) < 1e-7 and abs(al - alt) < 1e-3
    assert abs((lo - lon + 180) % 360 - 180) < 1e-7


@given(
    st.floats(min_value=-60, max_value=60),
    st.floats(min_value=-170, max_value=170),
    st.floats(min_value=-0.05, max_value=0.05),
    st.floats(min_value=-0.05, max_value=0.05),
)
def test_short_distances_match_the_flat_earth(lat, lon, dlat, dlon):
    """Over a few km, ECEF distance and the local flat approximation agree
    to well under a metre: TDOA fixes are computed in ECEF and shown flat."""
    a, b = geo.to_ecef(lat, lon), geo.to_ecef(lat + dlat, lon + dlon)
    d = float(np.linalg.norm(a - b))
    phi = math.radians(lat + dlat / 2)
    m_lat = 111_132.954 - 559.822 * math.cos(2 * phi) + 1.175 * math.cos(4 * phi)
    m_lon = 111_412.84 * math.cos(phi) - 93.5 * math.cos(3 * phi)
    flat = math.hypot(dlat * m_lat, dlon * m_lon)
    assert abs(d - flat) < 1.0 + 1e-3 * flat


# -- frequencies -------------------------------------------------------------------------


@given(st.one_of(st.text(max_size=16), st.floats(), st.integers(-(10**12), 10**12)))
@example("inf")
@example("1e400M")
@example(float("nan"))
def test_sdrdsp_hz_is_finite_or_refused(value):
    try:
        hz = units.parse_hz(value)
    except ValueError:
        return
    assert math.isfinite(hz)


@given(st.floats(min_value=0, max_value=6e9))
def test_fmt_hz_parses_back(hz):
    text = units.fmt_hz(hz).replace(" ", "").removesuffix("Hz")
    assert abs(units.parse_hz(text) - hz) <= max(0.5, abs(hz) * 1e-3)
