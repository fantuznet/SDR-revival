import hashlib
import io
import json
import re
import struct
import tarfile
import zipfile
from pathlib import Path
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
    sector = struct.pack("<II", 0x10091FE0, 0x101).ljust(65536, b"\xff")

    def run(argv, timeout):
        nonlocal sector
        calls.append(list(argv))
        if argv[0] in outputs:
            out = outputs[argv[0]]
            if argv[0] == "airspy_spiflash":
                if "-w" in argv:
                    sector = Path(argv[-1]).read_bytes().ljust(65536, b"\xff")
                elif "-r" in argv:
                    Path(argv[argv.index("-r") + 1]).write_bytes(
                        b"\xff" * 12 if "-a" in argv else sector
                    )
            elif "-r" in argv and "-a" not in argv:
                Path(argv[argv.index("-r") + 1]).write_bytes(b"OLD-FLASH")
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


REAL_USB_DEVICES = fw.usb_devices


@pytest.fixture(autouse=True)
def no_real_usb(monkeypatch):
    """Tests see no USB devices in sysfs unless they build their own tree."""
    monkeypatch.setattr(fw, "usb_devices", lambda sysfs=None, ids=None: [])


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
        board=None,
        portapack=None,
        kind=None,
        any_radio=False,
        limit=8,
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


HF_CURRENT = """AirSpy HF library version: 1.6.8

S/N: 0x016ABC1234567812
Part ID: 0x00000002
Firmware Version: R5.0.1-CD
Available sample rates: 912 kS/s 768 kS/s 192 kS/s

S/N: 0x016ABC1234567813
Part ID: 0x00000001
Firmware Version: R6.0.1
Available sample rate: 384 kS/s

S/N: 0x016ABC1234567814
Part ID: 0x00000003
Firmware Version: R2.0.0
"""


def test_airspyhf_real_status_is_model_specific_and_report_only():
    run = runner_for(airspyhf_info=HF_CURRENT)
    out = io.StringIO()
    assert fw.cmd_status(args(json=True), out, run, lambda _: pytest.fail("unexpected fetch")) == 0
    rows = json.loads(out.getvalue())["radios"]
    assert [r["board"] for r in rows] == [
        "Airspy HF+ Discovery",
        "Airspy HF+ Dual Port",
        "Airspy Ranger",
    ]
    assert all(r["action"] == "report only" and not r["latest"] for r in rows)
    assert all(r["tools"] == "1.6.8" for r in rows)
    discovery, dual, ranger = [r["notes"] for r in rows]
    assert "update is documented" in discovery[0] and "/airspy-hf-discovery/" in discovery[0]
    assert discovery[1].endswith("912, 768, 192")
    assert "Avoid downgrading" in dual[0] and "/airspy-hf-plus/" in dual[0]
    assert dual[1].endswith("384")
    assert "/airspy-ranger/" in ranger[0] and "R6" not in ranger[0]
    assert not any("flash" in c[0] for c in run.calls)
    radios = fw.parse_airspyhf_info(HF_CURRENT)
    assert all(r.target is None for r in radios)
    with pytest.raises(fw.FirmwareError):
        fw.pick_radio(radios, fw.TARGETS["airspy"], None, [])


def test_airspyhf_old_multiboard_never_shifts_firmware_by_one_receiver():
    block = """Found AirSpy board 1
Firmware Version: R1.00.00
Part ID Number: 0x00000001
Serial Number: 0x3230342034313037
Supported sample rates:
    0.768000 MSPS
Close board 1
"""
    other = block.replace("3037", "3038").replace("R1.00.00", "R7.0.0")
    a, b = fw.parse_airspyhf_info("airspyhf_lib_version: 1.4.1\n" + block + other)
    assert a.board_id == 1 and a.tools == "1.4.1"
    assert a.serial.endswith("3037") and "special recovery" in a.notes[0] and "768" in a.notes[1]
    assert b.serial.endswith("3038") and "Avoid downgrading" in b.notes[0]


