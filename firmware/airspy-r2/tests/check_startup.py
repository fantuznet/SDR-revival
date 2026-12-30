# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay the linked, flash-dependent preview. Separate from the SRAM-only probes."""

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
USB_CMD = 0x40006140
I2C0, I2C1, SSP = 0x400A1000, 0x400E0000, 0x40083000
DIR, SET, CLEAR, BIAS = 0x400F6004, 0x400F6204, 0x400F6284, 1 << 13
RW, RX = UC_PROT_READ | UC_PROT_WRITE, UC_PROT_READ | UC_PROT_EXEC
# Test limits, not device timing. A missing response cannot hang the runner.
POLL_LIMIT, PLL_LIMIT = 32, 65536
PLL_FAULTS = {"pll1": 3, "usb-unlock": 4, "usb-lock": 5}
PROBE = [0x55, 0x99, 0xAA, 0xFF]
PROBE_TX = b"".join(bytes([0xC0, 9, value, 0xC0, 9, 0xC1]) for value in PROBE)
READ_ID = [0xAB] + [0xFF] * 4
READ_SERIAL = [0x4B] + [0xFF] * 12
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
    if name == "airspy_rom_to_ram":
        symbols["error_wait"] = wait_address(elf, "r2_boot_stop")
        # The pinned R2 configuration, including the expansion arrays,
        # must be the only object after .text in this preview.
        assert symbols["_etext"] == symbols["airspy_nos_conf"] == len(payload) - 620
        assert zlib.crc32(payload[-620:]) == 0xF820B338
    return symbols, payload, wait_address(elf, "main")


class Stalled(Exception):
    """The external observer stopped a simulated hardware wait."""


