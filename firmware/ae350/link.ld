/*
 * link.ld - Bare-metal linker script for Gowin RiscV_AE350_SOC (GW5AST-138B)
 *
 * Verified against Gowin MUG1029 Table 3-1 & Gowin data/itcm_initial disassembly:
 *   ITCM (gw_itcm on ROM_HADDR) : 0x80000000 .. 0x8000FFFF (64 KB, reset vector)
 *   DTCM (gw_dtcm on DDR_HADDR) : 0x00000000 .. 0x0000FFFF (64 KB, live at reset)
 *
 * Note: The Andes A25 core also has optional internal ILM (0xA0000000) / DLM
 * (0xA0200000), but linking .data/.bss/stack in gw_dtcm (0x00000000) keeps
 * full 64 KB SRAM immediately available without CSR dependency and matches
 * Gowin's embedded ITCM+DTCM IP configuration (ITCM_SIZE=14, DTCM_SIZE=13).
 */

OUTPUT_ARCH("riscv")
ENTRY(_start)

MEMORY
{
    ITCM (rx)  : ORIGIN = 0x80000000, LENGTH = 64K
    DTCM (rwx) : ORIGIN = 0x00000000, LENGTH = 64K
}

SECTIONS
{
    .text : {
        KEEP(*(.text.init))
        *(.text .text.*)
        *(.rodata .rodata.*)
        *(.srodata .srodata.*)
        . = ALIGN(4);
        _etext = .;
    } > ITCM

    .data : AT(_etext) {
        . = ALIGN(4);
        _sdata = .;
        *(.data .data.*)
        *(.sdata .sdata.*)
        . = ALIGN(4);
        _edata = .;
    } > DTCM

    _sidata = LOADADDR(.data);

    .bss (NOLOAD) : {
        . = ALIGN(4);
        _sbss = .;
        *(.bss .bss.*)
        *(.sbss .sbss.*)
        *(COMMON)
        . = ALIGN(4);
        _ebss = .;
    } > DTCM

    .stack (NOLOAD) : {
        . = ALIGN(16);
        _stack_bottom = .;
        . = ORIGIN(DTCM) + LENGTH(DTCM);
        _stack_top = .;
    } > DTCM

    PROVIDE(__global_pointer$ = _sdata + 0x800);

    ASSERT((_etext + (_edata - _sdata) - ORIGIN(ITCM)) <= LENGTH(ITCM),
           "ERROR: Firmware image exceeds 64 KB ITCM!")
    ASSERT((_stack_top - _stack_bottom) >= 4096,
           "ERROR: Less than 4 KB stack headroom remaining in 64 KB DTCM!")

    /DISCARD/ : {
        *(.comment)
        *(.note*)
        *(.eh_frame*)
    }
}
