import io
import json
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import calibration as cal
from sdrbox import cli, clockproof, clockref
from sdrbox import config as cfg
from sdrbox import firmware as fw

STATIONS = """
devices:
  rtl:    {match: {driver: rtlsdr, serial: "00000001"}, ppm: 1.5}
  nesdr:  {match: {driver: rtlsdr, serial: "00000002"}}
  airspy: {match: {driver: airspy}, clock: external}
  ghost:  {match: {driver: hackrf, serial: nope}}
stations: {}
"""


@pytest.fixture
def conf(tmp_path):
    path = tmp_path / "stations.yaml"
    path.write_text(STATIONS)
    return path


def run(conf, log, *argv, runner=None, monkeypatch=None):
    out = io.StringIO()
    if runner is not None:
        monkeypatch.setattr(cal.bench, "run", runner)
    args = cli.build_parser().parse_args(
        ["--config", str(conf), "--simulate", "demo", "calibrate", "--log", str(log), *argv]
    )
    return args.func(args, out), out.getvalue()


def fake_runner(outputs):
    """Answer the sdrdsp calls in turn with these JSON results (None: a failure)."""
    calls = []

    def runner(argv, timeout):
        calls.append(list(argv))
        value = outputs[len(calls) - 1] if len(calls) <= len(outputs) else None
        if value is None:
            return 1, "error: radio busy"
        return 0, "log line\n" + json.dumps(value) + "\n"

    runner.calls = calls
    return runner


def resolved(conf_path):
    from sdrbox.inventory import DEMO_DEVICES, Device

    conf = cfg.load(conf_path)
    return conf, cfg.resolve(conf, [Device.from_kwargs(d) for d in DEMO_DEVICES])


def test_plans_for_real_radios(conf):
    c, r = resolved(conf)
    plans, skipped = cal.ppm_plans(c, r, (), dab="12C", carrier=None, seconds=5, simulate=False)
    assert [p.device for p in plans] == ["rtl", "nesdr", "airspy"]
    argv = plans[0].argv
    assert argv[argv.index("-m") + 1 :] == [
        "sdrdsp",
        "calibrate",
        "dab",
        "rtlsdr:serial=00000001",
        "--seconds",
        "5",
        "12C",
        "--setting",
        "biastee=false",
    ]
    # The simulated Blog V3 now reports both USB identity strings. Its
    # switch must be off, and the NESDR must receive no such command.
    assert not any(arg.startswith("biastee=") for arg in plans[1].argv)
    assert "airspy:serial=a74068c82f531693" in plans[-1].argv
    long, why = cal.ppm_plans(c, r, ["airspy"], dab="12C", carrier=None, seconds=20, simulate=False)
    assert not long and "--seconds 10" in why[0]
    assert any(s.startswith("ghost:") for s in skipped)
    plans, _ = cal.ppm_plans(c, r, ["airspy"], dab=None, carrier=145e6, seconds=5, simulate=False)
    carrier_argv = plans[0].argv
    assert carrier_argv[carrier_argv.index("--carrier") + 1] == "145000000"
    assert "144900000" in carrier_argv and "biastee=false" in carrier_argv
    plans, _ = cal.ppm_plans(c, r, ["rtl"], dab="scan", carrier=None, seconds=5, simulate=True)
    assert "--scan" in plans[0].argv and "simulate" in plans[0].argv
    assert "--simulate-ppm" in plans[0].argv


def test_a_fixed_dab_gain_reaches_sdrdsp(conf, tmp_path, monkeypatch):
    runner = fake_runner([{"event": "calibration", **DAB_RESULT}])
    log = tmp_path / "gain.log"
    run(
        conf,
        log,
        "ppm",
        "rtl",
        "--dab",
        "12C",
        "--gain",
        "36",
        runner=runner,
        monkeypatch=monkeypatch,
    )
    argv = runner.calls[0]
    assert argv[argv.index("--gain") + 1] == "36"
    for wrong in (("--gain", "nan"), ("--gain", "200")):
        assert run(conf, log, "ppm", "rtl", "--dab", "12C", *wrong)[0] == 2
    # A carrier measurement takes it as well.
    c, r = resolved(conf)
    (plan,), _ = cal.ppm_plans(
        c, r, ["rtl"], dab=None, carrier=145e6, seconds=2, simulate=False, gain=20.0
    )
    assert plan.argv[plan.argv.index("--gain") + 1] == "20"


def test_log_drift_and_bad_lines(tmp_path):
    log = tmp_path / "cal" / "log.jsonl"
    t0 = time.time() - 3 * 86400
    for i, ppm in enumerate([1.0, 1.1, 1.2, 1.3]):
        assert cal.append(log, {"kind": "ppm", "time": t0 + i * 86400, "device": "rtl", "ppm": ppm})
    cal.append(log, {"kind": "ppm", "time": t0, "device": "hackrf", "ppm": None})
    with open(log, "a") as fh:
        fh.write('{"cut short\n\n')
    stats = cal.drift(cal.read(log))
    assert set(stats) == {"rtl"}
    s = stats["rtl"]
    assert s["count"] == 4 and s["latest"] == 1.3 and s["per_day"] == pytest.approx(0.1)
    assert s["min"] == 1.0 and len(s["history"]) == 4
    assert cal.read(tmp_path / "missing.jsonl") == []
    (tmp_path / "file").write_text("")
    assert not cal.append(tmp_path / "file" / "x", {})  # parent is a file
    md = cal.log_markdown(stats)
    assert "| rtl | 4 | +1.300 ppm" in md and "+0.100 ppm" in md
    assert "No clock measurements" in cal.log_markdown({})


def test_drift_leaves_out_dab_results_without_a_usable_timing(tmp_path):
    # Logged by an older version, which kept a result with ± 12.9 ppm.
    def entry(time, ppm, err, device="hackrf"):
        detail = {"ppm_timing_err": err, "quality": 0.98}
        return {
            "kind": "ppm", "time": time, "device": device, "method": "dab",
            "reference": "12A", "ppm": ppm, "detail": detail,
        }  # fmt: skip

    old = [entry(1000, 114.259, 17.032), entry(2000, 249.561, 12.854)]
    assert cal.drift(old) == {}
    stats = cal.drift([*old, entry(1500, 5.6, 0.004)])["hackrf"]
    assert stats["latest"] == stats["max"] == 5.6 and stats["count"] == 1


def noise(device, antenna, gain, signals, peak, floor, clip=0.0, band=(144e6, 146e6)):
    return {
        "kind": "noise",
        "device": device,
        "antenna": antenna,
        "band": list(band),
        "gain": gain,
        "signals": signals,
        "peak_db": peak,
        "floor_db": floor,
        "clip_pct": clip,
    }


def test_antenna_ranking():
    entries = [
        noise("rtl", "attic", 20, 3, -40, -90),
        noise("rtl", "roof", 20, 9, -30, -85),
        noise("rtl", "roof", 40, 9, -10, -70, clip=2.0),
        noise("rtl", "attic", 40, 3, -20, -75),
        noise("rtl", "discone", 20, 9, -35, -88),
        noise("rtl", "roof", 0, 1, -60, -100, band=(430e6, 440e6)),  # alone in its band
        {"kind": "noise", "device": "rtl", "antenna": "", "band": [1, 2], "gain": 0},
    ]
    (rank,) = cal.ranking(entries)
    assert rank["gain"] == 20  # 40 dB clips on the roof antenna
    assert [a["antenna"] for a in rank["antennas"]] == ["roof", "discone", "attic"]
    md = cal.antennas_markdown([rank])
    assert "| 1 | roof | 9 | 55 dB | -85 dB |" in md
    assert "No band has two antennas" in cal.antennas_markdown([])
    assert cal.ranking([noise("rtl", "a", 0, 1, 0, -9, 5), noise("rtl", "b", 0, 1, 0, -9, 5)]) == []


def test_ppm_with_dab(conf, tmp_path, monkeypatch):
    log = tmp_path / "log.jsonl"
    runner = fake_runner(
        [
            {
                **DAB_RESULT,
                "event": "calibration",
                "ppm": 1.62,
                "ppm_carrier": 1.62,
                "channel": "12C",
                "ppm_timing": 1.6,
                "agree": True,
            },
            {
                **DAB_RESULT,
                "event": "calibration",
                "ppm": -0.4,
                "ppm_carrier": -0.4,
                "channel": "12C",
                "ppm_timing": 0.9,
                "agree": False,
            },
            {
                **DAB_RESULT,
                "event": "calibration",
                "ppm": 0.6,
                "ppm_carrier": 0.6,
                "channel": "12C",
                "ppm_timing": 0.6,
                "agree": True,
            },
        ]
    )
    code, text = run(
        conf, log, "ppm", "--dab", "12C", "--seconds", "2", runner=runner, monkeypatch=monkeypatch
    )
    assert code == 1, text  # simulated external clock outside tolerance
    assert "| rtl (rtlsdr) | DAB+ 12C | +1.620 | PASS | stations file has 1.5" in text
    assert "| nesdr (rtlsdr) | DAB+ 12C | - | INCONCLUSIVE |" in text and "Unplug the radio" in text
    assert "| airspy (airspy) | DAB+ 12C | +0.600 | FAIL |" in text
    assert "| ghost | DAB+ 12C | - | SKIP |" in text
    entries = cal.read(log)
    assert [(e["device"], e["kind"]) for e in entries] == [
        ("rtl", "ppm"),
        ("airspy", clockproof.MISS),  # a missed reference is no clock history
    ]
    assert list(cal.drift(entries)) == ["rtl"]
    assert entries[0]["simulated"] and "Logged 1 measurement" in text
    assert entries[0]["method"] == "dab" and entries[0]["detail"]["ppm_timing"] == 1.6
    runner = fake_runner([{"event": "calibration", **DAB_RESULT}])
    code, text = run(
        conf, log, "ppm", "rtl", "--dab", "scan", runner=runner, monkeypatch=monkeypatch
    )
    assert code == 0 and "last +1.62" in text and "--scan" in runner.calls[-1]


