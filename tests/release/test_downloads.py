"""A short outage of a download server must not end an installation (#290)."""

import hashlib
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ADSB = (ROOT / "scripts/06-adsb.sh").read_text(encoding="utf-8")
# From the choice of the Airspy decoder to the bladeRF part.
AIRSPY = ADSB[ADSB.index("if [[ $airspy == 1 ]]; then") : ADSB.index("if [[ $blade == auto ]]")]


class Downloads(unittest.TestCase):
    def test_every_download_to_a_file_is_tried_again(self):
        scripts = [*ROOT.glob("scripts/**/*.sh"), *ROOT.glob("image/**/*.sh")]
        found = 0
        for path in scripts:
            text = path.read_text(encoding="utf-8").replace("\\\n", " ")
            for command in re.findall(r"\bcurl\b[^\n;|&]*", text):
                if re.search(r'-o "', command):
                    found += 1
                    self.assertIn("--retry", command, path.relative_to(ROOT))
        self.assertGreaterEqual(found, 7)

    def airspy_step(self, sha: str, more: str) -> str:
        """The Airspy part of 06-adsb.sh while GitHub's file server is down."""
        stubs = f"""
            set -euo pipefail
            source scripts/lib.sh
            airspy=1 AIRSPY_URL=https://example.invalid STAMP=/nonexistent
            AIRSPY_REPO=https://example.invalid AIRSPY_COMMIT=HEAD
            declare -A AIRSPY_SHA=([x86_64]={sha})
            airspy_arch() {{ echo x86_64; }}
            have() {{ [[ $1 == curl ]]; }}
            curl() {{ echo "curl: (22) error: 503" >&2; return 22; }}
            install() {{ echo "INSTALLED $*"; }}
            {more}
        """
        with tempfile.TemporaryDirectory() as tmp:
            run = subprocess.run(
                ["bash", "-s"],
                input=f"{stubs}\n{AIRSPY}\necho NEXT PART",
                cwd=ROOT,
                env={**os.environ, "TMPDIR": tmp},
                capture_output=True,
                text=True,
            )
            self.assertEqual(os.listdir(tmp), [])
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("NEXT PART", run.stdout)
        return run.stdout

    @unittest.skipIf(os.name == "nt", "Linux installer step")
    def test_the_rest_is_installed_without_the_airspy_decoder(self):
        for more in ("", "have() { true; }; git() { return 128; }"):
            out = self.airspy_step("00", more)
            self.assertRegex(out, r"WARN.*airspy_adsb.*06-adsb\.sh --airspy")
            self.assertNotIn("INSTALLED", out)

    @unittest.skipIf(os.name == "nt", "Linux installer step")
    def test_the_repository_steps_in_for_the_file_server(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            (repo / "bookworm").mkdir()
            (repo / "airspy_adsb").write_text("a decoder")
            packed = repo / "bookworm/airspy_adsb-linux-x86_64.tgz"
            who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
            for command in (
                ["tar", "czf", packed, "airspy_adsb"],
                ["git", "init", "-q"],
                ["git", "add", "bookworm"],
                ["git", *who, "commit", "-qm", "files"],
            ):
                subprocess.run(command, cwd=repo, check=True)
            sha = hashlib.sha256(packed.read_bytes()).hexdigest()
            out = self.airspy_step(
                sha, f"have() {{ [[ $1 != airspy_adsb ]]; }}; AIRSPY_REPO='{repo}'"
            )
        self.assertIn("INSTALLED -m 0755", out)
        self.assertNotIn("WARN", out)


if __name__ == "__main__":
    unittest.main()
