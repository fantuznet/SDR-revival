# SPDX-License-Identifier: GPL-3.0-or-later
"""Cold vector entry from empty emulator banks. No ROM, peripherals or receiver."""

import sys
from pathlib import Path
from unittest.mock import patch

import check_profile
from check_handoff import Handoff, reject
from check_ram import M0, M4, MASK
from check_reset import RECORD, PendingDetach, Trial, reset_images, words
from return_check import Rehearsal, simulated_after
from unicorn import UC_ERR_FETCH_PROT, UC_HOOK_CODE, UC_PROT_EXEC, Uc, UcError
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PRIMASK,
    UC_ARM_REG_R0,
    UC_ARM_REG_R12,
    UC_ARM_REG_SP,
)


def evidence(run):
    # Five simulated isolation observations and two readiness indications.
    # These inputs are supplied by the test, never inferred from RAM.
    return words(run, run ^ MASK, 31, 25000000, 3) + bytes(48), check_profile.profile(run)


class Entry(Handoff):
    """Install the two shared fixtures under the same one-shot handoff as both images."""

    def __init__(self, trial, inputs):
        super().__init__(trial)
        self.phase = "blank"
        self.inputs = inputs

    def stage(self, reports):
        self.begin("blank")
        for core in self.cores:
            if any(flags & UC_PROT_EXEC for _, _, flags in core.u.mem_regions()):
                raise ValueError("premature execution permission")
            if any(core.u.mem_read(core.base, 0x3000)) or any(core.u.mem_read(0, 4096)):
                raise ValueError("unexpected prior image")
        if (
            type(self.inputs) is not tuple
            or len(self.inputs) != 2
            or any(type(data) is not bytes for data in self.inputs)
            or self.inputs != evidence(self.trial.run)
        ):
            raise ValueError("missing or stale startup evidence")
        # Reject dirty confirmation fields before writing either shared
        # region. Verify both views, including the bank that did not write.
        record, profile = self.inputs
        regions = ((check_profile.ADDRESS, profile), (RECORD, record))
        for address, data in regions:
            self.read_both(address, b"\x55" * len(data))
        for address, data in regions:
            for block in (bytes(b ^ 255 for b in data), data):
                self.trial.require_live()
                self.trial.u.mem_write(address, block)
                self.read_both(address, block)
        self.phase = "empty"
        super().stage(reports)

    def check_record(self, m4, m0):
        super().check_record(m4, m0)
        for address, size in ((RECORD, 68), (check_profile.ADDRESS, 83)):
            self.read_both(address, self.trial.u.mem_read(address, size))

    def read_both(self, address, data):
        for core in self.cores:
            if core.u.mem_read(address, len(data)) != data:
                raise ValueError("dirty or incomplete boot inputs")


def observed_reset(core, poison, log):
    # Deliberately leave the entry registers and previous stack pointer
    # unusable. Only the shadow vector supplies MSP and the Thumb target.
    registers = (*range(UC_ARM_REG_R0, UC_ARM_REG_R12 + 1), UC_ARM_REG_LR)
    for reg in registers:
        core.u.reg_write(reg, poison)
    core.u.reg_write(UC_ARM_REG_SP, 0x20000000)
    core.u.reg_write(UC_ARM_REG_PRIMASK, poison & 1)

    def first(u, pc, _size, _data):
        assert pc == core.names["lab_reset"]
        assert u.mem_read(0, 8) == words(u.reg_read(UC_ARM_REG_SP), pc | 1)
        assert all(u.reg_read(reg) == poison for reg in registers)
        log.append(core.base)

    reset = core.names["lab_reset"]
    core.u.hook_add(UC_HOOK_CODE, first, begin=reset, end=reset)


