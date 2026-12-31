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
    unsigned pending, length, polls;
    bool streaming, stopping, quarantined;
    uint64_t issued, delivered, ticket[TRANSFERS];
};

// Proposed host-only policy. Keep an immutable copy of the submission ID
// with the callback. A slot index or a mutable pointer to the current ID
// cannot identify an old callback after that slot has been resubmitted.
static void post(struct host *h, unsigned index)
{
    assert(index < TRANSFERS && !(h->pending & (1u << index)));
    assert(h->issued < UINT64_MAX && h->streaming && !h->quarantined);
    h->ticket[index] = ++h->issued;
    h->pending |= 1u << index;
}

// After stopping, bound the entire wait for callbacks. Duplicate and
// partial replies never refresh the budget. A late callback can return
// ownership of its buffer, but cannot authorise a restart after timeout.
static void poll_callbacks(struct host *h)
{
    assert(!h->streaming && !h->stopping);
    if (h->pending && !h->quarantined && ++h->polls == OBSERVATIONS)
        h->quarantined = true;
}

static enum start_status host_start(struct host *h, unsigned block, bool require_gpio_off)
{
    // Extra policy under test: never reuse a host slot before its callback.
    // The pinned library joins threads but does not provide this guarantee.
    if (h->quarantined)
        return STOP_FAILED;
    if (h->streaming || h->stopping || h->pending)
        return WAIT_CALLBACKS;
    if (h->issued > UINT64_MAX - TRANSFERS)
        return STOP_FAILED; // reserve room for the whole pool before starting RX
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
    h->polls = 0;
    for (unsigned i = 0; i < TRANSFERS; i++)
        post(h, i);
    return STARTED;
}

