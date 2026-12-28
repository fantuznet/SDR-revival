import dataclasses
import hashlib
import io
import json
import os
import subprocess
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
    monkeypatch.setattr(fw, "usb_devices", lambda sysfs=None, ids=None: [])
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
            blade.Version(
                "v0.11.1", "2020", sums, "2.2.1", "/fpga/v0.11.1/hosted{size}.rbf", fx3="2.1.0"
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
    # Never the hosted images of the machine running the tests.
    monkeypatch.setattr(blade, "search_dirs", lambda: [])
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
        remove=False,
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
    assert any(
        "#256" in w for w in blade.guard(blade.HOSTED, radio(fw_version="2.4.0"), v153, "load")
    )
    assert blade.guard(blade.HOSTED, radio(size=49, fw_version="2.4.0"), v153, "load") == []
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


def test_load_hosted_picks_what_works_with_the_installed_libbladerf(catalogue):
    out = io.StringIO()
    code = fw.cmd_load(args(dry_run=True), out, runner(), catalogue.fetch)
    assert code == 0
    assert "v0.16.0 is out but needs libbladeRF 2.6.0" in out.getvalue()
    assert catalogue.fetch.seen == ["https://www.nuand.com/fpga/v0.11.1/hostedx115.rbf"]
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
    assert "FPGA 0.15.0 (loaded by the PC)" in text and "v0.11.1" in text
    out = io.StringIO()
    fw.cmd_status(args(json=True), out, runner())
    row = json.loads(out.getvalue())["radios"][0]
    assert row["kind"] == "bladerf" and row["fpga_latest"] == "v0.11.1"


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


# ------------------------------------------------------------ the PC's hosted image

OLD, NEW, GOOD = b"O115", b"N115", b"G115"
FX3_240 = "2.4.0-git-a3d5c55f"


@pytest.fixture
def pc(catalogue, monkeypatch, tmp_path):
    """Four distinct x115 builds, and libbladeRF's search folders under tmp_path."""
    hosted = dataclasses.replace(
        blade.HOSTED,
        versions=(
            blade.Version(
                "v0.16.0",
                "2025",
                {"x115": (0, sha(NEW))},
                "2.6.0",
                "/fpga/v0.16.0/hosted{size}.rbf",
                fx3="2.6.0",
            ),
            blade.Version(
                "v0.15.3",
                "2023",
                {"x115": (0, sha(IMG["x115"]))},
                "2.5.0",
                "/fpga/v0.15.3/hosted{size}.rbf",
                fx3="2.4.0",
                reports={"x115": "0.14.0"},
            ),
            blade.Version(
                "v0.14.0",
                "2021",
                {"x115": (0, sha(OLD))},
                "2.4.1",
                "/fpga/v0.14.0/hosted{size}.rbf",
                fx3="2.4.0",
            ),
            blade.Version(
                "v0.11.1",
                "2020",
                {"x115": (0, sha(GOOD))},
                "2.2.1",
                "/fpga/v0.11.1/hosted{size}.rbf",
                fx3="2.1.0",
            ),
        ),
    )
    monkeypatch.setitem(catalogue.targets, "bladerf-hosted", hosted)
    monkeypatch.setattr(blade, "HOSTED", hosted)
    home = tmp_path / "home" / ".config" / "Nuand" / "bladeRF"
    etc = tmp_path / "usr" / "etc" / "Nuand" / "bladeRF"
    share = tmp_path / "usr" / "share" / "Nuand" / "bladeRF"
    monkeypatch.setattr(blade, "search_dirs", lambda: [home, etc, share])
    monkeypatch.setattr(blade, "install_dir", lambda: etc)

    def fetch(url):
        default = catalogue.fetch(url)
        builds = {"v0.16.0": NEW, "v0.14.0": OLD, "v0.11.1": GOOD}
        return builds.get(url.split("/")[-2], default)

    fetch.seen = catalogue.fetch.seen
    return SimpleNamespace(home=home, etc=etc, share=share, fetch=fetch)


def put(folder: Path, blob: bytes) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "hostedx115.rbf").write_bytes(blob)
    return folder / "hostedx115.rbf"


def status(run, **kw):
    out = io.StringIO()
    assert fw.cmd_status(args(**kw), out, run) == 0
    return out.getvalue()


