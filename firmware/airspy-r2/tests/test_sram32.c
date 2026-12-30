// SPDX-License-Identifier: GPL-3.0-or-later
// Single-threaded native test of the isolated SRAM queues. No device access.
// Build separately with -DR2_SRAM_LAB=4 and =6. Events have no wall-clock cost.
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "usb_fixture.h"

#if defined(NDEBUG) || (R2_SRAM_LAB != 4 && R2_SRAM_LAB != 6)
#error "The SRAM exercise needs assertions and four or six stages"
#endif
#define R2_SIMULATED 1
#include "../rx_shared.h"

volatile struct r2_pipe cm4_data_share;
static volatile struct r2_pipe *const p = &cm4_data_share;
_Alignas(4096) uint32_t r2_adc_base[2 * R2_WORDS], r2_usb_base[R2_STAGES * R2_WORDS];
_Alignas(16) static uint32_t adchs_dma_lli[2][4];
static struct {
    uint32_t C0DESTADDR, C0LLI, INTTCSTAT, INTERRSTAT, ENBLDCHNS;
} dma;
#define LPC_GPDMA (&dma)
static int use_packing;
static bool locked, disrupt;
static void r2_lock(void) { assert(!locked); locked = true; }
static void r2_unlock(void) { assert(locked); locked = false; }
static void r2_ack_tc(void) { dma.INTTCSTAT = 0; }
static void r2_ack_error(void) { dma.INTERRSTAT = 0; }
static void r2_mid_copy(void)
{
    assert(!locked);
    if (disrupt)
        dma.C0LLI ^= 16u; // next descriptor no longer agrees with destination
}

static bool usb_endpoint_is_ready(const usb_endpoint_t *ep)
{
    assert(ep == &rx);
    return ready;
}

static void usb_endpoint_prime(const usb_endpoint_t *ep, usb_transfer_descriptor_t *td)
{
    assert(ep == &rx && td == &slot.td && !ready);
    assert(td->total_bytes == (slot.maximum_length << 16 | 0x8080u));
    primes++;
}

#include "../rx_capture.h"
#include "../rx_queue.h"

enum { SAMPLES = 4096, EVENTS = 50000 };
struct marker {
    uint64_t first_sample;
    uint32_t epoch, sequence, coalesced;
};
struct block {
    struct marker mark;
    uint32_t bytes, data[R2_WORDS];
};
// Unwrapped tickets deliberately cross 2^32 with every possible phase of
// the six-slot ring. A wrapped ticket modulo six would select a live slot.
static struct {
    struct block fifo[R2_STAGES];
    struct marker previous;
    uint64_t produced, retired, observed, generated;
    uint64_t missing_samples, skipped_irqs;
    unsigned full, unstable, stale, completed, coalesced, epoch;
    bool active;
} model;

static void restart(int packed)
{
    assert(!model.active && r2_idle());
    r2_stop();
    use_packing = packed;
    r2_start();
    model.epoch++;
    r2_tuner_ready();
    for (unsigned i = 0; i < 2; i++) {
        dma.INTTCSTAT = 1;
        dma_isr();
    }
    assert(p->armed_epoch == model.epoch && p->warmup == 2 * model.epoch);
}

static void boot(uint64_t start, int packed)
{
    memset(&model, 0, sizeof model);
    model.produced = model.retired = model.observed = start;
    *p = (struct r2_pipe){0};
    p->published = p->retired = p->observed = (uint32_t)start;
#if R2_SRAM_LAB == 6
    p->write_stage = p->read_stage = r2_cursor((uint32_t)start, start % R2_STAGES);
#endif
    r2_diag = (struct r2_diagnostics){0};
    r2_diag.completed = r2_diag.submitted = UINT32_MAX - 1;
    rx.address = 0x81;
    slot = (usb_transfer_t){.queue = q};
    *q = (usb_queue_t){.endpoint = &rx, .pool_size = 1, .free_transfers = &slot};
    primes = 0;
    dma.ENBLDCHNS = 1;
    restart(packed);
}

static uint32_t draw(uint32_t *seed)
{
    *seed ^= *seed << 13;
    *seed ^= *seed >> 17;
    *seed ^= *seed << 5;
    return *seed;
}

