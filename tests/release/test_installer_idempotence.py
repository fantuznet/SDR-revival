"""Installer invariants that keep repeat and minimal-container runs safe."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INSTALLER = (ROOT / "scripts/01-install.sh").read_text(encoding="utf-8")
LIB = (ROOT / "scripts/lib.sh").read_text(encoding="utf-8")


class InstallerIdempotence(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "Linux installer function; needs POSIX file modes")
    def test_openwebrx_login_preserves_existing_accounts_and_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "openwebrx-login"
            script = LIB.replace("/etc/sdrbox/openwebrx-login", '"$PWD/openwebrx-login"')
            script += r"""
set -euo pipefail
id() { return 0; }
chown() { return 0; }
docker() {
  case "$*" in
    inspect*) echo true ;;
    *hasuser*) [[ -e user ]] ;;
    *adduser*) [[ ! -e user && -n $OWRX_PASSWORD ]] && touch user ;;
    *) touch unexpected; return 1 ;;
  esac
}
openwebrx_bridge_login
"""

            def run():
                # On stdin: lib.sh is longer than some command-line limits.
                return subprocess.run(
                    ["bash", "-s"],
                    input=script.encode(),
                    cwd=directory,
                    check=True,
                    capture_output=True,
                ).stdout

            user = path.with_name("user")
            user.touch()
            self.assertIn(b"left unchanged", run())
            self.assertFalse(path.exists())
            self.assertFalse(path.with_name("unexpected").exists())
            user.unlink()
            path.write_text("existing")
            self.assertIn(b"already exists", run())
            self.assertFalse(user.exists())
            self.assertEqual(path.read_text(), "existing")
            path.unlink()
            output = run()
            self.assertTrue(user.exists())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            password = path.read_bytes().strip()
            self.assertEqual(len(password), 32)
            self.assertNotIn(password, output)
            self.assertIn(b"already set up", run())
            self.assertEqual(path.read_bytes().strip(), password)
            self.assertEqual(set(path.parent.iterdir()), {user, path})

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
