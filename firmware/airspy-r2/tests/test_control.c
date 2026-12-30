// SPDX-License-Identifier: GPL-3.0-or-later
// CPU-only checks for the M0 vendor request guards.
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include "../rx_boot.h"

volatile uint32_t r2_live_io;

void r2_boot_stop(uint32_t reason)
{
    (void)reason;
    abort();
}

static void shared_wait(void)
{
    unsigned polls = 0;
    R2_WAIT_WHILE(++polls < R2_IO_POLLS, R2_USB_FLUSH, abort());
    assert(polls == R2_IO_POLLS);
    // A later bus reset may outlast the startup budget. The preview
    // cannot park just one streaming core in response to that delay.
    r2_live_io = 1;
    polls = 0;
    R2_WAIT_WHILE(++polls <= R2_IO_POLLS, R2_USB_FLUSH, abort());
    assert(polls == R2_IO_POLLS + 1);
}

enum { USB_REQUEST_STATUS_OK, USB_REQUEST_STATUS_STALL, USB_TRANSFER_STAGE_SETUP };
enum { RECEIVER_MODE_OFF = 0, RECEIVER_MODE_RX = 1, HW_TYPE_AIRSPY_NOS = 3 };

typedef unsigned usb_request_status_t, usb_transfer_stage_t;
typedef struct { unsigned number; } usb_configuration_t;
typedef struct { usb_configuration_t *configuration; } usb_device_t;
typedef struct {
    usb_device_t *device;
    struct { uint16_t index, value; } setup;
    unsigned in;
} usb_endpoint_t;
static struct { struct { unsigned hardware_type; } conf_hw; } board, *const airspy_conf = &board;
static unsigned power_off, acks, mode, idle = 1, receiving;
static unsigned get_receiver_mode(void) { return receiving; }
static unsigned r2_idle(void) { return idle; }
static void disable_biast_power(void) { power_off++; }
static void usb_transfer_schedule_ack(unsigned in) { assert(in == 1); acks++; }
static void set_receiver_mode(unsigned value) { mode = value; }

// Replay the actual top-level IRQ handler with an event trace. A reset
// invalidates both SETUP and completion callbacks in the same snapshot.
enum { USB0_USBSTS_D_UI = 1, USB0_USBSTS_D_UEI = 2, USB0_USBSTS_D_URI = 64 };
static usb_device_t *usb_device_usb0;
static uint32_t events;
static unsigned trace;
static uint32_t usb_get_status(void) { return events; }
static void usb_check_for_setup_events(void) { trace = 10 * trace + 1; }
static void usb_check_for_transfer_events(void) { trace = 10 * trace + 2; }
static void usb_bus_reset(usb_device_t *device)
{
    assert(device == usb_device_usb0);
    trace = 10 * trace + 3;
}

#include "control.inc"

int main(void)
{
    shared_wait();
    usb_configuration_t config = {.number = 1};
    usb_device_t device = {.configuration = &config};
    usb_endpoint_t ep = {.in = 1, .device = &device};
    for (unsigned i = 0; i <= UINT16_MAX; i++) {
        ep.setup.index = i;
        acks = power_off = 0;
        unsigned result = usb_vendor_request_set_rf_bias_command(&ep, USB_TRANSFER_STAGE_SETUP);
        assert(result == (i ? USB_REQUEST_STATUS_STALL : USB_REQUEST_STATUS_OK));
        assert(acks == !i && power_off == !i);
        for (unsigned hw = 0; hw <= 4; hw++) {
            board.conf_hw.hardware_type = hw;
            acks = 0;
            mode = 2;
            ep.setup.value = i;
            result = usb_vendor_request_set_receiver_mode(&ep, USB_TRANSFER_STAGE_SETUP);
            unsigned accept = (i == 0 || (i == 1 && hw == 3));
            assert(result == (accept ? USB_REQUEST_STATUS_OK : USB_REQUEST_STATUS_STALL));
            assert(acks == accept && mode == (accept ? i : 2));
        }
    }
    board.conf_hw.hardware_type = HW_TYPE_AIRSPY_NOS;
    ep.setup.value = RECEIVER_MODE_RX;
    for (unsigned i = 0; i < 5; i++) {
        acks = 0;
        mode = 2;
        ep.device = i == 0 ? NULL : &device;
        device.configuration = i == 1 ? NULL : &config;
        config.number = i != 2;
        receiving = i == 3;
        idle = i != 4;
        assert(usb_vendor_request_set_receiver_mode(&ep, USB_TRANSFER_STAGE_SETUP)
               == USB_REQUEST_STATUS_STALL);
        assert(!acks && mode == 2);
        usb_configuration_changed(&device);
        assert(mode == RECEIVER_MODE_OFF);
    }
    usb_device_usb0 = &device;
    for (events = 0; events < 128; events++) {
        trace = 0;
        usb0_isr();
        if (events & USB0_USBSTS_D_URI)
            assert(trace == 3);
        else
            assert(trace == ((events & USB0_USBSTS_D_UI) ? 12u : 0u));
    }
    puts("65536 bias and 327680 receiver-mode setup requests and 128 IRQ snapshots passed.");
    return 0;
}
