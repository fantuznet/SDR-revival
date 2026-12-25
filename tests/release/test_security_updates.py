"""Automatic security updates of the images: what apt makes of our settings."""

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "image/common/security-updates.sh"

# The distributions' own /etc/apt/apt.conf.d/50unattended-upgrades.
DEBIAN = """Unattended-Upgrade::Origins-Pattern {
  "origin=Debian,codename=${distro_codename},label=Debian";
  "origin=Debian,codename=${distro_codename},label=Debian-Security";
  "origin=Debian,codename=${distro_codename}-security,label=Debian-Security";
};
"""
UBUNTU = """Unattended-Upgrade::Allowed-Origins {
  "${distro_id}:${distro_codename}";
  "${distro_id}:${distro_codename}-security";
};
"""


@unittest.skipUnless(shutil.which("apt-config") and shutil.which("bash"), "apt required")
class SecurityUpdates(unittest.TestCase):
    def settings(self, distro, own):
        """apt's view of the unattended-upgrades settings after our script."""
        with tempfile.TemporaryDirectory() as work:
            parts = Path(work) / "apt.conf.d"
            parts.mkdir()
            (parts / "50unattended-upgrades").write_text(own)
            (Path(work) / "apt.conf").write_text(f'Dir::Etc::parts "{parts}";\n')
            (Path(work) / "os-release").write_text(f"NAME=x\nID={distro}\n")
            tool = Path(work) / "bin/unattended-upgrade"  # installed already
            tool.parent.mkdir()
            tool.write_text("#!/bin/sh\n")
            tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
            env = {
                **os.environ,
                "PATH": f"{tool.parent}:{os.environ['PATH']}",
                "APT_CONFIG": f"{work}/apt.conf",
                "SDRBOX_OS_RELEASE": f"{work}/os-release",
                "SDRBOX_APT_CONF": f"{parts}/52sdr-box-security-updates",
            }
            for _ in range(2):  # safe to run again
                subprocess.run(["bash", str(SCRIPT)], env=env, check=True, capture_output=True)
            dump = subprocess.run(
                ["apt-config", "dump"], env=env, check=True, capture_output=True, text=True
            )
        return dump.stdout.splitlines()

    def test_debian_takes_only_the_security_archive(self):
        lines = self.settings("debian", DEBIAN)
        self.assertEqual(
            [x for x in lines if x.startswith("Unattended-Upgrade::Origins-Pattern::")],
            [
                "Unattended-Upgrade::Origins-Pattern:: "
                '"origin=Debian,codename=${distro_codename}-security,label=Debian-Security";'
            ],
        )

    def test_ubuntu_keeps_its_own_list(self):
        lines = self.settings("ubuntu", UBUNTU)
        self.assertEqual(sum("Allowed-Origins:: " in x for x in lines), 2)
        self.assertFalse([x for x in lines if "Origins-Pattern" in x])

    def test_every_day_and_never_a_restart(self):
        for distro, own in (("debian", DEBIAN), ("ubuntu", UBUNTU)):
            lines = self.settings(distro, own)
            self.assertIn('APT::Periodic::Update-Package-Lists "1";', lines)
            self.assertIn('APT::Periodic::Unattended-Upgrade "1";', lines)
            self.assertIn('Unattended-Upgrade::Automatic-Reboot "false";', lines)


class Images(unittest.TestCase):
    def test_pi_and_live_images_use_it(self):
        for build in ("image/pi/chroot-setup.sh", "image/live/chroot-setup.sh"):
            self.assertIn("image/common/security-updates.sh", (ROOT / build).read_text())

    def test_the_live_session_never_updates_itself(self):
        generator = (ROOT / "image/live/files/sdr-box-live-generator").read_text()
        for unit in ("apt-daily.timer", "apt-daily-upgrade.timer", "unattended-upgrades.service"):
            self.assertIn(unit, generator)


if __name__ == "__main__":
    unittest.main()
