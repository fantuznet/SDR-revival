import argparse
import io
import json
import os
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from helpers import py, wait_for
from sdrbox.cli import main
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, Device, SimulatedBackend
from sdrbox.manager import Manager
from sdrbox.web import create_app

from sdrbox import config as cfg
from sdrbox import extensions
from sdrbox import openwebrx as ow

AIRSPY = Device("airspy", "a74068c82f531693")
RTL = Device("rtlsdr", "00000002")
BLADE = Device("bladerf", "b7f3")


def station(device_match, options=None, **kw):
    dev = {"match": device_match}
    if options:
        dev["options"] = options
    conf = cfg.parse({"devices": {"dev": dev}, "stations": {"s": {"device": "dev", **kw}}})
    return conf.stations["s"], conf.devices["dev"]


def owrx(profiles, **kw):
    return {"run": "openwebrx", "profiles": profiles, **kw}


# -- profiles and fitting -----------------------------------------------------


def test_fit_narrow_band_is_centred_with_smallest_rate():
    rtl = ow.DEVICE_TYPES["rtlsdr"]
    assert ow.fit(ow.CATALOGUE["2m"], rtl) == (145_000_000, 2_400_000)
    assert ow.fit(ow.CATALOGUE["40m"], rtl) == (7_100_000, 1_024_000)
    assert ow.fit(ow.CATALOGUE["2m"], ow.DEVICE_TYPES["airspy"]) == (145_000_000, 2_500_000)


def test_fit_wide_band_follows_start_but_stays_inside():
    rtl = ow.DEVICE_TYPES["rtlsdr"]
    center, rate = ow.fit(ow.CATALOGUE["airband"], rtl)
    assert rate == 2_400_000 and center == 121_500_000
    center, rate = ow.fit(ow.CATALOGUE["70cm"], ow.DEVICE_TYPES["airspy"])
    assert rate == 10_000_000 and center == 434_500_000  # 433.5 would leave the band
    center, _ = ow.fit(ow.CATALOGUE["marine"], rtl)
    assert center - 1_080_000 >= 156_000_000


def test_fit_fixed_values():
    prof = ow.Profile("x", "X", 1, 2, 1, "am", 1, center=100_000_000, rate=1_000_000)
    assert ow.fit(prof, ow.DEVICE_TYPES["hackrf"]) == (100_000_000, 1_000_000)


def test_fit_keeps_a_zero_if_radio_off_its_own_dc_offset():
    blade, airspy = ow.DEVICE_TYPES["bladerf"], ow.DEVICE_TYPES["airspy"]
    hackrf = ow.DEVICE_TYPES["hackrf"]
    assert ow.fit(ow.CATALOGUE["aprs"], blade) == (144_910_000, 2_000_000)  # outside the band
    assert ow.fit(ow.CATALOGUE["ism433"], blade) == (434_170_000, 4_000_000)  # 2 MS/s: no room
    assert ow.fit(ow.CATALOGUE["aprs"], hackrf) == (144_910_000, 2_000_000)
    assert ow.fit(ow.CATALOGUE["40m"], hackrf) == (7_300_000, 2_000_000)
    assert ow.fit(ow.CATALOGUE["aprs"], airspy)[0] == 144_800_000
    fixed = ow.Profile("x", "X", 1, 2, 1, "am", 1, center=100_000_000)
    assert ow.fit(fixed, blade)[0] == 100_000_000  # chosen by the user
    for dtype in (blade, hackrf):
        for prof in ow.CATALOGUE.values():
            # fm-low fills the whole view; ADS-B and DAB+ have a test of their own.
            if prof.center is not None or prof.id in ("fm-low", "adsb", "dab"):
                continue
            center, rate = ow.fit(prof, dtype)
            assert abs(center - prof.start_freq) >= 100_000, prof.id
            if prof.high - prof.low <= rate * 0.9:  # still the whole band
                assert center - rate * 0.45 <= prof.low, prof.id
                assert prof.high <= center + rate * 0.45, prof.id


def test_adsb_gets_its_whole_channel_beside_the_dc_offset():
    """OpenWebRX+ cuts 2.4 MS/s around 1090 MHz out for its decoder."""
    adsb = ow.CATALOGUE["adsb"]
    for driver, rate in (("bladerf", 10_000_000), ("hackrf", 8_000_000)):
        dtype = ow.DEVICE_TYPES[driver]
        center, got = ow.fit(adsb, dtype)
        assert got == rate and center == 1_091_300_000
        assert center - 1_090_000_000 > 1_200_000  # the offset is outside
        assert center - rate * 0.45 <= 1_088_800_000  # the channel is inside
        # Capped by `rate:` there is no room beside it.
        slow = replace(dtype, rates=(2_000_000, 4_000_000))
        assert ow.fit(adsb, slow) == (1_090_000_000, 4_000_000)
        # A converter's limits hold.
        assert ow.fit(adsb, dtype, limits=(1_000_000, 1_091_000_000))[0] == 1_088_700_000
    assert ow.fit(adsb, ow.DEVICE_TYPES["airspy"]) == (1_090_000_000, 2_500_000)
    chosen = replace(adsb, rate=4_000_000)
    assert ow.fit(chosen, ow.DEVICE_TYPES["bladerf"]) == (1_090_000_000, 4_000_000)


def test_dab_stays_centred_because_its_middle_carrier_is_empty():
    dab = ow.CATALOGUE["dab"]
    assert ow.fit(dab, ow.DEVICE_TYPES["hackrf"]) == (dab.start_freq, 10_000_000)


def test_catalogue_is_sane_on_every_device():
    for prof in ow.CATALOGUE.values():
        assert prof.low <= prof.start_freq <= prof.high, prof.id
        for dtype in ow.DEVICE_TYPES.values():
            center, rate = ow.fit(prof, dtype)
            assert center - rate / 2 <= prof.start_freq <= center + rate / 2, (prof.id, dtype)


def usable(pid, dtype):
    center, rate = ow.fit(ow.CATALOGUE[pid], ow.DEVICE_TYPES[dtype])
    return center - rate * 0.45, center + rate * 0.45


@pytest.mark.parametrize(
    "pids, low, high",
    [
        (("fm-low", "fm", "fm-high"), 87_500_000, 108_000_000),
        (("airband", "airband-high", "acars"), 118_000_000, 137_000_000),
    ],
)
@pytest.mark.parametrize("dtype", ["airspy", "hackrf", "bladerf"])
def test_wide_bands_are_covered_without_a_gap(pids, low, high, dtype):
    reached = low
    for start, end in sorted(usable(pid, dtype) for pid in pids):
        assert start <= reached
        reached = max(reached, end)
    assert reached >= high


def test_documented_groups_match_the_catalogue():
    text = (Path(__file__).parents[2] / "docs/openwebrx-devices.md").read_text()
    for group in ow.GROUPS:
        want = {p.id for p in ow.CATALOGUE.values() if p.group == group}
        if want:  # utility bands come from the regions
            row = next(ln for ln in text.splitlines() if ln.startswith(f"| `{group}` |"))
            assert set(row.split("`")[3].split()) == want, group


# -- the openwebrx: section ---------------------------------------------------


def test_section_defaults(monkeypatch, tmp_path):
    monkeypatch.setattr(ow, "REQUEST_UNIT", tmp_path / "absent")  # this test may run on a box
    b = ow.parse_section(None)
    assert b.settings == ow.DEFAULT_SETTINGS
    assert b.restart == ("docker", "restart", "openwebrx")
    assert b.restart_text == "docker restart openwebrx"
    assert "2m" in b.profiles


def test_section_values():
    b = ow.parse_section(
        {
            "settings": "/opt/owrx/settings.json",
            "restart": "docker compose -f /opt/x.yml restart openwebrx",
            "debounce": 0.5,
            "profiles": {
                "2m": {"start_freq": "145.6M", "initial_squelch_level": -60},
                "aprs": {"step": 25000},
                "noaa": {
                    "name": "NOAA",
                    "center_freq": "137.5M",
                    "samp_rate": "2.048M",
                    "start": "137.62M",
                    "mod": "wfm",
                },
                "pocsag": {
                    "low": "439.9M",
                    "high": "440.0M",
                    "start_freq": "439.9875M",
                    "start_mod": "nfm",
                },
            },
        }
    )
    assert b.settings == Path("/opt/owrx/settings.json")
    assert b.restart[:3] == ("docker", "compose", "-f")
    assert b.debounce == 0.5
    two = b.profiles["2m"]
    assert two.start_freq == 145_600_000 and two.low == 144_000_000
    assert two.extra == {"initial_squelch_level": -60}
    assert b.profiles["aprs"].tuning_step == 25000
    noaa = b.profiles["noaa"]
    assert (noaa.center, noaa.rate, noaa.start_mod) == (137_500_000, 2_048_000, "wfm")
    assert noaa.low == 137_500_000 - 1_024_000
    assert b.profiles["pocsag"].name == "pocsag" and b.profiles["pocsag"].tuning_step == 1000
    assert ow.CATALOGUE["2m"].start_freq == 145_500_000  # catalogue itself untouched


@pytest.mark.parametrize("restart", ["", None, False, []])
def test_section_no_restart(restart):
    assert ow.parse_section({"restart": restart}).restart is None


def test_section_restart_list():
    assert ow.parse_section({"restart": ["systemctl", "restart", "owrx"]}).restart == (
        "systemctl",
        "restart",
        "owrx",
    )


@pytest.mark.parametrize(
    "raw,msg",
    [
        ([], "expected a mapping"),
        ({"setting": "x"}, "unknown keys"),
        ({"restart": 5}, "restart must be"),
        ({"debounce": "soon"}, "debounce"),
        ({"debounce": -1}, "debounce"),
        ({"debounce": float("nan")}, "debounce"),
        ({"debounce": float("inf")}, "debounce"),
        ({"profiles": {"x": "40m"}}, "expected a mapping"),
        ({"profiles": {"x": {"low": "1M", "high": "2M", "start_mod": "am"}}}, "needs start_freq"),
        ({"profiles": {"x": {"start_freq": "1M", "start_mod": "am"}}}, "needs low and high"),
        ({"profiles": {"2m": {"low": "lots"}}}, "low"),
        ({"profiles": {"2m": {"low": "150M"}}}, "low is above high"),
    ],
)
def test_section_errors(raw, msg):
    with pytest.raises(cfg.ConfigError, match=msg):
        ow.parse_section(raw)


# -- rendering devices --------------------------------------------------------


