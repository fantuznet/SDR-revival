"""`sdrbox setup` over a stations file somebody has worked on: what stays, what is
added, what goes, and that a second run changes nothing (sdrbox.wizard)."""

import copy
import io
import os
import re
import stat
import sys
from pathlib import Path

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st
from sdrbox.inventory import Device, SimulatedBackend
from test_wizard import answers, args

from sdrbox import config as cfg
from sdrbox import editor, regions, wizard

ROOT = Path(__file__).resolve().parents[2]
EVERYTHING = Path(__file__).parent / "data" / "stations-everything.yaml"
MAST = {"driver": "rtlsdr", "serial": "00001090", "label": "Generic RTL2832U OEM :: 00001090"}
NESDR = {"driver": "rtlsdr", "serial": "00000002", "label": "NooElec NESDR SMArt v5"}
THIRD = {"driver": "rtlsdr", "serial": "00000003", "label": "RTL2838UHIDIR"}
AIRSPY = {"driver": "airspy", "serial": "a74068c82f531693", "label": "Airspy R2"}
BLADE = {"driver": "bladerf", "serial": "0123456789abcdef0123456789abcdef", "label": "x40"}
HACKRF = {"driver": "hackrf", "serial": "457863c8", "label": "HackRF One"}
ALL = [MAST, NESDR, AIRSPY, BLADE, HACKRF]


@pytest.fixture(autouse=True)
def box(monkeypatch):
    """A PC with Linux whose position suggests nothing, unless a test says so."""
    monkeypatch.setattr(wizard, "WINDOWS", False)
    monkeypatch.setenv("SDRBOX_BOARD", "pc")
    monkeypatch.setattr(regions, "near", lambda lat, lon: [])


@pytest.fixture
def full(tmp_path):
    path = tmp_path / "stations.yaml"
    path.write_text(EVERYTHING.read_text())
    return path


def setup(path, radios, *replies, code=0, **options):
    """Run setup over `path` with these radios; what it said. Without replies: --yes."""
    out = io.StringIO()
    options.setdefault("yes", not replies)
    a = args(path.parent, config=str(path), **options)
    ask = answers(*replies)
    got = wizard.run_setup(a, out, ask=ask, backend=SimulatedBackend(copy.deepcopy(radios)))
    assert got == code, out.getvalue()
    assert not replies or len(ask.asked) == len(replies), ask.asked
    return out.getvalue()


def write(path, text):
    path.write_text(text)
    return path


def came_and_went(before, after):
    a, b = before.splitlines(), after.splitlines()
    return [ln for ln in b if ln not in a], [ln for ln in a if ln not in b]


# -- what stays --------------------------------------------------------------------


def test_the_file_of_these_tests_uses_every_section_there_is():
    said = yaml.safe_load(EVERYTHING.read_text())
    sources = Path(wizard.__file__).parent.glob("*.py")
    code = "\n".join(p.read_text(encoding="utf-8") for p in sources)
    used = set(re.findall(r'sections(?:\.get\(|\[)"([a-z_]+)"', code)) | {"satellites"}
    assert len(used) > 15 and used - set(said) == set()


def test_nothing_changes_when_every_radio_is_known(full):
    before = full.read_bytes()
    said = setup(full, ALL)
    assert "already says this; nothing to write" in said and "Changes:" not in said
    assert full.read_bytes() == before and not list(full.parent.glob("*.bak"))
    # The same for answers on the terminal, when nothing is new.
    setup(full, ALL, "")  # the XB-200; no SpyVerter, another converter is fitted
    assert full.read_bytes() == before


def test_a_new_radio_is_added_and_all_the_rest_stays(full):
    before = full.read_text()
    said = setup(full, [*ALL, THIRD])
    came, went = came_and_went(before, full.read_text())
    assert went == []
    assert came == [
        "  rtl:     {match: {driver: rtlsdr, serial: '00000003'}}",
        "  aprs:    {device: rtl, run: decoder, decoder: direwolf, freq: 144.8M}",
    ]
    assert "New: radio rtl, station aprs" in said and "Goes" not in said
    assert "+  aprs:" in said and "Everything else stays" in said
    assert [p.read_text() for p in full.parent.glob("*.bak")] == [before]
    # A second run has nothing to add.
    after = full.read_bytes()
    assert "nothing to write" in setup(full, [*ALL, THIRD])
    assert full.read_bytes() == after