def test_a_bladerf1_reports_v015_builds_as_0140():
    # Nuand's bladerf (bladeRF 1) fpga_version.h says 0.14.0 at tags 2021.10 to
    # 2024.05 and 0.16.0 at 2025.10; the 2.0 micro's went 0.15.0, 0.15.3, 0.16.0.
    h = blade.HOSTED
    assert blade.reports(h.version("v0.15.3"), "x115") == "0.14.0"
    assert blade.reports(h.version("v0.15.0"), "x40") == "0.14.0"
    assert blade.reports(h.version("v0.14.0"), "x115") == "0.14.0"
    assert blade.reports(h.version("v0.16.0"), "x115") == "0.16.0"
    assert blade.reports(h.version("v0.15.3"), "xA9") == "0.15.3"


def test_lib_prefix_is_read_from_the_compiled_search_path(tmp_path):
    lib = tmp_path / "libbladeRF.so.2"
    lib.write_bytes(
        b"\x7fELF junk\x00/.config/Nuand/bladeRF/\x00/.Nuand/bladeRF/\x00"
        b"/usr/etc/Nuand/bladeRF/\x00/usr/share/Nuand/bladeRF/\x00/etc/Nuand/bladeRF/\x00"
    )
    assert blade.lib_prefix([tmp_path / "missing.so", lib]) == "/usr"
    lib.write_bytes(b"\x00/usr/local/etc/Nuand/bladeRF/\x00/etc/Nuand/bladeRF/\x00")
    assert blade.lib_prefix([lib]) == "/usr/local"
    lib.write_bytes(b"\x00/etc/Nuand/bladeRF/\x00")
    assert blade.lib_prefix([lib]) == ""


def test_search_dirs_follow_libbladerf_file_find():
    home = Path("/home/u")
    nuand = Path("Nuand/bladeRF")
    assert blade.search_dirs({"BLADERF_SEARCH_DIR": "/x"}, home, "/usr") == [
        Path("/x"),
        home / ".config" / nuand,
        home / ".Nuand/bladeRF",
        Path("/usr/etc") / nuand,
        Path("/usr/share") / nuand,
        Path("/etc") / nuand,
    ]
    assert blade.search_dirs({}, home, "/usr/local")[2:] == [
        Path("/usr/local/etc") / nuand,
        Path("/usr/local/share") / nuand,
        Path("/etc") / nuand,
        Path("/usr/share") / nuand,
    ]
    assert blade.install_dir("/usr/local") == Path("/usr/local/etc") / nuand
    assert blade.install_dir("") == Path("/usr/etc") / nuand


def test_pc_image_is_the_first_file_libbladerf_finds(pc):
    assert blade.pc_image("x115") is None
    debian = put(pc.share, OLD)
    found = blade.pc_image("x115")
    assert found.path == debian and found.tag == "v0.14.0" and found.later == []
    ours = put(pc.etc, IMG["x115"])
    found = blade.pc_image("x115")
    assert found.path == ours and found.tag == "v0.15.3" and found.later == [debian]
    put(pc.home, b"SOMETHING ELSE")
    found = blade.pc_image("x115")
    assert (
        found.path.parent == pc.home and found.tag == "" and found.sha256 == sha(b"SOMETHING ELSE")
    )


def test_status_believes_the_pc_file_not_the_reported_number(pc):
    """Issue 252: a v0.15.3 x115 says 0.14.0, so status asked for a load forever."""
    put(pc.share, OLD)
    put(pc.etc, IMG["x115"])
    run = runner(info(fw_version=FX3_240, fpga="0.14.0 (configured by USB host)"))
    text = status(run)
    assert "load bladerf-hosted" not in text
    assert f"PC's hosted image: {pc.etc / 'hostedx115.rbf'} = v0.15.3" in text
    row = json.loads(status(run, json=True))["radios"][0]
    assert row["fpga_pc_file"] == str(pc.etc / "hostedx115.rbf")
    assert row["fpga_pc_version"] == "v0.15.3" and row["fpga_reports"] == "0.11.1"
    # Still 0.14.0 until the replug, but the file is right: nothing more to do.
    put(pc.etc, GOOD)
    row = json.loads(status(run, json=True))["radios"][0]
    assert row["fpga_pc_version"] == "v0.11.1" and row["fpga_action"] == ""


