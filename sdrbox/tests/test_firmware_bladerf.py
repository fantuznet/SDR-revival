import dataclasses
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fake_bladerf_cli import image
from sdrbox.cli import main

from sdrbox import firmware as fw
from sdrbox import firmware_bladerf as blade

SERIAL = "f12ce1037830a1b27f3ceeba1f521413"

PROBE = f"""
  Description:    Nuand bladeRF
  Backend:        libusb
  Serial:         {SERIAL}
  USB Bus:        2
  USB Address:    9
"""


def info(
    size=115,
    fw_version="1.6.1-git-b7e6642",
    fpga="0.15.0 (configured by USB host)",
    lib="2.5.0-0.2023.02-4build1",
    speed="SuperSpeed",
):
    return f"""
  Board:                    Nuand bladeRF (bladerf1)
  Serial #:                 {SERIAL}
  VCTCXO DAC calibration:   0x9f50
  FPGA size:                {size} KLE
  FPGA loaded:              yes
  Flash size:               32 Mbit (assumed)
  USB bus:                  2
  USB address:              9
  USB speed:                {speed}
  Backend:                  libusb
  Instance:                 0


  bladeRF-cli version:        1.9.0-0.2023.02-4build1
  libbladeRF version:         {lib}

  Firmware version:           {fw_version}
  FPGA version:               {fpga}
"""


def runner(info_text=None, probe=PROBE, recover="", fail_on=()):
    calls = []

    def run(argv, timeout):
        calls.append(list(argv))
        if argv[0] != "bladeRF-cli":
            return 127, f"({argv[0]} is not installed)"
        if argv[1:] == ["-p"]:
            return (0, probe) if probe else (1, "No devices are available.")
        if argv[1:] == ["-e", "recover"]:
            return 0, recover
        if argv[1:] == ["--lib-version"]:
            return 0, "2.5.0-0.2023.02-4build1"
        if "info" in argv:
            return (0, info_text) if info_text is not None else (0, info())
        if any(f in argv for f in fail_on):
            return 1, "Failed"
        if argv[-1].startswith("flash_backup "):
            _, path, region = argv[-1].split()
            Path(path).write_bytes(image(region, serial=SERIAL))
            return 0, "Done reading 1 page"
        return 0, ""

    run.calls = calls
    return run


def sha(b):
    return hashlib.sha256(b).hexdigest()


IMG = {"x40": b"X40", "x115": b"X115", "xA4": b"XA4", "xA5": b"XA5", "xA9": b"XA9", "fx3": b"FX3"}


