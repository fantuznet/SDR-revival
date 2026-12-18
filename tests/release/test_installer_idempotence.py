"""Installer invariants that keep repeat and minimal-container runs safe."""

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
INSTALLER = (ROOT / "scripts/01-install.sh").read_text(encoding="utf-8")


class InstallerIdempotence(unittest.TestCase):
    def test_source_install_creates_the_udev_rules_directory(self):
        """Minimal images may not retain /etc/udev/rules.d between passes."""
        self.assertRegex(
            INSTALLER,
            re.compile(
                r"install -D -m 0644 ../system/udev-60-sdr-box\.rules "
                r"/etc/udev/rules\.d/60-sdr-box\.rules"
            ),
        )


if __name__ == "__main__":
    unittest.main()