def test_render_rtl_by_serial():
    st, spec = station({"driver": "rtlsdr", "serial": "00000002"}, **owrx(["airband"], gain=35))
    entry, warnings = ow.render_device(st, spec, RTL, ow.BridgeConfig())
    assert warnings == []
    assert entry["type"] == "rtl_sdr" and entry["device"] == "00000002"
    assert entry["enabled"] is True and entry["rf_gain"] == 35
    prof = entry["profiles"]["airband"]
    assert set(prof) == {
        "name",
        "center_freq",
        "samp_rate",
        "start_freq",
        "start_mod",
        "tuning_step",
    }
    assert prof["start_mod"] == "am" and prof["tuning_step"] == 8330


def spyverter_station(profiles, **kw):
    conf = cfg.parse(
        {
            "devices": {"dev": {"match": {"driver": "airspy"}, "upconverter": "spyverter"}},
            "stations": {"s": {"device": "dev", **owrx(profiles, **kw)}},
        }
    )
    return conf.stations["s"], conf.devices["dev"]


def test_render_airspy_spyverter():
    st, spec = spyverter_station(["40m", "20m", "2m"])
    entry, warnings = ow.render_device(st, spec, AIRSPY, ow.BridgeConfig())
    assert warnings == []
    assert entry["type"] == "airspy"
    assert entry["device"] == "serial=a74068c82f531693"
    assert "lfo_offset" not in entry  # per band: HF through the converter, VHF direct
    hf, vhf = entry["profiles"]["20m"], entry["profiles"]["2m"]
    assert hf["lfo_offset"] == 120_000_000 and hf["bias_tee"] is True
    assert vhf["lfo_offset"] == 0 and vhf["bias_tee"] is False
    assert hf["samp_rate"] == 2_500_000


def test_render_station_offset_without_declared_upconverter_is_ignored():
    # The old example file: offset: 120M on the station, nothing on the device.
    st, spec = station({"driver": "airspy"}, **owrx(["40m", "2m"], offset="120M"))
    entry, warnings = ow.render_device(st, spec, AIRSPY, ow.BridgeConfig())
    assert list(entry["profiles"]) == ["2m"] and "lfo_offset" not in entry
    assert any("offset 120 MHz ignored" in w for w in warnings)
    assert any("'40m'" in w and "left out" in w for w in warnings)


def test_render_downconverter_offset_applies_to_every_band():
    bridge = ow.parse_section(
        {
            "profiles": {
                "s-band": {"low": "2.2G", "high": "2.3G", "start_freq": "2.25G", "start_mod": "nfm"}
            }
        }
    )
    st, spec = station({"driver": "airspy"}, **owrx(["s-band"], offset="-1.8G"))
    entry, _ = ow.render_device(st, spec, AIRSPY, bridge)
    assert entry["lfo_offset"] == -1_800_000_000 and "s-band" in entry["profiles"]


def test_airspyhf_groups_and_explicit_bands_respect_both_tuners():
    entry, warnings = rendered("airspyhf", ["all"])
    assert {"10m", "4m", "2m"} <= entry["profiles"].keys()
    assert "6m" not in entry["profiles"] and not warnings
    entry, warnings = rendered("airspyhf", ["ham", "6m"])
    assert "6m" not in entry["profiles"]
    assert len(warnings) == 1 and "9 kHz-31 MHz and 64 MHz-260 MHz" in warnings[0]
    with pytest.raises(ow.RenderError, match="profile '6m'"):
        rendered("airspyhf", ["6m"])
    # R2 and Mini use the other driver, which does cover 6 m.
    assert "6m" in rendered("airspy", ["6m"], rate="6M")[0]["profiles"]


def test_airspyhf_edges_and_profile_offsets_in_reachable_bands():
    centres = [9_000, 31_000_000, 31_000_001, 63_999_999, 64_000_000, 260_000_000]
    profiles = {str(hz): {"center": hz, "start_freq": hz, "start_mod": "am"} for hz in centres}
    profiles["shifted"] = {**profiles["64000000"], "lfo_offset": -1}
    bridge = ow.parse_section({"profiles": profiles})
    st, spec = station({"driver": "airspyhf"}, **owrx(list(profiles)))
    assert [p.center for p in ow.reachable(st, spec, bridge)] == [
        9_000,
        31_000_000,
        64_000_000,
        260_000_000,
    ]


def test_airspyhf_checks_the_converted_and_corrected_centre():
    # The 2 m profile has a 145.5 MHz centre on this receiver.
    entry, _ = rendered("airspyhf", ["2m"], offset="-81.5M")
    assert entry["profiles"]["2m"]["center_freq"] + entry["lfo_offset"] == 64_000_000
    with pytest.raises(ow.RenderError, match="63999936 Hz"):
        rendered("airspyhf", ["2m"], offset="-81.5M", ppm=1)
    with pytest.raises(ow.RenderError, match="profile '2m'"):
        rendered("airspyhf", ["2m"], offset="-95M")


def test_all_and_groups_keep_only_reachable_bands():
    bridge = ow.BridgeConfig()
    st, spec = station({"driver": "airspy"}, **owrx(["all"]))
    entry, warnings = ow.render_device(st, spec, AIRSPY, bridge)
    got = list(entry["profiles"])
    assert warnings == []
    assert not {"160m", "80m", "40m", "20m", "15m", "mw", "13cm", "ism2400"} & set(got)
    assert {"12m", "cb", "10m"} <= set(got)  # 24-30 MHz is inside the R2's own range
    assert {"6m", "fm", "airband", "2m", "marine", "70cm", "pmr446", "adsb", "23cm"} <= set(got)
    lows = [bridge.profiles[p].low for p in got]
    assert lows == sorted(lows)  # by frequency
    st, spec = spyverter_station(["all"])
    entry, _ = ow.render_device(st, spec, AIRSPY, bridge)
    assert {"160m", "40m", "20m", "10m", "2m", "23cm"} <= set(entry["profiles"])
    assert entry["profiles"]["40m"]["lfo_offset"] == 120_000_000
    st, spec = station({"driver": "hackrf"}, **owrx(["ham", "aviation"]))
    entry, _ = ow.render_device(st, spec, Device("hackrf", "1"), bridge)
    assert {"40m", "2m", "13cm", "6cm", "airband", "adsb"} <= set(entry["profiles"])
    assert "fm" not in entry["profiles"]
    st, spec = station({"driver": "bladerf"}, **owrx(["all"]))
    entry, _ = ow.render_device(st, spec, BLADE, bridge)
    assert min(bridge.profiles[p].low for p in entry["profiles"]) >= 300_000_000


def test_expand_order_and_repeats():
    got = ow.expand(["2m", "ham", "2m"], ow.CATALOGUE)
    assert got[0] == ("2m", True) and ("40m", False) in got
    assert len(got) == len({p for p, _ in got})


def test_named_out_of_range_is_left_out_with_a_warning():
    st, spec = station({"driver": "airspy"}, **owrx(["40m", "70cm"]))
    entry, warnings = ow.render_device(st, spec, AIRSPY, ow.BridgeConfig())
    assert list(entry["profiles"]) == ["70cm"]
    assert "SpyVerter" in warnings[0]


def test_cli_bands(example_config_path):
    code, text = run("--config", str(example_config_path), "openwebrx", "bands", "airspy", "hackrf")
    assert code == 0
    lines = {ln.split()[0]: ln for ln in text.splitlines() if ln.strip()}
    assert "hackrf" in lines["40m"] and "airspy" not in lines["40m"]
    assert "airspy" in lines["2m"] and "hackrf" in lines["2m"]


def test_render_airspy_hf_without_converter_fails():
    st, spec = station({"driver": "airspy"}, **owrx(["40m"]))
    with pytest.raises(ow.RenderError, match="SpyVerter"):
        ow.render_device(st, spec, AIRSPY, ow.BridgeConfig())


def test_render_rtl_direct_sampling():
    st, spec = station({"driver": "rtlsdr"}, {"direct_sampling": "2"}, **owrx(["40m", "2m"]))
    entry, _ = ow.render_device(st, spec, RTL, ow.BridgeConfig())
    assert entry["profiles"]["40m"]["direct_sampling"] == 2
    assert "direct_sampling" not in entry["profiles"]["2m"]
    st, spec = station({"driver": "rtlsdr"}, **owrx(["40m"]))
    with pytest.raises(ow.RenderError, match="direct_sampling"):
        ow.render_device(st, spec, RTL, ow.BridgeConfig())


def test_render_bladerf_xb200():
    st, spec = station({"driver": "bladerf"}, {"xb200": "auto"}, **owrx(["2m", "6m", "70cm"]))
    entry, _ = ow.render_device(st, spec, BLADE, ow.BridgeConfig())
    assert entry["device"] == "serial=b7f3,xb200=auto"
    assert set(entry["profiles"]) == {"2m", "6m", "70cm"}
    st, spec = station({"driver": "bladerf"}, **owrx(["2m"]))
    with pytest.raises(ow.RenderError, match="XB-200"):
        ow.render_device(st, spec, BLADE, ow.BridgeConfig())


def test_render_bladerf_keeps_a_custom_band_at_the_tuning_limit():
    st, spec = station({"driver": "bladerf"}, **owrx(["edge"]))
    profile = ow.Profile("edge", "Edge", 3_799_900_000, 3_800_000_000, 3_799_950_000, "am", 1)
    entry, _ = ow.render_device(st, spec, BLADE, ow.BridgeConfig(profiles={"edge": profile}))
    assert entry["profiles"]["edge"]["center_freq"] == 3_799_800_000


def rendered(driver, profiles=("70cm",), options=None, dev=None, **kw):
    dev = dev or {"airspy": AIRSPY, "rtlsdr": RTL, "bladerf": BLADE}.get(driver)
    spec_only = {k: kw.pop(k) for k in ("ppm", "bias_tee") if k in kw}
    conf = cfg.parse(
        {
            "devices": {
                "dev": {"match": {"driver": driver}, "options": options or {}, **spec_only}
            },
            "stations": {"s": {"device": "dev", **owrx(list(profiles), **kw)}},
        }
    )
    dev = dev or Device(driver, "1")
    return ow.render_device(conf.stations["s"], conf.devices["dev"], dev, ow.BridgeConfig())


def test_radios_without_a_useful_agc_start_with_a_fixed_gain():
    # No gain means AGC to the connector. An old bladeRF FPGA refuses it, a
    # HackRF has none, and an Airspy's leaves the VGA at 0.
    assert rendered("bladerf")[0]["rf_gain"] == ow.BLADERF_GAIN == 30
    assert rendered("hackrf")[0]["rf_gain"] == "AMP=0,LNA=40,VGA=28"
    assert rendered("airspy")[0]["rf_gain"] == "LNA=9,MIX=6,VGA=11"
    assert "rf_gain" not in rendered("rtlsdr")[0]  # its tuner AGC works


