# SPDX-License-Identifier: GPL-3.0-or-later
"""Interrupt a synthetic two-bank SRAM preload. No transport, ROM or device."""

import sys
import tempfile
from itertools import product
from pathlib import Path

import check_profile
from check_ram import M0, M4, MASK, RX, clock_source, link
from check_reset import ACCEPTED, ANSWERED, ARMED, OFFERED, RECORD, Trial, execute, words
from check_shadow import Shadow
from return_check import Rehearsal, simulated_return
from unicorn import UC_HOOK_MEM_WRITE, UC_PROT_EXEC, UC_PROT_READ
from unicorn.arm_const import UC_ARM_REG_PC

# Arbitrary test granularity. Each validated ELF has at most 0x2c00 bytes
# of text (including vectors) and a separate initializer of at most 512.
CHUNK = 256
MAX_PARTS = 2 * (0x2C00 + 512) // CHUNK


class Handoff:
    """One attempt across two emulated CPUs. Old SRAM may already look right."""

    def __init__(self, trial):
        trial.require_live()
        if trial.preload or trial.m4.initialized or trial.m0.initialized:
            raise ValueError("a used trial cannot start another load")
        trial.preload = True
        self.trial = trial
        self.cores = (trial.m4, trial.m0)
        try:
            self._prepare()
        except BaseException:
            trial.unload()
            raise

    def _prepare(self):
        trial = self.trial
        trial.require_live()
        self.shadows = tuple(Shadow(core, trial.run) for core in self.cores)
        parts = []
        for core in self.cores:
            core.u.mem_protect(core.base, 0x3000, UC_PROT_READ)
            for start, span in ((core.base, core.code), (core.names["data_seed"], core.seed)):
                for i in range(0, len(span), CHUNK):
                    parts.append((trial.run, core.base, start + i, span[i : i + CHUNK]))
        assert len(parts) <= MAX_PARTS
        self.parts = tuple(parts)
        self.phase = "empty"

    def begin(self, expected):
        # A rejected attempt cannot be resumed from the middle.
        previous, self.phase = self.phase, "closed"
        if previous != expected:
            raise ValueError("out-of-order or repeated handoff step")
        self.trial.require_live()

    def stage(self, reports):
        self.begin("empty")
        self.check_record(0, 0)
        # Only the expected, bounded addresses and bytes reach the emulator.
        # strict also rejects a missing suffix or an extra report.
        for expected, report in zip(self.parts, reports, strict=True):
            self.trial.require_live()
            if (
                type(report) is not tuple
                or len(report) != 4
                or any(type(n) is not int for n in report[:3])
                or type(report[3]) is not bytes
                or report != expected
            ):
                raise ValueError("missing, stale or changed part")
            _, bank, address, data = report
            core = self.trial.m4 if bank == M4 else self.trial.m0
            # Every byte must change even if a prior run left the exact
            # expected image behind. Only the two private lab images are
            # touched, never the mailbox, payload, stack or retained state.
            for block in (bytes(value ^ 255 for value in data), data):
                self.trial.require_live()
                core.u.mem_write(address, block)
                if core.u.mem_read(address, len(block)) != block:
                    raise ValueError("incomplete SRAM copy")
        self.trial.require_live()
        self.phase = "staged"

    def check_record(self, m4, m0):
        self.trial.require_live()
        # A retained profile and boot record can agree with each other but
        # refer to a different run than the coordinator authorised.
        u, run = self.trial.u, self.trial.run
        profile = check_profile.profile(run)
        if (
            u.mem_read(RECORD, 68)
            != words(run, run ^ MASK, 31, 25000000, 3, m4, m0, run if m0 else 0) + bytes(36)
            or u.mem_read(check_profile.ADDRESS, len(profile)) != profile
        ):
            raise ValueError("wrong run, dirty handoff or stale profile")

    def verify(self, m4=0, m0=0):
        self.check_record(m4, m0)
        for core in self.cores:
            # Check both live aliases, images, initializers and stack guards
            # before either absolute SRAM mapping becomes executable.
            core.vector(1)
            if (
                core.u.mem_read(core.sp & ~4095, 128) != b"\xa5" * 128
                or core.u.mem_read(core.sp, 32) != b"\xa5" * 32
            ):
                raise ValueError("stack guard changed")

    def _step(self, core, action):
        try:
            core.u.mem_protect(core.base, 0x3000, RX)
            action(0)
        finally:
            try:
                core.u.mem_protect(core.base, 0x3000, UC_PROT_READ)
            except BaseException:
                self.trial.unload()
                raise

    def offer(self):
        self.begin("staged")
        self.verify()
        self._step(self.trial.m4, self.trial.offer)
        self.phase = "offered"

    def accept(self):
        self.begin("offered")
        self.verify(OFFERED)
        self._step(self.trial.m0, self.trial.accept)
        self.verify(OFFERED, ACCEPTED)
        try:
            for core in self.cores:
                core.u.mem_protect(core.base, 0x3000, RX)
            self.verify(OFFERED, ACCEPTED)
        except BaseException:
            # A failed second grant cannot leave the first guest runnable.
            self.trial.unload()
            raise

    def load(self):
        """One full simulated load, including the final live handshake."""
        try:
            self.stage(self.parts)
            self.offer()
            self.accept()
            execute(self.trial.m4, None, "confirm")
            execute(self.trial.m0, None)
            execute(self.trial.m4, None)
            self.trial.expect(ARMED, ANSWERED)
        except BaseException:
            self.trial.unload()
            raise


