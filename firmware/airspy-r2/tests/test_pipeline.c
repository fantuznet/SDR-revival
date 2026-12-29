// SPDX-License-Identifier: GPL-3.0-or-later
// Force ADC/USB event order in the actual M4 producer and M0 consumer.
#define R2_PIPE_TEST
#include "test_rx.c"
#include <string.h>

static struct {
    uint32_t C0DESTADDR, C0LLI, INTTCSTAT, INTERRSTAT, ENBLDCHNS;
} dma;
#define LPC_GPDMA (&dma)
_Alignas(16) static uint32_t adchs_dma_lli[2][4];
static int use_packing;
static bool locked;
static void r2_lock(void) { assert(!locked); locked = true; }
static void r2_unlock(void) { assert(locked); locked = false; }
static void r2_ack_tc(void) { dma.INTTCSTAT &= ~1u; }
static void r2_ack_error(void) { dma.INTERRSTAT &= ~1u; }

enum injection { NONE, LAP, STOP, RESTART, ERROR, POSITION, CHANGE };
static enum injection inject;
static void r2_mid_copy(void)
{
    assert(!locked);
    switch (inject) {
    case NONE: return;
    case LAP:
        memset(r2_adc_base, 0xcc, sizeof(r2_adc_base));
        dma.INTTCSTAT |= 1;
        break;
    case STOP: r2_stop(); break;
    case RESTART: r2_stop(); r2_start(); break;
    case ERROR: dma.INTERRSTAT = 1; break;
    case POSITION: dma.C0DESTADDR ^= RAW; break;
    case CHANGE: use_packing ^= 1; break;
    }
}

#include "../rx_capture.h"

static volatile struct r2_pipe *const pipe_state = &cm4_data_share;

static void settle(void)
{
    r2_tuner_ready();
    dma.INTTCSTAT = 1;
    dma_isr(); // this interrupt may already have been pending
    dma.INTTCSTAT = 1;
    dma_isr(); // this block may straddle tuner programming
    assert(pipe_state->armed_epoch == pipe_state->epoch);
}

static void boot(int packed)
{
    assert(!locked);
    reset();
    *pipe_state = (struct r2_pipe){0};
    use_packing = packed;
    inject = NONE;
    memset(r2_adc_base, 0, sizeof(r2_adc_base));
    memset(r2_usb_base, 0x55, sizeof(r2_usb_base));
    memset(&dma, 0, sizeof(dma));
    dma.ENBLDCHNS = 1;
    r2_start();
    settle();
}

static void position(unsigned done)
{
    dma.C0DESTADDR = (uint32_t)(uintptr_t)&r2_adc_base[(1u - done) * R2_WORDS];
    dma.C0LLI = (uint32_t)(uintptr_t)&adchs_dma_lli[done];
}

static void produce(unsigned done, unsigned tag)
{
    position(done);
    memset(&r2_adc_base[done * R2_WORDS], tag, RAW);
    dma.INTTCSTAT |= 1;
    dma_isr();
    assert(!locked);
}

static void finish(void)
{
    assert(q->active && !r2_idle());
    slot.td.total_bytes = 0;
    r2_complete(&rx);
    assert(r2_idle());
}

static const uint8_t *usb_bytes(void)
{
    assert(q->active);
    uint32_t offset = slot.td.buffer_pointer_page[0] - BASE;
    assert(offset == 0 || offset == RAW);
    return (const uint8_t *)r2_usb_base + offset;
}

static void delayed_host(int packed)
{
    boot(packed);
    // An early wake, unrelated interrupt or pending wake after reboot cannot
    // announce cleared data. Only TC0 can publish the first USB slot.
    dma.INTTCSTAT = 2;
    dma_isr();
    r2_service();
    assert(!primes && !pipe_state->published);
    produce(0, 0xaa);
    assert(dma.INTTCSTAT == 2);
    r2_service();
    assert(primes == 1 && slot.maximum_length == (packed ? PACKED : RAW));
    unsigned length = slot.maximum_length;
    uint8_t expected[RAW], received[RAW];
    memcpy(expected, usb_bytes(), length);
    memcpy(received, usb_bytes(), length / 2);
    assert(expected[0] == 0xaa && expected[length - 1] == 0xaa);
    produce(1, 0xbb);
    for (unsigned lap = 0; lap < 1024; lap++) {
        produce(lap & 1u, lap & 255u);
        r2_service();
        assert(primes == 1 && !r2_diag.fault);
    }
    memcpy(received + length / 2, usb_bytes() + length / 2, length / 2);
    assert(!memcmp(received, expected, length));
    assert(pipe_state->full == 1024 && pipe_state->published == 2);
    finish();
    r2_service();
    assert(primes == 2 && usb_bytes()[0] == 0xbb && usb_bytes()[length - 1] == 0xbb);
    finish();
    produce(1, 0x33); // ignore the IRQ count and follow the actual DMA half
    r2_service();
    assert(usb_bytes()[0] == 0x33 && pipe_state->slots[0].sequence == 1027);
    finish();
}

