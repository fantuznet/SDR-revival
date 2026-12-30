import argparse
import io
import subprocess

import pytest
import yaml
from sdrbox.cli import main
from sdrbox.inventory import DEMO_DEVICES, Device

from sdrbox import config as cfg
from sdrbox import extensions, wizard


@pytest.fixture(autouse=True)
def linux(monkeypatch):
    """The box's own proposals and service, on whatever system the tests run."""
    monkeypatch.setattr(wizard, "WINDOWS", False)


def answers(*replies):
    """An ask() that returns the given replies in order, then EOF."""
    it = iter(replies)
    asked = []

    def ask(prompt):
        asked.append(prompt)
        try:
            return next(it)
        except StopIteration:
            raise EOFError from None

    ask.asked = asked
    return ask


def args(tmp_path, **kw):
    base = {
        "config": str(tmp_path / "stations.yaml"),
        "simulate": "demo",
        "yes": False,
        "dry_run": False,
        "spyverter": None,
        "xb200": None,
        "firstboot": False,
        "marker": str(tmp_path / ".configured"),
        "pristine": str(tmp_path / "pristine.yaml"),
    }
    base.update(kw)
    return argparse.Namespace(**base)


def sim(tmp_path, devices):
    f = tmp_path / "devs.yaml"
    f.write_text(yaml.safe_dump(devices))
    return str(f)


def demo():
    return [Device.from_kwargs(d) for d in DEMO_DEVICES]


def test_registered_as_feature():
    assert "sdrbox.wizard" in extensions.FEATURES


def test_model_hints():
    kinds = [wizard.model(d) for d in demo()]
    assert kinds == ["rtl-v3", "nesdr", "rtlsdr", "airspy", "bladerf", "hackrf"]
    assert wizard.model(Device("rtlsdr", "9", "Some stick")) == "rtlsdr"
    assert wizard.model(Device("lime", "1")) == "unknown"


def test_yes_on_demo_writes_valid_file(tmp_path):
    out = io.StringIO()
    code = main(
        [
            "--config",
            str(tmp_path / "s.yaml"),
            "setup",
            "--yes",
            "--simulate",
            "demo",
            "--marker",
            str(tmp_path / "m"),
        ],
        out=out,
    )
    assert code == 0, out.getvalue()
    conf = cfg.load(tmp_path / "s.yaml")
    assert conf.stations["adsb"].device == "rtl-v3"
    # --yes never assumes a SpyVerter: VHF on the Airspy, no upconverter.
    assert "hf" not in conf.stations and conf.stations["vhf"].device == "airspy"
    assert conf.devices["airspy"].upconverter == 0
    assert conf.devices["airspy"].options == {}
    assert conf.devices["bladerf"].options == {}
    assert conf.stations["explore"].run == "free"
    assert conf.devices["hackrf"].match == {"driver": "hackrf"}
    # Two sticks: matched by serial so a re-plug never swaps them.
    assert conf.devices["nesdr"].match == {"driver": "rtlsdr", "serial": "00000002"}
    resolved = cfg.resolve(conf, demo())
    assert all(r.device for r in resolved.values())
    assert not (tmp_path / "m").exists()  # only --firstboot marks the box


def test_interactive_answers(tmp_path):
    out = io.StringIO()
    # ADS-B on stick 2 (the NESDR), no SpyVerter, no XB-200, then confirm.
    ask = answers("2", "n", "no", "y")
    assert wizard.run_setup(args(tmp_path), out, ask=ask) == 0
    conf = cfg.load(tmp_path / "stations.yaml")
    assert conf.stations["adsb"].device == "nesdr"
    assert conf.stations["ism"].device == "rtl-v3"
    assert conf.stations["vhf"].profiles == ("all",)
    assert conf.stations["meteor"].autostart is False
    assert conf.stations["uhf"].profiles == ("all",)
    assert "biastee" not in conf.devices["airspy"].options
    assert len(ask.asked) == 4