class Board:
    def __init__(self, fault=None, external=False, bad_probe=None, late=None, changed=None):
        self.fault = fault
        self.stalled = None
        self.late = late
        self.error = PLL_FAULTS.get(fault, 0)
        self.changed = changed
        if changed is not None:
            self.error = 2
        if bad_probe is not None or fault == "i2c":
            self.error = 1
        self.clock_tx = bytearray()
        self.polls = Counter()
        self.regs = {}
        self.remaps = []
        self.bias = []
        self.serial = []
        self.status = 0 if external else 16
        self.clock = PROBE + [self.status] * 4
        if bad_probe is not None:
            self.clock[bad_probe] ^= 1

    def ready(self, name):
        self.polls[name] += 1
        if name in PLL_FAULTS:
            assert self.polls[name] <= PLL_LIMIT, name
        elif self.polls[name] > POLL_LIMIT:
            raise Stalled(name)
        return name != self.fault and self.polls[name] >= (PLL_LIMIT if name == self.late else 3)

    def read(self, u, offset, size, page):
        try:
            return self.read_register(page + offset)
        except Stalled as exc:
            # Unicorn's native callback still needs an integer on exit.
            self.stalled = exc
            u.emu_stop()
            return 0

    def read_register(self, address):
        if self.fault == "i2c":
            if address == I2C0:
                self.polls["i2c"] += 1
                return 0  # SI never asserted
            if address == I2C0 + 8:
                return self.regs[address]  # stale DAT despite driver timeout
        if address in (I2C0, I2C1):
            return 8  # SI, transaction complete
        if address == I2C0 + 8:
            return self.clock.pop(0)
        if address == PLL1:
            return int(self.ready("pll1"))
        if address == PLL_USB:
            if self.regs[USB_CONTROL] & 1:
                return int(not self.ready("usb-unlock"))
            return int(self.ready("usb-lock"))
        if address == RESET1:
            if PEER_MAP in self.regs:
                return (1 << 24) if self.ready("peer") else 0
            return (1 << 28) if self.ready("adc") else 0
        if address == RESET0 and self.regs.get(USB_CMD) is None and self.m0:
            return (1 << 17) if self.ready("usb-reset") else 0
        if address == USB_CMD and self.regs.get(address, 0) & 2 and self.ready("usb-controller"):
            self.regs[address] = 0
        if address == 0x400061B4:
            return 0  # endpoint flush completed
        if address == SSP + 12:
            return 6  # transmit room and received byte
        if address == SSP + 8:
            if self.fault == "flash-id":
                if len(self.serial) == 3 * len(READ_ID):
                    assert self.serial == READ_ID * 3
                    raise Stalled("flash-id")
                return 0
            if len(self.serial) == len(READ_ID):
                return 0x13
            return 0x42
        return self.regs.get(address, 0)

    def write(self, _u, offset, size, value, page):
        address = page + offset
        if address == REMAP:
            self.remaps.append(value)
        if address in (SET, DIR, CLEAR) and value & BIAS:
            self.bias.append(address)
            assert address != SET and self.bias[0] == CLEAR and len(self.bias) <= 4
        if address == USB_CMD and value & 1:
            assert self.serial == READ_ID + READ_SERIAL
        if address == SSP + 8:
            expected = READ_ID * 3 if self.fault == "flash-id" else READ_ID + READ_SERIAL
            assert value == expected[len(self.serial)]
            self.serial.append(value)
        if address == I2C0 + 8:
            assert len(self.clock_tx) < 165
            self.clock_tx.append(value)
        assert len(self.regs) < 512 and len(self.remaps) <= 2 and len(self.serial) <= 18
        self.regs[address] = value

    def cpu(self, m0):
        self.m0 = m0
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
    if board.stalled:
        raise board.stalled
    assert u.reg_read(UC_ARM_REG_PC) == wait, hex(u.reg_read(UC_ARM_REG_PC))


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
    if board.error:
        assert u.reg_read(UC_ARM_REG_PRIMASK) == 1
        assert PEER_MAP not in board.regs and USB_CMD not in board.regs and not board.serial
        if board.error == 1:
            assert not any(seen) and u.mem_read(CONFIG, PIPE - CONFIG) == b"\xa5" * (PIPE - CONFIG)
            assert board.clock_tx in (PROBE_TX[:6], PROBE_TX)
            if board.fault == "i2c":
                assert board.polls["i2c"] > 60_000
        elif board.error == 2:
            assert all(seen) and board.clock_tx == PROBE_TX and "pll1" not in board.polls
        else:
            assert board.polls[board.fault] == PLL_LIMIT
        return
    assert all(seen) and not board.clock
    # Pinned NOS layout: default IF and three expansion pointers. The
    # fixture correction is too small to change the integer crystal rate.
    expected = bytearray(payload[symbols["_etext"] :])
    struct.pack_into("<I", expected, 80, 5_000_000)
    for offset, target in ((120, 140), (128, 188), (136, 260)):
        struct.pack_into("<I", expected, offset, CONFIG + target)
    assert u.mem_read(CONFIG, len(seen)) == expected
    # Check actual clock generator programming as well as the observations.
    # Registers 15..92 and 149..170 come from the selected 180-byte table.
    table = expected[260:440] if board.status else expected[440:620]
    status_read = bytes.fromhex("c0 00 c1")
    assert board.clock_tx == (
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
    assert u.mem_read(symbols["si5351c_read"], 4) == bytes([board.status] * 4)
    assert u.mem_read(CONFIG + len(seen), PIPE - CONFIG - len(seen)) == bytes(
        PIPE - CONFIG - len(seen)
    )
    assert u.mem_read(PIPE, 72) == bytes(72)
    assert board.regs[PEER_MAP] == PEER
    _, peer, wait = m0
    assert u.mem_read(PEER, len(peer)) == peer
    v = board.cpu(True)
    v.mem_write(CONFIG, bytes(u.mem_read(CONFIG, 0x3000)))
    v.mem_write(PEER, bytes(u.mem_read(PEER, 0x4000)))
    # ROM_IAP_UNDEF_ADDR selects the pinned serial flash fallback.
    v.mem_map(0x10400000, 4096, UC_PROT_READ)
    v.mem_write(0x10400100, struct.pack("<I", 0x12345678))
    run(board, v, PEER, wait)
    assert board.regs[USB_CMD] & 1
    assert board.serial == READ_ID + READ_SERIAL
    assert all(
        board.polls[name] >= 3
        for name in (*PLL_FAULTS, "adc", "peer", "usb-reset", "usb-controller")
    )
    if board.late:
        assert board.polls[board.late] == PLL_LIMIT


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/check_startup.py ARM_SOURCE (assertions required)")
    source = Path(sys.argv[1]).resolve()
    four = image(source, "airspy_rom_to_ram")
    zero = image(source, "airspy_m0")
    start(four, zero, Board())
    start(four, zero, Board(external=True))
    for index in range(len(PROBE)):
        start(four, zero, Board(bad_probe=index))
    start(four, zero, Board(fault="i2c"))
    for offset in (0, 4, 116, 118, 124, 126, 132, 134, 140, 188, 260, 440, 619):
        start(four, zero, Board(changed=offset))
    for pll in PLL_FAULTS:
        start(four, zero, Board(fault=pll))
        start(four, zero, Board(late=pll))
    for stalled in ("adc", "peer", "usb-reset", "usb-controller", "flash-id"):
        test = Board(fault=stalled)
        try:
            start(four, zero, test)
        except Stalled as exc:
            assert exc.args == (stalled,)
            assert not (test.regs.get(USB_CMD, 0) & 1)
            assert stalled == "flash-id" or not test.serial
        else:
            raise AssertionError(f"expected an observer stop at {stalled}")
    print(
        "Linked preview: 5 simulated starts, 21 firmware stops and 5 external stops. No physical boot."
    )
