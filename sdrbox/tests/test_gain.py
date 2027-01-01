"""Gain stages, the per-radio/per-band store, the pre-launch tuner and
learning from decoded traffic (sdrbox/gain*.py, docs/gain.md)."""

import io
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.commands import Settings, build
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import gain, gainmodel, gainstore, rxamp

ROOT = Path(__file__).resolve().parents[2]


# -- the radios' stages -------------------------------------------------------------


def test_airspy_presets_match_libairspy():
    # libairspy: step 21 = index 0 (most gain), step 0 = index 21
    assert gainmodel.airspy_stages("linearity", 21) == {"LNA": 14, "MIX": 12, "VGA": 13}
    assert gainmodel.airspy_stages("linearity", 0) == {"LNA": 0, "MIX": 0, "VGA": 4}
    assert gainmodel.airspy_stages("sensitivity", 10) == {"LNA": 12, "MIX": 4, "VGA": 5}
    assert gainmodel.nearest_linearity(gainmodel.airspy_stages("linearity", 14)) == 14


def test_stages_snap_to_the_radio_steps():
    assert gainmodel.normalize("hackrf", {"LNA": 30, "VGA": 23}) == {
        "stages": {"AMP": 0, "LNA": 32, "VGA": 24}
    }
    assert gainmodel.normalize("rtlsdr", 33) == {"stages": {"TUNER": 32.8}}
    assert gainmodel.normalize("airspy", 14) == {"preset": "linearity", "step": 14}
    assert gainmodel.normalize("bladerf", {"stages": {"lna": 4, "rxvga2": 10}})["stages"] == {
        "lna": 3,
        "rxvga1": 10,
        "rxvga2": 9,
    }


@pytest.mark.parametrize(
    "driver, setting, why",
    [
        ("hackrf", {"LNA": 48}, "0 to 40"),
        ("hackrf", {"IF": 8}, "no gain stage"),
        ("airspy", {"preset": "loud", "step": 3}, "linearity or sensitivity"),
        ("airspy", {"preset": "linearity", "step": 22}, "0-21"),
        ("rtlsdr", "loud", "number or a mapping"),
        ("rtlsdr", {}, "at least one stage"),
        ("sdrplay", 10, "no gain stages"),
    ],
)
def test_bad_settings_say_why(driver, setting, why):
    with pytest.raises(gainmodel.GainError, match=why):
        gainmodel.normalize(driver, setting)


def test_knobs_for_programs_that_open_the_radio_themselves():
    assert gainmodel.station_knobs("rtlsdr", {"stages": {"TUNER": 40.2}}) == (40.2, {})
    assert gainmodel.station_knobs("airspy", {"preset": "sensitivity", "step": 9}) == (
        9.0,
        {"airspy_preset": "sensitivity"},
    )
    assert gainmodel.station_knobs("hackrf", {"stages": {"AMP": 14, "LNA": 24, "VGA": 30}}) == (
        24,
        {"vga_gain": 30, "amp": True},
    )
    assert gainmodel.station_knobs(
        "bladerf", {"stages": {"lna": 3, "rxvga1": 20, "rxvga2": 6}}
    ) == (
        None,
        {"lna": "mid", "vga1": 20, "vga2": 6},
    )
    env = gainmodel.elements_env(gainmodel.soapy_elements("hackrf", {"stages": {"LNA": 8}}))
    assert env == "AMP=0,LNA=8,VGA=40"


@pytest.mark.parametrize("driver", ["rtlsdr", "hackrf", "bladerf"])
def test_ladders_rise_and_put_the_front_end_first(driver):
    rungs = gainmodel.ladder(driver)
    totals = [gainmodel.total_db(driver, r) for r in rungs]
    assert totals == sorted(totals) and len(set(totals)) == len(totals)
    if driver == "hackrf":
        # LNA climbs to the top before the VGA moves; the RF amp only when allowed
        first_vga_move = next(i for i, r in enumerate(rungs) if r["stages"]["VGA"] != 16)
        assert rungs[first_vga_move - 1]["stages"]["LNA"] == 40
        assert not any(r["stages"]["AMP"] for r in rungs)
        assert any(r["stages"]["AMP"] for r in gainmodel.ladder("hackrf", rx_amp=True))


