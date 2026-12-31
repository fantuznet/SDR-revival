/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Emulator functions only. Optional test vectors, no flash load address. */
ENTRY(lab_init)
PHDRS {
    code PT_LOAD FLAGS(5);
    state PT_LOAD FLAGS(6);
}
SECTIONS {
    .text lab_base : {
        KEEP(*(.lab_vectors))
        code_begin = .;
        *(.text*)
        code_end = .;
        *(.rodata*)
    } :code
    /* M4 local data bank, M0APP final SRAM page. */
    state_base = (lab_base == 0x10000000 ? 0x10080000 : lab_base + 0x3000);
    data_seed = DEFINED(lab_reset) ? lab_base + 0x2c00 : state_base;
    .data state_base : AT(data_seed) {
        data_begin = .;
        *(.data*)
        data_end = .;
    } :state
    .bss (state_base + ALIGN(SIZEOF(.data), 64)) (NOLOAD) : {
        lab_bss = .;
        *(.bss*) *(COMMON)
        lab_bss_end = .;
    } :state
    .forbidden : { *(.init*) *(.fini*) *(.vectors*) }
    /* Hardware never reads this test image. Reserve the existing ADCHS
       page for the two descriptors when USB stages move to local SRAM. */
    .adchs 0x20002000 (NOLOAD) : { KEEP(*(.adchs)) } :NONE
    ASSERT(SIZEOF(.adchs) == (lab_base == 0x10000000 && lab_stages != 2 ? 32 : 0),
           "unexpected ADCHS descriptor reservation")
    ASSERT(code_begin == lab_base + (DEFINED(lab_reset) ? (lab_base == 0x10000000 ? 69 : 48) * 4 : 0),
           "unexpected vector table size")
    ASSERT(code_begin < code_end, "missing lab instructions")
    ASSERT(SIZEOF(.text) <= 0x2c00, "lab code overlaps initializer")
    ASSERT(SIZEOF(.data) <= 0x200, "lab initializer too large")
    ASSERT(lab_bss_end <= state_base + 0x1000, "lab state exceeds 4 KiB")
    ASSERT(SIZEOF(.forbidden) == 0, "unexpected initialization")
}
/* Test-only handshake follows the 128-byte receive mailbox. */
lab_offer = 0x20001c80;
cm4_data_share = 0x20001c00;
r2_adc_base = 0x20004000;
r2_usb_base = (lab_stages == 2 ? 0x20008000 : 0x10082000);
ASSERT(lab_stages == 2 || lab_stages == 4 || lab_stages == 6, "unexpected stage count")
ASSERT(r2_usb_base + lab_stages * 8192 <= (lab_stages == 2 ? 0x2000c000 : 0x10091000),
       "staging leaves reserved SRAM")
initial_sp = (lab_base == 0x10000000 ? 0x10091fe0 : 0x20000fe0);
boot_record = 0x20001ca0;
stream_record = 0x20001cd0;