def test_invalid_replies_reprompt_then_default(tmp_path):
    out = io.StringIO()
    ask = answers("9", "x", "", "maybe", "y", "", "")
    assert wizard.run_setup(args(tmp_path), out, ask=ask) == 0
    text = out.getvalue()
    assert "Please enter a number" in text and "Please answer y or n" in text
    conf = cfg.load(tmp_path / "stations.yaml")
    assert conf.stations["adsb"].device == "rtl-v3"
    assert "hf" in conf.stations  # "y": a SpyVerter is fitted
    assert conf.devices["airspy"].upconverter == 120_000_000
    # The LO lives on the device; the bridge adds it to the HF bands only.
    assert conf.stations["hf"].offset == 0 and conf.stations["hf"].profiles == ("all",)


def test_three_bad_replies_fall_back_to_default():
    p = wizard.Prompter(io.StringIO(), answers("a", "b", "c"))
    assert p.yes_no("Q?", False) is False
    p = wizard.Prompter(io.StringIO(), answers("a", "b", "c"))
    assert p.choose("Q?", ["x", "y"], default=1) == 1


def test_decline_writes_nothing(tmp_path):
    out = io.StringIO()
    code = wizard.run_setup(args(tmp_path, spyverter=True, xb200=True), out, ask=answers("", "n"))
    assert code == 0
    assert not (tmp_path / "stations.yaml").exists()
    assert "Nothing written" in out.getvalue()
    assert "from the command line" in out.getvalue()


def test_dry_run(tmp_path):
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, yes=True, dry_run=True), out) == 0
    assert not (tmp_path / "stations.yaml").exists()
    assert "Dry run" in out.getvalue()


def test_diff_and_backup(tmp_path, example_config_path):
    target = tmp_path / "stations.yaml"
    for f in (target, tmp_path / "pristine.yaml"):  # the packaged example, untouched
        f.write_text(example_config_path.read_text())
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, yes=True), out) == 0
    text = out.getvalue()
    assert "Changes:" in text and "+++" in text and "Backup:" in text
    backups = list(tmp_path.glob("stations.yaml.*.bak"))
    assert len(backups) == 1
    assert backups[0].read_text() == example_config_path.read_text()
    # Same proposal again: only the date stamp would change, so nothing is written.
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, yes=True), out) == 0
    assert "nothing to write" in out.getvalue()
    assert len(list(tmp_path.glob("stations.yaml.*.bak"))) == 1


def test_no_radios(tmp_path):
    out = io.StringIO()
    empty = sim(tmp_path, [])
    assert wizard.run_setup(args(tmp_path, simulate=empty, yes=True), out) == 1
    assert "No radios" in out.getvalue()


def test_firstboot_without_radios_starts_the_dashboard(tmp_path):
    out, run = io.StringIO(), Runner()
    a = args(tmp_path, simulate=sim(tmp_path, []), firstboot=True)
    assert wizard.run_setup(a, out, runner=run) == 0
    # Started, not enabled: the next boot tries again until radios are found.
    assert run.calls == [["systemctl", "start", "--no-block", "sdrbox.service"]]
    assert "Find radios" in out.getvalue() and "next boot" in out.getvalue()
    assert not (tmp_path / ".configured").exists()
    assert not (tmp_path / "stations.yaml").exists()


@pytest.mark.parametrize("run", [{"code": 1}, {"missing": True}])
def test_firstboot_without_radios_or_dashboard_is_no_failure(tmp_path, run):
    out = io.StringIO()
    a = args(tmp_path, simulate=sim(tmp_path, []), firstboot=True)
    assert wizard.run_setup(a, out, runner=Runner(**run)) == 0
    assert "Started the dashboard" not in out.getvalue()


def test_single_rtl_and_unknown(tmp_path):
    devs = sim(
        tmp_path,
        [
            {"driver": "rtlsdr", "serial": "77", "label": "Some stick"},
            {"driver": "lime", "serial": "1"},
        ],
    )
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, simulate=devs, yes=True), out) == 0
    conf = cfg.load(tmp_path / "stations.yaml")
    assert conf.devices["rtl"].match == {"driver": "rtlsdr"}
    assert conf.stations["ism"].autostart is False
    assert conf.stations["lime-free"].run == "free"
    assert "not a radio sdrbox knows" in out.getvalue()