def test_hackrf_amplifier_estimate_is_distinct_from_its_switch_setting():
    off, on = gain.candidates(
        "hackrf", [{"stages": {"AMP": value, "LNA": 32, "VGA": 20}} for value in (0, 14)]
    )
    assert on["total"] - off["total"] == 11
    assert off["elements"]["AMP"] == 0 and on["elements"]["AMP"] == 14
    out = io.StringIO()
    assert gain.cmd_gain(SimpleNamespace(gain_cmd="stages", driver="hackrf"), out) == 0
    assert out.getvalue().count("about 11 dB") == 2
    assert "0..14 step 14 dB" not in out.getvalue()


def test_bands_and_paths():
    assert gainmodel.band_of(144.8e6) == "2m"
    assert gainmodel.band_of(433.92e6) == "ism433"  # inside 70 cm, but its own band
    assert gainmodel.band_of(1090e6) == "adsb"
    assert gainmodel.band_of(300e6) == "~300M"
    assert gainmodel.band_of(2.95e9) == "~2950M"
    # Persisted pins on unnamed frequencies apply only to the original
    # nearest-MHz bucket, with half-MHz ties rounded to the even key.
    assert gainmodel.band_of(37.5e6) == "~38M"
    assert gainmodel.band_of(300.5e6) == "~300M"
    assert gainmodel.band_of(300.51e6) == "~301M"
    assert gainmodel.band_of(2.951e9) == "~2951M"
    assert gainmodel.path_tag(120_000_000, {"biastee": "true"}) == "up120M+biastee"
    assert gainmodel.path_tag(0, {"direct_samp": "2"}) == "direct"


def test_an_experiment_has_the_band_of_the_country():
    raw = {
        "devices": {"d": {"match": {"driver": "rtlsdr"}}},
        "stations": {"x": {"device": "d", "run": "sdrdsp", "command": "invent", "name": "sid"}},
    }
    for lic, hz in (({}, 23.4e3), ({"licence": {"country": "US"}}, 24e3)):
        conf = cfg.parse({**raw, **lic})
        assert gain.where(conf.stations["x"], conf.devices["d"], conf)[2] == hz


# -- stations file ----------------------------------------------------------------------


def _conf(stations: dict, extra: dict | None = None):
    return cfg.parse(
        {
            "devices": {
                "rtl": {"match": {"driver": "rtlsdr", "serial": "00000001"}},
                "hackrf": {"match": {"driver": "hackrf"}},
                "airspy": {"match": {"driver": "airspy"}},
            },
            "stations": stations,
            **(extra or {}),
        }
    )


def test_gain_words_and_stages_in_the_stations_file():
    conf = _conf(
        {
            "a": {"device": "rtl", "run": "decoder", "decoder": "rtl_433", "freq": "433.92M",
                  "gain": "tune", "autostart": False},
            "b": {"device": "rtl", "run": "decoder", "decoder": "rtl_433", "freq": "433.92M",
                  "gain": "agc", "autostart": False},
            "c": {"device": "hackrf", "run": "sdrdsp", "command": "rx", "freq": "145.5M",
                  "mode": "nbfm", "gain_stages": {"LNA": 24, "VGA": 30}},
        }
    )  # fmt: skip
    assert conf.stations["a"].gain is None and conf.stations["a"].extra["gain_mode"] == "tune"
    assert conf.stations["b"].extra["gain_mode"] == "agc"
    assert conf.stations["c"].extra["gain_stages"] == {"LNA": 24, "VGA": 30}
    with pytest.raises(cfg.ConfigError, match="not both"):
        _conf({"x": {"device": "rtl", "run": "recorder", "freq": "1M", "gain": 3,
                     "gain_stages": {"TUNER": 3}}})  # fmt: skip


def test_policy_section_is_checked():
    assert gainstore.parse_policy({"refine": "explore"})["refine"] == "explore"
    for bad, why in (
        ({"prelaunch": "always"}, "prelaunch"),
        ({"knee_db": "x"}, "number"),
        ({"hackrf_rx_amp": "yes"}, "true or false"),
        ({"warp": 9}, "unknown keys"),
    ):
        with pytest.raises(cfg.ConfigError, match=why):
            gainstore.parse_policy(bad)


# -- the store and the decision -------------------------------------------------------------