@pytest.fixture
def catalogue(monkeypatch, tmp_path):
    """Small catalogue whose pins match fake images; downloads served from memory."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(fw, "usb_devices", lambda sysfs=None: [])
    fx3 = dataclasses.replace(
        blade.FX3,
        versions=(
            blade.Version("v2.6.0", "2025", {"fx3": (3, sha(b"FX3"))}, "2.6.0", "/fx3/f260.img"),
            blade.Version("v2.4.0", "2021", {"fx3": (0, sha(b"FX3"))}, "2.4.0", "/fx3/f240.img"),
            blade.Version("v2.0.0", "2016", {"fx3": (0, sha(b"FX3"))}, "1.0.0", "/fx3/f200.img"),
        ),
    )
    sums = {k: (0, sha(v)) for k, v in IMG.items() if k != "fx3"}
    hosted = dataclasses.replace(
        blade.HOSTED,
        versions=(
            blade.Version("v0.16.0", "2025", sums, "2.6.0", "/fpga/v0.16.0/hosted{size}.rbf"),
            blade.Version(
                "v0.15.3", "2023", sums, "2.5.0", "/fpga/v0.15.3/hosted{size}.rbf", fx3="2.4.0"
            ),
        ),
    )
    adsb = dataclasses.replace(
        blade.ADSB,
        versions=(blade.Version("2021.09", "2021", sums, "2.0.0", "/fpga/adsb{size}.rbf"),),
    )
    wiphy = dataclasses.replace(
        blade.WIPHY,
        versions=(
            blade.Version("v0.15.3", "2023", {"xA9": sums["xA9"]}, "2.5.0", "/fpga/wlan{size}.rbf"),
        ),
    )
    targets = {t.name: t for t in (fx3, hosted, adsb, wiphy)}
    monkeypatch.setattr(blade, "TARGETS", targets)
    monkeypatch.setattr(blade, "FX3", fx3)
    monkeypatch.setattr(blade, "HOSTED", hosted)
    seen = []

    def fetch(url):
        seen.append(url)
        name = url.rsplit("/", 1)[1]
        if name.startswith("f"):
            return b"FX3"
        for k, v in IMG.items():
            if name.endswith(f"{k}.rbf"):
                return v
        raise AssertionError(url)

    fetch.seen = seen
    return SimpleNamespace(fetch=fetch, targets=targets)


def args(**kw):
    base = dict(
        target="bladerf-hosted",
        tag=None,
        sha256=None,
        file=None,
        serial=None,
        confirm=None,
        dry_run=False,
        no_backup=False,
        backup_dir=None,
        size=None,
        dest=None,
        ignore_bundle=False,
        offline=True,
        json=False,
        run=False,
        radio="bladerf",
        kind=None,
        any_radio=False,
        member=None,
        board=None,
        portapack=None,
        replace_mayhem=False,
        limit=8,
    )
    base.update(kw)
    return SimpleNamespace(**base)


# ------------------------------------------------------------ parsing


def test_parse_probe_and_info():
    assert blade.parse_probe(PROBE) == [SERIAL]
    assert blade.parse_probe("No devices are available.") == []
    r = blade.parse_info(SERIAL, info())
    assert r.kind == "bladerf" and r.serial == SERIAL
    assert r.revision == "x115" and r.board == "bladeRF 1 x115"
    assert r.firmware == "1.6.1" and r.fpga == "0.15.0" and r.fpga_source == "host"
    assert r.tools == "2.5.0" and r.usb_speed == "SuperSpeed"
    a9 = blade.parse_info(SERIAL, info(size=301, fpga="0.16.0 (configured from SPI flash)"))
    assert a9.revision == "xA9" and a9.board.startswith("bladeRF 2.0 micro")
    assert a9.fpga_source == "flash"
    bare = blade.parse_info(SERIAL, info(fpga="Unknown (FPGA not loaded)"))
    assert bare.fpga == "" and any("not loaded" in n for n in bare.notes)


def test_lsusb_shows_recovery_and_old_firmware():
    radios = blade.parse_lsusb(
        "Bus 001 Device 007: ID 04b4:00f3 Cypress WestBridge\n"
        "Bus 002 Device 008: ID 1d50:6066 OpenMoko, Inc.\n"
    )
    assert [r.kind for r in radios] == ["bladerf-boot", "bladerf-old"]


def test_detect_reports_a_busy_board():
    run = runner(info_text="")

    def busy(argv, timeout):
        if "info" in argv:
            return 1, "Failed to open device: Device or resource busy"
        return run(argv, timeout)

    radios, notes = blade.detect(busy)
    assert radios[0].firmware == "" and "could not open" in notes[0]
    with pytest.raises(fw.FirmwareError, match="could not open"):
        blade.guard(blade.HOSTED, radios[0], blade.HOSTED.versions[0], "load")


def test_default_version_follows_libbladerf():
    v, note = blade.default_version(blade.HOSTED, "2.5.0")
    assert v.tag == "v0.15.3" and "v0.16.0 is out" in note
    v, note = blade.default_version(blade.HOSTED, "2.6.0")
    assert v.tag == "v0.16.0" and note == ""
    v, note = blade.default_version(blade.FX3, "2.5.0")
    assert v.tag == "v2.4.0"
    v, note = blade.default_version(blade.FX3, "")
    assert v.tag == "v2.6.0" and "unknown" in note


def test_real_catalogue_is_well_formed():
    for t in blade.TARGETS.values():
        for v in t.versions:
            for key, (_length, digest) in v.files.items():
                assert len(digest) == 64 and int(digest, 16) >= 0
                assert key == "fx3" or key in blade.SIZES
                assert blade.url_of(v, "x40").startswith("https://www.nuand.com/")
    assert blade.WIPHY.sizes == ("xA9",)
    assert blade.ADSB.sizes == blade.SIZES and not blade.ADSB.can_flash
    assert blade.HOSTED.version("0.15.3").tag == "v0.15.3"
    with pytest.raises(fw.FirmwareError, match="no version"):
        blade.HOSTED.version("v9.9.9")


# ------------------------------------------------------------ guards


def radio(**kw):
    r = blade.parse_info(SERIAL, info(**kw))
    return r


def test_guard_refuses_what_does_not_fit():
    v16 = blade.HOSTED.versions[0]
    v153 = blade.HOSTED.versions[1]
    with pytest.raises(fw.FirmwareError, match="xA9"):
        blade.guard(blade.WIPHY, radio(), blade.WIPHY.versions[0], "load")
    with pytest.raises(fw.FirmwareError, match="runtime only"):
        blade.guard(blade.ADSB, radio(), blade.ADSB.versions[0], "flash")
    with pytest.raises(fw.FirmwareError, match=r"libbladeRF 2\.6\.0"):
        blade.guard(blade.HOSTED, radio(), v16, "load")
    warn = blade.guard(blade.HOSTED, radio(), v16, "load", ignore_bundle=True)
    assert any("libbladeRF" in w for w in warn)
    assert blade.guard(blade.HOSTED, radio(fw_version="2.4.0"), v153, "load") == []
    # FX3: too old for the normal path, too old an image for a 2.0 micro.
    with pytest.raises(fw.FirmwareError, match="bootloader"):
        blade.guard(blade.FX3, radio(fw_version="1.5.0"), blade.FX3.versions[1], "flash")
    with pytest.raises(fw.FirmwareError, match=r"2\.0 micro"):
        old = blade.Version("v2.0.0", "2016", {}, "1.0.0", "/fx3/x.img")
        blade.guard(blade.FX3, radio(size=49, fw_version="2.4.0"), old, "flash")
    with pytest.raises(fw.FirmwareError, match="erase-autoload"):
        blade.guard(
            blade.FX3,
            radio(fpga="0.15.0 (configured from SPI flash)"),
            blade.FX3.versions[1],
            "flash",
        )
    r = radio()
    r.users = ["readsb (pid 7)"]
    with pytest.raises(fw.FirmwareError, match="in use"):
        blade.guard(blade.HOSTED, r, v153, "load")


def test_fpga_newer_than_the_fx3_firmware_goes_with():
    """Max's x115 on 2026-12-24: FX3 2.2.0 and FPGA 0.6.0, asked for hosted v0.15.3."""
    old = radio(fw_version="2.2.0", fpga="0.6.0")
    v153 = blade.HOSTED.versions[1]
    with pytest.raises(fw.FirmwareError, match=r"FX3 firmware 2\.4\.0 or later.*has 2\.2\.0"):
        blade.guard(blade.HOSTED, old, v153, "flash")
    for action, ignore in (("flash", True), ("load", False)):
        warnings = blade.guard(blade.HOSTED, old, v153, action, ignore_bundle=ignore)
        assert any("flash bladerf-fx3" in w for w in warnings)
    # Every hosted image names the FX3 firmware it goes with; the unversioned ADS-B one cannot.
    assert all(v.fx3 for v in blade.HOSTED.versions) and not blade.ADSB.versions[0].fx3
    # FX3 before 2.3.1 cannot say that an FPGA is stored in flash, so the FX3 update warns.
    fx3 = blade.FX3.versions[1]
    assert any("erase-autoload" in w for w in blade.guard(blade.FX3, old, fx3, "flash"))
    known = radio(fw_version="2.3.2", fpga="0.15.0 (configured by USB host)")
    assert blade.guard(blade.FX3, known, fx3, "flash") == []


