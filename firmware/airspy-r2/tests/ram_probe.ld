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
    .bss (lab_base + 0x3000) (NOLOAD) : {
        *(.bss*) *(COMMON)
    } :state
    .forbidden : { *(.data*) *(.init*) *(.fini*) *(.vectors*) }
    ASSERT(SIZEOF(.text) <= 0x3000, "lab code exceeds 12 KiB")
    ASSERT(SIZEOF(.bss) <= 0x1000, "lab state exceeds 4 KiB")
    ASSERT(SIZEOF(.forbidden) == 0, "unexpected initialization")
}
cm4_data_share = 0x20001c00;
r2_adc_base = 0x20004000;
r2_usb_base = (lab_stages == 2 ? 0x20008000 : 0x10010000);
