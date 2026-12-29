// SPDX-License-Identifier: GPL-3.0-or-later
// SRAM-only reset exercise for the emulator. No LPC ROM or register access.
#include "../rx_shared.h"
#include "ram_profile.h"

_Static_assert(R2_STAGES == 4, "only the 32 KiB candidate has a reset model");
extern volatile uint8_t data_begin[], data_end[], data_seed[];
extern volatile uint8_t lab_bss[], lab_bss_end[];
extern uint32_t lab_init(uint32_t run), lab_arm(uint32_t run);

// Two test CPUs, no active interrupts. A vector other than reset parks in
// a separate trap. The harness never maps address zero or installs a VTOR.
__asm__(".section .lab_vectors,\"a\"\n"
        ".word initial_sp, lab_reset\n"
#ifdef LAB_M4
        ".rept 67\n"
#else
        ".rept 46\n"
#endif
        ".word lab_trap\n.endr\n.previous\n");

enum { ENTERED = 1, OFFERED, ACCEPTED, ARMED, ANSWERED, FAILED = 255 };
enum { CLOCK_READY = 1, USB_READY = 2, BOTH = 3, MAX_POLLS = 8, PEER_POLLS = 4096 };
enum { M0_HELD = 1, SUB_HELD = 2, DMA_IDLE = 4, USB_IDLE = 8, BIAS_OFF = 16 };

// A test fixture, not a device configuration or a way to query the board.
// idle records the coordinator's observations *before* releasing either core.
extern volatile struct {
    uint32_t run, inverse, idle, profile, ready, m4, m0, reply, request, response;
} boot_record;

__attribute__((noreturn, noinline)) void lab_trap(void)
{
    for (;;)
        __asm__ volatile ("nop");
}

__attribute__((noreturn, noinline)) void lab_park(void)
{
    for (;;)
        __asm__ volatile ("nop");
}

static int session(uint32_t run)
{
    return run && boot_record.run == run && boot_record.inverse == ~run &&
           boot_record.idle == (M0_HELD | SUB_HELD | DMA_IDLE | USB_IDLE | BIAS_OFF) &&
           boot_record.profile == 25000000u;
}

static int valid(uint32_t run)
{
    return session(run) && lab_profile_valid(run);
}

// One request and reply per startup. Only M4 writes request, only M0
// writes response. These markers detect stale handoffs, not board identity.
static uint32_t ticket(uint32_t run)
{
    return run == UINT32_MAX ? 1 : run + 1;
}

static int offered(uint32_t run)
{
    return valid(run) && boot_record.ready == BOTH && boot_record.m4 == OFFERED;
}

#ifdef LAB_M4
// Cheap final recheck after slower profile and mailbox validation.
int lab_live(uint32_t run)
{
    return session(run) && boot_record.ready == BOTH && boot_record.m4 == OFFERED &&
           boot_record.reply == run && boot_record.request == ticket(run) &&
           boot_record.response == ticket(run) && boot_record.m0 == ANSWERED;
}

// Polling for the peer is separate from the short clock/USB readiness poll.
__attribute__((noinline)) int lab_wait(uint32_t run)
{
    for (unsigned i = 0; i < PEER_POLLS; i++) {
        uint32_t state = boot_record.m0;
        if (state == ACCEPTED) {
            r2_barrier();
            return boot_record.reply == run && offered(run);
        }
        if (state && state != ENTERED)
            return 0;
    }
    return 0;
}

__attribute__((noinline)) int lab_confirm(uint32_t run)
{
    for (unsigned i = 0; i < PEER_POLLS; i++) {
        uint32_t state = boot_record.m0;
        if (state == ANSWERED) {
            r2_barrier();
            return lab_profile_valid(run) && lab_live(run);
        }
        if (state != ACCEPTED)
            return 0;
    }
    return 0;
}

// Ask for fresh progress after the mailbox scan. A peer that stalled just
// after its first acknowledgement must not enable the simulated DMA.
int lab_permit(uint32_t run)
{
    if (!offered(run) || boot_record.m0 != ACCEPTED || boot_record.reply != run ||
        boot_record.request || boot_record.response)
        return 0;
    r2_barrier();
    boot_record.request = ticket(run);
    return lab_confirm(run);
}
#else
int lab_pending(uint32_t run)
{
    return offered(run) && boot_record.m0 == ENTERED && !boot_record.reply &&
           !boot_record.request && !boot_record.response;
}

__attribute__((noinline)) int lab_answer(uint32_t run)
{
    for (unsigned i = 0; i < PEER_POLLS; i++) {
        uint32_t request = boot_record.request;
        if (request) {
            r2_barrier();
            if (request != ticket(run) || !offered(run) || boot_record.reply != run ||
                boot_record.response || boot_record.m0 != ACCEPTED)
                return 0;
            boot_record.response = request;
            r2_barrier();
            boot_record.m0 = ANSWERED;
            return 1;
        }
        if (boot_record.m4 != OFFERED)
            return 0;
    }
    return 0;
}
#endif

__attribute__((noreturn)) void lab_reset(void)
{
    __asm__ volatile ("cpsid i" ::: "memory");
    const uint32_t run = boot_record.run;
#ifdef LAB_M4
    volatile uint32_t *status = &boot_record.m4;
    if (*status || boot_record.m0 || boot_record.reply)
        goto stale;
#else
    volatile uint32_t *status = &boot_record.m0;
    if (*status || boot_record.m4 != OFFERED || boot_record.reply)
        goto stale;
    r2_barrier();
#endif
    *status = ENTERED;
    if (!valid(run) || boot_record.request || boot_record.response)
        goto fail;

    // No C runtime and no flash-backed copy. Both source and destination
    // are within the SRAM pages validated before the first instruction.
    for (uintptr_t i = 0; i < (uintptr_t)data_end - (uintptr_t)data_begin; i++)
        data_begin[i] = data_seed[i];
    for (uintptr_t p = (uintptr_t)lab_bss; p < (uintptr_t)lab_bss_end; p++)
        *(volatile uint8_t *)p = 0;

    for (unsigned i = 0; i < MAX_POLLS; i++) {
        if (boot_record.ready == BOTH) {
            if (!valid(run) || !lab_init(run))
                goto fail;
#ifdef LAB_M4
            r2_barrier();
            *status = OFFERED;
            if (!lab_wait(run) || !lab_arm(run))
                goto fail;
            *status = ARMED;
#else
            if (!lab_pending(run))
                goto fail;
            boot_record.reply = run;
            r2_barrier();
            *status = ACCEPTED;
            if (!lab_answer(run))
                goto fail;
#endif
            __asm__ volatile ("cpsie i" ::: "memory");
            lab_park();
        }
    }
    goto fail;
stale:
    *status = FAILED;
    r2_barrier();
    lab_trap();
fail:
    *status = FAILED;
    lab_park();
}
