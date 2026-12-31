# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline Airspy R2 tuner arithmetic. Run with Python 3, cc and pinned sources.

Supply airspy/airspyone_firmware common/r820t.c files as r820t-<10-char SHA>.c.
No receiver, bus or firmware image needed. Each call starts with empty registers.
"""

import ctypes
import hashlib
import subprocess
import sys
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from typing import NamedTuple

# Upstream source file SHA-256. The final two files are byte-identical.
HEAD = "8707c7a2649a0f10465af635553dd74ee87bcf87290c3e5c15a0ffc566a355f9"
PINS = {
    "400818502f": "dae07ccd111862c645aa26039f7d2c71866c86b260fc212d4a62b51cc7e2210c",
    "3685715d6f": "9cd2bc8396ca0efa2dd97846d266689a266b91b7f0065e178c4e18264e7e3380",
    "60ad9da706": HEAD,
    "cf1a37440d": HEAD,
}
IFS = (5_000_000, 1_250_000)
DIVS = (2, 4, 8, 16, 32, 64)
VCO = (1_770_000_000, 3_900_000_000)
BANDS = (
    24_000_000,
    28_100_000,
    50_100_000,
    100_000_000,
    125_000_000,
    137_100_000,
    145_500_000,
    178_352_000,
    433_920_000,
    868_300_000,
    1_090_000_000,
    1_575_420_000,
    1_700_000_000,
    1_800_000_000,
)
# Simulated tracking filter and register targets. Registers here use absolute addresses.
PRE = """
#include <stdint.h>
typedef struct {
    uint32_t xtal_freq, freq, if_freq;
    uint8_t regs[32];
    unsigned tf, writes;
} r820t_priv_t;
static int r820t_set_tf(r820t_priv_t *p, uint32_t f) {
    p->tf = f;
    return 0;
}
static int r820t_write_reg(r820t_priv_t *p, uint8_t r, uint8_t v) {
    p->regs[r] = v;
    ++p->writes;
    return 0;
}
static int r820t_write_reg_mask(r820t_priv_t *p, uint8_t r, uint8_t v, uint8_t mask) {
    return r820t_write_reg(p, r, (p->regs[r] & ~mask) | (v & mask));
}
"""
POST = """
int tune(uint32_t rf, uint32_t offset, uint32_t xtal, uint32_t *out) {
    r820t_priv_t p = {.xtal_freq=xtal, .freq=100000000, .if_freq=offset};
    int rc = r820t_set_freq(&p, rf);
    out[0] = p.freq;
    out[1] = p.tf;
    out[2] = p.writes;
    out[3] = p.regs[0x10];
    out[4] = p.regs[0x12];
    out[5] = p.regs[0x14];
    out[6] = p.regs[0x15];
    out[7] = p.regs[0x16];
    return rc;
}
"""


def sources(root, *, stock_only=False):
    """Accept only the named revisions. CI can reuse the pinned build input."""
    for rev, digest in PINS.items():
        path = root / ("common/r820t.c" if stock_only else f"r820t-{rev}.c")
        if not path.is_file():
            raise ValueError(f"Expected a regular file for {rev}")
        with path.open("rb") as file:
            data = file.read(32769)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Unexpected source for {rev}")
        if rev == "cf1a37440d":  # Already compiled as 60ad9da706.
            continue
        text = data.decode()
        yield (
            rev,
            PRE
            + text[text.index("int r820t_set_pll(") : text.index("int r820t_set_lna_gain(")]
            + POST,
        )
        if stock_only:
            break


def compile_host(tmp, rev, code):
    lib = tmp / f"{rev}.so"
    subprocess.run(
        [
            "cc",
            "-O2",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wpedantic",
            "-shared",
            "-fPIC",
            "-x",
            "c",
            "-",
            "-o",
            lib,
        ],
        input=code,
        text=True,
        timeout=15,
        check=True,
    )
    tune = ctypes.CDLL(str(lib)).tune
    tune.argtypes = [ctypes.c_uint32] * 3 + [ctypes.POINTER(ctypes.c_uint32)]
    tune.restype = ctypes.c_int
    return tune


class Setting(NamedTuple):
    divider: int
    word: int
    enabled: bool

    def error(self, lo, xtal):
        # Reconstruct the ideal LO using the full, integer-Hz tuner reference.
        denominator = self.divider * 65536
        return (self.word * xtal - lo * denominator) / denominator


def read(tune, rf, offset, xtal):
    out = (ctypes.c_uint32 * 8)()
    rc = tune(rf, offset, xtal, out)
    cached, tracking, writes, r10, r12, r14, low, high = out
    assert tracking == rf
    if rc != 0:
        assert rc == -1 and cached == 100_000_000 and writes == 0
        return None
    assert cached == rf and writes in (3, 5)
    enabled = not (r12 & 8)
    assert enabled == (writes == 5)
    n = 13 + 4 * (r14 & 63) + (r14 >> 6)
    return Setting(2 << (r10 >> 5), (n << 16) | (high << 8) | low, enabled)


def reference(ppb):
    # common/airspy_core.c sys_calib_r820t rounds toward zero after adding half.
    numerator = 25_000_000 * ppb + 500_000_000
    sign = -1 if numerator < 0 else 1
    return 25_000_000 + sign * (abs(numerator) // 1_000_000_000)


def divider(lo):
    return next((d for d in DIVS if VCO[0] <= lo * d <= VCO[1]), None)


def samples(offset):
    # One reproducibly staggered integer-Hz point per MHz avoids exact grid bias.
    grid = {n * 1_000_000 + (n * 618_033 % 1_000_000) for n in range(24, 1800)}
    edges = {v // d - offset + k for v in VCO for d in DIVS for k in (-1, 0, 1)}
    return sorted(grid | set(BANDS) | {rf for rf in edges if 24_000_000 <= rf <= 1_800_000_000})


def sweep(models, ppb):
    xtal = reference(ppb)
    errors = []
    rejects = flags = 0
    for offset in IFS:
        for rf in samples(offset):
            lo = rf + offset
            d = divider(lo)
            a, b, c = [read(t, rf, offset, xtal) for t in models]
            if d is None:
                assert a.divider == b.divider == 64 and c is None
                rejects += 1
                continue
            assert a.divider == b.divider == c.divider == d and b == c
            flags += a.enabled != c.enabled
            errors.append((abs(a.error(lo, xtal)), abs(c.error(lo, xtal))))
    old, new = zip(*errors, strict=True)
    print(
        f"{ppb:+} ppb xtal={xtal} valid={len(errors)} rejected={rejects} "
        f"lower/equal/higher={sum(y < x for x, y in errors)}/{sum(y == x for x, y in errors)}/{sum(y > x for x, y in errors)} "
        f"SDM flag changes={flags} mean|Hz|={mean(old):.3f}->{mean(new):.3f} "
        f"max|Hz|={max(old):.3f}->{max(new):.3f}"
    )


def edges(models):
    print("RF Hz, IF Hz, wide divider, stock/3685715d6f/60ad9da706 dividers (-1 rejected)")
    for offset in IFS:
        for lo in (
            24_000_000 + offset,
            VCO[0] // 64 - 1,
            VCO[0] // 64,
            VCO[1] // 2,
            VCO[1] // 2 + 1,
        ):
            rf = lo - offset
            rows = [read(t, rf, offset, reference(0)) for t in models]
            print(rf, offset, divider(lo), [v.divider if v else -1 for v in rows])
    print("RF Hz, IF Hz, divider, stock -> HEAD signed residual Hz (+1000 ppb)")
    for rf in BANDS:
        offset = IFS[0]
        xtal = reference(1000)
        a, _, c = [read(t, rf, offset, xtal) for t in models]
        print(
            rf,
            offset,
            a.divider,
            f"{a.error(rf + offset, xtal):+.3f} -> {c.error(rf + offset, xtal):+.3f}",
        )


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/compare_pll.py SOURCE_FILES (assertions required)")
    root = Path(sys.argv[1])
    with TemporaryDirectory() as tmp:
        models = [compile_host(Path(tmp), rev, code) for rev, code in sources(root)]
        for ppb in (-1040, -1000, 0, 1000, 1040):
            sweep(models, ppb)
        edges(models)
