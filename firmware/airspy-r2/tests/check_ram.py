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
    UC_HOOK_CODE,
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
VECTORS = {M4: (69, 18), M0: (48, 24)}  # total entries, DMA / USB0 index
ADC, PIPE = 0x20004000, 0x20001C00
LLI = build.SHARED["adchs_data"]
RW = UC_PROT_READ | UC_PROT_WRITE
RX = UC_PROT_READ | UC_PROT_EXEC
MASK = 0xFFFFFFFF


def usb(stages):
    # Leave 8 KiB below staging for M4 state in the 72 KiB local SRAM.
    # The linked preview keeps its original AHB allocation.
    return {2: 0x20008000, 4: 0x10082000, 6: 0x10082000}[stages]


def state_base(base):
    return 0x10080000 if base == M4 else M0 + 0x3000


def check_reservation(addresses, segments):
    # The ordinary cross-link is never executed here. Check that a future
    # full-size M4 would leave room for the SRAM candidate.
    start = usb(4)
    assert addresses["_ebss"] <= start
    assert all(seg.vma + seg.memory <= start for seg in segments)
    assert addresses["_stack"] - (start + 6 * BLOCK) >= 0x3000


def validate(base, entry, segments, names, stages, reset=False):
    text, state = segments
    assert text.vma == text.lma == base and text.flags == 5
    assert len(text.data) == text.memory <= 0x2C00
    assert state.vma == state_base(base) and state.flags == 6
    assert state.lma == names["data_seed"] == (base + 0x2C00 if reset else state.vma)
    assert names["data_begin"] == state.vma and names["data_end"] == state.vma + len(state.data)
    assert 0 < len(state.data) <= 512
    assert state.memory <= 0x1000
    assert state.vma + len(state.data) <= names["lab_bss"]
    assert names["lab_bss"] < names["lab_bss_end"] == state.vma + state.memory
    assert names["lab_offer"] == PIPE + 128
    assert reset == ("lab_reset" in names)
    assert entry == (names["lab_reset" if reset else "lab_init"] | 1)
    begin, end = names["code_begin"], names["code_end"]
    count, irq = VECTORS[base]
    assert begin == base + (4 * count if reset else 0)
    assert begin < end <= base + text.memory and not end & 1
    if reset:
        assert stages == 4 and names["boot_record"] == PIPE + 160
        assert names["stream_record"] == PIPE + 208
        sp = build.STACKS["airspy_rom_to_ram" if base == M4 else "airspy_m0"]
        fault, handler = names["lab_fault"] | 1, names["lab_irq"] | 1
        assert sp == names["initial_sp"] and len({entry, fault, handler}) == 3
        expected = [sp, entry] + [fault] * (count - 2)
        expected[irq] = handler
        assert text.data[: 4 * count] == struct.pack(f"<{count}I", *expected)
    if base == M4:
        lli = names["adchs_dma_lli"]
        assert lli % 16 == 0
        if stages == 2:
            assert names["lab_bss"] <= lli <= names["lab_bss_end"] - 32
        else:
            assert lli == LLI == 0x20002000
    assert names["r2_usb_base"] == usb(stages)
    assert names["r2_adc_base"] == ADC and names["cm4_data_share"] == PIPE
    for name, address in names.items():
        if name.startswith("lab_") and name not in ("lab_bss", "lab_bss_end", "lab_offer"):
            assert begin <= address < end and not address & 1
    return text.data, state.data


