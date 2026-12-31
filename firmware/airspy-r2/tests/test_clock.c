// SPDX-License-Identifier: GPL-3.0-or-later
// Test the actual M4 selection branch with a scripted Si5351 status register.
#include <stdint.h>
#ifdef R2_SRAM_LAB
#define assert(condition) do { if (!(condition)) __builtin_trap(); } while (0)
#else
#include <assert.h>
#include <stdio.h>
#endif

enum {
    HW_FEATURE_SI5351C = 2, SI5351C_REG0_CLKIN_LOS = 16,
    AIRSPY_SI5351C_CONFIG_XTAL = 0, AIRSPY_SI5351C_CONFIG_CLKIN = 1,
    WAIT_CPU_CLOCK_INIT_DELAY = 10000, XTAL = 25000000
};
#define AIRSPY_FLASH_CALIB_HEADER 0xCA1B0001u

static struct {
    struct { unsigned hardware_type; } conf_hw;
    struct { uint32_t xtal_freq; } r820t_conf_rw;
    unsigned si5351c_config[2];
} board, *const airspy_conf = &board;
static struct { uint32_t header; int32_t correction_ppb; } airspy_calib;
static uint8_t trace[4];
static unsigned reads, selections, selected, stage;

static void si5351c_disable_all_outputs(void)  { assert(stage++ == 0); }
static void si5351c_init_fanout(void)          { assert(stage++ == 1); }
static void si5351c_power_down_all_clocks(void){ assert(stage++ == 2); }
static void si5351c_init_xtal(void)            { assert(stage++ == 3); }
static void si5351c_init_pll_soft_reset(void)  { assert(stage++ == 5 && reads == 3); }
static void si5351c_enable_clock_outputs(void) { assert(stage++ == 6); }
static void delay(unsigned ticks)              { assert(stage++ == 7 && ticks == 10000); }

// Inject all possible observations to isolate the inherited selection and
// calibration branch. check_startup.py exercises the linked read guards.
static uint8_t r2_clock_read(unsigned index)
{
    const unsigned phases[] = {4, 4, 5, 8};
    assert(index == reads && reads < 4 && stage == phases[reads]);
    return trace[reads++];
}

static void si5351c_airspy_config(const unsigned *choice)
{
    assert(reads == 2 && stage++ == 4);
    selected = (unsigned)(choice - board.si5351c_config);
    selections++;
}

// Extracted by check_source.py from the same source as the linked M4.
#include "clock.inc"

static void replay(unsigned status, unsigned flags, int32_t ppb)
{
    reads = selections = stage = 0;
    board.conf_hw.hardware_type = HW_FEATURE_SI5351C;
    board.r820t_conf_rw.xtal_freq = XTAL;
    airspy_calib.header = flags & 1 ? AIRSPY_FLASH_CALIB_HEADER : 0;
    airspy_calib.correction_ppb = ppb;
    trace[0] = flags & 2 ? 16 : 0;
    trace[1] = (uint8_t)status;
    trace[2] = flags & 4 ? 16 : 0;
    trace[3] = flags & 8 ? 16 : 0;
    configure();
    unsigned internal = (status & 16) != 0;
    assert(stage == 8 && reads == 4 && selections == 1 && selected == !internal);
    assert(si5351c_read[0] == trace[0] && si5351c_read[1] == (status & 16));
    assert(si5351c_read[2] == trace[2] && si5351c_read[3] == trace[3]);
}

#ifdef R2_SRAM_LAB
// Both decisions run entirely from volatile inputs. Compare the inherited
// integer conversion with a symmetric nearest-Hz proposal (ties away from zero).
uint32_t lab_clock(unsigned flags, int32_t ppb)
{
    replay(flags & 16, flags, ppb);
    return board.r820t_conf_rw.xtal_freq;
}

uint32_t lab_nearest(void)
{
    if (selected != AIRSPY_SI5351C_CONFIG_XTAL || airspy_calib.header != AIRSPY_FLASH_CALIB_HEADER)
        return XTAL;
    int64_t delta = (int64_t)XTAL * airspy_calib.correction_ppb;
    delta += delta < 0 ? -500000000 : 500000000;
    return (uint32_t)(XTAL + delta / 1000000000);
}
#else
int main(void)
{
    for (unsigned status = 0; status < 256; status++)
        for (unsigned flags = 0; flags < 16; flags++) {
            replay(status, flags, 1000);
            unsigned hz = (status & 16) && (flags & 1) ? 25 : 0;
            assert(board.r820t_conf_rw.xtal_freq == XTAL + hz);
        }
    puts("4096 simulated M4 clock decisions passed. PLL lock and RF quality untested.");
    return 0;
}
#endif
