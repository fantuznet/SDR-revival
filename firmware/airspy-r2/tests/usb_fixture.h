// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <stdbool.h>
#include <stdint.h>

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
