// SPDX-License-Identifier: GPL-3.0-or-later
// Freestanding functions called from check_ram.py in two isolated ARM CPUs.
// Only the reset test adds synthetic vectors. No peripheral addresses,
// vendor startup or persistent storage.
#include "../rx_shared.h"
#include <stdbool.h>

#ifdef LAB_RESET
extern int lab_active(void);
extern void lab_fail(void);
extern int lab_receipt(void);
extern void lab_baseline(void);

// Reset lab only. The coordinator schedules both progress observers even
// when waiting for a peer. No spinning here and no timeout-based reclaim.
extern volatile struct {
    uint32_t request, frozen, grant, inverse, confirmed;
} stream_record;
static uint32_t last;  // private to each CPU, last completed pause

static int granted(uint32_t epoch)
{
    if (stream_record.grant != epoch)
        return 0;
    r2_barrier();
    return stream_record.inverse == (epoch ? ~epoch : 0);
}

static int settled(void)
{
    return stream_record.request == last && stream_record.frozen == last &&
           stream_record.confirmed == last && granted(last);
}

static int current(void) { return cm4_data_share.epoch == last + 1u; }

static int warmed(uint32_t epoch)
{
    return cm4_data_share.priming_epoch == epoch && cm4_data_share.armed_epoch == epoch;
}

int lab_epoch_valid(void)
{
#ifndef LAB_M4
    // M4 can publish the next stream before M0 observes the release.
    extern int lab_released(void);
    if (lab_released())
        return 1;
#endif
    return current();
}
#else
static inline int lab_active(void) { return 1; }
#endif

// One cold start per CPU. Neither the stack nor shared SRAM is presumed zero.
// The offer lives outside the production mailbox. Its run ID distinguishes
// test sessions, and is not an authentication or hardware identity check.
extern volatile uint8_t lab_bss[], lab_bss_end[];
extern volatile struct offer {
    uint32_t run, slots, address, mailbox, accepted, drained;
} lab_offer;

static void clear_state(void)
{
    for (uintptr_t p = (uintptr_t)lab_bss; p < (uintptr_t)lab_bss_end; p++)
        *(volatile uint8_t *)p = 0;
}

static int matches(uint32_t run)
{
    if (!run || lab_offer.run != run)
        return 0;
    r2_barrier();
    return lab_offer.slots == R2_STAGES &&
           lab_offer.address == (uint32_t)(uintptr_t)r2_usb_base &&
           lab_offer.mailbox == sizeof(cm4_data_share);
}

#ifdef LAB_M4
static volatile struct {
    uint32_t C0DESTADDR, C0LLI, INTTCSTAT, INTERRSTAT, ENBLDCHNS;
} dma;
#define LPC_GPDMA (&dma)
// Synthetic DMA controller. A zero source token stands for the test
// samples supplied by the coordinator. No peripheral register is mapped.
struct capture_lli { uint32_t source, destination, next, words; };
_Static_assert(sizeof(struct capture_lli) == 16, "unexpected descriptor stride");
#if R2_SRAM_LAB != 2
__attribute__((section(".adchs")))
#endif
_Alignas(16) static volatile struct capture_lli adchs_dma_lli[2];

static struct capture_lli descriptor(unsigned half)
{
    return (struct capture_lli){
        0, (uint32_t)(uintptr_t)&r2_adc_base[half * R2_WORDS],
        (uint32_t)(uintptr_t)&adchs_dma_lli[1u - half], R2_WORDS
    };
}

int lab_ring_valid(void)
{
    for (unsigned i = 0; i < 2; i++) {
        const struct capture_lli expected = descriptor(i);
        const volatile struct capture_lli *p = &adchs_dma_lli[i];
        if (p->source != expected.source || p->destination != expected.destination ||
            p->next != expected.next || p->words != expected.words)
            return false;
    }
    return true;
}

volatile int use_packing;
static inline void r2_ack_tc(void) { dma.INTTCSTAT = 0; }
static inline void r2_ack_error(void) { dma.INTERRSTAT = 0; }
#include "../rx_capture.h"