def test_airspyhf_missing_and_conflicting_data_does_not_suggest_updates():
    reports = """S/N: 0x1234
Part ID: 0x00000002
Firmware Version:
airspyhf_board_partid_serialno_read() failed
Firmware Version: R5.1.1
S/N: 0x1235
Part ID: 0x1
Part ID: 0x2
Firmware Version: R1.2.3
S/N: 0x1236
Part ID: 0xF
Firmware Version: R1.2.3
"""
    a, b, c = fw.parse_airspyhf_info(reports)
    assert a.firmware == "" and "Check the installed version" in a.notes[0]
    assert all("Unknown model" in r.notes[0] for r in (b, c))
    assert not fw.parse_airspyhf_info("S/N: \nPart ID: 0x2\n")
    assert not fw.parse_airspyhf_info("S/N: 0x123456789abcdef01\n")
    assert len(fw.parse_airspyhf_info(HF_CURRENT * 100)) <= 32
    assert not fw.parse_airspyhf_info(HF_CURRENT + "X" * 131072)


@pytest.mark.parametrize("rates", ["Available sample rate: 912 kS/s\n\n", ""])
def test_airspyhf_failed_id_on_stderr_cannot_assign_the_next_firmware(rates):
    # The first receiver has no version. The second has no ID. run() joins
    # stdout and stderr, so the error lines arrive after both receivers.
    stdout = (
        "S/N: 0x016ABC1234567812\nPart ID: 0x2\n"
        + rates
        + "Firmware Version: R1.00.00\nAvailable sample rate: 768 kS/s\n"
    )
    stderr = "airspyhf_version_string_read() failed\nairspyhf_board_partid_serialno_read() failed"
    (radio,), notes = fw.detect(runner_for(airspyhf_info=stdout + stderr))
    assert radio.board == "Airspy HF+ Discovery" and not radio.firmware
    assert not any("recovery" in n or "768" in n or "updater" in n for n in radio.notes)
    assert any("airspyhf_info" in n and "incomplete" in n for n in notes)


@pytest.mark.parametrize("sep", ["\n\n", "\nAvailable sample rate: 912 kS/s\n"])
def test_airspyhf_unnamed_record_cannot_supply_a_version(sep):
    (r,) = fw.parse_airspyhf_info(
        "S/N: 0x016ABC1234567812\nPart ID: 0x2" + sep + "Firmware Version: R1.00.00\n"
    )
    assert not r.firmware and "recovery" not in r.notes[0]


@pytest.mark.parametrize(
    "output",
    [
        "",
        "airspyhf_open() receiver #1 failed",
        "airspyhf_board_partid_serialno_read() failed",
        "Firmware Version: R1.00.00",
        "S/N: 0x0\nPart ID: 1\nFirmware Version: R1.00.00",
        (124, "(airspyhf_info timed out after 20 s)"),
        (1, HF_CURRENT),
    ],
)
def test_airspyhf_incomplete_tool_report_without_sysfs(output):
    out = io.StringIO()
    run = runner_for(airspyhf_info=output)
    assert fw.cmd_status(args(offline=True, json=True), out, run) == 0
    report = json.loads(out.getvalue())
    assert not report["radios"]
    assert any("airspyhf_info" in n and "incomplete" in n for n in report["notes"])
    assert not any("recovery" in n or "update is documented" in n for n in report["notes"])


def test_airspyhf_normal_empty_inventory_and_usb_only_status(monkeypatch, tmp_path):
    empty = (1, "AirSpy HF library version: 1.6.8\n\nNo devices attached.\n")
    _, notes = fw.detect(runner_for(airspyhf_info=empty))
    assert not any("airspyhf_info" in n for n in notes)
    monkeypatch.setattr(fw, "usb_devices", REAL_USB_DEVICES)
    usb = fake_sysfs(tmp_path, {"1-4": {"idVendor": "03eb", "idProduct": "800c"}})
    out = io.StringIO()
    assert fw.cmd_status(args(offline=True), out, runner_for(), sysfs=usb, proc=tmp_path) == 0
    text = out.getvalue()
    assert "No HackRF, Airspy or bladeRF found" not in text
    assert "USB port 1-4" in text and "airspyhf_info is not installed" in text


