"""The Windows bundle brings the licence of every program in it (#561), and of what the
decoders bring along (#581)."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[2] / "packaging" / "windows"
PINS = json.loads((HERE / "decoders.json").read_text(encoding="utf-8"))["decoders"]


class Licences(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.stage, self.env = Path(temp.name, "stage"), Path(temp.name, "env")
        for d in PINS:
            self.put(self.stage / "bin/decoders" / d["name"] / "LICENSE.txt", "text " * 200)
            for part in d.get("parts", ()):
                for name in part["files"]:
                    self.put(self.stage / "bin/decoders" / d["name"] / name.replace("*", "1"), "MZ")
                for text in part["text"]:
                    kind, _, name = text.partition("/")
                    if kind == "own":
                        self.put(self.stage / "bin/decoders" / d["name"] / name, "text")
                    elif kind == "licences":
                        self.put(self.stage / text / "COPYING", "text")
        self.package("numpy", "BSD-3-Clause", "LICENSE.txt")
        self.package("m2-bash", "GPL-3.0-or-later", "bash/COPYING")
        self.package("nothing", "GPL-2.0-only", None, files=[])

    def put(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def package(self, name, licence, text, files=("a.dll",)):
        folder = self.env / "pkgs" / name
        if text:
            self.put(folder / "info/licenses" / text, licence)
        meta = {"name": name, "version": "1.2", "license": licence, "files": list(files),
                "extracted_package_dir": str(folder)}  # fmt: skip
        self.put(self.env / "conda-meta" / f"{name}-1.2-0.json", json.dumps(meta))

    def run_it(self):
        r = subprocess.run(
            [sys.executable, "-I", HERE / "licences.py", self.stage, self.env, HERE / "decoders.json"],
            capture_output=True, text=True,
        )  # fmt: skip
        return r.returncode, r.stdout + r.stderr

    def test_every_part_is_listed_and_every_text_is_there(self):
        self.assertEqual(self.run_it(), (0, "    3 packages, 2 with a text of their licence\n"))
        listed = (self.stage / "THIRD-PARTY.txt").read_text(encoding="utf-8")
        for d in PINS:
            self.assertIn(f"{d['name']} {d['version']}  ({d['licence']})", listed)
            self.assertIn(d["source"], listed)
        self.assertIn("m2-bash 1.2  (GPL-3.0-or-later)  licences\\m2-bash\\", listed)
        self.assertTrue((self.stage / "licences/m2-bash/bash/COPYING").is_file())

    def test_a_missing_text_stops_the_build(self):
        self.package("sox", "LGPL-2.1-or-later", None)
        code, said = self.run_it()
        self.assertEqual(code, 1)
        self.assertIn("sox (LGPL-2.1-or-later)", said)
        self.package("sox", "LGPL-2.1-or-later", "COPYING")
        (self.stage / "bin/decoders/rtl_433/LICENSE.txt").unlink()
        self.assertIn("rtl_433: no licence text", self.run_it()[1])

    def test_what_a_decoder_brings_along_is_listed_with_its_text(self):
        dll = self.stage / "bin/decoders/ais-catcher/soxr.dll"
        dll.write_bytes(
            b"MZ" + "VS_VERSION_INFO\0ProductVersion\0\x000, 1, 3, 0\0".encode("utf-16-le")
        )
        self.assertEqual(self.run_it()[0], 0)
        listed = (self.stage / "THIRD-PARTY.txt").read_text(encoding="utf-8")
        self.assertIn("  with soxr 0.1.3.0  (LGPL-2.1-or-later)\n"
                      "    text:   bin\\decoders\\ais-catcher\\licences\\soxr.txt\n"
                      "    text:   bin\\decoders\\ais-catcher\\licences\\LGPL-2.1.txt\n"
                      "    source: https://github.com/chirlu/soxr\n", listed)  # fmt: skip
        self.assertIn("  with OpenSSL  (Apache-2.0)\n    text:   licences\\openssl\n", listed)
        for address in re.findall(r"text: +(\S+)", listed):
            self.assertTrue((self.stage / address.replace("\\", "/")).exists(), address)

    def test_a_part_without_a_text_or_a_name_stops_the_build(self):
        self.put(self.stage / "bin/decoders/rtl_433/new.dll", "MZ")
        code, said = self.run_it()
        self.assertEqual(code, 1)
        self.assertIn("rtl_433: name the project and licence of new.dll", said)
        (self.stage / "bin/decoders/rtl_433/new.dll").unlink()
        (self.stage / "licences/openssl/COPYING").unlink()
        self.assertIn("ais-catcher: no licence text licences/openssl", self.run_it()[1])
        (self.stage / "bin/decoders/ais-catcher/z.dll").unlink()
        self.put(self.stage / "licences/openssl/COPYING", "text")
        self.assertIn("zlib is not in the download any more", self.run_it()[1])

    def test_a_gnu_package_without_its_text_gets_it_from_here(self):
        """conda-forge's libgcc and mpir bring none."""
        self.package("libgcc", "GPL-3.0-only WITH GCC-exception-3.1", None)
        self.package("mpir", "LGPL 3", None)
        self.assertEqual(self.run_it(), (0, "    5 packages, 4 with a text of their licence\n"))
        for name, first in (("libgcc/GPL-3.0.txt", "GENERAL PUBLIC"), ("libgcc/GCC-exception-3.1.txt", "GCC RUNTIME"),
                            ("mpir/LGPL-3.0.txt", "LESSER GENERAL"), ("mpir/GPL-3.0.txt", "GENERAL PUBLIC")):  # fmt: skip
            text = (self.stage / "licences" / name).read_text(encoding="utf-8")
            self.assertIn(first, "\n".join(text.splitlines()[:3]))

    def test_the_text_is_the_one_of_the_pinned_version(self):
        for d in PINS:
            self.assertRegex(d["licence_sha256"], r"^[0-9a-f]{64}$")
            for address in (d["licence_url"], d["source"]):
                self.assertTrue(re.search(rf"/v?{re.escape(d['version'])}(/|$)", address), address)


if __name__ == "__main__":
    unittest.main()