// Directly initialised data, separate from the cleared BSS. A repeated
// request cannot erase slots while a transfer is held or quarantined.
static volatile uint32_t cold = 1;
uint32_t lab_init(uint32_t run)
{
    if (!cold || !run)
        return 0;
    cold = 0;
    clear_state();
#ifdef LAB_RESET
    if (!settled())
        return 0;
#endif
    // When USB uses local SRAM, the descriptor page is outside BSS.
    for (unsigned i = 0; i < 2; i++)
        adchs_dma_lli[i] = descriptor(i);
    if (!lab_ring_valid())
        return 0;
    lab_offer.run = lab_offer.accepted = lab_offer.drained = 0;
    volatile uint8_t *pipe = (volatile uint8_t *)&cm4_data_share;
    for (unsigned i = 0; i < sizeof(cm4_data_share); i++)
        pipe[i] = 0;
    volatile uint32_t *staging = r2_usb_base;
    for (unsigned i = 0; i < R2_STAGES * R2_WORDS; i++)
        staging[i] = 0;
    lab_offer.slots = R2_STAGES;
    lab_offer.address = (uint32_t)(uintptr_t)r2_usb_base;
    lab_offer.mailbox = sizeof(cm4_data_share);
    r2_barrier();
    lab_offer.run = run;
    return 1;
}

static int cold_mailbox(void)
{
    // On first arm even one old marker could bypass the warm-up or
    // publish a stale slot. Do not enable simulated DMA in this case.
    const volatile uint8_t *pipe = (const volatile uint8_t *)&cm4_data_share;
    for (unsigned i = 0; i < sizeof(cm4_data_share); i++)
        if (pipe[i])
            return 0;
    return 1;
}

uint32_t lab_arm(uint32_t run)
{
    if (lab_offer.accepted != run || lab_offer.drained)
        return 0;
    r2_barrier();
    if (!matches(run) || !cold_mailbox() || !lab_ring_valid())
        return 0;
#ifdef LAB_RESET
    extern int lab_permit(uint32_t), lab_live(uint32_t);
    // The peer can stall or restart during the second handshake. No
    // legitimate writer owns any receive slot or descriptor before first arm.
    if (!lab_permit(run) || !cold_mailbox() || lab_offer.accepted != run ||
        lab_offer.drained || !matches(run) || !settled() || !lab_ring_valid() || !lab_live(run))
        return 0;
#endif
    lab_offer.accepted = 0;
    dma.ENBLDCHNS = 1;
    r2_start();
    return cm4_data_share.running;
}

#ifdef LAB_RESET
// M4 foreground. Dispatch a pending terminal count before freezing. The
// producer stays logically running until M0 drains every published block.
static bool frozen;
static uint32_t format_epoch;
uint32_t lab_freeze(uint32_t run, uint32_t epoch)
{
    if (!lab_active() || !matches(run) || frozen || epoch != last + 1u ||
        stream_record.request != epoch || stream_record.frozen != last || !granted(last))
        return 0;
    if (!current() || dma.ENBLDCHNS != 1 || dma.INTERRSTAT ||
        cm4_data_share.dma_fault || !cm4_data_share.running) {
        lab_fail();
        return 0;
    }
    if (dma.INTTCSTAT)
        return 0;
    dma.ENBLDCHNS = 0;
    frozen = true;
    r2_barrier();
    stream_record.frozen = epoch;
    return 1;
}

uint32_t lab_restart(uint32_t run, uint32_t epoch)
{
    if (!lab_active() || !matches(run) || !frozen || epoch != last + 1u ||
        !granted(epoch))
        return 0;
    if (stream_record.request != epoch || stream_record.frozen != epoch ||
        stream_record.confirmed != last || !warmed(epoch) || cm4_data_share.ready_epoch != epoch ||
        dma.ENBLDCHNS || dma.INTTCSTAT || dma.INTERRSTAT || !current() ||
        cm4_data_share.dma_fault || !cm4_data_share.running ||
        cm4_data_share.published != cm4_data_share.retired || !lab_receipt()) {
        lab_fail();
        return 0;
    }
    // The channel is already frozen. Keep the logical run live so that
    // M0 can poll between the epoch change and its ready acknowledgement.
    last = epoch;
    r2_start();
    return cm4_data_share.running;
}

