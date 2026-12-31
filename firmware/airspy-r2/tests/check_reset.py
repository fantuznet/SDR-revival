# SPDX-License-Identifier: GPL-3.0-or-later
"""Emulated SRAM vectors and cold return. No ROM, MMIO, device or persistent storage."""

import ctypes
import struct
import sys
import tempfile
from pathlib import Path

import check_profile
from check_ram import (
    ADC,
    BLOCK,
    LLI,
    M0,
    M4,
    MASK,
    PIPE,
    VECTORS,
    Core,
    clock_source,
    link,
    reference,
    tone,
    usb,
)
from return_check import Rehearsal, simulated_return
from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_PROT_EXEC, UC_PROT_READ
from unicorn.arm_const import UC_ARM_REG_PC, UC_ARM_REG_PRIMASK, UC_ARM_REG_SP

RECORD = PIPE + 160
STREAM = RECORD + 48
READY = RECORD + 16
STAGE = usb(4)
ENTERED, OFFERED, ACCEPTED, ARMED, ANSWERED, FAILED = 1, 2, 3, 4, 5, 255


def words(*values):
    return struct.pack(f"<{len(values)}I", *values)


def cpu(base, image, trial, preinstall):
    core = Core(
        base,
        image,
        trial.shared,
        4,
        check_owner=trial.require_live,
        preinstall=preinstall,
        on_create=trial._cores.append,
    )
    u, names = core.u, core.names
    # Unicorn maps whole pages. Restrict guest writes within those pages too.
    allowed = [
        (names["data_begin"], names["data_end"]),
        (names["lab_bss"], names["lab_bss_end"]),
        ((core.sp & ~4095) + 128, core.sp),
    ]
    if base == M4:
        allowed.extend(
            [
                (LLI, LLI + 32),  # Two simulated 16-byte DMA descriptors.
                (PIPE, PIPE + 96),  # M4 clears the entire mailbox on cold start.
                (PIPE + 128, PIPE + 152),
                (STAGE, STAGE + 4 * BLOCK),
                (RECORD + 20, RECORD + 24),
                (RECORD + 32, RECORD + 36),
                (STREAM + 4, STREAM + 8),  # producer frozen
            ]
        )
    else:
        allowed.extend(
            [
                (PIPE + 4, PIPE + 8),  # retired
                (PIPE + 16, PIPE + 20),  # ready_epoch
                (PIPE + 144, PIPE + 152),  # accepted and drained
                (RECORD + 24, RECORD + 32),
                (RECORD + 36, RECORD + 48),
                (STREAM, STREAM + 4),  # pause request
                (STREAM + 8, STREAM + 20),  # grant, complement and confirmation
            ]
        )

    def check_write(_uc, _op, addr, size, _value, _arg):
        assert any(lo <= addr and addr + size <= hi for lo, hi in allowed), hex(addr)

    core.initialized = False

    def check_start(_uc, _addr, _size, _arg):
        # Catch bad initialization before lab_init gets a chance to clear BSS.
        assert u.mem_read(names["data_begin"], len(image[2])) == image[2]
        size = names["lab_bss_end"] - names["lab_bss"]
        assert u.mem_read(names["lab_bss"], size) == bytes(size)
        assert u.reg_read(UC_ARM_REG_PRIMASK) == 1 and not core.initialized
        core.initialized = True

    u.hook_add(UC_HOOK_MEM_WRITE, check_write)
    u.hook_add(UC_HOOK_CODE, check_start, begin=names["lab_init"], end=names["lab_init"])
    return core


def advance(core, base, until, instructions):
    """Set SP only on reset. Subsequent slices keep both cores' CPU state."""
    core.require_live()
    u = core.u
    if base is None:
        pc = u.reg_read(UC_ARM_REG_PC) | 1  # resume M4, preserving registers and stack
    else:
        # Model vector fetch only, without the function-call helper's LR or arguments.
        pc = core.vector(1)
        sp = int.from_bytes(u.mem_read(base, 4), "little")
        assert sp == core.sp
        u.reg_write(UC_ARM_REG_SP, sp)
    stop = core.names["lab_" + until]
    u.emu_start(pc, stop, count=instructions)
    assert (core.sp & ~4095) + 128 <= u.reg_read(UC_ARM_REG_SP) <= core.sp
    return u.reg_read(UC_ARM_REG_PC) == stop


def execute(core, base, until="park"):
    assert advance(core, base, until, 160000), "startup stalled or took an unexpected branch"


class PendingDetach(RuntimeError):
    """Even a partly constructed guest must be detached before a return."""

    def __init__(self, retry_detach):
        super().__init__("incomplete detach after emulator setup failure")
        self.retry_detach = retry_detach


