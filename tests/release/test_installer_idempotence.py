"""Installer invariants that keep repeat and minimal-container runs safe."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INSTALLER = (ROOT / "scripts/01-install.sh").read_text(encoding="utf-8")
LIB = (ROOT / "scripts/lib.sh").read_text(encoding="utf-8")


class InstallerIdempotence(unittest.TestCase):
    def test_source_install_creates_the_udev_rules_directory(self):
        """Minimal images may not retain /etc/udev/rules.d between passes."""
        self.assertRegex(
            INSTALLER,
            re.compile(
                r"install_unpackaged 0644 ../system/udev-60-sdr-box\.rules "
                r"/etc/udev/rules\.d/60-sdr-box\.rules"
            ),
        )
        # install_unpackaged (lib.sh) creates missing parent folders.
        body = LIB[LIB.index("install_unpackaged() {") :]
        body = body[: body.index("\n}\n")]
        self.assertIn('install -D -m "$mode" "$src" "$dest"', body)


if __name__ == "__main__":
    unittest.main()