def interrupted_setup(images, bench, run, fail_at, lose_ack):
    # Stop after the first mapping on either core, before it returns to
    # the trial constructor. Keep raw references for independent inspection.
    guests = []
    allocate, remove = Uc.mem_map, Uc.mem_unmap

    def interrupted(u, address, *args):
        allocate(u, address, *args)
        if address in (M4, M0):
            guests.append(u)
            if address == fail_at:
                raise InterruptedError("incomplete CPU setup")

    def unmap(u, *args):
        remove(u, *args)
        if lose_ack:
            raise InterruptedError("lost detach acknowledgement")

    with patch.object(Uc, "mem_map", interrupted), patch.object(Uc, "mem_unmap", unmap):
        try:
            Trial(images, bench, run)
        except PendingDetach as exc:
            assert lose_ack
            reject(bench.complete, simulated_after(run))
            retry = exc.retry_detach
        except InterruptedError:
            assert not lose_ack
        else:
            raise AssertionError("setup interruption missed")
    assert len(guests) == (1 if fail_at == M4 else 2)
    assert all(not flags & UC_PROT_EXEC for u in guests for _, _, flags in u.mem_regions())
    if lose_ack:
        retry()
    assert all(not list(u.mem_regions()) for u in guests)
    bench.complete(simulated_after(run))


def short_write(pair, address, write_number):
    write = pair.trial.u.mem_write
    seen = 0

    def omit_last(addr, data):
        nonlocal seen
        if addr == address:
            seen += 1
            if seen == write_number:
                data = data[:-1]
        write(addr, data)

    with patch.object(pair.trial.u, "mem_write", omit_last):
        reject(pair.load)
    assert seen == write_number
    assert pair.trial.unloaded() and not any(c.initialized for c in pair.cores)
    pair.trial.cold_return()


def refused_before_write(pair):
    before = tuple(bank.raw for bank in pair.trial.shared)
    reject(pair.load)
    assert pair.trial.unloaded() and not any(c.initialized for c in pair.cores)
    assert tuple(bank.raw for bank in pair.trial.shared) == before
    pair.trial.cold_return()


def exercise(images):
    bench = Rehearsal()
    run = 8000
    for base in (M4, M0):
        for lose_ack in (False, True):
            interrupted_setup(images, bench, run, base, lose_ack)
            run += 1

    def fresh():
        nonlocal run
        trial = Trial(images, bench, run, preinstall=False)
        pair = Entry(trial, evidence(run))
        run += 1
        return pair

    # Try to fetch through the emulated CPU, independently of our guards.
    pair = fresh()
    for core in pair.cores:
        try:
            core.u.emu_start(core.names["lab_reset"] | 1, core.stop, count=1)
        except UcError as exc:
            assert exc.errno == UC_ERR_FETCH_PROT
        else:
            raise AssertionError("premature reset")
    pair.trial.cold_return()

    for address in (check_profile.ADDRESS, RECORD):
        for write_number in (1, 2):
            short_write(fresh(), address, write_number)

    # Drop each required observation in turn. Bad evidence must leave
    # both shared regions untouched, even when the code image is correct.
    for offset, bit in [(8, b) for b in range(5)] + [(16, 0), (16, 1)]:
        pair = fresh()
        record, profile = pair.inputs
        changed = bytearray(record)
        changed[offset] ^= 1 << bit
        pair.inputs = (bytes(changed), profile)
        refused_before_write(pair)
    pair = fresh()
    pair.inputs = evidence(pair.trial.run - 1)
    refused_before_write(pair)
    pair = fresh()
    pair.trial.u.mem_write(RECORD + 40, words(pair.trial.run - 1))
    refused_before_write(pair)

    for packed in (0, 1):
        pair = fresh()
        log = []
        for core in pair.cores:
            observed_reset(core, (0x55555555, 0xAAAAAAAA)[packed], log)
        pair.load()
        assert log == [M4, M0]
        pair.trial.stage_frame(packed)
        assert pair.trial.m0.call("finish", 0, 0)
        pair.trial.m0.invoke(pair.trial.m0.vector(24))
        assert pair.trial.u.mem_read(RECORD + 40, 8) == words(pair.trial.run, 1)
        pair.trial.cold_return()


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/check_entry.py ARM_SOURCE (assertions required)")
    exercise(reset_images(Path(sys.argv[1]).resolve()))
    print("32 KiB cold entry from blank banks, interrupted setup and startup evidence passed.")