def test_a_new_kind_of_radio_gets_its_stations_under_free_names(full):
    text = re.sub(r"  (hackrf|explore): .*\n", "", full.read_text()).replace(
        "sensors:", "hackrf-web:"
    )
    write(full, text)
    setup(full, ALL)
    conf = cfg.load(full)
    assert conf.devices["hackrf"].match == {"driver": "hackrf"}
    assert conf.stations["hackrf-web"].device == "nesdr"
    assert conf.stations["hackrf-web-2"].device == "hackrf"


def test_a_radio_without_stations_gets_some(full):
    write(full, full.read_text().replace("  explore: {device: hackrf, run: free}\n", ""))
    said = setup(full, ALL)
    assert "New: stations explore, hackrf-web" in said and "radio" not in said.split("New:")[1][:40]


def test_who_may_write_the_file_stays(full):
    """`chmod g+w` for the dashboard's station editing (docs/dashboard.md)."""
    full.chmod(0o664)
    mode = stat.S_IMODE(full.stat().st_mode)
    setup(full, [*ALL, THIRD])
    now = full.stat()
    assert stat.S_IMODE(now.st_mode) == mode
    if hasattr(os, "chown") and os.geteuid() == 0:
        os.chown(full, 12, 34)
        setup(full, [*ALL, THIRD], callsign="HB9ABC")
        assert (full.stat().st_uid, full.stat().st_gid) == (12, 34)


def test_a_change_made_while_setup_asks_is_not_lost(full):
    text = full.read_text().replace("  explore: {device: hackrf, run: free}\n", "")
    write(full, text)

    def ask(prompt):
        if prompt.startswith("Write"):  # the dashboard, or an editor, meanwhile
            write(full, text + "# mine\n")
        return ""

    out = io.StringIO()
    backend = SimulatedBackend(copy.deepcopy(ALL))
    assert wizard.run_setup(args(full.parent, config=str(full)), out, ask=ask, backend=backend) == 2
    assert "was changed meanwhile" in out.getvalue() and "Nothing written" in out.getvalue()
    assert full.read_text() == text + "# mine\n" and not list(full.parent.glob("*.bak"))


def test_a_file_that_cannot_be_written_is_said(full, monkeypatch):
    """`sdrbox setup` without sudo ended in a traceback after the last question."""
    before = full.read_bytes()

    def denied(*_):
        raise PermissionError(13, "Permission denied", str(full))

    monkeypatch.setattr(wizard.shutil, "copy2", denied)
    said = setup(full, [*ALL, THIRD], code=2)
    assert "sudo" in said and said.splitlines()[-1].startswith("error: [Errno 13]")
    assert full.read_bytes() == before


@pytest.mark.skipif(wizard.WINDOWS, reason="a link needs rights there")
def test_a_link_to_the_file_stays_a_link(full, tmp_path):
    """/etc/sdrbox/stations.yaml may point into somebody's repository."""
    repo = tmp_path / "repo"
    repo.mkdir()
    real = full.rename(repo / "stations.yaml")
    full.symlink_to(real)
    before = real.read_text()
    setup(full, [*ALL, THIRD])
    assert full.is_symlink() and "aprs:" in real.read_text()
    assert [p.read_text() for p in full.parent.glob("*.bak")] == [before]


def test_a_file_from_windows_stays_one(full):
    """Line ends and the byte order mark that Notepad writes."""
    text = full.read_text().replace("xb200: auto1db", "xb200: auto")
    full.write_bytes(b"\xef\xbb\xbf" + text.replace("\n", "\r\n").encode())
    setup(full, [*ALL, THIRD], xb200_serial=BLADE["serial"])
    after = full.read_bytes()
    note = f"# XB-200 confirmed for Classic serial {BLADE['serial']}\r\n"
    assert after.startswith(b"\xef\xbb\xbf# The box on the attic.") and note.encode() in after
    assert after.count(b"\r\n") == after.count(b"\n") == text.count("\n") + 3
    assert "nothing to write" in setup(full, [*ALL, THIRD])


def test_the_dashboard_and_setup_leave_each_other_alone(full):
    """A station edited on the dashboard is as good as one written by hand, and the
    note about the XB-200 survives the edit, so --yes goes on working."""
    write(full, full.read_text().replace("xb200: auto1db", "xb200: auto"))
    assert "--xb200-serial" in setup(full, ALL, code=2)
    setup(full, ALL, xb200_serial=BLADE["serial"])
    assert f"# XB-200 confirmed for Classic serial {BLADE['serial']}\n" in full.read_text()
    fields = {"device": "airspy", "run": "recorder", "freq": "145.8M", "autostart": False}
    editor.StationsFile(full).upsert("iss", fields)
    after = full.read_text()
    assert "# The one on the mast." in after
    assert "nothing to write" in setup(full, ALL)
    assert full.read_text() == after


