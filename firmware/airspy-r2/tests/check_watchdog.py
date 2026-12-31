# SPDX-License-Identifier: GPL-3.0-or-later
"""Independent clock-loss policy drill. No physical watchdog, reset or clock switch."""

import sys
from pathlib import Path

from check_entry import Entry, evidence
from check_handoff import reject
from check_ram import M4, PIPE
from check_reset import ANSWERED, ARMED, FAILED, READY, RECORD, Trial, execute, reset_images, words
from check_stream import complete
from return_check import Rehearsal, simulated_after

# Synthetic observer ticks, unrelated to CPU cycles or seconds.
LIMIT = 4


class Watch:
    """Assume an independent supervisor survives when neither guest can run."""

    def __init__(self, trial):
        self.trial = trial
        self.inventory = trial.bench.inventory
        self.age = self.delivered = 0
        self.replacement = self.reason = None
        self.spent = False

    def tick(self):
        if self.replacement is not None:
            raise ValueError("trial expired")
        # Read only at event boundaries. Just staging a block, a duplicate
        # receipt or an IRQ awaiting service cannot refresh the deadline.
        u, run = self.trial.u, self.trial.run
        count = self.delivered + 1
        if (
            u.mem_read(RECORD + 20, 8) == words(ARMED, ANSWERED)
            and u.mem_read(RECORD + 40, 8) == words(run, count)
            and u.mem_read(PIPE + 4, 4) == words(count)
        ):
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
        phase = b"DATA" if self.delivered else b"BOOT"
        return phase + words(self.trial.run, self.delivered)

    def internal_attempt(self, images, readback, *, clock_loss, ready):
        if self.replacement is None or self.spent:
            raise ValueError("no fallback available")
        self.spent = True
        if clock_loss is not True or type(self.reason) is not bytes or self.reason != self.record():
            raise ValueError("missing independent cause or retained reason")
        epoch = self.replacement.reserve_recheck()
        self.replacement.finish_recheck(epoch, readback(epoch))
        # Exercise a new load from empty banks on recovery. The negative
        # control below isolates a failed clock *after* staging using the
        # reset fixture's preinstalled image and readiness inputs.
        fresh = Trial(images, self.replacement, epoch + 1, preinstall=ready is not True)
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


def exercise(images):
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
    print("32 KiB: three simulated stalls recovered once, five held. No hardware reset tested.")


def reject_retry(watch, images):
    reject(lambda: watch.internal_attempt(images, simulated_after, clock_loss=True, ready=True))


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/check_watchdog.py ARM_SOURCE (assertions required)")
    exercise(reset_images(Path(sys.argv[1]).resolve()))
