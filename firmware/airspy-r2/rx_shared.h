// SPDX-License-Identifier: GPL-3.0-or-later
// Single producer (M4 DMA interrupt), single consumer (M0 USB).
#ifndef SDRBOX_R2_SHARED_H
#define SDRBOX_R2_SHARED_H

#include <stdint.h>

enum { R2_BYTES = 8192u, R2_WORDS = R2_BYTES / 4, R2_PACKED = 6144u };

// Only the isolated SRAM experiment supplies its own larger linker layout.
// All variants keep exactly two ADC halves and one USB descriptor.
#ifdef R2_SRAM_LAB
enum { R2_STAGES = R2_SRAM_LAB };
_Static_assert(R2_STAGES == 2 || R2_STAGES == 4 || R2_STAGES == 6, "unsupported lab layout");
#else
enum { R2_STAGES = 2 };
#endif

struct r2_slot {
    uint32_t epoch, length, sequence;
};

struct r2_pipe {
    // Only M4 writes published. Only M0 writes retired after cold boot.
    // Their unsigned difference is at most R2_STAGES, even across rollover.
    uint32_t published, retired;
    uint32_t running, epoch, ready_epoch, armed_epoch, priming_epoch;
    struct r2_slot slots[R2_STAGES];
    uint32_t observed, full, unstable, warmup, dma_fault;
#if defined(R2_SRAM_LAB) && R2_SRAM_LAB == 6
    // 2^32 is not divisible by six. A wrapped ticket modulo six would
    // overwrite a live slot. Each cursor has one writer and starts at zero.
    uint32_t write_stage, read_stage;
#endif
};

#if defined(R2_SRAM_LAB) && R2_SRAM_LAB == 6
// Keep a redundant nibble and the low 24 ticket bits. Detect a changed
// index or a stale cursor before it selects a live buffer. A zeroed pipe
// represents ticket zero, slot zero. This is a consistency check only.
static inline uint32_t r2_cursor(uint32_t ticket, unsigned stage)
{
    return (ticket << 8) | (stage << 4) | stage;
}

static inline unsigned r2_index(uint32_t ticket, uint32_t tag)
{
    const unsigned stage = tag & 15u;
    return tag == r2_cursor(ticket, stage) ? stage : R2_STAGES;
}
#endif

_Static_assert(sizeof(struct r2_pipe) <= 128, "M4 mailbox budget exceeded");
extern volatile struct r2_pipe cm4_data_share;
extern uint32_t r2_adc_base[2 * R2_WORDS], r2_usb_base[R2_STAGES * R2_WORDS];

#ifdef R2_SIMULATED
// The native harness schedules events explicitly on a single thread.
static inline void r2_barrier(void) {}
static inline void r2_signal(void) {}
#else
static inline void r2_barrier(void) { __asm__ volatile ("dmb" ::: "memory"); }
static inline void r2_signal(void) { __asm__ volatile ("dsb\n\tsev" ::: "memory"); }
#endif

// M4 only, while the control handler has interrupts masked. Resetting the
// producer counters here would allow DMA to overwrite a pending USB stage.
static inline void r2_start(void)
{
    if (cm4_data_share.epoch == UINT32_MAX)
        cm4_data_share.dma_fault = 1;
    if (!cm4_data_share.dma_fault) {
        cm4_data_share.epoch++;
        r2_barrier();
        cm4_data_share.running = 1;
        r2_signal();
    }
}

// M0 publishes readiness only after I2C and tuner setup. The first M4
// terminal count may already be pending. The next can span tuner setup.
static inline void r2_tuner_ready(void)
{
    r2_barrier();
    cm4_data_share.ready_epoch = cm4_data_share.epoch;
}

static inline void r2_stop(void)
{
    cm4_data_share.running = 0;
    r2_barrier();
}
#endif
