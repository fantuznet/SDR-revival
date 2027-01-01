"""Offline tests. Requires cc, libbladeRF headers and NumPy. No radio library linked."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import qualify_bladerf as q

SERIAL = "0123456789abcdef" * 2
CFG = dict(
    filter="144",
    hz=145000000,
    gain=30,
    limit=0.1,
    uncertainty=0.2,
    seconds=10,
    source="Test signal",
)


class Qualification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.exe = cls.root / "mock"
        src = cls.root / "worker.c"
        src.write_text(q.C)
        subprocess.run(
            [
                "cc",
                "-std=c11",
                "-O2",
                "-D_POSIX_C_SOURCE=200809L",
                "-Dclock_gettime=fake_time",
                str(src),
                str(Path(__file__).with_name("mock_radio.c")),
                "-lm",
                "-o",
                str(cls.exe),
            ],
            check=True,
        )
        cls.demo = q.simulate()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def capture(self, fault="", phase="before", cmd="xb 200 enable"):
        env = {"FAULT": fault}
        if phase == "after":
            env["AFTER"] = "1"
        r = {}
        with tempfile.TemporaryDirectory() as td:
            q.capture(self.exe, Path(td), CFG, phase, SERIAL, cmd, r, env)
        return r

    def test_helper_budgets_and_cleanup(self):
        with tempfile.TemporaryDirectory() as td:

            def execute(code, timeout=5):
                return q.helper(
                    [sys.executable, "-c", code], input_text="", cwd=td, env={}, timeout=timeout
                )

            with self.assertRaisesRegex(ValueError, "output exceeds"):
                execute("import os; os.write(1,b'a'*40000); os.write(2,b'b'*40000)")
            with self.assertRaises(subprocess.TimeoutExpired):
                execute("import time; time.sleep(20)", timeout=0.15)
            self.assertEqual(execute("print(42)").stdout.strip(), "42")
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_session_limits_and_atomic_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "session.json"
            path.write_bytes(b"x" * (q.SESSION_BYTES + 1))
            with self.assertRaisesRegex(ValueError, "exceeds"):
                q.read_session(path)
            with patch.object(os, "replace", side_effect=OSError), self.assertRaises(OSError):
                q.save(path, "{}")
            self.assertEqual(list(Path(td).iterdir()), [path])
            self.assertEqual(path.stat().st_size, q.SESSION_BYTES + 1)
            q.save(path, "{}")
            self.assertEqual(q.read_session(path), {})

    def test_c_path(self):
        for phase, error, fault in [("before", 83.5, "x40"), ("after", 1.2, "")]:
            r = self.capture(fault, phase)
            self.assertAlmostEqual(r["measure"]["hz"], error, delta=0.05)
            self.assertTrue(r["stream_ok"])

    def test_inspect_only(self):
        r = self.capture("pps", "inspect", "")
        self.assertEqual(q.selection(r["log"]["initial"]), "J62 Disabled, J71 1 PPS selected")
        self.assertNotIn("attached", r["log"])
        self.assertNotIn("usb_count", r["log"])
        self.assertNotIn("measure", r)

    def test_two_phase_session(self):
        def substitute(cfg, phase, serial, record):
            record.update(self.demo[phase])

        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(q, "live", substitute),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dest = Path(td) / "session"
            args = ["--out", str(dest), "--serial", SERIAL]
            with patch(
                "sys.argv",
                [
                    "q",
                    "before",
                    *args,
                    "--carrier-hz",
                    "145000000",
                    "--filter",
                    "144",
                    "--source",
                    "Test",
                    "--uncertainty-hz",
                    "0.2",
                ],
            ):
                self.assertEqual(q.run(), 0)
            with (
                patch("sys.argv", ["q", "after", *args[:-1], "1" * 32]),
                self.assertRaises(ValueError),
            ):
                q.run()
            with patch("sys.argv", ["q", "after", *args]):
                self.assertEqual(q.run(), 0)
                with self.assertRaises(ValueError):
                    q.run()
            report = (dest / "report.md").read_text()
            self.assertIn("MEASURED IMPROVEMENT", report)
            self.assertNotIn(SERIAL, report)

    def test_expansion_must_be_manual(self):
        with self.assertRaisesRegex(ValueError, "not requested"):
            self.capture(cmd="")

    def test_mode_matrix(self):
        for s in range(4):
            for t in range(3):
                name = q.selection(f"{s},{t}")
                self.assertIn("38.4 MHz" if s == 2 else q.MODES[t], name)
                self.assertNotIn("locked", name.lower())
        for unknown in ("-1,0", "4,0", "0,-1", "", None, "0,0,2"):
            self.assertEqual(q.selection(unknown), "Unknown")

    def test_fail_closed(self):
        for fault in [
            "serial",
            "micro",
            "slow",
            "fw",
            "missing",
            "input",
            "output",
            "smb",
            "tamer",
            "pps",
            "changed",
            "filter",
            "rate",
            "overrun",
            "short",
            "gap",
            "timeout",
            "stall",
        ]:
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                self.capture(fault)

    def test_missing_and_duplicate(self):
        with self.assertRaises(ValueError):
            q.parse("initial=0,0\ninitial=3,0")
        for k in ("done", "initial", "fw", "fpga", "attached", "usb", "high"):
            log = self.demo["before"]["log"].copy()
            del log[k]
            with self.assertRaises(ValueError):
                q.validate(log, self.demo["config"], "before")

    def test_scope_block(self):
        for value in ("-0.1 1.7", "0 1.81", "nan 1.6", "0 0"):
            with (
                patch("sys.stdin.isatty", return_value=True),
                patch("builtins.input", side_effect=["J62 OPEN", value]),
                contextlib.redirect_stdout(io.StringIO()),
                self.assertRaises(ValueError),
            ):
                q.manual(CFG, "before")

    def test_spectrum_rejection(self):
        for iq in (
            np.zeros((q.RATE, 2), np.int16),
            np.full((q.RATE, 2), 2047, np.int16),
            np.zeros((2, 2), np.int16),
        ):
            with self.assertRaises(ValueError):
                q.peak(iq, 144875000, 145000000)
        t = np.arange(q.RATE) * 2j * np.pi / q.RATE
        x = 370 * (np.exp(t * 125000) + np.exp(t * 125060))
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            q.peak(x.view(float).reshape(-1, 2).astype(np.int16), 144875000, 145000000)

    def test_no_false_verification(self):
        a, b = self.demo["before"], self.demo["after"]
        self.assertIn("SIMULATION ONLY", q.markdown(self.demo))
        self.assertIn("MEASURED IMPROVEMENT", q.compare(a, b, CFG)[0])
        self.assertIn("INCONCLUSIVE", q.compare(b, b, CFG)[0])
        self.assertIn("OUTSIDE", q.compare(b, a, CFG)[0])
        with self.assertRaises(ValueError):
            q.compare(a, dict(b, log=dict(b["log"], fw="1.0.1")), CFG)

    def test_no_forbidden_api(self):
        self.assertNotRegex(
            q.C,
            r"bladerf_(?:set_smb|set_vctcxo|set_clock|flash|load_fpga|sync_tx|erase|write|device_reset)",
        )
        self.assertNotIn("BLADERF_CHANNEL_TX", q.C)
        self.assertNotIn("BLADERF_TX_", q.C)

    def test_incomplete_report(self):
        report = q.markdown(dict(kind="live", before={"error": "Missing FPGA"}))
        self.assertIn("Missing FPGA", report)
        self.assertIn("STOP", report)
        self.assertNotIn("MEASURED IMPROVEMENT", report)

    def test_reject_simulated_baseline(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "session.json").write_text('{"kind":"simulation"}')
            with (
                patch("sys.argv", ["q", "after", "--out", td, "--serial", SERIAL]),
                self.assertRaises(ValueError),
            ):
                q.run()


if __name__ == "__main__":
    unittest.main()