@pytest.mark.parametrize("speed", ["HighSpeed", "SuperSpeed"])
@pytest.mark.parametrize("silent", [OLD, IMG["x115"]])
def test_status_offers_a_bladerf1_the_image_that_keeps_receiving(pc, silent, speed):
    """Issue 256: v0.14.0 and v0.15.3 stall on the x115 at both USB speeds, v0.11.1 does not."""
    put(pc.share, silent)
    run = runner(info(fw_version=FX3_240, fpga="0.14.0 (configured by USB host)", speed=speed))
    text = status(run)
    assert "hosted image for this board and libbladeRF: v0.11.1" in text
    assert "-> hosted image that keeps receiving: sudo sdrbox firmware install" in text
    assert "#256" in text
    # With libbladeRF 2.6.0 it is v0.16.0, where Nuand repaired the timestamps.
    text = status(
        runner(info(fw_version="2.6.0", lib="2.6.0", fpga="0.14.0 (configured by USB host)"))
    )
    assert "hosted image for this board and libbladeRF: v0.16.0" in text
    assert "sudo sdrbox firmware install bladerf-hosted" in text


def test_status_of_a_board_that_autoloads_a_silent_image(pc):
    put(pc.etc, GOOD)
    text = status(runner(info(fw_version=FX3_240, fpga="0.14.0 (configured from SPI flash)")))
    assert "sudo sdrbox firmware erase-autoload" in text and "#256" in text


def test_default_image_of_each_board():
    h = blade.HOSTED
    for size in ("x40", "x115"):
        for lib in ("2.4.1", "2.5.0"):
            v, note = blade.default_version(h, lib, size)
            assert v.tag == "v0.11.1" and "#256" in note
        assert blade.default_version(h, "2.6.0", size)[0].tag == "v0.16.0"
    for size in ("xA4", "xA5", "xA9"):
        assert blade.default_version(h, "2.5.0", size)[0].tag == "v0.15.3"
        assert blade.default_version(h, "2.4.1", size)[0].tag == "v0.14.0"
        assert size in blade.default_version(h, "2.2.0", size)[0].files


def test_the_working_x115_image_is_the_file_tested_on_the_radio():
    v = blade.HOSTED.version("v0.11.1")
    assert v.files["x115"][1].startswith("074a66481242dbdb") and v.fx3 == "2.1.0"
    assert set(v.files) == {"x40", "x115"}
    assert blade.reports(v, "x115") == "0.11.1"


def test_a_new_fx3_does_not_accept_an_old_fpga_image(pc):
    """libbladeRF 2.6.0's table: FX3 2.5.0 and later need FPGA v0.16.0."""
    h = blade.HOSTED
    why = blade.fx3_problem(h, h.version("v0.11.1"), "2.6.0")
    assert "FX3 firmware 2.6.0 needs FPGA v0.16.0 or later" in why
    assert blade.fx3_problem(h, h.version("v0.11.1"), "2.4.0") == ""
    assert blade.fx3_problem(h, h.version("v0.16.0"), "2.6.0") == ""
    run = runner(info(fw_version="2.6.0", lib="2.6.0", fpga="0.16.0 (configured by USB host)"))
    out = io.StringIO()
    assert fw.cmd_flash(args(tag="v0.11.1", dry_run=True), out, run, pc.fetch) == 1
    assert "needs FPGA v0.16.0" in out.getvalue()


@pytest.mark.parametrize("speed", ["HighSpeed", "SuperSpeed"])
def test_an_unknown_working_override_is_left_alone(pc, speed):
    put(pc.etc, b"existing image")
    run = runner(info(fw_version=FX3_240, fpga="0.11.1 (configured by USB host)", speed=speed))
    row = json.loads(status(run, json=True))["radios"][0]
    assert row["fpga_action"] == ""


def test_a_silent_image_is_installed_only_by_its_tag_and_with_a_warning(pc):
    run = runner(info(fw_version=FX3_240, fpga="0.11.1 (configured by USB host)"))
    code, text = install(run, pc.fetch)
    assert code == 0 and (pc.etc / "hostedx115.rbf").read_bytes() == GOOD
    code, text = install(run, pc.fetch, tag="v0.15.3")
    assert code == 0 and "warning" in text and "#256" in text
    assert (pc.etc / "hostedx115.rbf").read_bytes() == IMG["x115"]