def link(work, root, base, stages, *, reset=False):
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
    if reset:
        flags.extend(["-DLAB_RESET", "ram_reset.c", "-Wl,--entry=lab_reset"])
    if base == M4:
        flags.extend(["-DLAB_M4", "-I", work, "test_clock.c", "-lgcc"])
    else:
        flags.extend(["-isystem", root / "common", "-isystem", root / "libopencm3/include"])
    subprocess.run(
        ["arm-none-eabi-gcc", *flags, "ram_probe.c", "-o", path], cwd=HERE, check=True, timeout=30
    )
    assert path.stat().st_size < 1 << 20
    output = subprocess.check_output(
        ["arm-none-eabi-nm", "--defined-only", path], text=True, timeout=10
    )
    names = {}
    for line in output.splitlines():
        value, _kind, name = line.split()
        assert name not in build.FORBIDDEN
        if name not in ("lab_base", "lab_stages"):
            names[name] = int(value, 16)
    entry, segments = build.load_segments(path.read_bytes())
    code = validate(base, entry, segments, names, stages, reset)
    # A relocated load address (including flash-to-RAM copy), W+X, oversized
    # state and a wrong entry must each fail independently before execution.
    text, state = segments
    invalid = [
        (entry, text._replace(lma=0x80000000), state),
        (entry, text._replace(flags=7), state),
        (entry, text, state._replace(memory=4097)),
        (0, text, state),
    ]
    if reset:
        invalid.append((entry, text, state._replace(lma=0x80020000)))
        count, irq = VECTORS[base]
        for index in range(count):
            damaged = bytearray(text.data)
            damaged[index * 4] ^= 1
            invalid.append((entry, text._replace(data=bytes(damaged)), state))
        # Valid Thumb addresses routed to the wrong slot must also fail.
        for index, wrong in ((1, "lab_irq"), (2, "lab_reset"), (irq, "lab_fault")):
            damaged = bytearray(text.data)
            struct.pack_into("<I", damaged, index * 4, names[wrong] | 1)
            invalid.append((entry, text._replace(data=bytes(damaged)), state))
    for start, first, second in invalid:
        try:
            validate(base, start, [first, second], names, stages, reset)
        except AssertionError:
            continue
        raise AssertionError("accepted invalid lab ELF")
    return names, *code


