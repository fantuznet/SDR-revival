import io
import json
from pathlib import Path

import pytest
from sdrbox.cli import main

from sdrbox import perfguard

REPO = Path(__file__).resolve().parents[2]


def run(*argv):
    out = io.StringIO()
    return main(list(argv), out=out), out.getvalue()


def report(speed=2.0, rt=10.0, edge=10.0, samples=-1500, quick=True, extra=None, label="CI x86"):
    return {
        "tool": "sdrbox perf",
        "label": label,
        "quick": quick,
        "created": "2026-12-16T00:00:00Z",
        "host": {"cpu": "Xeon", "commit": "abc123"},
        "sdrdsp": {"speed_index": speed},
        "results": [
            # sdrdsp result with no guard of its own: the default realtime guard.
            {"area": "dsp", "name": "NBFM rx", "value": 1, "unit": "MS/s", "realtime_x": rt},
            {
                "area": "tx",
                "name": "keying",
                "value": edge,
                "unit": "us",
                "guard": {"value": {"kind": "max", "abs": 25.0}},
            },
            {
                "area": "tx",
                "name": "chain",
                "value": 20,
                "unit": "MS/s",
                "samples_error": samples,
                "underruns": 0,
                "guard": {
                    "samples_error": {"kind": "exact", "abs": 64.0},
                    "underruns": {"kind": "max"},
                },
            },
            # sdrbox's own areas are not guarded unless they say so.
            {"area": "api", "name": "status", "value": 3, "unit": "ms"},
            *(extra or []),
        ],
    }


def test_machine_key():
    assert perfguard.machine_key(report(label="debian:trixie x86-64")) == (
        "debian-trixie-x86-64-quick"
    )
    assert perfguard.machine_key(report(quick=False)) == "ci-x86-full"
    rep = report()
    rep["sdrdsp"].update(cpu_level="x86-64-v4", volk_profiled=True)
    assert perfguard.machine_key(rep) == "ci-x86-x86-64-v4-volk-quick"


def test_metrics_scale_speeds_by_the_speed_index():
    m = perfguard.metrics(report(speed=2.0, rt=10.0))
    assert m["dsp / NBFM rx :: realtime_x"]["value"] == 5.0
    assert m["tx / keying"]["value"] == 10.0  # not a speed: not scaled
    assert m["tx / chain :: samples_error"]["unit"] == "samples"
    assert not any(k.startswith("api") for k in m)


def test_limits():
    assert perfguard.limit({"kind": "min", "tol": 0.4}, 10) == (6.0, float("inf"))
    assert perfguard.limit({"kind": "max", "tol": 0.5, "abs": 1}, 10) == (float("-inf"), 16.0)
    assert perfguard.limit({"kind": "exact", "abs": 2}, -10) == (-12, -8)


def test_same_numbers_pass():
    entry = perfguard.make_entry([report()])
    ok, rows = perfguard.check([report()], entry)
    assert ok and {r["status"] for r in rows} == {"ok"}


def test_a_faster_runner_is_not_a_regression():
    entry = perfguard.make_entry([report(speed=2.0, rt=10.0)])
    # Half the machine, half the realtime factor: the same code.
    ok, _ = perfguard.check([report(speed=1.0, rt=5.0)], entry)
    assert ok


XEON = "Intel(R) Xeon(R) 6975P-C"
EPYC = "AMD EPYC 9V74 80-Core Processor"


def vulkan_report(speed, rt, cost, *, channels=16, device="cpu", cpu=XEON):
    rep = report(speed=speed, label="ubuntu:26.04 x86-64")
    rep["host"]["cpu"] = cpu
    rep["sdrdsp"]["cpu_level"] = "x86-64-v4"
    rep["results"] = [
        {
            "area": "dsp",
            "name": f"{channels} NBFM channels from 10 MS/s, FFT channelizer, GPU",
            "accel": "vulkan",
            "vulkan_type": device,
            "realtime_x": rt,
            "cpu_per_channel": cost,
        }
    ]
    return rep


def ubuntu_entry():
    data = perfguard.load_baselines(REPO / "perf" / "baselines.json")
    return data["machines"]["ubuntu-26-04-x86-64-x86-64-v4-quick"]


def recorded_run(entry, slug, *, slower=1.0):
    """A run that measures just what this processor's row says, or `slower` times it."""
    row = entry["software_vulkan"][slug]
    rep = vulkan_report(row["speed_index"], 0, 0, cpu=row["cpu"])
    rep["results"] = []
    for channels in (8, 16, 32):
        name = f"dsp / {channels} NBFM channels from 10 MS/s, FFT channelizer, GPU"
        rt = row["metrics"][f"{name} :: realtime_x"]["value"] / slower
        cost = row["metrics"][f"{name} :: cpu_per_channel"]["value"] * slower
        rep["results"] += vulkan_report(1, rt, cost, channels=channels)["results"]
    return rep