def test_gain_agc_is_honoured_where_the_radio_has_one():
    for driver in ("bladerf", "airspy", "rtlsdr"):
        entry, _ = rendered(driver, gain="agc")
        assert "rf_gain" not in entry, driver
    entry, warnings = rendered("hackrf", gain="agc")
    assert entry["rf_gain"] == "AMP=0,LNA=40,VGA=28"
    assert any("no automatic gain" in w for w in warnings)
    _, warnings = rendered("airspy", gain="agc")
    assert any("VGA" in w for w in warnings)


def test_an_airspy_gain_is_the_same_preset_step_as_in_every_other_station():
    assert rendered("airspy", gain=14)[0]["rf_gain"] == "LNA=9,MIX=6,VGA=10"
    assert rendered("airspy", gain=30)[0]["rf_gain"] == 30  # more than the preset has: a sum
    assert rendered("bladerf", gain=42)[0]["rf_gain"] == 42


def test_a_number_on_a_hackrf_never_switches_its_amplifier_on():
    assert rendered("hackrf", gain=50)[0]["rf_gain"] == "AMP=0,LNA=40,VGA=10"
    assert rendered("hackrf", gain=60)[0]["rf_gain"] == "AMP=0,LNA=40,VGA=20"


@pytest.mark.parametrize(
    ("driver", "stages", "want"),
    [
        ("hackrf", {"LNA": 32, "VGA": 20, "AMP": 14}, "AMP=14,LNA=32,VGA=20"),
        ("airspy", {"preset": "linearity", "step": 14}, "LNA=9,MIX=6,VGA=10"),
        ("bladerf", {"lna": 6, "rxvga1": 30, "rxvga2": 9}, "lna=6,rxvga1=30,rxvga2=9"),
        ("rtlsdr", {"TUNER": 33.8}, 33.8),
        ("sdrplay", {"IFGR": 40, "RFGR": 2}, "IFGR=40,RFGR=2"),
    ],
)
def test_gain_stages_reach_openwebrx(driver, stages, want):
    assert rendered(driver, gain_stages=stages)[0]["rf_gain"] == want


@pytest.mark.parametrize(
    ("driver", "stages"),
    [("hackrf", {"MIX": 3}), ("hackrf", {"LNA": 99}), ("sdrplay", {"IFGR,x=1": 3})],
)
def test_gain_stages_a_radio_does_not_have_are_refused(driver, stages):
    with pytest.raises(ow.RenderError, match="gain"):
        rendered(driver, gain_stages=stages)


def test_ppm_is_applied_by_retuning_where_openwebrx_cannot_correct():
    # OpenWebRX+ has no ppm field for these, so the correction moves the tuning.
    for driver in ("airspy", "hackrf", "bladerf"):
        entry, _ = rendered(driver, ppm=2.0)
        assert "ppm" not in entry, driver
        prof = entry["profiles"]["70cm"]
        assert prof["lfo_offset"] == pytest.approx(-prof["center_freq"] * 2e-6, abs=1), driver


def test_ppm_through_a_converter_counts_the_radio_not_the_converter():
    conf = cfg.parse(
        {
            "devices": {
                "dev": {"match": {"driver": "airspy"}, "upconverter": "spyverter", "ppm": 1.0}
            },
            "stations": {"s": {"device": "dev", **owrx(["40m", "2m"])}},
        }
    )
    entry, _ = ow.render_device(conf.stations["s"], conf.devices["dev"], AIRSPY, ow.BridgeConfig())
    assert entry["profiles"]["40m"]["lfo_offset"] == 120_000_000 - 127  # tuned to 127.1 MHz
    assert entry["profiles"]["2m"]["lfo_offset"] == -145


def test_ppm_on_an_rtl_keeps_the_part_openwebrx_would_round_away():
    entry, _ = rendered("rtlsdr", ppm=1.4)
    prof = entry["profiles"]["70cm"]
    assert entry["ppm"] == 1
    assert prof["lfo_offset"] == pytest.approx(-prof["center_freq"] * 0.4e-6, abs=1)
    entry, _ = rendered("rtlsdr", ppm=2)
    assert entry["ppm"] == 2 and "lfo_offset" not in entry["profiles"]["70cm"]
    # A key only some bands have would be sent to the radio as "None" on a switch.
    entry, _ = rendered("rtlsdr", ["40m", "70cm"], {"direct_sampling": "2"}, ppm=0.04)
    assert all("lfo_offset" in p for p in entry["profiles"].values())


def remote_radio(driver):
    return Device(driver, "7", extra=(("node", "pi"), ("remote", "tcp://192.0.2.7:55132")))


def test_a_remote_rtl_offers_no_band_that_needs_direct_sampling():
    # OpenWebRX+'s SoapyRemote source has no direct_sampling field: HF was noise.
    entry, warnings = rendered(
        "rtlsdr", ["ham"], {"direct_sampling": "2"}, dev=remote_radio("rtlsdr")
    )
    assert "40m" not in entry["profiles"] and "2m" in entry["profiles"]
    assert all("direct_sampling" not in p for p in entry["profiles"].values())
    _, warnings = rendered(
        "rtlsdr", ["40m", "2m"], {"direct_sampling": "2"}, dev=remote_radio("rtlsdr")
    )
    assert any("'40m'" in w and "network" in w for w in warnings)


def test_a_remote_airspy_gets_its_bias_tee_when_it_is_opened():
    # No bias_tee field either. SoapyAirspy takes the setting in the device string.
    entry, warnings = rendered("airspy", dev=remote_radio("airspy"), bias_tee=True)
    assert "bias_tee" not in entry and entry["device"] == "serial=7,biastee=true"
    assert warnings == []
    entry, _ = rendered("airspy", dev=remote_radio("airspy"))
    assert entry["device"] == "serial=7,biastee=false"


@pytest.mark.parametrize(("bias", "got"), [(None, "2m"), (False, "2m"), (True, "40m")])
def test_a_remote_spyverter_offers_the_bands_its_power_allows(bias, got):
    # Its power (the bias tee) cannot follow the band over the network. Powered,
    # the SpyVerter passes HF only. Unpowered, it passes VHF only.
    st, spec = spyverter_station(["40m", "2m"], **({} if bias is None else {"bias_tee": bias}))
    entry, warnings = ow.render_device(st, spec, remote_radio("airspy"), ow.BridgeConfig())
    assert list(entry["profiles"]) == [got]
    assert all("bias_tee" not in p for p in entry["profiles"].values())
    assert any("left out" in w and "bias_tee" in w for w in warnings)


@pytest.mark.parametrize("driver", ["hackrf", "rtlsdr"])
def test_a_remote_bias_tee_openwebrx_cannot_switch_is_reported(driver):
    entry, warnings = rendered(driver, dev=remote_radio(driver), bias_tee=True)
    assert "bias_tee" not in entry
    assert any("bias tee" in w for w in warnings)


def test_a_station_rate_is_the_widest_view():
    entry, _ = rendered("hackrf", ["70cm", "2m"], rate="4M")
    assert entry["profiles"]["70cm"]["samp_rate"] == 4_000_000
    entry, warnings = rendered("hackrf", rate="1M")
    assert entry["profiles"]["70cm"]["samp_rate"] == 2_000_000
    assert any("rate" in w and "2 MHz" in w for w in warnings)


def test_a_mini_rate_gives_an_airspy_the_minis_rates():
    # An Airspy Mini has 3 and 6 MS/s and ignores the R2's rates without a word.
    entry, _ = rendered("airspy", ["70cm", "2m"], rate="6M")
    assert entry["profiles"]["70cm"]["samp_rate"] == 6_000_000
    assert entry["profiles"]["2m"]["samp_rate"] == 3_000_000


@pytest.mark.parametrize("rate, want", [(None, 10e6), ("2.5M", 2.5e6), ("6M", 6e6)])
def test_one_rate_for_every_band_of_an_airspy(rate, want):
    # OpenWebRX+ loses an Airspy for 6 seconds at each change of rate (issue 115).
    more = {"rate": rate} if rate else {}
    entry, _ = rendered("airspy", ["all"], one_rate=True, **more)
    assert len(entry["profiles"]) > 10
    assert {p["samp_rate"] for p in entry["profiles"].values()} == {want}
    entry, _ = rendered("airspy", ["all"], **more)
    assert len({p["samp_rate"] for p in entry["profiles"].values()}) == (1 if want == 2.5e6 else 2)


def test_one_purpose_bands_open_with_their_decoder_on():
    got = {p: ow.CATALOGUE[p].start_mod for p in ("aprs", "adsb", "dab", "acars")}
    assert got == {"aprs": "packet", "adsb": "adsb", "dab": "dab", "acars": "acars"}
    assert not any("pick" in p.name for p in ow.CATALOGUE.values())


def test_render_options_antenna_ppm_and_hackrf():
    st, spec = station(
        {"driver": "hackrf"}, {"antenna": "TX/RX", "ppm": "3", "bias_tee": "no"}, **owrx(["70cm"])
    )
    entry, _ = ow.render_device(st, spec, Device("hackrf", "457863"), ow.BridgeConfig())
    assert entry["type"] == "hackrf" and entry["device"] == "serial=457863"
    assert entry["antenna"] == "TX/RX" and entry["bias_tee"] is False
    assert "ppm" not in entry and entry["profiles"]["70cm"]["lfo_offset"] < 0


def test_render_without_plugged_device_uses_match_and_warns_without_serial():
    st, spec = station({"driver": "rtlsdr", "serial": "77"}, **owrx(["2m"]))
    entry, warnings = ow.render_device(st, spec, None, ow.BridgeConfig())
    assert entry["device"] == "77" and warnings == []
    st, spec = station({"driver": "airspy"}, **owrx(["2m"]))
    entry, warnings = ow.render_device(st, spec, None, ow.BridgeConfig())
    assert "device" not in entry
    assert "no serial" in warnings[0]


def test_render_unknown_driver_and_profile():
    st, spec = station({"driver": "rtlsdr"}, **owrx(["2m"]))
    with pytest.raises(ow.RenderError, match="no OpenWebRX\\+ type"):
        ow.render_device(st, spec, Device("weird", "1"), ow.BridgeConfig())
    st, spec = station({"driver": "rtlsdr"}, **owrx(["no-such-band"]))
    with pytest.raises(ow.RenderError, match="unknown profile 'no-such-band'"):
        ow.render_device(st, spec, RTL, ow.BridgeConfig())


def test_render_custom_profile_extra_keys_and_window_warning():
    bridge = ow.parse_section(
        {
            "profiles": {
                "odd": {
                    "center": "145M",
                    "rate": "1M",
                    "start_freq": "146M",
                    "start_mod": "nfm",
                    "waterfall_levels": {"min": -90, "max": -20},
                }
            }
        }
    )
    st, spec = station({"driver": "rtlsdr"}, **owrx(["odd"]))
    entry, warnings = ow.render_device(st, spec, RTL, bridge)
    assert entry["profiles"]["odd"]["waterfall_levels"] == {"min": -90, "max": -20}
    assert "outside" in warnings[0]


