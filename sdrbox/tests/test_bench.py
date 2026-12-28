import json
import sys
from types import SimpleNamespace

import pytest
from sdrbox.inventory import DEMO_DEVICES, Device

from sdrbox import bench
from sdrbox import config as cfg

STATIONS = """
devices:
  rtl:     {match: {driver: rtlsdr, serial: "00000001"}, ppm: 1.5}
  nesdr:   {match: {driver: rtlsdr, serial: "00000002"}}
  bladerf: {match: {driver: bladerf}, options: {xb200: auto}}
  ghost:   {match: {driver: hackrf, serial: nope}}
stations: {}
"""


def result(**kw):
    base = {
        "event": "bench",
        "samples": 2_400_000,
        "elapsed": 1.0,
        "overflows": 0,
        "timeouts": 0,
        "errors": 0,
        "rate": 2.4e6,
        "rate_measured": 2.4e6,
        "rate_error_pct": 0.0,
        "noise_dbfs": -45.2,
        "dc_dbfs": -60.0,
        "ppm": None,
        "carrier_snr_db": None,
    }
    return {**base, **kw}


@pytest.fixture
def conf(tmp_path):
    path = tmp_path / "stations.yaml"
    path.write_text(STATIONS)
    return path


def resolved(conf_path):
    conf = cfg.load(conf_path)
    found = [Device.from_kwargs(d) for d in DEMO_DEVICES]
    return conf, cfg.resolve(conf, found)


def test_plan_builds_sdrdsp_commands_and_skips_missing(conf, tmp_path):
    c, r = resolved(conf)
    plans, skipped = bench.plan(c, r, seconds=5, carrier=100.1e6, sdrdsp_dir=tmp_path, python="py3")
    by = {p.device: p for p in plans}
    assert set(by) == {"rtl", "nesdr", "bladerf"}
    argv = by["rtl"].argv
    assert argv[:6] == ["env", f"PYTHONPATH={tmp_path}", "py3", "-m", "sdrdsp", "bench"]
    assert argv[6] == "rtlsdr:serial=00000001" and argv[7] == "100000000"
    assert "--carrier" in argv and argv[argv.index("--seconds") + 1] == "5"
    assert "--ppm" not in argv  # the raw clock error is measured, not the corrected one
    assert by["bladerf"].freq == 433.92e6
    assert "xb200=auto" in by["bladerf"].argv
    assert skipped == ["ghost: not plugged in"]


def test_plan_skips_radios_that_cannot_tune_there(conf):
    c, r = resolved(conf)
    c2 = cfg.parse({"devices": {"b": {"match": {"driver": "bladerf"}}}, "stations": {}})
    r2 = cfg.resolve(
        c2, [Device.from_kwargs(next(d for d in DEMO_DEVICES if d["driver"] == "bladerf"))]
    )
    plans, skipped = bench.plan(c2, r2, freq=100e6)
    assert plans == [] and "outside its range" in skipped[0]
    # The XB-200 brings the bladeRF down to 60 kHz.
    plans, _ = bench.plan(c, r, ["bladerf"], freq=100e6)
    assert plans[0].freq == 100e6


def test_plan_rejects_unknown_names(conf):
    c, r = resolved(conf)
    with pytest.raises(ValueError, match="unknown device"):
        bench.plan(c, r, ["nope"])


def test_plan_simulated_uses_the_synthetic_radio(conf):
    c, r = resolved(conf)
    plans, _ = bench.plan(c, r, ["rtl"], simulate=True, rate=1e6)
    assert plans[0].argv[6] == "simulate" and "--rate" in plans[0].argv


def judged(res, device="rtl", spec=None, carrier=None, code=0, output=""):
    o = bench.Outcome(device, "rtlsdr", code, res, output)
    bench.judge(o, spec, carrier)
    return o


def test_judge_pass():
    o = judged(result())
    assert o.status == "PASS"
    assert [c[0] for c in o.checks] == ["dropped samples", "sample rate", "level"]


def test_judge_overflows_rate_and_errors_fail():
    o = judged(result(overflows=3, rate_error_pct=-2.0, rate_measured=2.35e6, errors=1))
    status = {c[0]: c[1] for c in o.checks}
    assert status["dropped samples"] == "FAIL" and status["sample rate"] == "FAIL"
    assert status["read errors"] == "FAIL" and o.status == "FAIL"


def test_a_loss_the_driver_kept_quiet_fails_too():
    o = judged(result(lost_s=0.0066))
    assert o.checks[0][:2] == ("dropped samples", "FAIL") and o.status == "FAIL"
    assert o.checks[0][2].endswith(", 0.0066 s missing")
    assert "missing" not in judged(result()).checks[0][2]