def test_ppm_with_carrier(conf, tmp_path, monkeypatch):
    log = tmp_path / "log.jsonl"
    runner = fake_runner([{"event": "bench", **CARRIER_RESULT, "ppm": 0.05}])
    code, text = run(
        conf, log, "ppm", "airspy", "--carrier", "145M", runner=runner, monkeypatch=monkeypatch
    )
    assert code == 0 and "Within ±0.2 ppm" in text
    assert cal.read(log)[0]["reference"] == 145e6
    code, text = run(
        conf,
        log,
        "ppm",
        "rtl",
        "--carrier",
        "145M",
        runner=fake_runner([None]),
        monkeypatch=monkeypatch,
    )
    assert code == 1 and "no measurement" in text


def test_judge_ppm():
    spec = cfg.DeviceSpec("x", {}, ppm=1.0)
    ext = cfg.DeviceSpec("y", {}, clock="external")
    assert cal.judge_ppm("x", spec, None)[0] == "FAIL"
    assert cal.judge_ppm("x", spec, 1.4)[0] == "PASS"
    assert cal.judge_ppm("x", spec, 3.0) == ("WARN", "set `ppm: 3.0` under devices: x (now 1)")
    assert cal.judge_ppm("y", ext, 0.5)[0] == "FAIL"
    assert cal.judge_ppm("y", ext, -0.1)[0] == "PASS"


def test_ppm_argument_errors(conf, tmp_path):
    log = tmp_path / "log.jsonl"
    code, text = run(conf, log, "ppm")
    assert code == 2 and "either --dab" in text
    code, text = run(conf, log, "ppm", "nope", "--dab", "12C")
    assert code == 2 and "unknown device nope" in text
    code, text = run(conf, log, "ppm", "ghost", "--dab", "12C")
    assert code == 1 and "No radio to measure" in text


def test_noise_preview_and_explicit_save(conf, tmp_path, monkeypatch):
    log = tmp_path / "log.jsonl"
    code, text = run(conf, log, "noise")
    assert code == 0 and "airspy" in text and "preview" in text
    row = {
        **noise("airspy", "bench", 10, 4, -40, -80),
        "event": "noisemap",
        "rate": 3e6,
        "suggested_gain": 10,
    }

    def runner(argv, timeout):
        runner.argv = argv
        return 0, json.dumps(row, sort_keys=True)

    def sweep(*args):
        return run(conf, log, "noise", "airspy", *args, runner=runner, monkeypatch=monkeypatch)

    code, text = sweep()
    assert code == 0 and "Preview only" in text and "-80 dB" in text
    assert not log.exists() and not {"--antenna", "--rate", "--gains"}.intersection(runner.argv)
    assert sweep("--antenna", "  ")[0] == 2
    assert not log.exists()
    code, text = sweep("--antenna", "bench", "--rate", "3M", "--gains", "10")
    assert code == 0 and "Saved 1" in text
    assert runner.argv[runner.argv.index("--rate") + 1] == "3M"
    assert runner.argv[runner.argv.index("--gains") + 1] == "10"
    (saved,) = cal.read(log)
    assert saved["rate"] == 3e6 and saved["antenna"] == "bench"
    assert not cal.ranking([saved, {**saved, "antenna": "roof", "rate": 2.5e6}])
    assert not cal.ranking([saved, {**saved, "antenna": "roof", "simulated": False}])
    monkeypatch.setattr(cal, "append", lambda *a, **kw: False)
    code, text = sweep("--antenna", "roof")
    assert code == 1 and "Saved 0 of 1" in text


def test_noise_antennas_and_report(conf, tmp_path, monkeypatch):
    log = tmp_path / "log.jsonl"
    rows = [
        {
            "event": "noisemap",
            "band": [144e6, 146e6],
            "gain": g,
            "floor_db": -90 + g,
            "peak_db": -40 + g,
            "signals": 4,
            "clip_pct": 0.0,
            "suggested_gain": 20,
        }
        for g in (0, 20)
    ]

    def runner(argv, timeout):
        runner.argv = argv
        return 0, "\n".join(json.dumps(r) for r in rows) + "\n"

    code, text = run(
        conf, log, "noise", "rtl", "--antenna", "roof", runner=runner, monkeypatch=monkeypatch
    )
    assert code == 0 and "| 144 MHz-146 MHz | 20 dB | -70 dB |" in text
    assert "noisemap" in runner.argv and "simulate" in runner.argv and "roof" in runner.argv
    for r in rows:
        r["signals"] = 2
    run(conf, log, "noise", "rtl", "--antenna", "attic", runner=runner, monkeypatch=monkeypatch)
    code, text = run(conf, log, "antennas")
    assert code == 0 and text.index("roof") < text.index("attic")
    code, text = run(conf, log, "antennas", "--json")
    assert json.loads(text)[0]["antennas"][0]["antenna"] == "roof"
    cal.append(log, {"kind": "ppm", "time": time.time(), "device": "rtl", "ppm": 1.7})
    code, text = run(conf, log, "log", "rtl")
    assert "| rtl | 1 | +1.700 ppm" in text
    code, text = run(conf, log, "log", "--json")
    assert json.loads(text)["rtl"]["latest"] == 1.7
    code, text = run(conf, log, "report")
    assert "| rtl | internal | 1.5 | +1.700 | - |" in text
    assert "| airspy | external | 0 | - | - |" in text
    assert "### Suggested gains" in text and "| rtl | roof | 144 MHz-146 MHz | 20 dB |" in text
    out = tmp_path / "report.md"
    code, text = run(conf, log, "report", "--out", str(out))
    assert code == 0 and out.read_text().startswith("## Calibration report")


def test_antennas_are_not_compared_across_airspy_gain_scales():
    old = [noise("airspy", "roof", 15, 1, -60, -95), noise("airspy", "attic", 15, 1, -60, -96)]
    new = {**noise("airspy", "loop", 15, 9, -30, -75), "gain_stages": "LNA=9,MIX=6,VGA=11"}
    (rank,) = cal.ranking([*old, new])
    assert {a["antenna"] for a in rank["antennas"]} == {"roof", "attic"}
    ranks = cal.ranking([*old, new, {**new, "antenna": "roof"}])
    assert [{a["antenna"] for a in r["antennas"]} for r in ranks] == [
        {"roof", "attic"},
        {"loop", "roof"},
    ]


def test_hackrf_suggestions_from_before_the_shared_out_gain_say_so():
    row = {"driver": "hackrf", "simulated": False}
    assert cal._gain_words(row, 48) == "48 dB, old scale: measure again"
    assert cal._gain_words({**row, "gain_stages": "AMP=0,LNA=40,VGA=28"}, 68) == "68 dB"
    assert cal._gain_words({**row, "simulated": True}, 48) == "48 dB"


def test_airspy_suggestions_name_their_scale(conf, tmp_path):
    """Before the gain steps, 15 on an Airspy left its last stage at 0."""
    log = tmp_path / "log.jsonl"
    row = {"kind": "noise", "time": 1.0, "device": "airspy", "driver": "airspy", "gain": 15,
           "band": [144e6, 146e6], "rate": 2.5e6, "bias_tee": False, "simulated": False,
           "floor_db": -90, "peak_db": -40, "signals": 4, "clip_pct": 0.0,
           "suggested_gain": 15}  # fmt: skip
    cal.append(log, {**row, "antenna": "old"})
    cal.append(log, {**row, "antenna": "new", "gain_stages": "LNA=9,MIX=6,VGA=11"})
    cal.append(log, {**row, "antenna": "bad", "gain_stages": "<script>"})
    code, text = run(conf, log, "report")
    assert code == 0
    assert "| airspy | old | 144 MHz-146 MHz | 15, old scale: measure again |" in text
    assert "| airspy | new | 144 MHz-146 MHz | step 15 |" in text
    assert "script" not in text and "| bad |" not in text