def test_render_collects_errors_and_keeps_good_devices():
    conf = cfg.parse(
        {
            "devices": {
                "rtl": {"match": {"driver": "rtlsdr", "serial": "1"}},
                "air": {"match": {"driver": "airspy"}},
            },
            "stations": {
                "a": {"device": "rtl", **owrx(["2m"])},
                "b": {"device": "air", **owrx(["40m"])},
            },
        }
    )
    assigned = [(conf.stations[n], conf.devices[d], None) for n, d in (("a", "rtl"), ("b", "air"))]
    sdrs, errors, _ = ow.render(assigned, ow.BridgeConfig())
    assert list(sdrs) == ["sdrbox-rtl"]
    assert len(errors) == 1 and "SpyVerter" in errors[0]


# -- merging and writing ------------------------------------------------------

USER_FILE = {
    "version": 8,
    "receiver_name": "HB9GUS",
    "sdrs": {
        "my-rtl": {"name": "Mine", "type": "rtl_sdr", "profiles": {}},
        "sdrbox-old": {"name": "stale", "type": "airspy", "profiles": {}},
    },
}


def test_merge_keeps_everything_not_owned():
    merged = ow.merge(USER_FILE, {"sdrbox-air": {"name": "new"}})
    assert merged["receiver_name"] == "HB9GUS"
    assert list(merged["sdrs"]) == ["my-rtl", "sdrbox-air"]
    assert USER_FILE["sdrs"]["sdrbox-old"]["name"] == "stale"  # input not modified


def test_merge_new_file_gets_version():
    assert ow.merge({}, {}) == {"version": 8, "sdrs": {}}
    assert ow.merge({"sdrs": "junk"}, {"sdrbox-x": {}})["sdrs"] == {"sdrbox-x": {}}


def test_read_settings(tmp_path):
    assert ow.read_settings(tmp_path / "none.json") == {}
    bad = tmp_path / "bad.json"
    bad.write_text("{nope")
    with pytest.raises(ow.RenderError, match="not valid JSON"):
        ow.read_settings(bad)
    bad.write_text("[1]")
    with pytest.raises(ow.RenderError, match="JSON object"):
        ow.read_settings(bad)


def test_write_settings_atomic_with_one_backup(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(USER_FILE))
    os.chmod(path, 0o640)
    first = ow.merge(USER_FILE, {"sdrbox-a": {"name": "a"}})
    assert ow.write_settings(path, first) is True
    backup = tmp_path / "settings.json.sdrbox-orig"
    assert json.loads(backup.read_text()) == USER_FILE
    assert json.loads(path.read_text()) == first
    assert path.stat().st_mode & 0o777 == 0o640
    assert ow.write_settings(path, first) is False  # unchanged: no write
    second = ow.merge(first, {})
    assert ow.write_settings(path, second) is True
    assert json.loads(backup.read_text()) == USER_FILE  # backup is of the original only
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.json", backup.name]


def test_write_settings_new_file_and_missing_folder(tmp_path):
    path = tmp_path / "settings.json"
    assert ow.write_settings(path, {"sdrs": {}}) is True
    assert not (tmp_path / "settings.json.sdrbox-orig").exists()
    with pytest.raises(ow.RenderError, match="does not exist"):
        ow.write_settings(tmp_path / "nope" / "settings.json", {})


