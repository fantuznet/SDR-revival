// SPDX-License-Identifier: GPL-3.0-or-later
// SDR-revival Airspy R2 source preview. 2026-12-29.
// M4 producer. Compiled once in adchs.c alongside the two DMA descriptors.
#ifndef SDRBOX_R2_CAPTURE_H
#define SDRBOX_R2_CAPTURE_H

#include "rx_shared.h"

#ifndef R2_SIMULATED
extern volatile int use_packing;
static inline void r2_lock(void) { __asm__ volatile ("cpsid i" ::: "memory"); }
static inline void r2_unlock(void) { __asm__ volatile ("cpsie i" ::: "memory"); }
#ifndef R2_SRAM_LAB
static inline void r2_ack_tc(void) { LPC_GPDMA->INTTCCLEAR = 1u; }
static inline void r2_ack_error(void) { LPC_GPDMA->INTERRCLR = 1u; }
#endif
#endif

// Each group of eight little-endian 12-bit samples becomes three USB words
// in Airspy packed order. Upper ADC flag bits must not contaminate a neighbour.
static inline void r2_copy(const volatile uint32_t *src, uint32_t *dst, int packed)
{
#if defined(__ARM_ARCH_7EM__) && !defined(R2_SIMULATED)
    // Both SRAM regions are word aligned and disjoint. Write back both
    // pointers after each group. Early clobbers keep the bases distinct.
    // Leave r7 available as a frame pointer. Interrupts remain enabled.
    _Static_assert(R2_WORDS % 8 == 0 && R2_PACKED * 4 == R2_BYTES * 3,
                   "copy requires whole raw and packed groups");
    if (!packed) {
        for (unsigned i = 0; i < R2_WORDS; i += 8)
            __asm__ volatile (
                "ldmia %[src]!, {r0-r6, r8}\n\t"
                "stmia %[dst]!, {r0-r6, r8}"
                : [src] "+&r" (src), [dst] "+&r" (dst)
                :
                : "r0", "r1", "r2", "r3", "r4", "r5", "r6", "r8", "memory");
        return;
    }
    // r0..r3 hold pairs of samples 0..7, low halfword first. Insert
    // only the payload bits. The three results are stored in register order.
    for (unsigned i = 0; i < R2_WORDS; i += 4)
        __asm__ volatile (
            "ldmia %[src]!, {r0-r3}\n\t"
            // r4 = samples 0, 1, high 8 bits of 2
            "lsr r4, r1, #4\n\t"
            "lsr r5, r0, #16\n\t"
            "bfi r4, r5, #8, #12\n\t"
            "bfi r4, r0, #20, #12\n\t"
            // r5 = low 4 bits of 2, samples 3, 4, high 4 bits of 5
            "bfi r1, r1, #28, #4\n\t"
            "ubfx r5, r2, #24, #4\n\t"
            "bfi r5, r2, #4, #12\n\t"
            "pkhbt r5, r5, r1\n\t"
            // r6 = low 8 bits of 5, samples 6, 7
            "lsr r2, r2, #16\n\t"
            "lsr r6, r3, #16\n\t"
            "bfi r6, r3, #12, #12\n\t"
            "bfi r6, r2, #24, #8\n\t"
            "stmia %[dst]!, {r4-r6}"
            : [src] "+&r" (src), [dst] "+&r" (dst)
            :
            : "r0", "r1", "r2", "r3", "r4", "r5", "r6", "cc", "memory");
#else
    // Portable path for native fault injection and byte comparisons.
    if (!packed) {
        for (unsigned i = 0; i < R2_WORDS; i += 4) {
#ifdef R2_SIMULATED
            if (i == R2_WORDS / 2)
                r2_mid_copy();
#endif
            const uint32_t a = src[i], b = src[i+1], c = src[i+2], d = src[i+3];
            dst[i] = a;
            dst[i+1] = b;
            dst[i+2] = c;
            dst[i+3] = d;
        }
        return;
    }
    for (unsigned i = 0; i < R2_WORDS; i += 4) {
#ifdef R2_SIMULATED
        if (i == R2_WORDS / 2)
            r2_mid_copy();
#endif
        const uint32_t a = src[i], b = src[i+1], c = src[i+2], d = src[i+3];
        *dst++ = (a << 20) | ((a >> 8) & 0xfff00u) | ((b >> 4) & 0xffu);
        *dst++ = (b << 28) | (b & 0x0fff0000u) | ((c & 0xfffu) << 4) | ((c >> 24) & 15u);
        *dst++ = ((c >> 16) << 24) | ((d & 0xfffu) << 12) | ((d >> 16) & 0xfffu);
    }
#endif
}