def test_status_with_an_unknown_or_missing_pc_file(pc):
    put(pc.share, b"A BUILD OF MY OWN")
    run = runner(info(fw_version=FX3_240, fpga="0.14.0 (configured by USB host)"))
    text = status(run)
    assert "not in sdrbox's catalogue" in text and "newer hosted image" not in text
    assert "reports v0.15.3 and v0.14.0 both as FPGA 0.14.0" in text and "#256" in text
    (pc.share / "hostedx115.rbf").unlink()
    text = status(runner(info(fw_version=FX3_240, fpga="Unknown (FPGA not loaded)")))
    assert "PC's hosted image: none found" in text
    assert "-> no hosted image on this PC: sudo sdrbox firmware install bladerf-hosted" in text


def test_status_of_a_board_that_autoloads_from_flash(pc):
    put(pc.etc, IMG["x115"])
    text = status(runner(info(fw_version="2.2.0", fpga="0.6.0 (configured from SPI flash)")))
    # First a PC file that works, then the board may forget its own.
    assert "install bladerf-hosted" in text and "erase-autoload" not in text
    put(pc.etc, NEW)
    text = status(
        runner(info(fw_version="2.6.0", lib="2.6.0", fpga="0.6.0 (configured from SPI flash)"))
    )
    assert "-> newer hosted image: sudo sdrbox firmware erase-autoload" in text


def install(run, fetch, **kw):
    out = io.StringIO()
    code = fw.cmd_install(args(**kw), out, run, fetch)
    return code, out.getvalue()


def test_install_puts_the_verified_image_where_libbladerf_looks_first(pc):
    debian = put(pc.share, OLD)
    run = runner(info(fw_version=FX3_240, fpga="0.14.0 (configured by USB host)"))
    code, text = install(run, pc.fetch)
    assert code == 0, text
    dest = pc.etc / "hostedx115.rbf"
    assert dest.read_bytes() == GOOD
    if os.name == "posix":  # Windows has no group and other permission bits
        assert dest.stat().st_mode & 0o777 == 0o644
    assert debian.read_bytes() == OLD
    assert "v0.11.1" in text and str(dest) in text and "replug" in text
    assert not any("-l" in c or "-L" in c or "-f" in c for c in run.calls)
    assert "install bladerf-hosted" not in status(run)


def test_install_dry_run_and_refusals(pc):
    run = runner(info(fw_version=FX3_240, fpga="0.14.0 (configured by USB host)"))
    code, text = install(run, pc.fetch, dry_run=True)
    assert code == 0 and "Dry run" in text and "v0.11.1" in text
    assert not (pc.etc / "hostedx115.rbf").exists()
    code, text = install(run, pc.fetch, tag="v0.16.0")
    assert code == 1 and "--ignore-bundle" in text
    code, text = install(runner(probe=""), pc.fetch)
    assert code == 1 and "give --size" in text
    code, text = install(runner(probe=""), pc.fetch, size="x115")
    assert code == 0 and (pc.etc / "hostedx115.rbf").read_bytes() == GOOD


def test_install_warns_but_goes_on_when_the_fx3_is_too_old(pc):
    run = runner(info(fw_version="2.2.0", fpga="0.14.0 (configured by USB host)"))
    code, text = install(run, pc.fetch, tag="v0.15.3")
    assert code == 0 and "needs FX3 firmware 2.4.0" in text


def test_install_names_a_file_that_still_wins(pc):
    put(pc.home, OLD)
    code, text = install(runner(info(fw_version=FX3_240)), pc.fetch)
    assert code == 0 and str(pc.home / "hostedx115.rbf") in text and "first" in text


def test_install_remove_goes_back_to_the_distribution_file(pc):
    debian = put(pc.share, OLD)
    run = runner(info(fw_version=FX3_240))
    assert install(run, pc.fetch)[0] == 0
    code, text = install(run, pc.fetch, remove=True)
    assert code == 0 and not (pc.etc / "hostedx115.rbf").exists()
    assert str(debian) in text and "v0.14.0" in text
    code, text = install(run, pc.fetch, remove=True)
    assert code == 0 and "nothing to remove" in text


