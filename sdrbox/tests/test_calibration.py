import io
import json
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import calibration as cal
from sdrbox import cli
from sdrbox import config as cfg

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
    assert [p.device for p in plans] == ["rtl", "nesdr"]
    argv = plans[0].argv
    assert argv[argv.index("-m") + 1 :] == [
        "sdrdsp",
        "calibrate",
        "dab",
        "rtlsdr:serial=00000001",
        "--seconds",
        "5",
        "12C",
    ]
    assert any("airspy: cannot record at 2.048 MS/s" in s for s in skipped)
    assert any(s.startswith("ghost:") for s in skipped)
    plans, _ = cal.ppm_plans(c, r, ["airspy"], dab=None, carrier=145e6, seconds=5, simulate=False)
    assert plans[0].argv[-2:] == ["--carrier", "145000000"] and "144900000" in plans[0].argv
    plans, _ = cal.ppm_plans(c, r, ["rtl"], dab="scan", carrier=None, seconds=5, simulate=True)
    assert "--scan" in plans[0].argv and "simulate" in plans[0].argv
    assert "--simulate-ppm" in plans[0].argv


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
                "event": "calibration",
                "ppm": 1.62,
                "channel": "12C",
                "ppm_timing": 1.6,
                "agree": True,
            },
            {
                "event": "calibration",
                "ppm": -0.4,
                "channel": "12C",
                "ppm_timing": 0.9,
                "agree": False,
            },
            {
                "event": "calibration",
                "ppm": 0.6,
                "channel": "12C",
                "ppm_timing": 0.6,
                "agree": True,
            },
        ]
    )
    code, text = run(
        conf, log, "ppm", "--dab", "12C", "--seconds", "2", runner=runner, monkeypatch=monkeypatch
    )
    assert code == 1, text  # the airspy on the reference reads 0.6 ppm: not locked
    assert "| rtl (rtlsdr) | DAB+ 12C | +1.620 | PASS | stations file has 1.5" in text
    assert "| nesdr (rtlsdr) | DAB+ 12C | -0.400 | WARN |" in text and "disagree" in text
    assert "| airspy (airspy) | DAB+ 12C | +0.600 | FAIL |" in text
    assert "| ghost | DAB+ 12C | - | SKIP |" in text
    entries = cal.read(log)
    assert [e["device"] for e in entries] == ["rtl", "nesdr", "airspy"]
    assert entries[0]["method"] == "dab" and entries[0]["detail"]["ppm_timing"] == 1.6
    runner = fake_runner([{"event": "calibration", "ppm": 1.7, "channel": "12C"}])
    code, text = run(
        conf, log, "ppm", "rtl", "--dab", "scan", runner=runner, monkeypatch=monkeypatch
    )
    assert code == 0 and "last +1.62" in text and "--scan" in runner.calls[-1]


def test_ppm_with_carrier(conf, tmp_path, monkeypatch):
    log = tmp_path / "log.jsonl"
    runner = fake_runner([{"event": "bench", "ppm": 0.05, "carrier_snr_db": 30}])
    code, text = run(
        conf, log, "ppm", "airspy", "--carrier", "145M", runner=runner, monkeypatch=monkeypatch
    )
    assert code == 0 and "locked to the reference" in text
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