# -- radios that are not plugged in ------------------------------------------------


def test_an_unplugged_radio_stays_with_a_warning(full):
    before = full.read_bytes()
    said = setup(full, [MAST, AIRSPY, BLADE, HACKRF])
    assert full.read_bytes() == before
    assert (
        "WARNING: nesdr (rtlsdr 00000002) is not plugged in. "
        "It stays in the file, with its station sensors" in said
    )
    # A radio of another box is no radio that is missing here.
    assert "far" not in said


def test_the_owner_can_say_that_a_radio_is_gone(full):
    text = full.read_text().replace("radios: [nesdr]", "radios: [mast]")
    write(full, text.replace("tdoa_node: {device: nesdr", "tdoa_node: {device: mast"))
    said = setup(full, [MAST, AIRSPY, BLADE, HACKRF], "n", "", "")
    assert "Goes: radio nesdr, station sensors" in said and "-  nesdr:" in said
    conf = cfg.load(full)
    assert "nesdr" not in conf.devices and "sensors" not in conf.stations
    assert conf.stations["adsb"].gain == 28


def test_a_radio_that_something_else_needs_cannot_go(full):
    before = full.read_text()
    said = setup(full, [MAST, NESDR, BLADE, HACKRF], "n", "")
    assert "It stays, because something else needs it" in said
    assert full.read_text() == before


def test_a_driver_named_in_the_file_is_looked_for(tmp_path, monkeypatch):
    from sdrbox import cli, inventory

    backend, asked = object.__new__(inventory.SoapyBackend), []

    def scan(*, local_drivers):
        asked.append(local_drivers)
        return [Device("lime", "L1")] if "lime" in local_drivers else [Device("hackrf", "1")]

    monkeypatch.setattr(backend, "enumerate", scan)
    monkeypatch.setattr(cli, "make_backend", lambda simulate: backend)
    text = "devices: {l: {match: {driver: lime}}}\nstations: {s: {device: l, run: free}}\n"
    path = write(tmp_path / "stations.yaml", text)
    out = io.StringIO()
    assert wizard.run_setup(args(tmp_path, simulate=None, yes=True), out) == 0
    assert asked == [(*inventory.LOCAL_DRIVERS, "lime")]
    assert "not plugged in" not in out.getvalue() and path.read_text() == text


# -- which radio is which ----------------------------------------------------------

ONE_STICK = """\
devices:
  nesdr: {match: {driver: rtlsdr}, ppm: 3}   # the only stick
stations:
  adsb: {device: nesdr, run: decoder, decoder: readsb, freq: 1090M}
"""


def test_a_second_stick_is_told_from_the_first(tmp_path):
    path = write(tmp_path / "stations.yaml", ONE_STICK)
    said = setup(path, [MAST, NESDR])
    assert "Which radio is nesdr of the stations file?" in said
    conf = cfg.load(path)
    # The one named after it keeps the entry, now by its serial. ADS-B is not
    # started twice: the new stick takes the next job.
    assert conf.devices["nesdr"].match["serial"] == "00000002" and conf.devices["nesdr"].ppm == 3
    assert conf.devices["rtl"].match["serial"] == "00001090"
    assert conf.stations["ism"].device == "rtl" and conf.stations["adsb"].device == "nesdr"
    assert "# the only stick" in path.read_text()
    after = path.read_text()
    assert "nothing to write" in setup(path, [MAST, NESDR]) and path.read_text() == after
    # On the terminal the owner decides.
    write(path, ONE_STICK)
    setup(path, [MAST, NESDR], "1", "")
    assert cfg.load(path).devices["nesdr"].match["serial"] == "00001090"


def test_a_new_stick_while_another_is_away_is_matched_by_serial(tmp_path):
    text = ONE_STICK.replace("{driver: rtlsdr}", '{driver: rtlsdr, serial: "00000002"}')
    path = write(tmp_path / "stations.yaml", text)
    said = setup(path, [THIRD])
    # By its driver alone it would also be the first one, once that is back.
    assert cfg.load(path).devices["rtl"].match["serial"] == "00000003"
    assert "WARNING: nesdr" in said
    # ADS-B is the job of the one that is away; the new one does something else.
    assert cfg.load(path).stations["ism"].device == "rtl"
    assert all(r.device for r in cfg.resolve(cfg.load(path), sim(THIRD, NESDR)).values())


def sim(*radios):
    return [Device.from_kwargs(r) for r in radios]


