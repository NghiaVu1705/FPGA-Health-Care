/*
 * start.S - Bare-metal RV32IMAC startup for Gowin RiscV_AE350_SOC (A25 core)
 *
 * Reset vector : 0x80000000 (gw_itcm 64 KB)
 * Data/Stack   : 0x00000000 (gw_dtcm 64 KB, stack top 0x00010000)
 */

.equ CSR_MCACHE_CTL, 0x7CA  /* Andes V5 mcache_ctl: bit0 = IC_EN, bit1 = DC_EN */

    .section .text.init, "ax", @progbits
    .globl  _start
    .type   _start, @function
_start:
    /* Disable global machine interrupts during boot */
    csrci   mstatus, 0x8
    csrw    mie, zero

    /* Install safe trap handler before any memory/peripheral access */
    la      t0, _trap_handler
    csrw    mtvec, t0

    /* Enable instruction cache only (keep D-cache off for deterministic MMIO/DTCM) */
    csrsi   CSR_MCACHE_CTL, 0x1

    /* Load global pointer without relaxation */
    .option push
    .option norelax
    la      gp, __global_pointer$
    .option pop

    /* Initialize stack pointer to top of 64 KB DTCM */
    la      sp, _stack_top

    /* Zero .bss */
    la      t0, _sbss
    la      t1, _ebss
1:
    bgeu    t0, t1, 2f
    sw      zero, 0(t0)
    addi    t0, t0, 4
    j       1b
2:

    /* Copy initialized .data from ITCM (_sidata) to DTCM (_sdata.._edata) */
    la      t0, _sdata
    la      t1, _edata
    la      t2, _sidata
3:
    bgeu    t0, t1, 4f
    lw      t3, 0(t2)
    sw      t3, 0(t0)
    addi    t0, t0, 4
    addi    t2, t2, 4
    j       3b
4:

    call    main

    /* Halt cleanly if main ever returns (WDT will recover on silicon) */
5:
    wfi
    j       5b
    .size   _start, .-_start

    .align  2
    .globl  _trap_handler
    .type   _trap_handler, @function
_trap_handler:
    /* Fail-safe trap park: halt until watchdog reset recovers the system */
    wfi
    j       _trap_handler
    .size   _trap_handler, .-_trap_handler
