// SPDX-License-Identifier: GPL-3.0-or-later
// SDR-revival Airspy R2 source preview. Adapted from Airspy common/usb_queue.c
// (Jared Boone, Ben Gamari and Benjamin Vernoux). 2026-12-28.
// Compiled once, alongside the single bulk IN queue in usb_endpoint.c.
// The host harness supplies the same queue contract with simulated registers.

#ifndef SDRBOX_R2_RX_QUEUE_H
#define SDRBOX_R2_RX_QUEUE_H

#include <stddef.h>
#include <stdint.h>

void r2_submit(uint32_t base, uint32_t offset, uint32_t length);

// Debugger observations only. Counters wrap modulo 2^32. They count observed
// offsets, not samples. The producer cannot detect a missed full ring turn.
struct r2_diagnostics {
    uint32_t submitted;
    uint32_t completed;
    uint32_t busy;
    uint32_t fault_token;
    uint32_t fault;
};

static volatile struct r2_diagnostics r2_diag;

enum {
    R2_INVALID_BLOCK = 1, R2_USB_ERROR, R2_SHORT_TRANSFER, R2_BAD_QUEUE,
    R2_UNCONFIRMED_FLUSH, R2_RING_REUSE
};

static void r2_complete(usb_endpoint_t *endpoint)
{
    usb_queue_t *q = &usb_endpoint_bulk_in_queue;
    usb_transfer_t *t = q->active;
    if (endpoint != q->endpoint || !t || r2_diag.fault)
        return;
    if (!endpoint || endpoint->address != 0x81 || t->queue != q) {
        r2_diag.fault = R2_BAD_QUEUE;
        return;
    }
    // The controller still owns an active descriptor, even on an error IRQ.
    const uint32_t token = t->td.total_bytes;
    if (token & USB_TD_DTD_TOKEN_STATUS_ACTIVE)
        return;
    const uint32_t errors = USB_TD_DTD_TOKEN_STATUS_HALTED |
                            USB_TD_DTD_TOKEN_STATUS_BUFFER_ERROR |
                            USB_TD_DTD_TOKEN_STATUS_TRANSACTION_ERROR;
    if (token & (errors | USB_TD_DTD_TOKEN_TOTAL_BYTES_MASK)) {
        // Some bytes may have reached the host. Never retry or hand this
        // descriptor back to the producer. Even a later flush cannot rearm us.
        r2_diag.fault_token = token;
        r2_diag.fault = (token & errors) ? R2_USB_ERROR : R2_SHORT_TRANSFER;
        return;
    }
    if (q->pool_size != 1 || q->free_transfers || t->next) {
        r2_diag.fault = R2_BAD_QUEUE;
        return;
    }
    q->active = NULL;
    q->free_transfers = t;
    r2_diag.completed++;
}

// M0 foreground only, with interrupts masked by the caller. Neither this path
// nor the completion callback waits for USB hardware or an available slot.
void r2_submit(uint32_t base, uint32_t offset, uint32_t length)
{
    usb_queue_t *q = &usb_endpoint_bulk_in_queue;
    if (r2_diag.fault)
        return;
    // The M4 uses a 32 KiB ring. Packed samples occupy 6 KiB per 8 KiB slot.
    if (base != 0x20004000u || offset >= 0x8000u ||
        !((length == 0x4000u && offset % 0x4000u == 0) ||
          (length == 0x1800u && offset % 0x2000u == 0))) {
        r2_diag.fault = R2_INVALID_BLOCK;
        return;
    }
    if (!q->endpoint || q->endpoint->address != 0x81 || q->pool_size != 1) {
        r2_diag.fault = R2_BAD_QUEUE;
        return;
    }
    // Stock stop/reset can put the descriptor back on the free list before
    // the hardware confirms a flush. One outstanding slot means the counters
    // differ even across wrap. Only r2_complete can acknowledge it here.
    usb_transfer_t *pending = q->active;
    if (!pending && r2_diag.submitted != r2_diag.completed) {
        r2_diag.fault = R2_UNCONFIRMED_FLUSH;
        return;
    }
    if (pending) {
        const uint32_t address = pending->td.buffer_pointer_page[0];
        const uint32_t token = pending->td.total_bytes;
        // A producer report overlapping the active range is evidence of
        // possible data loss. This cannot undo bytes already sent to the host.
        if ((token & USB_TD_DTD_TOKEN_STATUS_ACTIVE) &&
            base + offset < address + pending->maximum_length &&
            address < base + offset + length) {
            r2_diag.fault_token = token;
            r2_diag.fault = R2_RING_REUSE;
            return;
        }
    }
    if (pending || !q->free_transfers ||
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
    q->free_transfers = NULL;
    t->maximum_length = length;
    t->td.next_dtd_pointer = USB_TD_NEXT_DTD_POINTER_TERMINATE;
    t->td.total_bytes = USB_TD_DTD_TOKEN_TOTAL_BYTES(length) |
                        USB_TD_DTD_TOKEN_IOC | USB_TD_DTD_TOKEN_STATUS_ACTIVE;
    for (uint32_t i = 0; i < 5; i++)
        t->td.buffer_pointer_page[i] = (i * 4096u < length) ? base + offset + i * 4096u : 0;
    q->active = t;
    r2_diag.submitted++;
    usb_endpoint_prime(q->endpoint, &t->td);
}

#endif
