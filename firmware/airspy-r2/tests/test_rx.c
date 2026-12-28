// SPDX-License-Identifier: GPL-3.0-or-later
// Native fault injection for the exact M0 queue code. No MMIO or sample buffers.
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

#ifdef NDEBUG
#error "The RX tests require assertions"
#endif

// LPC43xx register fields and the subset of Airspy queue types used by rx_queue.h.
#define USB_TD_DTD_TOKEN_STATUS_ACTIVE 0x80u
#define USB_TD_DTD_TOKEN_STATUS_HALTED 0x40u
#define USB_TD_DTD_TOKEN_STATUS_BUFFER_ERROR 0x20u
#define USB_TD_DTD_TOKEN_STATUS_TRANSACTION_ERROR 0x08u
#define USB_TD_DTD_TOKEN_IOC 0x8000u
#define USB_TD_DTD_TOKEN_TOTAL_BYTES_MASK 0x7fff0000u
#define USB_TD_DTD_TOKEN_TOTAL_BYTES(x) ((x) << 16)
#define USB_TD_NEXT_DTD_POINTER_TERMINATE 1u
#define USB0_ENDPTPRIME_PETB(x) ((x) << 16)
#define USB0_ENDPTFLUSH_FETB(x) ((x) << 16)
#define USB0_ENDPTCOMPLETE_ETCE(x) ((x) << 16)

typedef struct { uint8_t address; } usb_endpoint_t;
typedef struct {
    volatile uint32_t next_dtd_pointer, total_bytes, buffer_pointer_page[5];
} usb_transfer_descriptor_t;
typedef struct usb_queue usb_queue_t;
typedef struct usb_transfer {
    struct usb_transfer *next;
    usb_transfer_descriptor_t td;
    unsigned maximum_length;
    usb_queue_t *queue;
} usb_transfer_t;
struct usb_queue {
    usb_endpoint_t *endpoint;
    unsigned pool_size;
    usb_transfer_t *volatile free_transfers, *volatile active;
};

static usb_queue_t usb_endpoint_bulk_in_queue;
static usb_queue_t *const q = &usb_endpoint_bulk_in_queue;
static usb_transfer_t slot;
static usb_endpoint_t rx;
static volatile uint32_t USB0_ENDPTPRIME, USB0_ENDPTFLUSH, USB0_ENDPTCOMPLETE;
static bool ready;
static unsigned primes;

static bool usb_endpoint_is_ready(const usb_endpoint_t *ep)
{
    assert(ep == &rx && ep->address == 0x81);
    return ready;
}

static void usb_endpoint_prime(const usb_endpoint_t *ep, usb_transfer_descriptor_t *td)
{
    assert(ep == &rx && td == &slot.td && !ready);
    assert(q->active == &slot && !q->free_transfers);
    assert(td->total_bytes == (slot.maximum_length << 16 | 0x8080u));
    primes++;
}

#include "../rx_queue.h"

enum { BASE = 0x20004000, RAW = 0x4000, PACKED = 0x1800, EP1_IN = 1u << 17 };

static void reset(void)
{
    USB0_ENDPTPRIME = USB0_ENDPTFLUSH = USB0_ENDPTCOMPLETE = 0;
    ready = false;
    primes = 0;
    r2_diag = (struct r2_diagnostics){0};
    rx.address = 0x81;
    slot = (usb_transfer_t){.queue = q};
    *q = (usb_queue_t){.endpoint = &rx, .pool_size = 1, .free_transfers = &slot};
}

static void tokens(void)
{
    const unsigned residues[] = {0, 1, PACKED - 1, PACKED, RAW - 1, RAW, 0x7fff};
    for (unsigned i = 0; i < sizeof residues / sizeof residues[0]; i++) {
        for (unsigned status = 0; status < 256; status++) {
            reset();
            r2_submit(BASE, 0, RAW);
            uint32_t token = (residues[i] << 16) | 0x8000u | status;
            slot.td.total_bytes = token;
            r2_complete(&rx);
            r2_complete(&rx);  // duplicate interrupt
            if (status & 0x80u) {
                assert(!r2_diag.fault && !r2_diag.completed && q->active == &slot);
                r2_submit(BASE, RAW, RAW);
                assert(r2_diag.busy == 1 && slot.td.total_bytes == token);
                slot.td.total_bytes = 0;
                r2_complete(&rx);
            } else if ((status & 0x68u) || residues[i]) {
                unsigned fault = status & 0x68u ? R2_USB_ERROR : R2_SHORT_TRANSFER;
                assert(q->active == &slot && !q->free_transfers);
                slot.td.total_bytes = 0;
                r2_complete(&rx);
                assert(!r2_diag.completed && q->active == &slot);
                q->active = NULL;  // simulate a later software flush
                q->free_transfers = &slot;
                r2_submit(BASE, 0, RAW);
                assert(primes == 1 && !q->active && r2_diag.fault == fault);
                assert(r2_diag.fault_token == token);
                continue;
            }
            assert(!r2_diag.fault && r2_diag.completed == 1);
            assert(!q->active && q->free_transfers == &slot && primes == 1);
        }
    }
}

