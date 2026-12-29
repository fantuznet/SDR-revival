// SPDX-License-Identifier: GPL-3.0-or-later
// SDR-revival Airspy R2 source preview. Adapted from Airspy common/usb_queue.c
// (Jared Boone, Ben Gamari and Benjamin Vernoux). 2026-12-29.
// Compiled once alongside the single bulk IN queue in usb_endpoint.c.
#ifndef SDRBOX_R2_RX_QUEUE_H
#define SDRBOX_R2_RX_QUEUE_H

#include <stddef.h>
#include <stdbool.h>
#include "rx_shared.h"

void r2_service(void);
bool r2_idle(void);

struct r2_diagnostics {
    uint32_t submitted, completed, busy, stale;
    uint32_t pending, fault_token, fault;
#if defined(R2_SRAM_LAB) && R2_SRAM_LAB == 6
    uint32_t pending_stage;
#endif
};

static volatile struct r2_diagnostics r2_diag;
enum {
    R2_INVALID_BLOCK = 1, R2_USB_ERROR, R2_SHORT_TRANSFER, R2_BAD_QUEUE,
    R2_UNCONFIRMED_FLUSH
};

// Query from USB control handlers. Software reclamation by the stock flush
// path cannot substitute for completion of the actual outstanding transfer.
bool r2_idle(void)
{
    if (!r2_diag.fault && !usb_endpoint_bulk_in_queue.active &&
        r2_diag.submitted != r2_diag.completed)
        r2_diag.fault = R2_UNCONFIRMED_FLUSH;
    return !r2_diag.fault && !usb_endpoint_bulk_in_queue.active &&
           r2_diag.submitted == r2_diag.completed && !cm4_data_share.dma_fault;
}

// Both normal completion and a stale discard release exactly one stage.
static inline void r2_advance_stage(void)
{
#if defined(R2_SRAM_LAB) && R2_SRAM_LAB == 6
    const unsigned stage = cm4_data_share.read_stage & 15u;
    cm4_data_share.read_stage = r2_cursor(cm4_data_share.retired + 1u,
                                         stage + 1u == R2_STAGES ? 0 : stage + 1u);
#endif
}

static void r2_complete(usb_endpoint_t *endpoint)
{
    usb_queue_t *q = &usb_endpoint_bulk_in_queue;
    usb_transfer_t *t = q->active;
    if (endpoint != q->endpoint || !t || r2_diag.fault)
        return;
    if (!endpoint || endpoint->address != 0x81 || t->queue != q ||
        q->pool_size != 1 || q->free_transfers || t->next ||
        r2_diag.pending != cm4_data_share.retired ||
        r2_diag.submitted - r2_diag.completed != 1u) {
        r2_diag.fault = R2_BAD_QUEUE;
        return;
    }
    const uint32_t token = t->td.total_bytes;
    if (token & USB_TD_DTD_TOKEN_STATUS_ACTIVE)
        return;
    const uint32_t errors = USB_TD_DTD_TOKEN_STATUS_HALTED |
                            USB_TD_DTD_TOKEN_STATUS_BUFFER_ERROR |
                            USB_TD_DTD_TOKEN_STATUS_TRANSACTION_ERROR;
    if (token & (errors | USB_TD_DTD_TOKEN_TOTAL_BYTES_MASK)) {
        // The host may have received a prefix. Quarantine this slot until boot.
        r2_diag.fault_token = token;
        r2_diag.fault = (token & errors) ? R2_USB_ERROR : R2_SHORT_TRANSFER;
        return;
    }
#if defined(R2_SRAM_LAB) && R2_SRAM_LAB == 6
    const unsigned stage = r2_index(r2_diag.pending, cm4_data_share.read_stage);
    if (stage >= R2_STAGES || stage != r2_diag.pending_stage) {
        r2_diag.fault = R2_BAD_QUEUE;
        return;
    }
#endif
    q->active = NULL;
    q->free_transfers = t;
    r2_diag.completed++;
    r2_advance_stage();
    r2_barrier();
    cm4_data_share.retired = r2_diag.pending + 1u;
    r2_signal(); // another stage may already be queued
}

// M0 foreground only, with interrupts masked. Never wait for DMA or USB.
void r2_service(void)
{
    volatile struct r2_pipe *p = &cm4_data_share;
    usb_queue_t *q = &usb_endpoint_bulk_in_queue;
    if (r2_diag.fault)
        return;
    if (!q->endpoint || q->endpoint->address != 0x81 || q->pool_size != 1) {
        r2_diag.fault = R2_BAD_QUEUE;
        return;
    }
    if (!q->active && r2_diag.submitted != r2_diag.completed) {
        r2_diag.fault = R2_UNCONFIRMED_FLUSH;
        return;
    }
    if (q->active || !q->free_transfers ||
        (USB0_ENDPTPRIME & USB0_ENDPTPRIME_PETB(2u)) ||
        (USB0_ENDPTFLUSH & USB0_ENDPTFLUSH_FETB(2u)) ||
        (USB0_ENDPTCOMPLETE & USB0_ENDPTCOMPLETE_ETCE(2u)) ||
        usb_endpoint_is_ready(q->endpoint)) {
        r2_diag.busy++;
        return;
    }
    usb_transfer_t *t = q->free_transfers;
    if (t->next || t->queue != q) {
        r2_diag.fault = R2_BAD_QUEUE;
        return;
    }
    // Inspect at most one ring of unsubmitted stages on a stream change.
    for (unsigned i = 0; i < R2_STAGES; i++) {
        const uint32_t retired = p->retired;
        const uint32_t count = p->published - retired;
        r2_barrier();
        if (!count || !p->running || p->dma_fault)
            return;
#if defined(R2_SRAM_LAB) && R2_SRAM_LAB == 6
        const unsigned stage = r2_index(retired, p->read_stage);
        if (stage >= R2_STAGES) {
            r2_diag.fault = R2_INVALID_BLOCK;
            return;
        }
#else
        const unsigned stage = retired & (R2_STAGES - 1u);
#endif
        const volatile struct r2_slot *slot = &p->slots[stage];
        const uint32_t length = slot->length;
        if (count > R2_STAGES || (length != R2_BYTES && length != R2_PACKED)) {
            r2_diag.fault = R2_INVALID_BLOCK;
            return;
        }
        if (slot->epoch != p->epoch) {
            r2_diag.stale++;
            r2_advance_stage();
            r2_barrier();
            p->retired = retired + 1u;
            continue;
        }
        const uint32_t address = (uint32_t)(uintptr_t)&r2_usb_base[stage * R2_WORDS];
        q->free_transfers = NULL;
        t->maximum_length = length;
        t->td.next_dtd_pointer = USB_TD_NEXT_DTD_POINTER_TERMINATE;
        t->td.total_bytes = USB_TD_DTD_TOKEN_TOTAL_BYTES(length) |
                            USB_TD_DTD_TOKEN_IOC | USB_TD_DTD_TOKEN_STATUS_ACTIVE;
        t->td.buffer_pointer_page[0] = address;
        t->td.buffer_pointer_page[1] = address + 4096u;
        for (unsigned j = 2; j < 5; j++)
            t->td.buffer_pointer_page[j] = 0;
        q->active = t;
        r2_diag.pending = retired;
#if defined(R2_SRAM_LAB) && R2_SRAM_LAB == 6
        r2_diag.pending_stage = stage;
#endif
        r2_diag.submitted++;
        usb_endpoint_prime(q->endpoint, &t->td);
        return;
    }
}
#endif
