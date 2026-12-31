# SPDX-License-Identifier: GPL-3.0-or-later
"""Independent clock-loss policy drill. No physical watchdog, reset or clock switch."""

import copy
import sys
from pathlib import Path
from struct import unpack
from unittest.mock import patch

from check_entry import Entry, evidence
from check_handoff import reject
from check_ram import M4, MASK, PIPE, Core
from check_reset import ANSWERED, ARMED, FAILED, READY, RECORD, Trial, execute, reset_images, words
from check_stream import complete
from return_check import Rehearsal, simulated_after

# Synthetic observer ticks, unrelated to CPU cycles or seconds.
LIMIT = 4


class Watch:
    """Assume an independent supervisor survives when neither guest can run."""

    def __init__(self, trial):
        trial.require_live()
        if trial.watched:
            raise ValueError("this run already has a supervisor")
        self.trial = trial
        self.inventory = trial.bench.inventory
        trial.watched = True
        self.age = self.delivered = 0
        self.replacement = self.reason = None
        self.spent = False
        self.streaming = False

    def __reduce_ex__(self, protocol):
        raise TypeError("a fallback permit cannot be copied")

    def tick(self):
        if self.replacement is not None:
            raise ValueError("trial expired")
        self.trial.require_live()
        # Read only at event boundaries. Just staging a block, a duplicate
        # receipt or an IRQ awaiting service cannot refresh the deadline.
        u, run = self.trial.u, self.trial.run
        published, count, running, epoch, ready, armed, primed = unpack("<7I", u.mem_read(PIPE, 28))
        # Several transfers may retire between ticks. Reject duplicates,
        # backwards jumps and ambiguous half-range movement across wrap.
        advance = (count - self.delivered) & MASK
        ticket = self.trial.ticket
        if (
            0 < advance < 1 << 31
            and ((published - count) & MASK) <= 4
            and running == 1
            and epoch == ready == armed == primed != 0
            and u.mem_read(PIPE + 92, 4) == words(0)
            and u.mem_read(RECORD, 48)
            == words(
                run, run ^ MASK, 31, 25000000, 3, ARMED, ANSWERED, run, ticket, ticket, run, count
            )
        ):
            self.streaming = True
            self.delivered = count
            self.age = 0
            return
        self.age += 1
        if self.age == LIMIT:
            # Retained outside the guests. A timeout alone cannot diagnose
            # external clock loss or tell whether hardware reset occurred.
            self.reason = self.record()
            self.replacement = self.inventory.takeover()

    def record(self):
        phase = b"DATA" if self.streaming else b"BOOT"
        return phase + words(self.trial.run, self.delivered)

    def internal_attempt(self, images, readback, *, clock_loss, ready):
        if self.replacement is None or self.spent:
            raise ValueError("no fallback available")
        self.spent = True
        if clock_loss is not True or type(self.reason) is not bytes or self.reason != self.record():
            raise ValueError("missing independent cause or retained reason")
        epoch = self.replacement.collect_recheck(readback)
        # Exercise a new load from empty banks on recovery. The negative
        # control below isolates a failed clock *after* staging using the
        # reset fixture's preinstalled image and readiness inputs.
        fresh = Trial(images, self.replacement, epoch + 1, preinstall=ready is not True)
        try:
            return self.start_internal(fresh, ready)
        except BaseException:
            fresh.abort()
            raise

    @staticmethod
    def start_internal(fresh, ready):
        if ready is not True:
            # USB ready, internal input unavailable. Run the actual bounded
            # reset loop on M4. Keep M0 parked and never schedule a retry.
            fresh.u.mem_write(READY, words(2))
            execute(fresh.m4, M4)
            fresh.expect(FAILED, 0)
            assert not fresh.m0.initialized
            fresh.cold_return()
            return None
        Entry(fresh, evidence(fresh.run)).load()
        # Exercise the extracted M4 selection helper separately. Model
        # ignoring CLKIN on the decision read only, even if it returned.
        # A +1000 ppb fixture correction distinguishes the two paths.
        assert fresh.m4.call("clock", 1 | 16, 1000) == 25_000_025
        return fresh


def expire(images, run, packed):
    trial = Trial(images, Rehearsal(), run, preinstall=False)
    watch = Watch(trial)
    pair = Entry(trial, evidence(run))
    if packed is None:
        pair.stage(pair.parts)
        pair.offer()  # no M0 response before the clock stalls
    else:
        pair.load()
        # Model external selection in the helper. The guest SRAM profile
        # stays internal-only and the scheduler models loss of both CPUs.
        assert trial.m4.call("clock", 1, 1000) == 25_000_000
        trial.stage_frame(packed)
        for _ in range(LIMIT - 1):
            watch.tick()
        complete(trial, 0)
        watch.tick()
        assert watch.age == 0 and watch.delivered == 1
        trial.capture(3, packed, 2)
        assert trial.m0.call("poll")
        assert trial.m0.call("finish", 0, 1)  # pending IRQ, no retirement
    # The guests get no more instructions. The independent tick must
    # expire without calling either progress handler or changing readiness.
    saved = tuple(bank.raw for bank in trial.shared)
    for _ in range(LIMIT - 1):
        watch.tick()
        assert watch.replacement is None
    watch.tick()
    assert watch.reason == (b"BOOT" if packed is None else b"DATA") + words(
        run, int(packed is not None)
    )
    reject(watch.tick)
    reject(watch.replacement.reserve_recheck)
    for core in pair.cores:
        reject(core.call, "progress")
        reject(core.vector, 1)
    trial.unload()
    assert tuple(bank.raw for bank in trial.shared) == saved
    return watch


