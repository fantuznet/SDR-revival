"""Regression coverage for the artifact layout in the Benchmarks workflow."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LABELS = (
    "debian:trixie x86-64",
    "ubuntu:26.04 x86-64",
    "debian:trixie arm64",
    "ubuntu:26.04 arm64",
)


class PerfComparison(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths = []
        for label in LABELS:
            image, arch = label.split()
            folder = self.root / f"perf-{arch}-{image.split(':')[0]}" / "perf-out"
            folder.mkdir(parents=True)
            path = folder / "perf-test.json"
            path.write_text(
                json.dumps(
                    {
                        "tool": "sdrbox perf",
                        "label": label,
                        "quick": True,
                        "results": [{"area": "api", "name": "request", "unit": "ms", "value": 5}],
                    }
                )
            )
            self.paths.append(path)

    def compare(self, *args):
        return subprocess.run(
            [sys.executable, ROOT / "scripts/ci/compare_perf.py", self.root, *args],
            env=dict(os.environ, PYTHONPATH=str(ROOT / "sdrbox/src")),
            text=True,
            capture_output=True,
            timeout=15,
        )

    def test_only_primary_reports_in_baseline_order(self):
        rerun = self.paths[0].parent.parent / "perf-rerun"
        rerun.mkdir()
        (rerun / "perf-retry.json").write_text(
            self.paths[0].read_text().replace("request", "retry")
        )
        ok = self.compare("--quick")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("| " + " | ".join(LABELS) + " |", ok.stdout)
        self.assertIn("| api | request |", ok.stdout)
        self.assertNotIn("retry", ok.stdout)
        self.assertIn("wrong host or benchmark mode", self.compare().stderr)

    def test_reject_incomplete_or_ambiguous_comparisons(self):
        path = self.paths[-1]
        other = path.with_name("perf-extra.json")
        other.write_text(path.read_text())
        for reason, content in [
            ("exactly one", path.read_text()),
            ("wrong host", self.paths[0].read_text()),
            ("no measurements", json.dumps(dict(json.loads(path.read_text()), results=[]))),
            ("exactly one", None),
        ]:
            with self.subTest(reason=reason):
                if content is None:
                    path.unlink()
                else:
                    path.write_text(content)
                bad = self.compare("--quick")
                self.assertNotEqual(bad.returncode, 0)
                self.assertIn(reason, bad.stderr)
                self.assertFalse(bad.stdout)
                other.unlink(missing_ok=True)
