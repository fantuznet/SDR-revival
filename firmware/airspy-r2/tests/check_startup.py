# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay the linked, flash-dependent preview. Separate from the SRAM-only probes."""

import hashlib
import re
import struct
import subprocess
import sys
import zlib
from collections import Counter
from pathlib import Path

from unicorn import (
    UC_ARCH_ARM,
    UC_MODE_MCLASS,
    UC_MODE_THUMB,
    UC_PROT_EXEC,
    UC_PROT_READ,
    UC_PROT_WRITE,
    Uc,
)
from unicorn.arm_const import (
    UC_ARM_REG_PC,
    UC_ARM_REG_PRIMASK,
    UC_ARM_REG_SP,
    UC_CPU_ARM_CORTEX_M0,
    UC_CPU_ARM_CORTEX_M4,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build
import maintenance

FLASH, SRAM, PEER = 0x80000000, 0x10000000, 0x2000C000
CONFIG, PIPE = 0x20001000, 0x20001C00
REMAP, PEER_MAP = 0x40043100, 0x40043404
PLL1, PLL_USB, USB_CONTROL = 0x40050040, 0x4005001C, 0x40050020
RESET0, RESET1 = 0x40053150, 0x40053154
CTRL0, CTRL1 = 0x40053100, 0x40053104
DMA_CONFIG = 0x40002030
USB_CMD = 0x40006140
I2C0, I2C1, SSP = 0x400A1000, 0x400E0000, 0x40083000
DIR, SET, CLEAR, BIAS = 0x400F6004, 0x400F6204, 0x400F6284, 1 << 13
RW, RX = UC_PROT_READ | UC_PROT_WRITE, UC_PROT_READ | UC_PROT_EXEC
# Test limits, not device timing. A missing response cannot hang the runner.
IO_LIMIT, PLL_LIMIT, I2C_LIMIT = 4096, 65536, 10000
PLL_FAULTS = {"pll1": 3, "usb-unlock": 4, "usb-lock": 5}
CLOCK_FAULTS = {"i2c": 21, "i2c-state": 22, "initializing": 23, "lost": 24, "unlocked": 25}
M4_FAULTS = {
    **PLL_FAULTS,
    "dma": 6,
    "adc": 7,
    "adc-status0": 8,
    "adc-status1": 9,
    "sub-halt": 10,
    "peer-halt": 11,
    "peer": 12,
}
M0_FAULTS = {
    "usb-reset": 13,
    "usb-prime": 14,
    "usb-flush": 15,
    "out-prime": 14,
    "out-flush": 15,
    "in-prime": 14,
    "in-flush": 15,
    "usb-controller": 16,
    "flash-id": 17,
    "flash-tx": 18,
    "flash-busy": 19,
    "flash-rx": 20,
}
PROBE = [0x55, 0x99, 0xAA, 0xFF]
PROBE_TX = b"".join(bytes([0xC0, 9, value, 0xC0, 9, 0xC1]) for value in PROBE)
STATUS_END = (46, 49, 156, 165)  # I2C bytes submitted at each register-0 read
READ_ID = [0xAB] + [0xFF] * 4
READ_SERIAL = [0x4B] + [0xFF] * 12
READ_OTP = [0x4B, 0, 1, 2, 0xFF] + [0xFF] * 8
INSTRUCTIONS = 3_000_000


def wait_address(elf, function):
    text = subprocess.check_output(
        ["arm-none-eabi-objdump", f"--disassemble={function}", elf],
        text=True,
        timeout=10,
    )
    wait = re.search(r"^\s*([0-9a-f]+):\s+bf20\s+wfe\b", text, re.MULTILINE)
    assert wait, function
    return int(wait[1], 16)


def image(root, name):
    symbols, _, payload = build.inspect_elf(root, name)
    elf = root / name / f"{name}.elf"
    symbols["error_wait"] = wait_address(elf, "r2_boot_stop")
    if name == "airspy_rom_to_ram":
        # The pinned R2 configuration, including the expansion arrays,
        # must be the only object after .text in this preview.
        assert symbols["_etext"] == symbols["airspy_nos_conf"] == len(payload) - 620
        assert zlib.crc32(payload[-620:]) == 0xF820B338
        # Exact NOS bytes from the published rc10-6 airspy_rom_to_ram.bin
        # at [0x50dc, 0x5348). The preview relocates this object. A change
        # to clocks or rates would invalidate the stock comparison.
        assert hashlib.sha256(payload[-620:]).hexdigest() == (
            "f9642701d2a098ec8fb1d4de0986bf8e7137e6b60199ac95c11da1d3c58a620d"
        )
    return symbols, payload, wait_address(elf, "main")


def limit(name):
    if name == "i2c":
        return I2C_LIMIT
    if name == "flash-id":
        return 3
    return PLL_LIMIT if name in PLL_FAULTS else IO_LIMIT


class Board:
    def __init__(
        self,
        fault=None,
        bad_probe=None,
        late=None,
        changed=None,
        flash_id=0x13,
        trace=(16, 16, 16, 16),
        bus_cut=None,
    ):
        self.fault = fault
        self.late = late
        self.error = M4_FAULTS.get(fault, CLOCK_FAULTS.get(fault, 0))
        self.peer_error = M0_FAULTS.get(fault, 0)
        self.changed = changed
        if changed is not None:
            self.error = 2
        if bad_probe is not None:
            self.error = 1
        self.bus_cut = bus_cut
        self.bus_state = 0
        self.waiting = False
        self.clock_tx = bytearray()
        self.polls = Counter()
        self.regs = {}
        self.remaps = []
        self.bias = []
        self.serial = []
        self.flushes = 0
        self.selected = False
        self.frames = []
        self.usb_resets = []
        self.spi_phase = 0
        self.flash_id = flash_id
        attempts = 3 if "flash-id" in (fault, late) else 1
        self.expected = READ_ID * attempts
        if fault != "flash-id":
            self.expected += READ_SERIAL if flash_id == 0x13 else READ_OTP
        self.trace = trace
        self.clock = PROBE + list(trace)
        if bad_probe is not None:
            self.clock[bad_probe] ^= 1

    def ready(self, name, normal=3):
        self.polls[name] += 1
        assert self.polls[name] <= limit(name), name
        return name != self.fault and self.polls[name] >= (
            limit(name) if name == self.late else normal
        )

    def spi_status(self):
        # The final serial byte can stall before or after its command is sent.
        # The other bytes are immediately ready. Observe all three phases.
        assert self.selected
        phase = self.spi_phase
        position = len(self.serial) - int(phase != 0)
        if (
            self.fault != "flash-id"
            and position == len(self.expected) - 1
            and not self.ready(("flash-tx", "flash-busy", "flash-rx")[phase])
        ):
            return (0, 16, 0)[phase]
        self.spi_phase = (phase + 1) % 3
        return (2, 0, 4)[phase]

    def read(self, u, offset, size, page):
        try:
            return self.read_register(page + offset)
        except AssertionError as exc:
            # A failed assertion in a native read callback needs a return
            # value even when the emulator is about to stop.
            self.read_error = exc
            u.emu_stop()
            return 0

    def read_register(self, address):
        inject = self.waiting and self.bus_cut == (len(self.clock_tx), self.bus_state)
        if address == I2C0 and inject and not self.ready("i2c", 1):
            return 0  # no SI, even if a plausible DAT byte remains
        if address in (I2C0, I2C1):
            return 8  # SI, transaction complete
        if address == I2C0 + 4:
            assert self.waiting
            self.waiting = False
            if inject and self.fault == "i2c-state":
                # Bus error, lost arbitration, NACKs and an unexpected RX ACK.
                bad = {8: 0, 0x10: 0x38, 0x18: 0x20, 0x28: 0x30, 0x40: 0x48, 0x58: 0x50}
                return bad[self.bus_state]
            return self.bus_state
        if address == I2C0 + 8:
            assert not self.waiting and self.bus_state == 0x58
            assert not (self.fault == "i2c-state" and self.polls["i2c"])
            return self.clock.pop(0)
        if address == PLL1:
            return int(self.ready("pll1"))
        if address == PLL_USB:
            if self.regs[USB_CONTROL] & 1:
                return int(not self.ready("usb-unlock"))
            return int(self.ready("usb-lock"))
        if address == DMA_CONFIG:
            assert self.regs.get(DMA_CONFIG) == 1
            return int(self.ready("dma"))
        if address == 0x400F0F0C:
            return int(not self.ready("adc-status0"))
        if address == 0x400F0F2C:
            return int(not self.ready("adc-status1"))
        if address == RESET1:
            if PEER_MAP in self.regs:
                if self.polls["peer"]:
                    assert not (self.regs[CTRL1] & (1 << 24))
                return (1 << 24) if self.ready("peer") else 0
            if self.polls["sub-halt"]:
                if self.polls["peer-halt"]:
                    assert self.regs[CTRL1] & (1 << 24)
                return 0 if self.ready("peer-halt") else (1 << 24)
            assert self.regs[CTRL1] == 1 << 28
            return (1 << 28) if self.ready("adc") else 0
        if address == RESET0 and not self.m0:
            if self.polls["sub-halt"]:
                assert self.regs[CTRL0] & (1 << 12)
            return 0 if self.ready("sub-halt") else (1 << 12)
        if address == RESET0 and self.m0:
            assert self.usb_resets == [1 << 17, 0]
            return (1 << 17) if self.ready("usb-reset") else 0
        if address == USB_CMD and self.regs.get(address, 0) & 2 and self.ready("usb-controller"):
            self.regs[address] = 0
        if address == 0x400061B0:
            # A global flush precedes reset. Control OUT and IN each
            # perform a separate masked flush on endpoint initialisation.
            name = ("usb-prime", "out-prime", "in-prime")[self.flushes]
            return 0 if self.ready(name) else 0xFFFFFFFF
        if address == 0x400061B4:
            name = ("usb-flush", "out-flush", "in-flush")[self.flushes - 1]
            return 0 if self.ready(name) else self.regs[address]
        if address == SSP + 12:
            return self.spi_status()
        if address == SSP + 8:
            assert self.selected and self.spi_phase == 0
            if self.serial[-len(READ_ID) :] == READ_ID:
                return self.flash_id if self.ready("flash-id", 1) else 0
            return 0x42
        return self.regs.get(address, 0)

    def write(self, _u, offset, size, value, page):
        address = page + offset
        if address == REMAP:
            self.remaps.append(value)
        if address == CTRL0 and self.m0:
            assert len(self.usb_resets) < 2
            self.usb_resets.append(value)
        if address == 0x400061B4:
            assert value == (0xFFFFFFFF, 1, 1 << 16)[self.flushes]
            self.flushes += 1
        if address in (SET, DIR, CLEAR) and value & BIAS:
            self.bias.append(address)
            assert address != SET and self.bias[0] == CLEAR and len(self.bias) <= 4
        if address == USB_CMD and value & 1:
            assert not self.peer_error and self.serial == self.expected and not self.selected
        if address in (SET + 16, CLEAR + 16) and value & (1 << 11):  # GPIO5[11] SSEL
            if address == SET + 16 and self.selected:
                assert len(self.frames) < 4
                self.frames.append(len(self.serial) - sum(self.frames))
            if address == CLEAR + 16:
                assert not self.selected
            self.selected = address == CLEAR + 16
        if address == SSP + 8:
            assert self.selected and self.spi_phase == 1
            assert value == self.expected[len(self.serial)]
            self.serial.append(value)
        # Derive LPC43xx master states from the actual START, address,
        # data and STOP writes. A register read uses a repeated START.
        if address == I2C0 and value == 0x20:
            self.bus_state = 0x10 if self.bus_state else 0x08
            self.waiting = True
        elif address == I2C0 and value == 0x10:
            assert not self.waiting
            self.bus_state = 0
        elif address == I2C0 + 8:
            assert not self.waiting
            if self.bus_state in (0x08, 0x10):
                assert value == (0xC0 if self.bus_state == 0x08 else 0xC1)
                self.bus_state = 0x18 if value == 0xC0 else 0x40
            else:
                assert self.bus_state in (0x18, 0x28)
                self.bus_state = 0x28
            self.waiting = True
            assert len(self.clock_tx) < 165
            self.clock_tx.append(value)
        elif address == I2C0 + 0x18 and value == 8 and self.bus_state == 0x40 and not self.waiting:
            self.bus_state = 0x58
            self.waiting = True
        assert len(self.regs) < 512 and len(self.remaps) <= 2 and len(self.serial) <= 28
        self.regs[address] = value

    def cpu(self, m0):
        self.m0 = m0
        self.read_error = None
        u = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        u.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M0 if m0 else UC_CPU_ARM_CORTEX_M4)
        # No host peripherals are accessed. Only the listed register pages
        # exist and ordinary writes update a bounded dictionary.
        for page in (
            0x40002000,
            0x40006000,
            0x40043000,
            0x40050000,
            0x40051000,
            0x40053000,
            SSP,
            0x40086000,
            I2C0,
            I2C1,
            0x400F0000,
            0x400F6000,
            0xE0001000,
            0xE000E000,
        ):
            u.mmio_map(page, 4096, self.read, page, self.write, page)
        u.mem_map(0x20000000, 0x4000, RW)
        u.mem_write(CONFIG, b"\xa5" * 0x3000)
        u.mem_map(PEER, 0x4000, RW if not m0 else RW | UC_PROT_EXEC)
        return u