// Assemble expected packed data a lane at a time, independently of r2_copy.
static void expect_block(struct block *b, const uint32_t *src)
{
    b->mark = (struct marker){(model.generated - 1) * SAMPLES, model.epoch,
                             (uint32_t)model.observed, model.coalesced};
    b->bytes = use_packing ? R2_PACKED : R2_BYTES;
    if (!use_packing) {
        memcpy(b->data, src, R2_BYTES);
        return;
    }
    uint64_t bits = 0;
    unsigned n = 0, words = 0;
    for (unsigned i = 0; i < SAMPLES; i++) {
        bits = (bits << 12) | ((src[i / 2] >> (16 * (i & 1))) & 4095u);
        n += 12;
        if (n >= 32) {
            n -= 32;
            b->data[words++] = (uint32_t)(bits >> n);
        }
    }
    assert(n == 0 && words * 4 == R2_PACKED);
}

static void capture(unsigned skipped, bool interrupted)
{
    // Several completed halves can share a single observed interrupt.
    // Generate every ADC word, including high flag bits and skipped halves.
    uint32_t *src = NULL;
    for (unsigned i = 0; i <= skipped; i++) {
        unsigned half = model.generated++ & 1u;
        uint32_t seed = (uint32_t)model.generated;
        src = &r2_adc_base[half * R2_WORDS];
        for (unsigned w = 0; w < R2_WORDS; w++)
            src[w] = draw(&seed);
        dma.C0DESTADDR = (uint32_t)(uintptr_t)&r2_adc_base[(1 - half) * R2_WORDS];
        dma.C0LLI = (uint32_t)(uintptr_t)&adchs_dma_lli[half];
        dma.INTTCSTAT = 1;
    }
    model.coalesced += skipped;
    model.observed++;
    if (model.produced - model.retired == R2_STAGES)
        model.full++;
    else if (interrupted)
        model.unstable++;
    else
        expect_block(&model.fifo[model.produced++ % R2_STAGES], src);
    disrupt = interrupted;
    dma_isr();
    disrupt = false;
    assert(!locked && !dma.INTTCSTAT);
}

static void poll(bool busy)
{
    ready = busy;
    r2_service();
    ready = false;
    if (busy || model.active)
        return;
    while (model.produced != model.retired) {
        if (model.fifo[model.retired % R2_STAGES].mark.epoch == model.epoch) {
            model.active = true;
            return;
        }
        model.retired++;
        model.stale++;
    }
}

static void verify(void)
{
    assert(!p->dma_fault && !r2_diag.fault);
    assert(p->published == (uint32_t)model.produced && p->retired == (uint32_t)model.retired);
    assert(p->observed == (uint32_t)model.observed && p->unstable == model.unstable);
    assert(p->full == model.full && r2_diag.stale == model.stale);
    assert(model.generated == model.coalesced + model.full + model.unstable +
           model.stale + model.completed + (model.produced - model.retired));
    assert(primes == model.completed + model.active);
    assert(r2_diag.submitted == UINT32_MAX - 1u + primes);
    assert(r2_diag.completed == UINT32_MAX - 1u + model.completed);
    assert(q->active == (model.active ? &slot : NULL));
#if R2_SRAM_LAB == 6
    assert(r2_index(p->published, p->write_stage) == model.produced % R2_STAGES);
    assert(r2_index(p->retired, p->read_stage) == model.retired % R2_STAGES);
#endif
    if (!model.active)
        return;
    unsigned stage = model.retired % R2_STAGES;
    const struct block *b = &model.fifo[stage];
    const volatile struct r2_slot *s = &p->slots[stage];
    assert(s->epoch == model.epoch && s->sequence == b->mark.sequence && s->length == b->bytes);
    assert(slot.maximum_length == b->bytes && r2_diag.pending == p->retired);
    uint32_t base = (uint32_t)(uintptr_t)r2_usb_base;
    for (unsigned page = 0; page < 2; page++) {
        uint32_t offset = slot.td.buffer_pointer_page[page] - base;
        assert(offset == stage * R2_BYTES + page * 4096u);
        unsigned size = page ? b->bytes - 4096u : 4096u;
        assert(!memcmp(r2_usb_base + offset / 4, b->data + page * 1024, size));
    }
}

static void deliver(void)
{
    verify();
    assert(model.active);
    struct marker m = model.fifo[model.retired % R2_STAGES].mark;
    struct marker prev = model.previous;
    if (prev.epoch == m.epoch) {
        // Only gaps bounded by delivered markers count. Exclude the prefix,
        // suffix, warm-up and all restart boundaries from this comparison.
        uint32_t skipped = m.sequence - prev.sequence - 1u;
        uint64_t missing = m.first_sample - prev.first_sample - SAMPLES;
        assert(missing == ((uint64_t)skipped + m.coalesced - prev.coalesced) * SAMPLES);
        model.missing_samples += missing;
        model.skipped_irqs += skipped;
    }
    model.previous = m;
    slot.td.total_bytes = 0;
    r2_complete(&rx);
    r2_complete(&rx); // duplicate callback
    model.completed++;
    model.retired++;
    model.active = false;
    verify();
}