def test_airspyhf_repeated_tool_serial_cannot_identify_a_port_or_model(monkeypatch, tmp_path):
    monkeypatch.setattr(fw, "usb_devices", REAL_USB_DEVICES)
    usb = fake_sysfs(
        tmp_path,
        {
            "1-3": {
                "idVendor": "03eb",
                "idProduct": "800c",
                "serial": "AIRSPYHF SN:016ABC1234567812",
            }
        },
    )
    output = HF_CURRENT.replace("0x016ABC1234567813", "16abc1234567812")
    (a, b, ranger), notes = fw.detect(runner_for(airspyhf_info=output), usb, tmp_path)
    for r in (a, b):
        assert r.usb is None and r.board_id is None and not r.firmware
        assert "duplicate" in r.notes[0].lower() and "updater" not in r.notes[0]
    assert ranger.board_id == 3 and any("no unique" in n for n in notes)


def test_airspyhf_report_limits_cannot_hide_a_duplicate_outside_the_window():
    text = "".join(
        f"S/N: 0x{n:016x}\nPart ID: 2\nFirmware Version: R5.0.0\n"
        for n in range(1, fw.HF_BOARD_LIMIT + 1)
    )
    rates = "Available sample rates:" + " 912 kS/s" * (fw.HF_RATE_LIMIT + 1) + "\n"
    rows = fw.parse_airspyhf_info(text + rates)
    assert len(rows) == fw.HF_BOARD_LIMIT
    assert rows[-1].notes[1].count("912") == fw.HF_RATE_LIMIT
    assert fw.parse_airspyhf_info(text + "S/N: 0x1\nPart ID: 1\n") == []


@pytest.mark.parametrize(
    "ports", [[], ["116ABC1234567812"], ["016abc1234567812"] * 2, ["016abc1234567812"]]
)
def test_airspyhf_usb_match_requires_one_full_serial(monkeypatch, tmp_path, ports):
    monkeypatch.setattr(fw, "usb_devices", REAL_USB_DEVICES)
    usb = {
        f"1-{i}": {
            "idVendor": "03eb",
            "idProduct": "800c",
            "serial": "AIRSPYHF SN:" + sn,
            "speed": "480",
        }
        for i, sn in enumerate(ports)
    }
    sysfs = fake_sysfs(tmp_path, usb)
    # Clock monitoring and recovery use the default set, not the reporting set.
    assert not REAL_USB_DEVICES(sysfs)
    radios, notes = fw.detect(runner_for(airspyhf_info=HF_CURRENT), sysfs, tmp_path)
    if ports == ["016abc1234567812"]:
        assert radios[0].usb["speed"] == "480" and radios[0].usb["port"] == "1-0"
        assert not any("no unique" in n for n in notes)
    else:
        assert not radios[0].usb
        assert sum("no unique" in n for n in notes) == len(ports)
        if len(ports) == 2:
            assert "duplicate" in radios[0].notes[0].lower() and not radios[0].firmware
    assert not radios[1].usb and not radios[2].usb
    _, missing = fw.detect(runner_for(), sysfs, tmp_path)
    assert sum("no unique" in n for n in missing) == len(ports)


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
        assert any(re.search(p, asset) for p in target.assets), asset
        assert size > 0 and (digest == "" or re.fullmatch(r"[0-9a-f]{64}", digest))
        assert tag.startswith("v")