def software_only(entry):
    return {**entry, "metrics": {}}


def test_software_vulkan_is_held_to_the_row_of_its_own_processor():
    # Two processors that differ far more on lavapipe than in their speed index.
    entry = perfguard.make_entry(
        [vulkan_report(6, 2.76, 0.07), vulkan_report(5, 1.87, 0.1, cpu=EPYC)]
    )
    assert entry["metrics"] == {}
    assert {r["cpu"]: r["runs"] for r in entry["software_vulkan"].values()} == {XEON: 1, EPYC: 1}
    for cpu, rt, cost in ((XEON, 2.76, 0.07), (EPYC, 1.87, 0.1)):
        # The same speed passes whatever the index says; the floor stays 60 %, the ceiling 180 %.
        ok, rows = perfguard.check([vulkan_report(9, rt, cost, cpu=cpu)], entry)
        assert ok and all(abs(r["delta"]) < 1e-6 for r in rows)
        assert {r["unit"] for r in rows} == {"x realtime", "cores"}
        slow = vulkan_report(5, rt * 0.59, cost * 1.81, cpu=cpu)
        ok, rows = perfguard.check([slow], entry)
        assert not ok and [r["status"] for r in rows] == ["fail", "fail"]
        # The better of two runs counts.
        assert perfguard.check([slow, vulkan_report(5, rt, cost, cpu=cpu)], entry)[0]


@pytest.mark.checkout
def test_the_runner_that_failed_on_unchanged_code_passes_and_a_real_loss_fails():
    # #345: a Xeon 8370C, held to the baseline of a 6975P-C, was past five limits.
    entry = software_only(ubuntu_entry())
    failed = vulkan_report(4.116, 0, 0, cpu="Intel(R) Xeon(R) Platinum 8370C CPU @ 2.80GHz")
    failed["results"] = [
        r
        for n, rt, cost in ((8, 1.37, 0.35), (16, 1.12, 0.222), (32, 0.81, 0.158))
        for r in vulkan_report(1, rt, cost, channels=n)["results"]
    ]
    ok, rows = perfguard.check([failed], entry)
    assert ok and len(rows) == 6, rows
    for r in failed["results"]:
        r["realtime_x"] /= 2
        r["cpu_per_channel"] *= 2
    ok, rows = perfguard.check([failed], entry)
    assert not ok and {r["status"] for r in rows} == {"fail"}


@pytest.mark.checkout
def test_a_loss_fails_on_every_recorded_processor():
    machines = perfguard.load_baselines(REPO / "perf" / "baselines.json")["machines"]
    assert len(machines) == 4
    for key, entry in machines.items():
        assert not any("channelizer, GPU ::" in k for k in entry["metrics"]), key
        only = software_only(entry)
        assert len(entry["software_vulkan"]) >= 2, key
        for slug, row in entry["software_vulkan"].items():
            assert row["runs"] >= 2 and len(row["metrics"]) == 6, (key, slug)
            assert perfguard.check([recorded_run(entry, slug)], only)[0], (key, slug)
            for slower in (1.7, 2.0):
                loss = recorded_run(entry, slug, slower=slower)
                assert not perfguard.check([loss], only)[0], (key, slug, slower)


@pytest.mark.checkout
def test_an_unknown_processor_is_held_to_the_slowest_one():
    entry = software_only(ubuntu_entry())
    for slug in entry["software_vulkan"]:
        rows = {k: v for k, v in entry["software_vulkan"].items() if k != slug}
        without = {**entry, "software_vulkan": rows}
        assert perfguard.check([recorded_run(entry, slug)], without)[0], slug
        # Not as sharp as a row of its own, but not blind either.
        assert not perfguard.check([recorded_run(entry, slug, slower=3)], without)[0], slug
    # The lowest reading of the yardstick counts, and no index means no scaling.
    entry = perfguard.make_entry([vulkan_report(4, 2, 0.1)])
    runs = [vulkan_report(4, 0.7, 0.3, cpu="new"), vulkan_report(2, 0.7, 0.3, cpu="new")]
    assert not perfguard.check(runs[:1], entry)[0]
    assert perfguard.check(runs, entry)[0]
    for index in (None, 0, True, "4", float("inf")):
        assert perfguard.check([vulkan_report(index, 1.3, 0.17, cpu="new")], entry)[0]
        assert not perfguard.check([vulkan_report(index, 1.1, 0.17, cpu="new")], entry)[0]