def test_judge_timeouts_warn_and_missing_rate_fails():
    assert judged(result(timeouts=2)).status == "WARN"
    assert judged(result(rate_error_pct=None)).status == "FAIL"
    assert judged(result(samples=0)).checks == [("stream", "FAIL", "no samples arrived")]


def test_judge_no_result_shows_the_last_line():
    o = judged(None, code=1, output="Traceback\nerror: rtlsdr not found\n")
    assert o.checks == [("stream", "FAIL", "exit 1: error: rtlsdr not found")]


def test_judge_clock_against_the_stations_file(conf):
    c, _ = resolved(conf)
    spec = c.devices["rtl"]  # ppm: 1.5
    ok = judged(result(ppm=1.9), spec=spec, carrier=100.1e6)
    assert ok.checks[-1][:2] == ("clock", "PASS")
    off = judged(result(ppm=-0.4), spec=spec, carrier=100.1e6)
    assert off.checks[-1][1] == "WARN" and "ppm: -0.4" in off.checks[-1][2]
    lost = judged(result(carrier_snr_db=3.0), spec=spec, carrier=100.1e6)
    assert lost.checks[-1][1] == "WARN" and "not found (SNR 3 dB)" in lost.checks[-1][2]


def test_execute_together_keeps_order():
    plans = [bench.Plan(n, "rtlsdr", 1e8, ["x", "--seconds", "1", n]) for n in "abc"]
    seen = []

    def runner(argv, timeout):
        seen.append(timeout)
        return 0, "noise\n" + json.dumps(result(device=argv[-1]))

    out = bench.execute(plans, together=True, runner=runner)
    assert [o.device for o in out] == ["a", "b", "c"]
    assert all(o.result["device"] == o.device for o in out)
    assert seen == [61.0] * 3
    assert bench.execute(plans[:1], runner=runner)[0].result is not None


def test_parse_ignores_other_json():
    assert bench._parse('{"event": "other"}\nnot json {\n') is None
    assert bench._parse('{bad\n{"event": "bench", "samples": 1}')["samples"] == 1


def test_markdown_verdicts():
    good = judged(result())
    warn = judged(result(timeouts=1))
    text = bench.markdown([good, warn], ["ghost: not plugged in"], "### head")
    assert "| ghost | present | SKIP | not plugged in |" in text
    assert "Overall: **PASS with warnings**" in text
    assert "Overall: **FAIL**" in bench.markdown([judged(result(overflows=1))], [], "h")


def args(conf, tmp_path, **kw):
    base = dict(
        config=str(conf),
        simulate="demo",
        freq=None,
        carrier=None,
        rate=None,
        device=[],
        seconds=1.0,
        together=False,
        json=False,
        report_dir=str(tmp_path / "reports"),
    )
    return SimpleNamespace(**{**base, **kw})


def test_cmd_bench_end_to_end_with_fake_runner(conf, tmp_path, capsys):
    import io

    calls = []

    def runner(argv, timeout):
        calls.append(argv)
        return 0, json.dumps(result(ppm=1.4))

    out = io.StringIO()
    code = bench.cmd_bench(args(conf, tmp_path, carrier="100.1M"), out, runner=runner)
    text = out.getvalue()
    assert code == 0, text
    # --carrier alone tunes 100 kHz below it, away from the DC spike.
    assert calls[0][7] == "100000000"
    assert "Overall: **PASS" in text and "Saved" in text
    saved = json.loads(next((tmp_path / "reports").glob("bench-*.json")).read_text())
    assert {r["device"] for r in saved["results"]} == {"rtl", "nesdr", "bladerf"}


def test_cmd_bench_json_and_failure_exit(conf, tmp_path):
    import io

    out = io.StringIO()
    code = bench.cmd_bench(
        args(conf, tmp_path, json=True, device=["rtl"]),
        out,
        runner=lambda a, t: (0, json.dumps(result(overflows=2))),
    )
    assert code == 1
    report = json.loads(out.getvalue().split("\n", 1)[1].split("\nSaved")[0])
    assert report["results"][0]["status"] == "FAIL"


def test_cmd_bench_errors(conf, tmp_path):
    import io

    out = io.StringIO()
    assert bench.cmd_bench(args(tmp_path / "none.yaml", tmp_path), out) == 2
    assert bench.cmd_bench(args(conf, tmp_path, freq="abc"), out) == 2
    assert bench.cmd_bench(args(conf, tmp_path, device=["nope"]), out) == 2
    assert bench.cmd_bench(args(conf, tmp_path, device=["ghost"]), out) == 1
    assert "No radio to test" in out.getvalue()


