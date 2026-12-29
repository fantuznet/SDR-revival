// SPDX-License-Identifier: GPL-3.0-or-later
// Host-only model of airspyone_host 229d5a5045b890621cd9cc200a19b1541c6021ae
// libairspy/src/airspy.c, lines 443-485, 516-571, 1115-1155 and 1823-1863.
// The device side uses the stop proposal and actual M0 queue. No libusb,
// pthreads, vendor commands, or real USB transactions are involved.
#define main restart_suite
#include "test_restart.c"
#undef main

enum { TRANSFERS = 16, ALL = (1u << TRANSFERS) - 1u };
enum start_status { STARTED, WAIT_CALLBACKS, STOP_FAILED, GPIO_UNSUPPORTED };
enum tail { NATURAL, SHORT, MISSING };
struct host {
    unsigned pending, delivered, length;
    bool streaming, stopping;
};

static enum start_status host_start(struct host *h, unsigned block, bool require_gpio_off)
{
    // Extra policy under test: never reuse a host slot before its callback.
    // The pinned library joins threads but does not provide this guarantee.
    if (h->streaming || h->pending)
        return WAIT_CALLBACKS;
    // airspy_set_rf_bias(0) uses raw GPIO. Assume the STALL implied by
    // the lab request allowlist, checked separately in check_source.py.
    if (require_gpio_off)
        return GPIO_UNSUPPORTED;
    struct stop off = begin(false);
    if (off.phase == QUARANTINED)
        return STOP_FAILED;
    complete_stop(&off);
    // Assume host clear_halt succeeds. It is never evidence of device drain.
    if (!request_start(&off))
        return STOP_FAILED;
    submit(block); // RX can prime before prepare_transfers queues any reads
    assert(q->active == &slot && !h->pending);
    h->length = block == RAW ? 262144 : 6144 * 24;
    h->streaming = true;
    h->pending = ALL;
    return STARTED;
}

static void host_callback(struct host *h, unsigned index, unsigned bytes, bool success)
{
    unsigned bit = 1u << index;
    assert(h->pending & bit);
    h->pending &= ~bit;
    if (!h->streaming || h->stopping)
        return;
    if (!success || bytes != h->length) {
        h->streaming = false;
        return;
    }
    h->delivered++; // assume space in the consumer queue and a successful resubmit
    h->pending |= bit;
}

static void aggregate(unsigned block, unsigned blocks)
{
    for (unsigned i = 0; i < blocks; i++) {
        assert(q->active == &slot && slot.maximum_length == block);
        slot.td.total_bytes = 0;
        r2_complete(&rx);
        assert(r2_idle());
        submit(block);
    }
}

static void cancel_at(unsigned block, unsigned offset, enum tail result)
{
    init();
    struct host h = {0};
    assert(host_start(&h, block, false) == STARTED);
    aggregate(block, h.length / block);
    host_callback(&h, 0, h.length, true);
    assert(h.delivered == 1 && h.pending == ALL);
    aggregate(block, offset); // slot 1 is partially filled, next device block held
    uint32_t retired = cm4_data_share.retired;
    unsigned submitted = primes;

    // kill_io_threads requests cancellation, then joins both threads before OFF.
    h.stopping = true;
    for (unsigned i = 0; i < TRANSFERS; i++)
        if (i != 1)
            host_callback(&h, i, 0, false);
    assert(h.streaming && h.pending == (1u << 1) && q->active == &slot);
    h.streaming = h.stopping = false;
    struct stop off = begin(false);
    if (result != MISSING) {
        slot.td.total_bytes = result == SHORT ? USB_TD_DTD_TOKEN_TOTAL_BYTES(1) : 0;
        USB0_ENDPTCOMPLETE = EP1_IN;
    }
    for (unsigned tick = 0; tick < OBSERVATIONS; tick++) {
        if (off.phase == FLUSH)
            USB0_ENDPTFLUSH &= ~BULK;
        observe(&off);
    }
    assert(host_start(&h, block, false) == WAIT_CALLBACKS);
    // The last callback may contain an entire host buffer despite cancellation.
    unsigned bytes = offset * block + (result == MISSING ? 0 : block - (result == SHORT));
    host_callback(&h, 1, bytes, bytes == h.length);
    assert(!h.pending && h.delivered == 1 && primes == submitted);
    assert(cm4_data_share.retired == retired + (result == NATURAL));
    if (result == NATURAL) {
        assert(off.phase == STOPPED && host_start(&h, block, false) == STARTED);
        assert(primes == submitted + 1 && q->active == &slot && h.pending == ALL);
        assert(!request_start(&off));
    } else {
        assert(off.phase == QUARANTINED && q->active == &slot);
        slot.td.total_bytes = 0;
        r2_complete(&rx); // late device completion cannot release a quarantined slot
        assert(host_start(&h, block, false) == STOP_FAILED);
        assert(cm4_data_share.retired == retired && primes == submitted && !h.pending);
    }
}

int main(void)
{
    init();
    r2_stop();
    struct host h = {0};
    assert(host_start(&h, RAW, true) == GPIO_UNSUPPORTED);
    assert(!primes && !h.streaming && !h.pending && !cm4_data_share.running);

    for (unsigned result = NATURAL; result <= MISSING; result++) {
        for (unsigned offset = 0; offset < 32; offset++)
            cancel_at(RAW, offset, result);
        for (unsigned offset = 0; offset < 24; offset++)
            cancel_at(PACKED, offset, result);
    }
    puts("R2 host model passed. 168 cancellation schedules and a required GPIO refusal.");
    return 0;
}