class Trial:
    def __init__(self, images, bench, run, *, preinstall=True, internal_fallback=False):
        self.bench, self.run = bench, run
        self.ticket = (run % MASK) + 1
        self.stopping = False
        self.detached = False
        self.preload = False
        self.watched = False
        self.internal_fallback = internal_fallback
        self._cores = []
        bench.begin(run, simulated_return(run)[0], unloaded=self.unloaded)
        self.baseline = bench.checkpoint
        try:
            self.shared = (
                ctypes.create_string_buffer(4096),
                ctypes.create_string_buffer(4 * BLOCK),
            )
            for bank in self.shared:
                ctypes.memset(ctypes.addressof(bank), 0x55, len(bank))
            self.m4, self.m0 = (cpu(base, images[base], self, preinstall) for base in (M4, M0))
            self.u = self.m4.u
            if preinstall:
                self.u.mem_write(check_profile.ADDRESS, check_profile.profile(run))
                self.u.mem_write(RECORD, words(run, run ^ MASK, 31, 25000000, 3) + bytes(48))
        except BaseException:
            self.abort()
            raise

    def abort(self):
        """A failed startup must not strand a guest that the caller cannot reach."""
        try:
            self.unload()
        except BaseException as err:
            raise PendingDetach(self.unload) from err

    def require_live(self):
        if self.stopping or self.bench.checkpoint is not self.baseline:
            raise ValueError("guest stopped or observer superseded")

    def unloaded(self):
        return self.detached and all(not list(core.u.mem_regions()) for core in self._cores)

    @staticmethod
    def fence(core):
        try:
            for start, end, flags in list(core.u.mem_regions()):
                if flags & UC_PROT_EXEC:
                    core.u.mem_protect(start, end - start + 1, UC_PROT_READ)
        except BaseException:
            # A failed permission change may leave several executable
            # fragments. Remove those pages and keep recovery unconfirmed.
            for start, end, flags in list(core.u.mem_regions()):
                if flags & UC_PROT_EXEC:
                    core.u.mem_unmap(start, end - start + 1)
            raise
        finally:
            core.u.ctl_remove_cache(core.base, core.base + 0x3000)

    def unload(self):
        """Detach the two emulators between events without executing guest cleanup.

        Re-entry after a failed detach may only finish removing mappings.
        Keep the backing bytes intact, including any unretired USB block.
        """
        if self.unloaded():
            return
        self.stopping = True
        self.detached = False
        # Only the registered guests exist if construction stopped early.
        try:
            if self._cores:
                self.fence(self._cores[0])
        finally:
            if len(self._cores) == 2:
                self.fence(self._cores[1])
        for core in self._cores:
            for start, end, _ in list(core.u.mem_regions()):
                core.u.mem_unmap(start, end - start + 1)
        if any(list(core.u.mem_regions()) for core in self._cores):
            raise ValueError("incomplete emulator detach")
        self.detached = True

    def expect(self, m4, m0, *, published=0):
        assert self.u.mem_read(RECORD + 20, 8) == words(m4, m0)
        if m4 == ARMED:
            assert self.u.mem_read(PIPE, 16) == words(published, 0, 1, 1)
        else:
            # The old mailbox may still contain arbitrary data before init.
            assert self.u.mem_read(PIPE + 8, 4) != words(1)

    def offer(self, base=M4):
        # Validate the other bank before M4 can touch the mailbox or staging.
        # execute() checks each bank again at its actual vector fetch.
        self.m0.vector(1)
        execute(self.m4, base, "wait")
        self.expect(OFFERED, 0)
        assert self.m4.initialized
        assert not any(self.shared[1].raw)

    def accept(self, base=M0):
        execute(self.m0, base, "answer")
        self.expect(OFFERED, ACCEPTED)
        assert self.m0.initialized

    def receive(self, packed):
        execute(self.m4, None, "confirm")
        execute(self.m0, None)
        execute(self.m4, None)
        self.check_frame(packed)

    def capture(self, i, packed, published):
        self.require_live()
        # Unique even when the tone's phase repeats. Keep markers within
        # 12 bits per ADC sample so they survive packed and raw transfers.
        prefix = struct.pack("<5H", *self.run.to_bytes(4, "little"), i)
        source = prefix + tone(i * 4096)[len(prefix) :]
        self.u.mem_write(ADC + (i % 2) * BLOCK, source)
        # Stage a terminal count and enter the handler through DMA IRQ2.
        previous = self.u.mem_read(PIPE, 4)
        assert self.m4.call("capture", i % 2, packed)
        assert not self.m4.call("capture", i % 2, packed)
        assert self.u.mem_read(PIPE, 4) == previous
        for _ in range(2):  # a repeated interrupt has no new count
            self.m4.invoke(self.m4.vector(18))
            assert self.u.mem_read(PIPE, 4) == words(published)
        return reference(source, packed)

    def stage_frame(self, packed):
        self.expect(ARMED, ANSWERED)
        assert self.u.mem_read(RECORD + 32, 8) == words(self.ticket, self.ticket)
        assert self.m0.call("ready")
        for i in range(3):
            expected = self.capture(i, packed, int(i == 2))
        assert self.m0.call("poll") == STAGE
        length = len(expected) << 16 | 0x8080
        assert self.m0.call("length") == length
        assert self.u.mem_read(PIPE + 28, 12) == words(1, len(expected), 1)
        desc = self.m0.call("descriptor")
        assert self.m0.u.mem_read(desc, 32) == words(1, length, STAGE, STAGE + 4096, 0, 0, 0, 0)
        assert self.m0.u.mem_read(STAGE, len(expected)) == expected
        return desc

    def check_frame(self, packed):
        self.stage_frame(packed)
        # Keep the descriptor active to test a reset with a live transfer.
        self.reenter(self.m0, M0)
        self.reenter(self.m4, M4)

    def inactive(self):
        assert not any(self.u.mem_read(PIPE, 16))
        assert self.u.mem_read(self.m4.names["dma"] + 16, 4) == words(0)
        assert self.u.mem_read(STAGE, BLOCK) == bytes(BLOCK)

    def reenter(self, core, base):
        # A detected restart can invalidate its status and stop capture.
        # It cannot erase a pending descriptor or give its stage back to DMA.
        frozen = bytearray(self.shared[0].raw)
        offset = RECORD % 4096 + (20 if base == M4 else 24)
        if base == M4 and frozen[offset : offset + 4] == words(ARMED):
            frozen[PIPE % 4096 + 8 : PIPE % 4096 + 12] = words(0)
        frozen[offset : offset + 4] = words(FAILED)
        payload = self.shared[1].raw
        desc = bytes(self.m0.u.mem_read(self.m0.names["slot"] + 64, 32))
        execute(core, base, "trap")
        assert self.shared[0].raw == frozen and self.shared[1].raw == payload
        assert self.m0.u.mem_read(self.m0.names["slot"] + 64, 32) == desc

    def interrupted_return(self):
        self.unload()
        # The coordinator can lose its collector between any two events.
        # Preserve only the in-memory observer outside the two ARM guests.
        for event in simulated_return(self.run)[1:]:
            self.bench = self.bench.reopen(self.bench.checkpoint)
            self.bench.observe(event)
        return self.bench

    def cold_return(self):
        self.unload()
        # This is an independent synthetic recovery fixture, never a retry of
        # the interrupted code. A partial trace cannot clear a failed trial.
        events = simulated_return(self.run)[1:]
        for incomplete in (events[:-1], simulated_return(self.ticket)[1:]):
            try:
                self.bench.complete(incomplete)
            except ValueError:
                continue
            raise AssertionError("incomplete or stale recovery accepted")
        self.bench.complete(events)


