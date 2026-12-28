"""A known plane wave recorded by independent, time-aligned SigMF channels."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import bearing, sigmf_io
from sdrdsp.geo import C

FREQ = 145e6
WAVELENGTH = C / FREQ


def recordings(
    tmp_path, headings=(30, 30, 30, 30), spacing=0.8, *, monitor_offset_hz=0, sites=None
):
    # Reference due north at 0 and 100 ms. Only the middle four windows
    # contain the target. The B-A receiver bias drifts through the phase wrap.
    degrees = np.zeros(116)
    degrees[20:84] = np.repeat(headings, 16)
    channels = []
    for name, rate, east, north, bias, drift in sites or (
        ("A", 80000, 0, 0, 11, 0),
        ("B", 128000, spacing, 0, 189, 6),
        ("C", 192000, 0, spacing, -71, -2),
    ):
        az = np.radians(np.repeat(degrees, rate // 1000))
        t = np.arange(len(az)) / rate
        path = east * np.sin(az) + north * np.cos(az)
        offset = 10000 + (monitor_offset_hz if name == "C" else 0)
        cycles = offset * t + path / WAVELENGTH + (bias + drift * t / 0.1) / 360
        meta = sigmf_io.write_samples(
            tmp_path / name,
            0.35 * np.exp(2j * np.pi * cycles),
            rate,
            FREQ - 10000,
            start=datetime(2026, 1, 1, tzinfo=UTC),
        )
        channels.append((meta, east, north))
    return channels


def cli(channels, *, starts=(0, 20, 100), duration=16, repeats=4, monitor=None):
    parser = argparse.ArgumentParser()
    bearing.add_parser(parser.add_subparsers())
    args = ["bearing", "array", "--freq", "145M", "--reference", "0"]
    for channel in channels:
        args.extend(["--channel", *map(str, channel)])
    if monitor is not None:
        args.extend(["--monitor", str(monitor), "20"])
    args.extend(["--starts-ms", *map(str, starts), "--duration-ms", str(duration)])
    args.extend(["--repeats", str(repeats)])
    ns = parser.parse_args(args)
    ns.fn(ns)


def test_mixed_rates_resolve_the_mirror_bearing(tmp_path, capsys):
    channels = recordings(tmp_path)
    for order in (channels, channels[::-1]):
        cli(order)
        result = json.loads(capsys.readouterr().out)
        assert result["status"] == "consistent"
        assert result["repeats"] == 4
        assert result["candidate_bearings_deg"] == pytest.approx([30], abs=0.1)


def test_repeats_straddling_north_form_one_arc(tmp_path, capsys):
    cli(recordings(tmp_path, (359.8, 0.2, 359.8, 0.2)))
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "consistent"
    assert result["candidate_bearings_deg"] == pytest.approx([0], abs=0.1)
    (width,) = result["compatible_arc_widths_deg"]
    assert 0 < width < 10


def test_short_baselines_cannot_resolve_a_direction(tmp_path, capsys):
    cli(recordings(tmp_path, spacing=0.01))
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "ambiguous"
    assert result["all_headings_fit"] is True
    assert result["candidate_bearings_deg"] == []


def test_repeating_a_full_wave_array_does_not_remove_spatial_aliases(tmp_path, capsys):
    # At a spacing of one wavelength all four cardinal directions produce
    # identical phase differences. Taking more samples cannot distinguish them.
    cli(recordings(tmp_path, (90,) * 4, spacing=WAVELENGTH))
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "ambiguous"
    assert sorted(result["candidate_bearings_deg"]) == pytest.approx([0, 90, 180, 270], abs=0.1)


def test_monitor_cannot_resolve_the_mirror_bearing(tmp_path, capsys):
    # C hears the beacon on a free-running receiver. A 17 Hz error would
    # move its relative phase by nearly 100 degrees during each window.
    a, b, c = recordings(tmp_path, monitor_offset_hz=17)
    cli([a, b], monitor=c[0], repeats=3)
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "ambiguous"
    assert result["repeats"] == 3
    assert sorted(result["candidate_bearings_deg"]) == pytest.approx([30, 150], abs=0.1)
    (monitor,) = result["monitors"]
    assert monitor["used_for_bearing"] is False
    assert len(monitor["windows"]) == 3
    assert all(window["detected"] for window in monitor["windows"])
    offsets = [window["offset_hz"] for window in monitor["windows"]]
    assert offsets == pytest.approx([17] * 3, abs=1)


def test_last_window_disagrees_on_the_north_baseline_only(tmp_path, capsys):
    cli(recordings(tmp_path, (30, 30, 30, 150)))
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "inconsistent"
    assert result["candidate_bearings_deg"] == []


def test_geometry_and_time_windows_are_checked(tmp_path):
    a, b, c = recordings(tmp_path)
    for channels in ([a], [a, b, (c[0], 1.6, 0)], [a, b, (b[0], 0, 0.8)]):
        with pytest.raises(SystemExit):
            cli(channels)
    for options in (
        {"starts": (0, 15, 100)},  # overlaps the first reference
        {"starts": (0, 20, 83)},  # fourth test overlaps the final reference
        {"starts": (0, 20, 101)},  # missing the last ms of the reference
        {"starts": (0, 20.0125, 100)},  # whole sample on A, fractional on B and C
        {"duration": 8},  # insufficient samples on the slowest channel
        {"repeats": 2},
    ):
        with pytest.raises(SystemExit):
            cli([a, b, c], **options)


def test_ninth_channel_is_refused_before_opening_files(tmp_path):
    # Missing files would fail for a different reason if opened.
    channels = [(tmp_path / str(i), i % 3, i // 3) for i in range(9)]
    with pytest.raises(SystemExit, match="eight"):
        cli(channels)


def test_aggregate_sample_limit_precedes_iq_reads(tmp_path, monkeypatch):
    # Eleven 1 s windows per channel, each legal alone. The three together
    # exceed the 8,388,608-sample limit. Sparse files keep the trial small.
    channels = []
    for i, (east, north) in enumerate(((0, 0), (1, 0), (0, 1))):
        meta = sigmf_io.write_meta(tmp_path / str(i), "ci8", 262144, FREQ - 10000)
        with meta.with_suffix(".sigmf-data").open("wb") as f:
            f.truncate(11 * 262144 * 2)
        channels.append((meta, east, north))

    def forbidden(*args):
        pytest.fail("sample read before the aggregate budget check")

    monkeypatch.setattr(bearing, "_tone", forbidden)
    with pytest.raises(SystemExit, match="8388608"):
        cli(channels, starts=(0, 1000, 10000), duration=1000, repeats=9)


def test_unreadable_last_channel_does_not_publish_a_partial_bearing(tmp_path, monkeypatch, capsys):
    channels = recordings(tmp_path)
    data, _ = sigmf_io.paths(channels[-1][0])
    original = Path.open
    opened = []

    def unavailable(path, *args, **kwargs):
        if path == data:
            raise PermissionError("cannot read channel C")
        stream = original(path, *args, **kwargs)
        if path.suffix == ".sigmf-data":
            opened.append(stream)
        return stream

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", unavailable)
        with pytest.raises(SystemExit, match="cannot read channel C"):
            cli(channels)
    assert not capsys.readouterr().out
    assert len(opened) == 2 and all(f.closed for f in opened)
    cli(channels)
    assert json.loads(capsys.readouterr().out)["status"] == "consistent"


def test_five_channel_ring_on_all_ten_baselines(tmp_path, capsys):
    # Simulated circular array with different cable offsets and one sample clock.
    sites = [
        (name, 80000, 0.4 * np.sin(theta), 0.4 * np.cos(theta), 80 * i, i)
        for i, (name, theta) in enumerate(zip("ABCDE", np.arange(5) * 2 * np.pi / 5, strict=True))
    ]
    channels = recordings(tmp_path, sites=sites)
    assert len(bearing._baselines(channels, FREQ)) == 10
    cli(channels)
    result = json.loads(capsys.readouterr().out)
    assert result["phase_channels"] == 5 and result["status"] == "consistent"
    assert result["candidate_bearings_deg"] == pytest.approx([30], abs=0.1)
