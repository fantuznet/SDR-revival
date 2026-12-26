"""01-install.sh touches the OpenWebRX+ container only when it changed (#116).

openwebrx_apply (scripts/lib.sh) runs against a fake `docker` that answers
from environment variables and logs every call, so no Docker is needed.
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
echo "$*" >> "$DOCKER_LOG"
case "$*" in
  *"config --hash openwebrx"*) [[ -n $WANT_HASH ]] && echo "openwebrx $WANT_HASH" ;;
  *"config --images"*) echo "slechev/openwebrxplus:1.2.134@sha256:abc" ;;
  "image inspect"*) [[ -n $IMG_WANT ]] && echo "$IMG_WANT" || exit 1 ;;
  *"config-hash"*) echo "$HAVE_HASH" ;;
  *"{{.Image}}"*) echo "$IMG_HAVE" ;;
  *"{{.State.Running}}"*) echo "$RUNNING" ;;
  *"{{.Id}} {{.State.StartedAt}}"*)
    if [[ -f $DOCKER_LOG.up && $RECREATE == 1 ]]; then echo "new 2026-12-19T10:00:00Z"
    else echo "old 2026-12-18T10:00:00Z"; fi ;;
  *" up -d "*) touch "$DOCKER_LOG.up"; exit "${UP_EXIT:-0}" ;;
  *) echo "unexpected: $*" >&2; exit 99 ;;
esac
"""


def apply(tmp_path, **env):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    base = {
        "WANT_HASH": "h1",
        "HAVE_HASH": "h1",
        "IMG_WANT": "sha256:img1",
        "IMG_HAVE": "sha256:img1",
        "RUNNING": "true",
        "RECREATE": "1",
        # Not the owner's own file of the computer the tests run on.
        "SDRBOX_OWRX_COMPOSE": str(tmp_path / "none.yml"),
    }
    full = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", DOCKER_LOG=str(log))
    full.update(base)
    full.update(env)
    r = subprocess.run(
        [BASH, "-c", f'source "{LIB}" && openwebrx_apply compose.yml'],
        capture_output=True,
        text=True,
        env=full,
        timeout=30,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return r, calls


def ups(calls):
    return [c for c in calls if " up -d " in f"{c} "]


@unittest.skipIf(BASH is None or sys.platform == "win32", "Linux installer script; needs bash")
class OpenwebrxApply(unittest.TestCase):
    def run_apply(self, **env):
        with tempfile.TemporaryDirectory() as tmp:
            return apply(Path(tmp), **env)

    def test_unchanged_running_container_is_left_alone(self):
        r, calls = self.run_apply()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(ups(calls), [])
        self.assertFalse(any("restart" in c or "stop" in c for c in calls))
        self.assertIn("unchanged", r.stdout)
        self.assertIn("left running", r.stdout)

    def test_unchanged_stopped_container_stays_stopped(self):
        r, calls = self.run_apply(RUNNING="false")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(ups(calls), [])
        self.assertIn("stays stopped", r.stdout)

    def test_a_change_is_applied_and_named(self):
        cases = [
            ({"WANT_HASH": "h2"}, "service definition"),
            ({"IMG_WANT": "sha256:img2"}, "image"),
            ({"IMG_WANT": ""}, "not on this box yet"),
            ({"WANT_HASH": ""}, "service definition"),  # Compose cannot hash: let it decide
        ]
        for env, reason in cases:
            with self.subTest(env=env):
                r, calls = self.run_apply(**env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(len(ups(calls)), 1)
                self.assertIn(reason, r.stdout)
                self.assertIn("recreated", r.stdout)

    def test_compose_that_keeps_the_container_is_reported_truthfully(self):
        r, calls = self.run_apply(WANT_HASH="h2", RECREATE="0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(ups(calls)), 1)
        self.assertIn("already matched", r.stdout)
        self.assertNotIn("recreated", r.stdout)

    def test_compose_failure_is_returned(self):
        r, _ = self.run_apply(IMG_WANT="sha256:img2", UP_EXIT="1")
        self.assertEqual(r.returncode, 1)


if __name__ == "__main__":
    unittest.main()
