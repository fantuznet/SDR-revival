"""Exercise the same logging pipeline as Actions with no live dashboard."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ci/nightly-trial.sh"


class NightlyTrialTest(unittest.TestCase):
    def trial(self, name, status=0):
        with tempfile.TemporaryDirectory() as root:
            tmp = Path(root)
            fake = tmp / "python"
            fake.write_text('#!/bin/sh\necho "$@"\necho diagnostic >&2\nexit "$TEST_EXIT"\n')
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
        self.assertIn("-p no:randomly tests_ui", self.trial("browser-10", 1))

    def test_seed_survives_timeout_status(self):
        self.assertIn("--randomly-seed=6849", self.trial("order-1", 124))

    def test_distinct_run_seeds(self):
        trials = [self.trial(f"order-{i}") for i in range(2, 6)]
        self.assertEqual(len(set(trials)), 4)