def test_duplicate_serials_and_extra_sticks(tmp_path):
    devs = sim(
        tmp_path,
        [
            {"driver": "rtlsdr", "serial": "00000001", "label": "Generic RTL2832U OEM"},
            {"driver": "rtlsdr", "serial": "00000001", "label": "NooElec NESDR"},
            {"driver": "rtlsdr", "serial": "3"},
        ],
    )
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, simulate=devs, yes=True), out) == 0
    text = out.getvalue()
    assert "share serial 00000001" in text and "sdrbox rtl-serial" in text
    assert "matches 2 devices" in text
    conf = cfg.load(tmp_path / "stations.yaml")
    assert conf.stations["aprs"].decoder == "direwolf"
    assert conf.stations["aprs"].freq == 144_800_000


def test_two_of_a_kind_get_unique_names(tmp_path):
    devs = sim(
        tmp_path,
        [{"driver": "hackrf", "serial": "a"}, {"driver": "hackrf", "serial": "b"}],
    )
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, simulate=devs, yes=True), out) == 0
    conf = cfg.load(tmp_path / "stations.yaml")
    assert set(conf.devices) == {"hackrf", "hackrf-2"}
    assert set(conf.stations) == {"explore", "explore-2", "hackrf-web", "hackrf-web-2"}
    assert conf.stations["hackrf-web"].autostart is False


class Runner:
    def __init__(self, code=0, missing=False):
        self.calls, self.code, self.missing = [], code, missing

    def __call__(self, cmd, check=False):
        if self.missing:
            raise FileNotFoundError(cmd[0])
        self.calls.append(cmd)
        return subprocess.CompletedProcess(cmd, self.code)


def test_firstboot_writes_marks_and_enables(tmp_path, example_config_path):
    pristine = tmp_path / "pristine.yaml"
    pristine.write_text(example_config_path.read_text())
    (tmp_path / "stations.yaml").write_text(example_config_path.read_text())
    run = Runner()
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, firstboot=True), out, runner=run) == 0
    assert (tmp_path / ".configured").exists()
    # Restarted: a dashboard that runs without radios reads the new file.
    assert run.calls == [
        ["systemctl", "enable", "sdrbox.service"],
        ["systemctl", "restart", "--no-block", "sdrbox.service"],
    ]
    assert "Enabled and started" in out.getvalue()
    assert list(tmp_path.glob("stations.yaml.*.bak"))
    # Second run: the marker stops it.
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, firstboot=True), out, runner=run) == 0
    assert "Already configured" in out.getvalue()
    assert len(run.calls) == 2


def test_firstboot_keeps_hand_edited_file(tmp_path, example_config_path):
    target = tmp_path / "stations.yaml"
    target.write_text(example_config_path.read_text() + "# mine\n")
    run = Runner(code=1)
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, firstboot=True), out, runner=run) == 0
    assert target.read_text().endswith("# mine\n")
    assert "edited by hand" in out.getvalue()
    assert "could not enable" in out.getvalue()
    assert (tmp_path / ".configured").exists()


def test_firstboot_without_systemctl(tmp_path):
    out = io.StringIO()
    run = Runner(missing=True)
    assert wizard.run_setup(args(tmp_path, firstboot=True), out, runner=run) == 0
    assert "systemctl not found" in out.getvalue()
    cfg.load(tmp_path / "stations.yaml")


def test_invalid_proposal_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(wizard, "render", lambda p: "devices: {x: {}}\n")
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, yes=True), out) == 2
    assert "proposed file is invalid" in out.getvalue()


def test_write_failure_leaves_no_temp_file(tmp_path, monkeypatch):
    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(wizard.os, "replace", boom)
    with pytest.raises(OSError):
        wizard.write_with_backup(tmp_path / "s.yaml", "x: 1\n", io.StringIO())
    assert list(tmp_path.iterdir()) == []


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.startswith("sdrbox ")


# -- Raspberry Pi edge-node profile ---------------------------------------------

EDGE_RADIOS = [
    {"driver": "rtlsdr", "serial": "1", "label": "Generic RTL2832U OEM :: 1"},
    {"driver": "rtlsdr", "serial": "2", "label": "NooElec NESDR :: 2"},
    {"driver": "rtlsdr", "serial": "3", "label": "RTL2838 :: 3"},
    {"driver": "airspy", "serial": "a7"},
    {"driver": "bladerf", "serial": "b1"},
    {"driver": "hackrf", "serial": "h1"},
]