@pytest.mark.checkout
def test_a_vanished_software_vulkan_benchmark_fails():
    entry = software_only(ubuntu_entry())
    gone = recorded_run(entry, "amd-epyc-9v74-80-core-processor")
    gone["results"] = [
        {"area": "dsp", "name": "FFT channelizer, GPU", "skipped": True, "note": "no GPU"}
    ]
    ok, rows = perfguard.check([gone], entry)
    assert not ok and sum(r["status"] == "fail" for r in rows) == 6
    # Also on a processor nobody has recorded.
    gone["host"]["cpu"] = "new"
    assert not perfguard.check([gone], entry)[0]


def test_a_real_gpu_keeps_cpu_scaling_and_never_meets_the_lavapipe_rows():
    physical = vulkan_report(4, 2, 0.1, device="discrete")
    entry = perfguard.make_entry([physical])
    assert "software_vulkan" not in entry
    assert perfguard.check([vulkan_report(2, 1, 0.2, device="discrete")], entry)[0]
    assert not perfguard.check([vulkan_report(4, 1, 0.2, device="discrete")], entry)[0]
    ok, rows = perfguard.check([physical], perfguard.make_entry([vulkan_report(4, 90, 0.001)]))
    assert ok and {r["status"] for r in rows} == {"new"}


def test_an_entry_from_before_the_processor_rows_still_counts():
    # Older files keep these numbers scaled by the index, in `metrics` (#250).
    name = "dsp / 16 NBFM channels from 10 MS/s, FFT channelizer, GPU"
    old = {
        "cpu": XEON,
        "speed_index": 6.0745,
        "metrics": {
            f"{name} :: realtime_x": {"value": 0.36217, "unit": "x realtime ÷ speed"},
            f"{name} :: cpu_per_channel": {"value": 0.482923, "unit": "cores × speed"},
        },
    }
    assert perfguard.check([vulkan_report(7.35, 1.33, 0.1264)], old)[0]
    ok, rows = perfguard.check([vulkan_report(7.35, 1.31, 0.15)], old)
    assert not ok and [r["status"] for r in rows] == ["fail", "fail"]
    legacy = vulkan_report(7.174, 1.33, 0.1264)
    del legacy["results"][0]["vulkan_type"]
    legacy["results"][0]["note"] = "GPU: llvmpipe (LLVM 22.1.2, 256 bits) (cpu)"
    assert perfguard.check([legacy], old)[0]
    # Recording another processor keeps this one, in the new form.
    entry = perfguard.make_entry([vulkan_report(5, 1.5, 0.2, cpu=EPYC)], previous=old)
    kept = entry["software_vulkan"][perfguard._slug(XEON)]["metrics"]
    assert kept[f"{name} :: realtime_x"]["unit"] == "x realtime"
    assert abs(kept[f"{name} :: realtime_x"]["value"] - 2.2) < 0.001
    assert perfguard._slug(EPYC) in entry["software_vulkan"]


def test_software_vulkan_rows_hold_the_median_and_say_what_they_compare(tmp_path):
    runs = [vulkan_report(5, rt, 0.1) for rt in (2.0, 1.2, 2.1)]
    row = perfguard.make_entry(runs)["software_vulkan"][perfguard._slug(XEON)]
    assert row["runs"] == 3
    assert next(m["value"] for k, m in row["metrics"].items() if "realtime" in k) == 2.0

    path, baseline = tmp_path / "perf.json", tmp_path / "base.json"
    path.write_text(json.dumps(runs[0]))
    assert run("perf", "baseline", str(path), "--baseline", str(baseline))[0] == 0
    code, text = run("perf", "check", str(path), "--baseline", str(baseline))
    assert code == 0 and "on the same processor, Intel(R) Xeon(R) 6975P-C" in text
    # Another processor: it says so, and its printed entry keeps the first one's row.
    path.write_text(json.dumps(vulkan_report(5, 2, 0.1, cpu=EPYC)))
    code, text = run("perf", "check", str(path), "--baseline", str(baseline), "--print-entry")
    assert code == 0 and f"No software Vulkan row for {EPYC} yet" in text
    printed = json.loads(text.split("```json")[1].split("```")[0])
    (entry,) = printed.values()
    assert {r["cpu"] for r in entry["software_vulkan"].values()} == {XEON, EPYC}
    assert run("perf", "baseline", str(path), "--baseline", str(baseline))[0] == 0
    (entry,) = json.loads(baseline.read_text())["machines"].values()
    assert {r["cpu"] for r in entry["software_vulkan"].values()} == {XEON, EPYC}
    # A lower CPU level borrows the entry, and the row of its processor in it.
    slow = vulkan_report(5, 1.0, 0.1, cpu=EPYC)
    slow["sdrdsp"]["cpu_level"] = "x86-64-v3"
    path.write_text(json.dumps(slow))
    code, text = run("perf", "check", str(path), "--baseline", str(baseline))
    assert code == 1 and "compared with `ubuntu-26-04-x86-64-x86-64-v4-quick`" in text