def test_install_remove_dry_run_never_touches_the_override(pc):
    run = runner(info(fw_version=FX3_240))
    override = put(pc.etc, b"keep this")
    code, text = install(run, pc.fetch, remove=True, dry_run=True)
    assert code == 0 and "Dry run" in text and str(override) in text
    assert override.read_bytes() == b"keep this" and not pc.fetch.seen


def test_load_warns_instead_of_recommending_persistence_for_an_affected_image(pc):
    put(pc.share, OLD)
    out = io.StringIO()
    run = runner(info(fw_version=FX3_240, fpga="0.14.0 (configured by USB host)"))
    assert fw.cmd_load(args(tag="v0.15.3"), out, run, pc.fetch) == 0
    text = out.getvalue()
    assert "#256" in text and "sudo sdrbox firmware install bladerf-hosted" not in text
    assert "a bladeRF 1 reports v0.15.3 as FPGA 0.14.0" in text
    out = io.StringIO()
    assert fw.cmd_load(args(), out, run, pc.fetch) == 0
    assert "To keep v0.11.1 after a replug: sudo sdrbox firmware install" in out.getvalue()


def test_install_if_needed_replaces_only_an_image_that_stops_receiving(pc):
    """The installers and images: Debian's own x115 file is v0.14.0 (issue #256)."""

    def no_radio(*_a, **_kw):
        raise AssertionError("decided from the PC's files, no radio is opened")

    debian = put(pc.share, OLD)
    code, text = install(no_radio, pc.fetch, size="x115", if_needed=True, dry_run=True)
    assert code == 0 and text.startswith("Needed:") and "v0.14.0" in text and "#256" in text
    assert not pc.fetch.seen and not (pc.etc / "hostedx115.rbf").exists()
    code, text = install(runner(probe=""), pc.fetch, size="x115", if_needed=True)
    assert code == 0, text
    assert (pc.etc / "hostedx115.rbf").read_bytes() == GOOD and debian.read_bytes() == OLD
    pc.fetch.seen.clear()
    for dry_run in (False, True):
        code, text = install(no_radio, pc.fetch, size="x115", if_needed=True, dry_run=dry_run)
        assert code == 0 and text.startswith("Nothing to do:") and "v0.11.1" in text
    # A build sdrbox does not know is the owner's choice.
    put(pc.etc, b"MY OWN BUILD")
    code, text = install(no_radio, pc.fetch, size="x115", if_needed=True)
    assert code == 0 and "Nothing to do" in text and not pc.fetch.seen


def test_install_if_needed_without_any_image_and_refusals(pc):
    code, text = install(runner(probe=""), pc.fetch, size="x115", if_needed=True, dry_run=True)
    assert code == 0 and "Needed: no hosted image on this PC" in text
    for kw in ({}, {"size": "x115", "remove": True}, {"size": "x115", "tag": "v0.16.0"}):
        code, text = install(runner(probe=""), pc.fetch, if_needed=True, **kw)
        assert code == 1 and "--if-needed needs --size" in text


def test_install_cli_takes_only_the_hosted_image():
    with pytest.raises(SystemExit):
        main(["firmware", "install", "bladerf-adsb"])


def test_status_spots_an_fpga_that_is_not_the_pc_file(pc):
    """FX3 before 2.3.1 cannot say where the FPGA came from (the x115 seen on 2026-12-24)."""
    put(pc.share, NEW)
    text = status(runner(info(fw_version="2.2.0", lib="2.6.0", fpga="0.6.0")))
    assert (
        "-> FPGA 0.6.0 is not the PC's image (stored in flash?): "
        "sudo sdrbox firmware erase-autoload" in text
    )


# -------------------------------------------------- OpenWebRX+ USB packet sizes (#258)


def web_stations(tmp_path, match="driver: bladerf", run="openwebrx"):
    path = tmp_path / "stations.yaml"
    path.write_text(
        f"devices:\n  b: {{match: {{{match}}}}}\n"
        f"stations:\n  web: {{device: b, run: {run}, profiles: [ham], autostart: false}}\n"
    )
    return str(path)