def test_read_image_checks_the_whole_file():
    blob = image("cal", serial=SERIAL)
    found = blade.read_image(blob)
    assert found == {"region": "cal", "serial": SERIAL, "address": 0x30000, "length": 256}
    flipped = blob[:-1] + b"\0"
    for bad, why in (
        (b"", "not a bladeRF"),
        (b"X" * 400, "not a bladeRF"),
        (blob[:100], "not a bladeRF"),
        (blob[:-1], "incomplete"),
        (blob + b"\0", "incomplete"),
        (flipped, "damaged"),
    ):
        with pytest.raises(fw.FirmwareError, match=why):
            blade.read_image(bad)


@pytest.mark.parametrize(
    "text, error",
    [
        ("", ""),
        ("[INFO @ x/usb.c:619] Reading 1 page starting at page 768", ""),
        ('\n  Success! Use "open" to switch to this device.\n', ""),
        ("a\n\n  Error: Checksum mismatch\n\n", "Error: Checksum mismatch"),
        ("\n  flash_restore: Failed to restore flash region.\n", "flash_restore: Failed"),
    ],
)
def test_cli_error_reads_what_the_exit_code_hides(text, error):
    found = blade.cli_error(text)
    assert found.startswith(error) and bool(found) == bool(error)


def test_failed_recover_is_not_reported_as_running(catalogue):
    boot = "\n    Backend:    libusb\n    Bus:        1\n    Address:    7\n"
    listing = runner(recover=boot)

    def run(argv, timeout):
        if argv[-1].startswith("recover 1"):
            return 0, "\n  Error: Operation timed out\n"
        return listing(argv, timeout)

    out = io.StringIO()
    assert fw.cmd_recover(args(run=True, confirm="BOOT"), out, run, catalogue.fetch) == 1
    assert "Operation timed out" in out.getvalue() and "Running" not in out.getvalue()