def test_noise_errors(conf, tmp_path, monkeypatch):
    log = tmp_path / "log.jsonl"
    code, text = run(conf, log, "noise", "nope", "--antenna", "a")
    assert code == 2
    code, text = run(conf, log, "noise", "ghost", "--antenna", "a")
    assert code == 1 and "ghost" in text
    code, text = run(
        conf,
        log,
        "noise",
        "rtl",
        "--antenna",
        "a",
        runner=lambda argv, t: (1, "Traceback\nRuntimeError: no match"),
        monkeypatch=monkeypatch,
    )
    assert code == 1 and "no match" in text
    bad = tmp_path / "bad.yaml"
    bad.write_text("devices: [")
    code, text = run(bad, log, "report")
    assert code == 2 and text.startswith("error:")


def test_routes_and_status(tmp_path):
    log = tmp_path / "log.jsonl"
    ext = cal.make_extension(SimpleNamespace(calibration_log=str(log)), None, None)
    app = FastAPI()
    ext.routes(app)
    c = TestClient(app)
    assert c.get("/api/calibration").json() == {"clocks": {}, "antennas": []}
    assert ext.status() is None
    cal.append(log, {"kind": "ppm", "time": time.time(), "device": "rtl", "ppm": 0.8})
    assert c.get("/api/calibration").json()["clocks"]["rtl"]["latest"] == 0.8
    assert ext.status() == {"rtl": 0.8}
    assert ext.script == "calibration.js"
    parser = cli.build_parser()
    args = parser.parse_args(["serve"])
    assert args.calibration_log == str(cal.DEFAULT_LOG)


MEASURE = "/api/calibration/measure"
SWEEP = "/api/calibration/noise"
REPORT = "/api/calibration/report.md"
SWEEP_REQUEST = {"device": "rtl", "bands": "144M:146M", "gains": "0,20", "rate": "2.4M"}
APPLY = "/api/calibration/apply"
DAB = {"method": "dab", "device": "rtl", "channel": "scan"}
CARRIER = {"method": "carrier", "device": "rtl", "carrier": "145M"}
DAB_RESULT = {
    "channel": "12C",
    "frames": 17,
    "quality": 0.9,
    "ppm": 2.345,
    "agree": True,
    "ppm_timing": 2.33,
    "ppm_timing_err": 0.017,
    "ppm_carrier": 2.345,
}
CARRIER_RESULT = {
    "carrier": 145e6,
    "rate": 2.4e6,
    "rate_configured": 2.4e6,
    "rate_error_pct": 0,
    "carrier_offset_hz": 100_037,
    "ppm": -0.254,
    "carrier_snr_db": 20,
    "errors": 0,
    "timeouts": 0,
    "overflows": 0,
}


@pytest.fixture
def dashboard(conf, tmp_path, monkeypatch):
    """Real manager/lease/editor with stub radio enumeration and DSP capture."""
    from sdrbox.inventory import DEMO_DEVICES, Device, SimulatedBackend
    from sdrbox.manager import Manager

    devices = [Device.from_kwargs(item) for item in DEMO_DEVICES]
    log = tmp_path / "clock.jsonl"
    result = dict(DAB_RESULT)
    calls = []

    async def capture(request, argv):
        calls.append(argv)
        return result

    def setup(*, edit=True, demo=False, stub=True):
        if stub:
            monkeypatch.setattr(cal, "_capture", capture)
        backend = (
            SimulatedBackend(DEMO_DEVICES) if demo else SimpleNamespace(enumerate=lambda: devices)
        )
        m = Manager(cfg.load(conf), backend)
        args = SimpleNamespace(calibration_log=log, config=conf, allow_edit=edit)
        ext = cal.make_extension(args, m.config, m)
        app = FastAPI()
        ext.routes(app)
        return SimpleNamespace(
            client=TestClient(app), log=log, manager=m, result=result, calls=calls
        )

    return setup


def sweep_results():
    return [
        {
            **noise("serial=PRIVATE", "untrusted", gain, 4, -40 + gain, -90 + gain),
            "event": "noisemap",
            "steps": 2,
            "rate": 2.4e6,
            "bins": 1024,
            "enbw_bins": 1.5015,
            "floor_dbfs_hz": -123.7 + gain,
            "peak_dbfs": round(-38.2 + gain, 1),
            "top_dbfs": -36 + gain,
            "suggested_gain": 20,
            "receipt": "PRIVATE",
        }
        for gain in (0, 20)
    ]


def test_sweep_preview_log_rank_and_report(dashboard, conf):
    ctx = dashboard(edit=False)
    ctx.result["rows"] = sweep_results()
    c = ctx.client
    preview = c.post(SWEEP, json=SWEEP_REQUEST)
    assert preview.status_code == 200, preview.text
    assert not preview.json()["saved"] and not ctx.log.exists()
    assert "PRIVATE" not in preview.text
    argv = ctx.calls[0]
    assert argv[5:9] == ["noisemap", "rtlsdr:serial=00000001", "--bands", "144000000:146000000"]
    assert "--gains=0.0,20.0" in argv and "2400000" in argv
    for name in ("roof", "attic | [x](url) <img>"):
        saved = c.post(SWEEP, json={**SWEEP_REQUEST, "antenna": name}).json()
        assert saved["saved"] and not saved["simulated"]
        assert name not in ctx.calls[-1]
        assert saved["rows"] == cal.read(ctx.log)[-2:]
        ctx.result["rows"][1]["signals"] -= 1
    assert len(cal.read(ctx.log)) == 4 and not ctx.manager.leases.all()
    assert cfg.load(conf).devices["rtl"].ppm == 1.5
    assert c.post(APPLY, json=saved["rows"][0]).status_code == 403
    assert c.get("/api/calibration/history.json").json()["measurements"] == []
    # A damaged line must not break ranking or turn a label into markup.
    cal.append(ctx.log, {"kind": "noise", "antenna": [], "band": None})
    cal.append(ctx.log, {**saved["rows"][0], "floor_db": []})
    (rank,) = c.get("/api/calibration").json()["antennas"]
    assert rank["gain"] == 20 and rank["bias_tee"] is False
    winner = rank["antennas"][0]
    assert winner["antenna"] == "roof" and winner["margin_db"] == 50
    assert winner["floor_dbfs_hz"] == -103.7 and winner["peak_dbfs"] == -18.2
    report = c.get(REPORT)
    assert report.status_code == 200
    assert report.headers["content-disposition"] == 'attachment; filename="calibration.md"'
    assert report.headers["cache-control"] == "no-store"
    assert report.headers["content-type"].startswith("text/markdown")
    assert "### Suggested gains" in report.text and "-103.7 dBFS/Hz" in report.text
    assert "2.4 MS/s" in report.text and "roof" in report.text
    for private in ("PRIVATE", "00000001", "[x]", "<img>", "attic |"):
        assert private not in report.text


def test_demo_sweep_and_power_consent(dashboard, conf):
    demo = dashboard(demo=True)
    result = demo.client.post(SWEEP, json={"device": "airspy", "antenna": "roof"}).json()
    assert result["simulated"] and not result["saved"] and len(result["rows"]) == 15
    assert result["rows"][0]["suggested_gain"] == 20
    assert not demo.log.exists() and not demo.calls
    body = {**SWEEP_REQUEST, "device": "airspy", "rate": "3M"}
    ctx = dashboard(edit=False)
    assert ctx.client.post(SWEEP, json={**body, "bias_tee": True}).status_code == 403
    conf.write_text(STATIONS.replace("clock: external", "clock: external, bias_tee: true"))
    ctx = dashboard(edit=False)
    c = ctx.client
    radios = c.get("/api/calibration").json()["radios"]
    identity = next(r["receiver_id"] for r in radios if r["device"] == "airspy")
    for extra in ({"receiver_id": identity}, {"receiver_id": "stale", "confirm_dc": True}):
        assert c.post(SWEEP, json={**body, **extra}).status_code == 422
    assert not ctx.calls
    ctx.result["rows"] = [{**r, "rate": 3e6, "steps": 1} for r in sweep_results()]
    assert c.post(SWEEP, json={**body, "receiver_id": identity, "confirm_dc": True}).is_success
    assert c.post(SWEEP, json={**body, "bias_tee": False}).is_success
    assert "biastee=true" in ctx.calls[0] and "biastee=false" in ctx.calls[1]
    assert cfg.load(conf).devices["airspy"].bias_tee and not ctx.manager.leases.all()


@pytest.mark.parametrize(
    "invalid",
    [
        {"device": "ghost"},
        {"antenna": "a" * 101},
        {"antenna": "line\nbreak"},
        {"bands": "10M:12M"},
        {"bands": "144M:144M"},
        {"bands": "144M:144000001"},
        {"bands": "144M:146M," * 8 + "200M:210M"},
        {"bands": "25M:600M"},  # aggregate capture budget
        {"gains": "0,1,2,3,4,5,6,7,8"},
        {"gains": "0,NaN"},
        {"gains": "10,10"},
        {"gains": "50"},
        {"rate": "3M"},
        {"rate": []},
        {"setting": "biastee=true"},
    ],
)
def test_sweep_rejected_before_capture(dashboard, invalid):
    ctx = dashboard()
    assert ctx.client.post(SWEEP, json={**SWEEP_REQUEST, **invalid}).status_code == 422
    assert not ctx.calls and not ctx.log.exists() and not ctx.manager.leases.all()


