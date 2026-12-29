# SPDX-License-Identifier: GPL-3.0-or-later
"""Linux process-loss drill for #541, using only temporary synthetic fixtures.

The parent models an independent witness of the latest intended record.
File checksums alone cannot establish freshness. A visible rename after
process death says nothing about durable storage after a power cut.
"""

import json
import multiprocessing
import os
import sys
import unittest
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from struct import Struct
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import maintenance as m

ENTRY = Struct("<4sQBBBb32s")
CUTS = ("half", "synced", "renamed", "committed")
CRASH = 86


def identity(board):
    return json.dumps(asdict(board), sort_keys=True).encode("ascii")


def read(path, size):
    with path.open("rb") as f:
        data = f.read(size + 1)
    if len(data) != size:
        raise ValueError("wrong fixture size")
    return data


def save(root, record, cut=None):
    backup = record.backup
    stock = backup.sector + backup.calibration + identity(backup.identity)
    entry = ENTRY.pack(
        b"SIM1",
        record.attempts,
        record.highest,
        record.pending,
        record.awaiting_usb,
        -1 if record.verified_boot is None else record.verified_boot,
        sha256(stock).digest(),
    )

    def checkpoint(name, stage):
        if cut == (name, stage):
            os._exit(CRASH)  # No Python cleanup, flushing or acknowledgement.

    for name, data in (("stock", stock), ("record", entry)):
        path = root / name
        if name == "stock" and path.exists():
            if read(path, len(stock)) != stock:
                raise ValueError("never replace the original backup")
            continue
        scratch = root / (name + ".tmp")
        with scratch.open("xb") as f:
            half = len(data) // 2
            f.write(data[:half])
            f.flush()
            checkpoint(name, "half")
            f.write(data[half:])
            f.flush()
            os.fsync(f.fileno())
            checkpoint(name, "synced")
        scratch.replace(path)
        checkpoint(name, "renamed")
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        checkpoint(name, "committed")


def reopen(root, witness):
    # Refuse ambiguous staging files even if the old pair still matches.
    if (root / "stock.tmp").exists() or (root / "record.tmp").exists():
        raise ValueError("interrupted checkpoint")
    board = identity(m.BENCH)
    end = m.SECTOR + len(m.CALIBRATION)
    stock = read(root / "stock", end + len(board))
    magic, attempts, highest, pending, waiting, boot, digest = ENTRY.unpack(
        read(root / "record", ENTRY.size)
    )
    if magic != b"SIM1" or stock[end:] != board or digest != sha256(stock).digest():
        raise ValueError("inconsistent fixture pair")
    if pending > 1 or waiting > 1:
        raise ValueError("invalid state flags")
    backup = m.Backup(m.BENCH, stock[: m.SECTOR], stock[m.SECTOR : end])
    record = m.RecoveryRecord(
        backup, attempts, highest, bool(pending), bool(waiting), None if boot == -1 else boot
    )
    return witness.reopen(record)  # Compare against the out-of-process journal.


@unittest.skipUnless(sys.platform == "linux", "Linux directory fsync drill")
class Journal(unittest.TestCase):
    def setUp(self):
        self.radio = m.Rehearsal()
        with self.assertRaises(m.Interrupted):
            self.radio.run(m.LAB, m.IMAGES[m.LAB], approve=True, cut=("usb", "erase-half"))

    def crash(self, root, cut):
        writer = multiprocessing.get_context("spawn").Process(
            target=save, args=(root, self.radio.journal, cut)
        )
        writer.start()
        writer.join(5)
        if writer.is_alive():
            writer.kill()
            writer.join(5)
        self.assertEqual(writer.exitcode, CRASH)

    def refused(self, root):
        before = vars(self.radio).copy()
        with self.assertRaises((FileNotFoundError, ValueError)):
            reopen(root, self.radio)
        self.assertEqual(vars(self.radio), before)

    def test_first_pair(self):
        for name in ("stock", "record"):
            for stage in CUTS:
                with self.subTest(name=name, stage=stage), TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    self.crash(root, (name, stage))
                    if name == "record" and stage in ("renamed", "committed"):
                        session = reopen(root, self.radio)
                        self.assertTrue(session.pending and not session.awaiting_usb)
                        self.assertEqual(session.backup, self.radio.backup)
                    else:
                        self.refused(root)

    def test_lost_offline_ack_and_writer_death(self):
        old = self.radio.journal
        with self.assertRaises(m.Interrupted):
            self.radio.run(
                m.STOCK, m.IMAGES[m.STOCK], approve=True, offline=True, cut=("power", "ack")
            )
        for stage in CUTS:
            with self.subTest(stage=stage), TemporaryDirectory() as tmp:
                root = Path(tmp)
                save(root, old)
                backup = (root / "stock").stat()
                previous = read(root / "record", ENTRY.size)
                self.crash(root, ("record", stage))
                current = (root / "stock").stat()
                self.assertEqual(backup.st_ino, current.st_ino)
                self.assertEqual(backup.st_mtime_ns, current.st_mtime_ns)
                if stage in ("half", "synced"):
                    self.assertEqual(read(root / "record", ENTRY.size), previous)
                    self.refused(root)
                    (root / "record.tmp").unlink()
                    self.refused(root)  # Old entry still intact but stale.
                    continue
                session = reopen(root, self.radio)
                with self.assertRaises(ValueError):
                    session.confirm_recovery()
                with self.assertRaises(ValueError):
                    session.run(m.STOCK, m.IMAGES[m.STOCK], approve=True, offline=True)
                session.powered = session.usb = True
                session.running = m.STOCK
                session.confirm_recovery()
                self.assertEqual(session.attempts, 2)
                self.assertFalse(session.pending)
                with self.assertRaises(ValueError):
                    reopen(root, session)  # Same attempt count, older acknowledgement.

    def test_missing_torn_corrupt_or_oversize(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            save(root, self.radio.journal)
            size = m.SECTOR + len(m.CALIBRATION) + len(identity(m.BENCH))
            for name, length in (("stock", size), ("record", ENTRY.size)):
                path = root / name
                data = read(path, length)
                path.unlink()
                self.refused(root)
                half = length // 2
                flipped = data[:half] + bytes([data[half] ^ 1]) + data[half + 1 :]
                for bad in (data[:half], flipped, data + b"x"):
                    path.write_bytes(bad)
                    self.refused(root)
                    if name == "stock":
                        with self.assertRaises(ValueError):
                            save(root, self.radio.journal)
                path.write_bytes(data)
            self.assertEqual(reopen(root, self.radio).journal, self.radio.journal)
            self.radio.journal = None
            self.refused(root)  # A matching local pair cannot establish freshness.


if __name__ == "__main__":
    unittest.main()
