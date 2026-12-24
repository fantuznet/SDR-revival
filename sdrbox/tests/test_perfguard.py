import io
import json

from sdrbox.cli import main

from sdrbox import perfguard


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


def vulkan_report(speed, rt, cost, *, channels=16, device="cpu"):
    rep = report(speed=speed, label="ubuntu:26.04 x86-64")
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


def test_lavapipe_replays_quick_ci_failures_with_the_stored_limits():
    # #250, jobs 159658438438 and 159421664910. The second is a legacy report.
    current = vulkan_report(7.35, 1.33, 0.1264)
    old = vulkan_report(7.174, 0.93, 0.0914, channels=32)
    del old["results"][0]["vulkan_type"]
    old["results"][0]["note"] = "GPU: llvmpipe (LLVM 22.1.2, 256 bits) (cpu)"
    for rep, baseline in [
        (current, vulkan_report(6.0745, 2.20, 0.0795)),
        (old, vulkan_report(6.0745, 1.45, 0.0618, channels=32)),
    ]:
        ok, rows = perfguard.check([rep], perfguard.make_entry([baseline]))
        assert ok and len(rows) == 2
        assert all(r["status"] == "ok" for r in rows)


def test_software_vulkan_keeps_raw_limits_and_hardware_keeps_cpu_scaling():
    for count in (8, 16, 32):
        entry = perfguard.make_entry([vulkan_report(5, 2, 0.1, channels=count)])
        same = vulkan_report(9, 2, 0.1, channels=count)
        ok, rows = perfguard.check([same], entry)
        assert ok and all(r["delta"] == 0 for r in rows)
        slow = vulkan_report(2, 1.19, 0.181, channels=count)
        ok, rows = perfguard.check([slow], entry)
        assert not ok and [r["status"] for r in rows] == ["fail", "fail"]
        assert perfguard.check([slow, same], entry)[0]

    physical = vulkan_report(4, 2, 0.1, device="discrete")
    entry = perfguard.make_entry([physical])
    assert perfguard.check([vulkan_report(2, 1, 0.2, device="discrete")], entry)[0]
    # No usable common reference. Keep the ordinary per-run scaling.
    for missing in (None, 0, True, "4", float("inf")):
        assert perfguard.check([vulkan_report(2, 1, 0.2)], {**entry, "speed_index": missing})[0]


def test_lavapipe_multirun_baseline_and_unmatched_cpu_level(tmp_path):
    one = vulkan_report(5, 2, 0.1)
    two = vulkan_report(10, 1.8, 0.11)
    entry = perfguard.make_entry([one, two])
    assert entry["speed_index"] == 5
    ok, rows = perfguard.check([vulkan_report(7, 1.8, 0.11)], entry)
    assert ok and all(abs(r["delta"]) < 1e-6 for r in rows)
    path = tmp_path / "perf.json"
    baseline = tmp_path / "base.json"
    path.write_text(json.dumps(one))
    assert run("perf", "baseline", str(path), "--baseline", str(baseline))[0] == 0
    code, text = run("perf", "check", str(path), "--baseline", str(baseline))
    assert code == 0 and "baseline speed index in both columns" in text
    # AVX2 machines borrowing AVX-512 baselines must still scale to the reference.
    slower = vulkan_report(2.5, 1, 0.2)
    slower["sdrdsp"]["cpu_level"] = "x86-64-v3"
    path.write_text(json.dumps(slower))
    code, text = run("perf", "check", str(path), "--baseline", str(baseline))
    assert code == 0 and "compared with" in text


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
