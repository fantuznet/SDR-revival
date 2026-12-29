// SPDX-License-Identifier: GPL-3.0-or-later
// Analytical FIFO experiment. No firmware, RAM mapping, USB driver or hardware.
// Compare capacities with one in-flight descriptor and two ADC halves. A slot
// includes the in-flight block and is occupied throughout copying. Depth d
// needs d * 8 KiB even when packed. Only two fit the original 16 KiB USB bank.
// Deeper queues require a different layout and verified controller access.

#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>

#ifdef NDEBUG
#error "Buffer projections require assertions"
#endif

// Same units as test_service.c. One tick is 1/130 us. One slot is one
// potential 512-byte bulk transaction. No USB retries or packet errors.
enum {
    US = 130, SLOT = 1250, FRAME = 13, FAST = 2048 * 13, SLOW = 8192 * 13,
    MAX_DEPTH = 8, SHORT = 256, LONG_RUN = 2048, MAX_PAUSE = 32
};

struct plan {
    unsigned quota, gap, pause, copy_us;
    bool mixed, late;
};

struct result {
    unsigned completed, full, late, longest_gap, p99, oldest;
};

static unsigned later(unsigned a, unsigned b) { return a > b ? a : b; }

// Service one descriptor from a chronological calendar. Stop the search
// after a full blackout and four more frames (at least 7 offers per frame).
static unsigned departure(struct plan p, unsigned first, unsigned packets)
{
    for (unsigned s = first; s < first + (MAX_PAUSE + 4) * FRAME; s++) {
        unsigned frame = s / FRAME;
        unsigned quota = p.quota;
        if (p.mixed) {
            // Alternate congested and less busy microframes. Repeat the
            // blackout every 32 ms beginning at 16 ms.
            quota = frame % 16 < 2 ? 7 : (frame % 16 < 8 ? 10 : 13);
            frame %= 256;
        }
        if (frame >= 128 && frame < 128 + p.pause)
            continue;
        if (s % FRAME < quota && --packets == 0)
            return s + 1;
    }
    abort();
}

static int compare(const void *a, const void *b)
{
    unsigned x = *(const unsigned *)a, y = *(const unsigned *)b;
    return (x > y) - (x < y);
}

static struct result project(struct plan p, unsigned period, bool packed,
                             unsigned depth, unsigned phase, unsigned blocks)
{
    assert(period == FAST || period == SLOW);
    assert(depth >= 2 && depth <= MAX_DEPTH && phase < FRAME);
    assert(blocks && blocks <= LONG_RUN && p.copy_us <= 200);
    assert(p.quota >= 7 && p.quota <= FRAME && p.pause <= MAX_PAUSE && p.gap <= 10);
    struct result r = {0};
    // free_at holds the scheduled USB completion for each outstanding
    // descriptor. No slot is reused until its exact end time, even if
    // another stage was ready earlier. Reserve only on M4 ISR entry.
    unsigned free_at[MAX_DEPTH] = {0}, ages[LONG_RUN];
    unsigned cpu = 0, usb = 0, missing = 0;
    for (unsigned i = 0; i < blocks; i++) {
        unsigned adc = phase * SLOT + i * period; // end of capture
        // Synthetic IRQ delay 10..36 us, copy 70..109 raw / 120..159
        // packed. An optional extra 160 us every 17th interrupt tests
        // a missed deadline and pressure on the following capture.
        unsigned irq = p.mixed ? 10 + (i * 7) % 27 : 0;
        unsigned copy = p.copy_us + (p.mixed ? (i * 11) % 40 : 0);
        if (p.late && i % 17 == 16)
            irq += 160;
        // M4 cannot start until any previous copy has actually finished.
        // Account for a full slot at ISR entry, including during a copy.
        unsigned start = later(cpu, adc + irq * US);
        unsigned index = r.completed % depth;
        if (start < adc + period && start < free_at[index]) {
            r.full++;
            r.longest_gap = later(r.longest_gap, ++missing);
            continue;
        }
        if (start < adc + period)
            cpu = start + copy * US;
        if (start >= adc + period || cpu >= adc + period) {
            // The ADC reuses the source half. Discard even an exactly
            // coincident copy. No USB buffer can recover this data.
            r.late++;
            r.longest_gap = later(r.longest_gap, ++missing);
            continue;
        }
        unsigned first = later(usb, (cpu + SLOT - 1) / SLOT);
        unsigned end = departure(p, first, packed ? 12 : 16);
        usb = end + p.gap;
        free_at[index] = end * SLOT;
        // Age of the oldest sample at final packet completion.
        // Includes one acquisition period and excludes host queues.
        ages[r.completed++] = period + end * SLOT - adc;
        missing = 0;
    }
    // Departure times include the full final drain, including blocks
    // delivered after the last ADC boundary. The single endpoint orders them.
    assert(r.completed + r.full + r.late == blocks);
    if (r.completed) {
        qsort(ages, r.completed, sizeof *ages, compare);
        r.p99 = ages[(99 * r.completed - 1) / 100];
        r.oldest = ages[r.completed - 1];
    }
    return r;
}