class Core:
    def __init__(
        self, base, image, shared, stages, *, check_owner=None, preinstall=True, on_create=None
    ):
        self.check_owner = check_owner
        self.names, code, initial = image
        self.base, self.code, self.seed = base, code, initial
        self.shared = shared  # keep both backing buffers alive until CPU destruction
        self.sp = build.STACKS["airspy_rom_to_ram" if base == M4 else "airspy_m0"]
        self.stop = base + 0x2FFE
        u = self.u = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        # Register ownership before even the first mapping. Later setup
        # can fail without returning this partially constructed guest.
        if on_create is not None:
            on_create(self)
        u.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M4 if base == M4 else UC_CPU_ARM_CORTEX_M0)
        u.mem_map(base, 0x3000, RX if preinstall else UC_PROT_READ)
        u.mem_map(state_base(base), 0x1000, RW)
        u.mem_write(state_base(base), b"\xa5" * 4096)
        if preinstall:
            u.mem_write(base, code)
            u.mem_write(self.names["data_seed"], initial)
        # The emulator maps pages. Keep vectors, constants, padding and the
        # SRAM initializer out of the executable range even on shared pages.
        begin, end = self.names["code_begin"], self.names["code_end"]

        def guard(_u, address, size, _data):
            if address != self.stop and not (begin <= address and address + size <= end):
                raise ValueError(f"execution outside lab instructions at {address:#x}")

        if begin > base:
            u.hook_add(UC_HOOK_CODE, guard, begin=base, end=begin - 1)
        u.hook_add(UC_HOOK_CODE, guard, begin=end - 2, end=base + 0x2FFF)
        u.mem_map(self.sp & ~4095, 0x1000, RW)
        u.mem_write(self.sp & ~4095, b"\xa5" * 4096)
        u.mem_map_ptr(PIPE & ~4095, 4096, RW, ctypes.addressof(shared[0]))
        u.mem_map_ptr(
            usb(stages),
            stages * BLOCK,
            RW if base == M4 else UC_PROT_READ,
            ctypes.addressof(shared[1]),
        )
        if base == M4:
            u.mem_map(ADC, 2 * BLOCK, UC_PROT_READ)
            if stages != 2:
                u.mem_map(LLI, 4096, RW)
                u.mem_write(LLI, b"\xa5" * 4096)
        # Check isolation in the actual mapped CPU. No boot aliases, ROM,
        # SPIFI, flash calibration sector or peripheral registers are mapped.
        for address in (0, 0x10400000, 0x40002000, 0x40006000, 0x80000000, 0x80020000):
            try:
                u.mem_read(address, 1)
            except UcError:
                continue
            raise AssertionError("unexpected mapping")

    def require_live(self):
        if self.check_owner is not None:
            self.check_owner()

    def vector(self, index):
        """Check the whole live reset image before any synthetic dispatch."""
        self.require_live()
        if (
            "lab_reset" not in self.names
            or type(index) is not int
            or not 1 <= index < VECTORS[self.base][0]
        ):
            raise ValueError("invalid lab vector index")
        if (
            self.u.mem_read(self.base, len(self.code)) != self.code
            or self.u.mem_read(self.names["data_seed"], len(self.seed)) != self.seed
        ):
            raise ValueError("lab vectors, code or SRAM initializer changed")
        return struct.unpack_from("<I", self.code, 4 * index)[0]

    def call(self, name, arg=0, second=0):
        return self.invoke(self.names["lab_" + name] | 1, arg, second)

    def invoke(self, address, arg=0, second=0):
        self.require_live()
        if (
            type(address) is not int
            or not address & 1
            or not self.names["code_begin"] <= address < self.names["code_end"]
        ):
            raise ValueError("expected a Thumb address in the lab code")
        u = self.u
        u.reg_write(UC_ARM_REG_SP, self.sp)
        u.reg_write(UC_ARM_REG_LR, self.stop | 1)
        u.reg_write(UC_ARM_REG_R0, arg)
        u.reg_write(UC_ARM_REG_R1, second)
        u.emu_start(
            address, self.stop, count=150000 if address == self.names["lab_init"] | 1 else 32000
        )
        assert u.reg_read(UC_ARM_REG_PC) == self.stop and u.reg_read(UC_ARM_REG_SP) == self.sp
        assert not u.reg_read(UC_ARM_REG_PRIMASK)
        assert bytes(u.mem_read(self.sp & ~4095, 128)) == b"\xa5" * 128
        assert bytes(u.mem_read(self.sp, 32)) == b"\xa5" * 32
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
    # Cold SRAM can retain bytes from a previous session. Only the test
    # coordinator may initiate cold startup, with both cores quiescent.
    for buf in shared:
        ctypes.memset(ctypes.addressof(buf), 0x55, len(buf))
    run = 4370 + stages * 4 + packed * 2 + carrier
    offer = PIPE + 128
    mailbox = 48 + 12 * stages + (8 if stages == 6 else 0)
    previous = struct.pack("<6I", run - 1, stages, usb(stages), mailbox, 0, 0)
    m4.u.mem_write(offer, previous)
    assert not m0.call("init", run)
    assert not m4.call("init", 0) and m4.call("init", run)
    assert not m4.call("restart", run)
    assert not m4.call("arm", run) and not m0.call("init", run + 1)
    for offset in (0, 4, 8, 12, 16, 20):
        saved = bytes(m4.u.mem_read(offer + offset, 4))
        m4.u.mem_write(offer + offset, b"\xff" * 4)
        assert not m0.call("init", run)
        m4.u.mem_write(offer + offset, saved)
    assert m0.call("init", run) and not m0.call("init", run)
    assert not m4.call("arm", run + 1)
    m4.u.mem_write(offer + 4, struct.pack("<I", 8))
    assert not m4.call("arm", run)
    m4.u.mem_write(offer + 4, struct.pack("<I", stages))
    # An old drain acknowledgement for epoch one must never authorize a restart.
    m4.u.mem_write(offer + 20, struct.pack("<I", 1))
    assert not m4.call("arm", run) and not m4.call("restart", run)
    m4.u.mem_write(offer + 20, bytes(4))
    corrections(m4)
    assert m4.call("arm", run) and not m4.call("arm", run)
    assert m0.call("ready")
    assert not m0.call("init", run)
    desc = m0.call("descriptor")
    assert desc % 64 == 0 and M0 + 0x3000 <= desc <= M0 + 0x4000 - 32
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
        cursor = ((ticket << 8) & MASK) | 17 * (ticket % 6)
        m4.u.mem_write(PIPE + 120, struct.pack("<II", cursor, cursor))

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
        actual = struct.unpack("<8I", m0.u.mem_read(desc, 32))
        assert actual == (1, len(data) << 16 | 0x8080, *pages, 0)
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
    held = shared[0].raw
    assert not m4.call("init", run + 1) and not m0.call("drain")
    assert not m4.call("restart", run) and shared[0].raw == held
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
    assert m0.call("drain") and m4.call("restart", run)
    assert not m4.call("restart", run)
    assert m0.call("ready")
    assert m0.call("poll") == 0
    ticket += stages
    expected.clear()
    capture(False)
    capture(False)
    capture()
    assert m0.call("poll") == usb(stages) + BLOCK * (ticket % stages)
    assert m0.call("finish", 1 << 16) == 3
    assert m0.call("finish") == 3 and m0.call("poll") == 0
    assert not m0.call("drain") and not m4.call("restart", run)
    assert not m4.call("init", run + 1)
    assert shared[0].raw[:0xC00] == b"\x55" * 0xC00
    assert shared[0].raw[0xC00 + mailbox : 0xC80] == b"\x55" * (128 - mailbox)
    assert shared[0].raw[0xC98:] == b"\x55" * (4096 - 0xC98)
    assert struct.unpack("<I", m4.u.mem_read(PIPE + 4, 4))[0] == ticket & MASK