def _edge(board_key):
    from sdrbox.inventory import Device

    from sdrbox import board

    found = [Device.from_kwargs(d) for d in EDGE_RADIOS]
    p = wizard.propose(
        found, wizard.Prompter(io.StringIO(), assume_yes=True), board=board.BOARDS[board_key]
    )
    conf = cfg.parse(p.as_dict())
    return p, conf


def test_edge_pi4_shares_wideband_radios_and_runs_three_rtl_decoders():
    p, conf = _edge("pi4")
    runs = {n: (s.run, s.decoder) for n, s in conf.stations.items()}
    assert runs["adsb"] == ("decoder", "readsb")
    assert runs["ism"] == ("decoder", "rtl_433")
    assert runs["aprs"] == ("decoder", "direwolf")
    assert {runs[n] for n in ("airspy-shared", "bladerf-shared", "hackrf-shared")} == {
        ("free", None)
    }
    assert not any(s.run == "openwebrx" for s in conf.stations.values())
    assert any("10 MS/s" in n and "remotes:" in n for n in p.notes)


def test_edge_pi3_keeps_to_two_rtl_decoders():
    p, conf = _edge("pi3")
    decoders = [s.decoder for s in conf.stations.values() if s.run == "decoder" and s.autostart]
    assert decoders == ["readsb", "rtl_433"]
    assert any("Raspberry Pi 3" in n for n in p.notes)
    assert any("2.5 MS/s" in n for n in p.notes)


def test_profile_option(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRBOX_BOARD", "pc")
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, yes=True, profile="edge"), out) == 0
    text = (tmp_path / "stations.yaml").read_text()
    assert "run: openwebrx" not in text and "-shared" in text
    assert "Edge-node profile" in out.getvalue()
    monkeypatch.setenv("SDRBOX_BOARD", "pi4")
    # The stations that are there stay, unless new ones are asked for.
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, yes=True, profile="full"), out) == 0
    assert (tmp_path / "stations.yaml").read_text() == text and "--new-stations" in out.getvalue()
    a = args(tmp_path, yes=True, profile="full", new_stations=True)
    assert wizard.run_setup(a, io.StringIO()) == 0
    assert "run: openwebrx" in (tmp_path / "stations.yaml").read_text()


def test_airspy_offers_aprs_when_no_rtl_stick_is_left_for_it():
    found = [Device.from_kwargs(d) for d in EDGE_RADIOS[:2] + EDGE_RADIOS[3:4]]
    p = wizard.propose(found, wizard.Prompter(io.StringIO(), assume_yes=True), spyverter=False)
    aprs = cfg.parse(p.as_dict()).stations["aprs"]
    assert (aprs.device, aprs.decoder, aprs.autostart) == ("airspy", "direwolf", False)
    stations = cfg.parse(p.as_dict()).stations
    assert stations["ships"].decoder == "ais-catcher" and stations["ships"].autostart is False
    assert stations["acars"].decoder == "acarsdec" and stations["acars"].device == "airspy"
    # With a third RTL stick, APRS stays on it and the Airspy gets none.
    found = [Device.from_kwargs(d) for d in EDGE_RADIOS[:4]]
    p = wizard.propose(found, wizard.Prompter(io.StringIO(), assume_yes=True), spyverter=False)
    conf = cfg.parse(p.as_dict())
    assert [s.device for s in conf.stations.values() if s.decoder == "direwolf"] != ["airspy"]
    assert sum(s.decoder == "direwolf" for s in conf.stations.values()) == 1


def test_callsign_sets_the_place_and_the_frequencies(tmp_path):
    f = sim(tmp_path, EDGE_RADIOS[:4])
    out = io.StringIO()
    a = args(tmp_path, simulate=f, yes=True, callsign="w1abc", profile="full")
    assert wizard.run_setup(a, out) == 0
    conf = cfg.load(tmp_path / "stations.yaml")
    assert conf.sections["regions"] == ["US"]
    assert conf.sections["licence"] == {"country": "US", "callsign": "W1ABC"}
    assert conf.stations["aprs"].freq == 144_390_000
    assert conf.stations["acars"].freq == 131_550_000
    assert "131.55M" in conf.stations["acars"].extra["channels"]
    # At home in Region 1 nothing but the two lines is new.
    base, swiss = tmp_path / "base.yaml", tmp_path / "ch.yaml"
    assert wizard.run_setup(args(tmp_path, simulate=f, yes=True, config=str(base)), out) == 0
    a = args(tmp_path, simulate=f, yes=True, config=str(swiss), callsign="HB9XYZ")
    assert wizard.run_setup(a, out) == 0
    assert cfg.load(swiss).stations == cfg.load(base).stations
    assert "licence: {country: CH, callsign: HB9XYZ}" in swiss.read_text()
    assert "licence" not in base.read_text()


