# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the linked Thumb DMA handler in memory. No boot, device, clock or real time."""

import struct
import sys
from pathlib import Path

from unicorn import (
    UC_ARCH_ARM,
    UC_HOOK_CODE,
    UC_HOOK_MEM_READ,
    UC_HOOK_MEM_WRITE,
    UC_MODE_MCLASS,
    UC_MODE_THUMB,
    UC_PROT_EXEC,
    UC_PROT_READ,
    UC_PROT_WRITE,
    Uc,
    arm_const,
)
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_PRIMASK,
    UC_ARM_REG_SP,
    UC_CPU_ARM_CORTEX_M4,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build

# GPDMA channel 0 and word offsets in the shared struct r2_pipe.
DMA = 0x40002000
TC, CLEAR, ERROR, CLEAR_ERROR, ENABLED = (DMA + offset for offset in (4, 8, 12, 16, 28))
DEST, NEXT = DMA + 0x104, DMA + 0x108
PUBLISHED, RETIRED, RUNNING, EPOCH, READY, ARMED, PRIMING = range(7)
OBSERVED, FULL, UNSTABLE, WARMUP, FAULT = range(13, 18)
BLOCK = 8192
RETURN = 0xFF00
CALLEE_SAVED = tuple(getattr(arm_const, f"UC_ARM_REG_R{i}") for i in range(4, 12))
# At 140 MHz and 20 million real samples/s a block arrives every 28,672 core
# clocks. Exceeding even this many instructions calls for immediate review.
# Staying below this ceiling cannot establish cycle or bus timing.
LIMIT = 140_000_000 * (BLOCK // 2) // 20_000_000


def reference(data, packed):
    if not packed:
        return data
    # Concatenate samples MSB first, then express each 32-bit word in LE.
    result = bytearray()
    for group in struct.iter_unpack("<8H", data):
        bits = 0
        for sample in group:
            bits = (bits << 12) | (sample & 0xFFF)
        for shift in (64, 32, 0):
            result.extend(struct.pack("<I", (bits >> shift) & 0xFFFFFFFF))
    return bytes(result)


class Capture:
    def __init__(self, symbols, segments):
        self.symbols = symbols
        self.adc = symbols["r2_adc_base"]
        self.usb = symbols["r2_usb_base"]
        self.pipe = symbols["cm4_data_share"]
        self.sp = symbols["_stack"]
        u = self.cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        u.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M4)
        rw = UC_PROT_READ | UC_PROT_WRITE
        u.mem_map(0, 0x10000, UC_PROT_READ | UC_PROT_EXEC)
        u.mem_map(0x10080000, 0x12000, rw)
        u.mem_map(0x20001000, 0x1000, rw)
        u.mem_map(self.adc, BLOCK * 2, UC_PROT_READ)
        u.mem_map(self.usb, BLOCK * 2, rw)
        self.regs = {}
        u.mmio_map(DMA, 0x1000, self.dma_read, None, self.dma_ack, None)
        for segment in segments:
            if segment.data:
                u.mem_write(segment.vma, segment.data)
        u.hook_add(UC_HOOK_CODE, self.count)
        u.hook_add(UC_HOOK_MEM_READ, self.read_adc, begin=self.adc, end=self.usb - 1)
        # A global store hook in Unicorn 2.1.4 can alter Thumb IT state on
        # conditional stores. Keep instrumentation off the exception path.
        u.hook_add(UC_HOOK_MEM_WRITE, self.write, begin=self.usb, end=self.usb + BLOCK * 2 - 1)
        u.hook_add(UC_HOOK_MEM_WRITE, self.write, begin=self.pipe, end=self.pipe + 7)
        self.inject = None
        self.calls = 0

    def word(self, address, value):
        if DMA <= address < DMA + 0x1000:
            self.regs[address] = value
        else:
            self.cpu.mem_write(address, struct.pack("<I", value))

    def dma_read(self, _cpu, offset, size, _user):
        assert size == 4
        return self.regs[DMA + offset]

    def dma_ack(self, _cpu, offset, size, value, _user):
        assert DMA + offset in (CLEAR, CLEAR_ERROR) and value == 1 and size == 4
        self.regs[DMA + offset - 4] = 0

    def field(self, index):
        return int.from_bytes(self.cpu.mem_read(self.pipe + 4 * index, 4), "little")

    def count(self, *_):
        self.instructions += 1

    def read_adc(self, _cpu, _access, address, size, *_):
        assert address == self.source + self.read and self.read + size <= BLOCK
        self.read += size

    def write(self, cpu, _access, address, size, value, _user):
        if address == self.pipe:
            assert self.written == self.length and size == 4
            return
        assert address == self.target + self.written and self.written + size <= self.length
        assert self.field(PUBLISHED) == self.ticket
        self.written += size
        if self.inject and self.written >= self.length // 2:
            assert cpu.reg_read(UC_ARM_REG_PRIMASK) == 0
            self.word(*self.inject)
            self.inject = None

    def interrupt(self, half):
        self.ticket = self.field(PUBLISHED)
        self.target = self.usb + (self.ticket & 1) * BLOCK
        self.source = self.adc + half * BLOCK
        self.read = self.written = self.instructions = 0
        self.word(DEST, self.adc + (1 - half) * BLOCK)
        self.word(NEXT, self.symbols["adchs_dma_lli"] + half * 16)
        self.word(TC, 1)
        # Hardware exception entry leaves r4-r11 to the handler. Distinct
        # values per register and call catch swaps and stale restores.
        self.calls += 1
        saved = {reg: 0xA5000000 | (i << 16) | self.calls for i, reg in enumerate(CALLEE_SAVED, 4)}
        for reg, value in saved.items():
            self.cpu.reg_write(reg, value)
        self.cpu.reg_write(UC_ARM_REG_SP, self.sp)
        self.cpu.reg_write(UC_ARM_REG_LR, RETURN | 1)
        self.cpu.emu_start(self.symbols["dma_isr"] | 1, RETURN, timeout=2_000_000, count=LIMIT)
        assert self.cpu.reg_read(UC_ARM_REG_PC) == RETURN, "M4 handler exceeded test budget"
        assert self.cpu.reg_read(UC_ARM_REG_SP) == self.sp
        assert self.cpu.reg_read(UC_ARM_REG_PRIMASK) == 0
        for i, reg in enumerate(CALLEE_SAVED, 4):
            assert self.cpu.reg_read(reg) == saved[reg], f"DMA handler clobbered r{i}"
        assert not self.inject
        return self.instructions

    def reset(self, packed):
        self.cpu.mem_write(self.pipe, bytes(72))
        for field in (RUNNING, EPOCH, READY):
            self.word(self.pipe + field * 4, 1)
        self.word(ENABLED, 1)
        self.word(ERROR, 0)
        self.word(self.symbols["use_packing"], int(packed))
        self.length = 6144 if packed else BLOCK
        for half in (0, 1):
            self.interrupt(half)
            assert self.field(PUBLISHED) == self.read == self.written == 0
        assert self.field(WARMUP) == 2 and self.field(ARMED) == 1

    def exercise(self, packed):
        self.reset(packed)
        samples = []
        for half in (0, 1):
            data = bytes((i * 53 + i // 256 + half) & 255 for i in range(BLOCK))
            self.cpu.mem_write(self.adc + half * BLOCK, data)
            samples.append(self.interrupt(half))
            assert self.read == BLOCK and self.written == self.length
            assert self.field(PUBLISHED) == self.field(OBSERVED) == half + 1
            slot = 7 + half * 3
            assert [self.field(slot + i) for i in range(3)] == [1, self.length, half + 1]
            assert self.cpu.mem_read(self.target, self.length) == reference(data, packed)
        # Compare successful interrupts against the earlier GCC 14.2.1
        # scalar loops. These ceilings catch gross instruction regressions.
        assert max(samples) < (13954 if packed else 6263), samples
        before = self.cpu.mem_read(self.usb, BLOCK * 2)
        self.interrupt(0)
        assert self.field(FULL) == 1 and self.read == self.written == 0
        assert before == self.cpu.mem_read(self.usb, BLOCK * 2)
        for address, value in ((TC, 1), (ERROR, 1), (self.pipe + RUNNING * 4, 0)):
            self.reset(packed)
            self.inject = (address, value)
            self.interrupt(0)
            assert self.field(UNSTABLE) == 1 and self.field(PUBLISHED) == 0
            if address == ERROR:
                self.interrupt(1)
                assert self.field(FAULT) == 1 and self.field(PUBLISHED) == 0
        print(
            f"M4 {'packed' if packed else 'raw'} interrupt: {samples} instructions "
            f"for alternating halves, {BLOCK} bytes read, {self.length} bytes staged per block."
        )

    def packing_lanes(self):
        # Exercise the actual Thumb path. Each lane sees every 12-bit sample
        # with all 16 possible flag nibbles. Retire only after comparison.
        self.reset(True)
        for batch in range(128):
            half = batch & 1
            data = bytearray(BLOCK)
            for i in range(BLOCK // 2):
                sample = batch * 512 + i // 8 + (i % 8) * 137
                struct.pack_into("<H", data, i * 2, sample & 0xFFFF)
            self.cpu.mem_write(self.adc + half * BLOCK, bytes(data))
            self.interrupt(half)
            assert self.field(PUBLISHED) == batch + 1
            assert self.read == BLOCK and self.written == self.length
            assert self.cpu.mem_read(self.target, self.length) == reference(data, True)
            self.word(self.pipe + RETIRED * 4, batch + 1)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled")
    symbols, segments, _ = build.inspect_elf(Path(sys.argv[1]), "airspy_rom_to_ram")
    capture = Capture(symbols, segments)
    for packed in (False, True):
        capture.exercise(packed)
    capture.packing_lanes()
    print("Linked M4 handler passed. Instruction counts do not measure cycles or throughput.")