def run(board, u, base, wait):
    sp, pc = struct.unpack("<II", u.mem_read(base, 8))
    u.reg_write(UC_ARM_REG_SP, sp)
    u.emu_start(pc, wait, count=INSTRUCTIONS)
    if board.read_error:
        raise board.read_error
    assert u.reg_read(UC_ARM_REG_PC) == wait, hex(u.reg_read(UC_ARM_REG_PC))


def clock_program(config, trace):
    # Registers 15..92 and 149..170 come from the table selected at read 1.
    table = config[260:440] if trace[1] & 16 else config[440:620]
    status_read = bytes.fromhex("c0 00 c1")
    return (
        PROBE_TX
        + bytes.fromhex("c0 03 ff c0 bb c0 c0 10")
        + b"\x80" * 8
        + bytes.fromhex("c0 b7 92")
        + status_read * 2
        + b"\xc0\x0f"
        + table[15:93]
        + b"\xc0\x95"
        + table[149:171]
        + status_read
        + bytes.fromhex("c0 b1 ac c0 03 7e")
        + status_read
    )


def start(m4, m0, board):
    symbols, payload, wait = m4
    u = board.cpu(False)
    # The zero alias stays fixed. Verify both requested remaps and the
    # actual SRAM copy separately, without simulating ROM or bus timing.
    u.mem_map(0, 0x10000, RX)
    u.mem_write(0, payload[: symbols["_etext"]])
    u.mem_map(SRAM, 0x10000, RW)
    u.mem_map(0x10080000, 0x12000, RW)
    u.mem_write(0x10080000, b"\xa5" * 0x12000)
    u.mem_map(FLASH + 0x20000, 4096, UC_PROT_READ)
    u.mem_write(FLASH + 0x20000, maintenance.CALIBRATION)
    seen = bytearray(620)
    if board.changed is not None:
        payload = bytearray(payload)
        payload[symbols["_etext"] + board.changed] ^= 1

    def flash_read(_u, address, size, _data):
        assert address + size <= len(payload), (address, size)
        offset = address - symbols["_etext"]
        if offset >= 0:
            seen[offset : offset + size] = b"\x01" * size
        return int.from_bytes(payload[address : address + size], "little")

    def flash_write(_u, address, size, _value, _data):
        raise AssertionError(f"unexpected flash write at {address:#x} ({size} bytes)")

    u.mmio_map(FLASH, 0x10000, flash_read, None, flash_write, None)
    run(board, u, 0, symbols["error_wait"] if board.error else wait)
    assert board.remaps == [FLASH, SRAM]
    assert u.mem_read(SRAM, symbols["_etext"]) == payload[: symbols["_etext"]]
    assert board.bias[:2] == [CLEAR, DIR]
    assert int.from_bytes(u.mem_read(symbols["r2_boot_fault"], 4), "little") == board.error
    assert board.regs.get(DMA_CONFIG, 0) == 0
    assert int.from_bytes(u.mem_read(symbols["r2_live_io"], 4), "little") == int(
        board.error in (0, 11, 12)
    )
    program = clock_program(payload[-620:], board.trace)
    if board.error:
        assert u.reg_read(UC_ARM_REG_PRIMASK) == 1
        assert (PEER_MAP in board.regs) == (board.fault == "peer")
        if board.fault == "peer":
            assert board.regs[CTRL1] & (1 << 24)  # release withdrawn
        assert USB_CMD not in board.regs and not board.serial
        if board.error == 1:
            assert not any(seen) and u.mem_read(CONFIG, PIPE - CONFIG) == b"\xa5" * (PIPE - CONFIG)
            assert board.clock_tx in (PROBE_TX[:6], PROBE_TX)
        elif board.error == 2:
            assert all(seen) and board.clock_tx == PROBE_TX and "pll1" not in board.polls
        elif board.fault in CLOCK_FAULTS:
            assert "pll1" not in board.polls
            if board.bus_cut:
                stop, _ = board.bus_cut
                assert board.polls["i2c"] == (I2C_LIMIT if board.fault == "i2c" else 1)
                assert board.regs[I2C0 + 0x18] == 0x68  # request controller disable
            else:
                # Stop at the offending read, without trying the other table.
                if board.fault == "lost":
                    mask = 0x08 if board.trace[1] & 0x10 else 0x10
                    sample = next(i for i in range(1, 4) if board.trace[i] & mask)
                elif board.fault == "initializing":
                    sample = next(i for i, value in enumerate(board.trace) if value & 0x80)
                else:
                    assert board.fault == "unlocked"
                    sample = 3
                assert len(board.clock) == 3 - sample
                stop = STATUS_END[sample]
            assert board.clock_tx == program[:stop]
        else:
            assert board.polls[board.fault] == limit(board.fault)
        return
    assert all(seen) and not board.clock
    # Pinned NOS layout: default IF and three expansion pointers. The
    # fixture correction is too small to change the integer crystal rate.
    expected = bytearray(payload[symbols["_etext"] :])
    struct.pack_into("<I", expected, 80, 5_000_000)
    for offset, target in ((120, 140), (128, 188), (136, 260)):
        struct.pack_into("<I", expected, offset, CONFIG + target)
    assert u.mem_read(CONFIG, len(seen)) == expected
    assert board.clock_tx == program and not board.waiting and board.bus_state == 0
    observed = bytearray(board.trace)
    observed[1] &= 16
    assert u.mem_read(symbols["si5351c_read"], 4) == observed
    assert u.mem_read(CONFIG + len(seen), PIPE - CONFIG - len(seen)) == bytes(
        PIPE - CONFIG - len(seen)
    )
    assert u.mem_read(PIPE, 72) == bytes(72)
    assert board.regs[PEER_MAP] == PEER
    peer_symbols, peer, wait = m0
    assert u.mem_read(PEER, len(peer)) == peer
    v = board.cpu(True)
    v.mem_write(CONFIG, bytes(u.mem_read(CONFIG, 0x3000)))
    v.mem_write(PEER, bytes(u.mem_read(PEER, 0x4000)))
    # ROM_IAP_UNDEF_ADDR selects the pinned serial flash fallback.
    v.mem_map(0x10400000, 4096, UC_PROT_READ)
    v.mem_write(0x10400100, struct.pack("<I", 0x12345678))
    run(board, v, PEER, peer_symbols["error_wait"] if board.peer_error else wait)
    reason = int.from_bytes(v.mem_read(peer_symbols["r2_boot_fault"], 4), "little")
    assert reason == board.peer_error and not board.selected
    assert int.from_bytes(v.mem_read(peer_symbols["r2_live_io"], 4), "little") == int(not reason)
    frames = [5] * board.polls["flash-id"]
    if not reason or board.fault in ("flash-tx", "flash-busy", "flash-rx"):
        frames.append(12 if board.fault == "flash-tx" else 13)
    assert board.frames == frames
    if reason:
        assert v.reg_read(UC_ARM_REG_PRIMASK) == 1
        assert not (board.regs.get(USB_CMD, 0) & 1)
        assert board.polls[board.fault] == limit(board.fault)
        if board.fault == "flash-id":
            assert board.serial == READ_ID * 3
        elif board.fault.startswith("flash-"):
            assert board.serial == (
                board.expected[:-1] if board.fault == "flash-tx" else board.expected
            )
        else:
            assert not board.serial
        return
    assert board.regs[USB_CMD] & 1
    assert board.serial == board.expected
    assert all(
        board.polls[name] >= (1 if name == "flash-id" else 3) for name in (*M4_FAULTS, *M0_FAULTS)
    )
    if board.late:
        assert board.polls[board.late] == limit(board.late)


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/check_startup.py ARM_SOURCE (assertions required)")
    source = Path(sys.argv[1]).resolve()
    four = image(source, "airspy_rom_to_ram")
    zero = image(source, "airspy_m0")
    start(four, zero, Board())
    start(four, zero, Board(trace=(0, 0, 0, 0)))
    for index in range(len(PROBE)):
        start(four, zero, Board(bad_probe=index))
    # Stall or return the wrong master state at START, repeated START,
    # address, data and RX boundaries, including late during programming.
    for event in (
        (0, 0x08),
        (24, 0x08),
        (25, 0x18),
        (48, 0x10),
        (49, 0x40),
        (49, 0x58),
        (64, 0x28),
        (165, 0x58),
    ):
        start(four, zero, Board(bus_cut=event, fault="i2c"))
        start(four, zero, Board(bus_cut=event, fault="i2c-state"))
        start(four, zero, Board(bus_cut=event, late="i2c"))
    for index in range(4):
        trace = [0] * 4
        trace[index] = 0xFF if index == 1 else 0x80
        start(four, zero, Board(trace=trace, fault="initializing"))
    for trace in ((0, 0, 16, 0), (0, 0, 0, 16)):
        start(four, zero, Board(trace=trace, fault="lost"))
    # LOS_XTAL matters only when the second read selects the R2 TCXO.
    # Even a newly present external signal cannot replace a failed TCXO.
    for trace in ((0x11, 0x19, 0x11, 0x11), (0x11, 0x11, 0x19, 0x11), (0x11, 0x11, 0x11, 0x09)):
        start(four, zero, Board(trace=trace, fault="lost"))
    start(four, zero, Board(trace=(0x19, 0x11, 0x11, 0x11)))
    start(four, zero, Board(trace=(0x09, 0x09, 0x09, 0x09)))
    for trace in ((0, 0, 0, 32), (0, 0, 0, 64), (16, 16, 16, 80)):
        start(four, zero, Board(trace=trace, fault="unlocked"))
    # PLLs may settle during programming. A newly arrived input cannot
    # switch the crystal table, where PLL A is deliberately unused.
    start(four, zero, Board(trace=(16, 0, 0x60, 0)))
    start(four, zero, Board(trace=(0, 16, 0x70, 0x20)))
    for offset in (0, 4, 116, 118, 124, 126, 132, 134, 140, 188, 260, 440, 619):
        start(four, zero, Board(changed=offset))
    for name in (*M4_FAULTS, *M0_FAULTS):
        start(four, zero, Board(fault=name))
        start(four, zero, Board(late=name, flash_id=0x15 if name == "flash-id" else 0x13))
    print(
        "Linked preview: 36 simulated starts, 67 firmware stops and no external stops. No physical boot."
    )
