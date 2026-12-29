// SPDX-License-Identifier: GPL-3.0-or-later
// Fixed little-endian SRAM fixture for the emulator. No board register or flash reads.
#ifndef SDRBOX_R2_LAB_PROFILE_H
#define SDRBOX_R2_LAB_PROFILE_H

#include <stdint.h>

static inline int lab_profile_valid(uint32_t run)
{
    // Independent pins for the maintenance.BENCH and CALIBRATION test data.
    static const uint8_t expected[] =
        "SIMULATED-R2\0R2\0simulated-A\0B1\0simulated-maintenance-1";
    _Static_assert(28 + sizeof(expected) == 83, "unexpected lab profile length");

    const volatile uint32_t *p = (const volatile uint32_t *)0x20001d00u;
    if (!run || p[0] != run || p[1] != 25000000u || p[2] || p[3])
        return 0; // internal test reference, CLKIN absent, bias off
    if (p[4] != 0xca1b0001u || p[5] != 1700000000u || p[6] != 0xffffffe9u)
        return 0;

    const volatile uint8_t *identity = (const volatile uint8_t *)(p + 7);
    for (unsigned i = 0; i < sizeof(expected); i++)
        if (identity[i] != expected[i])
            return 0;
    return 1;
}

#endif