uint32_t lab_resume(uint32_t run, uint32_t epoch)
{
    if (!lab_active() || !matches(run) || !frozen || !last || epoch != last ||
        stream_record.request != epoch || stream_record.confirmed != epoch)
        return 0;
    r2_barrier();
    if (!current() || !settled() || !warmed(epoch) ||
        cm4_data_share.ready_epoch != epoch + 1u ||
        dma.ENBLDCHNS || dma.INTTCSTAT || dma.INTERRSTAT ||
        cm4_data_share.dma_fault || !cm4_data_share.running ||
        cm4_data_share.published != cm4_data_share.retired || !lab_receipt() ||
        !lab_active()) {
        lab_fail();
        return 0;
    }
    lab_baseline();
    frozen = false;
    dma.ENBLDCHNS = 1;
    return lab_active();
}
#else
uint32_t lab_restart(uint32_t run)
{
    if (!lab_active() || !matches(run) || !cm4_data_share.running ||
        lab_offer.drained != cm4_data_share.epoch)
        return 0;
    lab_offer.drained = 0;
    r2_stop();
    r2_start();
    return cm4_data_share.running;
}
#endif

uint32_t lab_capture(unsigned half, unsigned packed)
{
    if (!lab_active() || half > 1 || packed > 1)
        return 0;
#ifdef LAB_RESET
    if (dma.INTTCSTAT || !settled() || frozen || !current() ||
        (last && cm4_data_share.ready_epoch != last + 1u))
        return 0;
    if (format_epoch == last + 1u && use_packing != (int)packed)
        return 0;
    format_epoch = last + 1u;
#else
    // The reset model already rechecks both descriptors in lab_active().
    if (!lab_ring_valid()) {
        cm4_data_share.dma_fault = 1;
        r2_stop();
        return 0;
    }
#endif
    use_packing = (int)packed;
    const volatile struct capture_lli *active = &adchs_dma_lli[1u - half];
    dma.C0DESTADDR = active->destination;
    dma.C0LLI = active->next;
    dma.INTTCSTAT = 1;
#ifdef LAB_RESET
    return 1; // The coordinator dispatches the mapped DMA vector separately.
#else
    dma_isr();
    return cm4_data_share.published;
#endif
}

#ifdef LAB_RESET
int lab_disable(void)
{
    const int enabled = dma.ENBLDCHNS == 1;
    dma.ENBLDCHNS = 0;
    return enabled;
}

void lab_irq(void)
{
    if (!lab_active())
        return;
    if (!(dma.ENBLDCHNS & 1u)) {
        lab_fail();
        return;
    }
    dma_isr();
    if (cm4_data_share.dma_fault)
        lab_fail();
}
#endif
#else
// Use the staged Airspy queue and libopencm3 descriptor ABI, replacing only
// hardware register access, busy detection and priming with volatile state.
#include <stddef.h>
#include <usb_queue.h>
#undef USB0_ENDPTPRIME
#undef USB0_ENDPTFLUSH
#undef USB0_ENDPTCOMPLETE
static volatile uint32_t USB0_ENDPTPRIME, USB0_ENDPTFLUSH, USB0_ENDPTCOMPLETE;
static unsigned primes;
static bool ready;
static void r2_complete(usb_endpoint_t *ep);
static usb_endpoint_t rx = {.address = 0x81, .transfer_complete = r2_complete};
static usb_transfer_t slot;
static usb_queue_t usb_endpoint_bulk_in_queue = {
    .endpoint = &rx, .pool_size = 1, .free_transfers = &slot
};
static usb_queue_t *const q = &usb_endpoint_bulk_in_queue;
_Static_assert(sizeof(usb_transfer_descriptor_t) == 32, "unexpected dTD size");
_Static_assert(offsetof(usb_transfer_t, td) == 64, "unexpected dTD offset");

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

uint32_t lab_init(uint32_t run)
{
    if (!matches(run) || lab_offer.accepted || lab_offer.drained ||
        cm4_data_share.running || cm4_data_share.epoch)
        return 0;
    r2_barrier();
    clear_state();
    if (q->active || q->free_transfers != &slot || q->endpoint != &rx ||
        q->pool_size != 1 || rx.address != 0x81 || rx.transfer_complete != r2_complete)
        return 0;
    slot.queue = q;
#ifdef LAB_RESET
    extern int lab_pending(uint32_t);
    if (!lab_pending(run) || !settled())
        return 0;
#endif
    r2_barrier();
    lab_offer.accepted = run;
    return 1;
}