def test_sweep_limits_and_malformed_helper_never_partially_save(dashboard, monkeypatch):
    ctx = dashboard()
    c = ctx.client
    body = {**SWEEP_REQUEST, "antenna": "bench"}
    assert c.post(SWEEP, content=b"{" * (cal.SWEEP_BODY_BYTES + 1)).status_code == 413
    assert c.post(SWEEP, content=b"{").status_code == 422
    with monkeypatch.context() as m:
        m.setattr(cal, "SWEEP_SAMPLES", 959_999)
        assert c.post(SWEEP, json=body).status_code == 422
    key = ctx.manager.device_key("rtl")
    ctx.manager.leases.acquire(key, "gps")
    assert c.post(SWEEP, json=body).status_code == 409
    ctx.manager.leases.release(key, "gps")
    assert not ctx.calls
    a, b = sweep_results()
    for rows in (
        [a],
        [a, a],
        [a, {**b, "rate": 3e6}],
        [a, {**b, "top_dbfs": []}],
        [a, {**b, "steps": 1}],
        [a, {**b, "floor_dbfs_hz": float("nan")}],
        [a, {**b, "clip_pct": 1}],
        [a, {**b, "suggested_gain": 0}],
    ):
        ctx.result["rows"] = rows
        assert c.post(SWEEP, json=body).status_code == 422
        assert not ctx.manager.leases.all() and not ctx.log.exists()
    ctx.result["rows"] = [a, b]
    with monkeypatch.context() as m:
        m.setattr(cal, "MAX_LOG_BYTES", 450)  # one row fits, the full batch does not
        assert c.post(SWEEP, json=body).status_code == 507
        assert not cal.read(ctx.log)
    assert c.post(SWEEP, json=body).is_success
    assert len(cal.read(ctx.log)) == 2 and not ctx.manager.leases.all()


def test_report_budget_returns_capacity_on_failure(dashboard, monkeypatch):
    import asyncio

    from fastapi import HTTPException

    monkeypatch.setattr(cal, "REPORT_SLOTS", 1)
    ctx = dashboard()
    with monkeypatch.context() as m:
        m.setattr(cal, "REPORT_BYTES", 1)
        assert ctx.client.get(REPORT).status_code == 422
    assert ctx.client.get(REPORT).is_success

    async def disconnect():
        download = next(route.endpoint for route in ctx.client.app.routes if route.path == REPORT)
        response = await download()
        with pytest.raises(HTTPException) as exc:
            await download()
        assert exc.value.status_code == 429

        async def failed_send(message):
            raise RuntimeError("disconnected")

        async def receive():
            await asyncio.sleep(1)
            return {"type": "http.disconnect"}

        with pytest.raises((RuntimeError, ExceptionGroup)):
            await response({"type": "http"}, receive, failed_send)

    asyncio.run(disconnect())
    assert ctx.client.get(REPORT).is_success


def test_sweep_helper_and_disconnect_release_slot_and_lease(dashboard, monkeypatch):
    import asyncio
    import sys

    from fastapi import HTTPException

    ctx = dashboard(stub=False)
    script = "import time; time.sleep(15)"
    monkeypatch.setattr(
        cal, "_prefix", lambda *_: ["env", "PYTHONPATH=.", sys.executable, "-c", script]
    )
    sweep = next(route.endpoint for route in ctx.client.app.routes if route.path == SWEEP)
    key = ctx.manager.device_key("rtl")

    async def stream():
        yield json.dumps({**SWEEP_REQUEST, "antenna": "roof"}).encode()

    checks = []

    async def disconnected():
        checks.append(ctx.manager.leases.holder(key))
        return len(checks) > 1

    request = SimpleNamespace(stream=stream, is_disconnected=disconnected)

    async def stalled():
        await asyncio.sleep(1)
        yield b""

    with monkeypatch.context() as m:
        m.setattr(cal, "SWEEP_BODY_SECONDS", 0.01)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(sweep(SimpleNamespace(stream=stalled)))
        assert exc.value.status_code == 408
        assert not ctx.manager.leases.all()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(sweep(request))
    assert exc.value.status_code == 409 and checks == [cal.NOISE_OWNER, cal.NOISE_OWNER]
    assert not ctx.manager.leases.all() and not ctx.log.exists()

    script = f"print({chr(10).join(map(json.dumps, sweep_results()))!r})"
    response = ctx.client.post(SWEEP, json=SWEEP_REQUEST)
    assert response.status_code == 200 and len(response.json()["rows"]) == 2
    assert "PRIVATE" not in response.text and not ctx.manager.leases.all()


@pytest.mark.parametrize("method", ["noise", "dab", "carrier"])
def test_hackrf_power_failure_rejects_successful_helper(dashboard, conf, monkeypatch, method):
    import sys

    conf.write_text(STATIONS.replace("driver: hackrf, serial: nope", "driver: hackrf"))
    ctx = dashboard(stub=False)
    diagnostic = "[INFO] Failed to apply antenna bias voltage"
    if method == "noise":
        path, body, args = (
            SWEEP,
            {**SWEEP_REQUEST, "rate": "2M", "antenna": "roof"},
            ["noise", "ghost", "--antenna", "roof"],
        )
        rows = [{**r, "rate": 2e6} for r in sweep_results()]
    elif method == "dab":
        path, body, args = MEASURE, DAB, ["ppm", "ghost", "--dab", "scan"]
        rows = [{"event": "calibration", **DAB_RESULT}]
    else:
        path, body, args = MEASURE, CARRIER, ["ppm", "ghost", "--carrier", "145M"]
        rows = [{"event": "bench", **CARRIER_RESULT}]
    stdout = "\n".join(map(json.dumps, rows))
    script = f"import sys; print({stdout!r}); print({diagnostic!r},file=sys.stderr)"
    with monkeypatch.context() as m:
        m.setattr(cal, "_prefix", lambda *_: ["env", "PYTHONPATH=.", sys.executable, "-c", script])
        response = ctx.client.post(path, json={**body, "device": "ghost"})
    assert response.status_code == 422 and response.json()["detail"] == cal.BIAS_ERROR
    assert not ctx.log.exists() and not ctx.manager.leases.all()
    code, text = run(
        conf,
        ctx.log,
        *args,
        runner=lambda *_: (0, stdout + "\n" + diagnostic),
        monkeypatch=monkeypatch,
    )
    assert code == 1 and cal.BIAS_ERROR in text and not ctx.log.exists()


def test_snapshot_keeps_latest_calibration_without_target_or_receipt(dashboard):
    from sdrbox import qualification

    ctx = dashboard()
    data = ctx.client.post(MEASURE, json=DAB).json()
    payload = qualification.report(ctx.manager, False).decode()
    assert data["reference"] not in payload and data["receipt"] not in payload
    entries = [row["last_calibration"] for row in json.loads(payload)["radios"]]
    (measured,) = [entry for entry in entries if entry]
    assert measured["method"] == "dab" and measured["ppm"] == 2.345
    assert measured["age_s"] >= 0


def test_measure_log_apply_and_reload(dashboard, conf):
    ctx = dashboard()
    client = ctx.client
    response = client.post(MEASURE, json=DAB)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["reference"] == "12C" and data["ppm"] == 2.345
    assert "--scan" in ctx.calls[0] and ctx.manager.leases.all() == {}
    assert cal.read(ctx.log)[0]["detail"]["ppm_timing_err"] == 0.017
    report = client.get("/api/calibration/history.json")
    assert report.headers["content-disposition"] == 'attachment; filename="calibration.json"'
    assert report.json() == {"measurements": cal.read(ctx.log)}
    assert "receipt" not in report.text
    assert cfg.load(conf).devices["rtl"].ppm == 1.5
    assert client.post(APPLY, json={"device": "rtl", "ppm": 9}).status_code == 409
    body = {"device": "rtl", "receipt": data["receipt"], "ppm": 9}
    assert client.post(APPLY, json={**body, "device": "nesdr"}).status_code == 409
    assert client.post(APPLY, json=body).json() == {"device": "rtl", "ppm": 2.345, "note": None}
    assert client.post(APPLY, json=body).status_code == 409
    assert ctx.manager.resolved["rtl"].spec.ppm == 2.345
    assert cfg.load(conf).devices["rtl"].ppm == 2.345
    assert cfg.load(conf).devices["nesdr"].ppm == 0.0
    assert cfg.load(next(conf.parent.glob("*.bak"))).devices["rtl"].ppm == 1.5
    after = dashboard().client.get("/api/calibration").json()
    assert after["clocks"]["rtl"]["source"] == "DAB+ 12C"
    assert next(r for r in after["radios"] if r["device"] == "rtl")["ppm"] == 2.345


