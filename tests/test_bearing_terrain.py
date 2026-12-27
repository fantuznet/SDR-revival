"""Offline propagation exports can describe a heading without deciding the result."""

import argparse
import json
import os

import pytest

from sdrdsp import bearing
from sdrdsp.bearing_terrain import MAX_BYTES, MAX_HINTS, hints, reflection_hints
from sdrdsp.propagation import cli


def command(capsys, *words):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers()
    cli.add_parser(sub)
    bearing.add_parser(sub)
    args = parser.parse_args(words)
    args.fn(args)
    return json.loads(capsys.readouterr().out)


def write(path, doc):
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_demo_landscape_and_known_beacon_are_context_only(tmp_path, capsys):
    sky = command(
        capsys,
        "prop",
        "horizon",
        "--lat",
        "46.5",
        "--lon",
        "7.0",
        "--demo-terrain",
        "--agl",
        "10",
        "--radius",
        "20k",
    )
    paths = command(
        capsys,
        "prop",
        "reflectors",
        "46.5,7.0,10",
        "46.53,7.05,10",
        "--freq",
        "145M",
        "--demo-terrain",
        "--radius",
        "10k",
        "--cells",
        "31",
    )
    skyline = write(tmp_path / "sky.json", sky)
    reflectors = write(tmp_path / "model.json", paths)
    looks = []
    for az in (0, 45, 60, 90, 135, 180, 225, 270, 315):
        looks.extend(["--look", str(az), "-60", "-50" if az == 60 else "-65", "-60"])
    plain = command(capsys, "bearing", "switch", *looks)
    result = command(
        capsys,
        "bearing",
        "switch",
        *looks,
        "--skyline",
        str(skyline),
        "--reflectors",
        str(reflectors),
        "46.5",
        "7.0",
    )
    terrain = result.pop("terrain")
    echoes = result.pop("reflections")
    assert result == plain
    assert terrain["candidates"][0]["skyline_elevation_deg"] == pytest.approx(7.1, abs=0.1)
    assert terrain["coverage"] == "unverified"
    overlaps = echoes["candidates"][0]["matches"]
    assert len(overlaps) == 3
    assert overlaps[0] == {
        "model_bearing_deg": 60.8,
        "separation_deg": 0.8,
        "excess_delay_us": 17.7,
    }
    assert [row["sample_azimuth_deg"] for row in hints(skyline, [359, 2.5])["candidates"]] == [0, 5]
    assert not reflection_hints(reflectors, [270], 46.5, 7)["candidates"][0]["matches"]


def survey(**changes):
    return {
        "skylines": {"10": [i / 10 for i in range(36)]},
        "step_deg": 10,
        "available_tiles": 4,
        "missing_tiles": 0,
        "has_voids": False,
        **changes,
    }


def test_survey_preserves_the_order_of_mirror_candidates_and_sector_boundaries(tmp_path):
    bearings = [359.99, 0, 9.99, 10, 210, 150]
    result = hints(write(tmp_path / "sector", survey()), bearings)
    assert result["antenna_agl_m"] == 10
    assert [r["bearing_deg"] for r in result["candidates"]] == bearings
    assert [r["sector_max_elevation_deg"] for r in result["candidates"]] == [
        3.5,
        0,
        0,
        0.1,
        2.1,
        1.5,
    ]


def test_model_heading_wrap_and_matching_limit_ignore_signal_strength(tmp_path):
    # North is one degree from 359 even though the eastward cell is stronger.
    model = write(
        tmp_path / "echo",
        {
            "reflectors": [
                {"lat": 0, "lon": 1, "excess_delay_us": 10, "relative_db": -10},
                {"lat": 1, "lon": 0, "excess_delay_us": 15, "relative_db": -60},
            ]
        },
    )
    rows = reflection_hints(model, [359, 355, 354.99, 90], 0, 0)["candidates"]
    assert [len(r["matches"]) for r in rows] == [1, 1, 0, 1]
    assert rows[0]["matches"][0]["separation_deg"] == 1
    assert rows[0]["matches"][0]["excess_delay_us"] == 15


@pytest.mark.parametrize(
    "doc",
    [
        survey(missing_tiles=1),
        survey(available_tiles=0),
        survey(has_voids=True),
        survey(skylines={"10": [1] * 36, "20": [2] * 36}),
        survey(step_deg=0),
        survey(skylines={"10": [0] * 35}),
        survey(skylines={"10": [float("nan")] * 36}),
        {"azimuth_deg": list(range(0, 360, 5)), "elevation_deg": [False] * 72},
        {"azimuth_deg": [0] * 72, "elevation_deg": [5] * 72},
    ],
)
def test_incomplete_or_invalid_skyline_gives_no_advice(tmp_path, doc):
    assert not hints(write(tmp_path / "bad", doc), [10])["available"]


@pytest.mark.parametrize(
    "cells",
    [
        [None],
        [{}] * 11,
        [{"lat": 1, "lon": 20, "excess_delay_us": float("inf")}],
        [{"lat": 0, "lon": 0, "excess_delay_us": 1}],
        [{"lat": 91, "lon": 2, "excess_delay_us": 1}],
    ],
)
def test_invalid_reflectors_give_no_advice(tmp_path, cells):
    path = write(tmp_path / "reflections", {"reflectors": cells})
    assert not reflection_hints(path, [10], 0, 0)["available"]


def test_optional_input_budget_and_errors(tmp_path, capsys):
    path = tmp_path / "missing"
    options = ["--skyline", str(path), "--reflectors", str(path), "0", "1"]
    for az in range(0, 360, 45):
        options.extend(["--look", str(az), "-60", "-50" if az == 90 else "-65", "-60"])
    row = command(capsys, "bearing", "switch", *options)
    assert row["best_tested_heading_deg"] == 90
    assert not row["terrain"]["available"] and not row["reflections"]["available"]
    data = json.dumps(survey()).encode()
    path.write_bytes(data.ljust(MAX_BYTES))
    assert hints(path, [90] * MAX_HINTS)["available"]
    assert not hints(path, [90] * (MAX_HINTS + 1))["available"]
    assert not hints(path, [])["available"]
    for bad in (data.ljust(MAX_BYTES + 1), b'{"step_deg":1,"step_deg":2}', b"[", b"[" * 4000):
        path.write_bytes(bad)
        assert not hints(path, [90])["available"]
    if hasattr(os, "mkfifo"):
        os.mkfifo(tmp_path / "pipe")
        assert not hints(tmp_path / "pipe", [90])["available"]
