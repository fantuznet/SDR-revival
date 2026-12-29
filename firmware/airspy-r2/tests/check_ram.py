# SPDX-License-Identifier: GPL-3.0-or-later
"""Execute the two R2 queue halves in volatile SRAM. No boot ROM, flash, MMIO or USB."""

import cmath
import ctypes
import io
import json
import math
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from check_m4 import BLOCK, reference
from check_source import clock_source
from unicorn import (
    UC_ARCH_ARM,
    UC_HOOK_MEM_READ,
    UC_MODE_MCLASS,
    UC_MODE_THUMB,
    UC_PROT_EXEC,
    UC_PROT_READ,
    UC_PROT_WRITE,
    Uc,
    UcError,
)
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_PRIMASK,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_SP,
    UC_CPU_ARM_CORTEX_M0,
    UC_CPU_ARM_CORTEX_M4,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build
import observations

HERE = Path(__file__).resolve().parent
M4, M0 = 0x10000000, 0x2000C000
ADC, PIPE = 0x20004000, 0x20001C00
RW = UC_PROT_READ | UC_PROT_WRITE
RX = UC_PROT_READ | UC_PROT_EXEC
MASK = 0xFFFFFFFF


def usb(stages):
    # Leave 8 KiB below staging for M4 state in the 72 KiB local SRAM.
    # The linked preview keeps its original AHB allocation.
    return {2: 0x20008000, 4: 0x10082000, 6: 0x10082000}[stages]


def check_reservation(addresses, segments):
    # The ordinary cross-link is never executed here. Check that a future
    # full-size M4 would leave room for the SRAM candidate.
    start = usb(4)
    assert addresses["_ebss"] <= start
    assert all(seg.vma + seg.memory <= start for seg in segments)
    assert addresses["_stack"] - (start + 6 * BLOCK) >= 0x3000


def validate(base, entry, segments, names, stages):
    text, state = segments
    assert text.vma == text.lma == base and text.flags == 5
    assert len(text.data) == text.memory <= 0x3000
    assert state.vma == state.lma == base + 0x3000 and state.flags == 6
    assert not state.data and state.memory <= 0x1000
    assert entry == (names["lab_init"] | 1)
    assert names["r2_usb_base"] == usb(stages)
    assert names["r2_adc_base"] == ADC and names["cm4_data_share"] == PIPE
    for name, address in names.items():
        if name.startswith("lab_"):
            assert base <= address < base + text.memory
    return text.data


def link(work, base, stages):
    cpu = "cortex-m4" if base == M4 else "cortex-m0"
    path = work / cpu
    flags = [
        f"-mcpu={cpu}",
        "-mthumb",
        "-std=c11",
        "-O2",
        "-ffreestanding",
        "-fno-builtin",
        "-nostdlib",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-Wpedantic",
        f"-DR2_SRAM_LAB={stages}",
        f"-Wl,--defsym=lab_base={base},--defsym=lab_stages={stages}",
        "-Wl,--build-id=none,-z,max-page-size=4096,-T,ram_probe.ld",
    ]
    if base == M4:
        flags.extend(["-DLAB_M4", "-I", work, "test_clock.c", "-lgcc"])
    subprocess.run(
        ["arm-none-eabi-gcc", *flags, "ram_probe.c", "-o", path], cwd=HERE, check=True, timeout=30
    )
    assert path.stat().st_size < 1 << 20
    output = subprocess.check_output(
        ["arm-none-eabi-nm", "--defined-only", path], text=True, timeout=10
    )
    names = {}
    for line in output.splitlines():
        value, kind, name = line.split()
        assert name not in build.FORBIDDEN
        if kind != "A" or not name.startswith("lab_"):
            names[name] = int(value, 16)
    entry, segments = build.load_segments(path.read_bytes())
    code = validate(base, entry, segments, names, stages)
    # A relocated load address (including flash-to-RAM copy), W+X, oversized
    # state and a wrong entry must each fail independently before execution.
    text, state = segments
    for start, first, second in (
        (entry, text._replace(lma=0x80000000), state),
        (entry, text._replace(flags=7), state),
        (entry, text, state._replace(memory=4097)),
        (0, text, state),
    ):
        try:
            validate(base, start, [first, second], names, stages)
        except AssertionError:
            continue
        raise AssertionError("accepted invalid lab ELF")
    return names, code


