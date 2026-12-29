// SPDX-License-Identifier: GPL-3.0-or-later
// CPU-only checks for the M0 vendor request guards.
#include <assert.h>
#include <stdint.h>
#include <stdio.h>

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

#include "control.inc"

int main(void)
{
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
    puts("65536 bias and 327680 receiver-mode setup requests passed.");
    return 0;
}