def test_country_that_yaml_would_read_as_false(tmp_path):
    a = args(tmp_path, yes=True, country="no")
    assert wizard.run_setup(a, io.StringIO()) == 0
    assert cfg.load(tmp_path / "stations.yaml").sections["licence"] == {"country": "NO"}


def test_unknown_country_or_call_writes_nothing(tmp_path):
    for bad in ({"country": "XY"}, {"callsign": "nonsense"}):
        out = io.StringIO()
        assert wizard.run_setup(args(tmp_path, yes=True, **bad), out) == 2
        assert "error:" in out.getvalue()
    assert not (tmp_path / "stations.yaml").exists()


def test_setup_explicit_local_drivers(tmp_path, monkeypatch):
    from sdrbox import cli, inventory

    backend = object.__new__(inventory.SoapyBackend)
    calls = []

    def scan(*, local_drivers):
        calls.append(local_drivers)
        return [Device(driver="lime", serial="L1")] if "lime" in local_drivers else []

    monkeypatch.setattr(backend, "enumerate", scan)
    monkeypatch.setattr(cli, "make_backend", lambda simulate: backend)
    path = tmp_path / "stations.yaml"
    base = ["setup", "--yes", "--config", str(path)]
    out = io.StringIO()
    assert main(base, out=out) == 1
    assert "--extra-driver" in out.getvalue()
    assert main(base + ["--extra-driver", "lime"] * 2, out=out) == 0
    assert calls == [inventory.LOCAL_DRIVERS, (*inventory.LOCAL_DRIVERS, "lime")]
    assert cfg.load(path).stations["lime-free"].run == "free"
    assert main(base + ["--extra-driver", "lime"] * 33, out=out) == 2
    assert len(calls) == 2


@pytest.mark.parametrize("driver", ["audio", "Remote", "lime,remote=x", "x" * 65, ""])
def test_wizard_rejects_nonlocal_driver(driver):
    with pytest.raises(SystemExit) as err:
        main(["setup", "--extra-driver", driver])
    assert err.value.code == 2


@pytest.mark.parametrize("label", ["bladeRF x40", "bladeRF x115", "bladeRF", "bladeRF micro xA9"])
def test_no_expansion_assumed_on_first_setup(label):
    dev = Device("bladerf", "01234567", label)
    prompter = wizard.Prompter(io.StringIO(), assume_yes=True)
    assert "options" not in wizard.propose([dev], prompter).devices["bladerf"]


def test_expansion_is_bound_to_one_classic_and_never_inferred_from_driver_only():
    prompter = wizard.Prompter(io.StringIO(), assume_yes=True)
    classic = Device("bladerf", "01234567", "bladeRF x40")
    other = Device("bladerf", "89abcdef", "bladeRF x115")
    micro = Device("bladerf", "ffeeddcc", "bladeRF micro xA9")
    for devices in (
        [classic, other],
        [micro],
        [Device("bladerf", "00000000", "bladeRF x40")],
        [Device("bladerf", "", "bladeRF x115")],
    ):
        with pytest.raises(cfg.ConfigError):
            wizard.propose(devices, prompter, xb200=True)
    with pytest.raises(cfg.ConfigError):
        wizard.propose([classic, classic], prompter, xb200_serial=classic.serial)
    with pytest.raises(cfg.ConfigError):
        wizard.propose([other, Device("bladerf", "89ABCDEF")], prompter, xb200_serial=other.serial)
    proposal = wizard.propose([other, classic], prompter, xb200_serial=classic.serial)
    assert "options" not in proposal.devices["bladerf"]
    assert proposal.devices["bladerf-2"] == {
        "match": {"driver": "bladerf", "serial": classic.serial},
        "options": {"xb200": "auto"},
    }
    single = wizard.propose([classic], prompter, xb200=True)
    assert single.devices["bladerf"]["match"]["serial"] == classic.serial
    previous = cfg.parse(single.as_dict())
    assert "options" not in wizard.propose([other], prompter, previous=previous).devices["bladerf"]