def test_extract_picks_one_image_and_excludes_other_boards():
    hackrf = fw.TARGETS["hackrf"]
    name, data = fw.extract(HACKRF_TAR, "h.tar.xz", fw.patterns_for(hackrf, "one"))
    assert name.endswith("hackrf_one_usb.bin") and data == b"STOCK-BIN"
    _, pro = fw.extract(HACKRF_TAR, "h.tar.xz", fw.patterns_for(hackrf, "pro"))
    assert pro == b"PRO-BIN"
    _, dfu = fw.extract(HACKRF_TAR, "h.tar.xz", fw.patterns_for(hackrf, "one", dfu=True))
    assert dfu == b"STOCK-DFU"
    t = fw.TARGETS["mayhem"]
    assert fw.extract(MAYHEM_ZIP, "m.zip", fw.patterns_for(t, "one")) == (
        "firmware/firmware_hackrf.bin",
        b"MAYHEM",
    )
    assert fw.extract(MAYHEM_ZIP, "m.zip", fw.patterns_for(t, "pro"))[1] == b"PRO"
    assert fw.extract(MAYHEM_ZIP, "m.zip", fw.patterns_for(t, "portarf"))[1] == b"PORTARF"
    old = zip_of({"portapack-h1_h2-mayhem.bin": b"OLD", "hackrf_one_usb.dfu": b""})
    assert fw.extract(old, "m.zip", fw.patterns_for(t, "one"))[1] == b"OLD"
    assert fw.extract(b"RAW", "image.bin", (r"\.bin$",)) == ("image.bin", b"RAW")
    with pytest.raises(fw.FirmwareError, match="no image for board 'portarf'"):
        fw.patterns_for(hackrf, "portarf")
    two = zip_of({"a.bin": b"1", "b.bin": b"2"})
    with pytest.raises(fw.FirmwareError, match=r"found 2 .*a\.bin, b\.bin"):
        fw.extract(two, "m.zip", r"\.bin$")
    with pytest.raises(fw.FirmwareError, match="unknown archive"):
        fw.extract(b"", "m.rar", r"\.bin$")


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
    assert [c[0] for c in run.calls] == [
        "hackrf_info",
        "airspy_info",
        "airspyhf_info",
        "lsusb",
        "bladeRF-cli",
    ]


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
    blob = zip_of(
        {
            "airspy_fw/airspy_rom_to_ram/airspy_rom_to_ram.bin": struct.pack(
                "<II", 0x10091FE0, 0x101
            )
            + b"AB" * 200
        }
    )
    r, url = rel("v1.0.0-rc11", "airspy_fw_v1.0.0-rc11.zip", blob, digest=False)
    fetch = github("airspy/airspyone_firmware", [r], {url: blob})
    tools = runner_for(airspy_info=AIRSPY, airspy_spiflash="ok")

    def run(argv, timeout):
        if argv[0] == "airspy_si5351c":
            return 0, "[  0] -> 0x10" if argv[4] == "0" else "[ 15] -> 0x00"
        return tools(argv, timeout)

    run.calls = tools.calls
    out = io.StringIO()
    assert fw.cmd_flash(args(target="airspy", confirm="AACD"), out, run, fetch) == 1
    assert "pass --sha256" in out.getvalue()
    out = io.StringIO()
    a = args(target="airspy", confirm="AACD", sha256=sha(blob))
    assert fw.cmd_flash(a, out, run, fetch) == 1
    assert "reviewed rc10-6 stock payload" in out.getvalue()
    assert not any(c[0] == "airspy_spiflash" for c in run.calls)
    _, image = fw.extract(blob, "image.zip", fw.patterns_for(fw.TARGETS["airspy"], "one"))
    monkeypatch.setattr(fw.firmware_airspy, "STOCK_DIGEST", sha(image))
    assert fw.cmd_flash(a, out, run, fetch) == 0, out.getvalue()
    calls = [c for c in run.calls if c[0] == "airspy_spiflash"]
    # The stored clock correction (-a 0x20000) is read before and after; not part of the plan.
    assert next(c for c in calls if "-a" in c)[-4:] == ["-a", "0x20000", "-l", "12"]
    spi = [c for c in calls if "-a" not in c]
    assert spi[0][:4] == ["airspy_spiflash", "-s", "0x644064DC2354AACD", "-r"]
    assert [c[3] for c in spi] == ["-r", "-r", "-w", "-r"]
    assert all(c[-2:] == ["-l", "65536"] for c in spi if "-r" in c)
    assert spi[2][4].endswith("airspy_rom_to_ram.bin")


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


