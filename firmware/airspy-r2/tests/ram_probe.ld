/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Emulator functions only. No reset vector, boot image or flash load address. */
ENTRY(lab_init)
PHDRS {
    code PT_LOAD FLAGS(5);
    state PT_LOAD FLAGS(6);
}
SECTIONS {
    .text lab_base : {
        *(.text*) *(.rodata*)
    } :code
    .data (lab_base + 0x3000) : {
        *(.data*)
    } :state
    .bss (lab_base + 0x3000 + ALIGN(SIZEOF(.data), 64)) (NOLOAD) : {
        lab_bss = .;
        *(.bss*) *(COMMON)
        lab_bss_end = .;
    } :state
    .forbidden : { *(.init*) *(.fini*) *(.vectors*) }
    ASSERT(SIZEOF(.text) <= 0x3000, "lab code exceeds 12 KiB")
    ASSERT(lab_bss_end <= lab_base + 0x4000, "lab state exceeds 4 KiB")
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