def reject(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError(f"unexpected success: {fn.__name__}")


def parked(pair, offered=False):
    for core in pair.cores:
        if offered and core.base == M4:
            assert core.u.reg_read(UC_ARM_REG_PC) == core.names["lab_wait"]
            pair.trial.expect(OFFERED, 0)
            pair.trial.inactive()
        else:
            assert not core.initialized and not core.u.reg_read(UC_ARM_REG_PC)
        assert all(not flags & UC_PROT_EXEC for _, _, flags in core.u.mem_regions())


def replace_observer(pair, during_accept):
    trial = pair.trial
    saved = trial.bench.checkpoint

    def replace():
        trial.bench = trial.bench.reopen(saved)
        assert trial.bench.checkpoint.events == saved.events

    if during_accept:
        pair.stage(pair.parts)
        pair.offer()

        def interrupt(_u, _op, _address, _size, value, _data):
            if value == ACCEPTED:
                replace()

        # The last acknowledgement is valid but the coordinator that
        # authorised this load no longer owns the pre-trial observation.
        u, address = trial.m0.u, RECORD + 24
        hook = u.hook_add(UC_HOOK_MEM_WRITE, interrupt, begin=address, end=address)
        try:
            reject(pair.accept)
        finally:
            u.hook_del(hook)
        trial.expect(OFFERED, ACCEPTED)
        trial.inactive()
        for core, stop in zip(pair.cores, ("lab_wait", "lab_answer"), strict=True):
            assert core.u.reg_read(UC_ARM_REG_PC) == core.names[stop]
            assert all(not flags & UC_PROT_EXEC for _, _, flags in core.u.mem_regions())
    else:
        # Leave one byte visibly stale so a late copy cannot go unnoticed.
        _, _, address, data = pair.parts[-1]
        stale = bytes([data[0] ^ 1])
        trial.m0.u.mem_write(address, stale)

        def interrupted():
            yield from pair.parts[:-1]
            replace()
            yield pair.parts[-1]

        reject(pair.stage, interrupted())
        assert trial.m0.u.mem_read(address, 1) == stale
        parked(pair)

    reject(pair.stage, pair.parts)
    reject(pair.offer)
    reject(pair.accept)
    reject(trial.bench.reopen, saved)
    reject(trial.bench.begin, trial.ticket, simulated_return(trial.ticket)[0])
    trial.cold_return()
    reject(Handoff, trial)
    return trial.bench


def exercise(images):
    bench = Rehearsal()
    run = 1

    def fresh():
        nonlocal run
        pair = Handoff(Trial(images, bench, run))
        run += 1
        parked(pair)
        return pair

    for during_accept in (False, True):
        bench = replace_observer(fresh(), during_accept)

    # Model the hardest case for readback: every omitted byte is already
    # correct. Cut before each part, including both initializers.
    pair = fresh()
    count = len(pair.parts)
    for cut in range(count):
        if cut:
            pair = fresh()
        trial = pair.trial
        before = tuple(bank.raw for bank in trial.shared)
        reject(pair.stage, pair.parts[:cut])
        for core in pair.cores:
            core.vector(1)  # comparing bytes alone would let this through
        reject(pair.offer)
        reject(pair.accept)
        reject(pair.stage, pair.parts)
        parked(pair)
        assert tuple(bank.raw for bank in trial.shared) == before
        reject(bench.begin, run, simulated_return(run)[0])
        trial.cold_return()

    for issue in ("old", "duplicate", "missing", "swapped", "short", "extra"):
        pair = fresh()
        reports = list(pair.parts)
        ident, bank, address, data = reports[-1]
        if issue == "old":
            reports[-1] = (ident - 1, bank, address, data)
        elif issue == "duplicate":
            reports[-1] = reports[-2]
        elif issue == "missing":
            del reports[1]
        elif issue == "swapped":
            reports[0], reports[1] = reports[1], reports[0]
        elif issue == "short":
            reports[-1] = (ident, bank, address, data[:-1])
        else:
            reports.append(reports[-1])
        reject(pair.stage, reports)
        reject(pair.offer)
        parked(pair)
        pair.trial.cold_return()

    for premature in (True, False):
        pair = fresh()
        pair.stage(pair.parts)
        if premature:
            reject(pair.accept)
        else:
            reject(pair.stage, pair.parts)
        reject(pair.offer)
        parked(pair)
        pair.trial.cold_return()

    for offered in (False, True):
        pair = fresh()
        pair.stage(pair.parts)
        if offered:
            pair.offer()
        old = pair.trial.run - 1
        pair.trial.u.mem_write(RECORD, words(old, old ^ MASK))
        pair.trial.u.mem_write(check_profile.ADDRESS, check_profile.profile(old))
        reject(pair.accept if offered else pair.offer)
        parked(pair, offered)
        pair.trial.cold_return()

        for index, field in product(
            (0, 1), ("vector", "instruction", "initializer", "stack-low", "stack-high")
        ):
            pair = fresh()
            pair.stage(pair.parts)
            if offered:
                pair.offer()
            core = pair.cores[index]
            location = {
                "vector": core.base,
                "instruction": core.names["code_begin"],
                "initializer": core.names["data_seed"],
                "stack-low": core.sp & ~4095,
                "stack-high": core.sp,
            }[field]
            original = bytes(core.u.mem_read(location, 1))
            core.u.mem_write(location, bytes([original[0] ^ 1]))
            release = pair.accept if offered else pair.offer
            reject(release)
            core.u.mem_write(location, original)
            reject(release)
            parked(pair, offered)
            pair.trial.cold_return()

    # The ordinary reset test must also check the peer image before M4
    # starts, even without a shadow mapping or preload coordinator.
    trial = Trial(images, bench, run)
    run += 1
    trial.m0.u.mem_write(trial.m0.names["data_seed"], bytes([trial.m0.seed[0] ^ 1]))
    reject(trial.offer)
    assert not trial.m4.initialized and not trial.m4.u.reg_read(UC_ARM_REG_PC)
    trial.cold_return()

    for packed in (0, 1):
        pair = fresh()
        # Starting with deliberately wrong bytes proves the copies matter.
        for core in pair.cores:
            core.u.mem_write(core.base, b"\x55" * 0x3000)
        pair.load()
        reject(Handoff, pair.trial)
        reject(pair.accept)
        trial = pair.trial
        trial.stage_frame(packed)
        assert trial.m0.call("finish", 0)
        trial.m0.invoke(trial.m0.vector(24))
        assert trial.m4.call("progress") and trial.m0.call("progress")
        reject(bench.complete, simulated_return(trial.run)[1:])
        trial.cold_return()
        assert trial.unloaded()
        for core in pair.cores:
            reject(core.call, "progress")
            reject(core.vector, 1)
            reject(execute, core, None)
    print(f"32 KiB handoff: {count} preload cuts, malformed reports, bank faults and RX passed.")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/check_handoff.py ARM_SOURCE (assertions required)")
    root = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "clock.inc").write_text(clock_source((root / "common/airspy_core.c").read_text()))
        exercise({base: link(work, root, base, 4, reset=True) for base in (M4, M0)})
