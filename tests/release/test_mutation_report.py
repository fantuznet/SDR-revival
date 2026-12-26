"""scripts/ci/mutation.py: a night that tested nothing must not look like 100 % (#402)."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ci/mutation.py"

FAKE = """
import os, sys, time
if sys.argv[1] == "results":
    print(os.environ["TEST_RESULTS"])
else:
    print("tested", open("pyproject.toml").read())
    try:
        time.sleep(float(os.environ.get("TEST_SLEEP", "0")))
    except KeyboardInterrupt:
        print("Stopping...")
    sys.exit(int(os.environ.get("TEST_EXIT", "0")))
"""
TOML = '[tool.mutmut]\nsource_paths = [\n    "src/a.py",\n]\nmutants_dir = "../copy"\n'


def lines(**counts):
    names = {"no_tests": "no tests", "not_checked": "not checked"}
    return "\n".join(
        f"    box.{status}.x_f__mutmut_{n}: {names.get(status, status)}"
        for status, many in counts.items()
        for n in range(many)
    )


@unittest.skipUnless(sys.platform.startswith("linux"), "nightly job on Linux only")
class MutationReportTest(unittest.TestCase):
    def run_it(self, results, *args, code=0, sleep=0.0):
        with tempfile.TemporaryDirectory() as root:
            box = Path(root) / "box"
            (box / "mutmut").mkdir(parents=True)
            (box / "mutmut/__init__.py").touch()
            (box / "mutmut/__main__.py").write_text(FAKE)
            (box / "pyproject.toml").write_text(TOML)
            (Path(root) / "copy").mkdir()
            env = dict(
                os.environ,
                GITHUB_STEP_SUMMARY=str(Path(root) / "summary"),
                TEST_RESULTS=results,
                TEST_EXIT=str(code),
                TEST_SLEEP=str(sleep),
            )
            run = subprocess.run(
                [sys.executable, SCRIPT, "src/b.py", *args],
                cwd=box, env=env, capture_output=True, text=True, timeout=30,
            )  # fmt: skip
            self.assertEqual((box / "pyproject.toml").read_text(), TOML)
            self.assertFalse((Path(root) / "copy").exists(), "results of an earlier run")
            self.assertIn('source_paths = ["src/b.py"]', run.stdout)
            text = (Path(root) / "summary").read_text()
            self.assertIn(text.strip(), run.stdout)
            return run, text

    def test_a_score(self):
        run, text = self.run_it(lines(killed=6, timeout=1, suspicious=1, survived=2, no_tests=3))
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("**80%** of 10 tested mutants caught (8 killed, 2 survived).", text)
        self.assertIn("Of 13 mutants in all: 3 no test runs that code.", text)
        self.assertIn("- `box.survived.x_f__mutmut_1`", text)
        self.assertEqual(text.count("- `box.no_tests.x_f`"), 1)

    def test_one_survivor_is_not_all_of_them(self):
        _, text = self.run_it(lines(killed=999, survived=1))
        self.assertIn("**99%** of 1000", text)

    def test_nothing_tested_is_no_score(self):
        run, text = self.run_it(lines(not_checked=607))
        self.assertEqual(run.returncode, 1)
        self.assertIn("No score: none of the 607 mutants was tested", text)
        self.assertNotIn("%", text)
        self.assertEqual(self.run_it("")[0].returncode, 1)

    def test_mutmut_that_gave_up_fails_the_job(self):
        run, _ = self.run_it(lines(killed=3, not_checked=2), code=2)
        self.assertEqual(run.returncode, 2)
        self.assertIn("ended early", run.stderr)

    def test_the_time_is_up(self):
        some = lines(killed=3, survived=1, not_checked=2)
        run, text = self.run_it(some, "--max-minutes", "0.01", sleep=20, code=1)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("**75%** of 4", text)
        self.assertIn("2 not reached. The time was up after 0.01 minutes.", text)
        nothing = lines(not_checked=2)
        self.assertEqual(self.run_it(nothing, "--max-minutes", "0.01", sleep=20)[0].returncode, 1)

    def test_a_minimum(self):
        some = lines(killed=3, survived=1)
        self.assertEqual(self.run_it(some, "--min-score", "75")[0].returncode, 0)
        self.assertEqual(self.run_it(some, "--min-score", "76")[0].returncode, 1)


if __name__ == "__main__":
    unittest.main()