// True means the callback owned this submission, even if cancelled.
static bool host_callback(struct host *h, unsigned index, uint64_t ticket,
                          unsigned bytes, bool success)
{
    if (index >= TRANSFERS || !ticket || ticket != h->ticket[index])
        return false;
    unsigned bit = 1u << index;
    if (!(h->pending & bit))
        return false;
    h->pending &= ~bit;
    if (!h->streaming || h->stopping)
        return true;
    if (!success || bytes != h->length) {
        h->streaming = false;
        return true;
    }
    h->delivered++; // assume space in the consumer queue
    if (h->issued == UINT64_MAX) {
        h->streaming = false;
        h->quarantined = true;
    } else {
        post(h, index);
    }
    return true;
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
    uint64_t first = h.ticket[0], tail = h.ticket[1];
    assert(host_callback(&h, 0, first, h.length, true));
    assert(h.ticket[0] != first && !host_callback(&h, 0, first, h.length, true));
    assert(h.delivered == 1 && h.pending == ALL);
    aggregate(block, offset); // slot 1 is partially filled, next device block held
    uint32_t retired = cm4_data_share.retired;
    unsigned submitted = primes;

    // kill_io_threads requests cancellation, then joins both threads before OFF.
    h.stopping = true;
    for (unsigned i = 0; i < TRANSFERS; i++)
        if (i != 1)
            assert(host_callback(&h, i, h.ticket[i], 0, false));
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
    assert(host_callback(&h, 1, tail, bytes, bytes == h.length));
    assert(!host_callback(&h, 1, tail, h.length, true));
    assert(!h.pending && h.delivered == 1 && primes == submitted);
    assert(cm4_data_share.retired == retired + (result == NATURAL));
    if (result == NATURAL) {
        assert(off.phase == STOPPED && host_start(&h, block, false) == STARTED);
        // The old cancellation can arrive looking like a successful full read.
        uint64_t current = h.ticket[1];
        assert(current > tail && !host_callback(&h, 1, tail, h.length, true));
        assert(h.ticket[1] == current && h.streaming && h.delivered == 1);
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

static void natural_stop(void)
{
    struct stop off = begin(false);
    assert(q->active == &slot);
    slot.td.total_bytes = 0;
    USB0_ENDPTCOMPLETE = EP1_IN;
    complete_stop(&off);
    assert(!cm4_data_share.running && r2_idle());
}

static void missing_callback(unsigned block, bool in_time)
{
    init();
    struct host h = {0};
    assert(host_start(&h, block, false) == STARTED);
    aggregate(block, h.length / block - 1); // final block completes during stop
    unsigned submitted = primes;
    h.stopping = true;
    for (unsigned i = 2; i < TRANSFERS; i++)
        assert(host_callback(&h, i, h.ticket[i], 0, false));
    h.stopping = h.streaming = false;
    // The device stopped cleanly. Two host buffers still have owners.
    natural_stop();
    for (unsigned i = 0; i < OBSERVATIONS - 1; i++) {
        assert(!host_callback(&h, 0, h.ticket[1], h.length, true));
        poll_callbacks(&h);
        assert(host_start(&h, block, false) == WAIT_CALLBACKS);
    }
    assert(host_callback(&h, 1, h.ticket[1], 0, false));
    assert(h.pending == 1 && !h.quarantined);
    if (!in_time) {
        poll_callbacks(&h);
        assert(h.quarantined && h.pending == 1);
        assert(host_start(&h, block, false) == STOP_FAILED);
    }
    assert(host_callback(&h, 0, h.ticket[0], h.length, true));
    assert(!h.pending && !h.delivered && !cm4_data_share.running);
    assert(host_start(&h, block, false) == (in_time ? STARTED : STOP_FAILED));
    assert(primes == submitted + in_time && h.streaming == in_time);
}

static void bad_reply(unsigned block)
{
    for (unsigned fault = 0; fault < 3; fault++) {
        init();
        struct host h = {0};
        assert(host_start(&h, block, false) == STARTED);
        assert(!host_callback(&h, TRANSFERS, h.ticket[0], h.length, true));
        assert(!host_callback(&h, 0, 0, h.length, true));
        assert(!host_callback(&h, 0, h.ticket[1], 0, false));
        assert(h.streaming && h.pending == ALL && !h.delivered);
        unsigned length = fault == 0 ? h.length - 1 : fault == 1 ? h.length + 1 : h.length;
        assert(host_callback(&h, 0, h.ticket[0], length, fault != 2));
        assert(!h.streaming && !h.delivered && h.pending == (ALL & ~1u));
        assert(host_start(&h, block, false) == WAIT_CALLBACKS);
        for (unsigned i = 1; i < TRANSFERS; i++)
            assert(host_callback(&h, i, h.ticket[i], 0, false));
        natural_stop();
        assert(!h.pending && !h.delivered);
    }
}

static void ticket_limit(void)
{
    init();
    r2_stop();
    struct host h = {.issued = UINT64_MAX - TRANSFERS + 1};
    assert(host_start(&h, RAW, false) == STOP_FAILED);
    assert(!h.pending && !primes && !cm4_data_share.running);
    struct host last = {.issued = UINT64_MAX - TRANSFERS};
    assert(host_start(&last, RAW, false) == STARTED);
    assert(last.issued == UINT64_MAX && last.ticket[TRANSFERS - 1] == UINT64_MAX);
    aggregate(RAW, last.length / RAW);
    assert(host_callback(&last, 0, last.ticket[0], last.length, true));
    assert(!last.streaming && last.quarantined && last.pending == (ALL & ~1u));
    for (unsigned i = 1; i < TRANSFERS; i++)
        assert(host_callback(&last, i, last.ticket[i], 0, false));
    natural_stop();
    assert(!last.pending && last.delivered == 1 && last.issued == UINT64_MAX);
    assert(host_start(&last, RAW, false) == STOP_FAILED);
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
    for (unsigned i = 0; i < 2; i++) {
        unsigned block = i ? PACKED : RAW;
        missing_callback(block, false);
        missing_callback(block, true);
        bad_reply(block);
    }
    ticket_limit();
    puts("R2 host model passed. 168 cancellation schedules, GPIO refusal, "
         "callback loss, stale replies, length errors and ticket exhaustion.");
    return 0;
}
