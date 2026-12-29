// SPDX-License-Identifier: GPL-3.0-or-later
// Exercise the M4 producer and M0 queue under bounded USB service schedules.
// Include the native pipeline fixture without rerunning its separate tests.
#define main pipeline_tests
#include "test_pipeline.c"
#undef main

// One tick is 1/130 microsecond. A 125 us high-speed microframe offers up
// to 13 full 512-byte bulk transactions (USB 2.0 table 5-10). Space them
// evenly for this model. Only the first 'budget' slots are offered to RX.
// USB bulk has no guaranteed allocation. These are synthetic opportunities,
// not a model of the host controller, ARM execution time or bus arbitration.
enum {
    PACKET = 512, SLOTS = 13, SLOT_TICKS = 1250, BLOCKS = 256,
    FAST = 2048 * 13, SLOW = 8192 * 13, // 4096 real samples at 20 or 5 MS/s
    PAUSE_FRAME = 128, MAX_PAUSE = 32, MAX_GAP = 10
};

struct backlog {
    unsigned generated, completed, dropped;
    unsigned sequence[2], ready_at[2]; // includes the one in flight
};

static unsigned pending(const struct backlog *b)
{
    return b->generated - b->completed - b->dropped;
}

static void arrive(struct backlog *b, unsigned available)
{
    unsigned n = pending(b);
    unsigned id = ++b->generated;
    assert(id <= BLOCKS && n <= 2);
    // A distinct byte tags every block, including the ADC flag bits.
    produce((id - 1) & 1, id & 255);
    if (n == 2)
        b->dropped++;
    else {
        unsigned slot_index = (b->completed + n) & 1;
        b->sequence[slot_index] = id;
        b->ready_at[slot_index] = available;
    }
    assert(pipe_state->published == b->generated - b->dropped);
    assert(pipe_state->full == b->dropped);
}

// For a repeated 12-bit sample the packed stream repeats every three words.
// Compute it independently of the actual capture buffer and producer.
static void reference(uint32_t *out, unsigned id, bool packed)
{
    if (!packed) {
        memset(out, id & 255, RAW);
        return;
    }
    uint32_t sample = ((id & 255u) * 257u) & 4095u;
    for (unsigned i = 0; i < PACKED / 4; i += 3) {
        out[i] = (sample << 20) | (sample << 8) | (sample >> 4);
        out[i + 1] = (sample << 28) | (sample << 16) | (sample << 4) | (sample >> 8);
        out[i + 2] = (sample << 24) | (sample << 12) | sample;
    }
}

static unsigned replay(unsigned period, bool packed, unsigned phase,
                       unsigned budget, unsigned gap, unsigned pause, unsigned copy_us)
{
    assert((period == FAST || period == SLOW) && phase < SLOTS);
    assert(budget >= 7 && budget <= SLOTS && gap <= MAX_GAP && pause <= MAX_PAUSE);
    assert(copy_us <= 200 && copy_us * 130 < period);
    boot(packed);
    struct backlog b = {0};
    uint32_t expected[RAW / 4];
    unsigned length = packed ? PACKED : RAW;
    unsigned next = phase * SLOT_TICKS, eligible = 0, offset = 0;
    // Bound the final drain too. At seven packets per microframe, allow
    // four microframes plus the rearm gap per remaining descriptor.
    const unsigned limit = SLOTS + BLOCKS * period / SLOT_TICKS
                         + MAX_PAUSE * SLOTS + 2 * (4 * SLOTS + MAX_GAP);
    for (unsigned i = 0; i < limit; i++) {
        unsigned start = i * SLOT_TICKS;
        // On a tie, complete the previous USB packet first, then
        // reserve the arriving block. Occupy a slot from the simulated
        // ADC boundary, hiding it from M0 until the assumed copy finishes.
        // No overlap of consecutive copies. M0 prime is instantaneous.
        if (b.generated < BLOCKS && next == start) {
            arrive(&b, next + copy_us * 130);
            next += period;
        }
        if (!q->active && pending(&b) && i >= eligible &&
            start >= b.ready_at[b.completed & 1]) {
            r2_service();
            assert(q->active && !offset && slot.maximum_length == length);
            unsigned id = b.sequence[b.completed & 1];
            assert(pipe_state->slots[b.completed & 1].sequence == id);
            reference(expected, id, packed);
        }
        // An ADC arrival during this slot cannot use the slot or count
        // on a retirement that will occur only at the end of the slot.
        if (b.generated < BLOCKS && next < start + SLOT_TICKS) {
            assert(next > start);
            arrive(&b, next + copy_us * 130);
            next += period;
        }
        unsigned frame = i / SLOTS;
        bool paused = frame >= PAUSE_FRAME && frame < PAUSE_FRAME + pause;
        if (q->active && !paused && i % SLOTS < budget) {
            assert(offset + PACKET <= length);
            assert(!memcmp(usb_bytes() + offset, expected + offset / 4, PACKET));
            offset += PACKET;
            if (offset == length) {
                finish();
                offset = 0;
                b.completed++;
                // Lose 'gap' consecutive time slots after completion,
                // including any unavailable slots in that interval.
                eligible = i + 1 + gap;
            }
        }
        assert(!pipe_state->dma_fault && !r2_diag.fault);
        assert(pipe_state->retired == b.completed && pending(&b) <= 2);
        if (b.generated == BLOCKS && !pending(&b))
            break;
    }
    assert(b.generated == BLOCKS && b.completed + b.dropped == BLOCKS);
    assert(!q->active && !offset && r2_idle() && primes == b.completed);
    assert(pipe_state->observed == BLOCKS && !pipe_state->unstable);
    return b.dropped;
}

