# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline checks for the R2 source pin, extraction limits and scratch directory."""

import hashlib
import io
import sys
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build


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


if __name__ == "__main__":
    unittest.main()
