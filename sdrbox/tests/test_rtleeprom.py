"""`sdrbox rtl-eeprom`: EEPROM parsing, backups and the bias-tee flag."""

import io
import json
from pathlib import Path

import pytest
from sdrbox.cli import main

from sdrbox import rtleeprom as re_


def image(manufacturer="Realtek", product="RTL2838UHIDIR", serial="00000001", flags=0x16):
    """A 256-byte EEPROM laid out as rtl_eeprom.c writes it."""
    data = bytearray(b"\xff" * 256)
    data[0:9] = bytes([0x28, 0x32, 0xDA, 0x0B, 0x38, 0x28, 0xA5, flags, 0x02])
    pos = 9
    for text in (manufacturer, product, serial):
        enc = text.encode("utf-16-le")
        data[pos] = len(enc) + 2
        data[pos + 1] = 0x03
        data[pos + 2 : pos + 2 + len(enc)] = enc
        pos += len(enc) + 2
    return bytes(data)


class Sticks:
    """Fake rtl_test / rtl_eeprom over a list of EEPROM images."""

    def __init__(self, *images, tuner="Rafael Micro R820T", blog=False, fail_write=False):
        self.images = list(images)
        self.tuner = tuner
        self.blog = blog
        self.fail_write = fail_write
        self.calls = []

    def __call__(self, argv, timeout, stdin=None):
        argv = list(argv)
        self.calls.append((argv, stdin))
        if argv[0] == "rtl_test":
            lines = [f"Found {len(self.images)} device(s):"]
            for i, img in enumerate(self.images):
                lines.append(f"  {i}:  Realtek, RTL2838UHIDIR, SN: {re_.parse(img).serial}")
            return 0, "\n".join(lines) + "\n"
        if argv[0] == "rtl_eeprom":
            i = int(argv[argv.index("-d") + 1])
            label = "Bias Tee always on:\tno" if self.blog else "IR endpoint enabled:\tyes"
            head = f"Found {self.tuner} tuner\nCurrent configuration:\n{label}\n"
            if "-r" in argv:
                Path(argv[argv.index("-r") + 1]).write_bytes(self.images[i])
                return 0, head
            if self.fail_write:
                return 1, head + "Error while writing EEPROM: -1"
            assert stdin == "y\n"
            img = bytearray(self.images[i])
            if "-w" in argv:
                img = bytearray(Path(argv[argv.index("-w") + 1]).read_bytes())
            for flag in ("-b", "-i"):
                if flag in argv:
                    v = argv[argv.index(flag) + 1]
                    on = v == "1" if flag == "-b" else v == "0"
                    img[7] = img[7] & ~0x02 if on else img[7] | 0x02
            self.images[i] = bytes(img)
            return 0, head + "Configuration successfully written."
        return 127, "not installed"


def run(argv, sticks, tmp_path, answer=None):
    out = io.StringIO()
    args = [*argv, "--backup-dir", str(tmp_path / "bk")]
    from sdrbox.cli import build_parser

    ns = build_parser().parse_args(["rtl-eeprom", *args])
    code = re_._dispatch(ns, out, sticks, (lambda p: answer) if answer is not None else None)
    return code, out.getvalue()


def test_parse_reads_strings_and_flags():
    e = re_.parse(image(serial="00001090", flags=0x14))
    assert e.valid and e.manufacturer == "Realtek" and e.serial == "00001090"
    assert e.vendor_id == 0x0BDA and e.product_id == 0x2838 and e.have_serial
    assert e.bias_always_on
    assert not re_.parse(image(flags=0x16)).bias_always_on
    assert not re_.parse(b"\x00" * 256).valid
    assert re_.parse(b"\x28\x32" + b"\x00" * 14).manufacturer == ""


def test_status_lists_every_stick(tmp_path):
    sticks = Sticks(image(serial="00001090"), image(serial="00000433", flags=0x14))
    code, text = run([], sticks, tmp_path)
    assert code == 0
    assert "stick 0: Realtek / RTL2838UHIDIR  serial 00001090" in text
    assert "tuner Rafael Micro R820T" in text
    assert "bias-tee always on: yes" in text
    assert "osmocom's" in text  # the bit only matters with the Blog driver
    assert not (tmp_path / "bk").exists()  # status saves nothing


def test_status_flags_a_v4_with_changed_strings(tmp_path):
    _, text = run([], Sticks(image(), tuner="Rafael Micro R828D", blog=True), tmp_path)
    assert "R828D" in text and "Blog V4" in text
    assert "osmocom's" not in text
    ok = Sticks(image("RTLSDRBlog", "Blog V4"), tuner="Rafael Micro R828D")
    _, text = run([], ok, tmp_path)
    assert "warning" not in text