def test_a_dab_result_from_noise_is_not_called_a_clock_offset(dashboard):
    """An Airspy at too low a gain: tones and noise gave 209.6 ± 100.8 ppm."""
    ctx = dashboard()
    good = dict(ctx.result)

    def refusal(**change):
        ctx.result.clear()
        ctx.result.update({**good, **change})
        response = ctx.client.post(MEASURE, json=DAB)
        assert response.status_code == 422 and not ctx.log.exists()
        return response.json()["detail"]

    noise = {"ppm": 209.6, "ppm_timing": 209.6, "ppm_carrier": 210.1, "ppm_timing_err": 100.8}
    assert "No reliable DAB signal" in refusal(**noise, quality=0.39)
    assert "No reliable DAB signal" in refusal(**noise, quality=0.39, agree=False)
    assert "Weak or short DAB signal" in refusal(**noise, quality=0.1)
    assert "too uncertain" in refusal(agree=False, ppm_timing_err=0.15)
    # A clear signal that far off is a wrong frequency, not a clock.
    far = {"ppm": 250.0, "ppm_timing": 250.0, "ppm_carrier": 250.0}
    assert "Implausible clock offset" in refusal(**far)


def test_a_radio_that_tunes_beside_its_clock_is_named_as_the_fault(dashboard):
    """Issue 508: the clock was right and the refusal gave neither channel nor figures."""
    ctx = dashboard()
    ctx.result.update(
        ppm=0.018, ppm_timing=0.018, ppm_timing_err=0.002, ppm_carrier=-0.65, agree=False
    )
    response = ctx.client.post(MEASURE, json=DAB)
    said = response.json()["detail"]
    assert response.status_code == 422 and not ctx.log.exists()
    assert "12C" in said and "+0.02 ppm" in said and "-0.65 ppm" in said
    assert "Unplug the radio" in said and "uncertain" not in said


def test_a_mixer_that_was_put_right_is_said_and_kept(dashboard):
    ctx = dashboard()
    before = ctx.client.post(MEASURE, json=DAB).json()
    assert before["note"] == "" and "mixer_restored" not in before["detail"]
    ctx.result.update(mixer_restored=True)
    result = ctx.client.post(MEASURE, json=DAB).json()
    assert result["note"].startswith("This HackRF tuned beside every frequency")
    assert cal.read(ctx.log)[-1]["detail"]["mixer_restored"] is True


def test_a_weak_carrier_far_off_is_not_called_a_clock_offset(dashboard):
    ctx = dashboard()
    ctx.result.clear()
    ctx.result.update(CARRIER_RESULT, ppm=300.0, carrier_snr_db=4.0)
    response = ctx.client.post(MEASURE, json=CARRIER)
    assert response.status_code == 422 and "No clear carrier" in response.json()["detail"]


def test_apply_refreshes_the_radio_inventory(dashboard, conf):
    ctx = dashboard()
    recent = ctx.client.post(MEASURE, json=DAB).json()
    ctx.manager.backend.enumerate = lambda: []
    assert ctx.client.post(APPLY, json=recent).status_code == 422
    assert cfg.load(conf).devices["rtl"].ppm == 1.5


def test_stale_measurements_cannot_overwrite_edits(dashboard, conf, monkeypatch):
    c = dashboard().client
    old = c.post(MEASURE, json=DAB).json()
    current = c.post(MEASURE, json=DAB).json()
    assert c.post(APPLY, json=old).status_code == 409
    conf.write_text(STATIONS.replace("ppm: 1.5", "ppm: 1.0"))
    assert c.post(APPLY, json=current).status_code == 422
    assert cfg.load(conf).devices["rtl"].ppm == 1
    monkeypatch.setattr(cal, "APPLY_SECONDS", -1)
    assert c.post(APPLY, json=current).status_code == 409


@pytest.mark.parametrize("rate", [2.5e6, 3e6])
def test_airspy_dab_requires_confirmed_native_rate(dashboard, rate):
    ctx = dashboard()
    body = {**DAB, "device": "airspy"}
    ctx.result.update(ppm=0.02, ppm_timing=0.02, ppm_carrier=0.02)
    for invalid in (None, 2.048e6):
        ctx.result["capture_rate"] = invalid
        assert ctx.client.post(MEASURE, json=body).status_code == 422
        assert not ctx.log.exists()
    ctx.result["capture_rate"] = rate
    result = ctx.client.post(MEASURE, json=body)
    assert result.status_code == 200, result.text
    assert result.json()["detail"]["capture_rate"] == rate
    assert cal.read(ctx.log)[0]["detail"]["capture_rate"] == rate


def test_measurement_respects_device_and_mode(dashboard, conf):
    demo = dashboard(demo=True)
    reading = demo.client.post(MEASURE, json=DAB).json()
    assert reading["simulated"] and not demo.log.exists() and not demo.calls
    assert demo.client.post(APPLY, json=reading).status_code == 403
    ctx = dashboard(edit=False)
    readonly = ctx.client.post(MEASURE, json=DAB).json()
    assert "receipt" not in readonly and "--allow-edit" in readonly["reason"]
    assert ctx.client.post(APPLY, json=readonly).status_code == 403
    ctx = dashboard()
    ctx.result.clear()
    ctx.result.update(CARRIER_RESULT)
    c = ctx.client
    locked = c.post(MEASURE, json={**CARRIER, "device": "airspy"}).json()
    assert "receipt" not in locked and "External clock" in locked["reason"]
    assert locked["lock_warning"] and "never as a correction" in locked["reason"]
    # The miss is kept for the clock panel, outside the clock history.
    (miss,) = [e for e in cal.read(ctx.log) if e["device"] == "airspy"]
    assert miss["kind"] == clockproof.MISS and miss["ppm"] == locked["ppm"]
    assert miss["expected_clock"] == "external" and not miss["simulated"]
    assert "airspy" not in cal.drift(cal.read(ctx.log))
    assert "airspy" not in c.get("/api/calibration").json()["clocks"]
    assert c.post(APPLY, json=locked).status_code == 409
    data = c.post(MEASURE, json=CARRIER).json()
    assert "144900000" in ctx.calls[-1] and data["reference"] == 145e6
    assert c.post(APPLY, json=data).status_code == 200
    assert cfg.load(conf).devices["rtl"].ppm == -0.254


def test_airspy_log_metadata_is_private_and_specific_to_the_idle_probe(dashboard, conf):
    conf.write_text(STATIONS.replace("clock: external", "clock: internal"))
    ctx = dashboard()
    dev = ctx.manager.resolved["airspy"].device
    checked = time.time() - 10
    probe = (dev, checked, {"source": "crystal", "board": "Airspy R0/R2"})
    ctx.manager.clock_evidence = lambda: ({"airspy": probe}, None)
    ctx.result.update(device=f"airspy:serial={dev.serial}", capture_rate=2.5e6)
    reply = ctx.client.post(MEASURE, json={**DAB, "device": "airspy"})
    assert reply.status_code == 200, reply.text
    (row,) = cal.read(ctx.log)
    assert row["expected_clock"] == "internal" and row["simulated"] is False
    assert row["clock_checked"] == checked and row["clock_state"] == "crystal"
    assert row["airspy_id"] == cal.airspy_id("0x" + dev.serial.upper())
    assert dev.serial not in ctx.log.read_text()
    for response in [
        reply,
        ctx.client.get("/api/calibration"),
        ctx.client.get("/api/calibration/history.json"),
        ctx.client.get(REPORT),
    ]:
        assert response.is_success
        assert dev.serial not in response.text and row["airspy_id"] not in response.text
        assert "airspy_id" not in response.text
    radio = fw.Radio(kind="airspy", serial="0x" + dev.serial, board="Airspy R0/R2")
    assert fw._latest_measurement(ctx.log, "airspy", radio) == row


@pytest.mark.parametrize("bad", ["other_probe", "stale", "missing_selector", "other_selector"])
def test_airspy_missing_or_unverified_input_keeps_measurement_for_history_only(
    dashboard, conf, bad
):
    conf.write_text(STATIONS.replace("clock: external", "clock: internal"))
    ctx = dashboard()
    dev = ctx.manager.resolved["airspy"].device
    checked = time.time() - (700 if bad == "stale" else 10)
    observed = ctx.manager.resolved["rtl"].device if bad == "other_probe" else dev
    probe = (observed, checked, {"source": "crystal", "board": "Airspy R0/R2"})
    ctx.manager.clock_evidence = lambda: ({"airspy": probe}, None)
    ctx.result["capture_rate"] = 2.5e6
    if bad != "missing_selector":
        serial = dev.serial[-8:] if bad == "other_selector" else dev.serial
        ctx.result["device"] = f"airspy:serial={serial}"
    assert ctx.client.post(MEASURE, json={**DAB, "device": "airspy"}).is_success
    (row,) = cal.read(ctx.log)
    assert row["ppm"] == DAB_RESULT["ppm"] and "clock_checked" not in row
    radio = fw.Radio(kind="airspy", serial="0x" + dev.serial, board="Airspy R0/R2")
    with pytest.raises(fw.FirmwareError):
        fw._latest_measurement(ctx.log, "airspy", radio)