def test_status_does_not_offer_unreviewed_airspy_release():
    response, _ = rel("v1.0.0-rc11", "airspy_fw_v1.0.0-rc11.zip", b"x")
    out = io.StringIO()
    run = runner_for(airspy_info=AIRSPY)
    assert fw.cmd_status(args(), out, run, lambda url: json.dumps(response).encode()) == 0
    assert "latest v1.0.0-rc11  -> report only (unreviewed Airspy release)" in out.getvalue()
    assert "flash airspy" not in out.getvalue()


def test_airspy_catalogue_distinguishes_reviewed_payload_from_latest():
    newer, _ = rel("v1.0.0-rc11", "airspy_fw_v1.0.0-rc11.zip", b"x")
    stock, _ = rel("v1.0.0-rc10-6", "airspy_fw_v1.0.0-rc10-6-g4008185.zip", b"y")
    fetch = github("airspy/airspyone_firmware", [newer, stock], {})
    out = io.StringIO()
    assert fw.cmd_list(args(target="airspy"), out, fetch) == 0
    assert "rc11.zip  [GitHub digest]  unreviewed" in out.getvalue()
    assert "g4008185.zip  [GitHub digest]  reviewed payload" in out.getvalue()
    assert "<- default" not in out.getvalue()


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


# ------------------------------------------------------------ catalogue


def test_radio_targets_and_boards():
    (m,) = fw.parse_hackrf_info(HACKRF_STOCK.replace("2018.01.1", "n_261029"))
    assert m.mayhem is True and m.target == "mayhem-nightly"
    (r,) = fw.parse_hackrf_info(HACKRF_STOCK)
    assert r.board_id == 2 and r.tools == "2024.02.1" and r.board_key == "one"
    (p,) = fw.parse_hackrf_info(HACKRF_STOCK.replace("2 (HackRF One)", "5 (HackRF Pro)"))
    assert p.board_key == "pro" and p.board_id == 5
    (a,) = fw.parse_airspy_info(AIRSPY)
    assert a.board_id == 0 and a.tools == "1.0.11"


def test_nightly_release_and_listing():
    stable, _ = rel("v2.4.0", "FIRMWARE_mayhem_v2.4.0.zip", b"s")
    n1, _ = rel("nightly-tag-2026-12-14", "FIRMWARE_mayhem_n_261214.zip", b"n", prerelease=True)
    n2, _ = rel("nightly-tag-2026-12-13", "FIRMWARE_mayhem_n_261213.zip", b"m", prerelease=True)
    n3, _ = rel("nightly-tag-2026-12-12", "README.md", b"x", prerelease=True)
    n3["assets"] = [n3["assets"][0]]  # no firmware asset at all
    fetch = github("portapack-mayhem/mayhem-firmware", [n1, n2, n3, stable], {})
    night = fw.release(fw.TARGETS["mayhem-nightly"], fetcher=fetch)
    assert night.tag == "nightly-tag-2026-12-14" and night.asset.endswith("n_261214.zip")
    assert fw.release(fw.TARGETS["mayhem"], fetcher=fetch).tag == "v2.4.0"
    listed = fw.releases(fw.TARGETS["mayhem-nightly"], 5, fetch)
    assert [r.tag for r in listed[:2]] == ["nightly-tag-2026-12-14", "nightly-tag-2026-12-13"]
    assert isinstance(listed[2], str) and "no asset" in listed[2]
    assert [r.tag for r in fw.releases(fw.TARGETS["mayhem"], 5, fetch)] == ["v2.4.0"]
    assert len(fw.releases(fw.TARGETS["mayhem-nightly"], 1, fetch)) == 1


def test_releases_pages_through_a_long_list():
    nightlies = [
        rel(f"nightly-tag-{i}", f"FIRMWARE_mayhem_n_{i}.zip", b"n", prerelease=True)[0]
        for i in range(150)
    ]
    stable, _ = rel("v2.4.0", "FIRMWARE_mayhem_v2.4.0.zip", b"s")
    everything = [*nightlies, stable]
    seen = []

    def fetch(url):
        seen.append(url)
        page = int(url.rsplit("page=", 1)[1])
        return json.dumps(everything[(page - 1) * 100 : page * 100]).encode()

    found = fw.releases(fw.TARGETS["mayhem"], 3, fetch)
    assert [r.tag for r in found] == ["v2.4.0"] and len(seen) == 2