static void ring(void)
{
    reset();
    r2_diag.submitted = r2_diag.completed = r2_diag.busy = UINT32_MAX;
    // Traffic on other endpoints must not prevent EP1 IN progress.
    USB0_ENDPTPRIME = USB0_ENDPTFLUSH = USB0_ENDPTCOMPLETE = 0x003d003fu;
    usb_endpoint_t other = {.address = 0x80};
    r2_complete(&rx);  // no active transfer
    for (unsigned i = 0; i < 65536; i++) {
        bool packed = (i & 4u) != 0;
        unsigned offset = packed ? (i % 4) * 8192 : (i % 2) * 16384;
        unsigned length = packed ? PACKED : RAW;
        r2_submit(BASE, offset, length);
        assert(primes == i + 1 && slot.maximum_length == length);
        assert(slot.td.next_dtd_pointer == 1);
        for (unsigned j = 0; j < 5; j++) {
            uint32_t page = j < (packed ? 2u : 4u) ? BASE + offset + j * 4096 : 0;
            assert(slot.td.buffer_pointer_page[j] == page);
        }
        slot.td.total_bytes = 0;
        r2_complete(&other);
        r2_submit(BASE, 0, RAW);
        assert(q->active == &slot && r2_diag.busy == i);
        r2_complete(&rx);
        assert(r2_diag.submitted == i && r2_diag.completed == i && !r2_diag.fault);
    }
}

static void busy_paths(void)
{
    reset();
    volatile uint32_t *const flags[] = {&USB0_ENDPTPRIME, &USB0_ENDPTFLUSH, &USB0_ENDPTCOMPLETE};
    for (unsigned i = 0; i < 3; i++) {
        *flags[i] = EP1_IN;
        r2_submit(BASE, 0, RAW);
        *flags[i] = 0;
    }
    ready = true;
    r2_submit(BASE, 0, RAW);
    ready = false;
    q->free_transfers = NULL;
    r2_submit(BASE, 0, RAW);
    assert(!primes && r2_diag.busy == 5 && !r2_diag.fault);
    q->free_transfers = &slot;
    r2_submit(BASE, RAW, RAW);
    assert(primes == 1 && slot.td.buffer_pointer_page[0] == BASE + RAW);
}

static void delayed_dma(void)
{
    for (unsigned packed = 0; packed < 2; packed++) {
        unsigned stride = packed ? 8192 : RAW;
        unsigned length = packed ? PACKED : RAW;
        reset();
        r2_submit(BASE, 0, length);
        for (unsigned offset = stride; offset < 32768; offset += stride) {
            r2_submit(BASE, offset, length);
            assert(!r2_diag.fault && primes == 1);
        }
        r2_submit(BASE, 0, length);
        assert(r2_diag.fault == R2_RING_REUSE);
        slot.td.total_bytes = 0;
        r2_complete(&rx);
        r2_submit(BASE, stride, length);
        assert(primes == 1 && !r2_diag.completed);
    }
    reset();
    r2_diag.submitted = r2_diag.completed = UINT32_MAX;
    r2_submit(BASE, RAW, RAW);
    // Software reclaimed the slot during stop. No confirmed DMA completion.
    q->active = NULL;
    q->free_transfers = &slot;
    r2_submit(BASE, 0, PACKED);
    assert(r2_diag.fault == R2_UNCONFIRMED_FLUSH && primes == 1);
    r2_complete(&rx);
    r2_submit(BASE, 8192, PACKED);
    assert(primes == 1 && r2_diag.completed == UINT32_MAX);
}

static void invalid_blocks(void)
{
    const uint32_t blocks[][3] = {
        {BASE, 0, 0}, {BASE, 8192, RAW}, {BASE, 4096, PACKED}, {BASE, 0, RAW + 1},
        {BASE, 32768, RAW}, {BASE, UINT32_MAX, PACKED}, {BASE, 0, UINT32_MAX},
        {0, 0, RAW}, {UINT32_MAX, RAW, RAW}
    };
    for (unsigned i = 0; i < sizeof blocks / sizeof blocks[0]; i++) {
        reset();
        r2_submit(blocks[i][0], blocks[i][1], blocks[i][2]);
        r2_submit(BASE, 0, RAW);
        assert(!primes && r2_diag.fault == R2_INVALID_BLOCK);
    }
}

static void invalid_queues(bool completing)
{
    for (unsigned i = 0; i < (completing ? 6u : 5u); i++) {
        reset();
        if (completing) {
            r2_submit(BASE, 0, RAW);
            slot.td.total_bytes = 0;
        }
        switch (i) {
        case 0: q->pool_size = 2; break;
        case 1: slot.next = &slot; break;
        case 2: slot.queue = NULL; break;
        case 3: rx.address = 0x02; break;
        case 4: q->endpoint = NULL; break;
        case 5: q->free_transfers = &slot; break;
        }
        if (completing)
            r2_complete(q->endpoint);
        else
            r2_submit(BASE, 0, RAW);
        assert(!r2_diag.completed && primes == (unsigned)completing);
        assert(r2_diag.fault == R2_BAD_QUEUE);
    }
}

int main(void)
{
    tokens();
    ring();
    busy_paths();
    delayed_dma();
    invalid_blocks();
    invalid_queues(false);
    invalid_queues(true);
    puts("Airspy RX simulation passed (1792 token cases, 65536 transfers, queue faults).");
    return 0;
}
