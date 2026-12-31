# SPDX-License-Identifier: GPL-3.0-or-later
"""Faults in a simulated return after normal USB becomes unavailable."""

import copy
import pickle
import sys
import unittest
from dataclasses import fields, replace
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import maintenance as m
from return_check import RecoveryHold, Rehearsal, simulated_after, simulated_return, verify_return

RUN = 1


class ReturnCheck(unittest.TestCase):
    def setUp(self):
        self.events = simulated_return(RUN)

    def reject(self, i, **change):
        altered = replace(self.events[i], **change)
        with self.assertRaises(ValueError):
            verify_return(RUN, (*self.events[:i], altered, *self.events[i + 1 :]))

    def test_fresh_complete_rehearsal(self):
        for run in (RUN, 0xFFFFFFFF):
            events = simulated_return(run)
            verify_return(run, events)
            self.assertEqual(events, simulated_return(run))

    def test_lost_operator_or_usb_reconnect_cannot_confirm_return(self):
        for i in range(len(self.events)):
            with self.assertRaises(ValueError):
                verify_return(RUN, self.events[:i])
            self.reject(i, phase=self.events[i - 1].phase)
            self.reject(i, run_id=RUN + 1)
            self.reject(i, run_id=True)
            self.reject(i, powered=int(self.events[i].powered))
            self.reject(i, usb=not self.events[i].usb)
        self.reject(2, powered=True)
        self.reject(2, snapshot=self.events[0].snapshot)
        self.reject(1, running=m.STOCK)
        self.reject(3, running=m.LAB)
        self.reject(4, running=False)
        for run in (True, 1.0, 0, 1 << 32, RUN + 1):
            with self.assertRaises(ValueError):
                verify_return(run, self.events)
        for events in (None, iter(self.events), self.events * 2, (None, *self.events[1:])):
            with self.assertRaises(ValueError):
                verify_return(RUN, events)

    def test_incomplete_return_keeps_the_next_trial_blocked(self):
        bench = Rehearsal()
        before, after = self.events[0], self.events[1:]
        other = simulated_return(RUN + 1)
        with self.assertRaises(ValueError):
            bench.begin(RUN, replace(before, usb=1))
        with self.assertRaises(ValueError):
            bench.complete(after)
        bench.begin(RUN, before)
        for invalid in (after[:-1], other[1:], after * 2):
            with self.assertRaises(ValueError):
                bench.complete(invalid)
            with self.assertRaises(ValueError):
                bench.begin(RUN + 1, other[0])
        bench.complete(after)
        with self.assertRaises(ValueError):
            bench.begin(RUN, before)
        bench.begin(RUN + 1, other[0])
        bench.complete(other[1:])

    def test_replacement_cannot_skip_guest_detach(self):
        bench = Rehearsal()
        detached = False
        bench.begin(RUN, self.events[0], unloaded=lambda: detached)
        for status in (False, None, 1):
            detached = status
            bench = bench.reopen(bench.checkpoint)
            with self.assertRaisesRegex(ValueError, "still attached"):
                bench.observe(self.events[1])
            with self.assertRaisesRegex(ValueError, "still attached"):
                bench.complete(self.events[1:])
            self.assertEqual(bench.checkpoint.events, self.events[:1])
        detached = True
        bench.complete(self.events[1:])
        self.assertEqual(bench.checkpoint.events, self.events)

    def test_guest_conflict_survives_reopen_and_consumes_failed_recheck_ids(self):
        for index in range(1, len(self.events)):
            for atomic in (True, False):
                bench = Rehearsal()
                bench.begin(RUN, self.events[0], unloaded=lambda: True)
                changed = replace(self.events[index], powered=not self.events[index].powered)
                with self.assertRaises(ValueError):
                    if atomic:
                        after = (*self.events[1:index], changed, *self.events[index + 1 :])
                        bench.complete(after)
                    else:
                        for event in self.events[1:index]:
                            bench.observe(event)
                        bench.observe(changed)
                old = bench
                epoch = old.reserve_recheck()
                bench = old.reopen(old.checkpoint)
                for operator in (old, bench):
                    with self.assertRaises(ValueError):
                        operator.finish_recheck(epoch, simulated_after(epoch))
                    with self.assertRaises(ValueError):
                        operator.complete(self.events[1:])
                    with self.assertRaises(ValueError):
                        operator.observe(self.events[len(bench.checkpoint.events)])
                fresh = bench.reserve_recheck()
                self.assertGreater(fresh, epoch)
                bench.finish_recheck(fresh, simulated_after(fresh))
                with self.assertRaises(ValueError):
                    bench.begin(fresh, simulated_return(fresh)[0])
                bench.begin(fresh + 1, simulated_return(fresh + 1)[0])

    def test_current_contradiction_cannot_hide_in_a_misordered_report(self):
        before, independent, off, cold, receive = self.events

        def damaged(event):
            return replace(event, snapshot=replace(event.snapshot, calibration=bytes(12)))

        stale = simulated_after(RUN + 1)[0]
        for fault in ("duplicate", "early", "permuted", "stale first", "partial"):
            with self.subTest(fault=fault):
                bench = Rehearsal()
                bench.begin(RUN, before, unloaded=lambda: True)
                if fault == "duplicate":
                    bench.observe(independent)
                saved = bench.checkpoint
                with self.assertRaises(ValueError):
                    if fault == "duplicate":
                        bench.observe(damaged(independent))
                    elif fault == "early":
                        bench.observe(damaged(cold))
                    elif fault == "permuted":
                        bench.complete((off, damaged(independent), cold, receive))
                    elif fault == "stale first":
                        bench.complete((stale, off, damaged(cold), receive))
                    else:
                        bench.complete((independent, off, damaged(cold)))
                self.assertIs(bench.checkpoint, saved)
                bench = bench.reopen(saved)
                with self.assertRaisesRegex(ValueError, "fresh independent"):
                    bench.observe(self.events[len(saved.events)])
                self.assertEqual(bench.collect_recheck(simulated_after), RUN + 1)

    def test_clean_duplicates_and_unrelated_reports_do_not_force_a_recheck(self):
        bench = Rehearsal()
        bench.begin(RUN, self.events[0], unloaded=lambda: True)
        bench.observe(self.events[1])
        stale = simulated_after(RUN + 1)[0]
        for event in (self.events[1], self.events[3], replace(stale, snapshot=None)):
            with self.assertRaises(ValueError):
                bench.observe(event)
        for event in self.events[2:]:
            bench.observe(event)
        self.assertEqual(bench.checkpoint.events, self.events)

    def test_late_collector_cannot_consume_a_new_reservation(self):
        witness = Mock(return_value=True)
        bench = Rehearsal()
        bench.begin(RUN, self.events[0], unloaded=witness)
        bench = bench.inventory.takeover()
        old = bench.reserve_recheck()
        with self.assertRaises(ValueError):
            bench.finish_recheck(old, None)
        current = bench.reserve_recheck()
        witness.reset_mock()
        witness.return_value = False
        with self.assertRaisesRegex(ValueError, "expired"):
            bench.finish_recheck(old, simulated_after(old))
        witness.assert_not_called()
        witness.return_value = True
        bench.finish_recheck(current, simulated_after(current))
        witness.assert_called_once_with()

    def test_detach_callback_cannot_complete_the_trial_recursively(self):
        bench = Rehearsal()
        nested = False

        def witness():
            nonlocal nested
            if not nested:
                nested = True
                with self.assertRaisesRegex(ValueError, "in progress"):
                    bench.complete(self.events[1:])
            return True

        bench.begin(RUN, self.events[0], unloaded=witness)
        bench.observe(self.events[1])
        self.assertEqual(bench.checkpoint.events, self.events[:2])
        for event in self.events[2:]:
            bench.observe(event)
        self.assertEqual(bench.checkpoint.events, self.events)

    def test_surviving_inventory_retires_every_lost_observer_and_receipt(self):
        for phase in range(4):
            bench = Rehearsal()
            bench.begin(RUN, self.events[0], unloaded=lambda: True)
            inventory = bench.inventory
            for duplicate in (copy.copy, copy.deepcopy, pickle.dumps):
                with self.assertRaises(TypeError):
                    duplicate(inventory)
            for event in self.events[1 : phase + 1]:
                bench.observe(event)
            saved = bench.checkpoint
            second = inventory.takeover()
            self.assertEqual(second.checkpoint.events, self.events[:1])
            with self.assertRaises(ValueError):
                bench.reopen(saved)
            with self.assertRaises(ValueError):
                bench.observe(self.events[phase + 1])
            with self.assertRaises(ValueError):
                second.complete(self.events[1:])
            lost = second.reserve_recheck()
            third = inventory.takeover()
            for old in (bench, second, third):
                with self.assertRaises(ValueError):
                    old.finish_recheck(lost, simulated_after(lost))
            with self.assertRaises(ValueError):
                second.reserve_recheck()
            fresh = third.reserve_recheck()
            self.assertEqual(fresh, lost + 1)
            third.finish_recheck(fresh, simulated_after(fresh))
            with self.assertRaises(ValueError):
                inventory.takeover()
            with self.assertRaises(ValueError):
                third.begin(fresh, simulated_return(fresh)[0])
            third.begin(fresh + 1, simulated_return(fresh + 1)[0])

    def test_detach_witness_is_checked_again_when_confirming_evidence(self):
        bench = Rehearsal()
        detached = False
        bench.begin(RUN, self.events[0], unloaded=lambda: detached)
        replacement = bench.inventory.takeover()
        for status in (False, None, 1):
            detached = status
            with self.assertRaises(ValueError):
                replacement.reserve_recheck()
        detached = True
        epoch = replacement.reserve_recheck()
        detached = False
        with self.assertRaises(ValueError):
            replacement.finish_recheck(epoch, simulated_after(epoch))
        detached = True
        with self.assertRaises(ValueError):
            replacement.finish_recheck(epoch, simulated_after(epoch))
        new = replacement.reserve_recheck()
        self.assertEqual(new, epoch + 1)
        replacement.finish_recheck(new, simulated_after(new))

    def test_completed_inventory_cannot_take_over_a_different_guest(self):
        bench = Rehearsal()
        with self.assertRaises(ValueError):
            bench.begin(RUN, self.events[0], unloaded=True)
        bench.begin(RUN, self.events[0], unloaded=lambda: True)
        previous = bench.inventory
        bench.complete(self.events[1:])
        bench.begin(RUN + 1, simulated_return(RUN + 1)[0], unloaded=lambda: True)
        with self.assertRaises(ValueError):
            previous.takeover()
        with self.assertRaises(ValueError):
            bench.reserve_recheck()

    def test_observer_cannot_be_forked_or_serialized(self):
        bench = Rehearsal()
        bench.begin(RUN, self.events[0])
        for duplicate in (copy.copy, copy.deepcopy, pickle.dumps):
            with self.assertRaises(TypeError):
                duplicate(bench)
        resumed = bench.reopen(replace(bench.checkpoint))
        resumed.complete(self.events[1:])

    def test_interrupted_operator_resumes_only_at_its_last_checkpoint(self):
        bench = Rehearsal()
        new = simulated_return(RUN + 1)
        for i, event in enumerate(self.events):
            if i == 0:
                bench.begin(RUN, event)
            else:
                bench.observe(event)
            old, saved = bench, bench.checkpoint
            self.assertEqual(saved.events, self.events[: i + 1])
            bench = old.reopen(replace(saved))
            with self.assertRaises(ValueError):
                old.reopen(saved)
            with self.assertRaises(ValueError):
                old.observe(event)
            with self.assertRaises(ValueError):
                bench.reopen(saved)
            with self.assertRaises(ValueError):
                bench.observe(event)
            if i < 4:
                with self.assertRaises(ValueError):
                    bench.begin(RUN + 1, new[0])
                with self.assertRaises(ValueError):
                    bench.observe(new[i + 1])
            if i:
                with self.assertRaises(ValueError):
                    bench.complete(self.events[1:])
        with self.assertRaises(ValueError):
            bench.begin(RUN, self.events[0])
        bench.begin(RUN + 1, new[0])
        bench.complete(new[1:])

    def test_wrong_checkpoint_never_advances_an_offline_return(self):
        bench, foreign = Rehearsal(), Rehearsal()
        for coordinator in (bench, foreign):
            coordinator.begin(RUN, self.events[0])
        old = bench.checkpoint
        bench.observe(self.events[1])
        foreign.observe(self.events[1])
        good = bench.checkpoint
        before, independent = good.events
        for bad in (
            None,
            old,
            foreign.checkpoint,
            replace(good, run_id=True),
            replace(good, events=(before, replace(independent, usb=0))),
            replace(good, events=(replace(before, running=False), independent)),
            replace(good, events=(before, self.events[2])),
            replace(good, events=(independent, before)),
            replace(good, events=iter(good.events)),
            replace(good, events=good.events * 3),
        ):
            with self.assertRaises(ValueError):
                bench.reopen(bad)
            self.assertIs(bench.checkpoint, good)
        for missing in self.events[3:]:
            with self.assertRaises(ValueError):
                bench.observe(missing)
        bench = bench.reopen(good)
        for event in self.events[2:]:
            bench.observe(event)

    def test_old_reads_and_offline_power_events_cannot_be_relabelled(self):
        other = simulated_return(RUN + 1)
        for i in range(5):
            renamed = replace(other[i], run_id=RUN)
            with self.assertRaises(ValueError):
                verify_return(RUN, (*self.events[:i], renamed, *self.events[i + 1 :]))
            self.reject(i, receipt=float(self.events[i].receipt))
            if i != 2:
                self.reject(i, snapshot=other[i].snapshot)
        baseline, offline = self.events[0].snapshot, self.events[1].snapshot
        self.reject(1, snapshot=baseline)
        self.reject(1, snapshot=replace(baseline, receipt=offline.receipt))
        self.reject(1, snapshot=replace(offline, receipt=float(offline.receipt)))
        self.reject(4, snapshot=self.events[3].snapshot)

    def test_retagging_the_headers_cannot_hide_stale_sample_payloads(self):
        new = self.events[-1].samples
        for old in (self.events[0].samples, simulated_return(RUN + 1)[-1].samples):
            self.reject(4, samples=new[:12] + old[12:8192] + new[8192:8204] + old[8204:])
            self.reject(4, samples=new[:1024] + old[1024:1040] + new[1040:])

    def test_lost_observer_needs_independent_original_inventory(self):
        before = self.events[0]
        for old in (None, self.events[1], simulated_return(2)[0], replace(before, samples=b"")):
            with self.assertRaises(ValueError):
                RecoveryHold(RUN, trusted_before=old, trusted_high_water=RUN)
        for invalid in (None, True, 1.0, 0, 1 << 32):
            with self.assertRaises(ValueError):
                RecoveryHold(RUN, trusted_before=before, trusted_high_water=invalid)
        with self.assertRaises(ValueError):
            RecoveryHold(2, trusted_before=simulated_return(2)[0], trusted_high_water=1)
        hold = RecoveryHold(RUN, trusted_before=before, trusted_high_water=0xFFFFFFFE)
        for duplicate in (copy.copy, copy.deepcopy, pickle.dumps):
            with self.assertRaises(TypeError):
                duplicate(hold)
        self.assertEqual(hold.reserve(), 0xFFFFFFFF)
        with self.assertRaises(ValueError):
            hold.finish(0xFFFFFFFF, None)
        with self.assertRaises(ValueError):
            hold.reserve()  # never wrap to an old ID
        self.assertTrue(hold.pending)

    def test_only_a_whole_fresh_return_can_resolve_an_observer_loss(self):
        hold = RecoveryHold(RUN, trusted_before=self.events[0], trusted_high_water=45)
        previous = simulated_after(45)
        epoch = hold.reserve()
        self.assertEqual(epoch, 46)
        with self.assertRaises(ValueError):
            hold.reserve()
        for corrupt in (
            lambda rows: rows[:-1],
            lambda rows: rows * 2,
            iter,
            lambda rows: previous,
            lambda rows: (rows[0], previous[1], *rows[2:]),
            lambda rows: (replace(rows[0], snapshot=previous[0].snapshot), *rows[1:]),
            lambda rows: (*rows[:-1], replace(rows[-1], samples=previous[-1].samples)),
            lambda rows: (rows[1], rows[0], *rows[2:]),
        ):
            current = simulated_after(epoch)
            with self.assertRaises(ValueError):
                hold.finish(epoch, corrupt(current))
            with self.assertRaises(ValueError):
                hold.finish(epoch, current)  # even valid late evidence cannot reuse an ID
            self.assertTrue(hold.pending)
            epoch = hold.reserve()
        hold.finish(epoch, simulated_after(epoch))
        self.assertFalse(hold.pending)
        with self.assertRaises(ValueError):
            hold.finish(epoch, simulated_after(epoch))
        with self.assertRaises(ValueError):
            hold.reserve()

    def test_each_readback_is_pinned_to_the_spare(self):
        for i in (0, 1, 3, 4):
            saved = self.events[i].snapshot
            self.reject(i, snapshot=None)
            for f in fields(m.Identity):
                other = replace(saved.identity, **{f.name: "different"})
                self.reject(i, snapshot=replace(saved, identity=other))
            for sector in (saved.sector[:-1], saved.sector + b"x", bytearray(saved.sector)):
                self.reject(i, snapshot=replace(saved, sector=sector))
            for pos in range(12):
                changed = bytearray(saved.calibration)
                changed[pos] ^= 1
                self.reject(i, snapshot=replace(saved, calibration=bytes(changed)))
            self.reject(i, snapshot=replace(saved, calibration=bytearray(saved.calibration)))

    def test_matching_corrupt_sectors_still_fail_the_pin(self):
        for pos in range(m.PAGE - 1, m.SECTOR, m.PAGE):
            data = bytearray(m.IMAGES[m.STOCK])
            data[pos] ^= 1
            bad = replace(self.events[0].snapshot, sector=bytes(data))
            events = tuple(replace(e, snapshot=bad) if e.snapshot else e for e in self.events)
            with self.assertRaises(ValueError):
                verify_return(RUN, events)

    def test_reception_requires_two_fresh_in_order_blocks(self):
        samples = self.events[-1].samples
        self.assertEqual(len(samples), 2 * 4096 * 2)
        self.reject(0, samples=b"")
        for stale in (
            b"",
            self.events[0].samples,
            simulated_return(RUN + 1)[-1].samples,
            samples[:-1],
            bytes(len(samples)),
            bytearray(samples),
            samples[:8192] * 2,
            samples[8192:] + samples[:8192],
        ):
            self.reject(4, samples=stale)


if __name__ == "__main__":
    unittest.main()
