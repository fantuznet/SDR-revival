// SPDX-License-Identifier: GPL-3.0-or-later
// Host-only stop proposal. The M0 service and completion handlers come from
// rx_queue.h. The other registers, EP0 pools and producer stop ack are models.
// No real flush, reset, timer or interrupt masking is exercised here.
#define R2_PIPE_TEST
#include "test_rx.c"

enum { EP0_OUT = 1, EP0_IN = 1 << 16, EP2_OUT = 4, CONTROL = EP0_OUT | EP0_IN,
       BULK = EP1_IN | EP2_OUT, OBSERVATIONS = 8 };
enum phase { DRAIN, FLUSH, VERIFY, STOPPED, RESTARTED, QUARANTINED };
struct stop {
    enum phase phase;
    unsigned mask, left;
};

// The pinned airspy_m0/usb_endpoint.c has four descriptors per EP0 direction.
// Bits represent occupied descriptors. EP2 OUT has no receive traffic here.
static unsigned out_pool, in_pool, other_stat;
static bool setup, configured;

static void quarantine(struct stop *s)
{
    s->phase = QUARANTINED;
    if (!r2_diag.fault)
        r2_diag.fault = R2_UNCONFIRMED_FLUSH;
}

static struct stop begin(bool bus_reset)
{
    r2_stop(); // assume producer acknowledged and new primes are inhibited
    if (bus_reset) {
        configured = false;
        setup = false; // discard the old reset snapshot, no SETUP callbacks
        USB0_ENDPTCOMPLETE &= ~(BULK | CONTROL);
    }
    return (struct stop){DRAIN, bus_reset ? BULK | CONTROL : BULK, OBSERVATIONS};
}

static bool quiet(const struct stop *s)
{
    return !((USB0_ENDPTPRIME | USB0_ENDPTFLUSH | USB0_ENDPTCOMPLETE | other_stat)
             & s->mask) && !ready && (!(s->mask & CONTROL) || !setup);
}

// One bounded observation per call. Unlike the stock software flush, never
// free a descriptor to infer completion. Only an ordinary stop can accept
// a *natural* completion before requesting FLUSH. Reset invalidates it.
static void observe(struct stop *s)
{
    if (s->phase == QUARANTINED || s->phase == RESTARTED || s->phase == STOPPED)
        return;
    s->left--;
    if (cm4_data_share.running || cm4_data_share.dma_fault || r2_diag.fault ||
        ((s->mask & CONTROL) && (setup || q->active))) {
        quarantine(s);
        return;
    }
    if (s->phase == DRAIN) {
        if (USB0_ENDPTFLUSH & s->mask) {
            quarantine(s); // cannot attribute a previous flush
            return;
        }
        if (!(USB0_ENDPTPRIME & s->mask)) {
            if (q->active && !ready && (USB0_ENDPTCOMPLETE & EP1_IN)) {
                USB0_ENDPTCOMPLETE &= ~EP1_IN;
                r2_complete(&rx);
                if (q->active) { // inconsistent, short or errored
                    quarantine(s);
                    return;
                }
            }
            if (!q->active) {
                if (!r2_idle() || q->free_transfers != &slot) {
                    quarantine(s);
                    return;
                }
                USB0_ENDPTCOMPLETE &= ~s->mask;
                USB0_ENDPTFLUSH |= s->mask;
                s->phase = FLUSH;
            }
        }
    } else if ((USB0_ENDPTPRIME | USB0_ENDPTCOMPLETE) & s->mask) {
        quarantine(s); // unexpected work after flush request
        return;
    } else if (quiet(s)) {
        if (s->phase == VERIFY) {
            if (s->mask & CONTROL)
                out_pool = in_pool = 0; // retire aborted requests without callbacks
            s->phase = STOPPED;
            return;
        }
        s->phase = VERIFY; // confirm again on a separate poll
    } else if (s->phase == VERIFY) {
        quarantine(s);
        return;
    }
    if (!s->left)
        quarantine(s);
}

// A clean drain is permission to wait for a fresh, explicit start request.
// Never retry a submitted block or restart from within the completion ISR.
static bool request_start(struct stop *s)
{
    if (s->phase != STOPPED || !configured)
        return false;
    if (!quiet(s) || !r2_idle() || cm4_data_share.running ||
        cm4_data_share.epoch == UINT32_MAX) {
        quarantine(s);
        return false;
    }
    s->phase = RESTARTED;
    r2_start();
    return true;
}

static void submit(unsigned length)
{
    unsigned i = cm4_data_share.published & 1u;
    assert(cm4_data_share.published - cm4_data_share.retired < 2);
    cm4_data_share.slots[i].epoch = cm4_data_share.epoch;
    cm4_data_share.slots[i].length = length;
    cm4_data_share.published++;
    r2_service();
}

static void init(void)
{
    reset();
    setup = false;
    configured = true;
    out_pool = in_pool = other_stat = 0;
}