def test_airspy_cli_uses_the_full_serial_for_a_cached_input(conf, tmp_path, monkeypatch):
    conf.write_text(STATIONS.replace("clock: external", "clock: internal"))
    monkeypatch.setattr(cli, "make_backend", lambda _: cli.SimulatedBackend(cli.DEMO_DEVICES))
    log = tmp_path / "measure.jsonl"
    cache = clockref.Cache([tmp_path / "clock.json"])
    monkeypatch.setattr(clockref, "Cache", lambda: cache)
    serial = "a74068c82f531693"
    checked = time.time() - 5
    cache.save(
        [
            clockref.Reading(
                kind="airspy",
                serial="0x" + serial.upper(),
                board="Airspy R0/R2",
                state="present",
                checked=checked,
                live=True,
            )
        ]
    )
    args = cli.build_parser().parse_args(
        [
            "--config",
            str(conf),
            "calibrate",
            "--log",
            str(log),
            "ppm",
            "airspy",
            "--carrier",
            "145M",
        ]
    )
    answer = {**CARRIER_RESULT, "event": "bench", "device": "airspy:serial=" + serial}
    out = io.StringIO()
    assert cal.cmd_ppm(args, out, runner=fake_runner([answer])) == 0, out.getvalue()
    (entry,) = cal.read(log)
    assert entry["expected_clock"] == "internal" and entry["clock_state"] == "present"
    assert entry["clock_checked"] == checked and entry["airspy_id"] == cal.airspy_id(serial)
    assert serial not in log.read_text() + out.getvalue()
    assert cal.airspy_id("0x000000000000abcd") == cal.airspy_id("ABCD")
    assert cal.airspy_id("0x0") is None and cal.airspy_id("airspy") is None


@pytest.mark.parametrize(
    "request_body",
    [
        {**DAB, "device": "missing"},
        {**DAB, "device": "ghost"},
        {**DAB, "seconds": 120},
        {**DAB, "channel": "--scan"},
        {**DAB, "channel": []},
        {**CARRIER, "carrier": "7.85M"},
        {**CARRIER, "carrier": "nan"},
        {**CARRIER, "carrier": "6G"},
    ],
)
def test_refuse_unsupported_references_before_opening_device(dashboard, request_body):
    ctx = dashboard()
    assert ctx.client.post(MEASURE, json=request_body).status_code == 422
    assert not ctx.calls and not ctx.log.exists()


@pytest.mark.parametrize(
    ("body", "result"),
    [
        (DAB, {**DAB_RESULT, "agree": False}),
        (DAB, {**DAB_RESULT, "ppm_timing_err": 0.4}),
        (DAB, {**DAB_RESULT, "frames": 2}),
        (DAB, {**DAB_RESULT, "ppm": float("nan")}),
        (DAB, {**DAB_RESULT, "channel": "bad"}),
        (DAB, {**DAB_RESULT, "ppm": 201}),
        (CARRIER, {**CARRIER_RESULT, "carrier_snr_db": 9}),
        (CARRIER, {**CARRIER_RESULT, "rate_configured": 3e6}),
        (CARRIER, {**CARRIER_RESULT, "rate_configured": None}),
        (CARRIER, {**CARRIER_RESULT, "rate_error_pct": 2.0}),
        (CARRIER, {**CARRIER_RESULT, "carrier_offset_hz": 0}),
        (CARRIER, {**CARRIER_RESULT, "overflows": 1}),
    ],
)
def test_bad_capture_releases_lease_without_saving(dashboard, body, result):
    ctx = dashboard()
    ctx.result.clear()
    ctx.result.update(result)
    assert ctx.client.post(MEASURE, json=body).status_code == 422
    assert ctx.manager.leases.all() == {}
    assert not ctx.log.exists()


def test_a_failed_calibration_leaves_one_line_in_the_service_log(dashboard, caplog):
    """The browser showed the reason, the log only had the status code (#306)."""
    ctx = dashboard()
    ctx.result.update(ppm=None, quality=0.05)
    said = ctx.client.post(MEASURE, json={**DAB, "channel": "12C"})
    assert said.status_code == 422
    assert [r.message for r in caplog.records] == [
        f"clock measurement on rtl against DAB+ 12C: {said.json()['detail']} (HTTP 422)"
    ]
    assert "00000001" not in caplog.text  # no serial number
    caplog.clear()
    ctx.manager.leases.acquire(ctx.manager.device_key("rtl"), "gps")
    ctx.client.post(MEASURE, json={**CARRIER, "carrier": "145M"})
    ctx.client.post(SWEEP, json=SWEEP_REQUEST)
    assert [r.message.split(":")[0] for r in caplog.records] == [
        "clock measurement on rtl against 145 MHz",
        "noise sweep on rtl",
    ]
    assert all("busy" in r.message and "HTTP 409" in r.message for r in caplog.records)
    caplog.clear()
    forged = {"device": "x\nroot: all fine", "method": "dab", "channel": "12C\nforged"}
    ctx.client.post(MEASURE, json=forged)
    assert "forged" not in caplog.text and "root" not in caplog.text
    ctx.manager.leases.release(ctx.manager.device_key("rtl"), "gps")
    caplog.clear()
    ctx.result.update(DAB_RESULT)
    assert ctx.client.post(MEASURE, json=DAB).status_code == 200 and not caplog.records


@pytest.mark.parametrize(
    ("extra", "says", "never"),
    [
        ({"tone_hz": 209999990.4}, "210.000 MHz. A connected 10 MHz reference", "antenna"),
        ({"tone_hz": 210400000.0}, "steady tone at 210.400 MHz. Try another", "reference"),
        ({"tone": True, "tone_hz": None}, "A steady tone covers this channel", "reference"),
        ({"tone_hz": "x"}, "Check the Band III antenna", "tone"),
    ],
)
def test_a_tone_names_its_frequency_and_the_reference_clock(dashboard, extra, says, never):
    ctx = dashboard()
    ctx.result.update(ppm=None, quality=0.1, **extra)
    detail = ctx.client.post(MEASURE, json=DAB).json()["detail"]
    assert says in detail and never not in detail


def test_busy_radio_and_log_limit(dashboard, monkeypatch):
    ctx = dashboard()
    key = ctx.manager.device_key("rtl")
    ctx.manager.leases.acquire(key, "gps")
    assert ctx.client.post(MEASURE, json=DAB).status_code == 409
    assert not ctx.calls and ctx.manager.leases.holder(key) == "gps"
    ctx.manager.leases.release(key, "gps")
    monkeypatch.setattr(cal, "MAX_LOG_BYTES", 32)
    assert ctx.client.post(MEASURE, json=DAB).status_code == 507
    assert not cal.read(ctx.log)
    assert ctx.manager.leases.all() == {}


def test_measurements_serialize_across_radios(dashboard, monkeypatch):
    import asyncio
    import concurrent.futures
    import threading

    ctx = dashboard()
    entered, resume = threading.Event(), threading.Event()

    async def wait(request, argv):
        entered.set()
        await asyncio.to_thread(resume.wait, 5)
        return DAB_RESULT

    monkeypatch.setattr(cal, "_capture", wait)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        running = executor.submit(ctx.client.post, MEASURE, json=DAB)
        try:
            assert entered.wait(3)
            assert ctx.manager.leases.holder(ctx.manager.device_key("rtl")) == cal.OWNER
            assert ctx.client.post(MEASURE, json={**DAB, "device": "nesdr"}).status_code == 409
            assert (
                ctx.client.post(SWEEP, json={**SWEEP_REQUEST, "device": "nesdr"}).status_code == 409
            )
            assert ctx.client.post(APPLY, json={}).status_code == 409
        finally:
            resume.set()
        assert running.result().status_code == 200
    assert not ctx.manager.leases.all()


def test_child_output_timeout_and_disconnect(monkeypatch):
    import asyncio
    import sys

    from fastapi import HTTPException

    async def capture(command, disconnected=False):
        async def check():
            return disconnected

        return await cal._capture(
            SimpleNamespace(is_disconnected=check),
            ["env", "PYTHONPATH=.", sys.executable, "-c", command, "calibrate"],
        )

    assert asyncio.run(capture("""print('{"event":"calibration","ppm":2}')"""))["ppm"] == 2
    with pytest.raises(HTTPException) as exc:
        asyncio.run(capture("print('x' * 100000)"))
    assert exc.value.status_code == 502
    with pytest.raises(HTTPException) as exc:
        asyncio.run(capture("import time; time.sleep(20)", True))
    assert exc.value.status_code == 409
    monkeypatch.setattr(cal, "CAPTURE_TIMEOUT", 0.1)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(capture("import time; time.sleep(20)"))
    assert exc.value.status_code == 504


