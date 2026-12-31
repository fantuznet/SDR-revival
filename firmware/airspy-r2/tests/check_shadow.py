# SPDX-License-Identifier: GPL-3.0-or-later
"""Model vector source selection on two SRAM guests. No ROM, MMIO or device."""

import ctypes
import struct
import sys
import tempfile
from pathlib import Path

from check_ram import M0, M4, RX, VECTORS, clock_source, link
from check_reset import Trial, execute
from return_check import Rehearsal
from unicorn import UC_PROT_READ

PAGE = 4096


class Shadow:
    """A test coordinator observes which SRAM bank backs the zero page."""

    def __init__(self, core, run):
        self.core = core
        self.u, self.base, self.run = core.u, core.base, run
        self.direct = core.vector
        self.table = core.code[: 4 * VECTORS[core.base][0]]
        self.vtor = 0
        # Keep the original absolute Thumb addresses. Both views refer to
        # one page. Preserve a parked bank's non-executable permissions.
        flags = next(flags for start, _, flags in self.u.mem_regions() if start == core.base)
        assert flags in (UC_PROT_READ, RX)
        self.page = ctypes.create_string_buffer(bytes(self.u.mem_read(core.base, PAGE)), PAGE)
        self.u.mem_unmap(core.base, PAGE)
        self.u.mem_map_ptr(core.base, PAGE, flags, ctypes.addressof(self.page))
        self.source = None
        self.select(run, core.base, self.page)
        core.vector = self.vector

    def select(self, run, source, page):
        # A retained alias must not recreate mappings after unload.
        self.core.require_live()
        # The source label is a simulated observation. Bind the actual bank
        # as well, retaining its owner for the lifetime of the alias.
        assert ctypes.sizeof(page) == PAGE
        if self.source is not None:
            self.u.mem_unmap(0, PAGE)
        self.u.mem_map_ptr(0, PAGE, UC_PROT_READ, ctypes.addressof(page))
        self.source = (run, source, page)

    def vector(self, index):
        # Reset always starts through the shadow. Only subsequent M4
        # exceptions can use the direct SRAM table in this model.
        if type(self.vtor) is not int or (
            self.vtor and (index == 1 or self.base != M4 or self.vtor != M4)
        ):
            raise ValueError("unexpected vector offset")
        run, source, page = self.source
        if type(run) is not int or run != self.run or source != self.base or page is not self.page:
            raise ValueError("unknown or stale shadow bank")
        expected = self.direct(index)  # includes code and data seed checks
        vectors = self.u.mem_read(self.vtor, len(self.table))
        if vectors != self.table:
            raise ValueError("changed vector table")
        pc = struct.unpack_from("<I", vectors, index * 4)[0]
        assert pc == expected
        return pc


def reject(route, index):
    try:
        route.vector(index)
    except ValueError:
        return
    raise AssertionError("accepted a stale or invalid vector source")


def exercise(images):
    bench = Rehearsal()
    for run in (1, 2):
        trial = Trial(images, bench, run)
        m4, m0 = Shadow(trial.m4, run), Shadow(trial.m0, run)
        for route in (m4, m0):
            # Identical bytes do not establish which bank or trial supplied them.
            other = m0 if route is m4 else m4
            for bad in (0x80000000, 0x10400000, 0x18000000, route.base + 4, None):
                route.select(run, bad, route.page)
                reject(route, 1)
            route.select(run, other.base, other.page)
            reject(route, 1)
            route.select(run - 1, route.base, route.page)
            reject(route, 1)
            route.select(run, route.base, ctypes.create_string_buffer(route.page.raw, PAGE))
            assert route.u.mem_read(0, PAGE) == route.page.raw
            reject(route, 1)
            route.select(run, route.base, route.page)
            route.vtor = route.base
            reject(route, 1)
            route.vtor = 0
            assert (0, PAGE - 1, UC_PROT_READ) in route.u.mem_regions()
            # Inject a host-side corruption, proving the two mappings share bytes.
            original = route.page.raw[0]
            route.page[0] = original ^ 1
            assert route.u.mem_read(0, 1) == route.u.mem_read(route.base, 1) != bytes([original])
            reject(route, 1)
            route.page[0] = original

        # Fetch the initial SP and PC from address zero on each isolated CPU.
        trial.offer(0)
        trial.accept(0)
        execute(trial.m4, None, "confirm")
        execute(trial.m0, None)
        execute(trial.m4, None)
        m0.vtor = M0
        reject(m0, 24)
        m0.vtor = 0
        m4.vtor = M4 + 4
        reject(m4, 18)
        m4.vtor = M4 if run == 2 else 0
        trial.stage_frame(run - 1)
        assert trial.m0.call("finish", 0)
        trial.m0.invoke(m0.vector(24))
        assert trial.m4.call("progress") and trial.m0.call("progress")
        trial.cold_return()


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/check_shadow.py ARM_SOURCE (assertions required)")
    root = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "clock.inc").write_text(clock_source((root / "common/airspy_core.c").read_text()))
        exercise({base: link(work, root, base, 4, reset=True) for base in (M4, M0)})
    print("32 KiB shadow reset and IRQ routing passed on both emulated cores.")
