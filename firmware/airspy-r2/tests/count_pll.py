# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional isolated PLL comparison. Requires compare_pll.py, an ARM toolchain and Unicorn."""

import argparse
import ctypes
import struct
import subprocess
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

from compare_pll import (
    BANDS,
    IFS,
    POST,
    compile_host,
    divider,
    reference,
    samples,
    sources,
)
from unicorn import (
    UC_ARCH_ARM,
    UC_HOOK_CODE,
    UC_MODE_MCLASS,
    UC_MODE_THUMB,
    UC_PROT_EXEC,
    UC_PROT_READ,
    UC_PROT_WRITE,
    Uc,
)
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_SP,
    UC_CPU_ARM_CORTEX_M0,
)

BASE = 0x10000
STOP = 0x1F000
DATA = 0x20000000
TOOL = "arm-none-eabi-"


def build(tmp, code):
    elf = tmp / "pll.elf"
    raw = tmp / "pll.bin"
    subprocess.run(
        [
            TOOL + "gcc",
            "-Os",
            "-std=gnu99",
            "-mcpu=cortex-m0",
            "-mthumb",
            "-ffreestanding",
            "-nostdlib",
            f"-Wl,-Ttext={BASE:#x},-e,r820t_set_pll",
            "-x",
            "c",
            "-",
            "-o",
            elf,
            "-lgcc",
        ],
        input=code.removesuffix(POST),
        text=True,
        check=True,
        timeout=15,
    )
    subprocess.run(
        [TOOL + "objcopy", "-O", "binary", "-j", ".text", elf, raw],
        check=True,
        timeout=10,
    )
    symbols = subprocess.check_output([TOOL + "nm", elf], text=True, timeout=10).splitlines()
    (entry,) = [int(s.split()[0], 16) for s in symbols if s.endswith(" T r820t_set_pll")]
    print("uidiv", any(s.endswith(" __aeabi_uidiv") for s in symbols), end=" ")
    return entry, raw.read_bytes()


def replay(tmp, rev, code):
    native = compile_host(tmp, rev, code)
    entry, image = build(tmp, code)
    assert BASE <= entry < BASE + len(image) < STOP
    cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    cpu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M0)
    cpu.mem_map(BASE, 65536, UC_PROT_READ | UC_PROT_EXEC)
    cpu.mem_write(BASE, image)
    cpu.mem_map(DATA, 65536, UC_PROT_READ | UC_PROT_WRITE)
    count = 0

    def step(*args):
        nonlocal count
        count += 1

    cpu.hook_add(UC_HOOK_CODE, step)
    for ppb in (0, -1000, 1000):
        xtal = reference(ppb)
        counts = []
        for offset in IFS:
            for rf in sorted(set(samples(offset)[::10]) | set(BANDS)):
                lo = rf + offset
                if not divider(lo):
                    continue
                out = (ctypes.c_uint32 * 8)()
                assert native(rf, offset, xtal, out) == 0
                cpu.mem_write(DATA, struct.pack("<III", xtal, 100_000_000, offset) + bytes(40))
                cpu.reg_write(UC_ARM_REG_R0, DATA)
                cpu.reg_write(UC_ARM_REG_R1, lo)
                cpu.reg_write(UC_ARM_REG_LR, STOP | 1)
                cpu.reg_write(UC_ARM_REG_SP, DATA + 65536)
                count = 0
                cpu.emu_start(entry | 1, STOP, count=2048)
                assert cpu.reg_read(UC_ARM_REG_PC) == STOP and cpu.reg_read(UC_ARM_REG_R0) == 0
                regs = cpu.mem_read(DATA + 12, 32)
                assert [regs[i] for i in (0x10, 0x12, 0x14, 0x15, 0x16)] == list(out[3:])
                counts.append(count)
        assert len(counts) == 387
        print(
            f"{rev} ppb={ppb} n={len(counts)} instructions min/mean/max={min(counts)}/{mean(counts):.2f}/{max(counts)}"
        )


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions must be enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stock-only", action="store_true", help="use the lab ARM source tree")
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        for rev, code in sources(args.root, stock_only=args.stock_only):
            replay(Path(tmp), rev, code)
