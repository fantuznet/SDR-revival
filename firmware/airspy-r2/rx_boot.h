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
    R2_DMA_ENABLE,
    R2_ADC_RESET,
    R2_ADC_STATUS0,
    R2_ADC_STATUS1,
    R2_SUB_HALT,
    R2_PEER_HALT,
    R2_PEER_RELEASE,
    R2_USB_RESET,
    R2_USB_PRIME,
    R2_USB_FLUSH,
    R2_USB_CONTROLLER,
    R2_FLASH_ID,
    R2_FLASH_TX,
    R2_FLASH_BUSY,
    R2_FLASH_RX,
};

enum { R2_IO_POLLS = 4096, R2_ID_ATTEMPTS = 3 };

/* Shared reset helpers also run during streaming. Keep the original
 * wait in that case: parking one live core needs coordination with the
 * other, and these startup-only limits are not hardware deadlines. */
extern volatile uint32_t r2_live_io;
#define R2_WAIT_WHILE(condition, reason, cleanup) do { \
    uint32_t remaining = R2_IO_POLLS; \
    if (r2_live_io) { \
        while (condition) {} \
    } else { \
        while (condition) { \
            if (--remaining != 0) \
                continue; \
            cleanup; \
            r2_boot_stop(reason); \
        } \
    } \
} while (0)

/* Each core links its own copy in airspy_core.c. A fault parks only
 * the affected core. It cannot attest to the state of the other one. */
__attribute__((noreturn)) void r2_boot_stop(uint32_t reason);

#ifdef R2_BOOT_OWNER
volatile uint32_t r2_live_io;
extern const uint32_t r2_nos_size;
/* Debugger observation only. No flash, retry, USB request or automatic reset. */
volatile uint32_t r2_boot_fault;

__attribute__((noinline, noclone)) void r2_boot_stop(uint32_t reason)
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

#endif /* R2_BOOT_OWNER */
#endif