def test_regressions_fail():
    entry = perfguard.make_entry([report()])
    for bad in (report(rt=5.0), report(edge=40.0), report(samples=-1600)):
        ok, rows = perfguard.check([bad], entry)
        assert not ok
        assert [r["id"] for r in rows if r["status"] == "fail"]


def test_underruns_must_stay_zero():
    entry = perfguard.make_entry([report()])
    bad = report()
    bad["results"][2]["underruns"] = 1
    ok, rows = perfguard.check([bad], entry)
    assert not ok
    assert [r["id"] for r in rows if r["status"] == "fail"] == ["tx / chain :: underruns"]


def test_best_of_two_runs_counts():
    entry = perfguard.make_entry([report()])
    ok, _ = perfguard.check([report(rt=5.0), report(rt=9.0)], entry)
    assert ok


def test_skipped_or_missing_benchmark_fails_against_a_baseline():
    entry = perfguard.make_entry([report()])
    skipped = report()
    skipped["results"][1] = {
        "area": "tx",
        "name": "keying",
        "value": 0,
        "unit": "",
        "error": "ValueError: 3 edges",
    }
    ok, rows = perfguard.check([skipped], entry)
    assert not ok
    (row,) = [r for r in rows if r["status"] == "fail"]
    assert row["id"] == "tx / keying" and "3 edges" in row["why"]
    gone = report()
    del gone["results"][2]
    ok, _ = perfguard.check([gone], entry)
    assert not ok


def test_new_numbers_are_listed_not_failed():
    entry = perfguard.make_entry([report()])
    extra = [
        {
            "area": "tx",
            "name": "new one",
            "value": 1,
            "unit": "us",
            "guard": {"value": {"kind": "max"}},
        },
        {"area": "dsp", "name": "GPU", "value": 0, "unit": "MS/s", "skipped": True, "note": "none"},
    ]
    ok, rows = perfguard.check([report(extra=extra)], entry)
    assert ok
    assert {r["id"] for r in rows if r["status"] == "new"} == {"tx / new one", "dsp / GPU"}


def test_entry_keeps_each_number_at_its_worst():
    entry = perfguard.make_entry([report(rt=10.0, edge=10.0), report(rt=8.0, edge=12.0)])
    assert entry["metrics"]["dsp / NBFM rx :: realtime_x"]["value"] == 4.0
    assert entry["metrics"]["tx / keying"]["value"] == 12.0
    assert entry["commit"] == "abc123" and entry["speed_index"] == 2.0


def test_cli_check_and_baseline(tmp_path):
    rep = tmp_path / "r.json"
    rep.write_text(json.dumps(report()))
    base = tmp_path / "perf" / "baselines.json"
    # No baseline for this machine yet: fails unless allowed, and prints the entry.
    code, text = run("perf", "check", str(rep), "--baseline", str(base))
    assert code == 3 and '"ci-x86-quick"' in text
    code, _ = run("perf", "check", str(rep), "--baseline", str(base), "--allow-missing")
    assert code == 0
    code, text = run("perf", "baseline", str(rep), "--baseline", str(base))
    assert code == 0 and "ci-x86-quick" in text
    summary = tmp_path / "summary.md"
    code, text = run("perf", "check", str(rep), "--baseline", str(base), "--summary", str(summary))
    assert code == 0 and "0 past it" in text.replace("**", "")
    assert summary.read_text(encoding="utf-8") == text
    slow = tmp_path / "slow.json"
    slow.write_text(json.dumps(report(edge=50.0)))
    code, text = run("perf", "check", str(slow), "--baseline", str(base))
    assert code == 1 and "Past the baseline" in text and "tx / keying" in text
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"schema": 9, "machines": {}}))
    code, text = run("perf", "check", str(rep), "--baseline", str(bad))
    assert code == 2 and "schema" in text


def test_other_cpu_level_falls_back_to_the_same_runner(tmp_path):
    rep = report()
    rep["sdrdsp"].update(cpu_level="x86-64-v4")
    path = tmp_path / "r.json"
    path.write_text(json.dumps(rep))
    base = tmp_path / "b.json"
    assert run("perf", "baseline", str(path), "--baseline", str(base))[0] == 0
    # The same runner type on an older CPU (no AVX-512): its own key is missing.
    rep["sdrdsp"].update(cpu_level="x86-64-v3")
    path.write_text(json.dumps(rep))
    code, text = run("perf", "check", str(path), "--baseline", str(base))
    assert code == 0 and "compared with `ci-x86-x86-64-v4-quick`" in text