static void drain(void)
{
    for (unsigned i = 0; i < R2_STAGES; i++) {
        poll(false);
        if (model.active)
            deliver();
    }
    verify();
    assert(model.produced == model.retired && r2_idle());
}

static void replay(unsigned phase, int packed)
{
    boot(((uint64_t)phase << 32) + UINT32_MAX - 2u, packed);
    for (unsigned i = 0; i < R2_STAGES; i++)
        capture(0, false);
    if (packed)
        restart(0); // discard an entire stale ring over ticket rollover
    poll(false);
    verify();
    for (unsigned i = 0; i < 128; i++) {
        capture(i & 3u, false);
        poll(false);
        verify(); // the host stalls while the ADC laps both halves
    }
    drain();
    uint32_t seed = 0x5352414du + 2 * phase + packed;
    for (unsigned i = 0; i < EVENTS; i++) {
        uint32_t x = draw(&seed);
        unsigned event = x & 31u;
        if (event < 12)
            capture(event == 0 ? 1 + (x >> 30) : 0, event == 1);
        else if (event < 23)
            poll(event == 12);
        else if (event < 30 && model.active)
            deliver();
        else if (event == 30 && !model.active)
            restart(x >> 31);
        else
            r2_complete(&rx); // premature or spurious callback
        verify();
    }
    drain();
    assert(model.stale && model.unstable && model.full && model.skipped_irqs);
    assert(model.missing_samples > model.skipped_irqs * SAMPLES);
}

// Replay the same bus schedule at both rates, formats and depths.
// As in test_service.c, one tick is 1/130 us, with thirteen opportunities
// for 512 bytes per 125 us frame. Copies and priming take no simulated time.
enum { FRAME = 13, TICKS = 1250, FAST = 2048 * 13, SLOW = 8192 * 13,
       FRAMES = 32768, PACKET = 512, READS = 16, HOST_BYTES = 4 * 1024 * 1024,
       MAX_PACKED = HOST_BYTES / (READS * R2_PACKED) };

struct pool { unsigned blocks, pending; };
struct result { unsigned lost, exhausted, peak, mean_us; };

static bool cancelled(struct pool *h, unsigned index)
{
    if (index >= READS || !(h->pending & (1u << index)))
        return false;
    h->pending &= ~(1u << index);
    return true;
}

// The host owns the read size. Even after the device drains, an outstanding
// cancellation callback still owns its old buffer.
static bool resize_packed(struct pool *h, unsigned blocks)
{
    if (p->running || h->pending || p->published != p->retired || !r2_idle() ||
        (blocks != 24 && blocks != 32 && blocks != MAX_PACKED))
        return false;
    h->blocks = blocks;
    return true;
}