def test_list_command(monkeypatch):
    blob = b"tarball"
    good, _ = rel("v2030.01.1", "hackrf-2030.01.1.tar.xz", blob)
    old, _ = rel("v2018.01.1", "hackrf-2018.01.1.tar.xz", b"old", digest=False)
    fetch = github("greatscottgadgets/hackrf", [good, old], {})
    monkeypatch.setitem(
        fw.PINS, ("greatscottgadgets/hackrf", "v2018.01.1", old["assets"][1]["name"]), (3, "a" * 64)
    )
    out = io.StringIO()
    assert fw.cmd_list(args(target="hackrf"), out, fetch) == 0
    text = out.getvalue()
    assert "v2030.01.1" in text and "[GitHub digest]  <- default" in text
    assert "v2018.01.1" in text and "[sdrbox pin]" in text
    monkeypatch.delitem(
        fw.PINS, ("greatscottgadgets/hackrf", "v2018.01.1", "hackrf-2018.01.1.tar.xz")
    )
    out = io.StringIO()
    fw.cmd_list(args(target="hackrf"), out, fetch)
    assert "[no checksum: needs --sha256]" in out.getvalue()
    out = io.StringIO()
    fw.cmd_list(args(target=None, offline=True), out, fetch)
    text = out.getvalue()
    for name in fw.TARGETS:
        assert f"{name}: " in text
    assert "nightly" in text.lower()

    def broken(url):
        raise OSError("404 Not Found")

    out = io.StringIO()
    fw.cmd_list(args(target="airspy"), out, broken)
    assert "releases unknown: 404" in out.getvalue()
    out = io.StringIO()
    fw.cmd_list(args(target="airspy"), out, lambda url: b"[]")
    assert "no releases" in out.getvalue()


# ------------------------------------------------------------ model detection and guards


def hackrf(**kw):
    (r,) = fw.parse_hackrf_info(HACKRF_STOCK)
    for k, v in kw.items():
        setattr(r, k, v)
    return r


def test_guard_refuses_wrong_hardware_and_old_tools():
    stock, mayhem = fw.TARGETS["hackrf"], fw.TARGETS["mayhem"]
    with pytest.raises(fw.FirmwareError, match="in use by sdrbox"):
        fw.guard(stock, hackrf(users=["sdrbox (pid 12)"]), False)
    with pytest.raises(fw.FirmwareError, match=r"board ID 1 .Jawbreaker"):
        fw.guard(stock, hackrf(board_id=1, board="Jawbreaker"), False)
    with pytest.raises(fw.FirmwareError, match=r"host tools 2023\.01\.1 or newer"):
        fw.guard(stock, hackrf(revision="r9", tools="2022.09.1"), False)
    with pytest.raises(fw.FirmwareError, match="predates support for hardware r9"):
        fw.guard(stock, hackrf(revision="r9"), False, tag="v2021.03.1")
    with pytest.raises(fw.FirmwareError, match=r"needs Mayhem v2\.0\.0"):
        fw.guard(mayhem, hackrf(mayhem=True), False, tag="v1.9.1", portapack="H4M")
    assert fw.guard(mayhem, hackrf(mayhem=True), False, tag="v2.4.0", portapack="H4M")
    with pytest.raises(fw.FirmwareError, match="use --board pro"):
        fw.guard(stock, hackrf(board="HackRF Pro", board_id=5), False, board="one")
    assert fw.guard(stock, hackrf(board="HackRF Pro", board_id=5), False, board="pro") == []
    with pytest.raises(fw.FirmwareError, match="use --board one"):
        fw.guard(stock, hackrf(), False, board="pro")
    air = fw.TARGETS["airspy"]
    (a,) = fw.parse_airspy_info(AIRSPY.replace("0 (AIRSPY)", "2 (OTHER)"))
    with pytest.raises(fw.FirmwareError, match="board ID 2"):
        fw.guard(air, a, False)


