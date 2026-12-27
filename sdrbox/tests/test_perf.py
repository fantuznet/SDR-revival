import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sdrbox.cli import main

from sdrbox import perf

CPUINFO_X86 = """processor\t: 0
model name\t: Intel(R) Core(TM) i5-4590 CPU @ 3.30GHz
flags\t\t: fpu sse2 pni ssse3 cx16 sse4_1 sse4_2 popcnt lahf_lm avx xsave avx2 fma bmi1 bmi2 f16c abm movbe
processor\t: 1
model name\t: Intel(R) Core(TM) i5-4590 CPU @ 3.30GHz
"""
CPUINFO_PI4 = """processor\t: 0
BogoMIPS\t: 108.00
Features\t: fp asimd evtstrm crc32 cpuid
CPU part\t: 0xd08
"""


def run(*argv):
    out = io.StringIO()
    return main(list(argv), out=out), out.getvalue()


def test_cpu_info(tmp_path):
    p = tmp_path / "cpuinfo"
    p.write_text(CPUINFO_X86)
    assert perf.cpu_info(p) == {
        "model": "Intel(R) Core(TM) i5-4590 CPU @ 3.30GHz",
        "simd": ["sse4_2", "avx", "avx2", "fma"],
        "level": "x86-64-v3",
    }
    p.write_text(CPUINFO_PI4)
    assert perf.cpu_info(p) == {"model": "Cortex-A72", "simd": ["asimd"], "level": "armv8-a"}


def test_cpu_level_old_x86_and_volk_profile(tmp_path):
    assert perf.cpu_level({"fpu", "sse", "sse2", "pni", "ssse3"}) == "x86-64-v1"
    westmere = {"fpu", "sse2", "cx16", "lahf_lm", "popcnt", "pni", "sse4_1", "sse4_2", "ssse3"}
    assert perf.cpu_level(westmere) == "x86-64-v2"
    assert perf.cpu_level(westmere | {"avx", "xsave"}) == "x86-64-v2"  # Sandy Bridge: AVX only
    assert perf.cpu_level({"half", "neon", "vfpv4"}) in ("armv7", "armv8-a")
    assert perf.volk_profile(tmp_path) is None
    (tmp_path / "info.json").write_text('{"date": "2026-12-16 01:00 UTC"}')
    assert perf.volk_profile(tmp_path) == "2026-12-16 01:00 UTC"


def test_os_release_and_memory(tmp_path):
    rel = tmp_path / "os-release"
    rel.write_text('PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nID=debian\nVERSION_ID="13"\n')
    assert perf.os_release(rel)["VERSION_ID"] == "13"
    assert perf.os_release(tmp_path / "missing") == {}
    mem = tmp_path / "meminfo"
    mem.write_text("MemTotal:        8000000 kB\n")
    assert perf.mem_total_gb(tmp_path) == 7.6
    assert perf.mem_total_gb(tmp_path / "missing") is None