@pytest.mark.parametrize("field", ["label", "device_id"])
def test_setup_keeps_the_actual_identifier_when_a_second_radio_arrives(tmp_path, field):
    first = {"driver": "rtlsdr", field: "001"}
    second = {"driver": "rtlsdr", field: "002"}
    path = tmp_path / "stations.yaml"
    setup(path, [first])
    setup(path, [first, second])
    conf = cfg.load(path)
    assert [s.match for s in conf.devices.values()] == [first, second]
    assert all(r.device for r in cfg.resolve(conf, sim(first, second)).values())
    assert "nothing to write" in setup(path, [second, first])


@pytest.mark.parametrize("field", ["label", "device_id"])
@pytest.mark.parametrize("windows", [False, True])
def test_setup_preserves_an_old_serial_entry_without_adding_a_duplicate(
    tmp_path, monkeypatch, field, windows
):
    monkeypatch.setattr(wizard, "WINDOWS", windows)
    text = ONE_STICK.replace("{driver: rtlsdr}", '{driver: rtlsdr, serial: "001"}')
    path = write(tmp_path / "stations.yaml", text)
    stick = {"driver": "rtlsdr", field: "001"}
    said = setup(path, [stick], new_stations=True)
    assert "required serial" in said
    assert path.read_text() == text
    setup(path, [stick, HACKRF])
    conf = cfg.load(path)
    assert list(conf.devices) == ["nesdr", "hackrf"]
    assert conf.devices["nesdr"].match == {"driver": "rtlsdr", "serial": "001"}
    assert conf.stations["adsb"].device == "nesdr"


def test_unverified_inventory_row_still_counts_for_web_station_uniqueness(tmp_path):
    path = write(
        tmp_path / "stations.yaml",
        'devices: {saved: {match: {driver: airspyhf, serial: "abc"}}}\n',
    )
    radios = [{"driver": "airspyhf", "label": "abc"}, {"driver": "airspyhf", "serial": "ABC"}]
    setup(path, radios)
    conf = cfg.load(path)
    assert list(conf.devices) == ["saved", "airspyhf"]
    assert conf.devices["airspyhf"].match == {"driver": "airspyhf", "serial": "ABC"}
    assert [s.run for s in conf.stations.values()] == ["free"]


def test_ambiguous_radios_without_identifiers_do_not_overwrite_setup(tmp_path):
    path = write(tmp_path / "stations.yaml", ONE_STICK)
    radios = [{"driver": "rtlsdr"}, {"driver": "rtlsdr", "serial": "002"}]
    assert "cannot distinguish" in setup(path, radios, code=2)
    assert path.read_text() == ONE_STICK


def test_a_stick_can_take_the_place_of_a_broken_one(tmp_path):
    text = ONE_STICK.replace("{driver: rtlsdr}", '{driver: rtlsdr, serial: "00000002"}')
    path = write(tmp_path / "stations.yaml", text)
    said = setup(path, [THIRD], "2", "y")
    conf = cfg.load(path)
    assert list(conf.devices) == ["nesdr"] and list(conf.stations) == ["adsb"]
    assert conf.devices["nesdr"].match["serial"] == "00000003"
    assert "ppm 3 is of the radio before" in said


def test_after_rtl_serial_the_sticks_keep_their_names(tmp_path):
    """What the wizard itself asks for: two sticks with one serial, then one gets its own."""
    path = tmp_path / "stations.yaml"
    same = [{**MAST, "serial": "00000001"}, {**NESDR, "serial": "00000001"}]
    said = setup(path, same)
    assert "sdrbox rtl-serial" in said
    first = path.read_text()
    assert "nothing to write" in setup(path, same) and path.read_text() == first
    setup(path, [MAST, same[1]])
    conf = cfg.load(path)
    assert {n: d.match["serial"] for n, d in conf.devices.items()} == {
        "rtl": "00001090",
        "nesdr": "00000001",
    }
    assert all(r.device for r in cfg.resolve(conf, sim(MAST, same[1])).values())


# -- what is asked for ---------------------------------------------------------------


def test_a_spyverter_comes_and_goes_with_the_answer(tmp_path):
    path = tmp_path / "stations.yaml"
    setup(path, [AIRSPY])
    text = path.read_text().replace("run: openwebrx,", "run: openwebrx, rate: 10M,")
    write(path, text)
    setup(path, [AIRSPY], "y", "")
    assert cfg.load(path).devices["airspy"].upconverter == 120_000_000
    fitted = path.read_text()
    setup(path, [AIRSPY], "")  # yes is now the default
    assert path.read_text() == fitted
    setup(path, [AIRSPY], spyverter=False)
    assert path.read_text() == text