def test_guard_warnings():
    v = blade.FX3.versions[1]
    w = blade.guard(blade.FX3, radio(speed="HighSpeed"), v, "flash")
    assert any("1d50:6066" in x for x in w) and any("SuperSpeed" in x for x in w)
    w = blade.guard(blade.FX3, radio(fw_version="2.6.0"), v, "flash")
    assert any("goes back" in x for x in w)
    w = blade.guard(blade.ADSB, radio(), blade.ADSB.versions[0], "load")
    assert any("replaces the normal FPGA" in x for x in w)


# ------------------------------------------------------------ commands


def test_load_adsb_into_ram(catalogue):
    run = runner()
    out = io.StringIO()
    code = fw.cmd_load(args(target="bladerf-adsb"), out, run, catalogue.fetch)
    text = out.getvalue()
    assert code == 0, text
    assert "RAM only" in text and "Loaded." in text
    assert catalogue.fetch.seen == ["https://www.nuand.com/fpga/adsbx115.rbf"]
    assert run.calls[-1][:4] == ["bladeRF-cli", "-d", f"*:serial={SERIAL}", "-l"]
    assert run.calls[-1][4].endswith("adsbx115.rbf")


def test_load_hosted_picks_the_bundle_of_the_installed_libbladerf(catalogue):
    out = io.StringIO()
    code = fw.cmd_load(args(dry_run=True), out, runner(), catalogue.fetch)
    assert code == 0
    assert "v0.16.0 is out but needs libbladeRF 2.6.0" in out.getvalue()
    assert catalogue.fetch.seen == ["https://www.nuand.com/fpga/v0.15.3/hostedx115.rbf"]
    out = io.StringIO()
    assert fw.cmd_load(args(tag="v0.16.0"), out, runner(), catalogue.fetch) == 1
    assert "--ignore-bundle" in out.getvalue()


def test_load_refuses_wiphy_on_a_bladerf1(catalogue):
    out = io.StringIO()
    assert fw.cmd_load(args(target="bladerf-wiphy"), out, runner(), catalogue.fetch) == 1
    assert "exists only for xA9" in out.getvalue()


def test_flash_fx3_backs_up_then_writes_after_confirmation(catalogue, tmp_path):
    run = runner()
    out = io.StringIO()
    a = args(target="bladerf-fx3", backup_dir=str(tmp_path / "bk"))
    assert fw.cmd_flash(a, out, run, catalogue.fetch, ask=lambda p: "nope") == 3
    assert "Not confirmed" in out.getvalue() and "recovery: if it stops" in out.getvalue()
    assert not any("-f" in c for c in run.calls)
    run = runner()
    out = io.StringIO()
    a = args(target="bladerf-fx3", backup_dir=str(tmp_path / "bk"), confirm="1413")
    code = fw.cmd_flash(a, out, run, catalogue.fetch)
    text = out.getvalue()
    assert code == 0, text
    writes = [c for c in run.calls if c[0] == "bladeRF-cli" and "info" not in c and c[1:] != ["-p"]]
    assert "flash_backup" in writes[0][-1] and writes[0][-1].endswith(" cal")
    assert writes[1][-1].endswith(" fw")
    assert writes[2][3] == "-f" and writes[2][4].endswith("f240.img")
    assert "Backup of the fw region" in text


def test_flash_hosted_for_autoload_and_adsb_refused(catalogue, tmp_path):
    run = runner(info_text=info(fw_version="2.4.0"))
    out = io.StringIO()
    a = args(confirm="1413", no_backup=True)
    assert fw.cmd_flash(a, out, run, catalogue.fetch) == 0
    assert run.calls[-1][3] == "-L" and "Autoload is only needed" in out.getvalue()
    out = io.StringIO()
    assert fw.cmd_flash(args(target="bladerf-adsb"), out, runner(), catalogue.fetch) == 1
    assert "runtime only" in out.getvalue()