static void sweep(unsigned period, bool packed, unsigned budget, unsigned gap, unsigned pause)
{
    unsigned best = BLOCKS, worst = 0;
    for (unsigned phase = 0; phase < SLOTS; phase++) {
        unsigned lost = replay(period, packed, phase, budget, gap, pause, 0);
        if (lost < best)
            best = lost;
        if (lost > worst)
            worst = lost;
    }

    // These bounds apply only to these particular simulated schedules.
    if (!pause && !gap) {
        if (period == SLOW || budget >= (packed ? 8u : 10u))
            assert(!worst);
        else
            assert(best > 0);
    }
    if (!pause && period == FAST && budget == SLOTS) {
        if (gap <= (packed ? 9u : 5u))
            assert(!worst);
        else
            assert(best > 0);
    }
    if (pause == MAX_PAUSE)
        assert(best > 0);
    if (budget == SLOTS && !gap && pause == 8) {
        assert(best == worst && worst == (period == FAST ? 4u : 0u));
        printf("1 ms pause, %s MS/s IQ %s, dropped %u..%u of %u blocks.\n",
               period == FAST ? "10" : "2.5", packed ? "packed" : "raw", best, worst, BLOCKS);
    }
}

// Combine the USB and copy constraints. Model constant completion delays
// strictly below the next ADC boundary, with no pauses or rearm delay.
// At the deadline itself the mid-copy LAP injection in test_pipeline.c
// checks that the real ISR discards the draft instead of publishing it.
static unsigned copy_budget(bool packed)
{
    const unsigned delays[] = {50, 100, 150, 200};
    unsigned runs = 0;
    for (unsigned i = 0; i < sizeof delays / sizeof *delays; i++) {
        unsigned best = BLOCKS, worst = 0;
        for (unsigned phase = 0; phase < SLOTS; phase++) {
            assert(!replay(SLOW, packed, phase, 7, 0, 0, delays[i]));
            assert(!replay(FAST, packed, phase, SLOTS, 0, 0, delays[i]));
            unsigned lost = replay(FAST, packed, phase, packed ? 8 : 10, 0, 0, delays[i]);
            if (lost < best)
                best = lost;
            if (lost > worst)
                worst = lost;
            runs += 3;
        }
        if (delays[i] == 200)
            assert(best == 70 && worst == 71);
        else
            assert(!worst);
        printf("10 MS/s IQ %s, %u slots, %u us copy, lost %u..%u of %u.\n",
               packed ? "packed" : "raw", packed ? 8u : 10u, delays[i], best, worst, BLOCKS);
    }
    return runs;
}

int main(void)
{
    const unsigned budgets[] = {7, 8, 9, 10, 13};
    const unsigned gaps[] = {0, 1, 5, 6, 9, 10};
    const unsigned pauses[] = {0, 1, 8, 32};
    unsigned runs = 0;
    for (unsigned a = 0; a < sizeof budgets / sizeof *budgets; a++) {
        for (unsigned g = 0; g < sizeof gaps / sizeof *gaps; g++) {
            for (unsigned p = 0; p < sizeof pauses / sizeof *pauses; p++) {
                sweep(SLOW, false, budgets[a], gaps[g], pauses[p]);
                sweep(SLOW, true, budgets[a], gaps[g], pauses[p]);
                sweep(FAST, false, budgets[a], gaps[g], pauses[p]);
                sweep(FAST, true, budgets[a], gaps[g], pauses[p]);
                runs += 4 * SLOTS;
            }
        }
    }
    assert(runs == 6240);
    runs += copy_budget(false);
    runs += copy_budget(true);
    assert(runs == 6552);
    puts("6552 USB schedules passed (256 blocks each, 13 phases).");
    return 0;
}
