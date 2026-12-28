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
    for name in ("airspyhf", "sdrplay"):
        assert [s.run for s in conf.stations_for(name)] == ["free"]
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
    for driver in ("airspyhf", "sdrplay"):
        assert any("OpenWebRX+" in line for line in menu[driver]["hardware"])
        jobs = {f["id"]: f["ok"] for f in menu[driver]["features"]}
        assert jobs["explore"] and not any(jobs[k] for k in ("tx", "adsb", "aprs", "spectrum"))