def test_failed_flash_points_at_recovery(catalogue):
    out = io.StringIO()
    a = args(target="bladerf-fx3", confirm="1413", no_backup=True)
    assert fw.cmd_flash(a, out, runner(fail_on=("-f",)), catalogue.fetch) == 1
    assert "FX3 bootloader recovers it" in out.getvalue()


def test_erase_autoload_and_restore(catalogue, tmp_path):
    run = runner(info_text=info(fpga="0.15.0 (configured from SPI flash)"))
    out = io.StringIO()
    a = args(backup_dir=str(tmp_path), confirm="1413")
    assert fw.cmd_erase_autoload(a, out, run) == 0
    assert run.calls[-1][-2:] == ["-L", "X"]
    (backup,) = tmp_path.glob("bladerf-*-fpga115.bin")
    note = json.loads(backup.with_suffix(".json").read_text())
    assert note["kind"] == "bladerf" and note["region"] == "fpga115"
    assert note["firmware"] == "0.15.0" and note["sha256"] == sha(image("fpga115"))
    run2 = runner()
    out = io.StringIO()
    code = fw.cmd_restore(args(backup=str(backup), confirm="1413"), out, run2)
    assert code == 0, out.getvalue()
    assert run2.calls[-1][-1] == f"flash_restore {backup}"


def test_fetch_to_a_folder(catalogue, tmp_path):
    out = io.StringIO()
    a = args(target="bladerf-adsb", size="xA4", dest=str(tmp_path / "adsb"), tag="2021.09")
    assert fw.cmd_fetch(a, out, catalogue.fetch, runner()) == 0
    assert (tmp_path / "adsb" / "adsbxA4.rbf").read_bytes() == b"XA4"
    out = io.StringIO()
    assert fw.cmd_fetch(args(target="bladerf-adsb"), out, catalogue.fetch, runner(probe="")) == 1
    assert "give --size" in out.getvalue()


def test_fetch_refuses_a_changed_file(catalogue, tmp_path):
    def bad(url):
        return b"REBUILT"

    out = io.StringIO()
    a = args(target="bladerf-adsb", size="x115", dest=str(tmp_path))
    assert fw.cmd_fetch(a, out, bad, runner()) == 1
    assert "differs from the pinned" in out.getvalue() and "--sha256" in out.getvalue()


def test_status_shows_fx3_and_fpga(catalogue):
    out = io.StringIO()
    assert fw.cmd_status(args(), out, runner()) == 0
    text = out.getvalue()
    assert "bladeRF 1 x115" in text and "firmware 1.6.1" in text
    assert "update: sdrbox firmware flash bladerf-fx3" in text
    assert "FPGA 0.15.0 (loaded by the PC)" in text and "v0.15.3" in text
    out = io.StringIO()
    fw.cmd_status(args(json=True), out, runner())
    row = json.loads(out.getvalue())["radios"][0]
    assert row["kind"] == "bladerf" and row["fpga_latest"] == "v0.15.3"


def test_recover_steps_and_run(catalogue):
    out = io.StringIO()
    assert fw.cmd_recover(args(), out, runner()) == 0
    assert "J64" in out.getvalue()
    out = io.StringIO()
    assert fw.cmd_recover(args(run=True), out, runner()) == 1
    assert "no FX3 bootloader" in out.getvalue()
    boot = "\n  FX3 bootloader devices:\n    Backend:    libusb\n    Bus:        1\n    Address:    7\n"
    run = runner(recover=boot)
    out = io.StringIO()
    assert fw.cmd_recover(args(run=True), out, run, catalogue.fetch, ask=lambda p: "no") == 3
    run = runner(recover=boot)
    out = io.StringIO()
    assert fw.cmd_recover(args(run=True, confirm="BOOT"), out, run, catalogue.fetch) == 0
    assert run.calls[-1][2].startswith("recover 1 7 ") and run.calls[-1][2].endswith(".img")


def test_list_and_cli(capsys):
    assert main(["firmware", "list", "bladerf-adsb", "--offline"]) == 0
    text = capsys.readouterr().out
    assert "load (RAM) only" in text and "2021.09" in text and "sdrbox pin" in text
    assert main(["firmware", "list", "--offline"]) == 0
    text = capsys.readouterr().out
    assert "bladerf-wiphy" in text and "hackrf" in text
    with pytest.raises(SystemExit):
        main(["firmware", "load", "bladerf-fx3"])