// The current destination points at the writing half. Its next linked list
// item must agree that the other half is idle. Never infer this by toggling
// an offset on each IRQ, as delayed interrupts can be coalesced.
static inline unsigned r2_inactive(void)
{
    uint32_t offset = LPC_GPDMA->C0DESTADDR - (uint32_t)(uintptr_t)r2_adc_base;
    if (offset >= 2u * R2_BYTES || !(LPC_GPDMA->ENBLDCHNS & 1u))
        return 2;
    unsigned done = (offset / R2_BYTES) ^ 1u;
    uint32_t next = (uint32_t)(uintptr_t)&adchs_dma_lli[done];
    return (LPC_GPDMA->C0LLI & ~3u) == next ? done : 2;
}

// A control interrupt can stop or restart the stream during the copy.
// Never publish a draft across that boundary or a new terminal count.
void dma_isr(void)
{
    volatile struct r2_pipe *p = &cm4_data_share;
    r2_lock();
    const uint32_t ready = p->ready_epoch;
    const unsigned tc = LPC_GPDMA->INTTCSTAT & 1u;
    if (tc)
        r2_ack_tc();
    if (LPC_GPDMA->INTERRSTAT & 1u) {
        r2_ack_error();
        p->dma_fault = 1;
    }
    if (!tc || !p->running || p->dma_fault) {
        r2_unlock();
        return;
    }
    const uint32_t epoch = p->epoch;
    if (p->armed_epoch != epoch) {
        // The first IRQ can have been pending since before I2C setup
        // finished. The following half may still contain setup samples.
        if (ready == epoch) {
            if (p->priming_epoch == epoch)
                p->armed_epoch = epoch;
            else
                p->priming_epoch = epoch;
        }
        p->warmup++;
        r2_unlock();
        return;
    }
    const uint32_t sequence = ++p->observed;
    const uint32_t ticket = p->published;
    const uint32_t count = ticket - p->retired;
    r2_barrier();
    if (count >= R2_STAGES) {
        if (count > R2_STAGES)
            p->dma_fault = 1;
        p->full++;
        r2_unlock();
        r2_signal();
        return;
    }
    const int packed = use_packing;
    const unsigned source = r2_inactive();
    if (source >= 2 || (LPC_GPDMA->INTTCSTAT & 1u)) {
        p->unstable++;
        r2_unlock();
        return;
    }
    r2_unlock();

#if defined(R2_SRAM_LAB) && R2_SRAM_LAB == 6
    const unsigned target = r2_index(ticket, p->write_stage);
    if (target >= R2_STAGES) {
        p->dma_fault = 1;
        r2_signal();
        return;
    }
#else
    const unsigned target = ticket & (R2_STAGES - 1u);
#endif
    r2_copy(&r2_adc_base[source * R2_WORDS], &r2_usb_base[target * R2_WORDS], packed);
    r2_barrier();
#if defined(R2_SRAM_LAB) && defined(LAB_RESET)
    // A clock or peer failure in the SRAM simulation invalidates the draft.
    if (!lab_active())
        return;
#endif
    r2_lock();
    if (p->epoch != epoch || !p->running || packed != use_packing ||
        source != r2_inactive() || (LPC_GPDMA->INTTCSTAT & 1u) ||
        (LPC_GPDMA->INTERRSTAT & 1u)) {
        p->unstable++;
        r2_unlock();
        return;
    }
    p->slots[target].epoch = epoch;
    p->slots[target].length = packed ? R2_PACKED : R2_BYTES;
    p->slots[target].sequence = sequence;
#if defined(R2_SRAM_LAB) && R2_SRAM_LAB == 6
    p->write_stage = r2_cursor(ticket + 1u, target + 1u == R2_STAGES ? 0 : target + 1u);
#endif
    r2_barrier();
    p->published = ticket + 1u;
    r2_unlock();
    r2_signal();
}

#endif