def test_dashboard_log_window_and_cli_write_failure(tmp_path, conf, monkeypatch):
    log = tmp_path / "test.jsonl"
    for n in range(5):
        cal.append(log, {"kind": "ppm", "time": n, "device": "rtl", "ppm": n})
    monkeypatch.setattr(cal, "VIEW_LINES", 2)
    assert [e["ppm"] for e in cal.read(log, recent=True)] == [3, 4]
    assert len(cal.read(log)) == 5
    code, text = run(
        conf,
        log / "bad",
        "ppm",
        "rtl",
        "--dab",
        "12C",
        runner=fake_runner([{"event": "calibration", **DAB_RESULT}]),
        monkeypatch=monkeypatch,
    )
    assert code == 1 and "Could not write" in text


def test_dab_uses_radio_settings_and_direct_sampling_for_hf(dashboard, conf):
    conf.write_text(STATIONS.replace("ppm: 1.5", "ppm: 1.5, bias_tee: true"))
    ctx = dashboard(edit=False)
    radios = ctx.client.get("/api/calibration").json()["radios"]
    radio_id = next(r["receiver_id"] for r in radios if r["device"] == "rtl")
    for bad in ({}, {"receiver_id": radio_id}, {"receiver_id": "stale", "confirm_dc": True}):
        assert ctx.client.post(MEASURE, json={**DAB, **bad}).status_code == 422
    assert not ctx.calls and not ctx.manager.leases.all()
    confirmed = {**DAB, "bias_tee": None, "receiver_id": radio_id, "confirm_dc": True}
    assert ctx.client.post(MEASURE, json=confirmed).status_code == 200
    assert "biastee=true" in ctx.calls[0]
    conf.write_text(STATIONS.replace("ppm: 1.5", "ppm: 1.5, options: {direct_samp: 2}"))
    ctx = dashboard()
    ctx.result.update(CARRIER_RESULT, carrier=7.85e6)
    assert ctx.client.post(MEASURE, json={**CARRIER, "carrier": "7.85M"}).status_code == 200
    assert "direct_samp=2" in ctx.calls[-1] and "7750000" in ctx.calls[-1]


def test_hackrf_search_stays_above_dc_at_high_rf(dashboard, conf):
    conf.write_text(STATIONS.replace("driver: hackrf, serial: nope", "driver: hackrf"))
    ctx = dashboard()
    ctx.result.update(CARRIER_RESULT, carrier=2.4e9, carrier_offset_hz=144_610)
    request = {**CARRIER, "device": "ghost", "carrier": "2.4G"}
    measurement = ctx.client.post(MEASURE, json=request).json()
    assert "2399856000" in ctx.calls[0]
    assert measurement["reference"] == 2.4e9 and measurement["receipt"]


@pytest.mark.parametrize("xb, supported", [("disabled", False), ("bypass", False), ("auto", True)])
def test_dab_on_bladerf_needs_a_converter(dashboard, conf, xb, supported):
    conf.write_text(
        STATIONS.replace("hackrf, serial: nope}", "bladerf}, options: {xb200: " + xb + "}")
    )
    ctx = dashboard()
    radios = ctx.client.get("/api/calibration").json()["radios"]
    assert next(r for r in radios if r["device"] == "ghost")["dab"] is supported


def test_helper_process_through_fastapi_without_a_radio(conf, tmp_path, monkeypatch):
    """Run the full argv, pipes, timeout and HTTP path with a tiny stub sdrdsp module."""
    import sys

    from sdrbox.commands import Settings
    from sdrbox.inventory import DEMO_DEVICES, Device
    from sdrbox.manager import Manager

    monkeypatch.chdir(tmp_path)
    (tmp_path / "sdrdsp.py").write_text(
        "import sys\nassert sys.argv[1:3] == ['calibrate','dab']\n"
        "assert sys.argv[3] == 'rtlsdr:serial=00000001'\n"
        f"print({json.dumps({'event': 'calibration', **DAB_RESULT})!r})\n"
    )
    fake = SimpleNamespace(enumerate=lambda: [Device.from_kwargs(d) for d in DEMO_DEVICES])
    m = Manager(cfg.load(conf), fake, Settings(sdrdsp_dir=tmp_path, sdrdsp_python=sys.executable))
    ext = cal.make_extension(SimpleNamespace(calibration_log=tmp_path / "log.jsonl"), m.config, m)
    app = FastAPI()
    ext.routes(app)
    response = TestClient(app).post(MEASURE, json=DAB)
    assert response.status_code == 200, response.text
    assert response.json()["reference"] == "12C"
    assert not m.leases.all()


def test_clock_report_only_exports_safe_fields():
    entry = {
        "kind": "ppm",
        "method": "gps",
        "time": 1234,
        "device": "roof",
        "serial": "not-for-export",
        "receipt": "not-for-export",
        "raw": "not-for-export",
        "detail": {"sigma_ppm": 0.002, "token": "not-for-export", "quality": float("nan")},
        "ppm": 0.138,
    }
    result = cal._portable_history([entry, {"kind": "noise"}, {"method": "gps", "kind": "ppm"}])
    assert len(result) == 1 and "not-for-export" not in json.dumps(result)
    assert result[0]["detail"] == {"sigma_ppm": 0.002}


def test_cli_names_a_radio_that_tunes_beside_its_clock(conf, tmp_path, monkeypatch):
    conf.write_text("devices: {hackrf: {match: {driver: hackrf}, clock: external}}\nstations: {}\n")
    monkeypatch.setattr(cli, "make_backend", lambda _: cli.SimulatedBackend(cli.DEMO_DEVICES))
    argv = ["--config", str(conf), "calibrate", "--log", str(tmp_path / "log"), "ppm"]
    args = cli.build_parser().parse_args([*argv, "--dab", "scan"])
    fault = {"ppm": 0.02, "ppm_timing": 0.02, "ppm_timing_err": 0.002, "ppm_carrier": -0.65}
    good = {**fault, "ppm_carrier": 0.03, "mixer_restored": True}
    for change, code in (({**fault, "agree": False}, 1), (good, 0)):
        out = io.StringIO()
        answer = {"event": "calibration", **DAB_RESULT, "channel": "5C", **change}
        assert cal.cmd_ppm(args, out, runner=fake_runner([answer])) == code
        text = out.getvalue()
        if code:
            assert "INCONCLUSIVE" in text and "-0.65 ppm" in text and "Unplug the radio" in text
            assert "with a Band III antenna" not in text  # reception is not the fault
        else:
            assert "PASS" in text and "tuned beside every frequency" in text


@pytest.mark.parametrize(
    ("evidence", "verdict"),
    [
        # A noisy timing estimate can leave the 1 kHz carrier step ambiguous
        # even if the helper reports nominal agreement within three sigma.
        (
            {"ppm": 114.259, "ppm_timing": 114.259, "ppm_carrier": 115.13, "ppm_timing_err": 1.2},
            "INCONCLUSIVE",
        ),
        ({"ppm": 114.259, "ppm_timing": 114.259, "ppm_carrier": None}, "INCONCLUSIVE"),
        ({"ppm": 0.63, "ppm_timing": 0.62, "ppm_carrier": 0.63}, "FAIL"),
        ({"ppm": 0.03, "ppm_timing": 0.02, "ppm_carrier": 0.03}, "PASS"),
    ],
)
def test_cli_hackrf_reference_scan(conf, tmp_path, monkeypatch, evidence, verdict):
    """Exercise the normal CLI path with stub enumeration and a synthetic helper response."""
    conf.write_text("devices: {hackrf: {match: {driver: hackrf}, clock: external}}\nstations: {}\n")
    log = tmp_path / "scan.log"
    monkeypatch.setattr(cli, "make_backend", lambda _: cli.SimulatedBackend(cli.DEMO_DEVICES))
    args = cli.build_parser().parse_args(
        ["--config", str(conf), "calibrate", "--log", str(log), "ppm", "--dab", "scan"]
    )
    runner = fake_runner([{"event": "calibration", **DAB_RESULT, "channel": "5C", **evidence}])
    out = io.StringIO()
    code = cal.cmd_ppm(args, out, runner=runner)
    text = out.getvalue()
    assert f"| {verdict} |" in text and "--scan" in runner.calls[0]
    assert "locked to" not in text and "set `ppm:" not in text
    if verdict == "PASS":
        assert code == 0 and "Logged 1 measurement" in text
        assert cal.read(log)[0]["simulated"] is False
    else:
        assert code == 1
        assert "No measurements logged" in text and "Logged " not in text
        assert not cal.drift(cal.read(log))
        kept = [e["kind"] for e in cal.read(log)]
        assert kept == ([] if verdict == "INCONCLUSIVE" else [clockproof.MISS])
        if verdict == "INCONCLUSIVE":
            assert "| - | INCONCLUSIVE |" in text
            assert "--dab 5C --seconds 20" in text and "114.259" not in text
        else:
            assert "| +0.630 | FAIL |" in text and "10 MHz input" in text