class Core:
    def __init__(self, base, image, shared, stages):
        self.names, code = image
        self.shared = shared  # keep both backing buffers alive until CPU destruction
        self.sp = build.STACKS["airspy_rom_to_ram" if base == M4 else "airspy_m0"]
        self.stop = base + 0x2FFE
        u = self.u = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        u.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M4 if base == M4 else UC_CPU_ARM_CORTEX_M0)
        u.mem_map(base, 0x3000, RX)
        u.mem_write(base, code)
        u.mem_map(base + 0x3000, 0x1000, RW)
        u.mem_map(self.sp & ~4095, 0x1000, RW)
        u.mem_map_ptr(PIPE & ~4095, 4096, RW, ctypes.addressof(shared[0]))
        u.mem_map_ptr(
            usb(stages),
            stages * BLOCK,
            RW if base == M4 else UC_PROT_READ,
            ctypes.addressof(shared[1]),
        )
        if base == M4:
            u.mem_map(ADC, 2 * BLOCK, UC_PROT_READ)
        # Check isolation in the actual mapped CPU. No boot aliases, ROM,
        # SPIFI, flash calibration sector or peripheral registers are mapped.
        for address in (0, 0x10400000, 0x40002000, 0x40006000, 0x80000000, 0x80020000):
            try:
                u.mem_read(address, 1)
            except UcError:
                continue
            raise AssertionError("unexpected mapping")
        if base == M4:
            corrections(self)
        self.call("init")

    def call(self, name, arg=0, second=0):
        u = self.u
        u.reg_write(UC_ARM_REG_SP, self.sp)
        u.reg_write(UC_ARM_REG_LR, self.stop | 1)
        u.reg_write(UC_ARM_REG_R0, arg)
        u.reg_write(UC_ARM_REG_R1, second)
        u.emu_start(self.names["lab_" + name] | 1, self.stop, count=32000)
        assert u.reg_read(UC_ARM_REG_PC) == self.stop and u.reg_read(UC_ARM_REG_SP) == self.sp
        assert not u.reg_read(UC_ARM_REG_PRIMASK)
        return u.reg_read(UC_ARM_REG_R0)


# A deliberate gap of four blocks advances this test carrier by a quarter
# cycle modulo 2*pi. A contiguous timeline would hide a 90 degree phase slip.
OMEGA = math.tau * (0.25 + 1 / 65536)


def tone(start):
    samples = [2048 + round(1800 * math.cos(OMEGA * i)) for i in range(start, start + 4096)]
    return struct.pack("<4096H", *samples)


def phase(data, packed, start):
    if packed:
        samples = []
        for x, y, z in struct.iter_unpack("<III", data):
            word = (x << 64) | (y << 32) | z
            samples.extend((word >> shift) & 4095 for shift in range(84, -1, -12))
    else:
        samples = struct.unpack("<4096H", data)
    assert len(samples) == 4096
    return cmath.phase(
        sum(
            (sample - 2048) * cmath.exp(-1j * OMEGA * (start + i))
            for i, sample in enumerate(samples)
        )
    )


def corrections(core):
    # Independent integer oracle for 25 MHz, exactly 40 ppb per Hz. Include
    # half-Hz ties, absent calibration and CLKIN loss before/after selection.
    for ppb in (-1000, -60, -40, -21, -20, -19, 0, 19, 20, 21, 40, 60, 1000):
        for flags in range(32):
            inherited = core.call("clock", flags, ppb & MASK)
            nearest = core.call("nearest")
            applied = ppb if flags & 16 and flags & 1 else 0
            delta = (abs(applied) + 20) // 40
            assert nearest == 25_000_000 + (-delta if applied < 0 else delta)
            assert abs((nearest - 25_000_000) * 40 - applied) <= 20
            # C integer division truncates toward zero, even below a negative tie.
            biased = applied + 20
            magnitude = abs(biased) // 40
            assert inherited == 25_000_000 + (-magnitude if biased < 0 else magnitude)
            if applied == -1000:
                assert inherited == 24_999_976 and nearest == 24_999_975


