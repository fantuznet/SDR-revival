"""An update applies a changed adsb/docker-compose.yml to the map it made.

adsb_map_apply (scripts/lib.sh) runs against a fake `docker`. Without it a new
pinned map image reached a box only when 06-adsb.sh was run again by hand.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "scripts" / "lib.sh"
BASH = shutil.which("bash")

FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "$PWD: $*" >> "$DOCKER_LOG"
case "$*" in
  "compose config --hash tar1090") echo "tar1090 $WANT_HASH" ;;
  *"config-hash"*) echo "$HAVE_HASH" ;;
  *"working_dir"*) echo "$MADE_IN" ;;
  *"{{.State.Running}}"*) echo "$RUNNING" ;;
  "compose up -d") exit "${UP_EXIT:-0}" ;;
  *) echo "unexpected: $*" >&2; exit 99 ;;
esac
"""


@unittest.skipIf(BASH is None or sys.platform == "win32", "Linux installer script; needs bash")
class AdsbMapApply(unittest.TestCase):
    def run_apply(self, **env):
        with tempfile.TemporaryDirectory() as tmp:
            here = Path(tmp).resolve()
            (here / "adsb").mkdir()
            (here / "adsb" / ".env").write_text("BEASTPORT=30005\n")
            docker = here / "docker"
            docker.write_text(FAKE_DOCKER)
            docker.chmod(0o755)
            log = here / "docker.log"
            full = {
                **os.environ,
                "PATH": f"{here}:{os.environ['PATH']}",
                "DOCKER_LOG": str(log),
                "WANT_HASH": "h2",
                "HAVE_HASH": "h1",
                "MADE_IN": str(here / "adsb"),
                "RUNNING": "true",
                **env,
            }
            r = subprocess.run(
                [BASH, "-c", f'source "{LIB}" && adsb_map_apply "{here}/adsb"'],
                capture_output=True,
                text=True,
                env=full,
                timeout=30,
            )
            calls = log.read_text().splitlines() if log.exists() else []
            return r, [c for c in calls if c.endswith("compose up -d")]

    def test_a_changed_map_is_recreated(self):
        r, ups = self.run_apply()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(ups), 1)
        self.assertIn("updated", r.stdout)

    def test_what_did_not_change_or_is_not_ours_is_left_alone(self):
        for env, said in (
            ({"HAVE_HASH": "h2"}, "unchanged"),
            ({"RUNNING": "false"}, "stopped"),
            ({"MADE_IN": "/srv/my-own-map"}, "/srv/my-own-map"),
        ):
            with self.subTest(env=env):
                r, ups = self.run_apply(**env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(ups, [])
                self.assertIn(said, r.stdout)

    def test_a_compose_failure_is_returned(self):
        r, _ = self.run_apply(UP_EXIT="1")
        self.assertEqual(r.returncode, 1)


if __name__ == "__main__":
    unittest.main()
