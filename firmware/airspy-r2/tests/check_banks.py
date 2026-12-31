# SPDX-License-Identifier: GPL-3.0-or-later
"""Check RAM descriptor placement and ownership. No peripheral or bus timing model."""

import ctypes
import sys
import tempfile
from pathlib import Path

from check_entry import Entry, evidence
from check_handoff import Handoff
from check_ram import ADC, BLOCK, LLI, M0, M4, PIPE, Core, build, clock_source, link, usb, validate
from check_reset import ANSWERED, FAILED, STAGE, Trial, execute, reset_images, words
from check_stream import stopped
from return_check import Rehearsal
from unicorn import UC_HOOK_MEM_WRITE, UC_PROT_READ, UC_PROT_WRITE
from unicorn.arm_const import UC_ARM_REG_PRIMASK

# Synthetic source token, destination, next descriptor address and length in words.
RING = words(0, ADC, LLI + 16, BLOCK // 4, 0, ADC + BLOCK, LLI, BLOCK // 4)


def placement(work, root, slots, ordinary):
    m4_image = link(work, root, M4, slots)
    names = m4_image[0]
    entry, segments = build.load_segments((work / "cortex-m4").read_bytes())
    # The original placement can be outside all USB slots yet still share
    # their 72 KiB local bank. Also reject the other reserved AHB regions.
    assert 0x10080000 <= ordinary < usb(slots) < 0x10092000
    for bad in (ordinary, usb(slots), ADC, PIPE, LLI + 1, LLI + 4096 - 16, LLI + 4096):
        try:
            validate(M4, entry, segments, dict(names, adchs_dma_lli=bad), slots)
        except AssertionError:
            continue
        raise AssertionError(f"accepted misplaced DMA descriptors at {bad:#x}")

    shared = (ctypes.create_string_buffer(4096), ctypes.create_string_buffer(slots * BLOCK))
    m4 = Core(M4, m4_image, shared, slots)
    m0 = Core(M0, link(work, root, M0, slots), shared, slots)
    assert (LLI, LLI + 4095, UC_PROT_READ | UC_PROT_WRITE) in list(m4.u.mem_regions())
    assert all(lo >= LLI + 4096 or hi < LLI for lo, hi, _ in m0.u.mem_regions())
    assert m4.u.mem_read(LLI, 4096) == b"\xa5" * 4096
    run = 583
    assert m4.call("init", run) and m0.call("init", run)
    assert m4.u.mem_read(LLI, 4096) == RING + b"\xa5" * (4096 - len(RING))
    for offset, value in enumerate(RING):
        m4.u.mem_write(LLI + offset, bytes([value ^ 1]))
        assert not m4.call("arm", run)
        assert m4.u.mem_read(names["dma"] + 16, 4) == words(0)
        m4.u.mem_write(LLI + offset, bytes([value]))
    assert m4.call("arm", run)


def late_arm_fault(trial, during_enable):
    # The first ring check precedes a bounded wait for M0's second reply.
    pair = Entry(trial, evidence(trial.run))
    pair.stage(pair.parts)
    pair.offer()
    pair.accept()
    execute(trial.m4, None, "confirm")
    execute(trial.m0, None)
    dma = trial.m4.names["dma"] + 16
    enables = []

    def watch(_u, _op, _addr, _size, value, _data):
        if value:
            enables.append(value)
            if during_enable:
                trial.u.mem_write(LLI + 4, words(ADC + 1))

    if not during_enable:
        trial.u.mem_write(LLI + 4, words(ADC + 1))
    hook = trial.u.hook_add(UC_HOOK_MEM_WRITE, watch, begin=dma, end=dma)
    try:
        execute(trial.m4, None)
    finally:
        trial.u.hook_del(hook)
    assert enables == ([1] if during_enable else [])
    assert trial.u.mem_read(LLI + 4, 4) == words(ADC + 1)
    trial.expect(FAILED, ANSWERED)
    assert trial.u.reg_read(UC_ARM_REG_PRIMASK) == 1
    assert trial.u.mem_read(dma, 4) == words(0)
    assert trial.u.mem_read(PIPE, 12) == bytes(12) and not any(trial.shared[1].raw)
    assert not trial.m0.call("ready")
    assert not trial.m0.call("progress")
    trial.expect(FAILED, FAILED)


def copy_fault(trial, packed, cut):
    # M0 owns stage zero and has a completion pending. The next transfer
    # may dirty the draft in stage one but must never publish or retire.
    desc = trial.stage_frame(packed)
    descriptor = bytes(trial.m0.u.mem_read(desc, 32))
    payload = trial.shared[1].raw
    assert trial.m0.call("finish", 0, 0)
    assert trial.m4.call("capture", 1, packed)

    def damage(*_):
        trial.u.mem_write(LLI + 16 + 8, words(LLI + 16))

    if cut is None:  # pending DMA interrupt
        damage()
        trial.m4.invoke(trial.m4.vector(18))
        assert trial.shared[1].raw == payload
    else:
        address = STAGE + BLOCK + cut
        hook = trial.u.hook_add(UC_HOOK_MEM_WRITE, damage, begin=address, end=address)
        try:
            trial.m4.invoke(trial.m4.vector(18))
        finally:
            trial.u.hook_del(hook)
    assert trial.u.mem_read(LLI + 16 + 8, 4) == words(LLI + 16)
    assert trial.u.mem_read(PIPE, 12) == words(1, 0, 0)
    assert trial.u.mem_read(PIPE + 92, 4) == words(1)  # DMA fault
    assert trial.u.mem_read(trial.m4.names["dma"] + 16, 4) == words(0)
    assert trial.m0.u.mem_read(desc, 32) == descriptor
    assert trial.shared[1].raw[:BLOCK] == payload[:BLOCK]
    assert trial.shared[1].raw[2 * BLOCK :] == payload[2 * BLOCK :]
    stopped(trial, desc)


def held_transfer(images):
    bench = Rehearsal()
    for offset, value in enumerate(RING):
        trial = Trial(images, bench, 5800 + offset)
        Handoff(trial).load()
        packed = offset % 2
        desc = trial.stage_frame(packed)
        before = bytes(trial.m0.u.mem_read(desc, 32)), trial.shared[1].raw
        trial.u.mem_write(LLI + offset, bytes([value ^ 1]))
        assert not trial.m4.call("capture", 1, packed)
        assert trial.u.mem_read(PIPE, 8) == words(1, 0)
        assert (trial.m0.u.mem_read(desc, 32), trial.shared[1].raw) == before
        stopped(trial, desc)
        trial.cold_return()


def exercise(root):
    ordinary, _, _ = build.inspect_elf(root, "airspy_rom_to_ram")
    assert ordinary["adchs_data"] == LLI and ordinary["r2_usb_base"] == usb(2)
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        (work / "clock.inc").write_text(clock_source((root / "common/airspy_core.c").read_text()))
        for slots in (4, 6):
            placement(work, root, slots, ordinary["adchs_dma_lli"])
    images = reset_images(root)
    held_transfer(images)
    bench = Rehearsal()
    for i in range(2):
        trial = Trial(images, bench, 5900 + i, preinstall=False)
        late_arm_fault(trial, bool(i))
        trial.cold_return()
    for packed, size in enumerate((BLOCK, 6144)):
        for index, cut in enumerate((None, 0, size // 2, size - 4)):
            trial = Trial(images, bench, 5910 + 4 * packed + index)
            Handoff(trial).load()
            copy_fault(trial, packed, cut)
            trial.cold_return()
    print("R2 SRAM: 32/48 KiB bank checks, 64 pre-arm, 2 late arm and 40 capture faults passed.")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/check_banks.py ARM_SOURCE (assertions required)")
    exercise(Path(sys.argv[1]).resolve())
