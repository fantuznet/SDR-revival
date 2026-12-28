"""Offline comparison of the reports produced by sdrbox bench."""

import json
import runpy
from pathlib import Path

import pytest
from sdrbox.bench import Outcome, judge

from sdrdsp import bench

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "compare-receiver-bench.py"
main = runpy.run_path(str(SCRIPT))["main"]


def report():
    stats, samples = bench.stream_simulated(100e6, 2.5e6, 30, keep=128)
    measurements = bench.summarize(
        "airspy:serial=PRIVATE", "airspy", 100e6, 2.5e6, 14, stats, samples
    )
    return {
        "host": "private-host",
        "seconds": 30,
        "carrier": None,
        "together": False,
        "results": [
            {
                "device": "receiver",
                "driver": "airspy",
                "status": "PASS",
                "exit_code": 0,
                "measurements": measurements,
            }
        ],
        "skipped": [],
    }


def run(tmp_path, stock, candidate, *args):
    paths = [tmp_path / "a.json", tmp_path / "b.json"]
    for path, value in zip(paths, [stock, candidate], strict=True):
        path.write_text(value if isinstance(value, str) else json.dumps(value))
    return main([*map(str, paths), *args])


def test_real_report_shape_and_stdout_with_missing_metrics(tmp_path, capsys):
    stock, candidate = report(), report()
    candidate["results"][0]["measurements"].update(noise_dbfs=-70, rate_measured=2499999)
    stock["results"][0]["measurements"].update(noise_dbfs=-65)
    stdout = (
        "Streaming 1 radio(s) one after another, 30 s each...\n"
        + json.dumps(candidate)
        + "\nSaved /temp/report.json\n"
    )
    assert run(tmp_path, stock, stdout) == 0
    out = capsys.readouterr().out
    assert "private-host" not in out and "PRIVATE" not in out
    rows = {line.split()[0]: line.split()[1:] for line in out.splitlines() if line}
    assert rows["noise_dbfs"] == ["-65", "-70", "-5"]
    assert rows["rate_measured"][-1] == "-1"
    assert rows["lost_s"] == rows["ppm"] == ["n/a"] * 3


@pytest.mark.parametrize(
    "field,value",
    [
        ("host", "other-host"),
        ("seconds", 60),
        ("together", True),
        ("carrier", 100.1e6),
        ("device", "renamed"),
        ("driver", "rtlsdr"),
        ("rate", 3e6),
        ("freq", 90e6),
        ("samples", 0),
        ("elapsed", None),
        ("gain", 7),
        ("gain_stages", "LNA=1"),
        ("selector", "airspy:serial=DIFFERENT"),
        ("skipped", ["other: not plugged in"]),
        ("exit_code", 1),
        ("measurements", None),
    ],
)
def test_different_conditions_suppress_deltas(tmp_path, capsys, field, value):
    changed = report()
    row = changed["results"][0]
    if field in changed:
        changed[field] = value
    elif field in row:
        row[field] = value
        if field == "driver":
            row["measurements"]["driver"] = value
    else:
        row["measurements"]["device" if field == "selector" else field] = value
    assert run(tmp_path, report(), changed) == 1
    out = capsys.readouterr().out
    assert "Cannot compare" in out and "rate_measured" not in out and "DIFFERENT" not in out


def test_failed_checks_remain_visible_and_missing_ids_are_flagged(tmp_path, capsys):
    changed = report()
    changed["results"][0]["status"] = "FAIL"
    changed["results"][0]["measurements"].update(overflows=3, lost_s=0.004, device=None)
    assert run(tmp_path, report(), changed) == 1
    out = capsys.readouterr().out
    assert "candidate FAIL" in out and "serial unavailable" in out
    assert "lost_s n/a 0.004 n/a" in " ".join(out.split())
    assert "overflows 0 3 +3" in " ".join(out.split())


def test_simulation_is_labelled_and_separate(tmp_path, capsys):
    sim = report()
    sim["results"][0]["measurements"].update(driver="simulate", device="simulate")
    assert run(tmp_path, sim, sim) == 0
    assert "simulated" in capsys.readouterr().out
    assert run(tmp_path, report(), sim) == 1


def test_invalid_reports_and_limits(tmp_path):
    changed = report()
    changed["results"] *= 2
    assert run(tmp_path, report(), changed) == 2
    changed = report()
    changed["skipped"] = ["missing"] * 64
    assert run(tmp_path, report(), changed) == 2
    for bad in [True, float("nan"), float("inf"), "2M"]:
        changed = report()
        changed["results"][0]["measurements"]["rate"] = bad
        assert run(tmp_path, report(), changed) == 2
    for bad in ["[]", "{", '{"a":1,"a":2}', " " * (1 << 20) + json.dumps(report())]:
        assert run(tmp_path, bad, report()) == 2


R2 = ("--check-r2", "receiver")


def r2(when, rate=2.5e6, ppm=None):
    """Synthetic examples in the shape of a completed R2 bench report."""
    data = report()
    seconds = 60 if ppm is None else 30
    data.update(time=when, seconds=seconds)
    m = data["results"][0]["measurements"]
    m.update(
        device="airspy:serial=ab12",
        gain_stages="LNA=9,MIX=6,VGA=10",
        samples=int(rate * seconds),
        elapsed=seconds,
        rate=rate,
        rate_measured=rate,
        rate_configured=rate,
    )
    if ppm is not None:
        data["carrier"] = m["carrier"] = 100.1e6
        m.update(
            ppm=ppm,
            carrier_snr_db=15,
            carrier_offset_hz=round(100.1e6 / (1 + ppm * 1e-6) - m["freq"], 2),
        )
    outcome = Outcome("receiver", "airspy", 0, m, "")
    judge(outcome, None, data["carrier"])
    data["results"][0]["checks"] = outcome.checks
    return data


