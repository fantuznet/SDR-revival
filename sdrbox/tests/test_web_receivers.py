"""Setup and OpenWebRX+ routing with simulated receive-only radios."""

import io
from dataclasses import replace
from types import SimpleNamespace

import pytest
import yaml
from sdrbox.inventory import Device

from sdrbox import board, capabilities, config, openwebrx, wizard

V4 = Device.from_kwargs(
    {"driver": "rtlsdr", "serial": "00000001", "manufacturer": "RTLSDRBlog", "product": "Blog V4"}
)
HF = Device("airspyhf", "a74068c82f531693")
RSP = Device("sdrplay", "ABC123")


def duo(mode, serial="DUO1", **extra):
    return Device.from_kwargs(
        {"driver": "sdrplay", "serial": serial, "mode": mode, "label": f"RSPduo {mode}", **extra}
    )


def setup(devices, *, windows=False, edge=False, previous=None):
    prompt = wizard.Prompter(io.StringIO(), assume_yes=True)
    proposal = wizard.Proposal()
    if previous:
        old = wizard.Old(data=previous, conf=config.parse(previous))
        wizard.keep(proposal, old, devices, prompt)
    wizard.propose(
        devices,
        prompt,
        start=proposal,
        windows=windows,
        board=board.BOARDS["pi4"] if edge else board.PC,
    )
    return config.parse(yaml.safe_load(wizard.render(proposal)))


@pytest.mark.parametrize(
    "dev,name,dtype,rate",
    [
        (V4, "rtl-v4", "rtl_sdr", 2_400_000),
        (HF, "airspyhf", "airspyhf", 768_000),
        (RSP, "sdrplay", "sdrplay", 2_000_000),
    ],
)
def test_manual_stations_render_by_serial_online_and_offline(dev, name, dtype, rate):
    conf = setup([dev])
    spec = conf.devices[name]
    assert spec.match["serial"] == dev.serial and spec.matches(dev)
    assert not spec.upconverter and spec.bias_tee is None
    if dev == V4:
        assert conf.autostart_station(name).decoder == "readsb"
    else:
        assert conf.autostart_station(name) is None
    st = conf.stations[f"{name}-web"]
    assert st.run == "openwebrx" and not st.autostart
    bridge = openwebrx.section_for(conf)
    rendered, warnings = openwebrx.render_device(st, spec, dev, bridge)
    assert not warnings
    assert openwebrx.render_device(st, spec, None, bridge) == (rendered, [])
    assert rendered["type"] == dtype and "bias_tee" not in rendered
    assert rendered["device"] == (dev.serial if dev == V4 else f"serial={dev.serial}")
    assert list(rendered["profiles"]) == ["40m", "20m", "2m"]
    for profile in rendered["profiles"].values():
        assert profile["samp_rate"] == rate
        assert not {"bias_tee", "direct_sampling", "lfo_offset"}.intersection(profile)


def test_replacement_stick_cannot_inherit_the_v4_profile_by_serial():
    conf = setup([V4])
    spec, st = conf.devices["rtl-v4"], conf.stations["rtl-v4-web"]
    generic = Device("rtlsdr", V4.serial, "Generic RTL2832U OEM :: Blog V4")
    assert not spec.matches(generic)
    bridge = openwebrx.BridgeConfig()
    with pytest.raises(openwebrx.RenderError, match="outside"):
        openwebrx.render_device(replace(st, profiles=("40m",)), spec, generic, bridge)
    for option in ("direct_samp", "direct_sampling"):
        with pytest.raises(openwebrx.RenderError, match="Blog V4"):
            openwebrx.render_device(st, replace(spec, options={option: "2"}), V4, bridge)
        override = openwebrx.parse_section({"profiles": {"40m": {option: 2}}})
        with pytest.raises(openwebrx.RenderError, match="Blog V4"):
            openwebrx.render_device(st, spec, V4, override)
    shifted = openwebrx.parse_section({"profiles": {"40m": {"lfo_offset": -6_600_001}}})
    with pytest.raises(openwebrx.RenderError, match="outside"):
        openwebrx.render_device(replace(st, profiles=("40m",)), spec, V4, shifted)
    entry, _ = openwebrx.render_device(replace(st, profiles=("all",)), spec, V4, bridge)
    assert "mw" in entry["profiles"] and "630m" not in entry["profiles"]


@pytest.mark.parametrize(
    "metadata",
    [
        {"label": "Generic RTL2832U OEM"},
        {"label": "RTLSDRBlog Blog V4", "tuner": "R828D"},
        {"manufacturer": "other", "product": "Blog V4"},
        {"manufacturer": "RTLSDRBlog", "product": "Blog V40"},
    ],
)
def test_stick_hints_cannot_identify_a_blog_revision(metadata):
    device = Device.from_kwargs({"driver": "rtlsdr", "serial": "Blog V4", **metadata})
    assert wizard.model(device) == "rtlsdr"


@pytest.mark.parametrize("options", [{"windows": True}, {"edge": True}])
def test_windows_and_edge_keep_rtl_decoders_and_leave_web_only_receivers_free(options):
    conf = setup([HF, RSP, V4], **options)
    assert [s.run for s in conf.stations_for("sdrplay")] == ["free"]
    # The HF+ also has decoders of its own (test_airspyhf.py), none starts by itself.
    assert not any(s.autostart for s in conf.stations_for("airspyhf") if s.run != "free")
    rtl = conf.stations_for("rtl-v4")
    assert all(st.run == "decoder" for st in rtl)
    assert {"readsb", "rtl_433"} <= {st.decoder for st in rtl}
    assert conf.devices["rtl-v4"].bias_tee is None and not conf.devices["rtl-v4"].options


