/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Linked R2 preview only. Not part of the SRAM-only reset fixtures. */
#ifndef R2_RX_BOOT_H
#define R2_RX_BOOT_H

#include <stdbool.h>
#include <stdint.h>

enum r2_boot_error {
    R2_NO_SI5351C = 1,
    R2_BAD_CONFIG,
    R2_PLL1_LOCK,
    R2_USB_UNLOCK,
    R2_USB_LOCK,
};

extern const uint32_t r2_nos_size;
/* Debugger observation only. No flash, retry, USB request or automatic reset. */
volatile uint32_t r2_boot_fault;

static __attribute__((noreturn, noinline, noclone)) void r2_boot_stop(enum r2_boot_error reason)
{
    __asm__ volatile ("cpsid i" ::: "memory");
    r2_boot_fault = reason;
    for (;;)
        __asm__ volatile ("wfe" ::: "memory");
}

/* CRC-32 of the 620-byte NOS object in the pinned ARM build, before
 * pointer fixups. Detect accidental changes, not device identity. */
static inline void r2_check_nos(const unsigned char *copy)
{
    uint32_t crc = UINT32_MAX;
    for (uint32_t i = 0; i < r2_nos_size; ++i) {
        crc ^= copy[i];
        for (unsigned bit = 0; bit < 8; ++bit)
            crc = (crc >> 1) ^ ((crc & 1u) ? 0xedb88320u : 0u);
    }
    if (~crc != 0xf820b338u)
        r2_boot_stop(R2_BAD_CONFIG);
}

/* An iteration ceiling for simulation, not a measured hardware deadline. */
static inline void r2_boot_wait(volatile const uint32_t *status, uint32_t mask,
                                bool locked, enum r2_boot_error reason)
{
    for (uint32_t i = 0; i < 65536u; ++i)
        if (((*status & mask) != 0) == locked)
            return;
    r2_boot_stop(reason);
}

#endif
