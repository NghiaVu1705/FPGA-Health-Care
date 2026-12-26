/*
 * uart.c - ATCUART100 driver for AE350 UART1 (0xF020_0000) & UART2 (0xF030_0000)
 */

#include "ae350_periph.h"
#include "hal_mmio.h"

void uart_init(uint32_t base, uint32_t apb_clk_hz, uint32_t baud)
{
    uint32_t oscr;
    uint32_t div;

    if (baud == 0u) {
        baud = 115200u;
    }

    /* At 50 MHz APB_PCLK and 115200 baud, OSCR=14 & DIV=31 yields 434 clocks/bit
     * (115207.37 baud = +0.0064% error vs +0.47% with OSCR=16 & DIV=27).
     * Use 32-bit quotient+remainder rounding so RV32 freestanding builds never
     * pull in libgcc __udivdi3 and apb_clk_hz + denom/2 can never overflow u32. */
    oscr = ((apb_clk_hz == 50000000u) && (baud == 115200u)) ? 14u : 16u;
    if (baud > (0xFFFFFFFFu / oscr)) {
        div = 1u;
    } else {
        uint32_t denom = oscr * baud;
        uint32_t q     = apb_clk_hz / denom;
        uint32_t r     = apb_clk_hz % denom;
        div = q + ((r >= ((denom + 1u) >> 1)) ? 1u : 0u);
        if (div == 0u) {
            div = 1u;
        } else if (div > 0xFFFFu) {
            div = 0xFFFFu;
        }
    }

    /* Clear DLAB first so IER (offset 0x24, shared with DLM) is selected safely */
    mmio_write32(base + UART_REG_LCR, UART_LCR_8N1);
    /* Disable interrupts */
    mmio_write32(base + UART_REG_IER, 0x00u);
    /* Program oversampling rate */
    mmio_write32(base + UART_REG_OSCR, oscr);
    /* Enable DLAB to program divisor latch */
    mmio_write32(base + UART_REG_LCR, UART_LCR_DLAB | UART_LCR_8N1);
    mmio_write32(base + UART_REG_DLL, div & 0xFFu);
    mmio_write32(base + UART_REG_DLM, (div >> 8) & 0xFFu);
    /* Clear DLAB, set 8N1 */
    mmio_write32(base + UART_REG_LCR, UART_LCR_8N1);
    /* Enable and flush RX/TX FIFOs */
    mmio_write32(base + UART_REG_FCR, UART_FCR_FIFO_EN | UART_FCR_RX_RST | UART_FCR_TX_RST);
    /* Deassert modem control outputs */
    mmio_write32(base + UART_REG_MCR, 0x00u);
}

void uart_putc(uint32_t base, uint8_t ch)
{
    uint32_t guard = 1000000u;
    uint32_t lsr = mmio_read32(base + UART_REG_LSR);
    while (((lsr & UART_LSR_THRE) == 0u) && (guard > 0u)) {
        guard--;
        lsr = mmio_read32(base + UART_REG_LSR);
    }
    if ((lsr & UART_LSR_THRE) != 0u) {
        mmio_write32(base + UART_REG_THR, (uint32_t)ch);
    }
}

void uart_write(uint32_t base, const uint8_t *buf, uint32_t len)
{
    uint32_t i;
    if (buf == (const uint8_t *)0) {
        return;
    }
    for (i = 0u; i < len; i++) {
        uart_putc(base, buf[i]);
    }
}

void uart_puts(uint32_t base, const char *str)
{
    if (str == (const char *)0) {
        return;
    }
    while (*str != '\0') {
        uart_putc(base, (uint8_t)*str);
        str++;
    }
}

int uart_try_getc(uint32_t base, uint8_t *out_ch)
{
    if (out_ch == (uint8_t *)0) {
        return 0;
    }
    if ((mmio_read32(base + UART_REG_LSR) & UART_LSR_DR) != 0u) {
        *out_ch = (uint8_t)(mmio_read32(base + UART_REG_RBR) & 0xFFu);
        return 1;
    }
    return 0;
}