static void late_setup(int packed)
{
    boot(packed);
    r2_stop();
    r2_start();
    r2_service(); // early wake after a restart, stale ready_epoch
    for (unsigned i = 0; i < 32; i++) {
        produce(i & 1, 0x11);
        r2_service();
    }
    // TC was pending before the ready message. The following half is mixed.
    position(0);
    dma.INTTCSTAT = 1;
    r2_tuner_ready();
    dma_isr();
    position(1);
    memset(r2_adc_base + R2_WORDS, 0x22, RAW / 2);
    dma.INTTCSTAT = 1;
    dma_isr();
    r2_service();
    assert(!primes && !pipe_state->published);
    produce(0, 0x33);
    r2_service();
    assert(primes == 1 && usb_bytes()[0] == 0x33);
    finish();
}

static void bad_capture(void)
{
    for (unsigned fault = LAP; fault <= CHANGE; fault++) {
        boot(fault & 1u);
        inject = (enum injection)fault;
        produce(0, 0x11);
        r2_service();
        assert(!primes && !pipe_state->published && pipe_state->unstable == 1);
        assert((dma.INTTCSTAT & 1u) == (fault == LAP));
        if (fault == ERROR) {
            dma_isr();
            assert(pipe_state->dma_fault && !r2_idle());
            continue;
        }
        r2_stop();
        r2_start();
        settle();
        r2_service();
        assert(!primes);
        inject = NONE;
        produce(0, 0x22);
        r2_service();
        assert(primes == 1 && usb_bytes()[0] == 0x22);
        finish();
    }
    for (unsigned fault = 0; fault < 4; fault++) {
        boot(0);
        position(1);
        dma.INTTCSTAT = 1;
        if (fault == 0) dma.C0LLI = 0;
        if (fault == 1) dma.ENBLDCHNS = 0;
        if (fault == 2) dma.C0DESTADDR = BASE;
        if (fault == 3) dma.INTERRSTAT = 1;
        dma_isr();
        r2_service();
        assert(!primes && !pipe_state->published);
    }
}

static void restart(void)
{
    boot(0);
    produce(0, 0xaa);
    produce(1, 0xbb);
    r2_stop();
    use_packing = 1;
    r2_start();
    settle();
    r2_service();
    assert(!primes && r2_diag.stale == 2);
    produce(0, 0x11);
    r2_service();
    assert(primes == 1 && slot.maximum_length == PACKED);
    r2_stop();
    // A bus reset can release the generic descriptor before hardware ack.
    q->active = NULL;
    q->free_transfers = &slot;
    assert(!r2_idle());
    uint8_t held[PACKED];
    memcpy(held, r2_usb_base, sizeof(held));
    r2_start(); // deliberately ignore the control guard
    settle();
    produce(0, 0x22);
    produce(1, 0x33);
    r2_service();
    assert(primes == 1 && r2_diag.fault == R2_UNCONFIRMED_FLUSH);
    assert(pipe_state->published - pipe_state->retired == 2 && pipe_state->full == 1);
    assert(!memcmp(held, r2_usb_base, sizeof(held)));
    boot(0);
    pipe_state->epoch = UINT32_MAX;
    r2_stop();
    r2_start();
    assert(!pipe_state->running && pipe_state->dma_fault);
}

// Decode each packed 12-bit lane independently, MSB first within each word.
// Every value and all sixteen possible upper nibbles occur in every lane.
static void packing(void)
{
    boot(1);
    for (unsigned batch = 0; batch < 128; batch++) {
        unsigned first = batch * 512;
        for (unsigned word = 0; word < R2_WORDS; word++) {
            unsigned pair = (first + word / 4 + 2 * (word % 4) * 137u) & 65535u;
            r2_adc_base[word] = pair | ((pair + 137u) << 16);
        }
        r2_copy(r2_adc_base, r2_usb_base, 1);
        for (unsigned sample = 0; sample < 4096; sample++) {
            unsigned expected = (first + sample / 8 + (sample % 8) * 137u) & 4095u;
            unsigned got = 0;
            for (unsigned b = sample * 12; b < sample * 12 + 12; b++)
                got = (got << 1) | ((r2_usb_base[b / 32] >> (31 - b % 32)) & 1u);
            assert(got == expected);
        }
        assert(r2_usb_base[PACKED / 4] == 0x55555555u);
    }
}

