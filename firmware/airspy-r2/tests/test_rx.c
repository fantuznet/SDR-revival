// SPDX-License-Identifier: GPL-3.0-or-later
// Native fault injection for the exact M0 queue code with simulated SRAM and MMIO.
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

#define R2_SIMULATED 1
_Alignas(4096) uint32_t r2_adc_base[4096], r2_usb_base[4096];
#include "../rx_queue.h"

volatile struct r2_pipe cm4_data_share;
#define BASE ((uint32_t)(uintptr_t)r2_usb_base)
enum { RAW = 8192, PACKED = 6144, EP1_IN = 1u << 17 };

static void reset(void)
{
    USB0_ENDPTPRIME = USB0_ENDPTFLUSH = USB0_ENDPTCOMPLETE = 0;
    ready = false;
    primes = 0;
    r2_diag = (struct r2_diagnostics){0};
    cm4_data_share = (struct r2_pipe){.epoch = 1, .running = 1};
    rx.address = 0x81;
    slot = (usb_transfer_t){.queue = q};
    *q = (usb_queue_t){.endpoint = &rx, .pool_size = 1, .free_transfers = &slot};
}

#ifndef R2_PIPE_TEST
static void publish(uint32_t length)
{
    uint32_t index = cm4_data_share.published % 2;
    assert(cm4_data_share.published - cm4_data_share.retired < 2);
    cm4_data_share.slots[index].epoch = cm4_data_share.epoch;
    cm4_data_share.slots[index].length = length;
    cm4_data_share.published++;
}

static void tokens(void)
{
    const unsigned residues[] = {0, 1, PACKED - 1, PACKED, RAW - 1, RAW, 0x7fff};
    for (unsigned i = 0; i < sizeof residues / sizeof residues[0]; i++) {
        for (unsigned status = 0; status < 256; status++) {
            reset();
            publish(RAW);
            r2_service();
            uint32_t token = (residues[i] << 16) | 0x8000u | status;
            slot.td.total_bytes = token;
            r2_complete(&rx);
            r2_complete(&rx);  // duplicate interrupt
            if (status & 0x80u) {
                assert(!r2_diag.fault && !r2_diag.completed && q->active == &slot);
                publish(RAW);
                r2_service();
                assert(r2_diag.busy == 1 && slot.td.total_bytes == token);
                assert(cm4_data_share.retired == 0);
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
                r2_service();
                assert(primes == 1 && !q->active && r2_diag.fault == fault);
                assert(r2_diag.fault_token == token && cm4_data_share.retired == 0);
                continue;
            }
            assert(!r2_diag.fault && r2_diag.completed == 1);
            assert(cm4_data_share.retired == 1);
            assert(!q->active && q->free_transfers == &slot && primes == 1);
        }
    }
}

static void ring(void)
{
    reset();
    r2_diag.submitted = r2_diag.completed = r2_diag.busy = UINT32_MAX;
    cm4_data_share.published = cm4_data_share.retired = UINT32_MAX;
    // Traffic on other endpoints must not prevent EP1 IN progress.
    USB0_ENDPTPRIME = USB0_ENDPTFLUSH = USB0_ENDPTCOMPLETE = 0x003d003fu;
    usb_endpoint_t other = {.address = 0x80};
    r2_complete(&rx);  // no active transfer
    r2_service();
    assert(!primes && r2_idle());
    for (unsigned i = 0; i < 65536; i++) {
        bool packed = (i & 4u) != 0;
        unsigned offset = (1u - i % 2) * RAW;
        unsigned length = packed ? PACKED : RAW;
        publish(length);
        r2_service();
        assert(primes == i + 1 && slot.maximum_length == length);
        assert(slot.td.next_dtd_pointer == 1);
        for (unsigned j = 0; j < 5; j++) {
            uint32_t page = j < 2 ? BASE + offset + j * 4096 : 0;
            assert(slot.td.buffer_pointer_page[j] == page);
        }
        slot.td.total_bytes = 0;
        r2_complete(&other);
        assert(!r2_idle() && !r2_diag.fault);
        r2_service();
        assert(q->active == &slot && r2_diag.busy == i);
        r2_complete(&rx);
        assert(cm4_data_share.published == i && cm4_data_share.retired == i);
        assert(r2_diag.submitted == i && r2_diag.completed == i && r2_idle());
    }
}