@pytest.mark.parametrize("value", ["custom", "144M", "disabled"])
def test_confirmed_filter_survives_unattended_rerun(tmp_path, value):
    target = tmp_path / "stations.yaml"
    dev = {"driver": "bladerf", "serial": "01234567"}
    target.write_text(
        yaml.safe_dump({"devices": {"b": {"match": dev, "options": {"xb200": value}}}})
    )
    devices = sim(tmp_path, [dev])
    assert wizard.run_setup(args(tmp_path, simulate=devices, yes=True), io.StringIO()) == 0
    result = cfg.load(target).devices["b"]
    assert result.match == dev and result.options == {"xb200": value}
    assert (
        wizard.run_setup(args(tmp_path, simulate=devices, yes=True, xb200=False), io.StringIO())
        == 0
    )
    assert not cfg.load(target).devices["b"].options


@pytest.mark.parametrize("serials", [["11223344"], ["11223344", "55667788"]])
def test_old_automatic_filters_need_confirmation_even_with_serials(tmp_path, serials):
    # Older unattended setup pinned every board when more than one was present.
    devices = [{"driver": "bladerf", "serial": s} for s in serials]
    simulated = sim(tmp_path, devices)
    target = tmp_path / "stations.yaml"
    old = (
        "# sdrbox stations file, written by `sdrbox setup` on an earlier version.\n"
        + yaml.safe_dump(
            {
                "devices": {
                    f"b{i}": {"match": dev, "options": {"xb200": "auto"}}
                    for i, dev in enumerate(devices)
                }
            }
        )
    )
    target.write_text(old)
    options = args(tmp_path, simulate=simulated, yes=True)
    assert wizard.run_setup(options, io.StringIO()) == 2
    assert target.read_text() == old
    confirmed = args(tmp_path, simulate=simulated, yes=True, xb200_serial=serials[0])
    assert wizard.run_setup(confirmed, io.StringIO()) == 0
    saved = target.read_text()
    assert wizard.run_setup(options, io.StringIO()) == 0
    assert target.read_text() == saved
    assert [
        s.match["serial"] for s in cfg.load(target).devices.values() if s.options.get("xb200")
    ] == serials[:1]


def test_unpinned_expansion_requires_reconfirmation(tmp_path):
    target = tmp_path / "stations.yaml"
    old = "devices: {b: {match: {driver: bladerf}, options: {xb200: auto}}}"
    target.write_text(old)
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, yes=True), out) == 2
    assert "--xb200-serial" in out.getvalue() and target.read_text() == old


@pytest.mark.parametrize(
    "size,serial,mode,code,allowed",
    [
        (40, "01234567", "Disabled", 0, True),
        (115, "01234567", "Unavailable", 0, True),
        (115, "01234567", "Input", 0, False),
        (115, "01234567", "Output", 0, False),
        (115, "01234567", "Disabled\nSMB mode: Input", 0, False),
        (115, "01234567", "", 0, False),
        (115, "01234567", "Disabled", 124, False),
        (115, "00000000", "Disabled", 0, False),
        (49, "01234567", "Disabled", 0, False),
    ],
)
def test_setup_checks_j62_without_writes(monkeypatch, tmp_path, size, serial, mode, code, allowed):
    from sdrbox import cli, firmware

    class Backend:
        def enumerate(self):
            return [Device("bladerf", "01234567", "bladeRF")]

    calls = []

    def fake(argv, timeout):
        calls.append(argv)
        assert timeout <= 15
        return code, f"Serial #: {serial}\nFPGA size: {size} KLE\nSMB Mode: {mode}\n"

    monkeypatch.setattr(cli, "make_backend", lambda _: Backend())
    monkeypatch.setattr(firmware, "run", fake)
    out = io.StringIO()
    result = wizard.run_setup(args(tmp_path, yes=True, xb200=True, simulate=None), out)
    assert result == (0 if allowed else 2), out.getvalue()
    assert (tmp_path / "stations.yaml").exists() == allowed
    assert calls == [
        ["bladeRF-cli", "-d", "*:serial=01234567", "-e", "info", "-e", "print smb_mode"]
    ]
    if mode == "Unavailable":
        assert "Only your confirmed setup" in out.getvalue()


