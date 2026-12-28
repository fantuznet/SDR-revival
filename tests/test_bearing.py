"""Synthetic ground truth for the offline two-antenna experiments."""

import argparse
import json
import math

import numpy as np
import pytest

from sdrdsp import bearing, sigmf_io
from sdrdsp.geo import C

FREQ = 145e6
N = 8192


def cli(*args):
    p = argparse.ArgumentParser()
    bearing.add_parser(p.add_subparsers())
    ns = p.parse_args(["bearing", *args])
    ns.fn(ns)


def test_geometry(capsys):
    cli("plan", "--freq", "145M", "--spacing", "3")
    got = json.loads(capsys.readouterr().out)
    assert got["max_delay_ns"] == pytest.approx(10.007, abs=0.001)
    assert got["half_wave_m"] == pytest.approx(1.034, abs=0.001)
    assert got["phase_wrap_possible"] and got["doppler_hz_per_m_s"] == pytest.approx(FREQ / C)
    # Half a wavelength at the wrap gives two endfire directions.
    assert bearing.candidates(FREQ, C / FREQ / 2, 0, 180) == [0, 180]
    assert bearing.candidates(FREQ, C / FREQ, 0, 0) == [0, 90, 180, 270]
    assert len(bearing.candidates(FREQ, 3, 90, 0)) == 6


@pytest.mark.parametrize("freq, spacing", [(0, 1), (float("nan"), 1), (FREQ, 0), (FREQ, math.inf)])
def test_invalid_geometry(freq, spacing):
    with pytest.raises(ValueError):
        bearing.plan(freq, spacing)


def test_impossible_phase_and_budget():
    with pytest.raises(ValueError, match="physical"):
        bearing.candidates(FREQ, 0.1, 20, 90)
    with pytest.raises(ValueError, match="wavelengths"):
        bearing.candidates(FREQ, 150, 20, 0)