RESULT = {
    "event": "autotune",
    "best": {"setting": {"stages": {"TUNER": 33.8}}, "label": "33.8 dB"},
    "reason": "the floor rose 4.4 dB: past the knee",
    "warnings": [],
    "floor_db": -100.1,
    "floor_ref_db": -104.5,
    "rise_db": 4.4,
    "snr_db": 31.0,
    "headroom_db": 22.0,
    "steps": [
        {"label": "0 dB", "floor_db": -104.5, "top_dbfs": -60, "snr_db": None, "usable": True},
        {"label": "33.8 dB", "floor_db": -100.1, "top_dbfs": -22, "snr_db": 31, "usable": True},
        {"label": "49.6 dB", "floor_db": -90, "top_dbfs": 0, "snr_db": 30, "usable": False,
         "why": "clips"},
    ],
    "seconds": 2.1,
}  # fmt: skip


def _decide(store, policy=None, **kw):
    args = {
        "station_gain": None,
        "gain_mode": None,
        "stages": None,
        "ladder": gainmodel.ladder("rtlsdr"),
    }
    args.update(kw)
    return gainstore.decide(
        store, policy or gainstore.parse_policy(None), "rtlsdr:1", "rtlsdr", "2m", **args
    )


def test_decision_order(tmp_path):
    store = gainstore.Store(tmp_path / "g.json")
    d = _decide(store)
    assert d.needs_tune and d.setting is None and d.source == "none"
    assert _decide(store, gain_mode="agc").source == "agc"
    assert _decide(store, station_gain=20.7).source == "station"
    assert _decide(store, stages={"TUNER": 20.5}).setting == {"stages": {"TUNER": 20.7}}
    off = gainstore.parse_policy({"prelaunch": "off"})
    assert _decide(store, off).source == "default"
    assert _decide(store, off, gain_mode="tune").needs_tune  # gain: tune wins over the policy

    gainstore.save_tune(store, "rtlsdr:1", "rtlsdr", "2m", RESULT, "quick", now=1000.0)
    d = _decide(store, now=2000.0)
    assert (d.source, d.setting, d.needs_tune) == ("tuned", {"stages": {"TUNER": 33.8}}, False)
    stale = _decide(store, now=1000.0 + 15 * 86400)
    assert stale.needs_tune and stale.source == "stale"
    assert stale.around == gainmodel.RTL_GAINS.index(33.8)  # quick tune starts near the old best
    stored_only = gainstore.parse_policy({"prelaunch": "stored"})
    assert _decide(store, stored_only, now=1000.0 + 15 * 86400).source == "stale"

    gainstore.set_pin(store, "rtlsdr:1", "rtlsdr", "2m", {"stages": {"TUNER": 12}})
    assert _decide(store).source == "pinned" and _decide(store).setting["stages"]["TUNER"] == 12.5
    gainstore.set_pin(store, "rtlsdr:1", "rtlsdr", "2m", None)
    assert _decide(store, now=2000.0).source == "tuned"


def test_a_failed_tune_is_not_retried_at_every_start(tmp_path):
    store = gainstore.Store(tmp_path / "g.json")
    gainstore.save_failure(store, "rtlsdr:1", "rtlsdr", "2m", "cannot open the radio", now=1000.0)
    d = _decide(store, now=1500.0)
    assert not d.needs_tune and d.source == "default" and "failed" in d.note
    assert _decide(store, now=1000.0 + 4000).needs_tune


def test_store_keeps_history_and_merges_traffic(tmp_path):
    store = gainstore.Store(tmp_path / "g.json")
    for i in range(12):
        gainstore.save_tune(store, "rtlsdr:1", "rtlsdr", "2m", RESULT, "quick", now=float(i))
    rec = store.record("rtlsdr:1", "2m")
    assert len(rec["history"]) == gainstore.HISTORY
    assert rec["ladder_bad"] == ["49.6 dB"]
    c = {"msgs": 10, "seconds": 600.0, "snr_sum": 50.0, "snr_n": 5}
    gainstore.add_traffic(store, "rtlsdr:1", "rtlsdr", "2m", {"33.8 dB": c})
    gainstore.add_traffic(store, "rtlsdr:1", "rtlsdr", "2m", {"33.8 dB": c})
    t = store.record("rtlsdr:1", "2m")["traffic"]["33.8 dB"]
    assert (t["msgs"], t["seconds"], t["snr_n"]) == (20, 1200.0, 10)
    assert gainstore.forget(store, "rtlsdr:1", "2m") and not store.record("rtlsdr:1", "2m")