@pytest.mark.parametrize("rate", [2.5e6, 10e6])
def test_r2_check_uses_bench_rounding_and_omitted_loss(tmp_path, capsys, rate):
    stock, candidate = r2(1, rate), r2(2, rate)
    new = candidate["results"][0]["measurements"]
    new.update(samples=new["samples"] + round(rate * 0.0004), lost_s=0)
    assert run(tmp_path, stock, candidate, *R2) == 0
    out = capsys.readouterr().out
    assert "R2 report checks passed" in out and "ab12" not in out
    assert run(tmp_path, stock, candidate, "--check-r2", "other") == 1
    assert run(tmp_path, stock, stock, *R2) == 1


@pytest.mark.parametrize(
    "key,value",
    [
        ("device", None),
        ("device", "airspy:serial="),
        ("device", "airspy:serial=0000"),
        ("device", "airspy:serial=ab12,serial=ffee"),
        ("driver", "simulate"),
        ("rate", 3e6),
        ("freq", 5e6),
        ("rate_configured", None),
        ("rate_configured", 2500002),
        ("rate_measured", 2490000),
        ("rate_measured", 2487000),
        ("rate_measured", None),
        ("rate_error_pct", 0.05),
        ("rate_error_pct", None),
        ("samples", 125),
        ("elapsed", 59.9),
        ("elapsed", 62),
        ("gain", None),
        ("gain_stages", None),
        ("gain_stages", "LNA=9,LNA=9,MIX=6"),
        ("gain_stages", "LNA=9,MIX=6,VGA=16"),
        ("ppm", 0.1),
        ("overflows", 1),
        ("errors", 1),
        ("timeouts", 1),
        ("lost_s", 0.001),
        ("lost_s", None),
        ("noise_dbfs", -200),
        ("dc_dbfs", None),
    ],
)
def test_r2_check_refuses_even_matching_bad_observations(tmp_path, key, value):
    stock, candidate = r2(1), r2(2)
    for data in (stock, candidate):
        data["results"][0]["measurements"][key] = value
    assert run(tmp_path, stock, candidate, *R2) == 1


@pytest.mark.parametrize("field", ["errors", "overflows", "timeouts"])
def test_r2_check_requires_explicit_counts_even_on_stock(tmp_path, field):
    stock = r2(1)
    del stock["results"][0]["measurements"][field]
    assert run(tmp_path, stock, r2(2), *R2) == 1


def test_r2_check_requires_all_pass_and_matching_identity(tmp_path):
    candidate = r2(2)
    candidate["results"][0]["status"] = "WARN"
    assert run(tmp_path, r2(1), candidate) == 0
    assert run(tmp_path, r2(1), candidate, *R2) == 1
    candidate = r2(2)
    candidate["results"][0]["checks"].append(("clock", "WARN", "bad"))
    assert run(tmp_path, r2(1), candidate, *R2) == 1
    assert run(tmp_path, r2(1), {**r2(2), "host": None}, *R2) == 1
    assert run(tmp_path, r2(1), {**r2(2), "seconds": 10}, *R2) == 1
    stock, candidate = r2(1), r2(2)
    for data in (stock, candidate):
        other = r2(3)["results"][0]
        other["device"] = "alias"
        other["measurements"]["device"] = "airspy:serial=00AB12"
        data["results"].append(other)
    assert run(tmp_path, stock, candidate, *R2) == 1


@pytest.mark.parametrize("ppm,seconds", [(None, 59), (0.15, 29)])
def test_r2_check_requires_the_bringup_duration(tmp_path, ppm, seconds):
    runs = [r2(when, ppm=ppm) for when in (1, 2)]
    for run_data in runs:
        run_data["seconds"] = seconds
        run_data["results"][0]["measurements"].update(elapsed=seconds, samples=int(seconds * 2.5e6))
    assert run(tmp_path, *runs, *R2) == 1


def test_r2_clock_requires_a_carrier_and_no_increase_in_absolute_error(tmp_path):
    stock = r2(1, ppm=0.18)
    assert run(tmp_path, stock, r2(2, ppm=-0.15), *R2) == 0
    assert run(tmp_path, stock, r2(2, ppm=-0.19), *R2) == 1
    assert run(tmp_path, r2(3, ppm=0.204), stock, *R2) == 1
    for field, value in [("carrier_snr_db", 9.9), ("ppm", None), ("carrier_offset_hz", 100000)]:
        candidate = r2(2, ppm=0.15)
        candidate["results"][0]["measurements"][field] = value
        assert run(tmp_path, stock, candidate, *R2) == 1


@pytest.mark.parametrize("missing", ["sample rate", "dropped samples", "clock"])
def test_strict_comparison_requires_named_pass_checks(tmp_path, missing):
    stock, candidate = r2(1, ppm=0.1), r2(2, ppm=0.1)
    row = candidate["results"][0]
    row["checks"] = [c for c in row["checks"] if c[0] != missing]
    assert run(tmp_path, stock, candidate, *R2) == 1
    row["checks"] = [["level", "INFO", "readout"]]
    assert run(tmp_path, stock, candidate, *R2) == 1
