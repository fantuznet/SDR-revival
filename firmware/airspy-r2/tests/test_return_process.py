# SPDX-License-Identifier: GPL-3.0-or-later
"""An external witness survives collector death during a synthetic power cycle.

Only the collector dies. Its parent keeps the one trusted checkpoint. No real
device, disk record, power interruption or independent reader is involved.
"""

import os
import select
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from struct import Struct

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import maintenance as m
from return_check import PHASES, Observation, Readback, Rehearsal, simulated_return

# One fixed-size header followed by at most one readback and two sample blocks.
# The parent knows the run and the one collection request still outstanding.
HEADER = Struct("<4sIIBBBBBQQ")
READERS = (None, "usb", "external")
IDENTITY = b"\0".join(s.encode("ascii") for s in vars(m.BENCH).values())
MAX_FRAME = HEADER.size + len(IDENTITY) + m.SECTOR + 12 + 2 * 4096 * 2
CRASH = 86


def encode(request, event):
    snap = event.snapshot
    frame = HEADER.pack(
        b"SR2A",
        request,
        event.run_id,
        PHASES.index(event.phase),
        event.powered,
        event.usb,
        255 if event.running is None else event.running,
        READERS.index(snap.reader) if snap else 0,
        event.receipt,
        snap.receipt if snap else 0,
    )
    if snap:
        identity = b"\0".join(s.encode("ascii") for s in vars(snap.identity).values())
        frame += identity + snap.sector + snap.calibration
    return frame + event.samples


def submit(witness, run, request, frame):
    if type(frame) is not bytes or not HEADER.size <= len(frame) <= MAX_FRAME:
        raise ValueError("missing, short or oversized observation")
    magic, ident, trial, phase, power, usb, image, source, receipt, read_id = HEADER.unpack_from(
        frame
    )
    if magic != b"SR2A" or ident != request or trial != run or phase >= len(PHASES):
        raise ValueError("wrong request, run or phase")
    if power > 1 or usb > 1 or source >= len(READERS) or (not source and read_id):
        raise ValueError("invalid observation flags")
    data = frame[HEADER.size :]
    snap = None
    if source:
        if not data.startswith(IDENTITY):
            raise ValueError("unexpected simulated receiver")
        data = data[len(IDENTITY) :]
        sector, data = data[: m.SECTOR], data[m.SECTOR :]
        snap = Readback(m.BENCH, sector, data[:12], READERS[source], read_id)
        data = data[12:]
    running = None if image == 255 else image
    event = Observation(run, PHASES[phase], bool(power), bool(usb), running, receipt, snap, data)
    if phase == 0:
        witness.begin(run, event)
    else:
        witness.observe(event)


def collector(run, phase, request, cut):
    frame = encode(request, simulated_return(run)[phase])
    if cut == "before":
        os._exit(CRASH)
    if cut == "half":
        sys.stdout.buffer.write(frame[: len(frame) // 2])
        sys.stdout.buffer.flush()
        os._exit(CRASH)
    sys.stdout.buffer.write(frame)
    sys.stdout.buffer.flush()
    os.close(sys.stdout.fileno())
    # Stop here until the parent has committed the observation. It may kill
    # us before the acknowledgement can arrive.
    os._exit(CRASH if sys.stdin.buffer.read(1) == b"Y" else 1)


def read_one(pipe, until):
    data = bytearray()
    while len(data) <= MAX_FRAME:
        remaining = until - time.monotonic()
        if remaining <= 0 or not select.select([pipe], [], [], remaining)[0]:
            raise TimeoutError("collector did not finish")
        chunk = os.read(pipe.fileno(), MAX_FRAME + 1 - len(data))
        if not chunk:
            return bytes(data)
        data.extend(chunk)
    raise ValueError("collector exceeded the report budget")


@unittest.skipUnless(sys.platform == "linux", "Linux process-loss drill")
class ReturnProcess(unittest.TestCase):
    def collect(self, witness, run, phase, request, cut):
        command = [
            sys.executable,
            "-I",
            "-B",
            __file__,
            "collect",
            str(run),
            str(phase),
            str(request),
            cut,
        ]
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as worker:
            try:
                until = time.monotonic() + 5
                frame = read_one(worker.stdout, until)
                expected = CRASH
                if cut in ("before", "half"):
                    saved = witness.checkpoint
                    with self.assertRaises(ValueError):
                        submit(witness, run, request, frame)
                    self.assertIs(witness.checkpoint, saved)
                else:
                    submit(witness, run, request, frame)
                    if cut == "committed":
                        worker.kill()
                        expected = -signal.SIGKILL
                    else:
                        worker.stdin.write(b"Y")
                        worker.stdin.flush()
                self.assertEqual(worker.wait(timeout=max(0, until - time.monotonic())), expected)
            finally:
                if worker.poll() is None:
                    worker.kill()
                    worker.wait(timeout=5)

    def test_expired_collector_deadline(self):
        reader, writer = os.pipe()
        with (
            os.fdopen(reader, "rb") as stream,
            os.fdopen(writer, "wb"),
            self.assertRaises(TimeoutError),
        ):
            read_one(stream, time.monotonic())

    def test_process_cuts_at_every_observation(self):
        request = 0
        for run, cuts in ((17, ("before", "half", "committed")), (18, ("confirmed",))):
            witness = Rehearsal()
            events = simulated_return(run)
            for phase, event in enumerate(events):
                for cut in cuts:
                    with self.subTest(phase=event.phase, cut=cut):
                        request += 1
                        self.collect(witness, run, phase, request, cut)
                        saved = witness.checkpoint
                        if saved:
                            witness = witness.reopen(saved)
                self.assertEqual(witness.checkpoint.events, events[: phase + 1])
                with self.assertRaises(ValueError):
                    submit(witness, run, request, encode(request, event))
                if phase < len(events) - 1:
                    with self.assertRaises(ValueError):
                        witness.begin(run + 1, simulated_return(run + 1)[0])
            witness.begin(run + 1, simulated_return(run + 1)[0])

    def test_corrupt_or_replayed_external_read_cannot_move_the_checkpoint(self):
        witness = Rehearsal()
        before, independent, *_ = simulated_return(17)
        witness.begin(17, before)
        saved = witness.checkpoint
        good = encode(2, independent)
        for frame in (
            good[:-1],
            good + b"x",
            good[:-1] + bytes([good[-1] ^ 1]),
            bytes(MAX_FRAME + 1),
            encode(1, independent),
            encode(2, simulated_return(18)[1]),
            good[: HEADER.size] + b"?" + good[HEADER.size + 1 :],
            good[:-13] + bytes([good[-13] ^ 1]) + good[-12:],
        ):
            with self.assertRaises(ValueError):
                submit(witness, 17, 2, frame)
            self.assertIs(witness.checkpoint, saved)
        submit(witness, 17, 2, good)


if __name__ == "__main__":
    if sys.argv[1:2] == ["collect"]:
        collector(*map(int, sys.argv[2:5]), sys.argv[5])
    unittest.main()
