# SPDX-License-Identifier: GPL-3.0-or-later
"""Check RAM descriptor placement and ownership. No peripheral or bus timing model."""

import ctypes
import sys
import tempfile
from pathlib import Path

from check_handoff import Handoff
from check_ram import ADC, BLOCK, LLI, M0, M4, PIPE, Core, build, clock_source, link, usb, validate
from check_reset import Trial, reset_images, words
from check_stream import stopped
from return_check import Rehearsal
from unicorn import UC_PROT_READ, UC_PROT_WRITE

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


def held_transfer(root):
    images = reset_images(root)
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
    held_transfer(root)
    print("R2 SRAM: 32/48 KiB bank checks, 64 pre-arm faults and 32 in-flight stops passed.")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/check_banks.py ARM_SOURCE (assertions required)")
    exercise(Path(sys.argv[1]).resolve())
