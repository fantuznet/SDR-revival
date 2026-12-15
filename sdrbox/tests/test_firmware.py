import hashlib
import io
import json
import re
import tarfile
import zipfile
from types import SimpleNamespace

import pytest
from sdrbox.cli import main

from sdrbox import firmware as fw

HACKRF_STOCK = """hackrf_info version: 2024.02.1
libhackrf version: 2024.02.1 (0.9)
Found HackRF
Index: 0
Serial number: 0000000000000000457863c8213a4e4f
Board ID Number: 2 (HackRF One)
Firmware Version: 2018.01.1 (API:1.02)
Part ID Number: 0xa000cb3c 0x005d4f4b
Hardware Revision: older than r6
"""

HACKRF_MAYHEM = HACKRF_STOCK.replace("2018.01.1 (API:1.02)", "v2.0.1 (API:1.08)")

AIRSPY = """airspy_lib_version: 1.0.11

Found AirSpy board 1
Board ID Number: 0 (AIRSPY)
Firmware Version: AirSpy NOS v1.0.0-rc10-3-g7120e77 2018-04-28
Part ID Number: 0x6906002B 0x00000030
Serial Number: 0x644064DC2354AACD
Supported sample rates:
        10.000000 MSPS
"""

AIRSPYHF = """Serial Number: 0x3652D65D4ABB4F17
Firmware Version: R3.0.7-CD
Available sample rates: 768 ksps
"""


def runner_for(**outputs):
    """Fake runner: tool name -> (code, text); unknown tools are not installed."""
    calls = []

    def run(argv, timeout):
        calls.append(list(argv))
        if argv[0] in outputs:
            out = outputs[argv[0]]
            return out if isinstance(out, tuple) else (0, out)
        return 127, f"({argv[0]} is not installed)"

    run.calls = calls
    return run


