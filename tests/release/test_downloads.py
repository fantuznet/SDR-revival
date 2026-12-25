"""A short outage of a download server must not end an installation (#290)."""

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

    @unittest.skipIf(os.name == "nt", "Linux installer step")
    def test_the_rest_is_installed_without_the_airspy_decoder(self):
        stubs = """
            set -euo pipefail
            source scripts/lib.sh
            airspy=1 AIRSPY_URL=https://example.invalid
            declare -A AIRSPY_SHA=([x86_64]=00)
            airspy_arch() { echo x86_64; }
            have() { [[ $1 == curl ]]; }
            curl() { echo "curl: (22) error: 503" >&2; return 22; }
            install() { echo "INSTALLED $*"; }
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
        self.assertRegex(run.stdout, r"WARN.*airspy_adsb.*06-adsb\.sh --airspy")
        self.assertNotIn("INSTALLED", run.stdout)


if __name__ == "__main__":
    unittest.main()
