# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline fault matrix for the synthetic R2 maintenance rehearsal."""

import sys
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import maintenance as m


def transitioned(*versions):
    radio = m.Rehearsal()
    for version in versions:
        radio.run(version, m.IMAGES[version], approve=True)
    return radio


class Maintenance(unittest.TestCase):
    def test_round_trip(self):
        radio = m.Rehearsal()
        original = m.Backup(radio.identity, radio.sector, radio.calibration)
        for count, version in enumerate((m.LAB, m.NEWER, m.STOCK), 1):
            before = vars(radio).copy()
            radio.inspect(version, m.IMAGES[version])
            self.assertEqual(vars(radio), before)
            radio.run(version, m.IMAGES[version], approve=True)
            self.assertEqual(radio.backup, original)
            self.assertEqual(radio.attempts, count)
            self.assertEqual(radio.running, version)
            self.assertEqual(radio.sector, m.IMAGES[version])
            self.assertEqual(radio.calibration, original.calibration)
            self.assertTrue(radio.usb and radio.powered and not radio.pending)
        self.assertEqual(radio.sector, original.sector)
        for old in (m.LAB, m.NEWER):
            self.refused(radio, old, m.IMAGES[old])

    def refused(self, radio, version=m.LAB, image=m.IMAGES[m.LAB], **options):
        before = vars(radio).copy()
        with self.assertRaises(ValueError):
            radio.run(version, image, **{"approve": True, **options})
        self.assertEqual(vars(radio), before)

    def test_bounded_input_and_independent_pins(self):
        radio = m.Rehearsal()
        with self.assertRaises(ValueError):
            radio.run(m.LAB, m.IMAGES[m.LAB])
        self.refused(radio, approve=1)
        self.refused(radio, offline=True)
        self.refused(radio, cut=("power", "unknown"))
        self.refused(radio, cut=("other", "boot"))
        self.refused(radio, damage="unknown")
        for version in (-1, 3, "alpha", True, m.STOCK):
            self.refused(radio, version)
        data = m.IMAGES[m.LAB]
        for other in (
            b"",
            data[:-1],
            data + b"x",
            bytearray(data),
            m.IMAGES[m.NEWER],
            b"Z" + data[1:],
            data[:-1] + b"Z",
        ):
            self.refused(radio, image=other)

    def test_board_and_clock(self):
        for key, value in (
            ("board", "NOS"),
            ("board", "Mini"),
            ("board", "HF+"),
            ("board", "R0"),
            ("revision", "?"),
            ("layout", "B2"),
            ("serial", "OTHER"),
            ("protocol", "source-preview"),
        ):
            radio = m.Rehearsal()
            radio.identity = replace(m.BENCH, **{key: value})
            self.refused(radio)
        for key, value in (
            ("source", "external"),
            ("source", None),
            ("clkin", None),
            ("clkin", True),
            ("calibration", bytes(12)),
            ("usb", False),
            ("powered", False),
            ("sector", bytes(m.SECTOR)),
        ):
            radio = m.Rehearsal()
            setattr(radio, key, value)
            self.refused(radio)
        radio = m.Rehearsal()
        with self.assertRaises(ValueError):
            radio.run(m.LAB, m.IMAGES[m.LAB], approve=True, damage="clock")
        self.assertEqual(radio.attempts, 0)
        self.assertEqual(radio.sector, m.IMAGES[m.STOCK])

    def test_two_distinct_backup_reads(self):
        radio = m.Rehearsal()
        with self.assertRaisesRegex(ValueError, "sector reads disagree"):
            radio.run(m.LAB, m.IMAGES[m.LAB], approve=True, damage="backup")
        self.assertIsNone(radio.backup)
        self.assertEqual(radio.attempts, 0)
        self.assertEqual(radio.sector, m.IMAGES[m.STOCK])
        snapshots = []

        def read():
            snapshot = m.Rehearsal._read_sector(radio)
            snapshots.append(snapshot)
            return snapshot

        radio._read_sector = read
        radio.run(m.LAB, m.IMAGES[m.LAB], approve=True)
        first, second = snapshots
        self.assertEqual(first, second)
        self.assertIsNot(first, second)
        self.assertIsNot(first, m.IMAGES[m.STOCK])
        self.assertEqual(radio.backup.sector, first)

    def test_bad_backup(self):
        radio = transitioned(m.LAB)
        saved = radio.backup
        for bad in (
            None,
            b"missing identity",
            replace(saved, identity=replace(m.BENCH, serial="OTHER")),
            replace(saved, sector=saved.sector[:-1]),
            replace(saved, sector=radio.sector),
            replace(saved, calibration=bytes(12)),
        ):
            radio.backup = bad
            self.refused(radio, m.STOCK, m.IMAGES[m.STOCK])
            self.refused(radio, m.NEWER, m.IMAGES[m.NEWER])

    def test_failed_verification_quarantines_receiver(self):
        for fault in ("header", "payload", "calibration", "swap", "lost"):
            radio = m.Rehearsal()
            with self.assertRaises(ValueError):
                radio.run(m.LAB, m.IMAGES[m.LAB], approve=True, damage=fault)
            self.assertTrue(radio.pending)
            self.assertEqual(radio.attempts, 1)
            self.refused(radio)
            if fault in ("calibration", "swap"):
                self.refused(radio, m.STOCK, m.IMAGES[m.STOCK], offline=True)

    def test_swapped_non_header_pages(self):
        for image in m.IMAGES:
            self.assertEqual(image[m.PAGE - 1 :: m.PAGE], bytes(range(256)))
        radio = m.Rehearsal()
        with self.assertRaisesRegex(ValueError, "independent pin"):
            radio.run(m.LAB, m.IMAGES[m.LAB], approve=True, damage="pages")
        self.assertTrue(radio.pending)
        self.assertEqual(radio.sector[: m.PAGE], m.IMAGES[m.LAB][: m.PAGE])
        self.refused(radio)

    def test_stale_boot_with_verified_new_sector(self):
        radio = transitioned(m.LAB)
        with self.assertRaisesRegex(ValueError, "running release"):
            radio.run(m.NEWER, m.IMAGES[m.NEWER], approve=True, damage="stale")
        self.assertEqual(radio.sector, m.IMAGES[m.NEWER])
        self.assertEqual(radio.running, m.LAB)
        self.assertTrue(radio.pending)
        self.refused(radio, m.NEWER, m.IMAGES[m.NEWER])

    def test_offline_readback_needs_independent_usb_confirmation(self):
        radio = m.Rehearsal()
        with self.assertRaises(m.Interrupted):
            radio.run(m.LAB, m.IMAGES[m.LAB], approve=True, cut=("usb", "erase-half"))
        with self.assertRaises(ValueError):
            radio.confirm_recovery()
        radio.run(m.STOCK, m.IMAGES[m.STOCK], approve=True, offline=True)
        self.assertIsNone(radio.running)
        self.assertFalse(radio.usb)
        for usb, serial, running in (
            (False, m.BENCH.serial, None),
            (True, "OTHER", m.STOCK),
            (True, m.BENCH.serial, m.LAB),
            (True, m.BENCH.serial, None),
        ):
            radio.usb, radio.running = usb, running
            radio.identity = replace(m.BENCH, serial=serial)
            with self.assertRaises(ValueError):
                radio.confirm_recovery()
            self.assertTrue(radio.pending)
            self.refused(radio, m.STOCK, m.IMAGES[m.STOCK], offline=True)
            self.refused(radio, m.NEWER, m.IMAGES[m.NEWER])
        radio.running = m.STOCK
        radio.confirm_recovery()
        self.assertFalse(radio.pending)
        self.assertEqual(radio.attempts, 2)

    def test_lost_process_preserves_pending_and_verified_records(self):
        radio = m.Rehearsal()
        with self.assertRaises(m.Interrupted):
            radio.run(m.NEWER, m.IMAGES[m.NEWER], approve=True, cut=("usb", "ack"))
        pending = radio.journal
        # Even a newly responsive device and a matching payload cannot cancel
        # the pending flag. Forget everything except the operator record.
        radio.usb = True
        radio.pending = False
        radio.attempts = 0
        radio.highest = m.STOCK
        radio.backup = None
        session = radio.reopen(pending)
        self.assertTrue(session.pending)
        self.assertEqual(session.attempts, 1)
        self.assertEqual(session.highest, m.NEWER)
        self.assertEqual(session.sector, m.IMAGES[m.NEWER])
        self.refused(session, m.STOCK, m.IMAGES[m.STOCK])
        with self.assertRaises(ValueError):
            session.confirm_recovery()
        session.run(m.STOCK, m.IMAGES[m.STOCK], approve=True, offline=True)
        verified = session.journal
        with self.assertRaises(ValueError):
            session.reopen(pending)
        session = session.reopen(verified)
        self.assertTrue(session.pending and session.awaiting_usb)
        self.assertFalse(session.usb)
        self.assertIsNone(session.running)
        self.refused(session, m.STOCK, m.IMAGES[m.STOCK], offline=True)
        session.usb, session.running = True, m.STOCK
        session.confirm_recovery()
        with self.assertRaises(ValueError):
            session.reopen(verified)
        confirmed = session.reopen(session.journal)
        self.assertFalse(confirmed.pending or confirmed.awaiting_usb)
        self.assertEqual(confirmed.attempts, 2)
        self.refused(confirmed, m.NEWER, m.IMAGES[m.NEWER])
        confirmed.running = m.LAB
        with self.assertRaises(ValueError):
            confirmed.reopen(confirmed.journal)

    def test_backup_alone_cannot_resume_a_lab_session(self):
        radio = m.Rehearsal()
        with self.assertRaises(m.Interrupted):
            radio.run(m.LAB, m.IMAGES[m.LAB], approve=True, cut=("usb", "ack"))
        # Reconnected to an apparently healthy lab receiver with the original
        # stock backup, but no surviving independent record of the attempt.
        fresh = m.Rehearsal()
        fresh.backup = radio.backup
        fresh.sector, fresh.running = radio.sector, radio.running
        self.refused(fresh, m.NEWER, m.IMAGES[m.NEWER])
        self.refused(fresh, m.STOCK, m.IMAGES[m.STOCK])

    def test_mistyped_retained_marker_cannot_confirm_boot(self):
        radio = m.Rehearsal()
        with self.assertRaises(m.Interrupted):
            radio.run(m.LAB, m.IMAGES[m.LAB], approve=True, cut=("usb", "erase-half"))
        radio.run(m.STOCK, m.IMAGES[m.STOCK], approve=True, offline=True)
        radio.journal = replace(radio.journal, awaiting_usb=1)
        radio.usb, radio.running = True, m.STOCK
        with self.assertRaises(ValueError):
            radio.confirm_recovery()
        self.assertTrue(radio.pending)

    def test_reopen_rejects_ambiguous_evidence(self):
        radio = m.Rehearsal()
        with self.assertRaises(m.Interrupted):
            radio.run(m.LAB, m.IMAGES[m.LAB], approve=True, cut=("usb", "erase-half"))
        radio.run(m.STOCK, m.IMAGES[m.STOCK], approve=True, offline=True)
        record = radio.journal
        radio.usb, radio.running = True, m.STOCK
        before = vars(radio).copy()
        for damaged in (
            None,
            b"unreadable",
            replace(record, attempts=0),
            replace(record, highest=True),
            replace(record, pending=1),
            replace(record, pending=False),
            replace(record, awaiting_usb=False),
            replace(record, verified_boot=m.STOCK),
            replace(record, backup=None),
            replace(record, backup=replace(record.backup, identity=None)),
            replace(record, backup=replace(record.backup, sector=bytes(m.SECTOR))),
            replace(record, backup=replace(record.backup, sector=bytearray(record.backup.sector))),
            replace(record, backup=replace(record.backup, calibration=bytes(12))),
        ):
            with self.assertRaises(ValueError):
                radio.reopen(damaged)
            self.assertEqual(vars(radio), before)
        for key, value in (
            ("identity", None),
            ("identity", replace(m.BENCH, serial="OTHER")),
            ("calibration", bytes(12)),
            ("source", "external"),
            ("clkin", True),
            ("usb", False),
            ("usb", "unknown"),
            ("powered", False),
            ("sector", bytes(m.SECTOR)),
            ("running", m.LAB),
            ("backup", None),
            ("journal", None),
            ("pending", False),
        ):
            with self.subTest(key=key, kind=type(value).__name__):
                session = radio.reopen(record)
                setattr(session, key, value)
                state = vars(session).copy()
                with self.assertRaises(ValueError):
                    session.confirm_recovery()
                self.assertEqual(vars(session), state)
                self.refused(session, m.STOCK, m.IMAGES[m.STOCK], offline=True)
                self.refused(session)

    def test_cuts(self):
        self.assertEqual(len(set(m.STAGES)), 521)
        for sequence in ((m.LAB,), (m.LAB, m.NEWER), (m.LAB, m.NEWER, m.STOCK)):
            version = sequence[-1]
            for loss in ("power", "usb"):
                for stage in m.STAGES:
                    with self.subTest(sequence=sequence, loss=loss, stage=stage):
                        radio = transitioned(*sequence[:-1])
                        previous = radio.sector
                        with self.assertRaises(m.Interrupted):
                            radio.run(version, m.IMAGES[version], approve=True, cut=(loss, stage))
                        attempted = stage not in m.BEFORE
                        self.assertEqual(radio.attempts, len(sequence) - 1 + int(attempted))
                        self.assertEqual(radio.pending, attempted)
                        self.assertFalse(radio.usb)
                        self.assertEqual(radio.powered, loss == "usb")
                        self.assertEqual(radio.calibration, m.CALIBRATION)
                        if not attempted:
                            self.assertEqual(radio.sector, previous)
                            continue
                        fresh = radio.reopen(replace(radio.journal))
                        self.assertEqual(vars(fresh), vars(radio))
                        radio = fresh
                        self.assertEqual(radio.backup.sector, m.IMAGES[m.STOCK])
                        if stage == "page-0-half":
                            self.assertEqual(
                                radio.sector, m.IMAGES[version][:128].ljust(m.SECTOR, b"\xff")
                            )
                        if stage == "ack":
                            self.assertEqual(radio.sector, m.IMAGES[version])
                        # Even a working normal connection cannot rearm a pending write.
                        radio.powered = radio.usb = True
                        self.refused(radio, version, m.IMAGES[version])
                        radio.usb = False
                        radio.run(m.STOCK, m.IMAGES[m.STOCK], approve=True, offline=True)
                        self.assertTrue(radio.pending)
                        self.assertFalse(radio.usb)
                        radio.usb, radio.running = True, m.STOCK
                        radio.confirm_recovery()
                        self.assertFalse(radio.pending)
                        self.assertEqual(radio.sector, m.IMAGES[m.STOCK])
                        self.assertEqual(radio.attempts, len(sequence) + 1)

    def test_interrupted_independent_recovery(self):
        for stage in m.STAGES:
            with self.subTest(stage=stage):
                radio = m.Rehearsal()
                with self.assertRaises(m.Interrupted):
                    radio.run(m.LAB, m.IMAGES[m.LAB], approve=True, cut=("usb", "erase-done"))
                self.refused(radio, m.NEWER, m.IMAGES[m.NEWER], offline=True)
                with self.assertRaises(m.Interrupted):
                    radio.run(
                        m.STOCK, m.IMAGES[m.STOCK], approve=True, offline=True, cut=("power", stage)
                    )
                self.assertTrue(radio.pending)
                self.assertFalse(radio.powered or radio.usb)
                self.assertEqual(radio.backup.sector, m.IMAGES[m.STOCK])
                self.assertEqual(radio.attempts, 1 + int(stage not in m.BEFORE))
                self.assertEqual(radio.awaiting_usb, stage == "ack")
                fresh = radio.reopen(replace(radio.journal))
                self.assertEqual(vars(fresh), vars(radio))
                radio = fresh
                radio.powered = radio.usb = True
                radio.running = m.STOCK
                if stage != "ack":
                    with self.assertRaises(ValueError):
                        radio.confirm_recovery()
                    self.assertTrue(radio.pending)
                    continue
                # If the final acknowledgement was lost, use independent
                # read-only evidence. Never repeat the verified restore.
                self.refused(radio, m.STOCK, m.IMAGES[m.STOCK], offline=True)
                radio.confirm_recovery()
                self.assertFalse(radio.pending)
                self.assertEqual(radio.attempts, 2)


if __name__ == "__main__":
    unittest.main()