def mixed_images(pairs):
    # Exercise independently compiled M4 and M0 images. Each CPU maps just
    # its own expected range. A larger physical backing buffer serves both.
    for left, right in ((4, 6), (6, 4)):
        shared = (ctypes.create_string_buffer(4096), ctypes.create_string_buffer(6 * BLOCK))
        m4 = Core(M4, pairs[left][M4], shared, left)
        m0 = Core(M0, pairs[right][M0], shared, right)
        assert m4.call("init", 100)
        assert not m0.call("init", 100) and not m4.call("arm", 100)
        assert not any(m4.u.mem_read(PIPE, 28))


def main():
    if not __debug__:
        raise SystemExit("RAM probe needs assertions")
    if len(sys.argv) != 2:
        raise SystemExit("usage: check_ram.py ARM_SOURCE")
    root = Path(sys.argv[1]).resolve()
    addresses, segments, _ = build.inspect_elf(root, "airspy_rom_to_ram")
    check_reservation(addresses, segments)
    core = (root / "common/airspy_core.c").read_text()
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "clock.inc").write_text(clock_source(core))
        pairs = {}
        for stages in (2, 4, 6):
            images = {base: link(Path(tmp), root, base, stages) for base in (M4, M0)}
            pairs[stages] = images
            for packed in (False, True):
                for carrier in (False, True):
                    exercise(images, stages, packed, carrier)
            print(f"SRAM probe: {stages} stages, raw and packed, 4 isolated cold runs passed.")
        mixed_images(pairs)
        print("Rejected mismatched M4 and M0 queue sizes in both directions.")
        print("416 clock cases per run. At -1000 ppb, inherited -24 Hz and nearest -25 Hz.")
        print("Carrier fixture: gap of 16384 samples, phase error below 0.002 rad with markers.")


if __name__ == "__main__":
    main()