def exercise(images, stages, packed, carrier):
    shared = (ctypes.create_string_buffer(4096), ctypes.create_string_buffer(stages * BLOCK))
    m4, m0 = (Core(base, images[base], shared, stages) for base in (M4, M0))
    rng = random.Random(4370)
    trace = [{"source": "simulated", "iq_rate": 10_000_000}]
    expected = []
    first = 0
    # The same cold-boot images must also start from zero after quarantine.
    assert m0.call("poll") == 0
    assert bytes(m4.u.mem_read(PIPE, 16)) == struct.pack("<4I", 0, 0, 1, 1)
    assert not any(shared[1].raw)
    ticket = MASK - 1
    m4.u.mem_write(PIPE, struct.pack("<II", ticket, ticket))

    if stages == 6:
        # Position the independent cursors at the matching pre-wrap state.
        m4.u.mem_write(PIPE + 120, struct.pack("<II", ticket % 6, ticket % 6))

    def capture(accept=True):
        nonlocal first
        half = first // 4096 % 2
        data = tone(first) if carrier else rng.randbytes(BLOCK)
        m4.u.mem_write(ADC + half * BLOCK, data)
        if accept:
            expected.append((first, reference(data, packed)))
        first += 4096
        assert m4.call("capture", half, packed) == (ticket + len(expected)) & MASK

    def deliver():
        nonlocal ticket
        index = ticket % stages
        addr = m0.call("poll")
        assert addr == usb(stages) + BLOCK * index
        marker, data = expected.pop(0)
        assert m0.call("length") == len(data) << 16 | 0x8080
        pages = [m0.call("page", i) for i in range(5)]
        assert pages == [addr, addr + 4096, 0, 0, 0]
        payload = m0.u.mem_read(pages[0], 4096) + m0.u.mem_read(pages[1], len(data) - 4096)
        assert payload == data
        if carrier:
            assert abs(phase(payload, packed, marker)) < 0.002
            if len(trace) == stages + 1:
                naive = (len(trace) + 1) * 4096  # count warmup but ignore missing samples
                assert abs(phase(payload, packed, naive) - math.pi / 2) < 0.002
        epoch, size, sequence = struct.unpack("<III", m0.u.mem_read(PIPE + 28 + index * 12, 12))
        assert epoch == 1 and size == len(data)
        trace.append(dict(t_ns=first * 50, epoch=epoch, sequence=sequence, first_sample=marker))
        assert m0.call("finish") == 0
        ticket += 1  # independent unbounded oracle across the 32-bit wrap
        assert struct.unpack("<I", m4.u.mem_read(PIPE + 4, 4))[0] == ticket & MASK

    capture(False)
    capture(False)
    for _ in range(stages):
        capture()
        assert m0.call("poll")  # first descriptor stays active throughout
    frozen = shared[1].raw
    for _ in range(3):
        capture(False)
        assert shared[1].raw == frozen
    while expected:
        deliver()

    # A DMA lap at the midpoint of the copy leaves a draft but no publication.
    def lap(u, *args):
        u.mem_write(m4.names["dma"] + 8, struct.pack("<I", 1))

    midpoint = ADC + (first // 4096 % 2) * BLOCK + BLOCK // 2
    hook = m4.u.hook_add(UC_HOOK_MEM_READ, lap, begin=midpoint, end=midpoint + 3)
    capture(False)
    m4.u.hook_del(hook)
    assert m0.call("poll") == 0
    capture()
    deliver()
    counters = struct.unpack("<5I", m0.u.mem_read(PIPE + 28 + 12 * stages, 20))
    assert counters == (stages + 5, 3, 1, 2, 0)
    report = observations.analyse(io.BytesIO(b"\n".join(json.dumps(r).encode() for r in trace)))
    assert report["missing_real_samples_between_markers"] == 4 * 4096
    assert report["events"]["skipped_observations"] == 4
    # Discard a full ring of old unsubmitted stages, then quarantine a short
    # transfer. Only teardown and a fresh set of SRAM banks clears this run.
    for _ in range(stages):
        capture()
    m4.call("restart")
    m0.call("init")
    assert m0.call("poll") == 0
    ticket += stages
    expected.clear()
    capture(False)
    capture(False)
    capture()
    assert m0.call("poll") == usb(stages) + BLOCK * (ticket % stages)
    assert m0.call("finish", 1 << 16) == 3
    assert m0.call("finish") == 3 and m0.call("poll") == 0
    assert struct.unpack("<I", m4.u.mem_read(PIPE + 4, 4))[0] == ticket & MASK


def main():
    if not __debug__:
        raise SystemExit("RAM probe needs assertions")
    if len(sys.argv) != 2:
        raise SystemExit("usage: check_ram.py ARM_SOURCE")
    root = Path(sys.argv[1])
    addresses, segments, _ = build.inspect_elf(root, "airspy_rom_to_ram")
    check_reservation(addresses, segments)
    core = (root / "common/airspy_core.c").read_text()
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "clock.inc").write_text(clock_source(core))
        for stages in (2, 4, 6):
            images = {base: link(Path(tmp), base, stages) for base in (M4, M0)}
            for packed in (False, True):
                for carrier in (False, True):
                    exercise(images, stages, packed, carrier)
            print(f"SRAM probe: {stages} stages, raw and packed, 4 isolated cold runs passed.")
        print("416 clock cases per run. At -1000 ppb, inherited -24 Hz and nearest -25 Hz.")
        print("Carrier fixture: gap of 16384 samples, phase error below 0.002 rad with markers.")


if __name__ == "__main__":
    main()