def test_better_needs_enough_data_and_a_real_difference():
    a = {"msgs": 100, "seconds": 3600 * 6, "snr_sum": 0, "snr_n": 0}
    b = {"msgs": 160, "seconds": 3600 * 6, "snr_sum": 0, "snr_n": 0}
    assert "messages/h" in gainstore.better(a, b, 30, 3600)
    assert gainstore.better(a, {**b, "msgs": 108}, 30, 3600) is None  # noise, not a gain change
    assert gainstore.better(a, {**b, "seconds": 600}, 30, 3600) is None  # too short
    s1 = {"msgs": 100, "seconds": 36000, "snr_sum": 100 * 10, "snr_n": 100}
    s2 = {"msgs": 102, "seconds": 36000, "snr_sum": 100 * 12, "snr_n": 100}
    assert "SNR" in gainstore.better(s1, s2, 30, 3600)


# -- the launcher ------------------------------------------------------------------------------


@pytest.fixture
def box(tmp_path):
    conf = _conf(
        {
            "ism": {"device": "rtl", "run": "decoder", "decoder": "rtl_433", "freq": "433.92M"},
            "aprs": {"device": "hackrf", "run": "decoder", "decoder": "direwolf", "freq": "144.8M"},
            "fixed": {"device": "airspy", "run": "decoder", "decoder": "ais-catcher",
                      "freq": "162M", "gain": 12},
        }
    )  # fmt: skip
    devices = [
        {"driver": "rtlsdr", "serial": "00000001", "label": "RTL"},
        {"driver": "hackrf", "serial": "0000457863c82f3a2b4f", "label": "HackRF"},
        {"driver": "airspy", "serial": "a74068c82f531693", "label": "Airspy"},
    ]
    m = Manager(
        conf,
        SimulatedBackend(devices),
        Settings(demo=False, data_dir=tmp_path / "data", sdrdsp_python=sys.executable),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    ext = gain.Gain(
        m, gainstore.Store(tmp_path / "gain" / "tuning.json"), None, tmp_path / "launch"
    )
    ext.attach(m)
    yield m, ext
    m.shutdown()


def _hook(m, ext, name):
    st = m.config.stations[name]
    r = m.resolved[st.device]
    return ext.hook(st, r, build(st, r.device, r.spec, m.settings))


def _runner(result):
    def run(argv, **kw):
        assert argv[1:4] == ["-m", "sdrdsp", "autotune"]
        assert kw["cwd"] == "/" or Path(kw["cwd"]).anchor == kw["cwd"]
        assert "SDRDSP_GAIN_ELEMENTS" not in kw["env"]
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({"x": 1}) + "\n" + json.dumps(result), ""
        )

    return run


def test_station_without_gain_is_tuned_before_it_starts(box):
    m, ext = box
    argv = _hook(m, ext, "ism")
    assert argv[1:5] == ["-m", "sdrbox", "gain", "launch"]
    plan = json.loads(Path(argv[5]).read_text())
    assert plan["needs_tune"] and plan["band"] == "ism433" and plan["radio"] == "rtlsdr:00000001"
    assert len(plan["candidates"]) == len(gainmodel.RTL_GAINS)
    ran = {}

    def execute(cmd, env):
        ran.update(cmd=cmd, env=env)
        return 0

    out = __import__("io").StringIO()
    assert gain.launch(Path(argv[5]), out, execute=execute, runner=_runner(RESULT)) == 0
    assert ran["cmd"][0] == "rtl_433" and ran["cmd"][ran["cmd"].index("-g") + 1] == "33.8"
    assert ran["env"]["SDRDSP_GAIN_ELEMENTS"] == "TUNER=33.8"
    assert "33.8 dB (tuned now)" in out.getvalue()
    rec = ext.store.record("rtlsdr:00000001", "ism433")
    assert rec["method"] == "prelaunch" and rec["label"] == "33.8 dB"
    applied = ext.store.read()["applied"]["ism"]
    assert applied["label"] == "33.8 dB" and applied["source"] == "tuned now"
    # the next start uses the stored setting without measuring again
    plan = json.loads(Path(_hook(m, ext, "ism")[5]).read_text())
    assert not plan["needs_tune"] and plan["source"] == "tuned"