static struct result traffic(unsigned period, unsigned pause_ms, struct pool *h)
{
    assert(period == FAST || period == SLOW);
    assert(pause_ms <= 192 && !h->pending && p->running);
    const unsigned blocks = FRAMES * FRAME * TICKS / period;
    const unsigned per_read = h->blocks, size = use_packing ? R2_PACKED : R2_BYTES;
    assert(per_read && per_read <= HOST_BYTES / (READS * size));
    assert(!resize_packed(h, 24)); // Running, even before the first submission.
    const uint64_t first = model.generated;
    uint64_t total_age = 0;
    unsigned captured[READS] = {0}, peak = 0;
    h->pending = (1u << READS) - 1u;
    unsigned completed = model.completed, lost = model.full;
    uint32_t seed = 0x52325553u, burst = 0;
    unsigned next = 0, ack = 0, offset = 0, sent = 0;
    unsigned waiting = 0, callbacks = 0, exhausted = 0;
    // After 4.096 s, drain with full service. Two frames suffice for each
    // remaining descriptor (at most 16 packets and 3 slots of IRQ latency).
    for (unsigned f = 0; f < FRAMES + 2 * R2_STAGES + 1; f++) {
        const uint32_t noise = draw(&seed);
        if (f % 512 == 0)
            burst = draw(&seed);
        unsigned phase = f % 512;
        unsigned quota = FRAME;
        if (f < FRAMES) {
            if (phase < 4 + burst % 13) // 0.5..2 ms blackout every 64 ms
                quota = 0;
            else if (phase < 32)
                quota = 5 + noise % 5; // competing traffic
        }
        // A full read is resubmitted at the next eligible frame. Measure
        // from its oldest sample, including acquisition and callback delay.
        if (f % 8192 < 2048 || f % 8192 >= 2048 + pause_ms * 8) {
            for (unsigned n = 0; n < waiting; n++) {
                unsigned when = captured[(callbacks + n) % READS];
                unsigned now = f * FRAME * TICKS + period;
                assert(now >= when + period * per_read);
                total_age += now - when;
            }
            callbacks += waiting;
            waiting = 0;
        }
        for (unsigned j = 0; j < FRAME; j++) {
            unsigned i = f * FRAME + j, start = i * TICKS;
            if (ack && i == ack) {
                deliver();
                ack = 0;
            }
            if (f < FRAMES && next == start) {
                capture(0, false);
                next += period;
            }
            poll(false);
            // A capture inside this slot cannot take the current packet
            // opportunity or reuse a descriptor retiring at the end.
            if (f < FRAMES && next < start + TICKS) {
                assert(next > start);
                capture(0, false);
                next += period;
            }
            if (!model.active || ack || j >= quota || waiting == READS)
                continue;
            const struct block *b = &model.fifo[model.retired % R2_STAGES];
            if (!offset && sent % per_read == 0) {
                unsigned index = (sent / per_read) % READS;
                uint64_t arrival = b->mark.first_sample / SAMPLES - first;
                assert((h->pending & (1u << index)) && arrival < blocks);
                captured[index] = (unsigned)arrival * period;
            }
            assert(offset + PACKET <= b->bytes);
            uint32_t page = slot.td.buffer_pointer_page[offset / 4096] -
                            (uint32_t)(uintptr_t)r2_usb_base;
            assert(page % 4096 == 0 && page <= sizeof r2_usb_base - 4096);
            assert(!memcmp((uint8_t *)r2_usb_base + page + offset % 4096,
                           (const uint8_t *)b->data + offset, PACKET));
            offset += PACKET;
            if (offset == b->bytes) {
                offset = 0;
                slot.td.total_bytes = 0;
                ack = i + 1 + (noise >> 30); // defer the device completion IRQ
                sent++;
                if (sent % per_read == 0 && ++waiting == READS)
                    exhausted++;
                if (waiting > peak)
                    peak = waiting;
            }
        }
        verify();
    }
    lost = model.full - lost;
    assert(!ack && !offset && !waiting && !model.active && r2_idle());
    assert(sent == model.completed - completed && sent + lost == blocks);
    assert(callbacks == sent / per_read && model.skipped_irqs == model.full);
    assert(model.missing_samples == (uint64_t)model.full * SAMPLES);
    assert(period == FAST ? lost > 0 : lost == 0);
    // Cancel all resubmitted reads after drain. Exclude the partial read
    // from successful callbacks and their mean age.
    assert(callbacks && model.produced == model.retired);
    r2_stop();
    // Deliver cancellation of the current (possibly partial) read last.
    // A duplicate must not release anyone else's storage.
    unsigned tail = callbacks % READS;
    assert(!cancelled(h, READS));
    for (unsigned n = 1; n < READS; n++) {
        unsigned index = (tail + n) % READS;
        assert(!resize_packed(h, 24) && h->blocks == per_read);
        assert(cancelled(h, index) && !cancelled(h, index));
    }
    assert(h->pending == (1u << tail) && !resize_packed(h, 24));
    assert(cancelled(h, tail) && !h->pending);
    unsigned mean = (unsigned)(total_age / (callbacks * 130u));
    printf("%u KiB %s MS/s IQ %s %u ms pause: %u/%u blocks transferred, %u full drops, "
           "%u host reads of %u blocks (%u KiB pool), %u blocks in partial tail, "
           "%u credit stalls, %u us mean oldest sample at callback.\n",
           R2_STAGES * 8u, period == FAST ? "10" : "2.5",
           use_packing ? "packed" : "raw", pause_ms, sent, blocks, lost, callbacks,
           per_read, READS * per_read * size / 1024, sent % per_read, exhausted, mean);
    return (struct result){lost, exhausted, peak, mean};
}

static unsigned endurance(unsigned period, bool pause_callbacks)
{
    struct pool fixed = {.blocks = use_packing ? 24 : 32}; // test_host.c
    struct result r = traffic(period, pause_callbacks ? 128 : 0, &fixed);
    assert(r.exhausted == (period == FAST && pause_callbacks ? 4u : 0u));
    return r.lost;
}