def test_another_converter_stays(full):
    setup(full, ALL, spyverter=False)
    assert cfg.load(full).devices["airspy"].upconverter == 125_000_000
    assert full.read_text() == EVERYTHING.read_text()
    setup(full, ALL, spyverter=True)
    assert "clock: external, upconverter: spyverter}  # Ham It Up" in full.read_text()


def test_an_xb200_in_doubt_is_asked_and_noted(full):
    auto = full.read_text().replace("xb200: auto1db", "xb200: auto")
    write(full, auto)
    # Yes: only the note is new. The other option of the radio stays.
    setup(full, ALL, "y", "")
    came, went = came_and_went(auto, full.read_text())
    assert went == [] and came == [f"# XB-200 confirmed for Classic serial {BLADE['serial']}"]
    assert "nothing to write" in setup(full, ALL)
    # No: the option goes, and the note with it.
    setup(full, ALL, xb200=False)
    assert cfg.load(full).devices["blade"].options == {"metadata": "1"}
    assert "XB-200 confirmed" not in full.read_text() and "# J62 is open" not in full.read_text()
    write(full, auto)
    said = setup(full, ALL, "", "")  # the default for one in doubt is no
    assert cfg.load(full).devices["blade"].options == {"metadata": "1"}
    assert "xb200 taken out" in said


def test_only_a_new_xb200_is_looked_at(full, monkeypatch):
    """bladeRF-cli needs the radio for itself. One that is confirmed already may be
    at work, and nothing about it changes."""
    asked = []
    monkeypatch.setattr(wizard, "_check_xb200", lambda conf, names, out: asked.append(names))
    setup(full, [*ALL, THIRD], simulate=None)
    setup(full, ALL, "", "", simulate=None)  # the same with a person
    setup(full, ALL, xb200=True, simulate=None)
    assert asked == [[], [], ["blade"]]


def test_an_xb200_in_doubt_that_is_away_is_left_alone(full):
    auto = full.read_text().replace("xb200: auto1db", "xb200: auto")
    write(full, auto)
    said = setup(full, [MAST, NESDR, AIRSPY, HACKRF])
    assert full.read_text() == auto and "nobody confirmed its XB-200" in said
    setup(full, [MAST, NESDR, AIRSPY, HACKRF], xb200=False)
    assert full.read_text() == auto


def test_new_stations_replace_those_of_the_radios_here(full):
    write(full, re.sub(r"schedules:\n(  .*\n)+", "", full.read_text()))
    before = cfg.load(full)
    said = setup(full, [MAST, AIRSPY, BLADE, HACKRF], new_stations=True)
    after = cfg.load(full)
    assert "Goes: stations hf-night, wide" in said
    # The radios, a station on one that is away and one on another box are not touched.
    assert after.devices == before.devices and after.sections == before.sections
    for name in ("sensors", "garden"):
        assert after.stations[name] == before.stations[name]
    assert after.stations["adsb"].gain is None and "hf" in after.stations
    text = full.read_text()
    setup(full, [MAST, AIRSPY, BLADE, HACKRF], new_stations=True)
    assert full.read_text() == text


def test_new_stations_that_would_break_a_schedule_are_refused(full):
    before = full.read_text()
    said = setup(full, ALL, code=2, new_stations=True)
    assert "schedules" in said and "Nothing written" in said and full.read_text() == before


# -- the call and the place ------------------------------------------------------------


def test_a_call_changes_only_its_own_two_values(full):
    before = full.read_text()
    setup(full, ALL, callsign="HB9XYZ")
    assert full.read_text() == before
    setup(full, ALL, callsign="F4ABC")
    came, went = came_and_went(before, full.read_text())
    assert went == ["  country: CH", "  callsign: HB9XYZ"]
    assert came == ["  country: FR", "  callsign: F4ABC"]
    # abroad_as and the regions are the owner's.
    conf = cfg.load(full)
    assert conf.sections["licence"]["abroad_as"] == "W6" and conf.sections["regions"] == [
        "FR",
        "CH",
    ]


def test_a_call_from_abroad_puts_that_place_first(full):
    setup(full, ALL, callsign="DL/HB9XYZ")
    assert "regions: [DE, FR, CH]   # we listen to France first" in full.read_text()
    assert cfg.load(full).sections["licence"]["callsign"] == "HB9XYZ"
    after = full.read_text()
    assert "nothing to write" in setup(full, ALL, callsign="DL/HB9XYZ")
    assert full.read_text() == after