static void clean_stops(void)
{
    // Exercise every pair of delays up to the observation limit. Two
    // clear observations must fit after the flush request.
    for (unsigned delay = 0; delay <= OBSERVATIONS; delay++) {
        for (unsigned ack = 0; ack <= OBSERVATIONS; ack++) {
            init();
            submit(RAW);
            submit(RAW); // never submitted, stale on the next start
            USB0_ENDPTPRIME = EP1_IN | CONTROL;
            other_stat = CONTROL;
            out_pool = in_pool = 15;
            setup = true; // do not disturb EP0 on an ordinary stop
            struct stop s = begin(false);
            for (unsigned tick = 0; tick < OBSERVATIONS; tick++) {
                if (tick == delay) {
                    USB0_ENDPTPRIME &= ~EP1_IN;
                    slot.td.total_bytes = 0;
                    USB0_ENDPTCOMPLETE |= EP1_IN;
                }
                if (tick == delay + 1 + ack)
                    USB0_ENDPTFLUSH &= ~BULK; // simulated hardware ack
                observe(&s);
                r2_service();
                assert(primes == 1 && !cm4_data_share.running);
            }
            bool ok = delay + ack + 3 <= OBSERVATIONS;
            assert(request_start(&s) == ok && !request_start(&s));
            assert((USB0_ENDPTPRIME & CONTROL) == CONTROL && out_pool == 15 && in_pool == 15 && setup);
            if (!ok) {
                assert(s.phase == QUARANTINED && s.left == 0);
                continue;
            }
            assert(r2_diag.completed == 1 && cm4_data_share.retired == 1);
            r2_complete(&rx); // duplicate with empty queue
            r2_service();
            assert(r2_diag.stale == 1 && primes == 1);
            submit(PACKED);
            r2_complete(&rx); // old callback during the new active transfer
            assert(primes == 2 && slot.maximum_length == PACKED && q->active == &slot);
            assert(r2_diag.completed == 1 && cm4_data_share.retired == 2);
            slot.td.total_bytes = 0;
            r2_complete(&rx);
            assert(r2_idle() && r2_diag.completed == 2);
        }
    }
}

static void incomplete(void)
{
    for (unsigned fault = 0; fault < 7; fault++) {
        init();
        submit(RAW);
        submit(RAW);
        struct stop s = begin(fault == 0);
        slot.td.total_bytes = 0;
        USB0_ENDPTCOMPLETE = EP1_IN;
        switch (fault) {
        case 0: break; // reset with an outstanding transfer
        case 1: slot.td.total_bytes = USB_TD_DTD_TOKEN_TOTAL_BYTES(1); break;
        case 2: slot.td.total_bytes = USB_TD_DTD_TOKEN_STATUS_HALTED; break;
        case 3: slot.td.total_bytes = USB_TD_DTD_TOKEN_STATUS_ACTIVE; break;
        case 4: USB0_ENDPTCOMPLETE = 0; break; // inactive token alone
        case 5: ready = true; break; // ENDPTSTAT still asserts ownership
        case 6: q->active = NULL; q->free_transfers = &slot; break; // software flush
        }
        for (unsigned i = 0; i < OBSERVATIONS; i++)
            observe(&s);
        assert(s.phase == QUARANTINED && !request_start(&s) && !r2_idle());
        ready = false;
        USB0_ENDPTCOMPLETE = 0;
        slot.td.total_bytes = 0;
        r2_complete(&rx);
        r2_complete(&rx);
        r2_service();
        assert(primes == 1 && !cm4_data_share.retired && !r2_diag.completed);
    }
}

static void control_resets(void)
{
    init();
    for (unsigned i = 0; i < 256; i++) {
        assert(!out_pool && !in_pool);
        out_pool = i & 15u;
        in_pool = i >> 4;
        setup = true;
        other_stat = USB0_ENDPTCOMPLETE = CONTROL;
        struct stop s = begin(true);
        observe(&s);
        assert(s.phase == FLUSH && USB0_ENDPTFLUSH == (CONTROL | BULK));
        USB0_ENDPTFLUSH = 0;
        observe(&s); // still owned by EP0 even after FLUSH clears
        assert(s.phase == FLUSH && out_pool == (i & 15u) && in_pool == (i >> 4));
        other_stat = 0;
        observe(&s);
        observe(&s);
        assert(s.phase == STOPPED && !out_pool && !in_pool && !request_start(&s));
        configured = true;
        assert(request_start(&s));
    }
    for (unsigned fault = 0; fault < 6; fault++) {
        init();
        out_pool = in_pool = 15;
        struct stop s = begin(true);
        observe(&s);
        USB0_ENDPTFLUSH = 0;
        observe(&s);
        assert(s.phase == VERIFY);
        switch (fault) {
        case 0: USB0_ENDPTPRIME = EP0_OUT; break;
        case 1: USB0_ENDPTCOMPLETE = EP0_IN; break;
        case 2: other_stat = EP2_OUT; break;
        case 3: setup = true; break;
        case 4: USB0_ENDPTFLUSH = EP1_IN; break;
        case 5:
            observe(&s);
            assert(s.phase == STOPPED);
            configured = true;
            // A final clear observation cannot authorise an arbitrary
            // future start. Recheck hardware at the actual request.
            USB0_ENDPTCOMPLETE = EP1_IN;
            assert(!request_start(&s) && s.phase == QUARANTINED);
            continue;
        }
        observe(&s);
        assert(s.phase == QUARANTINED && out_pool == 15 && in_pool == 15);
    }
}

int main(void)
{
    clean_stops();
    incomplete();
    control_resets();
    puts("R2 stop model passed. 81 delay pairs, 7 interrupted transfers, "
         "256 EP0 resets and 6 late events.");
    return 0;
}
