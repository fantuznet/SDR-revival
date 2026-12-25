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

    def assert_rejected(self, *args):
        run = self.run_cli(*args)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertFalse(run.stdout)
        self.assertNotIn("private", run.stderr)
        self.assertNotIn("Traceback", run.stderr)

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

    def test_openwebrx_own_log_tells_what_came_before_a_timeout(self):
        def line(second, level, text, name="airspy"):
            source = f"owrx.source.sdrbox-{name} - {level} - {text}"
            return f"2026-12-19T16:{second // 60:02}:{second % 60:02}Z 16:00:00,123 - {source}\n"

        change = "sending property change over control socket: "
        timeout = "STDERR: WARNING: SoapySDR::Device::readStream timeout!"
        log = [
            line(0, "INFO", "Started sdr source: soapy_connector -p 4951"),
            line(5, "WARNING", timeout),
            line(100, "DEBUG", 'activating profile "2 m" for "private"'),
            line(100, "DEBUG", change + "center_freq changed to 145000000"),
            line(100, "DEBUG", change + "samp_rate changed to 2500000"),
            line(102, "WARNING", timeout),
            line(200, "DEBUG", 'activating profile "70 cm" for "private"'),
            line(200, "DEBUG", change + "center_freq changed to 435000000"),
            line(203, "WARNING", timeout),
            line(400, "WARNING", timeout),
            line(401, "WARNING", "STDERR: ERROR: Soapy error 0"),
            line(398, "DEBUG", change + "samp_rate changed to 10000000", name="airspy-two"),
        ]
        self.stream.write_text("".join(sorted(log)))
        got = self.summary()["openwebrx_log"]
        self.assertTrue(got["detailed"])
        self.assertEqual(
            got["messages"], dict(source_start=1, profile=2, sample_rate=1, frequency=2)
        )
        self.assertEqual(
            got["timeouts_after"], dict(source_start=1, profile=2, sample_rate=1, frequency=2)
        )
        self.assertEqual(got["timeouts_with_nothing_near"], 1)
        # A USB message beside the last one explains it.
        self.usb.write_text("2026-12-19T16:06:41Z kernel: usb 1-4: USB disconnect\n")
        self.assertEqual(self.summary()["openwebrx_log"]["timeouts_with_nothing_near"], 0)

    def test_without_the_detailed_log_nothing_is_said_about_the_sample_rate(self):
        self.stream.write_text(
            f"{START} x - owrx.source.sdrbox-airspy - INFO - Started sdr source: x\n"
            f"2026-12-19T16:00:04Z {TIMEOUT}\n2026-12-19T16:09:00Z {TIMEOUT}\n"
        )
        got = self.summary()["openwebrx_log"]
        self.assertFalse(got["detailed"])
        self.assertEqual(
            got["timeouts_after"],
            dict(source_start=1, profile=None, sample_rate=None, frequency=None),
        )
        self.assertIsNone(got["timeouts_with_nothing_near"])
        self.assertNotIn("openwebrx_log", self.summary("--source", "native"))

    def test_startup_errors_without_stream_do_not_give_a_rate(self):
        self.usb.write_text(f"{START} kernel: usb 1-4-port2: unable to enumerate USB device\n")
        self.stream.write_text(f"{START} native readStream timeout\n")
        result = self.summary("--port", "1-4.2")
        self.assertIsNone(result["timeout_messages_per_hour"])
        self.assertEqual(result["messages"]["enumeration_error"], 1)
        native = self.summary("--port", "1-4.2", "--source", "native")
        self.assertEqual(native["timeout_messages_per_hour"], 2)
        self.assertIsNone(native["timeouts_near_usb_or_after_marker"]["profile"])

    def test_binary_reads_preserve_crlf_and_embedded_ctrl_z(self):
        self.stream.write_bytes(f"{START} ignored\x1a\r\n{START} {TIMEOUT}\r\n".encode())
        self.assertEqual(self.summary()["messages"]["timeout"], 1)

    def test_refuses_symlink(self):
        self.stream.unlink()
        try:
            self.stream.symlink_to(self.usb)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:  # Windows symlink privilege
                self.skipTest("This Windows account cannot create symbolic links")
            raise
        self.assert_rejected()

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX named pipe")
    def test_refuses_fifo_without_waiting_for_a_writer(self):
        self.stream.unlink()
        os.mkfifo(self.stream)
        self.assert_rejected()

    @unittest.skipUnless(os.name == "nt", "Windows device and stream names")
    def test_refuses_windows_special_paths(self):
        for name in ("NUL", r"\\.\pipe\private", str(self.usb) + ":private"):
            self.assert_rejected("--stream", name)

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
            self.assert_rejected()
        with self.stream.open("wb") as stream:
            stream.truncate(16 * 1024 * 1024 + 1)
        self.assert_rejected()
        self.stream.write_text("")
        for args in (
            ("--kernel", self.root),
            ("--window", "0"),
            ("--seconds", "86401"),
            ("--port", "usb"),
            ("--markers", self.root / "private-absent"),
        ):
            self.assert_rejected(*args)