def test_aprs_that_stays_on_the_old_frequency_is_told(tmp_path):
    path = tmp_path / "stations.yaml"
    setup(path, [MAST, NESDR, THIRD])
    said = setup(path, [MAST, NESDR, THIRD], callsign="W1ABC")
    assert "APRS is on 144.390 MHz here; station aprs stays on 144.800 MHz" in said
    said = setup(path, [MAST, NESDR, THIRD], new_stations=True)
    assert cfg.load(path).stations["aprs"].freq == 144_390_000


def test_the_treble_of_fm_stations_is_told(tmp_path):
    fm = "{device: nesdr, run: sdrdsp, command: rx, mode: %s, freq: 98.1M, autostart: false%s}"
    lines = [("fm", "wbfm", ""), ("own", "wbfm", ", deemphasis: 50"), ("voice", "nbfm", "")]
    text = ONE_STICK + "".join(f"  {n}: {fm % (mode, more)}\n" for n, mode, more in lines)
    path = write(tmp_path / "stations.yaml", text)
    said = setup(path, [NESDR], callsign="W1ABC")
    assert "treble for 75 µs here, not 50: station fm from the next start on" in said
    assert "treble for 75 µs here: station own with a `deemphasis:` of its own" in said
    assert not [x for x in said.splitlines() if "treble" in x and "voice" in x]
    said = setup(path, [NESDR], callsign="K1ABC")  # the same country
    assert "has the treble" not in said


def test_decoders_are_tuned_where_the_position_is(tmp_path, monkeypatch, places):
    """The country is that of the saved position, not of the licence (regions.plan)."""
    own = tmp_path / "location.yaml"
    own.write_text("lat: 35.68\nlon: 139.69\n")
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(own))
    places[35.68, 139.69] = "JP"
    path = tmp_path / "stations.yaml"
    setup(path, [MAST, NESDR, THIRD], callsign="HB9XYZ", country="CH")
    assert cfg.load(path).stations["aprs"].freq == 144_800_000  # a call that sits in CH: [CH]
    path.unlink()
    monkeypatch.setattr(regions, "near", lambda *_at: [("ITU3", "Japan, where the position is")])
    setup(path, [MAST, NESDR, THIRD], callsign="HB9XYZ")
    assert cfg.load(path).sections["regions"] == ["ITU3"]
    assert cfg.load(path).stations["aprs"].freq == 144_660_000


HERE = "location: {lat: 47.56, lon: 7.59}\n"
BASEL = [("CH", "Switzerland, where the position is"), ("DE", "Germany, 2 km away")]