def tar_xz(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tf:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def zip_of(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def github(repo, releases, blobs):
    """Fake fetcher serving the releases API and asset downloads."""
    seen = []

    def fetch(url):
        seen.append(url)
        base = fw.API.format(repo=repo)
        if url.startswith(base + "/tags/"):
            tag = url.rsplit("/", 1)[1]
            return json.dumps(next(r for r in releases if r["tag_name"] == tag)).encode()
        if url == base + "/latest":
            # GitHub: newest release that is neither a draft nor a prerelease.
            return json.dumps(next(r for r in releases if not r["prerelease"])).encode()
        if url.startswith(base):
            return json.dumps(releases).encode()
        return blobs[url]

    fetch.seen = seen
    return fetch


def rel(tag, name, blob, digest=True, prerelease=False):
    url = f"https://github.com/x/releases/download/{tag}/{name}"
    return {
        "tag_name": tag,
        "prerelease": prerelease,
        "draft": False,
        "assets": [
            {"name": "other.txt", "browser_download_url": url + ".txt", "size": 1},
            {
                "name": name,
                "browser_download_url": url,
                "size": len(blob),
                "digest": f"sha256:{sha(blob)}" if digest else None,
            },
        ],
    }, url


HACKRF_TAR = tar_xz(
    {
        "hackrf-2030.01.1/firmware-bin/hackrf_one_usb.bin": b"STOCK-BIN",
        "hackrf-2030.01.1/firmware-bin/hackrf_one_usb.dfu": b"STOCK-DFU",
        "hackrf-2030.01.1/firmware-bin/hackrf_pro_usb.bin": b"PRO-BIN",
    }
)


# Layout of FIRMWARE_mayhem_v2.4.0.zip (as listed by the firmware-pins run).
MAYHEM_ZIP = zip_of(
    {
        "README.txt": b"",
        "mayhem_flasher.bat": b"",
        "firmware/firmware_hackrf.bin": b"MAYHEM",
        "firmware/firmware_hpro.bin": b"PRO",
        "firmware/firmware_portarf.bin": b"PORTARF",
        "firmware/hackrf_hpro_usb.bin": b"PRO-STOCK",
        "firmware/hackrf_usb.bin": b"STOCK",
        "firmware/hackrf_usb.dfu": b"DFU",
        "utils/hackrf_spiflash.exe": b"",
    }
)


def hackrf_fetcher(blob=HACKRF_TAR, digest=True):
    nightly, _ = rel("nightly-tag-2031-01-01", "hackrf-2031.01.1.tar.xz", b"x", prerelease=True)
    pre, _ = rel("v2031.01.1", "hackrf-2031.01.1.tar.xz", b"x", prerelease=True)
    good, url = rel("v2030.01.1", "hackrf-2030.01.1.tar.xz", blob, digest=digest)
    return github("greatscottgadgets/hackrf", [nightly, pre, good], {url: blob})


def args(**kw):
    base = dict(
        target="hackrf",
        tag=None,
        sha256=None,
        member=None,
        file=None,
        serial=None,
        confirm=None,
        replace_mayhem=False,
        dry_run=False,
        no_backup=False,
        backup_dir=None,
        offline=False,
        json=False,
        run=False,
    )
    base.update(kw)
    return SimpleNamespace(**base)


# ------------------------------------------------------------ parsing


def test_parse_hackrf_stock_and_mayhem():
    (r,) = fw.parse_hackrf_info(HACKRF_STOCK)
    assert r.serial.endswith("213a4e4f") and r.firmware == "2018.01.1"
    assert r.board == "HackRF One" and r.mayhem is False and r.target == "hackrf"
    (m,) = fw.parse_hackrf_info(HACKRF_MAYHEM)
    assert m.mayhem is True and m.target == "mayhem" and m.firmware == "v2.0.1"
    (g,) = fw.parse_hackrf_info(HACKRF_STOCK.replace("2018.01.1", "git-deadbee"))
    assert g.mayhem is None and g.target == "mayhem" and "neither" in g.notes[0]
    two = fw.parse_hackrf_info(HACKRF_STOCK + HACKRF_STOCK.replace("Index: 0", "Index: 1"))
    assert len(two) == 2
    assert fw.parse_hackrf_info("No HackRF boards found.") == []


def test_parse_airspy_hf_and_dfu():
    (a,) = fw.parse_airspy_info(AIRSPY)
    assert a.firmware == "v1.0.0-rc10-3-g7120e77" and a.serial == "0x644064DC2354AACD"
    assert a.board == "Airspy R0/R2" and a.target == "airspy"
    (mini,) = fw.parse_airspy_info(AIRSPY.replace("AirSpy NOS", "AirSpy MINI"))
    assert mini.board == "Airspy Mini"
    (hf,) = fw.parse_airspyhf_info(AIRSPYHF)
    assert hf.firmware == "R3.0.7-CD" and hf.target is None and "Windows" in hf.notes[0]
    (d,) = fw.parse_lsusb("Bus 001 Device 009: ID 1fc9:000c NXP Semiconductors LPC DFU\n")
    assert d.kind == "hackrf-dfu"
    assert fw.parse_lsusb("Bus 001 Device 002: ID 1d50:6089 HackRF One") == []


def test_version_key_orders_releases():
    k = fw.version_key
    assert k("2018.01.1") < k("v2026.01.3") < k("2026.01.10")
    assert k("v1.0.0-rc10") < k("v1.0.0-rc10-3-g7120e77") < k("v1.0.0-rc10-6") < k("1.0.0")
    assert k("v2.0.1") < k("v2.4.0")
    assert k("git-deadbee") == ()


# ------------------------------------------------------------ releases and verification


def test_release_skips_nightly_and_prerelease():
    r = fw.release(fw.TARGETS["hackrf"], fetcher=hackrf_fetcher())
    assert r.tag == "v2030.01.1" and r.asset == "hackrf-2030.01.1.tar.xz"
    assert r.digest == sha(HACKRF_TAR)
    r2 = fw.release(fw.TARGETS["hackrf"], "v2030.01.1", fetcher=hackrf_fetcher())
    assert r2.tag == "v2030.01.1"


def test_release_refuses_an_unstable_latest():
    n, _ = rel("nightly-tag-2031-01-01", "FIRMWARE_mayhem_v9.zip", b"x")
    fetch = github("portapack-mayhem/mayhem-firmware", [n], {})
    with pytest.raises(fw.FirmwareError, match="not stable"):
        fw.release(fw.TARGETS["mayhem"], fetcher=fetch)


def test_release_refuses_foreign_download_host():
    bad, _ = rel("v1", "hackrf-1.tar.xz", b"x")
    bad["assets"][1]["browser_download_url"] = "https://evil.example/hackrf-1.tar.xz"
    with pytest.raises(fw.FirmwareError, match="download host"):
        fw.release(fw.TARGETS["hackrf"], fetcher=github("greatscottgadgets/hackrf", [bad], {}))


def test_verify_digest_pin_and_expected(monkeypatch):
    t = fw.TARGETS["airspy"]
    blob = b"airspy zip"
    r = fw.Release(t, "v9", "a.zip", "u", len(blob), sha(blob))
    assert fw.verify(r, blob) == ["GitHub asset digest"]
    with pytest.raises(fw.FirmwareError, match="differs from GitHub"):
        fw.verify(r, b"tampered!!")
    with pytest.raises(fw.FirmwareError, match="bytes, GitHub says"):
        fw.verify(r, blob + b"x")
    nodigest = fw.Release(t, "v9", "a.zip", "u", len(blob), "")
    with pytest.raises(fw.FirmwareError, match="neither GitHub nor sdrbox"):
        fw.verify(nodigest, blob)
    assert fw.verify(nodigest, blob, sha(blob)) == ["--sha256"]
    with pytest.raises(fw.FirmwareError, match="--sha256"):
        fw.verify(nodigest, blob, "0" * 64)
    monkeypatch.setitem(fw.PINS, (t.repo, "v9", "a.zip"), (len(blob), sha(blob)))
    assert fw.verify(nodigest, blob) == ["sdrbox pin"]
    monkeypatch.setitem(fw.PINS, (t.repo, "v9", "a.zip"), (len(blob), "1" * 64))
    with pytest.raises(fw.FirmwareError, match="pinned"):
        fw.verify(r, blob)


def test_pins_are_well_formed():
    for (repo, tag, asset), (size, digest) in fw.PINS.items():
        target = next(t for t in fw.TARGETS.values() if t.repo == repo)
        assert re.match(target.asset, asset), asset
        assert size > 0 and (digest == "" or re.fullmatch(r"[0-9a-f]{64}", digest))
        assert tag.startswith("v")


def test_extract_picks_one_image_and_excludes_other_boards():
    name, data = fw.extract(HACKRF_TAR, "h.tar.xz", fw.TARGETS["hackrf"].member)
    assert name.endswith("hackrf_one_usb.bin") and data == b"STOCK-BIN"
    _, dfu = fw.extract(HACKRF_TAR, "h.tar.xz", fw.TARGETS["hackrf"].dfu_member)
    assert dfu == b"STOCK-DFU"
    t = fw.TARGETS["mayhem"]
    assert fw.extract(MAYHEM_ZIP, "m.zip", t.member, t.exclude) == (
        "firmware/firmware_hackrf.bin",
        b"MAYHEM",
    )
    two = zip_of({"a.bin": b"1", "b.bin": b"2"})
    with pytest.raises(fw.FirmwareError, match=r"found 2 .*a\.bin, b\.bin"):
        fw.extract(two, "m.zip", r"\.bin$")
    with pytest.raises(fw.FirmwareError, match="unknown archive"):
        fw.extract(b"", "m.rar", t.member)


def test_get_image_writes_cache(tmp_path):
    img = fw.get_image(fw.TARGETS["hackrf"], fetcher=hackrf_fetcher(), dest=tmp_path)
    assert img.path == tmp_path / "hackrf" / "v2030.01.1" / "hackrf_one_usb.bin"
    assert img.path.read_bytes() == b"STOCK-BIN" and img.sha256 == sha(b"STOCK-BIN")
    assert (img.path.parent / "hackrf-2030.01.1.tar.xz").read_bytes() == HACKRF_TAR
    assert img.checks == ["GitHub asset digest"]


# ------------------------------------------------------------ guard and confirm


def test_guard_never_puts_stock_over_mayhem():
    (m,) = fw.parse_hackrf_info(HACKRF_MAYHEM)
    with pytest.raises(fw.FirmwareError, match="runs Mayhem"):
        fw.guard(fw.TARGETS["hackrf"], m, replace_mayhem=False)
    (g,) = fw.parse_hackrf_info(HACKRF_STOCK.replace("2018.01.1", "git-x"))
    with pytest.raises(fw.FirmwareError, match="may run Mayhem"):
        fw.guard(fw.TARGETS["hackrf"], g, replace_mayhem=False)
    assert fw.guard(fw.TARGETS["hackrf"], m, replace_mayhem=True) == []
    warns = fw.guard(fw.TARGETS["mayhem"], m, replace_mayhem=False)
    assert any("HackRF mode" in w for w in warns) and any("SD card" in w for w in warns)


def test_confirm_needs_the_serial():
    r = fw.Radio(kind="hackrf", serial="0000abcd1234")
    assert fw.confirm(r, "1234", None) and fw.confirm(r, "ABCD1234", None)
    assert not fw.confirm(r, "234", None) and not fw.confirm(r, "9999", None)
    assert not fw.confirm(r, None, None)  # no terminal, no --confirm
    assert fw.confirm(r, None, lambda p: " 1234\n")
    assert not fw.confirm(r, None, lambda p: "y")
    assert not fw.confirm(fw.Radio(kind="hackrf"), None, lambda p: "")


def test_pick_radio():
    radios = fw.parse_hackrf_info(HACKRF_STOCK + HACKRF_STOCK.replace("213a4e4f", "99998888"))
    with pytest.raises(fw.FirmwareError, match="2 hackrf radios"):
        fw.pick_radio(radios, fw.TARGETS["hackrf"], None)
    assert fw.pick_radio(radios, fw.TARGETS["hackrf"], "8888").serial.endswith("99998888")
    with pytest.raises(fw.FirmwareError, match="DFU"):
        fw.pick_radio([fw.Radio(kind="hackrf-dfu")], fw.TARGETS["hackrf"], None)


# ------------------------------------------------------------ commands


def test_flash_dry_run_shows_vendor_steps(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    run = runner_for(hackrf_info=HACKRF_STOCK)
    out = io.StringIO()
    code = fw.cmd_flash(args(dry_run=True), out, run, hackrf_fetcher())
    text = out.getvalue()
    assert code == 0 and "Dry run: nothing written" in text
    assert "hackrf_spiflash -d 0000000000000000457863c8213a4e4f -w " in text
    assert " -r " in text and "hackrf_spiflash -d 0000000000000000457863c8213a4e4f -R" in text
    assert [c[0] for c in run.calls] == ["hackrf_info", "airspy_info", "airspyhf_info", "lsusb"]


def test_flash_refuses_without_confirmation(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    run = runner_for(hackrf_info=HACKRF_STOCK)
    out = io.StringIO()
    assert fw.cmd_flash(args(), out, run, hackrf_fetcher(), ask=lambda p: "no") == 3
    assert "nothing written" in out.getvalue()
    assert not any(c[0] == "hackrf_spiflash" for c in run.calls)


def test_flash_writes_after_confirmation(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    run = runner_for(hackrf_info=HACKRF_STOCK, hackrf_spiflash="ok")
    out = io.StringIO()
    code = fw.cmd_flash(args(confirm="4e4f"), out, run, hackrf_fetcher())
    assert code == 0, out.getvalue()
    flash = [c for c in run.calls if c[0] == "hackrf_spiflash"]
    assert flash[0][3] == "-r" and flash[1][3] == "-w" and flash[2][3] == "-R"
    assert flash[1][4].endswith("hackrf_one_usb.bin")
    assert "Previous flash content" in out.getvalue()


def test_flash_mayhem_device_refuses_stock_then_takes_mayhem(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    run = runner_for(hackrf_info=HACKRF_MAYHEM, hackrf_spiflash="ok")
    out = io.StringIO()
    assert fw.cmd_flash(args(confirm="4e4f"), out, run, hackrf_fetcher()) == 1
    assert "Update Mayhem instead" in out.getvalue()
    assert not any(c[0] == "hackrf_spiflash" for c in run.calls)

    blob = MAYHEM_ZIP
    r, url = rel("v9.9.9", "FIRMWARE_mayhem_v9.9.9.zip", blob)
    fetch = github("portapack-mayhem/mayhem-firmware", [r], {url: blob})
    out = io.StringIO()
    code = fw.cmd_flash(args(target="mayhem", confirm="4e4f", no_backup=True), out, run, fetch)
    assert code == 0, out.getvalue()
    writes = [c for c in run.calls if "-w" in c]
    assert writes[0][-1].endswith("firmware_hackrf.bin")
    assert "HackRF mode" in out.getvalue()


def test_flash_airspy_without_digest_needs_sha256(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    blob = zip_of({"airspy_fw/airspy_rom_to_ram/airspy_rom_to_ram.bin": b"A" * 100})
    r, url = rel("v1.0.0-rc11", "airspy_fw_v1.0.0-rc11.zip", blob, digest=False)
    fetch = github("airspy/airspyone_firmware", [r], {url: blob})
    run = runner_for(airspy_info=AIRSPY, airspy_spiflash="ok")
    out = io.StringIO()
    assert fw.cmd_flash(args(target="airspy", confirm="AACD"), out, run, fetch) == 1
    assert "pass --sha256" in out.getvalue()
    out = io.StringIO()
    a = args(target="airspy", confirm="AACD", sha256=sha(blob))
    assert fw.cmd_flash(a, out, run, fetch) == 0, out.getvalue()
    spi = [c for c in run.calls if c[0] == "airspy_spiflash"]
    assert spi[0][:4] == ["airspy_spiflash", "-s", "0x644064DC2354AACD", "-r"]
    assert spi[0][-2:] == ["-l", "100"]
    assert spi[1][3] == "-w" and spi[1][4].endswith("airspy_rom_to_ram.bin")


def test_flash_failed_write_points_at_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    run = runner_for(hackrf_info=HACKRF_STOCK, hackrf_spiflash=(1, "write failed"))
    out = io.StringIO()
    code = fw.cmd_flash(args(confirm="4e4f", no_backup=True), out, run, hackrf_fetcher())
    assert code == 1 and "sdrbox firmware recover" in out.getvalue()


def test_flash_local_file_needs_matching_sha(tmp_path):
    img = tmp_path / "x.bin"
    img.write_bytes(b"LOCAL")
    run = runner_for(hackrf_info=HACKRF_STOCK, hackrf_spiflash="ok")
    out = io.StringIO()
    assert fw.cmd_flash(args(file=str(img)), out, run, hackrf_fetcher()) == 1
    a = args(file=str(img), sha256=sha(b"LOCAL"), dry_run=True)
    out = io.StringIO()
    assert fw.cmd_flash(a, out, run, hackrf_fetcher()) == 0
    assert str(img) in out.getvalue()


def test_status_reports_updates_and_hf_plus():
    run = runner_for(hackrf_info=HACKRF_MAYHEM, airspy_info=AIRSPY, airspyhf_info=AIRSPYHF)
    mz = zip_of({"m.bin": b"1"})
    mr, _ = rel("v2.4.0", "FIRMWARE_mayhem_v2.4.0.zip", mz)
    ar, _ = rel("v1.0.0-rc10-6", "airspy_fw_v1.0.0-rc10-6-g4008185.zip", b"z", digest=False)

    def fetch(url):
        assert url.endswith("/latest")
        return json.dumps(mr if "mayhem" in url else ar).encode()

    out = io.StringIO()
    assert fw.cmd_status(args(), out, run, fetch) == 0
    text = out.getvalue()
    assert (
        "firmware v2.0.1 (mayhem)  latest v2.4.0  -> update: sdrbox firmware flash mayhem" in text
    )
    assert "latest v1.0.0-rc10-6  -> update: sdrbox firmware flash airspy" in text
    assert "report only" in text and "Windows" in text
    out = io.StringIO()
    fw.cmd_status(args(offline=True, json=True), out, run, fetch)
    data = json.loads(out.getvalue())
    assert {r["kind"] for r in data["radios"]} == {"hackrf", "airspy", "airspyhf"}


def test_status_survives_network_errors_and_missing_tools():
    def fetch(url):
        raise OSError("no network")

    out = io.StringIO()
    fw.cmd_status(args(), out, runner_for(hackrf_info=HACKRF_STOCK), fetch)
    text = out.getvalue()
    assert "latest hackrf release unknown: no network" in text
    assert "airspy_info is not installed" in text


def test_recover_prints_steps_and_runs_dfu_util(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    out = io.StringIO()
    assert fw.cmd_recover(args(), out) == 0 and "1fc9:000c" in out.getvalue()
    out = io.StringIO()
    assert fw.cmd_recover(args(run=True), out, runner_for(lsusb="")) == 1
    run = runner_for(lsusb="Bus 1 Device 3: ID 1fc9:000c NXP", **{"dfu-util": "Done"})
    out = io.StringIO()
    assert fw.cmd_recover(args(run=True), out, run, hackrf_fetcher(), ask=lambda p: "no") == 3
    out = io.StringIO()
    assert fw.cmd_recover(args(run=True, confirm="dfu"), out, run, hackrf_fetcher()) == 0
    (dfu,) = [c for c in run.calls if c[0] == "dfu-util"]
    assert dfu[:6] == ["dfu-util", "--device", "1fc9:000c", "--alt", "0", "--download"]
    assert dfu[6].endswith("hackrf_one_usb.dfu")


def test_cli_wiring(capsys):
    with pytest.raises(SystemExit):
        main(["firmware", "flash", "bladerf"])
    assert "invalid choice" in capsys.readouterr().err
    out = io.StringIO()
    assert main(["firmware", "recover"], out=out) == 0
    assert "DFU" in out.getvalue()


def test_run_reports_missing_tool():
    assert fw.run(["no-such-tool-sdrbox"], 1)[0] == 127