// Replay a deterministic, deliberately overloaded event schedule. Keep a
// separate FIFO of host expectations and compare every byte while USB owns
// a stage. None of these counts estimates the throughput of an actual R2.
struct expected_block {
    unsigned epoch, size;
    uint32_t output[RAW / 4];
};

struct model {
    struct expected_block queue[2];
    unsigned head, count, stream, packed, generated, dropped, completed, stale;
    bool active;
    uint32_t seed;
};

static uint32_t draw(struct model *m)
{
    m->seed ^= m->seed << 13;
    m->seed ^= m->seed >> 17;
    m->seed ^= m->seed << 5;
    return m->seed;
}

static void model_pop(struct model *m)
{
    assert(m->count);
    m->head ^= 1;
    m->count--;
}

static void capture_random(struct model *m)
{
    unsigned half = draw(m) & 1;
    position(half);
    uint32_t *in = &r2_adc_base[half * R2_WORDS];
    m->generated++;
    for (unsigned i = 0; i < R2_WORDS; i++)
        in[i] = draw(m);
    dma.INTTCSTAT = 1;
    dma_isr();
    if (m->count == 2) {
        m->dropped++;
        return;
    }
    struct expected_block *block = &m->queue[(m->head + m->count) & 1];
    m->count++;
    block->epoch = m->stream;
    block->size = m->packed ? PACKED : RAW;
    if (!m->packed) {
        memcpy(block->output, in, RAW);
        return;
    }
    // Assemble the expected stream one 12-bit sample at a time.
    uint64_t acc = 0;
    unsigned bits = 0, words = 0;
    for (unsigned i = 0; i < R2_WORDS * 2; i++) {
        acc = (acc << 12) | ((in[i / 2] >> (16 * (i & 1))) & 4095);
        bits += 12;
        if (bits >= 32) {
            bits -= 32;
            block->output[words++] = (uint32_t)(acc >> bits);
        }
    }
    assert(!bits && words * 4 == PACKED);
}

static void poll_usb(struct model *m, bool busy)
{
    ready = busy;
    r2_service();
    ready = false;
    if (!m->active && !busy) {
        while (m->count && m->queue[m->head].epoch != m->stream) {
            model_pop(m);
            m->stale++;
        }
        m->active = m->count > 0;
    }
}

static void complete_usb(struct model *m)
{
    finish();
    m->completed++;
    m->active = false;
    model_pop(m);
}

static void compare_host(const struct model *m)
{
    assert(!r2_diag.fault && !pipe_state->dma_fault);
    assert(m->count == pipe_state->published - pipe_state->retired);
    assert(m->active == (q->active != NULL));
    assert(primes == m->completed + m->active);
    assert(pipe_state->full == m->dropped && r2_diag.stale == m->stale);
    assert(m->generated == m->dropped + m->completed + m->stale + m->count);
    if (m->active) {
        const struct expected_block *block = &m->queue[m->head];
        assert(block->epoch == m->stream && slot.maximum_length == block->size);
        assert(!memcmp(usb_bytes(), block->output, block->size));
    }
}

static void mixed_traffic(void)
{
    struct model m = {.seed = 0x54100536u, .stream = 1};
    boot(0);
    pipe_state->published = pipe_state->retired = UINT32_MAX - 35;
    r2_diag.completed = r2_diag.submitted = UINT32_MAX - 37;
    for (unsigned i = 0; i < 1000000; i++) {
        unsigned event = draw(&m) % 32;
        if (event < 12) {
            capture_random(&m);
        } else if (event < 24) {
            poll_usb(&m, event == 12);
        } else if (event < 30 && m.active) {
            complete_usb(&m);
        } else if (event == 30 && !m.active) {
            assert(r2_idle());
            r2_stop();
            m.stream++;
            m.packed = draw(&m) & 1;
            use_packing = m.packed;
            r2_start();
            settle();
        } else if (m.active) {
            r2_complete(&rx); // callback before the descriptor is inactive
        }
        compare_host(&m);
    }
    while (m.count) {
        poll_usb(&m, false);
        compare_host(&m);
        if (m.active)
            complete_usb(&m);
        compare_host(&m);
    }
    assert(m.generated == 374940 && m.completed == 110186);
    assert(m.dropped == 249863 && m.stale == 14891);
    puts("1000000 simulated events passed. All 374940 blocks accounted for.");
}

int main(void)
{
    delayed_host(0);
    delayed_host(1);
    late_setup(0);
    late_setup(1);
    bad_capture();
    restart();
    packing();
    mixed_traffic();
    puts("R2 staged pipeline passed. Delayed host, first block, capture races, reset and packing.");
    return 0;
}