static void adaptive(unsigned ordinary, unsigned paused)
{
    // Grow only on host credit exhaustion. Require two consecutive windows
    // below half occupancy before shrinking. Bus losses alone cannot grow it.
    const unsigned sizes[] = {24, 32, MAX_PACKED};
    const struct { unsigned pause_ms, blocks, dropped; } cases[] = {
        {128, 24, paused}, {128, 32, R2_STAGES == 4 ? 827 : 713}, {128, 42, ordinary},
        {0, 42, ordinary}, // One quiet window before overload must not count after it.
        {192, 42, R2_STAGES == 4 ? 1395 : 1337}, // Even the cap can fill.
        {0, 42, ordinary}, {0, 42, ordinary}, {0, 32, ordinary}, {0, 32, ordinary},
        {0, 24, ordinary},
    };
    struct pool h = {0};
    unsigned level = 0, quiet = 0, previous = 0;
    assert(!resize_packed(&h, 0) && !resize_packed(&h, MAX_PACKED + 1));
    for (unsigned i = 0; i < sizeof cases / sizeof *cases; i++) {
        bool resized = resize_packed(&h, sizes[level]);
        assert(resized && h.blocks == cases[i].blocks);
        restart(1);
        struct result r = traffic(FAST, cases[i].pause_ms, &h);
        assert(r.lost == cases[i].dropped);
        assert(r.exhausted == (r.lost == ordinary ? 0u : 4u));
        if (i && cases[i].pause_ms == cases[i - 1].pause_ms) {
            if (h.blocks > cases[i - 1].blocks)
                assert(r.mean_us > previous);
            if (h.blocks < cases[i - 1].blocks)
                assert(r.mean_us < previous);
        }
        previous = r.mean_us;
        quiet = r.peak < READS / 2 ? quiet + 1 : 0;
        if (r.exhausted && level < 2)
            level++;
        else if (quiet == 2 && level) {
            level--;
            quiet = 0;
        }
    }
}

#if R2_SRAM_LAB == 6
static void corrupt_cursors(void)
{
    boot(0, 0);
    capture(0, false);
    poll(false);
    uint32_t held[R2_WORDS];
    memcpy(held, r2_usb_base, R2_BYTES);
    p->write_stage = 0; // wrong but in range, points at the in-flight block
    capture(0, false);
    assert(p->dma_fault && p->published == 1 && !memcmp(held, r2_usb_base, R2_BYTES));
    boot(0, 0);
    capture(0, false);
    capture(0, false);
    p->read_stage = 1;
    r2_service();
    assert(!primes && r2_diag.fault == R2_INVALID_BLOCK);
    boot(0, 0);
    p->write_stage = r2_cursor(0, R2_STAGES);
    capture(0, false);
    assert(p->dma_fault && !p->published);
    boot(0, 0);
    capture(0, false);
    p->read_stage = R2_STAGES;
    r2_service();
    assert(!primes && r2_diag.fault == R2_INVALID_BLOCK);
    for (unsigned i = 0; i < 2; i++) {
        boot(0, 0);
        capture(0, false);
        poll(false);
        verify();
        p->read_stage = i ? UINT32_MAX : 1u;
        slot.td.total_bytes = 0;
        r2_complete(&rx);
        assert(r2_diag.fault == R2_BAD_QUEUE && q->active && !p->retired);
    }
}
#endif

int main(void)
{
    for (unsigned phase = 0; phase < 3; phase++) {
        replay(phase, 0);
        replay(phase, 1);
    }
    boot(UINT32_MAX - 31u, 0);
    // Seed-specific regression counts, not targets for a physical receiver.
    const unsigned drops[2][2][2] = {
        {{514, 950}, {340, 1299}}, // four stages, raw then packed
        {{386, 834}, {215, 1209}}, // six stages
    };
    for (int packed = 0; packed < 2; packed++) {
        if (packed)
            restart(1);
        unsigned control = endurance(FAST, false);
        restart(packed);
        unsigned paused = endurance(FAST, true);
        assert(control == drops[R2_STAGES == 6][packed][0]);
        assert(paused == drops[R2_STAGES == 6][packed][1]);
        restart(packed);
        endurance(SLOW, false);
        restart(packed);
        endurance(SLOW, true);
    }
    adaptive(drops[R2_STAGES == 6][1][0], drops[R2_STAGES == 6][1][1]);
#if R2_SRAM_LAB == 6
    corrupt_cursors();
#endif
    printf("R2 simulated %u KiB staging passed, %u randomized events and six rollover runs.\n",
           R2_STAGES * 8u, EVENTS * 6u);
    return 0;
}
