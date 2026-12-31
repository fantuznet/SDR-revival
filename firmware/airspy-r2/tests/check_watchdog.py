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
from unicorn import UC_ERR_READ_PROT, UC_ERR_READ_UNMAPPED, UcError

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
        # A supervisor for the internal-only restart may stop it but cannot
        # grant another restart, even if a new clock failure is reported.
        self.spent = trial.internal_fallback
        self.streaming = False

    def __reduce_ex__(self, protocol):
        raise TypeError("a fallback permit cannot be copied")

    def read(self, address, size):
        """Count an unavailable or incomplete guest observation as a missed tick."""
        try:
            data = self.trial.u.mem_read(address, size)
        except (TimeoutError, InterruptedError):
            return None
        except UcError as exc:
            if exc.errno not in (UC_ERR_READ_UNMAPPED, UC_ERR_READ_PROT):
                raise
            return None
        if type(data) not in (bytearray, bytes) or len(data) != size:
            return None
        return data

    def retirement(self):
        # Read only at event boundaries. Just staging a block, a duplicate
        # receipt or an IRQ awaiting service cannot refresh the deadline.
        run = self.trial.run
        header = self.read(PIPE, 28)
        if header is None:
            return None
        published, count, running, epoch, ready, armed, primed = unpack("<7I", header)
        # Several transfers may retire between ticks. Reject duplicates,
        # backwards jumps and ambiguous half-range movement across wrap.
        advance = (count - self.delivered) & MASK
        ticket = self.trial.ticket
        if (
            0 < advance < 1 << 31
            and ((published - count) & MASK) <= 4
            and running == 1
            and epoch == ready == armed == primed != 0
            and self.read(PIPE + 92, 4) == words(0)
            and self.read(RECORD, 48)
            == words(
                run, run ^ MASK, 31, 25000000, 3, ARMED, ANSWERED, run, ticket, ticket, run, count
            )
        ):
            return count
        return None

    def tick(self):
        self.trial.require_live()
        count = self.retirement()
        self.trial.require_live()
        if count is not None:
            self.streaming = True
            self.delivered = count
            self.age = 0
            return
        self.age += 1
        if self.age >= LIMIT:
            # Fence both guests before changing observers. A lost takeover
            # acknowledgement on either side requires independent recovery.
            self.trial.stopping = True
            self.trial.bench.require_recheck()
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
        fresh = Trial(
            images,
            self.replacement,
            epoch + 1,
            preinstall=ready is not True,
            internal_fallback=True,
        )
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
    handshake = (RECORD, RECORD + 4, READY, RECORD + 32, RECORD + 44)
    for address in (*handshake, PIPE + 8, PIPE + 20, PIPE + 92):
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


def observation_failures(images):
    trial = Trial(images, Rehearsal(), 8500, preinstall=False)
    watch = Watch(trial)
    Entry(trial, evidence(trial.run)).load()
    trial.stage_frame(0)
    complete(trial, 0)
    # A fresh completion may arrive just as the observation path fails.
    read = trial.u.mem_read
    for age, fault in enumerate((TimeoutError(), UcError(UC_ERR_READ_UNMAPPED), b""), 1):
        with patch.object(trial.u, "mem_read", side_effect=[fault]):
            watch.tick()
        assert watch.age == age and not watch.streaming
    watch.tick()
    assert watch.age == 0 and watch.delivered == 1
    trial.capture(3, 0, 2)
    assert trial.m0.call("poll")
    complete(trial, 1)
    for age, fault in enumerate((None, "x" * 28, InterruptedError()), 1):
        with patch.object(trial.u, "mem_read", side_effect=[fault]):
            watch.tick()
        assert watch.age == age and watch.delivered == 1
    watch.tick()
    assert watch.age == 0 and watch.delivered == 2
    trial.capture(4, 0, 3)
    assert trial.m0.call("poll")
    complete(trial, 2)
    with patch.object(trial.u, "mem_read", side_effect=RuntimeError("unexpected fault")):
        try:
            watch.tick()
        except RuntimeError:
            pass
        else:
            raise AssertionError("unexpected fault hidden")

    def lost_receipt(address, size):
        if address == RECORD:
            raise UcError(UC_ERR_READ_PROT)
        return read(address, size)

    with patch.object(trial.u, "mem_read", side_effect=lost_receipt):
        for _ in range(LIMIT):
            watch.tick()
    assert watch.reason == b"DATA" + words(trial.run, 2)
    reject(watch.tick)
    trial.unload()
    assert watch.replacement.collect_recheck(simulated_after) == trial.run + 1


def interrupted_expiry(images, *, after):
    trial = Trial(images, Rehearsal(), 8600 + 4 * after, preinstall=False)
    watch = Watch(trial)
    Entry(trial, evidence(trial.run)).load()
    trial.stage_frame(1)
    takeover = watch.inventory.takeover

    def interrupt():
        if after:
            takeover()
        raise InterruptedError("takeover acknowledgement lost")

    for _ in range(LIMIT - 1):
        watch.tick()
    with patch.object(watch.inventory, "takeover", interrupt):
        try:
            watch.tick()
        except InterruptedError:
            pass
        else:
            raise AssertionError("missing takeover failure")
    assert watch.reason == b"BOOT" + words(trial.run, 0)
    # The failed handoff cannot renew the deadline or allow a late delivery.
    reject(watch.tick)
    reject(trial.m0.call, "finish", 0, 0)
    reject(trial.m4.call, "progress")
    trial.unload()
    reject(trial.bench.complete, simulated_after(trial.run))
    reject_retry(watch, images)
    manual = watch.inventory.takeover()
    assert manual.collect_recheck(simulated_after) == trial.run + 1
    reject_retry(watch, images)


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
    observation_failures(images)
    interrupted_expiry(images, after=False)
    interrupted_expiry(images, after=True)
    interrupted_fallback(images)
    for i, packed in enumerate((None, 0, 1)):
        watch = expire(images, 8000 + 4 * i, packed)
        fresh = watch.internal_attempt(images, simulated_after, clock_loss=True, ready=True)
        assert fresh.run == watch.trial.run + 2
        fresh.stage_frame(packed or 0)
        complete(fresh, 0)
        assert fresh.u.mem_read(RECORD + 40, 8) == words(fresh.run, 1)
        if packed is None:
            fresh.cold_return()
        else:
            # A new supervisor can still stop the internal-only fallback.
            # Lose readiness alongside an otherwise valid fresh receipt.
            follow = Watch(fresh)
            expected = b"BOOT" + words(fresh.run, 0)
            if packed:
                follow.tick()
                assert follow.delivered == 1
                expected = b"DATA" + words(fresh.run, 1)
                fresh.capture(3, packed, 2)
                assert fresh.m0.call("poll")
                complete(fresh, 1)
            fresh.u.mem_write(READY, words(2))
            for _ in range(LIMIT):
                follow.tick()
            assert follow.reason == expected
            fresh.u.mem_write(READY, words(3))
            reject(follow.tick)
            fresh.unload()
            reject_retry(follow, images)
            assert follow.replacement.collect_recheck(simulated_after) == fresh.run + 1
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
    print(
        "32 KiB: three single recoveries, five holds, read failures and four interruptions passed."
    )


def reject_retry(watch, images):
    reject(lambda: watch.internal_attempt(images, simulated_after, clock_loss=True, ready=True))


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/check_watchdog.py ARM_SOURCE (assertions required)")
    exercise(reset_images(Path(sys.argv[1]).resolve()))
