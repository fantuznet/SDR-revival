// SPDX-License-Identifier: GPL-3.0-or-later
// Freestanding functions called from check_ram.py in two isolated ARM CPUs.
// No vector table, peripheral addresses, vendor startup or persistent storage.
#include "../rx_shared.h"

#ifdef LAB_M4
static volatile struct {
    uint32_t C0DESTADDR, C0LLI, INTTCSTAT, INTERRSTAT, ENBLDCHNS;
} dma;
#define LPC_GPDMA (&dma)
_Alignas(16) static uint32_t adchs_dma_lli[2][4];
volatile int use_packing;
static inline void r2_ack_tc(void) { dma.INTTCSTAT = 0; }
static inline void r2_ack_error(void) { dma.INTERRSTAT = 0; }
#include "../rx_capture.h"

void lab_init(void)
{
    dma.ENBLDCHNS = 1;
    r2_start();
}

void lab_restart(void)
{
    r2_stop();
    r2_start();
}

uint32_t lab_capture(unsigned half, unsigned packed)
{
    if (half > 1 || packed > 1)
        return 0;
    use_packing = (int)packed;
    dma.C0DESTADDR = (uint32_t)(uintptr_t)&r2_adc_base[(1u - half) * R2_WORDS];
    dma.C0LLI = (uint32_t)(uintptr_t)&adchs_dma_lli[half];
    dma.INTTCSTAT = 1;
    dma_isr();
    return cm4_data_share.published;
}
#else
#include "usb_fixture.h"

static bool usb_endpoint_is_ready(const usb_endpoint_t *ep)
{
    return ep != &rx || ready;
}

static void usb_endpoint_prime(const usb_endpoint_t *ep, usb_transfer_descriptor_t *td)
{
    if (ep == &rx && td == &slot.td && q->active == &slot && !ready) {
        ready = true;
        primes++;
    }
}

#include "../rx_queue.h"

void lab_init(void)
{
    rx.address = 0x81;
    slot.queue = q;
    q->endpoint = &rx;
    q->pool_size = 1;
    q->free_transfers = &slot;
    r2_tuner_ready();
}

uint32_t lab_poll(void)
{
    r2_service();
    return ready && !r2_diag.fault && primes == r2_diag.submitted
           ? slot.td.buffer_pointer_page[0] : 0;
}

uint32_t lab_length(void) { return slot.td.total_bytes; }

uint32_t lab_page(unsigned index)
{
    return index < 5 ? slot.td.buffer_pointer_page[index] : 0;
}

uint32_t lab_finish(uint32_t token)
{
    ready = false;
    slot.td.total_bytes = token;
    r2_complete(&rx);
    return r2_diag.fault;
}
#endif