def test_save_reports_unwritable_folder(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert bench.save({}, blocker / "sub") is None


def test_run_reports_missing_program_timeout_and_output_flood(monkeypatch):
    code, _ = bench.run(["/nonexistent/prog"], 1)
    assert code == 126
    code, _ = bench.run(["sleep", "5"], 0.2)
    assert code == 124
    assert bench.run(["echo", "hi"], 5) == (0, "hi\n")
    monkeypatch.setattr(bench, "BENCH_STDOUT_MAX", 1024)
    code, output = bench.run(
        [sys.executable, "-c", "import os,time; os.write(1,b'x'*2048); time.sleep(60)"],
        5,
    )
    assert code == 125 and output == "child stdout exceeded 1024 bytes"


@pytest.mark.parametrize("driver", ["airspy", "hackrf"])
@pytest.mark.parametrize(
    "ppm, verdict",
    [(0.03, "PASS"), (-0.2, "PASS"), (0.2, "PASS"), (-0.201, "FAIL"), (0.204, "FAIL")],
)
def test_external_carrier_error_is_judged_before_rounding(driver, ppm, verdict):
    c = cfg.parse({"devices": {"rx": {"match": {"driver": driver}, "clock": "external"}}})
    outcome = judged(result(ppm=ppm), spec=c.devices["rx"], carrier=144.3e6)
    label, status, detail = outcome.checks[-1]
    assert label == "clock" and status == outcome.status == verdict
    assert f"{ppm:+.3f} ppm against carrier" in detail and "locked" not in detail
    assert ("reference lock unverified" if status == "PASS" else "outside ±0.2 ppm") in detail


@pytest.mark.parametrize(
    "value",
    [None, "disabled", "bypass", "50M", "144M", "222M", "auto1db", "auto3db", "auto", "custom"],
)
def test_bladerf_bench_and_dashboard_agree(value):
    from sdrbox import capabilities

    options = {} if value is None else {"xb200": value}
    radio = {"match": {"driver": "bladerf"}, "options": options}
    config = cfg.parse({"devices": {"b": radio}})
    found = [Device.from_kwargs(d) for d in DEMO_DEVICES]
    radios = cfg.resolve(config, found)
    enabled = value not in (None, "disabled", "bypass")
    ranges = capabilities.ranges("bladerf", options)
    assert ranges == [(60e3 if enabled else 300e6, 3800e6)]
    for freq in (98.5e6, 433.92e6):
        plans, _ = bench.plan(config, radios, freq=freq)
        assert bool(plans) == capabilities.reaches(ranges, freq) == (enabled or freq >= 300e6)
        if plans:
            settings = [a for a in plans[0].argv if a.startswith("xb200=")]
            expected = "disabled" if value == "bypass" else value
            assert settings == ([] if value is None else [f"xb200={expected}"])


def test_bladerf_filter_typo_is_not_an_expansion_board():
    from sdrbox import capabilities

    options = {"xb200": "atuo"}
    with pytest.raises(cfg.ConfigError, match=r"xb200.*atuo.*auto"):
        cfg.parse({"devices": {"b": {"match": {"driver": "bladerf"}, "options": options}}})
    with pytest.raises(ValueError, match="xb200"):
        capabilities.ranges("bladerf", options)


def test_bench_separate_converter_shifts_only_out_of_range_tunings():
    radio = {
        "match": {"driver": "bladerf"},
        "options": {"xb200": "disabled"},
        "upconverter": "250M",
    }
    config = cfg.parse({"devices": {"b": radio}})
    radios = cfg.resolve(config, [Device.from_kwargs(d) for d in DEMO_DEVICES])
    for freq, tuned in ((98.5e6, 348.5e6), (433.92e6, 433.92e6)):
        plans, _ = bench.plan(config, radios, freq=freq, carrier=freq + 100e3)
        argv = plans[0].argv
        assert plans[0].freq == freq
        assert argv[7] == str(int(tuned))
        assert argv[argv.index("--carrier") + 1] == str(int(tuned + 100e3))
    assert not bench.plan(config, radios, freq=10e6)[0]


def test_bench_translates_openwebrx_direct_sampling_for_soapy():
    radio = {
        "match": {"driver": "rtlsdr", "serial": "00000001"},
        "options": {"direct_sampling": 2},
    }
    config = cfg.parse({"devices": {"r": radio}})
    radios = cfg.resolve(config, [Device.from_kwargs(d) for d in DEMO_DEVICES])
    plans, _ = bench.plan(config, radios, freq=7.1e6)
    assert "direct_samp=2" in plans[0].argv and "direct_sampling=2" not in plans[0].argv