def test_guard_warnings():
    stock, mayhem = fw.TARGETS["hackrf"], fw.TARGETS["mayhem"]
    w = fw.guard(stock, hackrf(tools="2018.01.1"), False, tag="v2018.01.1")
    assert any("hackrf_cpldjtag" in x for x in w) and any("tools 2018.01.1 are old" in x for x in w)
    w = fw.guard(stock, hackrf(usb={"speed": "12", "hubs": 2, "port": "1-4.2.1"}), False)
    assert any("12 Mbit/s" in x for x in w) and any("2 USB hub" in x for x in w)
    w = fw.guard(mayhem, hackrf(mayhem=True), False, portapack="H2+")
    assert any("battery" in x for x in w)
    assert any(
        "nightly" in x.lower() for x in fw.guard(fw.TARGETS["mayhem-nightly"], hackrf(), False)
    )


def fake_sysfs(root, devices):
    for name, attrs in devices.items():
        d = root / name
        d.mkdir(parents=True)
        for k, v in attrs.items():
            (d / k).write_text(v + "\n")
    return root


SYSFS = {
    "1-4": {"idVendor": "1d50", "idProduct": "6089", "speed": "480",
            "serial": "0000000000000000457863c8213a4e4f", "busnum": "1", "devnum": "7"},
    "1-5.3": {"idVendor": "1d50", "idProduct": "60a1", "speed": "12",
              "serial": "AIRSPY SN:644064DC2354AACD", "busnum": "1", "devnum": "9"},
    "1-6": {"idVendor": "0bda", "idProduct": "2838"},
}  # fmt: skip


def fake_proc(root, holders):
    for pid, (comm, node) in holders.items():
        (root / pid / "fd").mkdir(parents=True)
        (root / pid / "comm").write_text(comm + "\n")
        (root / pid / "fd" / "5").symlink_to(node)
    return root


def test_usb_devices_and_holders(tmp_path):
    sysfs = fake_sysfs(tmp_path / "sys", SYSFS)
    devs = REAL_USB_DEVICES(sysfs)
    assert [(d["kind"], d["port"], d["hubs"]) for d in devs] == [
        ("hackrf", "1-4", 0),
        ("airspy", "1-5.3", 1),
    ]
    assert REAL_USB_DEVICES(tmp_path / "missing") == []
    proc = fake_proc(
        tmp_path / "proc",
        {"321": ("rx_sdr", "/dev/bus/usb/001/007"), "400": ("cat", "/dev/null")},
    )
    assert fw.holders("1", "7", proc) == ["rx_sdr (pid 321)"]
    assert fw.holders("1", "9", proc) == [] and fw.holders("x", "1", proc) == []


def test_detect_reads_sysfs_and_proc(tmp_path, monkeypatch):
    monkeypatch.setattr(fw, "usb_devices", REAL_USB_DEVICES)
    sysfs = fake_sysfs(tmp_path / "sys", SYSFS)
    proc = fake_proc(tmp_path / "proc", {"321": ("sdrbox", "/dev/bus/usb/001/007")})
    run = runner_for(hackrf_info=HACKRF_STOCK, airspy_info=AIRSPY)
    radios, _ = fw.detect(run, sysfs, proc)
    h = next(r for r in radios if r.kind == "hackrf")
    a = next(r for r in radios if r.kind == "airspy")
    assert h.usb["port"] == "1-4" and h.usb["hubs"] == 0 and h.users == ["sdrbox (pid 321)"]
    assert a.usb["port"] == "1-5.3" and a.usb["speed"] == "12" and a.users == []

    out = io.StringIO()
    fw.cmd_status(args(offline=True), out, run, sysfs=sysfs, proc=proc)
    text = out.getvalue()
    assert "host tools 2024.02.1  USB 480 Mbit/s port 1-4" in text
    assert "in use by sdrbox (pid 321)" in text

    out = io.StringIO()
    code = fw.cmd_flash(args(confirm="4e4f"), out, run, hackrf_fetcher(), sysfs=sysfs, proc=proc)
    assert code == 1 and "in use by sdrbox" in out.getvalue()


