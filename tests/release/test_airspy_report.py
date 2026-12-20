"""Offline Airspy comparison against generated Debian and OpenWebRX+ log messages."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/airspy-report.py"
START = "2026-12-19T16:00:00Z"
TIMEOUT = "owrx.source.sdrbox-airspy - WARNING - SoapySDR::Device::readStream timeout!"


class AirspyReport(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.stream = self.root / "private-stream"
        self.usb = self.root / "private-kernel"
        self.stream.touch()
        self.usb.touch()

    def run_cli(self, *args):
        return subprocess.run(
            [
                sys.executable,
                SCRIPT,
                "--port",
                "1-4",
                "--stream",
                self.stream,
                "--kernel",
                self.usb,
                "--start",
                START,
                "--seconds",
                "1800",
                *args,
            ],
            text=True,
            capture_output=True,
            timeout=10,
        )

    def summary(self, *args):
        run = self.run_cli(*args)
        self.assertEqual(run.returncode, 0, run.stderr)
        for private in ("private", "2026-", "1-4", "sdrbox-airspy"):
            self.assertNotIn(private, run.stdout)
        return json.loads(run.stdout)

    def test_distinguish_usb_errors_switches_and_timeouts(self):
        self.stream.write_text(
            f"{START} \n{START} {TIMEOUT} private\n"
            f"2026-12-19T16:00:22.120456789Z {TIMEOUT}\n"
            f"2026-12-19T16:20:00Z {TIMEOUT}\n"
            f"2026-12-19T16:30:00Z {TIMEOUT}\n"
            f"{START} owrx.source.sdrbox-airspy-backup readStream timeout\n"
            f"{START} owrx.source.sdrbox-airspy readStream started\n"
        )
        self.usb.write_text(
            "2026-12-19T17:00:10.000000+0100 host kernel: usb 1-4: USB disconnect\n"
            f"{START} host kernel: usb 1-40: USB disconnect\n"
            f"{START} host kernel: usb 1-4: device descriptor read/64, error -71\n"
            f"{START} host kernel: usb usb1-port4: unable to enumerate USB device\n"
        )
        markers = self.root / "changes"
        markers.write_text(
            "2026-12-19T16:00:20Z profile\n2026-12-19T16:00:15Z profile\n"
            "2026-12-19T16:00:23Z restart\n"
        )
        report = self.summary("--markers", markers)
        self.assertEqual(
            report["messages"],
            dict(timeout=3, disconnect=1, enumeration_error=2, profile=2, restart=1),
        )
        self.assertEqual(
            report["timeouts_near_usb_or_after_marker"],
            dict(disconnect=1, enumeration_error=1, profile=1, restart=0),
        )
        self.assertEqual(report["timeout_messages_per_hour"], 6)

    def test_startup_errors_without_stream_do_not_give_a_rate(self):
        self.usb.write_text(f"{START} kernel: usb 1-4-port2: unable to enumerate USB device\n")
        self.stream.write_text(f"{START} native readStream timeout\n")
        result = self.summary("--port", "1-4.2")
        self.assertIsNone(result["timeout_messages_per_hour"])
        self.assertEqual(result["messages"]["enumeration_error"], 1)
        native = self.summary("--port", "1-4.2", "--source", "native")
        self.assertEqual(native["timeout_messages_per_hour"], 2)
        self.assertIsNone(native["timeouts_near_usb_or_after_marker"]["profile"])

    def test_bad_or_unbounded_inputs_fail_without_reporting_partial_results(self):
        for data in (
            b"private no timestamp",
            b"2026-12-19T16:00:00 private",
            b"\xff private",
            b"x" * 16385,
            b"\n" * 200001,
            f"{START} {TIMEOUT}\n".encode() * 20001,
        ):
            self.stream.write_bytes(data)
            failed = self.run_cli()
            self.assertNotEqual(failed.returncode, 0)
            self.assertFalse(failed.stdout)
            self.assertNotIn("private", failed.stderr)
        self.stream.unlink()
        self.stream.symlink_to(self.usb)
        self.assertNotEqual(self.run_cli().returncode, 0)
        self.stream.unlink()
        os.mkfifo(self.stream)
        self.assertNotEqual(self.run_cli().returncode, 0)
        self.stream.unlink()
        with self.stream.open("wb") as stream:
            stream.truncate(16 * 1024 * 1024 + 1)
        self.assertNotEqual(self.run_cli().returncode, 0)
        self.stream.write_text("")
        for args in (
            ("--window", "0"),
            ("--seconds", "86401"),
            ("--port", "usb"),
            ("--markers", self.root / "private-absent"),
        ):
            failed = self.run_cli(*args)
            self.assertNotEqual(failed.returncode, 0)
            self.assertNotIn("private", failed.stderr)