// Check a short trace against published two-slot native fixture results.
static void calibrate(void)
{
    for (unsigned phase = 0; phase < FRAME; phase++) {
        for (unsigned packed = 0; packed < 2; packed++) {
            struct plan p = {.quota = FRAME, .pause = 8};
            assert(project(p, FAST, packed, 2, phase, SHORT).full == 4);
            assert(project(p, SLOW, packed, 2, phase, SHORT).full == 0);
            p.pause = 0;
            p.quota = packed ? 8 : 10;
            p.copy_us = 150;
            assert(!project(p, FAST, packed, 2, phase, SHORT).full);
            p.copy_us = 200;
            unsigned lost = project(p, FAST, packed, 2, phase, SHORT).full;
            assert(lost == 70 || lost == 71);
        }
    }
}

static void sweep(const char *name, struct plan p, unsigned period, bool packed,
                  unsigned blocks)
{
    for (unsigned depth = 2; depth <= MAX_DEPTH; depth += 2) {
        unsigned best = blocks, worst = 0, late = 0, gap = 0, age = 0, tail = 0;
        for (unsigned phase = 0; phase < FRAME; phase++) {
            struct result r = project(p, period, packed, depth, phase, blocks);
            unsigned lost = r.full + r.late;
            assert(r.completed && (p.late || !r.late));
            if (lost < best)
                best = lost;
            worst = later(worst, lost);
            late = later(late, r.late);
            gap = later(gap, r.longest_gap);
            tail = later(tail, r.p99);
            age = later(age, r.oldest);
        }
        if (p.mixed) {
            if (period == SLOW || (depth == MAX_DEPTH && !p.late))
                assert(!worst);
            else
                assert(best > 0);
            if (period == FAST && p.late)
                assert(late && best >= LONG_RUN / 17);
        } else if (p.pause) {
            // Expected drops for the single blackout at 16 ms. Packed
            // transfers sometimes release one more slot before the pause.
            unsigned held = period == FAST ? (p.pause == 8 ? 6 : 21)
                                           : (p.pause == 8 ? 2 : 5);
            unsigned losses = held > depth ? held - depth : 0;
            assert(worst == losses && gap == losses);
            assert(best == losses - (packed && period == FAST && p.pause == 32));
        } else {
            // With a sustained deficit no depth can deliver more than
            // the available transactions up to the last arrival, plus
            // at most 'depth' blocks in the final drain.
            unsigned frames = 2 + blocks * period / (FRAME * SLOT);
            unsigned capacity = frames * p.quota / (packed ? 12 : 16) + depth;
            assert(capacity < blocks && best >= blocks - capacity);
        }
        printf("%s %s %s %2u KiB  lost %u..%u  late %u  gap %u  p99 %.1f  max %.1f us\n",
               name, period == FAST ? "10" : "2.5", packed ? "packed" : "raw", depth * 8,
               best, worst, late, gap, (double)tail / US, (double)age / US);
    }
}

int main(void)
{
    calibrate();
    puts("Synthetic IQ rates in MS/s. Worst across 13 phases. Gaps in blocks.");
    puts("Single pauses use 256 blocks. Others use 2048. Ages exclude lost blocks.");
    for (unsigned rate = 0; rate < 2; rate++) {
        unsigned period = rate ? FAST : SLOW;
        for (unsigned packed = 0; packed < 2; packed++) {
            struct plan p = {.quota = FRAME, .pause = 8};
            sweep("1ms", p, period, packed, SHORT);
            p.pause = 32;
            sweep("4ms", p, period, packed, SHORT);
            struct plan busy = {.quota = FRAME, .gap = 1, .pause = 8,
                                .copy_us = packed ? 120 : 70, .mixed = true};
            sweep("mixed", busy, period, packed, LONG_RUN);
            busy.late = true;
            sweep("IRQ", busy, period, packed, LONG_RUN);
            if (period == FAST) {
                struct plan slow = {.quota = packed ? 7 : 9};
                sweep("deficit", slow, period, packed, LONG_RUN);
            }
        }
    }
    return 0;
}