uint32_t lab_ready(void)
{
#ifdef LAB_RESET
    if (last || !settled() || !current() || cm4_data_share.ready_epoch)
        return 0;
#endif
    if (!lab_active() || !cm4_data_share.running || !r2_idle())
        return 0;
    r2_tuner_ready();
    return 1;
}

#ifndef LAB_RESET
uint32_t lab_drain(void)
{
    if (!lab_active() || !cm4_data_share.running || ready || !r2_idle() ||
        q->free_transfers != &slot)
        return 0;
    r2_barrier();
    lab_offer.drained = cm4_data_share.epoch;
    return 1;
}
#endif

uint32_t lab_descriptor(void) { return (uint32_t)(uintptr_t)&slot.td; }

#ifdef LAB_RESET
static uint32_t held_sequence;
static bool pending, authorized, observed;
static uint32_t returned;

// Trigger only on a healthy, owned transfer. An error or ambiguous
// completion requires an independent simulated cold return.
uint32_t lab_pause(uint32_t run, uint32_t epoch)
{
    if (!lab_active() || !matches(run) || epoch != last + 1u || epoch > UINT32_MAX >> 4 ||
        !current() || !settled() || !ready || q->active != &slot || r2_diag.fault ||
        !cm4_data_share.running || cm4_data_share.dma_fault)
        return 0;
    stream_record.request = epoch;
    return 1;
}

static int empty(void)
{
    const uint32_t bad = USB_TD_DTD_TOKEN_STATUS_ACTIVE | USB_TD_DTD_TOKEN_STATUS_HALTED |
        USB_TD_DTD_TOKEN_STATUS_BUFFER_ERROR | USB_TD_DTD_TOKEN_STATUS_TRANSACTION_ERROR |
        USB_TD_DTD_TOKEN_TOTAL_BYTES_MASK;
    return !ready && !pending && r2_idle() && q->endpoint == &rx && rx.address == 0x81 &&
           rx.transfer_complete == r2_complete && q->pool_size == 1 &&
           q->free_transfers == &slot && slot.queue == q && !slot.next && !(slot.td.total_bytes & bad) &&
           !USB0_ENDPTPRIME && !USB0_ENDPTFLUSH && !USB0_ENDPTCOMPLETE &&
           cm4_data_share.running && cm4_data_share.published == cm4_data_share.retired &&
           cm4_data_share.retired == r2_diag.completed && lab_receipt();
}

static int drained(uint32_t run, uint32_t epoch)
{
    if (!lab_active() || !matches(run) || authorized || epoch != last + 1u ||
        stream_record.request != epoch || stream_record.frozen != epoch || !granted(last))
        return 0;
    r2_barrier();
    if (current() && empty())
        return 1;
    if (returned)
        lab_fail(); // ownership changed after the first host confirmation
    return 0;
}

// Simulated coordinator evidence, never inferred from endpoint idleness.
// One epoch-tagged confirmation per outstanding host buffer (test_host.c).
uint32_t lab_returned(uint32_t run, uint32_t tag)
{
    const uint32_t bit = 1u << (tag & 15u);
    if (!drained(run, tag >> 4) || (returned & bit))
        return 0;
    returned |= bit;
    return 1;
}

uint32_t lab_drain(uint32_t run, uint32_t epoch)
{
    if (!drained(run, epoch) || returned != 0xffffu)
        return 0;
    if (!observed) {
        observed = true;
        return 0;
    }
    authorized = true;
    stream_record.inverse = ~epoch;
    r2_barrier();
    stream_record.grant = epoch;
    return 1;
}

int lab_released(void)
{
    return authorized && cm4_data_share.epoch == last + 2u && granted(last + 1u);
}

uint32_t lab_reopen(uint32_t run, uint32_t epoch)
{
    if (!lab_active() || !matches(run) || epoch != last + 1u || !lab_released())
        return 0;
    r2_barrier();
    if (stream_record.request != epoch || stream_record.frozen != epoch || !empty() ||
        stream_record.confirmed != last || !warmed(epoch) || cm4_data_share.ready_epoch != epoch) {
        lab_fail();
        return 0;
    }
    last = epoch;
    returned = 0;
    observed = authorized = false;
    lab_baseline();
    r2_tuner_ready();
    r2_barrier();
    stream_record.confirmed = epoch;
    return 1;
}
#endif

