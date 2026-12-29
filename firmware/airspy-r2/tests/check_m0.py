# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay USB completion tokens in the actual linked M0 callback. No USB device."""

import struct
import sys
from pathlib import Path

from unicorn import UC_ARCH_ARM, UC_MODE_MCLASS, UC_MODE_THUMB, UC_PROT_READ, UC_PROT_WRITE, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_SP,
    UC_CPU_ARM_CORTEX_M0,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build

# ARM32 layout of the pinned common/usb_queue.h and common/usb_type.h.
# The endpoint definition, queue pointers and pool count come from the ELF.
CALLBACK, ADDRESS = 36, 16
TOKEN, OWNER = 64 + 4, 100  # dTD aligned to 64, then length and queue pointer
ACTIVE, ERRORS, IOC = 0x80, 0x68, 0x8000
RETURN = 0x20000000


def exercise(root):
    symbols, segments, _ = build.inspect_elf(root, "airspy_m0")
    cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    cpu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M0)
    cpu.mem_map(RETURN, 0x2000, UC_PROT_READ | UC_PROT_WRITE)
    cpu.mem_map(0x2000C000, 0x4000)
    for segment in segments:
        if segment.data:
            cpu.mem_write(segment.vma, segment.data)

    def read(address):
        return int.from_bytes(cpu.mem_read(address, 4), "little")

    def write(address, value):
        cpu.mem_write(address, struct.pack("<I", value))

    queue = symbols["usb_endpoint_bulk_in_queue"]
    endpoint = read(queue)
    descriptor = read(queue + 8)
    callback = read(endpoint + CALLBACK)
    assert endpoint == symbols["usb_endpoint_bulk_in"] and read(endpoint + ADDRESS) == 0x81
    assert read(queue + 4) == 1 and descriptor == symbols["usb_endpoint_bulk_in_transfers"]
    assert callback == symbols["r2_complete"] | 1
    diag = symbols["r2_diag"]
    retired = symbols["cm4_data_share"] + 4
    top = symbols["_stack"]

    def invoke(entry, argument=0):
        cpu.reg_write(UC_ARM_REG_SP, top)
        cpu.reg_write(UC_ARM_REG_LR, RETURN | 1)
        cpu.reg_write(UC_ARM_REG_R0, argument)
        cpu.emu_start(entry, RETURN, count=256)
        assert cpu.reg_read(UC_ARM_REG_PC) == RETURN and cpu.reg_read(UC_ARM_REG_SP) == top
        return cpu.reg_read(UC_ARM_REG_R0)

    def submit(token):
        # One pending transfer just before ticket rollover.
        write(queue + 8, 0)
        write(queue + 12, descriptor)
        write(descriptor + OWNER, queue)
        write(descriptor + TOKEN, token)
        write(retired, 0xFFFFFFFF)
        cpu.mem_write(diag, struct.pack("<7I", 1, 0, 0, 0, 0xFFFFFFFF, 0, 0))

    cases = 0
    for residual in (0, 1, 6143, 6144, 8191, 8192, 32767):
        for status in range(256):
            token = (residual << 16) | IOC | status
            submit(token)
            invoke(callback, endpoint)
            invoke(callback, endpoint)  # duplicate notification cannot retire another slot
            fault = 0
            if not status & ACTIVE:
                if status & ERRORS:
                    fault = 2  # R2_USB_ERROR
                elif residual:
                    fault = 3  # R2_SHORT_TRANSFER
            released = not (status & ACTIVE or fault)
            assert read(diag + 24) == fault and read(diag + 20) == (token if fault else 0)
            assert read(diag + 4) == int(released)
            assert read(retired) == (0 if released else 0xFFFFFFFF)
            assert read(queue + 8) == (descriptor if released else 0)
            assert read(queue + 12) == (0 if released else descriptor)
            cases += 1
    # Client stop can reclaim the software descriptor before the completion
    # interrupt. Model the post-flush queue, without claiming hardware drain.
    idle = symbols["r2_idle"] | 1
    for observed in (True, False):
        submit(IOC)
        if observed:
            invoke(callback, endpoint)
        write(queue + 8, descriptor)
        write(queue + 12, 0)
        assert invoke(idle) == observed
        invoke(callback, endpoint)  # late notification cannot undo quarantine
        assert invoke(idle) == observed
        assert read(retired) == (0 if observed else 0xFFFFFFFF)
        assert read(diag + 24) == (0 if observed else 5)  # R2_UNCONFIRMED_FLUSH
    print("M0 restart check passed. Missing completion keeps the slot quarantined.")
    print(f"Linked M0 EP1 callback passed {cases} token cases including duplicate notifications.")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled")
    exercise(Path(sys.argv[1]))