def test_write_settings_cleans_up_on_failure(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"

    def boom(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(ow.os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        ow.write_settings(path, {"sdrs": {}})
    assert list(tmp_path.iterdir()) == []


# -- the bridge with a running manager ----------------------------------------


class FakeRunner:
    def __init__(self, returncode=0, raises=None):
        self.calls = []
        self.returncode = returncode
        self.raises = raises

    def __call__(self, argv, timeout):
        self.calls.append(argv)
        if self.raises:
            raise self.raises
        return self.returncode, "Error: no such container"


class FakeClient:
    """Stands in for a running OpenWebRX+: listener count and live removal."""

    def __init__(self, settings, users=None, can_remove=False, ok=True):
        self.settings = settings
        self.users = users
        self.can_remove = can_remove
        self.ok = ok
        self.removed = []

    def listeners(self):
        return self.users

    def remove(self, ids, *, current=None):
        self.removed.append(list(ids))
        if not self.ok:
            return False, "OpenWebRX+ refused the login"
        # OpenWebRX+ drops the source in memory and saves the whole file itself.
        data = json.loads(self.settings.read_text())
        for dev in ids:
            data["sdrs"].pop(dev, None)
        self.settings.write_text(json.dumps(data, indent=4))
        return True, "removed live: " + ", ".join(ids)


@pytest.fixture
def setup(example_config_path, tmp_path):
    conf = cfg.load(example_config_path)
    manager = Manager(conf, SimulatedBackend(DEMO_DEVICES), Settings(demo=True))
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps(USER_FILE))
    runner = FakeRunner()
    bridge = ow.Bridge(
        conf,
        manager,
        ow.BridgeConfig(settings=settings, debounce=0.05, profiles=ow.CATALOGUE),
        runner=runner,
        client=FakeClient(settings),
    )
    bridge.attach(manager)
    bridge.start()
    yield manager, bridge, runner, settings
    bridge.stop()
    manager.shutdown()


def sdrs(path):
    return json.loads(path.read_text())["sdrs"]


def test_bridge_writes_on_start_and_stop(setup):
    manager, bridge, runner, settings = setup
    manager.start_station("wide")
    assert wait_for(lambda: runner.calls and not bridge.pending)
    assert runner.calls == [["docker", "restart", "openwebrx"]]
    got = sdrs(settings)
    assert set(got) == {"my-rtl", "sdrbox-airspy"}  # the stale sdrbox entry is gone
    # No upconverter declared: no HF, no LO, only what 24 MHz-1.8 GHz reaches.
    airspy = got["sdrbox-airspy"]
    assert "lfo_offset" not in airspy
    assert "40m" not in airspy["profiles"] and "fm" in airspy["profiles"]
    st = bridge.status()
    assert [(d["device"], d["station"]) for d in st["devices"]] == [("airspy", "wide")]
    assert st["devices"][0]["profiles"][:5] == ["12m", "11m", "cb", "10m", "6m"]
    assert st["last_restart"]["ok"] is True and st["errors"] == []
    manager.stop_station("wide")
    assert wait_for(lambda: len(runner.calls) == 2)
    assert set(sdrs(settings)) == {"my-rtl"}


def test_bridge_debounces_bursts(setup):
    manager, bridge, runner, settings = setup
    manager.start_station("wide")
    manager.start_station("vhf-uhf")
    manager.start_station("airband")
    assert wait_for(lambda: runner.calls and not bridge.pending)
    time.sleep(0.2)  # a second sync would show up here
    assert len(runner.calls) == 1 and bridge.syncs == 1
    assert set(sdrs(settings)) == {"my-rtl", "sdrbox-airspy", "sdrbox-bladerf", "sdrbox-nesdr"}


def test_bridge_ignores_other_stations(setup):
    manager, bridge, _runner, _ = setup
    bridge.sync()  # finish initial reconciliation
    manager.start_station("adsb")
    assert not bridge.pending
    manager.start_station("airband")
    assert bridge.pending


def test_bridge_no_restart_when_nothing_changed(setup):
    manager, bridge, runner, _ = setup
    manager.start_station("wide")
    assert wait_for(lambda: runner.calls and not bridge.pending)
    result = bridge.sync()
    assert not result.get("busy") and result["changed"] is False and len(runner.calls) == 1


def test_bridge_restart_failure_is_reported(setup):
    manager, bridge, runner, _ = setup
    runner.returncode = 1
    manager.start_station("wide")
    assert wait_for(lambda: bridge.last_restart is not None)
    assert bridge.last_restart["ok"] is False
    assert "no such container" in bridge.last_restart["detail"]
    assert any("restart failed" in m["data"].get("error", "") for m in manager.feed)


def test_bridge_restart_command_missing(setup):
    manager, bridge, runner, _ = setup
    runner.raises = FileNotFoundError("docker")
    bridge.sync()
    manager.start_station("wide")
    bridge.sync()
    assert bridge.last_restart["ok"] is False and "docker" in bridge.last_restart["detail"]


def test_restart_runner_bounds_flood_timeout_and_invalid_utf8():
    code, detail = ow.run_restart(
        py(f"import os; os.write(1, b'x' * {ow.RESTART_STDOUT_LIMIT + 1})"), 5
    )
    assert code == 125 and "exceeded" in detail
    assert len(detail.encode()) <= ow.RESTART_DETAIL_LIMIT

    code, detail = ow.run_restart(py("import time; time.sleep(60)"), 0.05)
    assert code == 124 and "second limit" in detail

    code, detail = ow.run_restart(
        py("import os,sys; os.write(2, b'bad-\\xff-line\\n'); sys.exit(3)"), 5
    )
    assert code == 3 and "bad-\ufffd-line" in detail


def test_bridge_without_restart_command(setup):
    manager, bridge, runner, settings = setup
    bridge.bridge = ow.BridgeConfig(settings=settings, restart=None, debounce=0.05)
    manager.start_station("wide")
    bridge.sync()
    assert runner.calls == []
    assert bridge.last_restart["detail"] == "no restart command"


def test_bridge_refuses_to_overwrite_broken_settings(setup):
    manager, bridge, runner, settings = setup
    settings.write_text("{broken")
    manager.start_station("wide")
    result = bridge.sync()
    assert result["changed"] is False and runner.calls == []
    assert "not valid JSON" in result["errors"][0]
    assert settings.read_text() == "{broken"
    assert any("not valid JSON" in m["data"].get("error", "") for m in manager.feed)


def test_bridge_render_errors_reach_status_and_feed(example_config_path, tmp_path):
    conf = cfg.parse(
        {
            "devices": {"air": {"match": {"driver": "airspy"}}},
            "stations": {"hf": {"device": "air", **owrx(["40m"])}},  # no SpyVerter declared
        }
    )
    manager = Manager(conf, SimulatedBackend(DEMO_DEVICES), Settings(demo=True))
    bridge = ow.Bridge(
        conf,
        manager,
        ow.BridgeConfig(settings=tmp_path / "s.json"),
        runner=FakeRunner(),
        client=FakeClient(tmp_path / "s.json"),
    )
    manager.start_station("hf")
    result = bridge.sync()
    assert "SpyVerter" in result["errors"][0]
    assert manager.feed[-1]["station"] == "openwebrx"
    manager.shutdown()


def test_bridge_waits_for_all_autostart_assignments(example_config_path, tmp_path):
    conf = cfg.load(example_config_path)
    manager = Manager(conf, SimulatedBackend(DEMO_DEVICES), Settings(demo=True))
    settings = tmp_path / "settings.json"
    runner = FakeRunner()
    bridge = ow.Bridge(
        conf, manager, ow.BridgeConfig(settings=settings, debounce=0), runner, FakeClient(settings)
    )
    bridge.attach(manager)
    try:
        manager.start_station("wide")
        assert not bridge.pending and not settings.exists()
        manager.start_station("vhf-uhf")
        bridge.start()
        assert wait_for(lambda: bridge.last_restart is not None)
        assert len(runner.calls) == 1
        assert set(sdrs(settings)) == {"sdrbox-airspy", "sdrbox-bladerf"}
    finally:
        bridge.stop()
        manager.shutdown()


def test_bridge_repairs_lost_request_but_keeps_web_edits(setup, monkeypatch):
    manager, bridge, runner, settings = setup
    request = settings.with_name("restart")
    bridge.bridge = replace(
        bridge.bridge, restart=ow.RESTART_REQUEST, request_file=request, debounce=30
    )
    restart = bridge._restart

    def restart_with_admin_save():
        restart()
        if bridge.syncs == 1:
            # Simulate a consumed request and an admin save before verification
            # is armed. A slow runner must not race the verification timer.
            assert request.exists()
            request.unlink()
            settings.write_text(json.dumps({**USER_FILE, "receiver_name": "new name"}))

    monkeypatch.setattr(bridge, "_restart", restart_with_admin_save)
    monkeypatch.setattr(ow, "VERIFY_DELAY", 0.02)
    manager.start_station("wide")
    assert bridge.sync()["changed"]
    assert wait_for(lambda: bridge.syncs >= 3 and not bridge.status()["verifying"])
    assert request.exists()
    assert not runner.calls
    assert bridge.syncs == 3  # write, repair, read-only check
    assert json.loads(settings.read_text())["receiver_name"] == "new name"
    assert set(sdrs(settings)) == {"my-rtl", "sdrbox-airspy"}
    assert not bridge.errors


def test_bridge_abandons_repeated_overwrites_after_one_repair(setup, monkeypatch):
    manager, bridge, runner, settings = setup
    monkeypatch.setattr(ow, "VERIFY_DELAY", 0.02)

    def competing_save(*args):
        settings.write_text(json.dumps(USER_FILE))
        return runner(*args)

    bridge.runner = competing_save
    manager.start_station("wide")
    assert wait_for(lambda: bridge.errors and not bridge.status()["verifying"])
    assert "Sync now" in bridge.errors[0]
    assert bridge.syncs == 3 and len(runner.calls) == 2
    assert json.loads(settings.read_text()) == USER_FILE
    assert "Sync now" in manager.feed[-1]["data"]["error"]


def test_bridge_remerges_concurrent_edit_before_replace(setup, monkeypatch):
    manager, bridge, runner, settings = setup
    fsync = os.fsync
    writes = []

    def save(fd):
        fsync(fd)
        writes.append(True)
        if len(writes) == 1:
            settings.write_text(json.dumps({**USER_FILE, "new_setting": True}))

    monkeypatch.setattr(ow.os, "fsync", save)
    manager.start_station("wide")
    bridge.sync()
    assert len(writes) == 2 and len(runner.calls) == 1
    assert json.loads(settings.read_text())["new_setting"] is True
    assert set(sdrs(settings)) == {"my-rtl", "sdrbox-airspy"}
    assert not list(settings.parent.glob(".settings.json.*"))


def test_bridge_ignores_formatting_and_unrelated_edits(setup, monkeypatch):
    manager, bridge, runner, settings = setup
    monkeypatch.setattr(ow, "VERIFY_DELAY", 0.1)
    manager.start_station("wide")
    bridge.sync()
    current = json.loads(settings.read_text())
    current["receiver_name"] = "Admin"
    web_json = json.dumps(current)
    settings.write_text(web_json)
    assert wait_for(lambda: not bridge.status()["verifying"])
    assert len(runner.calls) == 1 and settings.read_text() == web_json


def test_bridge_new_assignment_during_restart_supersedes_the_old_check(setup, monkeypatch):
    manager, bridge, runner, settings = setup
    monkeypatch.setattr(ow, "VERIFY_DELAY", 0.03)

    def switch(*args):
        result = runner(*args)
        if len(runner.calls) == 1:
            assert bridge.sync()["busy"]
            manager.stop_station("wide")
            manager.start_station("vhf-uhf")
        return result

    bridge.runner = switch
    manager.start_station("wide")
    assert wait_for(lambda: len(runner.calls) == 2 and not bridge.pending)
    assert wait_for(lambda: not bridge.status()["verifying"])
    assert len(runner.calls) == 2 and bridge.syncs == 3
    assert set(sdrs(settings)) == {"my-rtl", "sdrbox-bladerf"}


def test_bridge_reloads_current_station_profiles(setup):
    manager, bridge, runner, settings = setup
    manager.start_station("wide")
    bridge.sync()
    stations = dict(manager.config.stations)
    stations["wide"] = replace(stations["wide"], profiles=["fm"])
    manager.reload(replace(manager.config, stations=stations))
    assert wait_for(lambda: len(runner.calls) == 2 and not bridge.pending)
    assert list(sdrs(settings)["sdrbox-airspy"]["profiles"]) == ["fm"]


def test_bridge_reloads_profile_catalogue_without_changing_service_options(setup):
    manager, bridge, runner, settings = setup
    manager.start_station("wide")
    bridge.sync()
    stations = dict(manager.config.stations)
    stations["wide"] = replace(stations["wide"], profiles=["local"])
    sections = {
        "openwebrx": {
            "settings": str(settings.with_name("ignored.json")),
            "restart": "",
            "debounce": 30,
            "profiles": {
                "local": {
                    "center": "145M",
                    "rate": "2.5M",
                    "start_freq": "145M",
                    "start_mod": "nfm",
                }
            },
        }
    }
    manager.reload(replace(manager.config, stations=stations, sections=sections))
    assert wait_for(lambda: not bridge.pending)
    assert bridge.bridge.settings == settings and bridge.bridge.debounce == 0.05
    assert len(runner.calls) == 2 and not bridge.errors
    assert list(sdrs(settings)["sdrbox-airspy"]["profiles"]) == ["local"]


def test_bridge_noop_reload_preserves_verification_and_confirmation(setup, monkeypatch):
    manager, bridge, runner, settings = setup
    monkeypatch.setattr(ow, "VERIFY_DELAY", 1.0)
    bridge.bridge = replace(
        ow.section_for(manager.config),
        settings=settings,
        restart=ow.RESTART_REQUEST,
        debounce=0.01,
        request_file=settings.with_name("request"),
    )
    manager.start_station("wide")
    bridge.sync()
    request = bridge.bridge.request_file
    assert request.exists()
    for revision in (1, 2):
        request.unlink()
        manager.reload(manager.config)
        assert wait_for(lambda: not bridge.pending)
        assert bridge.status()["verifying"]
        assert not request.exists()
        settings.write_text(json.dumps({**USER_FILE, "other": revision}))
        if revision == 1:
            assert wait_for(lambda: request.exists() and "sdrbox-airspy" in sdrs(settings))
            assert json.loads(settings.read_text())["other"] == 1
    assert wait_for(lambda: not bridge.status()["verifying"])
    assert not request.exists() and not runner.calls
    assert "Sync now" in bridge.errors[0]


def test_noop_reload_during_verification_keeps_the_check(setup, monkeypatch):
    manager, bridge, runner, _settings = setup
    monkeypatch.setattr(ow, "VERIFY_DELAY", 0.05)
    assigned = bridge.assigned
    checks = []

    def snapshot():
        result = assigned()
        if bridge._timers.get("check") is threading.current_thread():
            checks.append(result)
            if len(checks) == 1:
                manager.reload(manager.config)
        return result

    monkeypatch.setattr(bridge, "assigned", snapshot)
    # Cleanup of the stale entry triggers verification. Starting a station
    # here would also change its regional profiles on reload.
    _settled(bridge, runner, 1)
    assert wait_for(lambda: not bridge.pending and not bridge.status()["verifying"])
    assert len(checks) == 2 and len(runner.calls) == 1


def test_bridge_stop_during_snapshot_never_publishes_empty_assignment(setup, monkeypatch):
    manager, bridge, runner, settings = setup
    started = threading.Event()
    resume = threading.Event()
    assigned = bridge.assigned

    def snapshot():
        started.set()
        resume.wait(3)
        return assigned()

    monkeypatch.setattr(bridge, "assigned", snapshot)
    manager.start_station("wide")
    assert started.wait(2)
    bridge.stop()
    manager.stop_station("wide")
    resume.set()
    assert wait_for(lambda: not bridge._sync_lock.locked())
    assert json.loads(settings.read_text()) == USER_FILE
    assert not runner.calls


def test_bridge_bounds_repeated_concurrent_writes(setup, monkeypatch):
    manager, bridge, runner, settings = setup
    writes = []

    def competing_save(fd):
        writes.append(fd)
        settings.write_text(json.dumps({**USER_FILE, "revision": len(writes)}))

    monkeypatch.setattr(ow.os, "fsync", competing_save)
    manager.start_station("wide")
    result = bridge.sync()
    assert "changed while merging" in result["errors"][0]
    assert not runner.calls and not result["changed"]
    assert json.loads(settings.read_text())["revision"] == 2
    assert not list(settings.parent.glob(".settings.json.*"))


def test_bridge_cancel_verification_and_ignore_late_events(setup):
    manager, bridge, runner, settings = setup
    manager.start_station("wide")
    bridge.sync()
    assert bridge.status()["verifying"]
    bridge.stop()
    manager.stop_station("wide")
    assert not bridge.pending and not bridge.status()["verifying"]
    assert len(runner.calls) == 1 and "sdrbox-airspy" in sdrs(settings)


def test_bridge_settings_budget(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(ow, "MAX_SETTINGS_BYTES", 8)
    path.write_text("{}      ")
    assert ow.read_settings(path) == {}
    with pytest.raises(ow.RenderError, match="exceed"):
        ow.write_settings(path, {"sdrs": {}})
    assert path.read_text() == "{}      "
    path.write_text("{}       ")
    with pytest.raises(ow.RenderError, match="exceed"):
        ow.read_settings(path)


def test_bridge_start_reconciles_and_stop_cancels(setup):
    _manager, bridge, _runner, settings = setup
    bridge.start()
    assert bridge.pending
    assert wait_for(lambda: not bridge.pending)
    assert set(sdrs(settings)) == {"my-rtl"}  # left-over sdrbox entry cleaned up
    bridge.schedule()
    bridge.stop()
    assert not bridge.pending


# -- feature hooks, API, dashboard --------------------------------------------


def serve_args(*argv):
    p = argparse.ArgumentParser()
    ow.add_serve_args(p)
    return p.parse_args(list(argv))


def test_registered_as_feature():
    assert "sdrbox.openwebrx" in extensions.FEATURES


def test_make_extension(example_config_path, tmp_path):
    conf = cfg.load(example_config_path)
    manager = Manager(conf, SimulatedBackend(DEMO_DEVICES), Settings(demo=True))
    ext = ow.make_extension(
        serve_args("--openwebrx-settings", str(tmp_path / "x.json")), conf, manager
    )
    assert isinstance(ext, ow.Bridge)
    assert ext.bridge.settings == tmp_path / "x.json"
    assert ow.make_extension(serve_args("--no-openwebrx-bridge"), conf, manager) is None
    plain = cfg.parse({"devices": {"d": {"match": {"driver": "rtlsdr"}}}, "stations": {}})
    assert ow.make_extension(serve_args(), plain, manager) is None
    with_section = cfg.parse({"devices": {}, "stations": {}, "openwebrx": {"restart": ""}})
    ext = ow.make_extension(serve_args(), with_section, manager)
    assert ext is not None and ext.bridge.restart is None


def test_api_and_panel(setup):
    manager, bridge, _runner, settings = setup
    app = create_app(manager, autostart=False, health_interval=3600, extensions=[bridge])
    with TestClient(app, headers={"X-Sdrbox": "1"}) as client:
        status = client.get("/api/status").json()
        assert "/static/openwebrx.js" in status["panels"]
        assert status["openwebrx"]["settings"] == str(settings)
        assert client.post("/api/stations/wide/start").status_code == 200
        preview = client.get("/api/openwebrx/render").json()
        assert list(preview["sdrs"]) == ["sdrbox-airspy"]
        with bridge._sync_lock:
            busy = client.post("/api/openwebrx/sync")
        assert busy.status_code == 409 and "in progress" in busy.json()["detail"]
        result = client.post("/api/openwebrx/sync").json()
        assert result["devices"][0]["station"] == "wide"
        js = client.get("/static/openwebrx.js")
        assert js.status_code == 200 and "panels-side" in js.text


# -- CLI ----------------------------------------------------------------------


def run(*argv):
    out = io.StringIO()
    code = main(list(argv), out=out)
    return code, out.getvalue()


def test_cli_render_autostart_stations(example_config_path):
    code, text = run(
        "--config", str(example_config_path), "--simulate", "demo", "openwebrx", "render"
    )
    assert code == 0
    got = json.loads(text)["sdrs"]
    assert set(got) == {"sdrbox-airspy", "sdrbox-bladerf"}
    assert got["sdrbox-bladerf"]["device"] == "serial=b7f3b2c9a1d0e8f6"
    assert "2m" not in got["sdrbox-bladerf"]["profiles"]


def test_cli_render_station_and_merged(example_config_path, tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps(USER_FILE))
    code, text = run(
        "--config",
        str(example_config_path),
        "--simulate",
        "demo",
        "openwebrx",
        "render",
        "--station",
        "airband",
        "--merged",
        "--openwebrx-settings",
        str(settings),
    )
    assert code == 0
    doc = json.loads(text)
    assert doc["receiver_name"] == "HB9GUS"
    assert set(doc["sdrs"]) == {"my-rtl", "sdrbox-nesdr"}
    assert json.loads(settings.read_text()) == USER_FILE  # dry run: nothing written


def test_cli_render_errors(example_config_path, tmp_path, capsys):
    base = ["--config", str(example_config_path), "--simulate", "demo", "openwebrx", "render"]
    code, text = run(*base, "--station", "adsb")
    assert code == 2 and "not an openwebrx station" in text
    bad = tmp_path / "s.json"
    bad.write_text("{")
    code, text = run(*base, "--merged", "--openwebrx-settings", str(bad))
    assert code == 2 and "not valid JSON" in text
    conf = tmp_path / "st.yaml"
    conf.write_text(
        "devices: {air: {match: {driver: airspy}}}\n"
        "stations: {hf: {device: air, run: openwebrx, profiles: [40m, 99m]}}\n"
    )
    code, text = run("--config", str(conf), "openwebrx", "render")
    assert code == 1 and json.loads(text) == {"sdrs": {}}
    assert "error:" in capsys.readouterr().err
    code, text = run("--config", str(tmp_path / "missing.yaml"), "openwebrx", "render")
    assert code == 2


def test_cli_render_without_soapy_uses_stations_file(example_config_path, monkeypatch):
    import sdrbox.inventory as inv

    def no_soapy():
        raise ImportError("SoapySDR")

    monkeypatch.setattr(inv, "SoapyBackend", no_soapy)
    code, text = run("--config", str(example_config_path), "openwebrx", "render")
    got = json.loads(text)["sdrs"]
    assert code == 0
    assert "device" not in got["sdrbox-airspy"]  # serial unknown without the hardware


# -- restart: request (sdrbox-openwebrx-restart.path) -------------------------


def test_section_restart_request():
    assert ow.parse_section({"restart": "request"}).restart == ow.RESTART_REQUEST


def test_default_restart_follows_the_installed_unit(monkeypatch, tmp_path):
    unit = tmp_path / "sdrbox-openwebrx-restart.path"
    monkeypatch.setattr(ow, "REQUEST_UNIT", unit)
    assert ow.parse_section(None).restart == ow.DOCKER_RESTART
    unit.write_text("[Path]\n")
    assert ow.parse_section(None).restart == ow.RESTART_REQUEST
    assert ow.parse_section({"settings": "/x/settings.json"}).restart == ow.RESTART_REQUEST


def test_bridge_restart_request_writes_the_file(example_config_path, tmp_path):
    conf = cfg.load(example_config_path)
    manager = Manager(conf, SimulatedBackend(DEMO_DEVICES), Settings(demo=True))
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps(USER_FILE))
    request = tmp_path / "openwebrx-restart"
    runner = FakeRunner()
    bridge = ow.Bridge(
        conf,
        manager,
        ow.BridgeConfig(
            settings=settings,
            restart=ow.RESTART_REQUEST,
            request_file=request,
            debounce=0.05,
            profiles=ow.CATALOGUE,
        ),
        runner=runner,
        client=FakeClient(settings),
    )
    try:
        manager.start_station("wide")
        bridge.sync()
        assert request.exists() and runner.calls == []
        assert bridge.last_restart["ok"] is True
        bad = ow.BridgeConfig(
            settings=settings, restart=ow.RESTART_REQUEST, request_file=tmp_path / "missing" / "x"
        )
        bridge.bridge = bad
        bridge._restart()
        assert bridge.last_restart["ok"] is False
        assert any("cannot request" in m["data"].get("error", "") for m in manager.feed)
    finally:
        bridge.stop()
        manager.shutdown()


def test_bridge_without_openwebrx_folder_and_no_devices_is_quiet(example_config_path, tmp_path):
    conf = cfg.load(example_config_path)
    manager = Manager(conf, SimulatedBackend(DEMO_DEVICES), Settings(demo=True))
    settings = tmp_path / "absent" / "settings.json"
    bridge = ow.Bridge(
        conf,
        manager,
        ow.BridgeConfig(settings=settings, debounce=0.05, profiles=ow.CATALOGUE),
        runner=FakeRunner(),
        client=FakeClient(settings),
    )
    try:
        st = bridge.sync()
        assert st["errors"] == [] and any("not set up" in w for w in st["warnings"])
        manager.start_station("wide")  # now there is a device to give: a real error
        st = bridge.sync()
        assert any("does not exist" in e for e in st["errors"])
    finally:
        bridge.stop()
        manager.shutdown()


def test_bridge_permission_error_says_how_to_fix(setup, monkeypatch):
    manager, bridge, _runner, _settings = setup

    def denied(*_a, **_k):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(ow, "write_settings", denied)
    manager.start_station("wide")
    st = bridge.sync()
    assert any("chmod 2775" in e for e in st["errors"])


# -- fewer restarts (issue 116) ----------------------------------------------


def test_section_hold_url_and_login(tmp_path, monkeypatch):
    monkeypatch.setattr(ow, "DEFAULT_LOGIN_FILE", tmp_path / "absent")
    b = ow.parse_section(None)
    assert (b.url, b.hold, b.login_user) == ("http://127.0.0.1:8073", 600.0, None)
    b = ow.parse_section(
        {
            "url": "http://[::1]:8074/",
            "hold": "90s",
            "login": {"user": "sdrbox", "password_file": "/etc/sdrbox/openwebrx-login"},
        }
    )
    assert b.url == "http://[::1]:8074" and b.hold == 90.0
    assert (b.login_user, b.login_password_file) == (
        "sdrbox",
        Path("/etc/sdrbox/openwebrx-login"),
    )
    for off in (0, "0", False, "", "off"):
        assert ow.parse_section({"hold": off}).hold == 0
    assert ow.parse_section({"login": False}).login_user is None


def test_section_uses_the_installers_login_file(tmp_path, monkeypatch):
    secret = tmp_path / "openwebrx-login"
    monkeypatch.setattr(ow, "DEFAULT_LOGIN_FILE", secret)
    assert ow.parse_section(None).login_user is None
    secret.write_text("pw\n")
    for raw in (None, {}):
        b = ow.parse_section(raw)
        assert (b.login_user, b.login_password_file) == ("sdrbox", secret)
    assert ow.parse_section({"login": False}).login_password_file is None
    assert ow.parse_section({"hold": 30}).hold == 30
    assert ow.parse_section({"url": ow.DEFAULT_URL + "/"}).login_password_file == secret
    for url in ("http://127.0.0.1:8074", "https://[::1]:8073"):
        assert ow.parse_section({"url": url}).login_password_file is None


@pytest.mark.parametrize(
    "raw,msg",
    [
        ({"url": "owrx.lan:8073"}, "local HTTP"),
        ({"hold": "soon"}, "hold"),
        ({"hold": -5}, "hold"),
        ({"login": "sdrbox"}, "login must be"),
        ({"login": {"user": "sdrbox"}}, "needs both"),
        ({"login": {"user": "x", "password_file": "/p", "password": "y"}}, "login must be"),
    ],
)
def test_section_hold_and_login_errors(raw, msg):
    with pytest.raises(cfg.ConfigError, match=msg):
        ow.parse_section(raw)


@pytest.mark.parametrize(
    "url",
    [
        "http://owrx.lan:8073",
        "https://192.0.2.2",
        "http://127.0.0.1:65536",
        "http://[::1]:0",
        "http://user:pw@127.0.0.1",
        "http://127.0.0.1/path",
        "http://127.0.0.1?settings",
        "http://localhost:8073",
    ],
)
def test_bridge_keeps_logins_and_metrics_on_loopback(url):
    with pytest.raises(cfg.ConfigError, match="local HTTP"):
        ow.parse_section({"url": url, "login": {"user": "x", "password_file": "/p"}})
    with pytest.raises(cfg.ConfigError, match="local HTTP"):
        ow.OwrxClient(ow.BridgeConfig(url=url))


def test_owrx_rejects_unsafe_passwords_locally(tmp_path, monkeypatch):
    secret = tmp_path / "login"
    client = ow.OwrxClient(ow.BridgeConfig(login_user="sdrbox", login_password_file=secret))
    monkeypatch.setattr(client, "_open", lambda *a, **kw: pytest.fail("unexpected HTTP call"))
    secret.write_text("secret")
    secret.chmod(0o644)
    assert "private regular file" in client.remove(["sdrbox-radio"])[1]
    secret.chmod(0o600)
    for data in (b"", b"  ", b"x" * (ow.MAX_LOGIN_BYTES + 1), b"\xff"):
        secret.write_bytes(data)
        assert not client.remove(["sdrbox-radio"])[0]
    secret.unlink()
    secret.symlink_to(tmp_path / "elsewhere")
    assert not client.remove(["sdrbox-radio"])[0]


def test_owrx_failed_delete_attempts_logout_and_hides_location(tmp_path, monkeypatch):
    client = ow.OwrxClient(ow.BridgeConfig(login_user="sdrbox", login_password_file=tmp_path))
    requests = []

    def fake_open(path, deadline, cookie):
        requests.append(path)
        return 302, {"Location": "/login?ref=private"}, b""

    monkeypatch.setattr(client, "_login", lambda deadline: "owrx-session=good")
    monkeypatch.setattr(client, "_open", fake_open)
    ok, detail = client.remove(["sdrbox-radio"])
    assert not ok and "private" not in detail
    assert requests == ["/settings/deletesdr/sdrbox-radio", "/logout"]


def test_owrx_batch_has_one_deadline_and_no_extra_requests(tmp_path, monkeypatch):
    client = ow.OwrxClient(ow.BridgeConfig(login_user="sdrbox", login_password_file=tmp_path))
    requests = []

    def fake_login(deadline):
        requests.append(("/login", deadline))
        return "owrx-session=ok"

    def fake_open(path, deadline, cookie):
        requests.append((path, deadline))
        return 302, {"Location": "/settings"}, b""

    monkeypatch.setattr(client, "_login", fake_login)
    monkeypatch.setattr(client, "_open", fake_open)
    ids = [f"sdrbox-radio{n}" for n in range(ow.MAX_LIVE_REMOVALS)]
    assert not client.remove([*ids, "sdrbox-one-too-many"])[0]
    assert not client.remove(["x" * (ow.MAX_DEVICE_ID_CHARS + 1)])[0]
    assert not requests
    assert client.remove(ids)[0]
    assert len(requests) == len(ids) + 2
    assert len({deadline for _, deadline in requests}) == 1
    requests.clear()
    assert not client.remove(ids, current=lambda: len(requests) < 2)[0]
    assert [path for path, _ in requests] == [
        "/login",
        "/settings/deletesdr/sdrbox-radio0",
        "/logout",
    ]


def test_owrx_watchdog_interrupts_stalled_http_and_releases_socket(monkeypatch):
    interrupted, closed = threading.Event(), threading.Event()

    class StalledConnection:
        def __init__(self, host, port, timeout):
            self.sock = self

        def connect(self):
            pass

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            assert interrupted.wait(2)
            raise ow.http.client.RemoteDisconnected()

        def shutdown(self, how):
            interrupted.set()

        def close(self):
            closed.set()

    monkeypatch.setattr(ow.http.client, "HTTPConnection", StalledConnection)
    client = ow.OwrxClient(ow.BridgeConfig(), timeout=0.1)
    assert client.listeners() is None
    assert interrupted.is_set() and closed.is_set()


def test_leaving_only_lists_devices_that_must_go_now():
    current = {
        "sdrs": {
            "mine": {"type": "rtl_sdr"},
            "sdrbox-a": {"type": "airspy", "device": "serial=1", "profiles": {"2m": {}}},
            "sdrbox-b": {"type": "rtl_sdr", "device": "0002"},
            "sdrbox-c": {"type": "hackrf", "device": "serial=3"},
        }
    }
    owned = {
        "sdrbox-a": {"type": "airspy", "device": "serial=1", "profiles": {"fm": {}}},  # bands
        "sdrbox-b": {"type": "rtl_sdr", "device": "0009"},  # another stick
        "sdrbox-new": {"type": "airspy"},
    }
    assert ow.leaving(current, owned) == ["sdrbox-b", "sdrbox-c"]
    assert ow.leaving({}, owned) == []


def _settled(bridge, runner, calls):
    """The fixture's first sync (stale entry removal) has run and restarted."""
    bridge.sync()
    assert wait_for(lambda: len(runner.calls) >= calls and not bridge.pending)


def test_bridge_holds_an_added_device_while_listeners_are_connected(setup, monkeypatch):
    manager, bridge, runner, settings = setup
    monkeypatch.setattr(ow, "HOLD_POLL", 0.05)
    _settled(bridge, runner, 1)
    bridge.bridge = replace(bridge.bridge, hold=60)
    bridge.client.users = 2
    manager.start_station("wide")
    assert wait_for(lambda: bridge.held)
    time.sleep(0.2)
    assert len(runner.calls) == 1 and "sdrbox-airspy" not in sdrs(settings)
    held = bridge.status()["held"]
    assert held["listeners"] == 2 and held["until"] - held["since"] == 60
    bridge.client.users = 0  # the last listener left
    assert wait_for(lambda: len(runner.calls) == 2)
    assert "sdrbox-airspy" in sdrs(settings) and bridge.held is None


def test_unavailable_metrics_keep_a_known_listener_hold(setup, monkeypatch):
    manager, bridge, runner, settings = setup
    monkeypatch.setattr(ow, "HOLD_POLL", 0.05)
    _settled(bridge, runner, 1)
    bridge.client.users = 2
    manager.start_station("wide")
    assert wait_for(lambda: bridge.held)
    deadline = bridge.held["until"]
    bridge.client.users = None
    assert wait_for(lambda: (bridge.held or {}).get("stale") or len(runner.calls) > 1)
    assert len(runner.calls) == 1 and "sdrbox-airspy" not in sdrs(settings)
    assert bridge.held["listeners"] == 2 and bridge.held["until"] == deadline
    bridge.client.users = 1
    assert wait_for(lambda: (bridge.held or {}).get("listeners") == 1)
    assert not bridge.held["stale"] and bridge.held["until"] == deadline
    bridge.client.users = 0
    assert wait_for(lambda: len(runner.calls) == 2 and not bridge.pending)
    assert "sdrbox-airspy" in sdrs(settings) and bridge.held is None


def test_reloading_hold_duration_updates_deadline_during_lost_metrics(setup):
    manager, bridge, runner, _settings = setup
    _settled(bridge, runner, 1)
    bridge.client.users = 2
    manager.start_station("wide")
    assert wait_for(lambda: bridge.held)
    since = bridge.held["since"]
    bridge.client.users = None
    manager.reload(replace(manager.config, sections={"openwebrx": {"hold": "2m"}}))
    assert wait_for(lambda: (bridge.held or {}).get("stale"))
    assert bridge.status()["held"] == {
        "since": since,
        "until": since + 120,
        "listeners": 2,
        "stale": True,
    }
    assert len(runner.calls) == 1


@pytest.mark.parametrize("users", [0, 1])
def test_a_slow_metrics_poll_cannot_supersede_a_newer_assignment(setup, monkeypatch, users):
    manager, bridge, runner, settings = setup
    _settled(bridge, runner, 1)
    entered, resume = threading.Event(), threading.Event()

    def listeners():
        entered.set()
        resume.wait(3)
        return users

    monkeypatch.setattr(bridge.client, "listeners", listeners)
    try:
        manager.start_station("wide")
        assert entered.wait(2)
        manager.stop_station("wide")
    finally:
        resume.set()
    assert wait_for(lambda: not bridge.pending)
    assert len(runner.calls) == 1
    assert bridge.held is None and set(sdrs(settings)) == {"my-rtl"}


@pytest.mark.parametrize("station", ["wide", "vhf-uhf"], ids=["no-change", "leaving"])
def test_a_superseded_snapshot_cannot_cancel_a_listener_hold(setup, monkeypatch, station):
    manager, bridge, runner, settings = setup
    manager.start_station("vhf-uhf")
    _settled(bridge, runner, 1)
    bridge.client.users = 2
    manager.start_station("wide")
    assert wait_for(lambda: bridge.held)
    held = bridge.held.copy()
    original_merge = ow.merge

    def superseded_merge(current, owned):
        # The stopped station returns while the bridge compares the settings.
        monkeypatch.setattr(ow, "merge", original_merge)
        manager.start_station(station)
        return original_merge(current, owned)

    monkeypatch.setattr(ow, "merge", superseded_merge)
    bridge.client.users = None
    manager.stop_station(station)
    assert wait_for(lambda: (bridge.held or {}).get("stale") or len(runner.calls) > 1)
    assert bridge.held == {**held, "stale": True}
    assert [e["event"] for e in bridge.continuity()["events"][-2:]] == [
        "hold_started",
        "metrics_lost",
    ]
    assert len(runner.calls) == 1 and set(sdrs(settings)) == {"my-rtl", "sdrbox-bladerf"}


def test_bridge_trace_of_listener_preserving_station_change(setup, monkeypatch):
    manager, bridge, runner, settings = setup
    _settled(bridge, runner, 1)
    monkeypatch.setattr(ow, "HOLD_POLL", 0.05)
    bridge.client.can_remove = True
    manager.start_station("wide")
    manager.start_station("vhf-uhf")
    bridge.sync()
    assert wait_for(lambda: not bridge.pending)
    before = len(runner.calls)
    first = bridge.continuity()["events"][-1]["sequence"]
    bridge.client.users = 1
    manager.stop_station("wide")
    assert wait_for(lambda: bridge.last_live and not bridge.pending)
    assert set(sdrs(settings)) == {"my-rtl", "sdrbox-bladerf"}
    assert bridge.client.removed == [["sdrbox-airspy"]]
    manager.start_station("wide")
    assert wait_for(lambda: bridge.held)
    assert len(runner.calls) == before
    bridge.client.users = 0
    assert wait_for(lambda: len(runner.calls) > before and not bridge.pending)
    assert len(runner.calls) == before + 1
    trace = [e for e in bridge.continuity()["events"] if e["sequence"] > first]
    assert [e["event"] for e in trace] == [
        "live_request_ok",
        "hold_started",
        "listeners_left",
        "restart_command_ok",
    ]
    assert trace[1]["listeners"] == 1


def test_lost_metrics_do_not_extend_a_hold_or_claim_a_restart(setup, monkeypatch):
    manager, bridge, runner, settings = setup
    _settled(bridge, runner, 1)
    monkeypatch.setattr(ow, "HOLD_POLL", 0.05)
    bridge.bridge = replace(
        bridge.bridge, restart=ow.RESTART_REQUEST, request_file=settings.with_name("request")
    )
    bridge.client.users = 1
    manager.start_station("wide")
    assert wait_for(lambda: bridge.held)
    bridge.client.users = None
    assert wait_for(lambda: (bridge.held or {}).get("stale"))
    bridge._hold_started -= bridge.bridge.hold + 1
    assert wait_for(lambda: bridge.bridge.request_file.exists() and not bridge.pending)
    assert len(runner.calls) == 1
    events = bridge.continuity()["events"]
    assert [e["event"] for e in events[-4:]] == [
        "hold_started",
        "metrics_lost",
        "hold_expired",
        "restart_requested",
    ]


def test_continuity_report_is_bounded_redacted_and_read_only(setup):
    manager, bridge, runner, settings = setup
    _settled(bridge, runner, 1)
    for _ in range(ow.MAX_CONTINUITY_EVENTS + 1):
        bridge._record("hold_started", 1)
    app = create_app(manager, autostart=False, health_interval=3600, extensions=[bridge])
    with TestClient(app) as client:
        before = settings.read_bytes()
        bridge.last_live = {"detail": "private device name"}
        response = client.get("/api/openwebrx/continuity.json")
        assert response.status_code == 200 and "no-store" in response.headers["Cache-Control"]
        assert "attachment" in response.headers["Content-Disposition"]
        report = response.json()
        assert set(report) == {
            "schema",
            "demo",
            "events",
            "hold_seconds",
            "live_removal_configured",
            "truncated",
        }
        assert report["truncated"] and report["demo"]
        assert len(report["events"]) == ow.MAX_CONTINUITY_EVENTS
        assert len(response.content) < 4096
        assert all(
            set(e) == {"sequence", "elapsed_ms", "event", "listeners"} for e in report["events"]
        )
        for private in ("private device name", "no such container", str(settings), "my-rtl"):
            assert private not in response.text
        assert len(runner.calls) == 1 and settings.read_bytes() == before
        assert b"/api/openwebrx/continuity.json" in client.get("/static/openwebrx.js").content


@pytest.mark.parametrize("users", [-1, True, 2**31, "1", []])
def test_metrics_reject_invalid_listener_counts(monkeypatch, users):
    client = ow.OwrxClient(ow.BridgeConfig())
    payload = json.dumps({"openwebrx": {"users": users}}).encode()
    monkeypatch.setattr(client, "_open", lambda *args: (200, None, payload))
    assert client.listeners() is None


def test_bridge_hold_has_a_limit(setup):
    manager, bridge, runner, settings = setup
    _settled(bridge, runner, 1)
    bridge.bridge = replace(bridge.bridge, hold=0.3)
    bridge.client.users = 5
    manager.start_station("wide")
    assert wait_for(lambda: bridge.held)
    assert wait_for(lambda: len(runner.calls) == 2)
    assert "sdrbox-airspy" in sdrs(settings) and bridge.held is None


def test_sync_now_applies_a_held_change(setup):
    manager, bridge, runner, _settings = setup
    _settled(bridge, runner, 1)
    bridge.bridge = replace(bridge.bridge, hold=60)
    bridge.client.users = 1
    manager.start_station("wide")
    assert wait_for(lambda: bridge.held)
    assert wait_for(lambda: not bridge._sync_lock.locked())  # the timer that held it is done
    assert bridge.sync()["changed"] is True
    assert len(runner.calls) == 2 and bridge.held is None


def test_bridge_never_holds_a_device_that_must_leave(setup):
    manager, bridge, runner, settings = setup
    _settled(bridge, runner, 1)
    manager.start_station("wide")
    bridge.sync()
    assert len(runner.calls) == 2
    bridge.bridge = replace(bridge.bridge, hold=60)
    bridge.client.users = 3
    manager.stop_station("wide")  # the radio goes to another program: at once
    assert wait_for(lambda: len(runner.calls) == 3)
    assert "sdrbox-airspy" not in sdrs(settings) and bridge.held is None


def test_bridge_removes_a_device_live_without_restart(setup):
    manager, bridge, runner, settings = setup
    bridge.client.can_remove = True
    manager.start_station("wide")
    assert wait_for(lambda: len(runner.calls) == 1 and not bridge.pending)
    bridge.sync()
    # The stale entry of the fixture left live; wide's airspy needed a restart.
    assert bridge.client.removed == [["sdrbox-old"]]
    manager.stop_station("wide")
    assert wait_for(lambda: len(bridge.client.removed) == 2)
    assert wait_for(lambda: not bridge.pending)
    time.sleep(0.1)
    assert bridge.client.removed[-1] == ["sdrbox-airspy"]
    assert len(runner.calls) == 1  # no second restart
    assert set(sdrs(settings)) == {"my-rtl"}
    live = bridge.status()["last_live"]
    assert live["ok"] is True and live["devices"] == ["sdrbox-airspy"]


def test_bridge_stop_during_live_login_skips_removal_and_restart(setup, monkeypatch):
    _manager, bridge, runner, settings = setup
    started, resume = threading.Event(), threading.Event()

    def slow_remove(ids, *, current):
        started.set()
        resume.wait(3)
        assert not current()
        return False, "stopped"

    monkeypatch.setattr(bridge.client, "remove", slow_remove)
    bridge.client.can_remove = True
    try:
        assert started.wait(2)
        assert bridge._lock.acquire(timeout=0.5)
        bridge._lock.release()
        bridge.stop()
    finally:
        resume.set()
    assert wait_for(lambda: not bridge._sync_lock.locked())
    assert bridge.last_live is None and not runner.calls
    assert json.loads(settings.read_text()) == USER_FILE


@pytest.mark.parametrize("force", [False, True], ids=["debounced", "sync-now"])
def test_station_returning_during_live_login_keeps_its_radio(setup, monkeypatch, force):
    manager, bridge, runner, settings = setup
    manager.start_station("wide")
    _settled(bridge, runner, 1)
    bridge.client.can_remove = True
    bridge.client.users = 1
    remove = bridge.client.remove

    def slow_remove(ids, *, current):
        manager.start_station("wide")
        if not current():
            return False, "superseded"
        return remove(ids)

    monkeypatch.setattr(bridge.client, "remove", slow_remove)
    manager.stop_station("wide")
    if force:
        assert not bridge.sync().get("busy")
    assert wait_for(lambda: not bridge.pending or bridge.held)
    assert not bridge.client.removed and bridge.last_live is None
    assert bridge.held is None and "sdrbox-airspy" in sdrs(settings)
    assert len(runner.calls) == 1
    assert [e["event"] for e in bridge.continuity()["events"]] == ["restart_command_ok"]


def test_bridge_falls_back_to_restart_when_live_removal_fails(setup):
    manager, bridge, runner, settings = setup
    bridge.client.can_remove = True
    bridge.client.ok = False
    manager.start_station("wide")
    assert wait_for(lambda: len(runner.calls) == 1 and not bridge.pending)
    manager.stop_station("wide")
    assert wait_for(lambda: len(runner.calls) == 2)
    assert set(sdrs(settings)) == {"my-rtl"}
    assert bridge.status()["last_live"]["ok"] is False
    assert any("live removal failed" in str(e["data"].get("error")) for e in manager.feed)


class _FakeOwrx:
    """A tiny HTTP server with OpenWebRX+'s login, delete and metrics routes."""

    def __init__(self, users=0, password="secret"):
        import http.server

        owner = self
        self.users = users
        self.metrics_body = None
        self.password = password
        self.deleted = []
        self.devices = {"sdrbox-airspy", "mine"}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code, body=b"", headers=()):
                self.send_response(code)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/metrics.json":
                    body = json.dumps({"openwebrx": {"users": owner.users}}).encode()
                    return self._send(200, owner.metrics_body or body)
                if self.path.startswith("/settings/deletesdr/"):
                    if "owrx-session=good" not in (self.headers.get("Cookie") or ""):
                        return self._send(302, headers=[("Location", "/login?ref=settings")])
                    dev = self.path.rsplit("/", 1)[1]
                    if dev not in owner.devices:
                        return self._send(404, b"device not found")
                    owner.devices.discard(dev)
                    owner.deleted.append(dev)
                    return self._send(302, headers=[("Location", "/settings/sdr")])
                if self.path == "/logout":
                    return self._send(302, headers=[("Location", "/")])
                return self._send(404)

            def do_POST(self):
                from urllib.parse import parse_qs

                data = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                if self.path == "/login" and data.get("password") == [owner.password]:
                    cookie = ("Set-Cookie", "owrx-session=good; HttpOnly; SameSite=Lax")
                    return self._send(302, headers=[cookie, ("Location", "/settings")])
                return self._send(302, headers=[("Location", "/login?ref=settings")])

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def test_owrx_client_against_a_fake_openwebrx(tmp_path):
    owrx_srv = _FakeOwrx(users=3)
    try:
        secret = tmp_path / "login"
        secret.write_text("secret\n")
        secret.chmod(0o600)
        conf = ow.BridgeConfig(url=owrx_srv.url, login_user="sdrbox", login_password_file=secret)
        client = ow.OwrxClient(conf)
        assert client.can_remove and client.listeners() == 3
        owrx_srv.metrics_body = b'{"openwebrx":{"users":2}}' + b" " * ow.MAX_METRICS_BYTES
        assert client.listeners() is None
        assert client.remove(["sdrbox-airspy", "sdrbox-gone"]) == (
            True,
            "removed live: sdrbox-airspy, sdrbox-gone",
        )
        assert owrx_srv.deleted == ["sdrbox-airspy"] and "mine" in owrx_srv.devices
        secret.write_text("wrong")
        ok, detail = client.remove(["mine"])
        assert not ok and "refused the login" in detail and "mine" in owrx_srv.devices
        ok, detail = ow.OwrxClient(replace(conf, login_password_file=tmp_path / "none")).remove(
            ["mine"]
        )
        assert not ok and "cannot read" in detail
        assert ow.OwrxClient(ow.BridgeConfig(url=owrx_srv.url)).remove(["mine"])[0] is False
    finally:
        owrx_srv.server.shutdown()
        owrx_srv.server.server_close()
    # Nobody listening on that port any more: no count, no removal.
    assert client.listeners() is None
    secret.write_text("secret")
    ok, detail = client.remove(["mine"])
    assert not ok and "did not answer" in detail