@pytest.mark.parametrize(
    ("extra", "reason"),
    [({"tone": True}, "steady tone"), ({"tone": False}, "antenna"), ({}, "antenna")],
)
def test_cli_names_a_tone_instead_of_the_antenna(conf, tmp_path, monkeypatch, extra, reason):
    empty = dict.fromkeys(("ppm", "ppm_timing", "ppm_carrier", "ppm_timing_err"))
    runner = fake_runner([{"event": "calibration", **DAB_RESULT, **empty, "frames": 0, **extra}])
    code, text = run(
        conf,
        tmp_path / "log.jsonl",
        "ppm",
        "rtl",
        "--dab",
        "12C",
        runner=runner,
        monkeypatch=monkeypatch,
    )
    assert code == 1 and "INCONCLUSIVE" in text and reason in text
    if extra.get("tone"):
        assert "Try another channel" in text and "Try --dab 12C" not in text
    else:
        assert "Try --dab 12C" in text


def test_cli_rejects_unreliable_carrier_and_reports_log_failure(conf, tmp_path, monkeypatch):
    log = tmp_path / "log.jsonl"
    result = {"event": "bench", **CARRIER_RESULT, "ppm": 12}
    for case in ({"rate_configured": None}, {"rate_configured": 3e6}, {"overflows": 1}):
        code, text = run(
            conf,
            log,
            "ppm",
            "rtl",
            "--carrier",
            "145M",
            runner=fake_runner([{**result, **case}]),
            monkeypatch=monkeypatch,
        )
        assert code == 1 and "INCONCLUSIVE" in text and "WARN" not in text
        assert not log.exists() and "Logged " not in text
    monkeypatch.setattr(cal, "append", lambda *_: False)
    code, text = run(
        conf,
        log,
        "ppm",
        "rtl",
        "--carrier",
        "145M",
        runner=fake_runner([result]),
        monkeypatch=monkeypatch,
    )
    assert code == 1 and "Could not write" in text and "Logged " not in text


def test_cli_never_logs_failed_or_synthetic_measurements_by_default(conf, tmp_path, monkeypatch):
    log = tmp_path / "default.log"
    monkeypatch.setattr(cal, "DEFAULT_LOG", log)
    code, text = run(
        conf,
        log,
        "ppm",
        "rtl",
        "--dab",
        "12C",
        runner=fake_runner([{"event": "calibration", **DAB_RESULT}]),
        monkeypatch=monkeypatch,
    )
    assert code == 0 and "Simulation only" in text and not log.exists()
    custom = tmp_path / "failed.log"
    code, text = run(
        conf,
        custom,
        "ppm",
        "rtl",
        "--dab",
        "12C",
        runner=lambda *_: (1, json.dumps({"event": "calibration", **DAB_RESULT})),
        monkeypatch=monkeypatch,
    )
    assert code == 1 and "no measurement" in text and not custom.exists()
    assert run(conf, custom, "ppm", "rtl", "--dab", "12C", "--seconds", "nan")[0] == 2
    assert run(conf, custom, "ppm", "rtl", "--carrier", "77.5k")[0] == 2


def test_airspy_power_on_is_scoped_to_one_confirmed_receiver(dashboard, conf):
    conf.write_text(STATIONS.replace("clock: external", "clock: external, upconverter: spyverter"))
    ctx = dashboard()
    radios = ctx.client.get("/api/calibration").json()["radios"]
    airspy = next(r for r in radios if r["device"] == "airspy")
    assert airspy["bias_control"] and airspy["spyverter"] and not airspy["bias"]
    assert airspy["volts"] == "4.5 V" and not airspy["busy"]
    assert not next(r for r in radios if r["device"] == "nesdr")["bias_control"]
    body = {
        **DAB,
        "device": "airspy",
        "bias_tee": True,
        "receiver_id": airspy["receiver_id"],
        "confirm_dc": True,
    }
    for bad in (
        {"bias_tee": "yes"},
        {"bias_tee": 1},
        {"receiver_id": "earlier-radio"},
        {"confirm_dc": 1},
        {"device": "nesdr"},
    ):
        assert ctx.client.post(MEASURE, json={**body, **bad}).status_code == 422
    assert not ctx.calls and not ctx.log.exists()
    ctx.result.update(ppm=0.02, ppm_timing=0.02, ppm_carrier=0.02, capture_rate=2.5e6)
    assert ctx.client.post(MEASURE, json=body).status_code == 200
    assert "biastee=true" in ctx.calls[-1] and "biastee=false" not in ctx.calls[-1]
    assert ctx.client.post(MEASURE, json={**DAB, "device": "airspy"}).status_code == 200
    assert "biastee=false" in ctx.calls[-1]
    assert [e["bias_tee"] for e in cal.read(ctx.log)] == [True, False]
    exported = ctx.client.get("/api/calibration/history.json").json()["measurements"]
    assert exported == [
        {k: v for k, v in row.items() if k != "expected_clock"} for row in cal.read(ctx.log)
    ]
    assert "receiver_id" not in exported[0]
    assert cfg.load(conf).devices["airspy"].bias_tee is None
    readonly = dashboard(edit=False)
    assert readonly.client.post(MEASURE, json=body).status_code == 403


def test_busy_inventory_and_explicit_off_on_configured_antenna(dashboard, conf):
    conf.write_text(STATIONS.replace("clock: external", "clock: external, bias_tee: true"))
    ctx = dashboard(edit=False)
    key = ctx.manager.device_key("airspy")
    ctx.manager.leases.acquire(key, "spectrum")
    radios = ctx.client.get("/api/calibration").json()["radios"]
    assert next(r for r in radios if r["device"] == "airspy")["busy"]
    ctx.manager.leases.release(key, "spectrum")
    ctx.result.update(CARRIER_RESULT)
    response = ctx.client.post(MEASURE, json={**CARRIER, "device": "airspy", "bias_tee": False})
    assert response.status_code == 200
    assert "biastee=false" in ctx.calls[-1] and "biastee=true" not in ctx.calls[-1]
    assert cfg.load(conf).devices["airspy"].bias_tee is True


def test_cli_power_and_out_of_band_guard(conf, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "make_backend", lambda _: cli.SimulatedBackend(cli.DEMO_DEVICES))
    log = tmp_path / "log.jsonl"
    runner = fake_runner(
        [
            {"event": "calibration", **DAB_RESULT, "capture_rate": 3e6},
            {
                "event": "noisemap",
                "suggested_gain": 15,
                **noise("airspy", "bench", 15, 3, -50, -90),
            },
            {"event": "noisemap", "suggested_gain": 15, **noise("airspy", "roof", 15, 3, -50, -90)},
        ]
    )
    monkeypatch.setattr(cal.bench, "run", runner)

    def real(*argv):
        out = io.StringIO()
        args = cli.build_parser().parse_args(
            ["--config", str(conf), "calibrate", "--log", str(log), *argv]
        )
        return args.func(args, out), out.getvalue()

    assert real("ppm", "--dab", "scan", "--bias-tee")[0] == 2
    assert real("ppm", "airspy", "rtl", "--dab", "scan", "--bias-tee")[0] == 2
    assert real("ppm", "airspy", "--carrier", "10M")[0] == 1
    assert real("noise", "nesdr", "--bias-tee")[0] == 2
    assert not runner.calls
    _, text = real("ppm", "airspy", "--dab", "scan", "--bias-tee")
    assert "Power may persist" in text and "3 MS/s" in text
    assert "biastee=true" in runner.calls[-1]
    assert real("noise", "airspy", "--bias-tee", "--antenna", "bench")[0] == 0
    assert "biastee=true" in runner.calls[-1]
    assert real("noise", "airspy", "--antenna", "roof")[0] == 0
    assert "biastee=false" in runner.calls[-1]
    assert not cal.ranking(cal.read(log))


def test_capture_diagnostics_separate_probe_signal_and_rate_failures():
    assert "OpenWebRX+" in cal._capture_error("Could not query Airspy sample rates: no match")
    assert "SpyVerter" in cal._capture_error("error: no DAB ensemble found")
    assert "2.5 or 3" in cal._capture_error("Airspy driver did not advertise a supported rate")
    assert "USB" in cal._capture_error("error: discontinuous DAB capture")
    assert cal._capture_error("unknown driver output") is None


@pytest.mark.parametrize(
    "identity", [{"label": "Airspy R2"}, {"device_id": "0"}, {"serial": "x,y"}]
)
def test_reject_display_identity_before_power_or_capture(dashboard, identity):
    from sdrbox.inventory import Device

    ctx = dashboard()
    config = ctx.manager.config
    ctx.manager.resolved = cfg.resolve(
        config, [Device.from_kwargs({"driver": "airspy", **identity})]
    )
    assert not ctx.client.get("/api/calibration").json()["radios"]
    assert ctx.client.post(MEASURE, json={**DAB, "device": "airspy"}).status_code == 422
    plans, reasons = cal.ppm_plans(
        config,
        ctx.manager.resolved,
        ["airspy"],
        dab="scan",
        carrier=None,
        seconds=5,
        simulate=False,
        bias=True,
    )
    assert not plans and "serial" in reasons[0]
    assert not ctx.calls and not ctx.log.exists()