def web_runner(reply=(0, "installed 0.2022.11-1"), *, firmware="2.4.0", lib="2.6.0"):
    base = runner(info(fw_version=firmware, lib=lib, fpga="0.14.0 (configured by USB host)"))

    def run(argv, timeout):
        if argv[0] != "docker":
            return base(argv, timeout)
        assert timeout <= 5
        assert argv[:7] == [
            "docker",
            "--host",
            "unix:///var/run/docker.sock",
            "exec",
            "--user",
            "65534:65534",
            "openwebrx",
        ]
        assert "/usr/bin/dpkg-query" in argv and argv[-1] == "libbladerf2"
        assert not set(argv).intersection({"sh", "bash", "bladeRF-cli", "sudo"})
        base.calls.append(list(argv))
        return reply

    run.calls = base.calls
    return run


def test_openwebrx_old_library_suppresses_host_only_upgrade_advice(pc, tmp_path):
    config = web_stations(tmp_path)
    put(pc.share, OLD)
    run = web_runner()
    text = status(run, config=config)
    assert "flash bladerf-fx3" not in text and "install bladerf-hosted" not in text
    assert "OpenWebRX+" in text and "2.4.1" in text and "#258" in text
    assert "host tools 2.6.0" in text and "#256" in text
    assert sum(cmd[0] == "docker" for cmd in run.calls) == 1
    row = json.loads(status(web_runner(), config=config, json=True))["radios"][0]
    assert row["openwebrx_libbladerf"] == "2.4.1" and row["tools"] == "2.6.0"
    assert row["latest"] == "v2.6.0" and row["fpga_latest"] == "v0.16.0"
    assert "flash" not in row["action"] and not row["fpga_action"]


@pytest.mark.parametrize(
    "reply",
    [
        (127, "docker is not installed"),
        (124, "timed out"),
        (1, "permission denied: secret"),
        (1, "installed 0.2025.10-2"),
        (0, "not-installed 0.2025.10-2"),
        (0, "installed 0.2025.10-2\ninstalled 0.2022.11-1"),
        (0, "installed 0.2025.10~rc1-2"),
        (0, "installed 0.2099.12-3"),
        (0, "installed 0.2025.10-2" + "x" * 128),
    ],
)
def test_unknown_web_library_never_claims_an_old_or_verified_version(pc, tmp_path, reply):
    run = web_runner(reply)
    text = status(run, config=web_stations(tmp_path))
    assert "libbladeRF version unknown" in text and "secret" not in text
    assert "flash bladerf-fx3" not in text and "install bladerf-hosted" not in text
    assert "package indicates" not in text


def test_compatible_web_package_keeps_normal_host_advice(pc, tmp_path):
    run = web_runner((0, "installed 0.2025.10-2~bpo12+1\n"))
    row = json.loads(status(run, config=web_stations(tmp_path), json=True))["radios"][0]
    assert row["openwebrx_libbladerf"] == "2.6.0"
    assert "flash bladerf-fx3" in row["action"]
    assert "install bladerf-hosted" in row["fpga_action"]


@pytest.mark.parametrize(
    ("match", "job"),
    [
        ("driver: airspy", "openwebrx"),
        (f"driver: airspy, serial: {SERIAL}", "openwebrx"),
        (f"serial: {SERIAL}, node: roof", "openwebrx"),
        ("serial: deadbeef", "openwebrx"),
        ("driver: bladerf, node: roof", "openwebrx"),
        ("driver: bladerf, remote: tcp://edge:55132", "openwebrx"),
        ("driver: bladerf, serial: deadbeef", "openwebrx"),
        ("driver: bladerf", "free"),
    ],
)
def test_unrelated_stations_never_access_docker(pc, tmp_path, match, job):
    run = web_runner()
    config = web_stations(tmp_path, match, job)
    row = json.loads(status(run, config=config, json=True))["radios"][0]
    assert row["openwebrx_libbladerf"] is None and "flash bladerf-fx3" in row["action"]
    assert not any(cmd[0] == "docker" for cmd in run.calls)


def test_one_container_query_for_multiple_radios(tmp_path):
    run = web_runner()
    conf = fw.station_config(web_stations(tmp_path))
    assert blade.openwebrx_libraries(conf, [SERIAL, "second"], run) == {
        SERIAL: "2.4.1",
        "second": "2.4.1",
    }
    assert len(run.calls) == 1


