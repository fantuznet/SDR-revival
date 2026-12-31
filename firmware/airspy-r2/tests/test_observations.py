# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline synthetic ADC positions and independent clock snapshots."""

import io
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import observations as obs

HEADER = {"source": "simulated", "iq_rate": 10_000_000, "si5351c_read": [16, 0, 0, 0]}
CLOCK = {
    "t_ns": 0,
    "reg0": 0,
    "reg15": 12,
    "gpsdo_locked": True,
    "measured_hz": 10_000_000,
    "loss_count": 0,
}


def block(t=0, **extra):
    return {"t_ns": t, "epoch": 1, **extra}


def encode(*values):
    return b"".join(json.dumps(row).encode() + b"\n" for row in values)


def report(*blocks, header=HEADER):
    return obs.analyse(io.BytesIO(encode(header, *blocks)))


class Observations(unittest.TestCase):
    def test_synthetic_marker_timeline(self):
        # An independent block counter advances by two when the DMA
        # completion bit coalesces. Then the USB queue drops two blocks.
        rows = [
            block(204800 * i, sequence=seq, first_sample=4096 * i)
            for i, seq in ((0, 0xFFFFFFFF), (1, 0), (3, 1), (6, 4))
        ]
        out = report(*rows)
        self.assertEqual(out["nominal_block_ns"], 204800)
        self.assertEqual(out["events"]["marker_ahead_of_dma"], 1)
        self.assertEqual(out["events"]["skipped_observations"], 2)
        self.assertEqual(out["missing_real_samples_between_markers"], 3 * 4096)
        self.assertEqual(out["source"], "simulated")

    def test_sparse_sequence_skip_and_wrap(self):
        out = report(
            block(sequence=0xFFFFFFFE, first_sample=0),
            block(first_sample=4096),
            block(sequence=0, first_sample=8192),
            block(first_sample=12288),
            block(sequence=5, first_sample=7 * 4096),
        )
        self.assertEqual(out["events"]["skipped_observations"], 3)
        self.assertEqual(out["missing_real_samples_between_markers"], 3 * 4096)
        # The two delivered intervals span three physical blocks but only
        # two observed interrupts. The gap remains visible in the markers.
        out = report(
            block(sequence=10, first_sample=0),
            block(first_sample=4096),
            block(sequence=12, first_sample=12288),
        )
        self.assertEqual(out["events"]["skipped_observations"], 0)
        self.assertEqual(out["events"]["marker_ahead_of_dma"], 1)
        self.assertEqual(out["missing_real_samples_between_markers"], 4096)

    def test_sparse_sequence_conflict_or_duplicate(self):
        for end in (20, 10, 8, 11, 10 + 2**31):
            with self.subTest(end=end):
                out = report(
                    block(sequence=10, first_sample=0),
                    block(first_sample=4096),
                    block(sequence=end, first_sample=8192),
                )
                self.assertIsNone(out["missing_real_samples_between_markers"])
                event = "conflicts" if end == 20 else "invalid_sequence"
                self.assertEqual(out["events"][event], 1)
        out = report(block(sequence=10), block(epoch=2), block(epoch=2, sequence=10))
        self.assertNotIn("invalid_sequence", out["events"])
        self.assertNotIn("skipped_observations", out["events"])

    def test_one_boot(self):
        with self.assertRaisesRegex(ValueError, "regressed"):
            report(block(epoch=2), block(epoch=1))

    def test_host_jitter_is_not_sample_loss(self):
        # A delayed USB batch can deliver many blocks at the same host time.
        rows = [block(t, first_sample=i * 4096) for i, t in enumerate((0, 0, 20_000_000))]
        out = report(*rows, header={"iq_rate": 2500000, "source": "recorded"})
        self.assertEqual(out["boot_selection"], "unknown")
        self.assertEqual(out["nominal_block_ns"], 819200)
        self.assertEqual(out["events"]["largest_host_gap_ns"], 20_000_000)
        self.assertEqual(out["missing_real_samples_between_markers"], 0)

    def test_missing_and_ambiguous_evidence(self):
        first = block(first_sample=4096, sequence=9, clock=CLOCK)
        for last in (
            block(sequence=10),
            block(first_sample=4096),
            block(first_sample=0),
            block(first_sample=8192, sequence=9),
            block(first_sample=8192, sequence=7),
            block(first_sample=8192, sequence=11),
            block(first_sample=8192, epoch=2),
        ):
            self.assertIsNone(report(first, last)["missing_real_samples_between_markers"])
        self.assertIsNone(report(first)["missing_real_samples_between_markers"])
        self.assertEqual(report(first, block(epoch=2))["last_receiver"], "missing")

    def test_selection_is_not_verification(self):
        out = report(block())
        self.assertEqual(out["boot_selection"], "external")
        self.assertEqual(out["last_receiver"], "missing")
        for status, plan, result in (
            (0, 12, "external"),
            (16, 12, "external_input_lost"),
            (0, 0, "crystal_with_input"),
            (8, 0, "crystal_input_lost"),
            (8 | 16 | 64, 0, "crystal_input_lost"),
            (8, 12, "external"),
            (16 | 32, 0, "crystal"),
            (32, 12, "pll_unlocked"),
            (64, 0, "pll_unlocked"),
            (128, 12, "initializing"),
            (0, 4, "mixed_inputs"),
        ):
            out = report(block(clock={"reg0": status, "reg15": plan, "t_ns": 0}))
            self.assertEqual(out["last_receiver"], result)
            self.assertEqual(out["reference_blocks"], {"incomplete": 1})
            self.assertIsNone(out["last_gpsdo_locked"])

    def test_startup_and_live_clock_faults_are_independent(self):
        # The second read only contains the CLKIN selection bit. The third
        # precedes the PLL reset, so only the last read can establish unlock.
        for reads, expected in (
            (None, "unknown"),
            ([128, 0, 0, 0], "initializing"),
            ([16, 0, 16, 0], "external_input_lost"),
            ([0, 16, 8, 0], "crystal_input_lost"),
            ([8, 16, 16, 24], "crystal_input_lost"),
            ([0, 16, 64, 32], "no_fault_observed"),
            ([0, 16, 0, 64], "pll_unlocked"),
            ([0, 0, 96, 8], "no_fault_observed"),
            ([0, 0, 0, 32], "pll_unlocked"),
            ([0, 0, 0, 64], "pll_unlocked"),
            ([0, 0, 128, 16], "initializing"),
        ):
            with self.subTest(reads=reads):
                header = dict(HEADER)
                if reads is None:
                    del header["si5351c_read"]
                else:
                    header["si5351c_read"] = reads
                out = report(block(clock=CLOCK), header=header)
                self.assertEqual(out["boot_clock_status"], expected)
                self.assertEqual(out["last_receiver"], "external")
                self.assertTrue(out["last_gpsdo_locked"])

    def test_boot_loss_and_stale_previous_stream(self):
        header = dict(HEADER, si5351c_read=[0, 0, 16, 0])
        out = report(
            block(50),
            block(60, epoch=2, clock=CLOCK),
            block(70, epoch=2),
            block(80, epoch=2, clock=dict(CLOCK, reg15=0, t_ns=75)),
            header=header,
        )
        self.assertTrue(out["boot_clkin_loss_after_selection"])
        self.assertEqual(out["events"]["boot_plan_mismatches"], 1)
        self.assertEqual(out["clock_blocks"], {"missing": 1, "stale": 2, "crystal_with_input": 1})
        self.assertEqual(out["reference_blocks"]["stale"], 2)
        out = report(block(clock=CLOCK), header=dict(HEADER, si5351c_read=[0, 16, 16, 0]))
        self.assertEqual(out["boot_selection"], "crystal")
        self.assertIsNone(out["boot_clkin_loss_after_selection"])
        self.assertEqual(out["events"]["boot_plan_mismatches"], 1)

    def test_loss_and_stale_reference(self):
        out = report(
            block(clock=CLOCK),
            block(1, clock=dict(CLOCK, t_ns=1, loss_count=1, reg0=16, gpsdo_locked=False)),
            block(2, clock=dict(CLOCK, t_ns=2, measured_hz=9_999_997)),
            block(obs.MAX_AGE_NS + 3),
        )
        self.assertEqual(out["events"]["loss_counter_changes"], 2)
        self.assertEqual(out["clock_blocks"], {"external": 2, "external_input_lost": 1, "stale": 1})
        self.assertEqual(
            out["reference_blocks"],
            {
                "lock_and_frequency_reported": 1,
                "unlocked": 1,
                "frequency_outside_tolerance": 1,
                "stale": 1,
            },
        )
        self.assertIsNone(out["last_gpsdo_locked"])
        self.assertIsNone(out["last_measured_hz"])

    def test_refuse_ambiguous_input(self):
        for bad in (
            block(t=-1),
            block(epoch=True),
            block(epoch=0),
            block(sequence=2**32),
            block(first_sample=False),
            block(clock=dict(CLOCK, measured_hz=float("nan"))),
            block(clock=dict(CLOCK, gpsdo_locked=1)),
            block(clock=dict(CLOCK, t_ns=1)),
            block(clock=dict(CLOCK, reg0=256)),
            block(unknown="typo"),
        ):
            with self.assertRaises(ValueError):
                report(bad)
        for rows in ((), (block(200), block(2)), (block(clock=CLOCK), block(10, clock=CLOCK))):
            with self.assertRaises(ValueError):
                report(*rows)
        with self.assertRaises(ValueError):
            report(block(), header=dict(HEADER, si5351c_read=[0, 255, 0, 0]))
        with self.assertRaises(ValueError):
            obs.analyse(io.BytesIO(encode(HEADER) + b'{"epoch":1,"epoch":2,"t_ns":0}'))

    def test_input_limits(self):
        for body in (
            b" " * obs.MAX_LINE + b"\n",
            encode(block()) * (obs.MAX_BLOCKS + 1),
            (encode(block()).rstrip().ljust(obs.MAX_LINE - 1) + b"\n") * 4097,
        ):
            with self.assertRaises(ValueError):
                obs.analyse(io.BytesIO(encode(HEADER) + body))

    def test_stdin_cli(self):
        for payload, code in ((b"private-invalid-line", 2), (encode(HEADER, block()), 0)):
            run = subprocess.run(
                [sys.executable, "-B", obs.__file__],
                input=payload,
                capture_output=True,
                check=False,
                timeout=5,
            )
            self.assertEqual(run.returncode, code)
            self.assertNotIn(b"private-invalid-line", run.stderr)
            if code == 0:
                self.assertEqual(json.loads(run.stdout)["blocks"], 1)


if __name__ == "__main__":
    unittest.main()