def test_the_launcher_as_the_supervisor_starts_it(box, tmp_path):
    m, ext = box
    gain.launch(
        Path(_hook(m, ext, "ism")[5]), io.StringIO(),
        execute=lambda *_: 0, runner=_runner(RESULT),
    )  # fmt: skip
    env = {**os.environ, "PATH": str(tmp_path)}  # without rtl_433
    done = subprocess.run(_hook(m, ext, "ism"), capture_output=True, text=True, timeout=60, env=env)
    assert done.returncode == 127 and "rtl_433: command not found" in done.stderr
    assert done.stdout.startswith("gain: 33.8 dB (")


def test_the_tx_guard_knows_when_the_launcher_tries_the_amplifier(box):
    """#431: the guard asks the gain store, and the tuner runs before the setting is known."""
    m, ext = box
    seen = []
    best = {"setting": {"stages": {"AMP": 0, "LNA": 24, "VGA": 20}}, "label": "LNA 24"}

    def tuner(argv, **kw):
        seen.append(rxamp.listening(m, [m.config.stations["aprs"]]))
        return _runner({**RESULT, "best": best})(argv, **kw)

    for allowed in (False, True):
        ext.store.set_policy({"hackrf_rx_amp": allowed}, None)
        gainstore.forget(ext.store, "hackrf:0000457863c82f3a2b4f")
        plan = Path(_hook(m, ext, "aprs")[5])
        gain.launch(plan, io.StringIO(), execute=lambda *_: 0, runner=tuner)
    assert seen == [{}, {"aprs": rxamp.WHY}]
    assert rxamp.listening(m, [m.config.stations["aprs"]]) == {}  # the best one is without


def test_tuning_failure_falls_back_to_the_programs_default(box):
    m, ext = box
    argv = _hook(m, ext, "aprs")
    ran = {}

    def broken(a, **kw):
        return subprocess.CompletedProcess(a, 1, "", "Traceback ...\nRuntimeError: no SoapySDR")

    out = __import__("io").StringIO()
    gain.launch(
        Path(argv[5]), out, execute=lambda c, e: ran.update(cmd=c, env=e) or 0, runner=broken
    )
    assert "tuning failed" in out.getvalue() and "SDRDSP_GAIN_ELEMENTS" not in ran["env"]
    assert ext.store.record("hackrf:0000457863c82f3a2b4f", "2m")["failed"]
    # within the hour the station starts straight away, untouched
    st = m.config.stations["aprs"]
    assert _hook(m, ext, "aprs") == build(
        st, m.resolved["hackrf"].device, m.resolved["hackrf"].spec, m.settings
    )


def test_stations_with_their_own_gain_are_left_alone(box):
    m, ext = box
    st = m.config.stations["fixed"]
    r = m.resolved["airspy"]
    assert _hook(m, ext, "fixed") == build(st, r.device, r.spec, m.settings)
    demo = replace(m.settings, demo=True)
    m.settings = demo
    assert _hook(m, ext, "ism")[1] == "-c"  # demo jobs never tune


def _old_tuner(store, radio="airspy:S1", band="2m", **kw):
    """A stored Airspy result as the tuner before issue 358 left it."""
    result = {"best": {"setting": {"preset": "linearity", "step": 6}}, "rate": 10e6, "steps": []}
    gainstore.save_tune(store, radio, "airspy", band, result, "prelaunch")
    with store.edit() as data:
        rec = gainstore._rec(data, radio, "airspy", band)
        rec.pop("rule")
        rec.update(kw)


def test_an_airspy_result_of_the_older_tuner_is_measured_again(tmp_path):
    store, policy = gainstore.Store(tmp_path / "t.json"), gainstore.parse_policy(None)
    rungs = gainmodel.ladder("airspy")
    _old_tuner(store)

    def ask(**changes):
        return gainstore.decide(store, policy | changes, "airspy:S1", "airspy", "2m",
                                station_gain=None, gain_mode=None, ladder=rungs)  # fmt: skip

    dec = ask()
    assert dec.needs_tune and dec.around is None  # not near the step that was too low
    dec = ask(prelaunch="stored")
    assert dec.source == "stale" and "too low" in dec.note
    # A setting that won by its decodes, and a new result, both count.
    _old_tuner(store, method="traffic")
    assert not ask().needs_tune
    gainstore.save_tune(store, "airspy:S1", "airspy", "2m",
                        {"best": {"setting": {"preset": "linearity", "step": 17}}}, "quick")  # fmt: skip
    assert ask().setting["step"] == 17 and not ask().needs_tune
    # The other radios' results were fine.
    assert not gainstore.outdated("hackrf", {"best": {"stages": {}}, "method": "quick"})


