# SPDX-License-Identifier: GPL-3.0-or-later
"""Lose the synthetic observer and the owner of its recovery inventory.

The test parent independently remembers the unresolved run, latest reservation
and acknowledgement. Local files cannot establish freshness on their own.
Process death says nothing about power loss or storage durability.
"""

import multiprocessing
import os
import sys
import unittest
from pathlib import Path
from struct import Struct
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_return_process as drill

ACK = Struct("<II")
RUN = 412


def read_frame(path):
    with path.open("rb") as source:
        return source.read(drill.MAX_FRAME + 1)


def reopen(root, run, highest, ack):
    if type(ack) is not bytes or len(ack) != ACK.size or ACK.unpack(ack) != (run, highest):
        raise ValueError("missing or superseded reservation acknowledgement")
    if (root / "pending.tmp").exists():
        raise ValueError("unfinished inventory update")
    # The frame's request number carries the highest reserved observation ID.
    before = drill.decode(run, highest, read_frame(root / "pending"))
    hold = drill.RecoveryHold(run, trusted_before=before, trusted_high_water=highest)
    return hold, before


def save(root, before, epoch, cut, pipe):
    def stop(stage):
        if stage == cut:
            os._exit(drill.CRASH)

    frame = drill.encode(epoch, before)
    staging = root / "pending.tmp"
    with staging.open("xb") as target:
        half = len(frame) // 2
        target.write(frame[:half])
        target.flush()
        stop("half")
        target.write(frame[half:])
        target.flush()
        os.fsync(target.fileno())
        stop("synced")
    staging.replace(root / "pending")
    stop("renamed")
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    stop("unacknowledged")
    pipe.send_bytes(ACK.pack(before.run_id, epoch))
    stop("acknowledged")


def lose_inventory(root, run, highest, ack, cut, pipe):
    hold, before = reopen(root, run, highest, ack)
    save(root, before, hold.reserve(), cut, pipe)


@unittest.skipUnless(sys.platform == "linux", "Linux inventory process-loss drill")
class Inventory(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "pending"
        self.original = drill.encode(RUN, drill.simulated_return(RUN)[0])
        self.path.write_bytes(self.original)
        self.highest = RUN
        self.ack = ACK.pack(RUN, RUN)

    def restart(self):
        return reopen(self.root, RUN, self.highest, self.ack)

    def crash(self, cut):
        ctx = multiprocessing.get_context("spawn")
        reader, writer = ctx.Pipe(duplex=False)
        with reader, writer:
            args = (self.root, RUN, self.highest, self.ack, cut, writer)
            # Spend the next ID before handing control to the child.
            self.highest += 1
            self.ack = None
            child = ctx.Process(target=lose_inventory, args=args)
            child.start()
            writer.close()
            try:
                child.join(5)
                self.assertEqual(child.exitcode, drill.CRASH)
                if cut == "acknowledged":
                    self.ack = reader.recv_bytes(ACK.size)
                    self.assertEqual(self.ack, ACK.pack(RUN, self.highest))
                with self.assertRaises(EOFError):
                    reader.recv_bytes(ACK.size)
            finally:
                if child.is_alive():
                    child.kill()
                    child.join(5)
                child.close()

    def test_lost_inventory_before_acknowledgement(self):
        for cut in ("half", "synced", "renamed", "unacknowledged"):
            with self.subTest(cut=cut):
                previous = self.ack
                self.crash(cut)
                with self.assertRaises(ValueError):
                    self.restart()
                # An older but internally consistent acknowledgement must
                # reject both staged files and a newer visible replacement.
                with self.assertRaises(ValueError):
                    reopen(self.root, RUN, RUN, previous)
                staged = self.root / "pending.tmp"
                if cut in ("half", "synced"):
                    self.assertEqual(read_frame(self.path), self.original)
                    self.assertEqual(
                        staged.stat().st_size,
                        drill.MAX_FRAME // 2 if cut == "half" else drill.MAX_FRAME,
                    )
                    staged.unlink()
                else:
                    self.assertFalse(staged.exists())
                    self.assertEqual(
                        read_frame(self.path),
                        drill.encode(self.highest, drill.simulated_return(RUN)[0]),
                    )
                with self.assertRaises(ValueError):
                    reopen(self.root, RUN, self.highest, previous)
                self.path.write_bytes(self.original)
                self.highest = RUN
                self.ack = previous

    def test_independent_receipt_cannot_replace_the_baseline_or_accept_rollback(self):
        self.crash("acknowledged")
        current = read_frame(self.path)
        for receipt in (None, self.ack[:-1], ACK.pack(RUN + 1, self.highest), ACK.pack(RUN, RUN)):
            with self.assertRaises(ValueError):
                reopen(self.root, RUN, self.highest, receipt)
        self.path.unlink()
        with self.assertRaises(FileNotFoundError):
            self.restart()
        for damaged in (
            self.original,
            current[:-1],
            current + b"!",
            current[:-1] + bytes([current[-1] ^ 1]),
            drill.encode(self.highest, drill.simulated_return(RUN - 1)[0]),
        ):
            self.path.write_bytes(damaged)
            with self.assertRaises(ValueError):
                self.restart()

    def test_late_complete_batch_after_observer_and_inventory_losses(self):
        worker = drill.ReturnProcess()
        self.assertEqual(worker.isolated("lose", RUN, 3), (drill.CRASH, b""))
        self.crash("acknowledged")
        lost = self.highest
        code, late = worker.isolated("recover", lost, drill.CLEAN)
        self.assertEqual((code, len(late)), (0, drill.RETURN.size))
        self.crash("acknowledged")
        hold, _ = self.restart()
        self.ack = None  # Retire the receipt before requesting any fresh observations.
        self.highest = hold.reserve()
        self.assertEqual(self.highest, lost + 2)
        with self.assertRaises(ValueError):
            drill.accept_replacement(hold, lost, code, late)
        with self.assertRaises(ValueError):
            drill.accept_replacement(hold, self.highest, code, late)
        self.assertTrue(hold.pending)
        with self.assertRaises(ValueError):
            self.restart()

        # A clean replacement may still deliver part of the old batch.
        # Keep every current request and phase header. Substitute only the
        # independent reader's receipt or the second block of received samples.
        block = (drill.MAX_FRAME - drill.READBACK) // 2
        for start, end in (
            (drill.HEADER.size - 8, drill.HEADER.size),
            (drill.RETURN.size - block, drill.RETURN.size),
        ):
            with self.subTest(stale_offset=start):
                self.highest = hold.reserve()
                code, current = worker.isolated("recover", self.highest, drill.CLEAN)
                self.assertEqual((code, len(current)), (0, drill.RETURN.size))
                mixed = current[:start] + late[start:end] + current[end:]
                self.assertNotEqual(mixed, current)
                with self.assertRaises(ValueError):
                    drill.accept_replacement(hold, self.highest, code, mixed)
                # Even the intact delayed result cannot reuse that reservation.
                with self.assertRaises(ValueError):
                    drill.accept_replacement(hold, self.highest, code, current)
                self.assertTrue(hold.pending)

        self.highest = hold.reserve()
        result = worker.isolated("recover", self.highest, drill.CLEAN)
        drill.accept_replacement(hold, self.highest, *result)
        self.assertFalse(hold.pending)


if __name__ == "__main__":
    unittest.main()
