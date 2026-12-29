# SPDX-License-Identifier: GPL-3.0-or-later
"""Lose the collector or the whole observer during a synthetic power cycle.

The test parent models an independent inventory in the second drill. No real
device, disk record, power interruption or independent reader is involved.
"""

import contextlib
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
from return_check import (
    PHASES,
    Observation,
    Readback,
    RecoveryHold,
    Rehearsal,
    simulated_after,
    simulated_return,
)

# One fixed-size header followed by at most one readback and two sample blocks.
# The parent knows the run and the one collection request still outstanding.
HEADER = Struct("<4sIIBBBBBQQ")
READERS = (None, "usb", "external")
IDENTITY = b"\0".join(s.encode("ascii") for s in vars(m.BENCH).values())
READBACK = HEADER.size + len(IDENTITY) + m.SECTOR + 12
MAX_FRAME = READBACK + 2 * 4096 * 2
# Independent read, power off, cold boot and fresh samples.
RETURN = Struct(f"<{READBACK}s{HEADER.size}s{READBACK}s{MAX_FRAME}s")
CRASH = 86
CLEAN, SHORT, BAD_HEADER, BAD_SAMPLE, OVERSIZE = -1, -2, -3, -4, -5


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


def decode(run, request, frame):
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
    return Observation(run, PHASES[phase], bool(power), bool(usb), running, receipt, snap, data)


def submit(witness, run, request, frame):
    event = decode(run, request, frame)
    if event.phase == "before":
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


def lose_observer(run, cut):
    # This process is the only owner of the original checkpoint.
    observer = Rehearsal()
    before, *after = simulated_return(run)
    observer.begin(run, before)
    for event in after[:cut]:
        observer.observe(event)
    os._exit(CRASH)


def reacquire(epoch, cut):
    # A clean interpreter receives only the new observation ID and cut point.
    for i, event in enumerate(simulated_after(epoch), 1):
        if cut == i - 1:
            os._exit(CRASH)
        frame = encode(i, event)
        if i == 4:
            if cut == SHORT:
                frame = frame[:-1]
            elif cut == OVERSIZE:
                frame += b"!"
            elif cut == BAD_HEADER:
                frame = b"?" + frame[1:]
            elif cut == BAD_SAMPLE:
                frame = frame[:-1] + bytes([frame[-1] ^ 1])
        sys.stdout.buffer.write(frame)
        sys.stdout.buffer.flush()
    if cut == 4:
        os._exit(CRASH)  # all bytes visible, no clean completion


def accept_replacement(hold, epoch, code, raw):
    # Never keep a reservation open for a later report after a failed decode.
    reports = None
    if type(code) is int and code == 0 and type(raw) is bytes and len(raw) == RETURN.size:
        # On any decoder error finish(None) rejects the entire collection.
        with contextlib.suppress(ValueError):
            reports = tuple(
                decode(epoch, i, frame) for i, frame in enumerate(RETURN.unpack(raw), 1)
            )
    hold.finish(epoch, reports)


def read_one(pipe, until, limit=MAX_FRAME):
    data = bytearray()
    while len(data) <= limit:
        remaining = until - time.monotonic()
        if remaining <= 0 or not select.select([pipe], [], [], remaining)[0]:
            raise TimeoutError("collector did not finish")
        chunk = os.read(pipe.fileno(), limit + 1 - len(data))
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

    def isolated(self, action, run, cut, *, timeout=5):
        command = [sys.executable, "-I", "-B", __file__, action, str(run), str(cut)]
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as child:
            try:
                until = time.monotonic() + timeout
                raw = read_one(child.stdout, until, RETURN.size)
                code = child.wait(timeout=max(0, until - time.monotonic()))
                return code, raw
            except (TimeoutError, subprocess.TimeoutExpired, ValueError):
                # Discard partial output. The same acceptance path must consume
                # this attempt's ID and reject a later replay after cleanup.
                return None, b""
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)

    def test_lose_observer_then_lose_the_first_replacement(self):
        for cut in range(len(PHASES)):
            with self.subTest(lost_after=PHASES[cut]):
                # Only the pre-trial baseline and a trusted ID ceiling survive.
                run = 100 + cut * 10
                hold = RecoveryHold(
                    run, trusted_before=simulated_return(run)[0], trusted_high_water=run
                )
                self.assertEqual(self.isolated("lose", run, cut), (CRASH, b""))
                lost = hold.reserve()
                code, raw = self.isolated("recover", lost, cut)
                self.assertEqual(code, CRASH)
                # Even the last cut produces a valid, complete batch.
                expected = simulated_after(lost)[:cut]
                self.assertEqual(raw, b"".join(encode(i, e) for i, e in enumerate(expected, 1)))
                with self.assertRaises(ValueError):
                    accept_replacement(hold, lost, code, raw)
                self.assertTrue(hold.pending)
                fresh = hold.reserve()
                with self.assertRaises(ValueError):
                    hold.finish(lost, simulated_after(lost))
                code, raw = self.isolated("recover", fresh, CLEAN)
                self.assertEqual((code, len(raw)), (0, RETURN.size))
                accept_replacement(hold, fresh, code, raw)
                self.assertFalse(hold.pending)

    def test_clean_exit_with_bad_evidence_still_spends_the_id(self):
        hold = RecoveryHold(200, trusted_before=simulated_return(200)[0], trusted_high_water=200)
        for fault in (SHORT, BAD_HEADER, BAD_SAMPLE):
            with self.subTest(fault=fault):
                epoch = hold.reserve()
                code, raw = self.isolated("recover", epoch, fault)
                self.assertEqual(code, 0)
                self.assertEqual(len(raw), RETURN.size - int(fault == SHORT))
                with self.assertRaises(ValueError):
                    accept_replacement(hold, epoch, code, raw)
                self.assertTrue(hold.pending)
                with self.assertRaises(ValueError):
                    hold.finish(epoch, simulated_after(epoch))

    def test_expired_or_oversized_batch_releases_worker_but_keeps_hold(self):
        hold = RecoveryHold(300, trusted_before=simulated_return(300)[0], trusted_high_water=300)
        for cut, timeout in ((CLEAN, 0), (OVERSIZE, 5)):
            epoch = hold.reserve()
            code, raw = self.isolated("recover", epoch, cut, timeout=timeout)
            self.assertEqual((code, raw), (None, b""))
            with self.assertRaises(ValueError):
                accept_replacement(hold, epoch, code, raw)
            self.assertTrue(hold.pending)
            with self.assertRaises(ValueError):
                hold.finish(epoch, simulated_after(epoch))
        fresh = hold.reserve()
        accept_replacement(hold, fresh, *self.isolated("recover", fresh, CLEAN))
        self.assertFalse(hold.pending)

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
    elif sys.argv[1:2] == ["lose"]:
        lose_observer(*map(int, sys.argv[2:4]))
    elif sys.argv[1:2] == ["recover"]:
        reacquire(*map(int, sys.argv[2:4]))
    else:
        unittest.main()