def test_a_result_that_stopped_at_compression_is_measured_again_once(tmp_path):
    store = gainstore.Store(tmp_path / "t.json")
    steps = [{"label": "8.7 dB", "usable": True, "why": ""},
             {"label": "12.5 dB", "usable": False, "why": "compression"}]  # fmt: skip
    result = {"best": {"setting": {"stages": {"TUNER": 8.7}}}, "steps": steps}
    rec = gainstore.save_tune(store, "rtlsdr:S1", "rtlsdr", "2m", result, "full")
    assert not gainstore.outdated("rtlsdr", rec)  # today's tuner has looked at the steps above
    assert gainstore.outdated("rtlsdr", rec | {"rule": 2})
    assert not gainstore.outdated("rtlsdr", rec | {"rule": 2, "method": "traffic"})
    clips = [steps[0], steps[1] | {"why": "peaks -1.0 dBFS (<3 dB headroom)"}]
    assert not gainstore.outdated("rtlsdr", rec | {"rule": 2, "steps": clips})


def test_pinned_hackrf_stages_reach_every_program(box):
    m, ext = box
    ext.pin("hackrf", "2m", {"stages": {"AMP": 0, "LNA": 24, "VGA": 30}})
    argv = _hook(m, ext, "aprs")
    plan = json.loads(Path(argv[5]).read_text())
    assert plan["source"] == "pinned" and not plan["needs_tune"]
    ran = {}
    gain.launch(
        Path(argv[5]),
        __import__("io").StringIO(),
        execute=lambda c, e: ran.update(cmd=c, env=e) or 0,
    )
    script = " ".join(ran["cmd"])
    assert (
        "sdrdsp rx" in script and "--gain 24" in script
    )  # direwolf on a HackRF goes through sdrdsp
    assert ran["env"]["SDRDSP_GAIN_ELEMENTS"] == "AMP=0,LNA=24,VGA=30"


def test_band_change_means_a_new_tune(box):
    m, ext = box
    gainstore.save_tune(ext.store, "rtlsdr:00000001", "rtlsdr", "ism433", RESULT, "quick")
    assert not json.loads(Path(_hook(m, ext, "ism")[5]).read_text())["needs_tune"]
    moved = replace(m.config.stations["ism"], freq=868_300_000)
    m.config = replace(m.config, stations={**m.config.stations, "ism": moved})
    plan = json.loads(Path(_hook(m, ext, "ism")[5]).read_text())
    assert plan["needs_tune"] and plan["band"] == "ism868"


def test_airspy_tune_does_not_force_r2_rate_on_a_mini(box):
    m, ext = box
    station = replace(m.config.stations["fixed"], gain=None)
    m.config = replace(m.config, stations={**m.config.stations, "fixed": station})
    plan = json.loads(Path(_hook(m, ext, "fixed")[5]).read_text())
    assert plan["needs_tune"] and plan["rate"] is None
    for rate in (plan["rate"], 6_000_000):
        argv = gain.tune_argv(
            "python",
            "airspy:serial=42",
            plan["freq"],
            rate,
            plan["candidates"],
            mode="quick",
            around=None,
            policy=plan["policy"],
            settings={},
        )
        if rate is None:
            assert "--rate" not in argv
        else:
            assert argv[argv.index("--rate") + 1] == "6000000"


# -- learning from traffic ---------------------------------------------------------------------


class _Job:
    def __init__(self, state="running"):
        self.state = state