def test_host_info_and_label(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_OS", "Linux")
    monkeypatch.setenv("RUNNER_ARCH", "ARM64")
    monkeypatch.setenv("SDRBOX_PERF_IMAGE", "debian:trixie")
    h = perf.host_info()
    assert h["arch"] and h["cores"] and h["sdrbox"]
    assert h["ci"] == {"runner_os": "Linux", "runner_arch": "ARM64", "image": "debian:trixie"}
    assert perf.default_label({"os_id": "debian", "os_version": "13", "arch": "aarch64"}) == (
        "debian 13 aarch64"
    )


def test_a_windows_download_knows_its_commit(monkeypatch, tmp_path):
    monkeypatch.setattr(perf, "__file__", str(tmp_path / "python/Lib/sdrbox/perf.py"))
    monkeypatch.setenv("SDRBOX_HOME", str(tmp_path))
    assert perf.host_info()["commit"] is None
    (tmp_path / "build.txt").write_text("commit " + "0123456789" * 4 + "\r\n", encoding="ascii")
    assert perf.host_info()["commit"] == "01234567"


def test_storage_benchmark(tmp_path):
    res = perf.bench_storage(0.01, tmp_path)
    names = [r["name"] for r in res]
    assert "store one decode per transaction" in names
    assert "write a recording to the data disk" in names
    assert all(r["value"] > 0 for r in res)
    assert next(r for r in res if r["unit"] == "MB/s")["realtime_x"] > 0
    assert list(tmp_path.iterdir()) == []  # cleaned up


def test_api_benchmark():
    res = perf.bench_api(0.05)
    assert [r["area"] for r in res] == ["api"] * 4
    assert all(r["value"] > 0 and r["p95_ms"] >= 0 for r in res)


def fake_sdrdsp(code=0, results=None, stderr=""):
    report = {"tool": "sdrdsp perf", "env": {"gnuradio": "3.10.12.0"}, "results": results or []}
    calls = []

    def runner(argv, timeout):
        calls.append(list(argv))
        return code, json.dumps(report) if code == 0 else "", stderr

    return runner, calls


def test_run_merges_sdrdsp(tmp_path):
    dsp = [{"area": "dsp", "name": "x", "value": 2.0, "unit": "MS/s", "realtime_x": 1.5}]
    runner, calls = fake_sdrdsp(results=dsp)
    rep = perf.run(["storage", "dsp"], quick=True, label="box", data_dir=tmp_path, runner=runner)
    assert rep["label"] == "box" and rep["quick"] is True
    assert rep["sdrdsp"] == {"gnuradio": "3.10.12.0"}
    assert rep["results"][-1] == dsp[0]
    assert calls[0][-3:] == ["--areas", "dsp", "--quick"]
    assert "PYTHONPATH=" in calls[0][1]


def test_run_one_sdrdsp_process_per_area():
    # Each area alone, so its peak memory row is its own; the speed index
    # of the report is the median of the runs.
    speeds = iter([2.0, 4.0, 3.0])
    calls = []

    def runner(argv, timeout):
        calls.append(argv[argv.index("--areas") + 1])
        area = calls[-1]
        rep = {
            "env": {"gnuradio": "3.10", "speed_index": next(speeds)},
            "results": [{"area": area, "name": "peak memory", "value": 50, "unit": "MB"}],
        }
        return 0, json.dumps(rep), ""

    rep = perf.run(["stream", "dsp", "tx"], runner=runner)
    assert calls == ["stream", "dsp", "tx"]
    assert [r["area"] for r in rep["results"]] == ["stream", "dsp", "tx"]
    assert rep["sdrdsp"]["speed_index"] == 3.0


def test_run_without_sdrdsp():
    runner, _ = fake_sdrdsp(
        code=1, stderr="Traceback\nModuleNotFoundError: No module named 'gnuradio'"
    )
    rep = perf.run(["stream", "decoders"], runner=runner)
    assert [r["area"] for r in rep["results"]] == ["stream", "decoders"]
    assert all(r["skipped"] for r in rep["results"])
    assert "gnuradio" in rep["results"][0]["note"]


def test_run_survives_a_broken_area(monkeypatch):
    monkeypatch.setattr(perf, "bench_api", lambda s: 1 / 0)
    rep = perf.run(["api"])
    assert rep["results"][0]["error"].startswith("ZeroDivisionError")


def report(label, value, extra=None):
    return {
        "tool": "sdrbox perf",
        "label": label,
        "created": "2026-12-13T18:00:00Z",
        "host": {"os": "Debian GNU/Linux 13", "arch": "x86_64", "cpu": "i5", "simd": ["avx2"]},
        "sdrdsp": {"gnuradio": "3.10.12.0", "volk_machine": "avx2_64_mmx_orc"},
        "results": [
            {
                "area": "dsp",
                "name": "fft",
                "value": value,
                "unit": "MS/s",
                "realtime_x": value / 20,
            },
            {"area": "storage", "name": "search", "value": value / 10, "unit": "ms"},
            {
                "area": "decoders",
                "name": "mm",
                "value": 50,
                "unit": "x realtime",
                "decoded": 3,
                "expected": 4,
            },
            *(extra or []),
        ],
    }


def test_compare_table():
    md = perf.compare(
        [
            report("debian x86", 100),
            report(
                "pi4",
                25,
                [
                    {
                        "area": "api",
                        "name": "only here",
                        "value": 0,
                        "unit": "req/s",
                        "skipped": True,
                    }
                ],
            ),
        ]
    )
    lines = md.splitlines()
    assert lines[0] == "| Area | Benchmark | Unit | debian x86 | pi4 |"
    assert "| dsp | fft | MS/s | 100 (5.00×) | 25.0 (1.25×) · 0.25 |" in lines
    # Latencies: lower is better, so the ratio is inverted (pi4 is 4x faster here).
    assert "| storage | search | ms | 10.0 | 2.50 · 4.00 |" in lines
    assert "| decoders | mm | x realtime | 50.0 [3/4] | 50.0 [3/4] · 1.00 |" in lines
    assert "| api | only here | req/s | – | skipped |" in lines
    assert "VOLK avx2_64_mmx_orc" in md and "relative to debian x86" in md
    assert perf.compare([]) == ""


def test_save_load_list(tmp_path):
    path = perf.save(report("Debian 13 x86_64", 10), tmp_path)
    assert path.name == "perf-20261213T180000Z-Debian-13-x86-64.json"
    assert perf.load(path)["label"] == "Debian 13 x86_64"
    (tmp_path / "perf-bad.json").write_text("{}")
    assert [p for p, _ in perf.list_reports(tmp_path)] == [path]
    assert perf.save(report("x", 1), Path("/proc/forbidden")) is None
    with pytest.raises(ValueError):
        perf.load(tmp_path / "perf-bad.json")


def test_save_names_match_report_ids(tmp_path):
    # Long or non-ASCII labels still give a short id the API accepts.
    path = perf.save(report("Zürich 🛰 " + "x" * 400, 1), tmp_path)
    assert perf.REPORT_ID.fullmatch(path.stem) and len(path.name) < 120
    assert [p.stem for p, _ in perf.list_reports(tmp_path)] == [path.stem]


def test_cli(tmp_path, monkeypatch):
    monkeypatch.setattr(perf, "_run", fake_sdrdsp()[0])
    out = tmp_path / "out"
    code, text = run("perf", "run", "--areas", "storage,dsp", "--quick", "--out", str(out),
                     "--label", "t")  # fmt: skip
    assert code == 0 and "| storage |" in text
    (saved,) = out.glob("perf-*.json")
    code, text = run("perf", "run", "--areas", "storage", "--quick", "--no-save", "--json")
    assert code == 0 and json.loads(text)["tool"] == "sdrbox perf"
    code, text = run("perf", "compare", str(saved), str(saved))
    assert code == 0 and text.count("| storage |") >= 1
    code, text = run("perf", "show", str(saved))
    assert code == 0
    code, text = run("perf", "compare", str(tmp_path / "nope.json"))
    assert code == 2
    code, text = run("perf", "run", "--areas", "gpu")
    assert code == 2 and "unknown area" in text


def test_routes(tmp_path):
    from fastapi import FastAPI

    perf.save(report("a", 10), tmp_path)
    ext = perf.make_extension(SimpleNamespace(perf_dir=str(tmp_path)), None, None)
    app = FastAPI()
    ext.routes(app)
    c = TestClient(app)
    res = c.get("/api/perf").json()
    assert res["host"]["arch"] and res["reports"][0]["label"] == "a"
    rid = res["reports"][0]["id"]
    assert c.get(f"/api/perf/{rid}").json()["label"] == "a"
    assert "| dsp | fft |" in c.get(f"/api/perf/compare?ids={rid},{rid}").text
    assert c.get("/api/perf/perf-nope").status_code == 404
    assert c.get("/api/perf/other").status_code == 400
    assert ext.status()["reports"] == 1


def test_legacy_report_names(tmp_path):
    from fastapi import FastAPI

    # Older versions used str.isalnum() for label characters, including Unicode.
    rid = "perf-20261213T180000Z-Zürich-東京"
    (tmp_path / f"{rid}.json").write_text(json.dumps(report("legacy", 10)))
    ext = perf.make_extension(SimpleNamespace(perf_dir=str(tmp_path)), None, None)
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as c:
        assert [r["id"] for r in c.get("/api/perf").json()["reports"]] == [rid]
        assert c.get(f"/api/perf/{rid}").json()["label"] == "legacy"
        assert c.get("/api/perf/perf-..%5Cbad").status_code == 400


def test_report_reading_is_bounded(tmp_path, monkeypatch):
    big = tmp_path / "perf-20261213T180000Z-big.json"
    big.write_text(json.dumps(report("big", 1)) + " " * 64)
    monkeypatch.setattr(perf, "MAX_REPORT_BYTES", 32)
    with pytest.raises(ValueError, match="larger than"):
        perf.load(big, limit=32)
    assert perf.list_reports(tmp_path) == []
    monkeypatch.undo()
    for i in range(5):
        r = report(f"m{i}", 10)
        r["created"] = f"2026-12-1{i}T18:00:00Z"
        perf.save(r, tmp_path)
    assert [r["label"] for _, r in perf.list_reports(tmp_path, limit=2)] == ["m4", "m3"]
    # Names that are not report ids (as an id would be refused) are ignored.
    (tmp_path / "perf-x.y.json").write_text(json.dumps(report("odd", 1)))
    assert all(p.stem != "perf-x.y" for p in perf.report_paths(tmp_path))


def test_routes_limit_listing_and_compare_and_cache_summaries(tmp_path, monkeypatch):
    from fastapi import FastAPI

    for i in range(4):
        r = report(f"m{i}", 10)
        r["created"] = f"2026-12-1{i}T18:00:00Z"
        perf.save(r, tmp_path)
    monkeypatch.setattr(perf, "MAX_REPORTS", 3)
    monkeypatch.setattr(perf, "MAX_COMPARE", 2)
    ext = perf.PerfExtension(tmp_path)
    ext._host = {"arch": "x86_64"}
    app = FastAPI()
    ext.routes(app)
    c = TestClient(app)
    res = c.get("/api/perf").json()
    assert [p["label"] for p in res["reports"]] == ["m3", "m2", "m1"]
    assert res["total"] == 4 and res["limit"] == 3 and res["dir"] == str(tmp_path)
    ids = [p["id"] for p in res["reports"]]
    assert c.get(f"/api/perf/compare?ids={ids[0]},{ids[1]},{ids[2]}").status_code == 400
    assert c.get("/api/perf/compare?ids=,").status_code == 400
    assert c.get(f"/api/perf/compare?ids={ids[0]},{ids[1]}").status_code == 200
    assert c.get("/api/perf/perf-..%5C..%5Csecret").status_code == 400
    # Unchanged files are not parsed again; status uses the cached count.
    loads = []
    real = perf.load
    monkeypatch.setattr(perf, "load", lambda p, *a: loads.append(p) or real(p, *a))
    c.get("/api/perf")
    assert loads == []
    assert ext.status()["reports"] == 3 and loads == []
    ext._count = (0.0, 3)  # stale: status refreshes, still without re-parsing
    monkeypatch.setattr(perf.time, "monotonic", lambda: perf.STATUS_CACHE_S + 1)
    assert ext.status()["reports"] == 3 and loads == []


def test_report_listing_limits_scanned_entries_and_comparison_walks(tmp_path, monkeypatch):
    from fastapi import FastAPI

    for i in range(7):
        perf.save(report(f"r{i}", 1), tmp_path)
    ext = perf.PerfExtension(tmp_path)
    ext._host = {"arch": "x86_64"}
    app = FastAPI()
    ext.routes(app)
    scans = []
    scandir = perf.os.scandir

    def count(folder):
        if folder == tmp_path:
            scans.append(1)
        return scandir(folder)

    monkeypatch.setattr(perf.os, "scandir", count)
    monkeypatch.setattr(perf, "MAX_REPORT_ENTRIES", 4)
    monkeypatch.setattr(perf, "MAX_REPORTS", 2)
    with TestClient(app) as client:
        result = client.get("/api/perf").json()
        assert result["partial"] and result["total"] == 4 and len(result["reports"]) == 2
        ids = ",".join(item["id"] for item in result["reports"])
        assert client.get(f"/api/perf/compare?ids={ids}").status_code == 200
        assert len(scans) == 2
        assert client.get("/api/perf/perf-missing").status_code == 503
        monkeypatch.setattr(perf, "MAX_SUMMARY_BYTES", 1)
        listing = client.get("/api/perf").json()
        assert listing["partial"] and listing["reports"] == []


def test_summary_cache_detects_replaced_report_with_matching_size_and_mtime(tmp_path):
    import os

    path = perf.save(report("old", 10), tmp_path)
    ext = perf.PerfExtension(tmp_path)
    assert ext.summaries()[0][0]["label"] == "old"
    original = path.stat()
    replacement = perf.save(report("new", 10), tmp_path)
    replacement.replace(path)
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert (
        path.stat().st_size == original.st_size and path.stat().st_mtime_ns == original.st_mtime_ns
    )
    assert ext.summaries()[0][0]["label"] == "new"
