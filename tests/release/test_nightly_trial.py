"""Exercise the same logging pipeline as Actions with no live dashboard."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ci/nightly-trial.sh"


# The Windows bundle collects this directory too. The workflow wrapper
# targets ubuntu-24.04 and depends on GNU timeout and POSIX process groups.
@unittest.skipUnless(sys.platform.startswith("linux"), "Linux nightly runner requires GNU timeout")
class NightlyTrialTest(unittest.TestCase):
    def trial(self, name, status=0, *, stall=False):
        with tempfile.TemporaryDirectory() as root:
            tmp = Path(root)
            fake = tmp / "python"
            fake.write_text('#!/bin/sh\necho "$@"\necho diagnostic >&2\nexit "$TEST_EXIT"\n')
            if stall:
                # The trial must return timeout's status even when pytest has
                # exited but a child is holding the write side of its pipe.
                fake.write_text("#!/bin/sh\necho diagnostic >&2\nsleep 4 &\nexit 0\n")
                timeout = tmp / "timeout"
                timeout.write_text(
                    '#!/bin/sh\nshift 2\nexec /usr/bin/timeout --kill-after=1 0.5 "$@"\n'
                )
                timeout.chmod(0o755)
            fake.chmod(0o755)
            env = dict(
                os.environ,
                PATH=root + os.pathsep + os.environ["PATH"],
                RUNNER_TEMP=root,
                GITHUB_STEP_SUMMARY=str(tmp / "summary"),
                GITHUB_RUN_ID="50465706848",
                TEST_EXIT=str(status),
            )
            run = subprocess.run([SCRIPT, name], env=env, capture_output=True, timeout=5)
            self.assertEqual(run.returncode, status, run.stderr)
            log = (tmp / f"{name}.log").read_text()
            self.assertIn("diagnostic", log)
            self.assertIn((tmp / "summary").read_text(), log)
            return log

    def test_browser_failure_survives_tee(self):
        log = self.trial("browser-10", 1)
        self.assertIn("-p no:randomly tests_ui -n auto --dist loadgroup --deselect", log)
        # The budget test runs first, on its own; its failure must not hide the others.
        self.assertEqual(log.count("diagnostic"), 2)

    def test_seed_survives_timeout_status(self):
        self.assertIn("--randomly-seed=6849", self.trial("order-1", 124, stall=True))

    def test_distinct_run_seeds(self):
        trials = [self.trial(f"order-{i}") for i in range(2, 6)]
        self.assertEqual(len(set(trials)), 4)