def progress_checks(images):
    run = 8200
    trial = Trial(images, Rehearsal(), run, preinstall=False)
    watch = Watch(trial)
    reject(Watch, trial)
    Entry(trial, evidence(run)).load()
    trial.stage_frame(0)
    complete(trial, 0)
    # Five completions between two independent observations. Sampling a
    # busy stream less frequently must not look like a dead oscillator.
    for i in range(1, 5):
        trial.capture(i + 2, 0, i + 1)
        assert trial.m0.call("poll")
        complete(trial, i)
    watch.tick()
    assert watch.age == 0 and watch.delivered == 5
    watch.tick()
    assert watch.age == 1
    trial.capture(7, 0, 6)
    assert trial.m0.call("poll")
    complete(trial, 5)
    # Corrupt each observation separately with a real fresh receipt present.
    for address in (RECORD, RECORD + 4, READY, PIPE + 8, PIPE + 20, PIPE + 92):
        saved = trial.u.mem_read(address, 4)
        trial.u.mem_write(address, words(1 if address == PIPE + 92 else 0))
        watch.age = 0
        watch.tick()
        assert watch.age == 1 and watch.delivered == 5
        trial.u.mem_write(address, bytes(saved))
    watch.tick()
    assert watch.age == 0 and watch.delivered == 6
    # Synthetic counter boundaries. Fully consistent stale counts are
    # still stale, and zero is a valid new count at rollover.
    for stale in (5, 6 + (1 << 31)):
        trial.u.mem_write(PIPE, words(stale, stale))
        trial.u.mem_write(RECORD + 44, words(stale))
        watch.tick()
        assert watch.delivered == 6
    watch.delivered = MASK
    trial.u.mem_write(PIPE, words(0, 0))
    trial.u.mem_write(RECORD + 44, words(0))
    watch.tick()
    assert watch.age == watch.delivered == 0 and watch.record() == b"DATA" + words(run, 0)
    trial.cold_return()


def interrupted_fallback(images):
    watch = expire(images, 8300, 0)
    for duplicate in (copy.copy, copy.deepcopy):
        try:
            duplicate(watch)
        except TypeError:
            pass
        else:
            raise AssertionError("copied the one-shot permit")

    def interrupt(_epoch):
        raise InterruptedError("reader lost")

    try:
        watch.internal_attempt(images, interrupt, clock_loss=True, ready=True)
    except InterruptedError:
        pass
    else:
        raise AssertionError("lost stock evidence accepted")
    reject_retry(watch, images)
    reject(watch.replacement.finish_recheck, 8301, simulated_after(8301))
    assert watch.replacement.collect_recheck(simulated_after) == 8302

    watch = expire(images, 8400, 1)
    original = Core.call
    guests = []

    def fail_clock(core, name, *args):
        if name == "clock":
            guests.append(core)
            raise InterruptedError("confirmation lost")
        return original(core, name, *args)

    with patch.object(Core, "call", fail_clock):
        try:
            watch.internal_attempt(images, simulated_after, clock_loss=True, ready=True)
        except InterruptedError:
            pass
        else:
            raise AssertionError("clock check skipped")
    assert len(guests) == 1 and not list(guests[0].u.mem_regions())
    reject(guests[0].call, "progress")
    reject_retry(watch, images)
    # Only a detached pair can accept this fresh independent check.
    assert watch.replacement.inventory.takeover().collect_recheck(simulated_after) == 8403


def exercise(images):
    progress_checks(images)
    interrupted_fallback(images)
    for i, packed in enumerate((None, 0, 1)):
        watch = expire(images, 8000 + 4 * i, packed)
        fresh = watch.internal_attempt(images, simulated_after, clock_loss=True, ready=True)
        assert fresh.run == watch.trial.run + 2
        fresh.stage_frame(packed or 0)
        complete(fresh, 0)
        assert fresh.u.mem_read(RECORD + 40, 8) == words(fresh.run, 1)
        fresh.cold_return()
        reject_retry(watch, images)

    for i, fault in enumerate(("missing", "stale", "unknown", "readback", "internal")):
        watch = expire(images, 8100 + 4 * i, 1)
        if fault == "missing":
            watch.reason = None
        if fault == "stale":
            watch.reason = b"DATA" + words(watch.trial.run - 1, 1)

        def readback(epoch, stale=fault == "readback"):
            return simulated_after(epoch - 1 if stale else epoch)

        if fault == "internal":
            assert watch.internal_attempt(images, readback, clock_loss=True, ready=False) is None
        else:
            try:
                watch.internal_attempt(images, readback, clock_loss=fault != "unknown", ready=True)
            except ValueError:
                pass
            else:
                raise AssertionError("unjustified fallback")
        reject_retry(watch, images)
    print("32 KiB: three single recoveries, five holds and two interrupted fallbacks passed.")


def reject_retry(watch, images):
    reject(lambda: watch.internal_attempt(images, simulated_after, clock_loss=True, ready=True))


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/check_watchdog.py ARM_SOURCE (assertions required)")
    exercise(reset_images(Path(sys.argv[1]).resolve()))