def test_busy_radio_is_explained():
    busy = runner_for(hackrf_info=(1, "hackrf_open() failed: Resource busy (-1000)"))
    radios, notes = fw.detect(busy)
    assert radios == [] and any("in use" in n for n in notes)
    with pytest.raises(fw.FirmwareError, match=r"no hackrf found.*systemctl stop sdrbox"):
        fw.pick_radio(radios, fw.TARGETS["hackrf"], None, notes)


# ------------------------------------------------------------ backups and restore


def spiflash_runner(hackrf_text=HACKRF_STOCK, flash=b"OLD-FLASH"):
    """hackrf_spiflash -r writes `flash` to the backup path, like the real tool."""
    calls = []

    def run(argv, timeout):
        calls.append(list(argv))
        if argv[0] == "hackrf_info":
            return 0, hackrf_text
        if argv[0] == "hackrf_spiflash":
            if "-r" in argv:
                Path(argv[argv.index("-r") + 1]).write_bytes(flash)
            return 0, ""
        return 127, ""

    run.calls = calls
    return run


def test_flash_backup_note_then_restore(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    run = spiflash_runner(HACKRF_MAYHEM)
    blob = MAYHEM_ZIP
    r, url = rel("v9.9.9", "FIRMWARE_mayhem_v9.9.9.zip", blob)
    fetch = github("portapack-mayhem/mayhem-firmware", [r], {url: blob})
    out = io.StringIO()
    assert fw.cmd_flash(args(target="mayhem", confirm="4e4f"), out, run, fetch) == 0, out.getvalue()
    ((path, note),) = fw.list_backups(tmp_path / "sdrbox" / "firmware" / "backups")
    assert path.read_bytes() == b"OLD-FLASH"
    assert note["firmware"] == "v2.0.1" and note["sha256"] == sha(b"OLD-FLASH")
    assert note["replaced_by"].endswith("firmware/firmware_hackrf.bin")

    out = io.StringIO()
    fw.cmd_backups(args(), out)
    assert "firmware v2.0.1" in out.getvalue()

    # restore: same checks, the backup goes back with -w (after a new backup)
    run2 = spiflash_runner(HACKRF_MAYHEM.replace("v2.0.1", "v9.9.9"), flash=b"NEWER")
    out = io.StringIO()
    assert fw.cmd_restore(args(backup=str(path), confirm="4e4f"), out, run2) == 0, out.getvalue()
    writes = [c for c in run2.calls if "-w" in c]
    assert writes[0][-1] == str(path)
    assert "(was v2.0.1)" in out.getvalue()


def test_restore_refuses_bad_backups(tmp_path):
    b = tmp_path / "hackrf-213a4e4f-1.bin"
    b.write_bytes(b"IMAGE")
    run = spiflash_runner()
    out = io.StringIO()
    assert fw.cmd_restore(args(backup=str(b), confirm="4e4f"), out, run) == 1
    assert "pass --sha256" in out.getvalue()
    out = io.StringIO()
    assert fw.cmd_restore(args(backup=str(b), sha256=sha(b"IMAGE")), out, run) == 1
    assert "--kind" in out.getvalue()
    out = io.StringIO()
    a = args(backup=str(b), sha256=sha(b"IMAGE"), kind="hackrf", dry_run=True)
    assert fw.cmd_restore(a, out, run) == 0
    b.with_suffix(".json").write_text(
        json.dumps(
            {"kind": "hackrf", "serial": "other", "sha256": sha(b"IMAGE"), "firmware": "2018.01.1"}
        )
    )
    out = io.StringIO()
    assert fw.cmd_restore(args(backup=str(b), dry_run=True), out, run) == 1
    assert "--any-radio" in out.getvalue()
    out = io.StringIO()
    assert fw.cmd_restore(args(backup=str(b), dry_run=True, any_radio=True), out, run) == 0
    b.write_bytes(b"TAMPERED")
    out = io.StringIO()
    assert fw.cmd_restore(args(backup=str(b), any_radio=True), out, run) == 1
    assert "differs" in out.getvalue()
    out = io.StringIO()
    fw.cmd_backups(args(backup_dir=str(tmp_path / "none")), out)
    assert "No backups" in out.getvalue()
