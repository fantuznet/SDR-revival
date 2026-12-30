# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline checks for the R2 source pin, extraction limits, RAM layout and repeat builds."""

import hashlib
import io
import struct
import sys
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build
import overlay


def archive(*entries):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for name, size, kind in entries:
            item = tarfile.TarInfo(name)
            item.size, item.type = size, kind
            item.mode = 0o777
            if item.islnk() or item.issym():
                item.linkname = "../outside"
            tar.addfile(item, io.BytesIO(b"x" * size))
    return data.getvalue()


def file(name, size=1):
    return f"{build.ROOT}/{name}", size, tarfile.REGTYPE


class BuildChecks(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.work / "source"

    def unpack(self, *entries):
        data = archive(*entries)
        with patch.object(build, "SHA256", hashlib.sha256(data).hexdigest()):
            build.unpack(self.source, data)

    def test_bad_digest_before_extraction(self):
        with self.assertRaisesRegex(ValueError, "Unexpected Airspy archive"):
            build.unpack(self.source, archive(file("common/test.c")))
        self.assertFalse(self.source.exists())

    def test_packing_guard_requires_stock_selector_in_its_handler(self):
        marker = "    if(endpoint->setup.index > 1)"
        source = f"""usb_request_status_t usb_vendor_request_set_packing_command(void)
{{
{marker}
      return USB_REQUEST_STATUS_STALL;
}}
usb_request_status_t usb_vendor_request_set_samplerate(void)
{{
    conf_no = endpoint->setup.index;
}}
"""
        guarded = overlay.guard_stream_changes(source)
        self.assertEqual(guarded.count("!r2_idle()"), 2)
        self.assertLess(guarded.index("!r2_idle()"), guarded.index(marker))
        for changed in (marker.replace("> 1", "> 2"), marker + "\n" + marker):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "set_packing"):
                # An identical selector elsewhere cannot stand in for the packing check.
                overlay.guard_stream_changes(source.replace(marker, changed) + marker)

    def test_sources_only(self):
        keep = {"common/test.c", "libopencm3/scripts/irq2nvic_h", "airspy_rom_to_ram/Makefile"}
        omit = {
            "common/.gitignore",
            "tools/flash",
            "airspy_rom_to_ram/bin/flash",
            "libopencm3/scripts/tool",
        }
        self.unpack(*(file(name) for name in keep | omit))
        files = [p for p in self.source.rglob("*") if p.is_file()]
        self.assertEqual({str(p.relative_to(self.source)) for p in files}, keep)
        for path in files:
            self.assertEqual(path.read_bytes(), b"x")
            self.assertFalse(path.stat().st_mode & 0o111)

    def test_reject_members(self):
        root = build.ROOT
        paths = ("different/file", "/absolute", f"{root}/common/../escape", rf"{root}/common\bad")
        entries = [(name, 1, tarfile.REGTYPE) for name in paths]
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE):
            entries.append((f"{root}/common/link", 0, kind))
        for i, entry in enumerate(entries):
            with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, "archive member"):
                self.source = self.work / str(i)
                self.unpack(entry)

    def test_limits_even_for_omitted_files(self):
        for count, size in ((321, 0), (1, (2 << 20) + 1), (4, 2 << 20)):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "extraction limits"):
                self.source = self.work / str(count)
                self.unpack(*(file(f"tools/{i}", size) for i in range(count)))

    def test_duplicate_path(self):
        with self.assertRaises(FileExistsError):
            self.unpack(file("common/test.c"), file("common/test.c", 2))
        self.assertEqual((self.source / "common/test.c").read_bytes(), b"x")

    @patch("urllib.request.urlopen", side_effect=AssertionError("unexpected download"))
    def test_scratch_rejected_before_download(self, _):
        empty = self.work / "empty"
        empty.mkdir()
        link = self.work / "link"
        link.symlink_to(empty, target_is_directory=True)
        for target in (Path("relative"), self.work, link, self.work / "a b", self.work / "a$b"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                build.build(target)
        self.assertEqual(list(empty.iterdir()), [])

    def test_clean_builds_share_one_download(self):
        images = {core: [] for core in build.CORES}
        for repeat in (False, True):
            with (
                self.subTest(repeat=repeat),
                patch("urllib.request.urlopen", return_value=io.BytesIO(b"snapshot")) as fetch,
                patch.object(build, "cross_link", return_value=images) as link,
                patch("builtins.print"),  # Mock links must not report an ARM build in CI.
            ):
                build.build(self.work, repeat=repeat)
                fetch.assert_called_once()
                paths = [self.source, self.work / "repeat"] if repeat else [self.source]
                self.assertEqual(
                    [c.args[:2] for c in link.call_args_list], [(p, b"snapshot") for p in paths]
                )

    def test_detects_load_drift_on_each_core(self):
        first = build.Segment(0, 0, 5, 4, b"code")
        images = {core: [first] for core in build.CORES}
        for core in build.CORES:
            for change in (first._replace(data=b"diff"), first._replace(memory=8)):
                with (
                    self.subTest(core=core, change=change),
                    patch("urllib.request.urlopen", return_value=io.BytesIO()),
                    patch.object(
                        build, "cross_link", side_effect=[images, {**images, core: [change]}]
                    ),
                    self.assertRaisesRegex(ValueError, core + " loadable segments differ"),
                ):
                    build.build(self.work, repeat=True)


def fixture(core):
    base, _ = build.CORES[core]
    stack = build.STACKS[core]
    m4 = core == "airspy_rom_to_ram"
    irq, handler = (2, "dma_isr") if m4 else (8, "usb0_isr")
    symbols = {
        **build.SHARED,
        "vector_table": base,
        "_stack": stack,
        "__StackTop": stack,
        "reset_handler": base + 320,
        handler: base + 324,
        "_etext": 384,
        "_text_ram": 0x10000000,
        "_etext_ram": 0x10000000 + 384,
        "_etext_rom": 0x80000000 + 384,
        "_enocopy_data_rom": 0x80000000 + 512,
    }
    data = bytearray(512)
    struct.pack_into("<II", data, 0, stack, base + 321)
    struct.pack_into("<I", data, 4 * (16 + irq), base + 325)
    return symbols, base + 321, build.Segment(base, base, 5, len(data), bytes(data))


class LinkChecks(unittest.TestCase):
    def test_extract_only_loadable_bytes(self):
        _, entry, segment = fixture("airspy_m0")
        header = struct.pack(
            "<16sHHIIIIIHHHHHH",
            b"\x7fELF\x01\x01\x01",
            2,
            40,
            1,
            entry,
            52,
            0,
            0,
            52,
            32,
            1,
            0,
            0,
            0,
        )
        record = struct.pack("<8I", 1, 84, segment.vma, segment.lma, 512, 512, 5, 4)
        elf = header + record + segment.data
        for suffix in (b"", b"non-loadable debug records"):
            self.assertEqual(build.load_segments(elf + suffix), (entry, [segment]))
        for bad in (elf[:51], elf[:83], elf[:-1], b"X" + elf[1:], elf[:52] + bytes(32)):
            with self.assertRaises(ValueError):
                build.load_segments(bad)

    def test_vectors_and_stack_reservations(self):
        for core in build.CORES:
            symbols, entry, code = fixture(core)
            self.assertEqual(build.check_layout(core, symbols, entry, [code]), code.data)
            for pos, value in ((0, entry), (4, entry - 1), (8, entry + 512), (8, code.vma + 1)):
                data = bytearray(code.data)
                struct.pack_into("<I", data, pos, value)
                with self.subTest(core=core, pos=pos), self.assertRaisesRegex(ValueError, "vector"):
                    build.check_layout(core, symbols, entry, [code._replace(data=bytes(data))])
            oversized = code._replace(memory=build.CORES[core][1] + 1)
            with self.assertRaisesRegex(ValueError, "overlap"):
                build.check_layout(core, symbols, entry, [oversized])

    def test_mailbox_buffers_and_active_interrupts(self):
        for core, handler in (("airspy_m0", "usb0_isr"), ("airspy_rom_to_ram", "dma_isr")):
            symbols, entry, code = fixture(core)
            for key in ("cm4_data_share", "r2_adc_base", "r2_usb_base", handler):
                with self.subTest(core=core, key=key), self.assertRaises(ValueError):
                    build.check_layout(core, {**symbols, key: symbols[key] + 4}, entry, [code])
            with self.assertRaisesRegex(ValueError, "active"):
                build.check_layout(
                    core, {**symbols, "blocking_handler": symbols[handler]}, entry, [code]
                )

    def test_reject_header_padding_and_stack_collision(self):
        # ld can extend a 64 KiB-aligned M0 PT_LOAD over the whole shared bank.
        symbols, entry, code = fixture("airspy_m0")
        padded = code._replace(vma=0x20000000, lma=0x20000000, memory=0xF300)
        with self.assertRaisesRegex(ValueError, "overlap"):
            build.check_layout("airspy_m0", symbols, entry, [padded])
        # Still inside the M0s 18 KiB bank, but one byte into reserved stack space.
        symbols, entry, code = fixture("airspy_m0s")
        with self.assertRaisesRegex(ValueError, "overlap"):
            build.check_layout("airspy_m0s", symbols, entry, [code._replace(memory=0x3801)])

    def test_m4_runtime_and_flash_overlap(self):
        core = "airspy_rom_to_ram"
        symbols, entry, code = fixture(core)
        # Zero-fill has no physical payload and can share an LMA with mapped data.
        bss = build.Segment(0x10080000, 384, 6, 128, b"")
        self.assertEqual(build.check_layout(core, symbols, entry, [code, bss]), code.data)
        for bad in (
            bss._replace(data=b"data"),
            bss._replace(memory=0x11001),
            bss._replace(vma=0x20004000),
        ):
            with self.assertRaisesRegex(ValueError, "overlap"):
                build.check_layout(core, symbols, entry, [code, bad])
        with self.assertRaisesRegex(ValueError, "ROM-to-RAM"):
            build.check_layout(core, {**symbols, "_enocopy_data_rom": 0x80020000}, entry, [code])

    def test_embedded_m0_exact_offset_and_copy_length(self):
        m0 = b"lab image"
        m4 = bytes(16) + m0.ljust(16, b"\0") + struct.pack("<I", 16)
        symbols = {"m0_bin": 16, "m0_bin_size": 32, "_etext": len(m4)}
        build.check_embedded_m0(symbols, m0, m4, "lab")
        for bad in (m4[16:] + m4, m4[:-4] + bytes(4), bytes(16) + b"bad" + m4[19:]):
            with self.assertRaisesRegex(ValueError, "labelled M0"):
                build.check_embedded_m0(symbols, m0, bad, "lab")


if __name__ == "__main__":
    unittest.main()