def recording(tmp_path, fault=""):
    # Axis east, known calibration due north. Test beacon at 30 degrees.
    # The 179 degree receiver bias crosses the phase wrap on the final reference.
    x = np.arange(3 * N)
    a = 0.35 * np.exp(2j * np.pi * x / 8)
    phase = np.repeat([179.0, 180 + 360 * FREQ * 0.8 * 0.5 / C, 181.0], N)
    if fault == "drift":
        phase[-N:] += 20
    if fault == "jump":
        phase[N : N + N // 2] -= 30
    b = a * np.exp(1j * np.radians(phase))
    if fault == "absent":
        b[N : 2 * N] = 0
    if fault == "clip":
        b[2] = 1
    m = sigmf_io.write_samples(tmp_path / "a", a, 80000, FREQ - 10000, "ci16_le")
    n = sigmf_io.write_samples(tmp_path / "b", b, 90000 if fault == "rate" else 80000, FREQ - 10000)
    if fault == "loss":
        sigmf_io.add_fields(n, {"lost_s": 0.001})
    return m, n


def test_phase_pair_uses_both_reference_windows(tmp_path, capsys):
    m, n = recording(tmp_path)
    cli(
        "phase",
        str(m),
        str(n),
        "--freq",
        "145M",
        "--spacing",
        "0.8",
        "--axis",
        "90",
        "--reference",
        "0",
        "--starts",
        "0",
        str(N),
        str(2 * N),
    )
    got = json.loads(capsys.readouterr().out)
    assert got["candidate_bearings_deg"] == [30, 150]
    assert got["reference_change_deg"] == pytest.approx(2, abs=0.001)
    # Swapping cables also reverses the definition of the baseline.
    other = bearing.phase_pair(n, m, FREQ, 0.8, 270, 0, [0, N, 2 * N], N)
    assert other["candidate_bearings_deg"] == [30, 150]


@pytest.mark.parametrize(
    "fault,reason",
    [
        ("drift", "reference phase"),
        ("jump", "unstable"),
        ("absent", "tone"),
        ("clip", "clipped"),
        ("rate", "matching"),
        ("loss", "uninterrupted"),
    ],
)
def test_bad_pair(tmp_path, fault, reason):
    with pytest.raises(ValueError, match=reason):
        bearing.phase_pair(*recording(tmp_path, fault), FREQ, 0.8, 90, 0, [0, N, 2 * N], N)


def test_windows_and_missing_input(tmp_path):
    a, b = recording(tmp_path)
    for m, n, starts, count, reason in [
        (a, b, [0, N - 1, 2 * N], N, "overlapping"),
        (a, b, [0, N, 2 * N + 1], N, "incomplete"),
        (a, a, [0, N, 2 * N], N, "distinct"),
        (a, b, [0, N, 2 * N], 10**9, "multiple"),
    ]:
        with pytest.raises(ValueError, match=reason):
            bearing.phase_pair(m, n, FREQ, 0.8, 90, 0, starts, count)
    with pytest.raises(ValueError, match="DC"):
        bearing.phase_pair(a, b, FREQ - 10000, 0.8, 90, 0, [0, N, 2 * N], N)
    b.write_text(" " * (256 * 1024 + 1))
    with pytest.raises(ValueError, match="metadata"):
        bearing.phase_pair(a, b, FREQ, 0.8, 90, 0, [0, N, 2 * N], N)


def test_single_receiver_sweep(capsys):
    # Station got stronger to the south. Normalising against A recovers the east peak.
    rows = [[angle, -60, -66, -60] for angle in range(0, 360, 45)]
    rows[2] = [90, -60, -50, -60]
    rows[4] = [180, -40, -45, -40]
    cli("switch", *(s for row in rows for s in ("--look", *map(str, row))))
    assert json.loads(capsys.readouterr().out)["best_tested_heading_deg"] == 90
    for bad in (
        rows[:-1],
        rows * 10,
        [*rows, rows[0]],
        [[0, -60, -55, -56], *rows[1:]],
        [[0, -60, -49, -60], *rows[1:]],
        [[1, -60, -66, -60], *rows[1:]],
    ):
        with pytest.raises(ValueError):
            bearing.switched(bad)


def test_interpolate_wrapped_reference_at_the_actual_test_time(tmp_path):
    # Eight degrees change over ten intervals. Test at one tenth of that time.
    x = np.arange(11 * N)
    a = 0.2 * np.exp(2j * np.pi * x / 8)
    phase = 179 + 0.8 * x / N
    phase[N : 2 * N] += 360 * FREQ * 0.8 * 0.5 / C
    b = a * np.exp(1j * np.radians(phase))
    left, right = [
        sigmf_io.write_samples(tmp_path / name, data, 80000, FREQ - 10000)
        for name, data in (("a", a), ("b", b))
    ]
    result = bearing.phase_pair(left, right, FREQ, 0.8, 90, 0, [0, N, 10 * N], N)
    assert result["candidate_bearings_deg"] == [30, 150]


def test_opposing_small_phase_changes_exceed_the_span_limit():
    with pytest.raises(ValueError, match="unstable"):
        bearing._relative(np.ones(8), np.exp(1j * np.radians([9, -9] * 4)))


def test_tied_peak_is_independent_of_sweep_order():
    looks = [(a, -60, -50 if a <= 45 else -60, -60) for a in range(0, 360, 45)]
    for order in (looks, looks[::-1]):
        with pytest.raises(ValueError, match="tied"):
            bearing.switched(order)


def test_unreferenced_rtl_can_only_report_frequency_and_level(tmp_path, capsys):
    # Around 20 ppm at 145 MHz. The receiver frequency shifts in each window.
    rate = 80000
    drift = np.array([2900, 2912, 2920, 2936])
    t = np.arange(1280) / rate
    z = 0.3 * np.exp(2j * np.pi * (10000 + drift[:, None]) * t)
    raw = np.stack([z.real, z.imag], axis=-1)
    data, path = sigmf_io.paths(tmp_path / "rtl")
    np.rint(127.5 * (1 + raw)).astype(np.uint8).tofile(data)
    sigmf_io.write_meta(path, "cu8", rate, FREQ - 10000)
    cli(
        "array",
        "--freq",
        "145M",
        "--duration-ms",
        "16",
        "--monitor",
        str(path),
        "0",
        "--search-hz",
        "5000",
    )
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "monitor_only" and not out["candidate_bearings_deg"]
    (monitor,) = out["monitors"]
    assert not monitor["used_for_bearing"]
    assert monitor["observed_span_hz"] == pytest.approx(36, abs=1)
    assert [row["offset_hz"] for row in monitor["windows"]] == pytest.approx(drift, abs=1)


def test_terrain_and_reflections_do_not_resolve_a_mirror_pair(tmp_path, capsys):
    m, n = recording(tmp_path)
    horizon = tmp_path / "skyline.json"
    horizon.write_text(
        json.dumps({"azimuth_deg": list(range(0, 360, 5)), "elevation_deg": [12] * 72})
    )
    echoes = tmp_path / "echo.json"
    echoes.write_text(
        json.dumps({"reflectors": [{"lat": 46.51, "lon": 7.0084, "excess_delay_us": 3.5}]})
    )
    cli(
        "phase",
        str(m),
        str(n),
        "--freq",
        "145M",
        "--spacing",
        "0.8",
        "--axis",
        "90",
        "--reference",
        "0",
        "--starts",
        "0",
        str(N),
        str(2 * N),
        "--skyline",
        str(horizon),
        "--reflectors",
        str(echoes),
        "46.5",
        "7",
    )
    result = json.loads(capsys.readouterr().out)
    assert result["terrain"]["candidates"][0]["skyline_elevation_deg"] == 12
    along, away = result["reflections"]["candidates"]
    assert along["matches"][0]["excess_delay_us"] == 3.5
    assert not away["matches"]
    assert result["candidate_bearings_deg"] == [30, 150]