def test_status_without_sticks(tmp_path):
    code, text = run([], Sticks(), tmp_path)
    assert code == 1 and "No RTL-SDR stick" in text


def test_backup_saves_image_and_note(tmp_path):
    code, text = run(["backup"], Sticks(image(serial="00001090")), tmp_path)
    assert code == 0, text
    saved = list((tmp_path / "bk").glob("rtlsdr-00001090-*.eeprom"))
    assert len(saved) == 1 and saved[0].read_bytes() == image(serial="00001090")
    note = json.loads(saved[0].with_suffix(".json").read_text())
    assert note["kind"] == "rtlsdr-eeprom" and note["serial"] == "00001090"


@pytest.mark.parametrize(("blog", "flag"), [(False, ["-i", "0"]), (True, ["-b", "1"])])
def test_bias_on_backs_up_then_writes(tmp_path, blog, flag):
    sticks = Sticks(image(serial="00001090"), blog=blog)
    code, text = run(["bias", "on", "0", "--confirm", "1090"], sticks, tmp_path)
    assert code == 0, text
    assert re_.parse(sticks.images[0]).bias_always_on
    write = [c for c, _ in sticks.calls if c[0] == "rtl_eeprom" and "-r" not in c]
    assert write == [["rtl_eeprom", "-d", "0", *flag]]
    assert "DC-short" in text
    assert list((tmp_path / "bk").glob("*.eeprom"))
    if not blog:
        assert "only the RTL-SDR Blog driver" in text


def test_bias_off_and_already_set(tmp_path):
    sticks = Sticks(image(serial="00001090", flags=0x14), blog=True)
    code, text = run(["bias", "off", "0", "--confirm", "1090"], sticks, tmp_path)
    assert code == 0 and not re_.parse(sticks.images[0]).bias_always_on
    code, text = run(["bias", "off", "0"], sticks, tmp_path)
    assert code == 0 and "already off" in text


def test_bias_needs_confirmation_and_one_stick(tmp_path):
    sticks = Sticks(image(serial="00001090"))
    code, text = run(["bias", "on", "0"], sticks, tmp_path, answer="nope")
    assert code == 3 and "Not confirmed" in text
    assert not re_.parse(sticks.images[0]).bias_always_on
    code, text = run(["bias", "on", "0", "--dry-run"], sticks, tmp_path)
    assert code == 0 and "Dry run" in text
    two = Sticks(image(serial="1"), image(serial="2"))
    code, text = run(["bias", "on", "1", "--confirm", "0002"], two, tmp_path)
    assert code == 2 and "--several" in text
    code, text = run(["bias", "on", "5"], Sticks(image()), tmp_path)
    assert code == 2 and "no stick with index 5" in text


def test_failed_write_points_at_restore(tmp_path):
    sticks = Sticks(image(serial="00001090"), fail_write=True)
    code, text = run(["bias", "on", "0", "--confirm", "1090"], sticks, tmp_path)
    assert code == 1 and "sdrbox rtl-eeprom restore" in text


def test_restore_writes_a_saved_image(tmp_path):
    saved = tmp_path / "old.eeprom"
    saved.write_bytes(image(serial="00001090", flags=0x16))
    sticks = Sticks(image(serial="00001090", flags=0x14))
    code, text = run(["restore", str(saved), "0", "--confirm", "1090"], sticks, tmp_path)
    assert code == 0, text
    assert sticks.images[0] == saved.read_bytes()
    bad = tmp_path / "bad.eeprom"
    bad.write_bytes(b"\x00" * 10)
    code, text = run(["restore", str(bad), "0"], sticks, tmp_path)
    assert code == 1 and "not a 256-byte" in text
    code, text = run(["restore", str(tmp_path / "missing"), "0"], sticks, tmp_path)
    assert code == 1


def test_restore_warns_about_another_serial(tmp_path):
    saved = tmp_path / "other.eeprom"
    saved.write_bytes(image(serial="00000433"))
    code, text = run(
        ["restore", str(saved), "0", "--dry-run"], Sticks(image(serial="00001090")), tmp_path
    )
    assert code == 0 and "from serial 00000433" in text


@pytest.mark.parametrize(
    "argv",
    [["bias", "maybe", "0"], ["bias", "on"], ["restore", "x"], ["status", "3"], ["backup", "x"]],
)
def test_usage_errors(tmp_path, argv):
    code, _ = run(argv, Sticks(image()), tmp_path)
    assert code == 2


def test_cli_wiring(tmp_path, monkeypatch):
    out = io.StringIO()
    with pytest.raises(SystemExit):
        main(["rtl-eeprom", "--help"], out)