def test_explore_tries_a_neighbour_then_keeps_the_better(box, monkeypatch):
    m, ext = box
    store = ext.store
    ext.store.set_policy({"refine": "explore", "trial_hours": 1, "min_messages": 10}, None)
    gainstore.save_tune(store, "rtlsdr:00000001", "rtlsdr", "ism433", RESULT, "quick", now=0.0)
    gainstore.set_applied(store, "ism", {"radio": "rtlsdr:00000001", "driver": "rtlsdr",
                                         "band": "ism433", "band_key": "ism433",
                                         "setting": RESULT["best"]["setting"], "label": "33.8 dB",
                                         "source": "tuned", "since": 0.0})  # fmt: skip
    restarted = []
    monkeypatch.setattr(ext, "_restart", restarted.append)
    monkeypatch.setattr(m.supervisor, "jobs", lambda: {"ism": _Job()})
    for _ in range(40):
        ext._message("ism", 1.0, {"model": "x", "snr": 10.0})
    ext._account("ism", now=3600.0)
    ext.flush(now=3600.0)
    notes = ext.refine(now=3600.0)
    trial = store.record("rtlsdr:00000001", "ism433")["trial"]
    assert trial["label"] in ("32.8 dB", "36.4 dB") and restarted == ["ism"]
    assert any("trying" in n for n in notes)
    # the trial decodes twice as much
    gainstore.set_applied(store, "ism", {**store.read()["applied"]["ism"], "label": trial["label"],
                                         "setting": trial["setting"], "source": "trial",
                                         "since": 3600.0})  # fmt: skip
    for _ in range(80):
        ext._message("ism", 1.0, {"snr": 11.0})
    ext._account("ism", now=7300.0)
    ext.flush(now=7300.0)
    notes = ext.refine(now=7300.0)
    rec = store.record("rtlsdr:00000001", "ism433")
    assert "trial" not in rec and rec["label"] == trial["label"] and rec["method"] == "traffic"
    assert any("kept" in n for n in notes) and restarted == ["ism", "ism"]


def test_a_trial_restarts_the_running_station_but_never_a_recording(api):
    m, ext = api.manager, api.ext
    first = m.start_station("adsb")
    ext._restart("adsb")
    second = m.supervisor.get("adsb")
    assert second is not first and first.state == "stopped" and second.state != "stopped"
    quick = m.start_quick(replace(m.config.stations["ism"], name="ism@nesdr"))
    ext._restart("ism@nesdr")
    assert m.supervisor.get("ism@nesdr") is not quick
    recording = m.start_station("meteor-iq")
    ext._restart("meteor-iq")
    assert m.supervisor.get("meteor-iq") is recording


def test_observe_never_restarts(box, monkeypatch):
    m, ext = box
    gainstore.save_tune(ext.store, "rtlsdr:00000001", "rtlsdr", "ism433", RESULT, "quick", now=0.0)
    gainstore.set_applied(ext.store, "ism", {"radio": "rtlsdr:00000001", "driver": "rtlsdr",
                                             "band": "ism433", "band_key": "ism433",
                                             "setting": RESULT["best"]["setting"],
                                             "label": "33.8 dB", "source": "tuned", "since": 0.0})  # fmt: skip
    restarted = []
    monkeypatch.setattr(ext, "_restart", restarted.append)
    monkeypatch.setattr(m.supervisor, "jobs", lambda: {"ism": _Job()})
    ext._account("ism", now=30 * 3600.0)
    for _ in range(100):
        ext._message("ism", 1.0, {})
    ext.flush(now=30 * 3600.0)
    assert ext.refine(now=30 * 3600.0) == [] and restarted == []


def test_dashboard_tune_refuses_unbounded_child_output(box, monkeypatch):
    _manager, ext = box
    monkeypatch.setattr(gain, "TUNE_STDOUT_MAX", 256)
    argv = [sys.executable, "-c", "import os; os.write(1, b'x' * 4096)"]
    with pytest.raises(gain.GainError, match=r"output refused.*stdout exceeded 256"):
        ext._run_slot(argv, 5)
    assert not ext.slot.busy()


def test_dashboard_tune_decodes_invalid_diagnostic_bytes(box):
    _manager, ext = box
    result = {**RESULT, "event": "autotune"}
    script = (
        "import os; "
        "os.write(2, b'bad\\xff diagnostic\\n'); "
        f"print({json.dumps(json.dumps(result))})"
    )
    assert ext._run_slot([sys.executable, "-c", script], 5)["event"] == "autotune"


# -- dashboard API -------------------------------------------------------------------------------


@pytest.fixture
def api(example_config_path, tmp_path, monkeypatch):
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(ROOT))
    m = Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(
            demo=True, data_dir=tmp_path / "data", sdrdsp_python=sys.executable, sdrdsp_dir=ROOT
        ),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    ext = gain.make_extension(type("A", (), {"simulate": "demo"})(), m.config, m)
    app = FastAPI()
    ext.routes(app)
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        c.manager, c.ext = m, ext
        yield c
        m.shutdown()


