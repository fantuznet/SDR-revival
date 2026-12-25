"""Finding newer base images: the vendors' lists are quoted, nothing is downloaded."""

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("base_images", ROOT / "scripts/ci/base_images.py")
base_images = importlib.util.module_from_spec(spec)
sys.modules["base_images"] = base_images
spec.loader.exec_module(base_images)

PI = "https://downloads.raspberrypi.com/raspios_lite_arm64/images/"
PI_LIST = """<a href="/raspios_lite_arm64/">Parent Directory</a>
<a href="raspios_lite_arm64-2026-06-18/">raspios_lite_arm64-2026-06-18/</a>
<a href="raspios_lite_arm64-2026-12-24/">raspios_lite_arm64-2026-12-24/</a>
<a href="raspios_lite_arm64-2026-12-11/">raspios_lite_arm64-2026-12-11/</a>"""
PI_DIR = """<a href="2026-12-24-raspios-trixie-arm64-lite.img.xz">x</a>
<a href="2026-12-24-raspios-trixie-arm64-lite.img.xz.sha256">x</a>"""
SHA = "a" * 64
WEB = {
    PI: PI_LIST,
    PI + "raspios_lite_arm64-2026-12-24/": PI_DIR,
    PI + "raspios_lite_arm64-2026-12-24/2026-12-24-raspios-trixie-arm64-lite.img.xz.sha256": SHA
    + "  2026-12-24-raspios-trixie-arm64-lite.img.xz\n",
    "https://cdimage.ubuntu.com/releases/": """<a href="24.04.5/">24.04.5/</a>
<a href="26.04.1/">26.04.1/</a> <a href="26.04.10/">26.04.10/</a> <a href="26.04.9/">26.04.9/</a>
<a href="26.04/">26.04/</a> <a href="27.04/">27.04/</a>""",
    "https://cdimage.ubuntu.com/releases/26.04.10/release/SHA256SUMS": f"""{"b" * 64} *ubuntu-26.04.10-live-server-arm64.iso
{SHA} *ubuntu-26.04.10-preinstalled-server-arm64+raspi.img.xz
""",
    "https://releases.ubuntu.com/26.04/SHA256SUMS": f"""{"c" * 64} *ubuntu-26.04-live-server-amd64.iso
{SHA} *ubuntu-26.04.1-live-server-amd64.iso
""",
    "https://cdimage.debian.org/debian-cd/current/amd64/iso-cd/SHA256SUMS": f"""{"d" * 64}  debian-13.9.0-amd64-netinst.iso
{"e" * 64}  debian-edu-13.9.0-amd64-netinst.iso
{"f" * 64}  debian-mac-13.9.0-amd64-netinst.iso
""",
}


class BaseImages(unittest.TestCase):
    def newest(self, name, web=WEB):
        return base_images.SYSTEMS[name].newest(web.__getitem__)

    def test_pins_are_read_from_the_build_scripts(self):
        pins = base_images.pins()
        self.assertEqual(set(pins), set(base_images.SYSTEMS))
        text = (ROOT / "image/build-pi.sh").read_text(encoding="utf-8")
        self.assertIn(f'RASPIOS_DATE="{pins["raspios"]}"', text)

    def test_newest_raspberry_pi_os(self):
        got = self.newest("raspios")
        self.assertEqual(got.version, "2026-12-24")
        self.assertEqual(got.file, "2026-12-24-raspios-trixie-arm64-lite.img.xz")
        self.assertEqual(got.sha256, SHA)

    def test_newest_ubuntu_point_release_of_the_same_series(self):
        got = self.newest("ubuntu-pi")
        self.assertEqual(got.version, "26.04.10")  # not 26.04.9, and not 27.04
        self.assertEqual(got.file, "ubuntu-26.04.10-preinstalled-server-arm64+raspi.img.xz")
        self.assertEqual(self.newest("ubuntu-iso").version, "26.04.1")

    def test_newest_debian(self):
        got = self.newest("debian-iso")
        self.assertEqual((got.version, got.sha256), ("13.9.0", "d" * 64))

    def test_a_list_that_changed_its_form_is_an_error_not_up_to_date(self):
        for name in base_images.SYSTEMS:
            with self.assertRaises(base_images.Unreadable, msg=name):
                base_images.SYSTEMS[name].newest(lambda url: "<html>We moved</html>")

    def test_report_names_only_what_is_newer(self):
        pins = {
            "raspios": "2026-12-11",
            "ubuntu-pi": "26.04.10",
            "ubuntu-iso": "26.04.1",
            "debian-iso": "13.8.0",
        }
        rows, report, errors = base_images.compare(pins, WEB.__getitem__)
        self.assertEqual(errors, [])
        self.assertEqual([r.newer for r in rows], [True, False, False, True])
        self.assertIn("2026-12-24-raspios-trixie-arm64-lite.img.xz", report)
        self.assertIn(SHA, report)
        self.assertIn("13.9.0", report)
        self.assertNotIn("26.04", report)
        self.assertIn("image/build-pi.sh", report)

    def test_no_report_when_all_is_current(self):
        pins = {
            "raspios": "2026-12-24",
            "ubuntu-pi": "26.04.10",
            "ubuntu-iso": "26.04.1",
            "debian-iso": "13.9.0",
        }
        self.assertEqual(base_images.compare(pins, WEB.__getitem__)[1], "")

    def test_one_vendor_out_of_reach_does_not_hide_the_others(self):
        def read(url):
            if "raspberrypi" in url:
                raise OSError("timed out")
            return WEB[url]

        pins = {
            "raspios": "2026-12-11",
            "ubuntu-pi": "26.04.1",
            "ubuntu-iso": "26.04.1",
            "debian-iso": "13.9.0",
        }
        _, report, errors = base_images.compare(pins, read)
        self.assertIn("26.04.10", report)
        self.assertEqual(len(errors), 1)
        self.assertIn("timed out", errors[0])


if __name__ == "__main__":
    unittest.main()
