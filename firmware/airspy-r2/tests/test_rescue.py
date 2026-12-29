# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline recovery with no normal USB. The independent channel is a model assumption."""

import sys
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import maintenance as m

STOCK = m.IMAGES[m.STOCK]


def changed(data, offset):
    return data[:offset] + bytes([data[offset] ^ 1]) + data[offset + 1 :]


class Rescue(unittest.TestCase):
    def interrupted(self):
        radio = m.Rehearsal()
        radio.run(m.LAB, m.IMAGES[m.LAB], approve=True)
        with self.assertRaises(m.Interrupted):
            radio.run(m.NEWER, m.IMAGES[m.NEWER], approve=True, cut=("usb", "erase-half"))
        self.assertFalse(radio.usb)
        self.assertEqual(radio.sector, b"\xff" * (m.SECTOR // 2) + m.IMAGES[m.LAB][m.SECTOR // 2 :])
        return radio

    def refuses(self, radio, operation, *args, **kwargs):
        before = vars(radio).copy()
        with self.assertRaises(ValueError):
            operation(*args, **kwargs)
        self.assertEqual(vars(radio), before)
        self.assertTrue(radio.pending)

    def test_two_interrupted_rescues_without_normal_usb(self):
        # Start from a partial restore, rather than the completely erased
        # sector used in the single-interruption test.
        partial = self.interrupted()
        with self.assertRaises(m.Interrupted):
            partial.run(m.STOCK, STOCK, approve=True, offline=True, cut=("power", "page-127-half"))
        written = 127 * m.PAGE + m.PAGE // 2
        self.assertEqual(partial.sector, STOCK[:written].ljust(m.SECTOR, b"\xff"))
        self.assertFalse(partial.powered or partial.usb)
        for stage in m.STAGES:
            with self.subTest(stage=stage):
                radio = partial.reopen(replace(partial.journal))
                radio.powered = True
                self.refuses(radio, radio.run, m.STOCK, STOCK, offline=True)
                with self.assertRaises(m.Interrupted):
                    radio.run(m.STOCK, STOCK, approve=True, offline=True, cut=("power", stage))
                self.assertFalse(radio.powered or radio.usb)
                attempts = 3 + int(stage not in m.BEFORE)
                self.assertEqual(radio.attempts, attempts)
                if attempts > 3:
                    self.refuses(radio, radio.reopen, partial.journal)
                radio = radio.reopen(replace(radio.journal))
                radio.powered = True
                self.assertFalse(radio.usb)
                self.assertEqual(radio.backup, partial.backup)
                self.assertEqual(radio.highest, m.NEWER)
                self.refuses(radio, radio.confirm_recovery)
                self.refuses(radio, radio.run, m.STOCK, STOCK, approve=True)
                self.refuses(radio, radio.run, m.STOCK, STOCK, offline=True)
                if stage != "ack":
                    # A separate, explicit approval is simulated here.
                    radio.run(m.STOCK, STOCK, approve=True, offline=True)
                    attempts += 1
                self.assertTrue(radio.awaiting_usb)
                self.refuses(radio, radio.run, m.STOCK, STOCK, approve=True, offline=True)
                self.refuses(radio, radio.confirm_recovery)
                radio.usb, radio.running = True, m.STOCK
                radio.confirm_recovery()
                self.assertEqual(radio.attempts, attempts)
                self.assertEqual((radio.sector, radio.calibration), (STOCK, m.CALIBRATION))
                self.assertFalse(radio.pending or radio.awaiting_usb)

    def test_agreeing_copies_do_not_establish_trust(self):
        radio = self.interrupted()
        original = radio.backup
        # Two matching local records cannot overrule the independent pins.
        for page in range(m.SECTOR // m.PAGE):
            with self.subTest(page=page):
                radio.backup = replace(original, sector=changed(STOCK, page * m.PAGE))
                radio.journal = replace(radio.journal, backup=radio.backup)
                self.refuses(radio, radio.reopen, radio.journal)
                self.refuses(radio, radio.run, m.STOCK, STOCK, approve=True, offline=True)
        radio.identity = replace(m.BENCH, serial="OTHER")
        radio.backup = replace(original, identity=radio.identity)
        radio.journal = replace(radio.journal, backup=radio.backup)
        self.refuses(radio, radio.reopen, radio.journal)
        self.refuses(radio, radio.run, m.STOCK, STOCK, approve=True, offline=True)

    def test_impossible_history_despite_agreeing_records(self):
        for versions, highest, attempts in (
            ((m.NEWER,), m.LAB, 1),
            ((m.LAB,), m.NEWER, 1),
            ((m.LAB,), m.LAB, 2),
            ((m.LAB, m.STOCK), m.LAB, 1),
        ):
            with self.subTest(versions=versions, highest=highest, attempts=attempts):
                radio = m.Rehearsal()
                for version in versions:
                    radio.run(version, m.IMAGES[version], approve=True)
                radio.highest, radio.attempts = highest, attempts
                radio.journal = replace(radio.journal, highest=highest, attempts=attempts)
                before = vars(radio).copy()
                with self.assertRaises(ValueError):
                    radio.reopen(replace(radio.journal))
                target = m.NEWER if radio.running == m.STOCK else m.STOCK
                with self.assertRaises(ValueError):
                    radio.run(target, m.IMAGES[target], approve=True)
                self.assertEqual(vars(radio), before)

        radio = self.interrupted()
        radio.run(m.STOCK, STOCK, approve=True, offline=True)
        radio.usb, radio.running = True, m.STOCK
        radio.attempts = 1
        radio.journal = replace(radio.journal, attempts=1)
        self.refuses(radio, radio.reopen, replace(radio.journal))
        self.refuses(radio, radio.confirm_recovery)

    def test_newer_may_be_first_or_follow_a_restore(self):
        for versions in ((m.NEWER,), (m.LAB, m.STOCK, m.NEWER)):
            with self.subTest(versions=versions):
                radio = m.Rehearsal()
                for version in versions:
                    radio.run(version, m.IMAGES[version], approve=True)
                    radio = radio.reopen(replace(radio.journal))
                self.assertEqual((radio.running, radio.highest), (m.NEWER, m.NEWER))
                self.assertEqual(radio.attempts, len(versions))
                radio.run(m.STOCK, STOCK, approve=True)
                self.assertEqual(radio.reopen(radio.journal).highest, m.NEWER)

    def test_offline_faults_cannot_confirm_recovery(self):
        for damage in ("header", "payload", "pages", "swap", "calibration"):
            with self.subTest(damage=damage):
                radio = self.interrupted()
                with self.assertRaises(ValueError):
                    radio.run(m.STOCK, STOCK, approve=True, offline=True, damage=damage)
                self.assertEqual(radio.attempts, 3)
                self.assertFalse(radio.awaiting_usb)
                radio.usb, radio.running = True, m.STOCK
                self.refuses(radio, radio.confirm_recovery)

    def test_changed_after_offline_readback(self):
        radio = self.interrupted()
        radio.run(m.STOCK, STOCK, approve=True, offline=True)
        radio.usb, radio.running = True, m.STOCK
        # A good stock label after reboot cannot establish integrity. Change
        # one bit at every page end and in each separate calibration byte.
        for field, data, step in (("sector", STOCK, m.PAGE), ("calibration", m.CALIBRATION, 1)):
            for end in range(step, len(data) + 1, step):
                with self.subTest(field=field, offset=end - 1):
                    session = radio.reopen(replace(radio.journal))
                    setattr(session, field, changed(data, end - 1))
                    self.refuses(session, session.confirm_recovery)
                    self.refuses(session, session.run, m.STOCK, STOCK, approve=True, offline=True)


if __name__ == "__main__":
    unittest.main()