uint32_t lab_poll(void)
{
    if (!lab_active() || lab_offer.drained)
        return 0;
#ifdef LAB_RESET
    if (authorized || returned || !current() ||
        (stream_record.request != last && stream_record.frozen == last))
        return 0;
    const uint32_t retired = cm4_data_share.retired;
    const uint32_t queued = cm4_data_share.published - retired;
    r2_barrier();
    const volatile struct r2_slot *next = &cm4_data_share.slots[retired % R2_STAGES];
    const uint32_t advance = queued ? next->sequence - held_sequence : 0;
    // This exercise never discards a stale slot to unblock a new stream.
    // Gaps are legal after an unstable copy. A new submission must still
    // advance within the unsigned half-range, even across counter wrap.
    if (queued > R2_STAGES || retired != r2_diag.completed ||
        (queued && (next->epoch != last + 1u ||
                    (!q->active && (!advance || advance >= 0x80000000u))))) {
        lab_fail();
        return 0;
    }
    const uint32_t previous = r2_diag.submitted;
#endif
    r2_service();
#ifdef LAB_RESET
    if (previous != r2_diag.submitted)
        held_sequence = cm4_data_share.slots[r2_diag.pending % R2_STAGES].sequence;
#endif
    return ready && !r2_diag.fault && primes == r2_diag.submitted
           ? slot.td.buffer_pointer_page[0] : 0;
}

uint32_t lab_length(void) { return slot.td.total_bytes; }

uint32_t lab_page(unsigned index)
{
    return index < 5 ? slot.td.buffer_pointer_page[index] : 0;
}

#ifdef LAB_RESET
static uint32_t completion;

// The simulated event source identifies which submission it observed.
// This ticket is external to the dTD. Real USB hardware does not supply it.
uint32_t lab_finish(uint32_t token, uint32_t ticket)
{
    if (!lab_active() || !ready || pending || q->active != &slot ||
        ticket != r2_diag.pending)
        return 0;
    completion = token;
    pending = true;
    return 1;
}

void lab_irq(void)
{
    if (!lab_active() || !pending)
        return;
    // Validate the descriptor while M0 still owns the stage. DMA can
    // overwrite it as soon as the completion callback retires this block.
    const uint32_t index = r2_diag.pending % R2_STAGES;
    const volatile struct r2_slot *held = &cm4_data_share.slots[index];
    const uint32_t bytes = held->length;
    const uint32_t address = (uint32_t)(uintptr_t)&r2_usb_base[index * R2_WORDS];
    const uint32_t used = cm4_data_share.published - r2_diag.pending;
    if (!used || used > R2_STAGES || cm4_data_share.retired != r2_diag.pending ||
        !current() || held->epoch != cm4_data_share.epoch || held->sequence != held_sequence ||
        (bytes != R2_BYTES && bytes != R2_PACKED) || bytes != slot.maximum_length ||
        slot.td.next_dtd_pointer != USB_TD_NEXT_DTD_POINTER_TERMINATE ||
        slot.td.total_bytes != (USB_TD_DTD_TOKEN_TOTAL_BYTES(bytes) |
            USB_TD_DTD_TOKEN_IOC | USB_TD_DTD_TOKEN_STATUS_ACTIVE) ||
        slot.td.buffer_pointer_page[0] != address ||
        slot.td.buffer_pointer_page[1] != address + 4096u ||
        slot.td.buffer_pointer_page[2] || slot.td.buffer_pointer_page[3] ||
        slot.td.buffer_pointer_page[4] ||
        r2_diag.pending != r2_diag.completed || !cm4_data_share.running ||
        cm4_data_share.dma_fault) {
        lab_fail();
        return;
    }
    pending = false;
    ready = false;
    slot.td.total_bytes = completion;
    rx.transfer_complete(&rx);
    if (!r2_diag.fault && r2_diag.completed == r2_diag.submitted && !q->active &&
        q->free_transfers == &slot && cm4_data_share.retired == r2_diag.completed) {
        extern void lab_completed(uint32_t);
        lab_completed(r2_diag.completed);
    } else {
        lab_fail();
    }
}
#else
uint32_t lab_finish(uint32_t token)
{
    ready = false;
    slot.td.total_bytes = token;
    rx.transfer_complete(&rx);
    return r2_diag.fault;
}
#endif
#endif