def interleave(trial, slices, first, hold=()):
    """Start M0 at the offer. Neither CPU gets to complete a handshake for free."""
    trial.offer()
    cores = (trial.m4, trial.m0)
    reset = [None, M0]
    done = [False, False]
    polls = [0, 0]

    def observed(u, _access, address, _size, _value, _data):
        # Count actual M4 reads while M0 is starting and before its second reply.
        status = int.from_bytes(u.mem_read(address, 4), "little")
        if status == ENTERED:
            polls[0] += 1
        if status == ACCEPTED and u.mem_read(RECORD + 32, 4) != words(0):
            polls[1] += 1

    watch = RECORD + 24
    trial.u.hook_add(UC_HOOK_MEM_READ, observed, begin=watch, end=watch)
    # Outer watchdog independent of both guest poll counters. Charge even
    # a suspended core, so stopped processors cannot keep a trial alive.
    for _ in range(262144 // sum(slices)):
        for index in (first, 1 - first):
            if done[index] or index in hold:
                continue
            done[index] = advance(cores[index], reset[index], "park", slices[index])
            reset[index] = None
        if all(done):
            break
    if hold:
        assert done == [i not in hold for i in range(2)]
        trial.inactive()
        return
    assert all(done), "handoff exhausted the coordinator budget"
    assert min(polls) > 0, ("peer did not overlap both M4 polls", polls)
    assert trial.m0.initialized and trial.m4.initialized


def schedules(images, bench):
    run = 1000
    for slices in ((1, 1), (17, 17), (64, 16), (16, 64)):
        for first in (0, 1):
            for packed in (0, 1):
                trial = Trial(images, bench, run)
                interleave(trial, slices, first)
                trial.check_frame(packed)
                trial.cold_return()
                run += 1

    # Check suspension from outside both CPUs. Even when both stop,
    # control must return without a transfer or a successful start.
    for hold, states in (((0,), (OFFERED, FAILED)), ((1,), (FAILED, 0)), ((0, 1), (OFFERED, 0))):
        trial = Trial(images, bench, run)
        interleave(trial, (64, 64), 0, hold)
        trial.expect(*states)
        trial.cold_return()
        run += 1


def profile_faults(images, bench):
    # Flip a bit in every byte once. Rotate the point of corruption across
    # initial reset, peer acknowledgement and the last check before arm.
    for i in range(len(check_profile.profile(3000))):
        trial = Trial(images, bench, 3000 + i)
        at = i % 3
        if at:
            trial.offer()
        if at == 2:
            # Give M4 a valid second reply before altering the profile.
            # Otherwise a peer timeout alone could explain the refusal.
            trial.accept()
            execute(trial.m4, None, "confirm")
            execute(trial.m0, None)
            trial.expect(OFFERED, ANSWERED)
        value = trial.u.mem_read(check_profile.ADDRESS + i, 1)[0]
        trial.u.mem_write(check_profile.ADDRESS + i, bytes([value ^ 1]))
        if at == 0:
            execute(trial.m4, M4)
            trial.expect(FAILED, 0)
            assert not trial.m4.initialized
        elif at == 1:
            execute(trial.m0, M0)
            trial.expect(OFFERED, FAILED)
            assert not trial.m0.initialized
        else:
            execute(trial.m4, None)
            trial.expect(FAILED, ANSWERED)
            assert not any(trial.u.mem_read(trial.m4.names["dma"] + 16, 4))
        trial.cold_return()


def mapping_faults(images, bench):
    # The loaded SRAM can differ from the validated ELF. Change one word
    # at a time, including a valid Thumb handler installed in a wrong slot.
    trial = Trial(images, bench, 4000)
    for core in (trial.m4, trial.m0):
        base, u = core.base, core.u
        count, irq = VECTORS[base]
        for index in (0, -1, True, count):
            try:
                core.vector(index)
            except ValueError:
                continue
            raise AssertionError("invalid vector index accepted")
        targets = [base + 4 * i for i in range(count)]
        targets.extend([core.names["code_begin"], core.names["data_seed"]])
        for addr in targets:
            initial = bytes(u.mem_read(addr, 2))
            u.mem_write(addr, bytes([initial[0] ^ 1]))
            try:
                core.vector(irq)
            except ValueError:
                u.mem_write(addr, initial)
            else:
                raise AssertionError(f"changed SRAM accepted at {addr:#x}")
        for addr in (base, core.names["code_end"], core.names["data_seed"], core.stop - 2):
            # Enter directly to exercise the instruction hooks independently
            # of invoke()'s entry validation.
            try:
                u.emu_start(addr | 1, core.stop, count=1)
            except ValueError:
                continue
            raise AssertionError(f"executed data at {addr:#x}")
        u.mem_write(base + irq * 4, words(core.vector(1)))
        try:
            core.vector(irq)
        except ValueError:
            continue
        raise AssertionError("reset substituted for the interrupt handler")
    trial.expect(0, 0)
    trial.cold_return()


def fault(core, slot):
    # Jump to the mapped handler with the current SP. No NVIC, architectural
    # exception frame, automatic stacking or return is modelled here.
    u = core.u
    u.emu_start(core.vector(slot), core.names["lab_trap"], count=512)
    assert u.reg_read(UC_ARM_REG_PC) == core.names["lab_trap"]
    assert u.reg_read(UC_ARM_REG_PRIMASK) == 1
    assert (core.sp & ~4095) + 128 <= u.reg_read(UC_ARM_REG_SP) <= core.sp


def interrupt_faults(images, bench):
    run = 4100
    for base in (M4, M0):
        # An unexpected exception during the handshake must cancel the offer.
        trial = Trial(images, bench, run)
        trial.offer()
        trial.accept()
        if base == M4:
            fault(trial.m4, 3)
            execute(trial.m0, None)
        else:
            fault(trial.m0, 3)
            execute(trial.m4, None)
        trial.expect(FAILED, FAILED)
        trial.inactive()
        bench = trial.interrupted_return()
        run += 1

        # Lose either core with a live descriptor and a queued completion.
        # Only the surviving core runs again. It cannot recycle the stage.
        for slot in (2, 3, VECTORS[base][0] - 1):
            for packed in (0, 1):
                trial = Trial(images, bench, run)
                interleave(trial, (17, 17), packed)
                desc = trial.stage_frame(packed)
                before = trial.m0.u.mem_read(desc, 32)
                payload = trial.shared[1].raw
                assert trial.m0.call("finish", 0)
                assert trial.m4.call("capture", 1, packed)
                if base == M4:
                    fault(trial.m4, slot)
                    trial.m0.invoke(trial.m0.vector(24))
                    assert not trial.m0.call("poll") and not trial.m0.call("drain", run, 1)
                else:
                    fault(trial.m0, slot)
                    trial.m4.invoke(trial.m4.vector(18))
                    assert not trial.m4.call("restart", run, 1)
                trial.expect(FAILED, FAILED)
                assert trial.u.mem_read(PIPE, 12) == words(1, 0, 0)
                assert trial.u.mem_read(trial.m4.names["dma"] + 16, 4) == words(0)
                assert trial.m0.u.mem_read(desc, 32) == before
                assert trial.shared[1].raw == payload
                bench = trial.interrupted_return()
                run += 1
    return bench


def lose_peer_during_profile(trial):
    # Stop the peer during the final profile scan, after ARMED was posted.
    def on_read(*_args):
        fault(trial.m0, 2)

    start = check_profile.ADDRESS
    hook = trial.u.hook_add(UC_HOOK_MEM_READ, on_read, begin=start, end=start)
    try:
        execute(trial.m4, None)
    finally:
        trial.u.hook_del(hook)


def arming_fault(images, bench):
    # Inject faults on either core during the last steps of starting DMA.
    # Neither the peer's earlier reply nor a running queue proves readiness.
    cuts = ("m4-running", "peer-enable", "peer-running", "peer-armed", "peer-profile")
    for i, cut in enumerate(cuts):
        trial = Trial(images, bench, 4150 + i)
        trial.offer()
        trial.accept()
        execute(trial.m4, None, "confirm")
        execute(trial.m0, None)
        dma = trial.m4.names["dma"] + 16
        address, value = {
            "peer-enable": (dma, 1),
            "peer-armed": (RECORD + 20, ARMED),
            "peer-profile": (RECORD + 20, ARMED),
        }.get(cut, (PIPE + 8, 1))
        for _ in range(8192):
            advance(trial.m4, None, "park", 1)
            if trial.u.mem_read(address, 4) == words(value):
                break
        else:
            raise AssertionError(f"M4 never reached {cut}")
        assert trial.u.reg_read(UC_ARM_REG_PRIMASK) == 1
        if cut == "m4-running":
            fault(trial.m4, 2)
            assert not trial.m0.call("ready")
        elif cut == "peer-profile":
            lose_peer_during_profile(trial)
        else:
            fault(trial.m0, 2)
            execute(trial.m4, None)
        trial.expect(FAILED, FAILED)
        assert trial.u.reg_read(UC_ARM_REG_PRIMASK) == 1
        assert trial.u.mem_read(dma, 4) == words(0)
        assert trial.u.mem_read(PIPE, 12) == bytes(12)
        assert not any(trial.shared[1].raw)
        bench = trial.interrupted_return()
    return bench


def transfer_faults(images, bench):
    for i, cause in enumerate(("dma", "disabled", "retired", "silent-m4", "status")):
        trial = Trial(images, bench, 4160 + i)
        interleave(trial, (17, 17), 0)
        m4, m0 = trial.m4, trial.m0
        desc = trial.stage_frame(i % 2)
        before = m0.u.mem_read(desc, 32)
        payload = trial.shared[1].raw
        if cause == "silent-m4":
            # Only M0 can observe the missing transfer. M4 notices on resume.
            for _ in range(8):
                assert not m0.call("progress")
            assert not m4.call("capture", 1, i % 2)
        else:
            assert m0.call("finish", 0)
            if cause == "retired":
                trial.u.mem_write(PIPE + 4, words(1))
                for _ in range(8):
                    assert not m4.call("progress")
            else:
                assert m4.call("capture", 1, i % 2)
                if cause == "status":
                    trial.u.mem_write(RECORD + 20, words(0))
                else:
                    dma = m4.names["dma"]
                    if cause == "dma":
                        trial.u.mem_write(dma + 12, words(1))
                    else:
                        trial.u.mem_write(dma + 16, words(0))
                m4.invoke(m4.vector(18))
            m0.invoke(m0.vector(24))
        trial.expect(FAILED, FAILED)
        assert trial.u.mem_read(RECORD + 40, 4) == words(0)
        assert trial.u.mem_read(m4.names["dma"] + 16, 4) == words(0)
        assert trial.u.mem_read(PIPE, 12) == words(1, int(cause == "retired"), 0)
        assert m0.u.mem_read(desc, 32) == before and trial.shared[1].raw == payload
        bench = trial.interrupted_return()
    return bench


def first_transfer(images, bench):
    # One bounded first-block test. Even a valid peer reply and a primed
    # descriptor are insufficient without an actual retirement on USB0 IRQ8.
    for packed in (0, 1):
        for i, outcome in enumerate(("silent", "late", "short", "error", "ok")):
            trial = Trial(images, bench, 4200 + packed * 10 + i)
            interleave(trial, (17, 17), packed)
            m4, m0 = trial.m4, trial.m0
            if outcome != "silent":
                desc = trial.stage_frame(packed)
                before = m0.u.mem_read(desc, 32)
                token = {"short": 1 << 16, "error": 0x40}.get(outcome, 0)
                assert m0.call("finish", token)
                assert not m0.call("finish", 0)
            for _ in range(7):
                assert not m4.call("progress")
                trial.expect(ARMED, ANSWERED, published=int(outcome != "silent"))
            if outcome in ("silent", "late"):
                assert not m4.call("progress")
                trial.expect(FAILED, ANSWERED)
                if outcome == "silent":
                    assert not m0.call("ready")
                else:
                    m0.invoke(m0.vector(24))
                    assert m0.u.mem_read(desc, 32) == before
            else:
                for _ in range(2):
                    m0.invoke(m0.vector(24))
                    assert trial.u.mem_read(PIPE + 4, 4) == words(int(outcome == "ok"))
                assert m4.call("progress") == int(outcome == "ok")
                assert m0.call("progress") == int(outcome == "ok")
                assert trial.u.mem_read(RECORD + 40, 4) == words(
                    trial.run if outcome == "ok" else 0
                )
            if outcome != "ok":
                trial.expect(FAILED, FAILED)
                assert trial.u.mem_read(PIPE + 4, 8) == words(0, 0)
                assert trial.u.mem_read(m4.names["dma"] + 16, 4) == words(0)
            bench = trial.interrupted_return()
    return bench


def descriptor_faults(images, bench):
    # The queue can change after the synthetic completion is staged but
    # before the handler runs. Do not retire an unowned or altered stage.
    for i, (target, offset) in enumerate(
        [("descriptor", n) for n in range(0, 28, 4)] + [("queue", n) for n in (0, 4, 28, 32, 36)]
    ):
        trial = Trial(images, bench, 4250 + i)
        interleave(trial, (17, 17), i % 2)
        m0 = trial.m0
        desc = trial.stage_frame(i % 2)
        assert m0.call("finish")
        addr = (desc if target == "descriptor" else PIPE) + offset
        original = int.from_bytes(m0.u.mem_read(addr, 4), "little")
        m0.u.mem_write(addr, words(original ^ 1))
        before = m0.u.mem_read(desc, 32)
        payload = trial.shared[1].raw
        counters = trial.u.mem_read(PIPE, 8)
        m0.invoke(m0.vector(24))
        assert not trial.m4.call("progress")
        trial.expect(FAILED, FAILED)
        assert trial.u.mem_read(PIPE, 8) == counters
        assert trial.u.mem_read(RECORD + 40, 8) == bytes(8)
        assert m0.u.mem_read(desc, 32) == before and trial.shared[1].raw == payload
        bench = trial.interrupted_return()
    return bench


def deliver_with_pause(trial, polls, during_profile):
    m4, m0 = trial.m4, trial.m0
    paused = False

    def pause(*_args):
        nonlocal paused
        if paused or trial.u.mem_read(PIPE + 4, 4) != words(2):
            return
        paused = True
        assert trial.u.mem_read(RECORD + 40, 8) == words(trial.run, 1)
        for _ in range(polls):
            assert not m4.call("progress"), "credited a partial USB receipt"
        assert trial.u.mem_read(RECORD + 20, 4) == words(ARMED if polls == 7 else FAILED)

    # Stop just after retirement or at the subsequent profile read. Running
    # the other CPU here preserves the full M0 interrupt handler context.
    if during_profile:
        start = check_profile.ADDRESS
        hook = m0.u.hook_add(UC_HOOK_MEM_READ, pause, begin=start, end=start)
    else:
        hook = m0.u.hook_add(UC_HOOK_CODE, pause)
    try:
        m0.invoke(m0.vector(24))
    finally:
        m0.u.hook_del(hook)
    assert paused


def interrupted_receipt(images, bench):
    # A delayed M4 has never observed the first receipt. While M0 is inside
    # its second IRQ, that count is new to M4 but no longer matches retired.
    for packed in (0, 1):
        for i, (polls, during_profile) in enumerate(((7, False), (8, False), (7, True), (8, True))):
            trial = Trial(images, bench, 4270 + 4 * packed + i)
            interleave(trial, (17, 17), packed)
            m4, m0 = trial.m4, trial.m0
            trial.stage_frame(packed)
            assert m0.call("finish", 0)
            m0.invoke(m0.vector(24))
            expected = trial.capture(3, packed, 2)
            assert m0.call("poll") == STAGE + BLOCK
            assert m0.u.mem_read(STAGE + BLOCK, len(expected)) == expected
            assert m0.call("finish", 0, 1)
            held = trial.shared[1].raw
            deliver_with_pause(trial, polls, during_profile)
            if polls == 7:
                assert m4.call("progress") and not m4.call("progress")
                assert trial.u.mem_read(RECORD + 44, 4) == words(2)
            else:
                trial.expect(FAILED, FAILED)
                assert trial.u.mem_read(RECORD + 44, 4) == words(1)
                assert trial.u.mem_read(m4.names["dma"] + 16, 4) == words(0)
                assert not m0.call("poll") and not m4.call("progress")
            assert trial.u.mem_read(PIPE, 8) == words(2, 2)
            assert trial.shared[1].raw == held
            bench = trial.interrupted_return()
    return bench


def sustained_transfer(images, bench):
    for packed in (0, 1):
        trial = Trial(images, bench, 4300 + packed)
        interleave(trial, (16, 64), packed)
        m4, m0 = trial.m4, trial.m0
        desc = trial.stage_frame(packed)
        size = 6144 if packed else BLOCK
        # Hold USB while DMA fills the other three slots. A fifth count
        # must leave the outstanding transfer and all queued bytes alone.
        ring = [bytes(m0.u.mem_read(STAGE, size))]
        for i in range(3, 6):
            ring.append(trial.capture(i, packed, i - 1))
        full = trial.shared[1].raw
        trial.capture(6, packed, 4)
        assert trial.shared[1].raw == full
        assert trial.u.mem_read(PIPE + 80, 4) == words(1)  # one full-ring drop

        for n in range(12):
            slot = n % 4
            address = STAGE + slot * BLOCK
            assert m0.call("poll") == address
            assert m0.u.mem_read(address, size) == ring[slot]
            if n:
                assert not m0.call("finish", 0, n - 1)
                m0.invoke(m0.vector(24))
                assert trial.u.mem_read(PIPE + 4, 4) == words(n)
            assert m0.call("finish", 0, n)
            for _ in range(2):
                m0.invoke(m0.vector(24))
                assert trial.u.mem_read(PIPE, 8) == words(4 + n, n + 1)
            # The producer may immediately reuse a retired slot. A valid
            # completion cannot depend on that slot's old metadata.
            ring[slot] = trial.capture(n + 7, packed, n + 5)
            for core in (m4, m0):
                if packed and core is m0 and n + 1 not in (4, 12):
                    continue  # sample after one lap, then after two more
                assert core.call("progress"), "missed USB progress with queued data"
                assert not core.call("progress"), "counted the same completion twice"

        # Stall with a thirteenth transfer primed. The previous completion
        # must not keep either watchdog alive. Ignore the late USB interrupt.
        assert m0.call("poll") == STAGE and m0.call("finish", 0, 12)
        pending = bytes(m0.u.mem_read(desc, 32))
        full = trial.shared[1].raw
        observer = m0 if packed else m4
        for _ in range(6):
            assert not observer.call("progress")
            assert trial.u.mem_read(RECORD + 20, 8) == words(ARMED, ANSWERED)
        assert not observer.call("progress")
        states = (ARMED, FAILED) if packed else (FAILED, ANSWERED)
        assert trial.u.mem_read(RECORD + 20, 8) == words(*states)
        m0.invoke(m0.vector(24))
        assert not m4.call("progress")
        trial.expect(FAILED, FAILED)
        assert trial.u.mem_read(PIPE, 12) == words(16, 12, 0)
        assert m0.u.mem_read(desc, 32) == pending and trial.shared[1].raw == full
        bench = trial.interrupted_return()
    return bench


def exercise(images):
    bench = Rehearsal()
    for packed in (0, 1):
        trial = Trial(images, bench, 100 + packed)
        trial.offer()
        trial.accept()
        trial.receive(packed)
        trial.cold_return()

    # Poll eight can release clock and USB readiness. A ninth is too late.
    for run, ready_at in enumerate((8, 9), 150):
        trial = Trial(images, bench, run)
        trial.u.mem_write(READY, words(0))
        polls = [0, ready_at]

        def set_ready(uc, _access, _addr, _size, _value, counter):
            counter[0] += 1
            if counter[0] == counter[1]:
                uc.mem_write(READY, words(3))

        hook = trial.u.hook_add(UC_HOOK_MEM_READ, set_ready, polls, begin=READY, end=READY)
        if ready_at == 8:
            trial.offer()
        else:
            execute(trial.m4, M4)
            trial.expect(FAILED, 0)
            trial.u.mem_write(READY, words(3))
            trial.reenter(trial.m4, M4)
        trial.u.hook_del(hook)
        assert polls[0] == 8
        if ready_at == 8:
            trial.accept()
            trial.receive(0)
        trial.cold_return()

    # Invalid session, wrong profile, unsafe initial state, missing clock or USB.
    failures = [(0, 0), (4, 0), (12, 0), (16, 1), (16, 2), (16, 0), (40, 1), (44, 1)]
    failures.extend((8, 31 ^ (1 << bit)) for bit in range(5))
    for run, (offset, bad) in enumerate(failures, 200):
        trial = Trial(images, bench, run)
        trial.u.mem_write(RECORD + offset, words(bad))
        execute(trial.m4, M4)
        trial.expect(FAILED, 0)
        assert trial.shared[1].raw == bytes([0x55]) * (4 * BLOCK)
        trial.cold_return()

    # Stop before, during or after the shared-memory exchange. A reset of
    # one core cannot consume this offer or turn it into an active transfer.
    for run, cut in enumerate(("init", "wait", "peer", "reply", "arm"), 300):
        trial = Trial(images, bench, run)
        if cut == "init":
            execute(trial.m4, M4, "init")
            trial.expect(ENTERED, 0)
        else:
            trial.offer()
            if cut == "peer":
                execute(trial.m0, M0, "init")
                trial.expect(OFFERED, ENTERED)
            elif cut in ("reply", "arm"):
                trial.accept()
                if cut == "arm":
                    execute(trial.m4, None, "arm")
        trial.reenter(trial.m4, M4)
        trial.cold_return()

    # The peer can restart immediately after acknowledging, or after the
    # coordinator has already seen the ACK but before entering lab_arm.
    for run, late in enumerate((False, True), 350):
        trial = Trial(images, bench, run)
        trial.offer()
        trial.accept()
        if late:
            execute(trial.m4, None, "arm")
        trial.reenter(trial.m0, M0)
        execute(trial.m4, None)
        trial.expect(FAILED, FAILED)
        assert trial.u.mem_read(RECORD + 32, 8) == bytes(8)
        trial.inactive()
        trial.cold_return()

    # M0 resumes initialization only after M4 has abandoned its offer.
    trial = Trial(images, bench, 400)
    trial.offer()
    execute(trial.m0, M0, "init")
    execute(trial.m4, None)
    execute(trial.m0, None)
    trial.expect(FAILED, FAILED)
    assert trial.u.mem_read(PIPE + 144, 4) == words(0)
    trial.inactive()
    trial.cold_return()

    # Reject every stale mailbox word both before the second request and
    # after a valid reply. An absent peer must not mask a missing guard.
    for late in (False, True):
        for i in range(24):
            trial = Trial(images, bench, 500 + 24 * late + i)
            trial.offer()
            trial.accept()
            if late:
                execute(trial.m4, None, "confirm")
                execute(trial.m0, None)
                trial.expect(OFFERED, ANSWERED)
            trial.u.mem_write(PIPE + 4 * i, words(1))
            execute(trial.m4, None)
            assert trial.u.mem_read(RECORD + 20, 4) == words(FAILED)
            marker = trial.ticket if late else 0
            assert trial.u.mem_read(RECORD + 32, 8) == words(marker, marker)
            assert trial.u.mem_read(trial.m4.names["dma"] + 16, 4) == words(0)
            trial.cold_return()

    # M0 absent, timed out, or its response changed before the M4 resumed.
    for run, fault in enumerate(("absent", "timeout", "reply", "clock", "run", "drain"), 600):
        trial = Trial(images, bench, run)
        trial.offer()
        if fault == "timeout":
            trial.u.mem_write(READY, words(1))
            execute(trial.m0, M0)
            trial.expect(OFFERED, FAILED)
        elif fault != "absent":
            trial.accept()
            field = {"reply": RECORD + 28, "clock": READY, "run": RECORD, "drain": PIPE + 148}
            trial.u.mem_write(field[fault], words(1))
        execute(trial.m4, None)
        trial.expect(FAILED, {"absent": 0, "timeout": FAILED}.get(fault, ACCEPTED))
        assert trial.u.mem_read(RECORD + 32, 8) == bytes(8)
        trial.inactive()
        if fault == "absent":
            # An M0 released after the M4 timeout must not acknowledge.
            trial.reenter(trial.m0, M0)
            trial.expect(FAILED, FAILED)
        trial.cold_return()

    # M4 must not start on an old acknowledgement. A stalled M0 cannot
    # answer the fresh request. A late M0 must observe the failed offer.
    for run, fault in enumerate(("lost", "early", "stale", "clock", "reset", "late"), 700):
        trial = Trial(images, bench, run)
        trial.offer()
        trial.accept()
        if fault == "early":
            trial.u.mem_write(RECORD + 36, words(run + 1))
        elif fault == "late":
            execute(trial.m0, None)  # M4 never sends its request
        else:
            execute(trial.m4, None, "confirm")
            assert trial.u.mem_read(RECORD + 32, 8) == words(run + 1, 0)
            if fault != "lost":
                execute(trial.m0, None)
                trial.expect(OFFERED, ANSWERED)
                if fault == "stale":
                    trial.u.mem_write(RECORD + 36, words(run))
                elif fault == "clock":
                    trial.u.mem_write(READY, words(2))
                else:
                    trial.reenter(trial.m0, M0)
        execute(trial.m4, None)
        if fault in ("lost", "early"):
            execute(trial.m0, None)
        trial.expect(FAILED, ANSWERED if fault in ("clock", "stale") else FAILED)
        assert trial.u.mem_read(trial.m4.names["dma"] + 16, 4) == words(0)
        assert not any(trial.u.mem_read(PIPE, 16))
        trial.cold_return()

    schedules(images, bench)
    profile_faults(images, bench)
    mapping_faults(images, bench)
    bench = interrupt_faults(images, bench)
    bench = arming_fault(images, bench)
    bench = transfer_faults(images, bench)
    bench = first_transfer(images, bench)
    bench = descriptor_faults(images, bench)
    bench = interrupted_receipt(images, bench)
    bench = sustained_transfer(images, bench)

    trial = Trial(images, bench, MASK)
    interleave(trial, (17, 17), 1)
    trial.check_frame(1)
    trial.cold_return()


def reset_images(root):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "clock.inc").write_text(clock_source((root / "common/airspy_core.c").read_text()))
        return {base: link(work, root, base, 4, reset=True) for base in (M4, M0)}


def main():
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/check_reset.py ARM_SOURCE (assertions required)")
    exercise(reset_images(Path(sys.argv[1]).resolve()))
    print(
        "32 KiB reset: interleaved raw and packed startup, mapped vectors, "
        "faults, sustained USB progress and interrupted simulated cold return passed."
    )


if __name__ == "__main__":
    main()