def test_serial_only_openwebrx_station_still_checks_the_matching_bladerf(pc, tmp_path):
    config = web_stations(tmp_path, f"serial: {SERIAL}")
    text = status(web_runner(), config=config)
    assert "package indicates libbladeRF 2.4.1" in text and "flash bladerf-fx3" not in text
    out = io.StringIO()
    opts = args(target="bladerf-fx3", config=config, dry_run=True)
    assert fw.cmd_flash(opts, out, web_runner(), pc.fetch) == 0
    assert "warning: OpenWebRX+" in out.getvalue()


def test_shared_install_checks_offline_web_radio_despite_another_connected_radio(pc, tmp_path):
    config = web_stations(tmp_path, "driver: bladerf, serial: deadbeef")
    run = web_runner(firmware="2.6.0")
    out = io.StringIO()
    opts = args(config=config, size="x115", dry_run=True)
    assert fw.cmd_install(opts, out, run, lambda url: NEW) == 0
    assert "warning: OpenWebRX+ package indicates libbladeRF 2.4.1" in out.getvalue()
    assert not pc.etc.exists()


def test_unreadable_web_assignments_keep_advice_cautious_and_private(pc, tmp_path):
    config = tmp_path / "stations.yaml"
    config.write_text("password: [secret\n")
    run = web_runner()
    text = status(run, config=str(config))
    assert "stations file" in text and "secret" not in text
    assert "libbladeRF version unknown" in text and "flash bladerf-fx3" not in text
    assert not any(cmd[0] == "docker" for cmd in run.calls)


def test_timed_out_query_does_not_discard_station_match(tmp_path):
    def timeout(argv, seconds):
        raise subprocess.TimeoutExpired(argv, seconds)

    config = web_stations(tmp_path, f"driver: bladerf, serial: {SERIAL}")
    assert blade.openwebrx_libraries(fw.station_config(config), [SERIAL], timeout) == {SERIAL: ""}


def test_current_fx3_and_old_web_library_warn_even_on_older_host(pc, tmp_path):
    config = web_stations(tmp_path, f"driver: bladerf, serial: {SERIAL}")
    run = web_runner((0, "installed 0.2024.05-1"), firmware="2.5.0", lib="2.5.0")
    text = status(run, config=config)
    assert "package indicates libbladeRF 2.5.0" in text and "false overflows" in text
    assert "FX3 up to date" not in text
    assert "#258" not in status(web_runner(lib="2.5.0"), config=config)


def test_web_warning_precedes_flash_confirmation_without_overriding_it(pc, tmp_path):
    config = web_stations(tmp_path)
    out = io.StringIO()
    run = web_runner()

    def decline(prompt):
        assert "warning: OpenWebRX+" in out.getvalue() and "#258" in out.getvalue()
        return "no"

    opts = args(target="bladerf-fx3", config=config, ignore_bundle=True)
    assert fw.cmd_flash(opts, out, run, pc.fetch, ask=decline) == 3
    assert not any("-f" in cmd or "flash_backup" in cmd[-1] for cmd in run.calls)
    opts.confirm = SERIAL[-4:]
    opts.no_backup = True
    assert fw.cmd_flash(opts, io.StringIO(), run, pc.fetch) == 0
    assert "-f" in run.calls[-1]


@pytest.mark.parametrize("command", [fw.cmd_flash, fw.cmd_load, fw.cmd_install])
def test_hosted_image_previews_warn_with_no_docker_access(pc, tmp_path, command):
    config = web_stations(tmp_path)
    run = web_runner((1, "permission denied"), firmware="2.6.0")
    out = io.StringIO()
    assert command(args(config=config, dry_run=True), out, run, lambda url: NEW) == 0, (
        out.getvalue()
    )
    assert "warning: OpenWebRX+ libbladeRF version unknown" in out.getvalue()
    assert not any("-L" in cmd or "-l" in cmd for cmd in run.calls)
    assert not pc.etc.exists()


def test_older_fx3_preview_does_not_need_a_container(pc, tmp_path):
    run = web_runner()
    opts = args(target="bladerf-fx3", tag="v2.4.0", config=web_stations(tmp_path), dry_run=True)
    out = io.StringIO()
    assert fw.cmd_flash(opts, out, run, pc.fetch) == 0
    assert "#258" not in out.getvalue() and not any(cmd[0] == "docker" for cmd in run.calls)