def test_panel_lists_stages_stations_and_tx_caps(api):
    res = api.get("/api/gain").json()
    by = {r["name"]: r for r in res["radios"]}
    assert [s["name"] for s in by["hackrf"]["stages"]] == ["AMP", "LNA", "VGA"]
    assert by["hackrf"]["tx"]["max_gain"] == 10.0 and not by["hackrf"]["tx"]["allow_amp"]
    assert by["airspy"]["presets"] == ["linearity", "sensitivity"]
    assert by["rtl-3"]["tx"] is None
    stations = {s["station"]: s for s in by["airspy"]["stations"]}
    assert stations["meteor"]["band"] == "wxsat"
    assert "OpenWebRX+" in stations["wide"]["why_not"]
    assert res["policy"]["prelaunch"] == "quick"


def test_pin_policy_and_forget_through_the_api(api):
    assert api.post("/api/gain/pin", json={"device": "rtl-3", "band": "2m",
                                           "setting": {"stages": {"TUNER": 30}}}).json()["pin_label"] == "29.7 dB"  # fmt: skip
    r = api.post("/api/gain/pin", json={"device": "rtl-3", "band": "2m", "setting": {"LNA": 3}})
    assert r.status_code == 422 and "no gain stage" in r.json()["detail"]
    assert api.post("/api/gain/policy", json={"refine": "explore"}).json()["refine"] == "explore"
    assert api.post("/api/gain/policy", json={"refine": "maybe"}).status_code == 422
    assert api.post("/api/gain/forget", json={"device": "rtl-3", "band": "2m"}).json() == {
        "forgotten": True
    }
    assert api.post("/api/gain/tune", json={"device": "nope", "freq": "1M"}).status_code == 422


@pytest.mark.checkout
def test_tune_now_runs_sdrdsp_on_the_simulator(api):
    api.manager.start_station("aprs-airspy")
    busy = api.post("/api/gain/tune", json={"device": "airspy", "freq": "144.8M"})
    assert busy.status_code == 409 and "pause" in busy.json()["detail"]
    res = api.post(
        "/api/gain/tune", json={"device": "rtl-3", "freq": "144.8", "pause": True}
    ).json()  # a plain number is MHz, as in every frequency box
    assert res["band_key"] == "2m" and res["label"].endswith("dB") and res["steps"]
    rec = api.ext.store.record("rtlsdr:00000003", "2m")
    assert rec["method"] == "quick" and rec["measure"]["rise_db"] >= 0
    assert rec["measure"]["rate"] == 2.4e6 and rec["measure"]["bins"] == 1024
    assert rec["measure"]["floor_dbfs_hz"] < rec["measure"]["floor_db"]
    assert rec["measure"]["peak_dbfs"] > rec["measure"]["floor_db"]
    assert rec["steps"][0]["floor_dbfs_hz"] == rec["measure"]["floor_ref_dbfs_hz"]


@pytest.mark.usefixtures("as_linux")
def test_launch_plan_keeps_adsb_merging_and_bias_tee(tmp_path):
    """Regression: the launcher dropped adsb_hub, adsb_slots and the radio's
    bias_tee, so a gain-managed ADS-B station served Beast on 30005 itself and
    the merged readsb, which needs that port, kept exiting."""
    from dataclasses import asdict

    from sdrbox.commands import Settings, build
    from sdrbox.config import Device, DeviceSpec, Station

    st = Station(name="adsb", device="rtl", run="decoder", freq=1090e6, decoder="readsb")
    dev = Device("rtlsdr", "00000001", "RTL")
    spec = DeviceSpec(name="rtl", match={"driver": "rtlsdr"}, bias_tee=True, power=("1-1", "2"))
    settings = Settings(
        demo=False,
        data_dir=tmp_path,
        location=(46.0, 6.0),
        adsb_hub=True,
        adsb_hub_port=30005,
        adsb_slots={"airspy": 0, "rtl": 2},
    )
    path = tmp_path / "plan.json"
    path.write_text(
        json.dumps(
            {"station": asdict(st), "device": asdict(dev), "spec": asdict(spec),
             "settings": asdict(settings)},
            default=str,
        )
    )  # fmt: skip
    _, st2, dev2, spec2, settings2 = gain._load_plan(path)
    assert spec2 == spec and settings2 == settings
    cmd = build(st2, dev2, spec2, settings2)
    assert cmd[cmd.index("--net-bo-port") + 1] == "30202"
    assert "--enable-biastee" in cmd