def test_regions_are_suggested_from_the_position(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(regions, "near", lambda *at: asked.append(at) or BASEL)
    path = write(tmp_path / "stations.yaml", ONE_STICK + HERE)
    said = setup(path, [NESDR], "n")
    assert asked == [(47.56, 7.59)] and path.read_text() == ONE_STICK + HERE
    assert "DE    Germany, 2 km away" in said
    setup(path, [NESDR], "y", "")
    assert path.read_text() == ONE_STICK + HERE + "\nregions: [CH, DE]\n"
    # --yes takes them and says which and why.
    write(path, ONE_STICK + HERE)
    said = setup(path, [NESDR])
    assert "CH    Switzerland, where the position is" in said and "Receive in CH, DE? yes" in said
    assert cfg.load(path).sections["regions"] == ["CH", "DE"]


def test_a_list_in_the_file_is_added_to_only_when_told_so(tmp_path, monkeypatch):
    monkeypatch.setattr(regions, "near", lambda *_at: BASEL)
    mine = ONE_STICK + HERE + "regions: [CH]   # quiet\n"
    path = write(tmp_path / "stations.yaml", mine)
    assert "Add DE to regions: [CH]? no" in setup(path, [NESDR]) and path.read_text() == mine
    setup(path, [NESDR], "y", "")
    assert path.read_text() == mine.replace("[CH]", "[CH, DE]")


def test_the_position_goes_before_the_licence_but_not_before_the_call(tmp_path, monkeypatch):
    monkeypatch.setattr(regions, "near", lambda *_at: [("FR", "France, where the position is")])
    path = write(tmp_path / "stations.yaml", ONE_STICK + HERE)
    setup(path, [NESDR], callsign="HB9XYZ")
    conf = cfg.load(path)
    assert conf.sections["regions"] == ["FR"] and conf.sections["licence"]["country"] == "CH"
    write(path, ONE_STICK + HERE)
    said = setup(path, [NESDR], callsign="I/HB9XYZ")
    assert cfg.load(path).sections["regions"] == ["IT"] and "set the position again" in said
    # Not from the position: then the licence decides, as without a position.
    write(path, ONE_STICK + HERE)
    setup(path, [NESDR], "n", "", callsign="HB9XYZ")
    assert cfg.load(path).sections["regions"] == ["CH"]


def test_a_position_that_cannot_be_used_stops_nothing(tmp_path, monkeypatch):
    path = write(tmp_path / "stations.yaml", ONE_STICK + "location: {lat: north, lon: 8}\n")
    assert "no regions suggested" in setup(path, [NESDR])

    def fails(*_at):
        raise PanelError("sdrdsp is not installed")

    from sdrbox.invent import PanelError

    monkeypatch.setattr(regions, "near", fails)
    write(path, ONE_STICK + HERE)
    assert "sdrdsp is not installed" in setup(path, [NESDR])
    assert path.read_text() == ONE_STICK + HERE


def test_the_position_of_the_packaged_example_is_nobodys(
    tmp_path, monkeypatch, example_config_path
):
    monkeypatch.setattr(regions, "near", lambda *_at: pytest.fail("asked"))
    for name in ("stations.yaml", "pristine.yaml"):
        write(tmp_path / name, example_config_path.read_text())
    setup(tmp_path / "stations.yaml", [NESDR])
    assert set(yaml.safe_load((tmp_path / "stations.yaml").read_text())) == {"devices", "stations"}


# -- files that cannot be changed as they are --------------------------------------------


def test_a_wrong_file_is_never_written_over(full):
    for text in (
        full.read_text() + "devices: [\n",
        full.read_text().replace("station: meteor", "station: gone"),
        "devices: {a: {}}\n",
        "- a list\n",
        "#" * (wizard.MAX_FILE + 1),
    ):
        write(full, text)
        said = setup(full, ALL, code=2, xb200=False)
        assert "error:" in said and full.read_text() == text


def test_a_layout_that_must_be_written_anew_says_so(tmp_path):
    text = (
        "# mine\ndevices:\n  r: &r {match: {driver: airspy}}\n  s: *r\n"
        "stations: {a: {device: r, run: free}}\n"
    )
    path = write(tmp_path / "stations.yaml", text)
    said = setup(path, [AIRSPY, HACKRF], spyverter=True)
    conf = cfg.load(path)
    assert "only the backup has its comments" in said and "# mine" not in path.read_text()
    assert conf.devices["r"].upconverter == 120_000_000 and conf.devices["s"].upconverter == 0


# -- Windows and small boxes -------------------------------------------------------------


def test_on_windows_only_a_new_radio_gets_stations(tmp_path, monkeypatch):
    monkeypatch.setattr(wizard, "WINDOWS", True)
    path = tmp_path / "stations.yaml"
    setup(path, [NESDR])
    first = path.read_text().replace("freq: 433.92M", "freq: 868.3M, gain: 20")
    write(path, "# mine\n" + first)
    setup(path, [NESDR, HACKRF])
    conf = cfg.load(path)
    assert conf.stations["ism"].freq == 868_300_000 and conf.stations["ism"].gain == 20
    assert conf.stations["ism-2"].device == "hackrf" and not conf.stations["ism-2"].autostart
    assert path.read_text().startswith("# mine\n")
    after = path.read_text()
    setup(path, [NESDR, HACKRF])
    assert path.read_text() == after


def test_find_radios_starts_anew_only_over_the_example(tmp_path, monkeypatch):
    """The dashboard's button runs `--firstboot`: a file somebody changed is not touched."""
    monkeypatch.setattr(wizard, "WINDOWS", True)
    path = write(tmp_path / "stations.yaml", EVERYTHING.read_text())
    said = setup(path, [*ALL, THIRD], firstboot=True)
    assert "edited by hand; keeping it" in said and path.read_text() == EVERYTHING.read_text()


def test_a_pi_keeps_what_its_radios_do(full, monkeypatch):
    monkeypatch.setenv("SDRBOX_BOARD", "pi3")
    write(full, full.read_text().replace("xb200: auto1db", "xb200: auto"))
    before = full.read_text()
    said = setup(full, [*ALL, THIRD])  # a third stick is one too many for its USB
    came, went = came_and_went(before, full.read_text())
    assert went == [] and "  rtl-free: {device: rtl, run: free}" in came
    assert "Raspberry Pi 3" in said


# -- any file of this kind, any radios ------------------------------------------------------

RADIOS = {
    "stick": ({"driver": "rtlsdr", "serial": "00000002"}, {"ppm": 2.5, "bias_tee": True}),
    "rtl-v3": ({"driver": "rtlsdr", "serial": "00000001"}, {}),
    "nesdr": ({"driver": "rtlsdr", "serial": "00000001"}, {"options": {"direct_samp": 2}}),
    "any": ({"driver": "rtlsdr"}, {}),
    "airspy": ({"driver": "airspy"}, {"clock": "external", "upconverter": "spyverter"}),
    "blade": ({"driver": "bladerf", "serial": BLADE["serial"]}, {"options": {"xb200": "144M"}}),
    "pi": ({"driver": "airspy", "node": "pi4"}, {}),
}
POOL = [*ALL, THIRD, {**MAST, "serial": "00000001"}, {**NESDR, "serial": "00000001"},
        {"driver": "lime", "serial": "1"}, {**AIRSPY, "serial": "b2"}]  # fmt: skip


@st.composite
def boxes(draw):
    """A stations file, by hand or by a program, and the radios that are plugged in."""
    names = draw(st.lists(st.sampled_from(sorted(RADIOS)), unique=True, max_size=5))
    devices = {n: {"match": dict(RADIOS[n][0]), **copy.deepcopy(RADIOS[n][1])} for n in names}
    stations = {}
    for n in names:
        for job in draw(st.lists(st.sampled_from(["adsb", "aprs", "mine"]), max_size=2)):
            stations.setdefault(job, {"device": n, **{
                "adsb": {"run": "decoder", "decoder": "readsb", "freq": "1090M", "gain": 30},
                "aprs": {"run": "decoder", "decoder": "aprs", "freq": 144800000},
                "mine": {"run": "openwebrx", "profiles": ["2m", "70cm"]},
            }[job], "autostart": False})  # fmt: skip
    data = {"devices": devices, "stations": stations}
    if draw(st.booleans()):
        data |= {"regions": ["CH"], "store": {"retention_days": 3}, "licence": {"country": "CH"}}
    text = yaml.safe_dump(
        data, sort_keys=False, default_flow_style=draw(st.sampled_from([None, False]))
    )
    radios = draw(st.lists(st.sampled_from(POOL), max_size=6, unique_by=lambda r: r["label"]
                           if r["serial"] == "00000001" else r["serial"]))  # fmt: skip
    return "# mine\n" + text, radios


@pytest.mark.property
@given(boxes(), st.sampled_from([None, "HB9XYZ", "F/HB9XYZ"]))
def test_twice_changes_nothing_and_nothing_is_lost(tmp_path_factory, box, call):
    text, radios = box
    path = write(tmp_path_factory.mktemp("box") / "stations.yaml", text)
    if not radios:
        assert "No radios" in setup(path, radios, code=1, callsign=call)
        assert path.read_text() == text
        return
    setup(path, radios, callsign=call)
    once = path.read_text()
    said = setup(path, radios, callsign=call)
    assert path.read_text() == once and "nothing to write" in said
    old, new = yaml.safe_load(text), yaml.safe_load(once)
    # Stations stay word for word, radios but for the serial that tells two apart.
    assert {n: new["stations"][n] for n in old["stations"]} == old["stations"]
    for name, entry in old["devices"].items():
        now = new["devices"][name]
        assert {**now, "match": 0} == {**entry, "match": 0}
        assert {**entry["match"], "serial": now["match"].get("serial")}.items() >= (
            now["match"].items()
        )
    assert once.startswith("# mine\n")
    assert set(old) <= set(new) and new.get("store") == old.get("store")
    # Every radio plugged in is in the file now.
    conf = cfg.parse(new)
    assert cfg.unconfigured(conf, sim(*radios)) == []


# -- the outlines of sdrdsp, as the wizard asks for them ---------------------------------------


@pytest.mark.checkout
@pytest.mark.parametrize(
    "at,want",
    [
        ((47.56, 7.59), ["CH", "FR", "DE"]),  # Basel
        ((45.75, 4.85), ["FR"]),  # Lyon: no border within 50 km
        ((43.70, -79.42), ["ITU2", "US"]),  # Toronto: Canada has no file of its own
        ((49.20, -2.13), ["GB", "FR"]),  # Jersey goes by the British rules
        ((52.23, 21.01), []),  # Warsaw: neither a file nor another plan
        ((30.0, -30.0), []),  # at sea
    ],
)
def test_regions_near_a_position(monkeypatch, at, want):
    monkeypatch.undo()  # the real regions.near
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(ROOT))
    got = regions.near(*at)
    assert [code for code, _why in got] == want
    if want:
        assert "where the position is" in got[0][1]
    if want == ["CH", "FR", "DE"]:
        assert "2 km away" in got[1][1]
        conf = cfg.Config({}, {}, sections={"regions": want})
        assert regions.plan(conf).country == "CH"