def test_missing_unsafe_and_duplicate_serials_offer_no_hf_station():
    devices = [
        Device.from_kwargs({"driver": "airspyhf", "label": "HF"}),
        Device("sdrplay", "a,extra=value"),
        V4,
        replace(V4, label="duplicate"),
    ]
    conf = setup(devices)
    for name in ("airspyhf", "sdrplay"):
        assert [s.run for s in conf.stations_for(name)] == ["free"]
    assert all("40m" not in st.profiles for st in conf.stations.values())


def test_existing_receiver_keeps_its_stations():
    previous = {
        "devices": {"mine": {"match": {"driver": "airspyhf"}}},
        "stations": {"leave-alone": {"device": "mine", "run": "free"}},
    }
    assert setup([HF], previous=previous) == config.parse(previous)


def test_rspduo_modes_give_one_manual_station_with_an_explicit_single_tuner():
    # SoapySDRPlay3 lists several modes for one physical RSPduo.
    devices = [duo(mode) for mode in ("DT", "MA8", "ST", "MA")]
    conf = setup(devices)
    assert list(conf.devices) == ["sdrplay"]
    assert list(conf.stations) == ["sdrplay-web"]
    spec, station = conf.devices["sdrplay"], conf.stations["sdrplay-web"]
    assert spec.match == {"driver": "sdrplay", "serial": "DUO1", "mode": "ST"}
    assert spec.options == {"mode": "ST"}
    assert station.run == "openwebrx" and not station.autostart
    selected = config.resolve(conf, devices)["sdrplay"].device
    assert selected == duo("ST")
    for dev in (selected, None):
        entry, warnings = openwebrx.render_device(station, spec, dev, openwebrx.section_for(conf))
        assert not warnings
        assert entry["device"] == "serial=DUO1,mode=ST"
        assert "bias_tee" not in entry
        assert {p["samp_rate"] for p in entry["profiles"].values()} == {2_000_000}


@pytest.mark.parametrize(
    "devices",
    [
        [duo("ST"), duo("ST")],
        [duo("ST"), duo("DT"), duo("DT")],
        [duo("ST"), duo("unknown")],
        [duo("ST"), duo("SL")],
        [duo("SL")],
        [duo("DT")],
        [duo("ST"), Device("sdrplay", "DUO1")],
        [duo("ST"), duo("MA", "duo1")],
        [duo("ST"), duo("DT", path="other")],
        [duo("ST"), replace(duo("DT"), serial_fallback=True)],
        [duo("ST", "bad,serial")],
    ],
)
def test_rspduo_ambiguous_or_unavailable_modes_stay_free(devices):
    conf = setup(devices)
    assert len(conf.devices) == len(devices)
    assert {station.run for station in conf.stations.values()} == {"free"}


def test_rspduo_uses_only_its_own_modes_and_preserves_existing_choices():
    previous = {
        "devices": {
            "mine": {
                "match": {"driver": "sdrplay", "serial": "DUO1", "mode": "DT"},
                "options": {"mode": "DT"},
            }
        },
        "stations": {"keep": {"device": "mine", "run": "free"}},
    }
    devices = [duo("ST"), duo("DT"), duo("ST", "DUO2"), RSP]
    conf = setup(devices, previous=previous)
    old = config.parse(previous)
    assert conf.devices["mine"] == old.devices["mine"]
    assert conf.stations["keep"] == old.stations["keep"]
    resolved = config.resolve(conf, devices)
    assert [r.device for r in resolved.values()] == [duo("DT"), duo("ST", "DUO2"), RSP]
    assert conf.devices["sdrplay"].options == {"mode": "ST"}
    assert not conf.devices["sdrplay-2"].options


@pytest.mark.parametrize("modes", [("ST", "MA", "MA8", "DT"), ("SL",)])
def test_rspduo_rescan_keeps_one_device_even_if_the_selected_mode_is_busy(modes):
    previous = {
        "devices": {
            "duo": {
                "match": {"driver": "sdrplay", "serial": "DUO1", "mode": "ST"},
                "options": {"mode": "ST", "antenna": "Tuner 1 50 ohm"},
            }
        },
        "stations": {
            "duo-web": {"device": "duo", "run": "openwebrx", "profiles": ["2m"], "autostart": False}
        },
    }
    assert setup([duo(m) for m in modes], previous=previous) == config.parse(previous)


def test_web_receiver_menu_respects_the_tuner_gap_and_missing_native_backends():
    radios = [HF, RSP, V4]
    conf = setup(radios)
    menu = capabilities.menu(
        SimpleNamespace(
            config=conf, resolved=config.resolve(conf, radios), settings=SimpleNamespace(demo=True)
        )
    )
    assert not capabilities.reaches(capabilities.ranges("airspyhf", {}), 50e6)
    assert any("Blog V4" in line for line in menu["rtl-v4"]["hardware"])
    for driver in ("sdrplay",):
        assert any("OpenWebRX+" in line for line in menu[driver]["hardware"])
        jobs = {f["id"]: f["ok"] for f in menu[driver]["features"]}
        assert jobs["explore"] and not any(jobs[k] for k in ("tx", "adsb", "aprs", "spectrum"))