static void busy_paths(void)
{
    reset();
    publish(RAW);
    volatile uint32_t *const flags[] = {&USB0_ENDPTPRIME, &USB0_ENDPTFLUSH, &USB0_ENDPTCOMPLETE};
    for (unsigned i = 0; i < 3; i++) {
        *flags[i] = EP1_IN;
        r2_service();
        *flags[i] = 0;
    }
    ready = true;
    r2_service();
    ready = false;
    q->free_transfers = NULL;
    r2_service();
    assert(!primes && r2_diag.busy == 5 && !r2_diag.fault);
    assert(!cm4_data_share.retired);
    q->free_transfers = &slot;
    r2_service();
    assert(primes == 1 && slot.td.buffer_pointer_page[0] == BASE);
}

static void delayed_usb(void)
{
    reset();
    cm4_data_share.published = cm4_data_share.retired = UINT32_MAX;
    publish(RAW);
    r2_service();
    publish(RAW);
    // A stop and restart must never discard a slot that USB still owns.
    cm4_data_share.running = 0;
    cm4_data_share.epoch++;
    for (unsigned i = 0; i < 128; i++) {
        r2_service();
        assert(primes == 1 && !r2_diag.fault && cm4_data_share.retired == UINT32_MAX);
        assert(slot.td.buffer_pointer_page[0] == BASE + RAW);
    }
    cm4_data_share.running = 1;
    r2_service();
    assert(cm4_data_share.retired == UINT32_MAX);
    slot.td.total_bytes = 0;
    r2_complete(&rx);
    assert(cm4_data_share.retired == 0);
    r2_service();  // discard old queued slot
    assert(cm4_data_share.retired == 1 && r2_diag.stale == 1 && primes == 1 && r2_idle());
    publish(PACKED);
    r2_service();
    assert(primes == 2 && slot.maximum_length == PACKED);
}

static void restart(void)
{
    reset();
    publish(PACKED);
    publish(PACKED);
    cm4_data_share.running = 0;
    r2_service();
    assert(!primes && !cm4_data_share.retired);
    cm4_data_share.epoch++;
    cm4_data_share.running = 1;
    r2_service();
    assert(!primes && r2_diag.stale == 2 && cm4_data_share.retired == 2);
    publish(RAW);
    cm4_data_share.dma_fault = 1;
    r2_service();
    assert(!primes && !r2_idle() && cm4_data_share.retired == 2);
}

static void flushed(void)
{
    reset();
    r2_diag.submitted = r2_diag.completed = UINT32_MAX;
    publish(RAW);
    r2_service();
    // Software reclaimed the slot during stop. No confirmed DMA completion.
    q->active = NULL;
    q->free_transfers = &slot;
    assert(!r2_idle());
    cm4_data_share.epoch++;
    r2_service();
    assert(r2_diag.fault == R2_UNCONFIRMED_FLUSH && primes == 1);
    r2_complete(&rx);
    r2_service();
    assert(primes == 1 && r2_diag.completed == UINT32_MAX && !cm4_data_share.retired);
}

static void invalid_blocks(void)
{
    const uint32_t lengths[] = {0, PACKED - 1, PACKED + 1, RAW + 1, 16384, UINT32_MAX};
    for (unsigned i = 0; i < sizeof lengths / sizeof lengths[0]; i++) {
        reset();
        publish(lengths[i]);
        r2_service();
        cm4_data_share.slots[0].length = RAW;
        r2_service();
        assert(!primes && !cm4_data_share.retired && r2_diag.fault == R2_INVALID_BLOCK);
    }
    reset();
    publish(RAW);
    cm4_data_share.published = 3;
    r2_service();
    assert(!primes && !cm4_data_share.retired && r2_diag.fault == R2_INVALID_BLOCK);
}

static void invalid_queues(bool completing)
{
    for (unsigned i = 0; i < (completing ? 8u : 5u); i++) {
        reset();
        publish(RAW);
        if (completing) {
            r2_service();
            slot.td.total_bytes = 0;
        }
        switch (i) {
        case 0: q->pool_size = 2; break;
        case 1: slot.next = &slot; break;
        case 2: slot.queue = NULL; break;
        case 3: rx.address = 0x02; break;
        case 4: q->endpoint = NULL; break;
        case 5: q->free_transfers = &slot; break;
        case 6: r2_diag.pending++; break;
        case 7: r2_diag.submitted++; break;
        }
        if (completing)
            r2_complete(q->endpoint);
        else
            r2_service();
        assert(!r2_diag.completed && primes == (unsigned)completing);
        assert(!cm4_data_share.retired && r2_diag.fault == R2_BAD_QUEUE);
    }
}

int main(void)
{
    tokens();
    ring();
    busy_paths();
    delayed_usb();
    restart();
    flushed();
    invalid_blocks();
    invalid_queues(false);
    invalid_queues(true);
    puts("Airspy RX simulation passed (1792 token cases, 65536 transfers, queue faults).");
    return 0;
}
#endif