def test_unattended_setup_keeps_an_unplugged_confirmed_expansion(tmp_path):
    target = tmp_path / "stations.yaml"
    old = "devices: {b: {match: {driver: bladerf, serial: abcdef01}, options: {xb200: custom}}}"
    target.write_text(old)
    devices = sim(tmp_path, [{"driver": "hackrf", "serial": "1234"}])
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, simulate=devices, yes=True), out) == 0
    assert "WARNING: b (bladerf abcdef01) is not plugged in" in out.getvalue()
    conf = cfg.load(target)
    assert conf.devices["b"].options == {"xb200": "custom"} and "hackrf" in conf.devices


# -- Windows -------------------------------------------------------------------


def test_windows_gives_every_radio_the_decoders_that_run_there():
    p = wizard.propose(demo(), wizard.Prompter(io.StringIO(), assume_yes=True), windows=True)
    conf = cfg.parse({"devices": p.devices, "stations": p.stations})
    assert {s.run for s in conf.stations.values()} == {"decoder"}
    decoders = {"rtl_433", "readsb", "ais-catcher", "direwolf"}
    assert {s.decoder for s in conf.stations.values()} == decoders
    # One station runs by itself, on an RTL-SDR; the rest wait for a click.
    [auto] = [name for name, s in p.stations.items() if s.get("autostart", True)]
    assert p.stations[auto]["decoder"] == "rtl_433"
    assert p.devices[p.stations[auto]["device"]]["match"]["driver"] == "rtlsdr"
    assert set(p.devices) == {s["device"] for s in p.stations.values()}


def test_windows_bladerf_without_xb200_stays_above_300_mhz():
    blade = [d for d in demo() if d.driver == "bladerf"]
    prompter = wizard.Prompter(io.StringIO(), assume_yes=True)
    p = wizard.propose(blade, prompter, windows=True)
    assert [s["decoder"] for s in p.stations.values()] == ["rtl_433", "readsb"]
    p = wizard.propose(blade, prompter, xb200=True, windows=True)
    decoders = ["rtl_433", "readsb", "ais-catcher", "direwolf"]
    assert [s["decoder"] for s in p.stations.values()] == decoders


def test_windows_leaves_an_unknown_radio_free():
    p = wizard.propose(
        [Device("lime", "1", "LimeSDR")],
        wizard.Prompter(io.StringIO(), assume_yes=True),
        windows=True,
    )
    assert [s["run"] for s in p.stations.values()] == ["free"] and p.notes


def test_windows_setup_needs_no_service_manager(tmp_path, monkeypatch):
    monkeypatch.setattr(wizard, "WINDOWS", True)
    run = Runner()
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, yes=True), out, runner=run) == 0
    assert "start it again" in out.getvalue()
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, yes=True, firstboot=True), out, runner=run) == 0
    assert run.calls == [] and (tmp_path / ".configured").exists()
    conf = cfg.load(tmp_path / "stations.yaml")
    assert "openwebrx" not in {s.run for s in conf.stations.values()}


def test_windows_setup_without_radios(tmp_path, monkeypatch):
    monkeypatch.setattr(wizard, "WINDOWS", True)
    run, out = Runner(), io.StringIO()
    nothing = sim(tmp_path, [])
    a = args(tmp_path, yes=True, firstboot=True, simulate=nothing)
    assert wizard.run_setup(a, out, runner=run) == 0
    assert "sdrbox drivers" in out.getvalue() and run.calls == []


def test_two_airspys_get_their_own_stations():
    two = [
        Device("airspy", s, f"AirSpy R2 [{s}]") for s in ("a74068c82f531693", "b7f3b2c9a1d0e8f6")
    ]
    p = wizard.propose(two, wizard.Prompter(io.StringIO(), assume_yes=True))
    assert {d["match"]["serial"] for d in p.devices.values()} == {d.serial for d in two}
    ships = [s for s in p.stations.values() if s.get("decoder") == "ais-catcher"]
    assert [s["device"] for s in ships] == ["airspy", "airspy-2"]
