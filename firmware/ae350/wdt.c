/*
 * wdt.c - ATCWDT200 watchdog driver for AE350 WDT (0xF050_0000)
 */

#include "ae350_periph.h"
#include "hal_mmio.h"

void wdt_init(uint32_t int_time_sel, uint32_t rst_time_sel, int use_apb_clk)
{
    uint32_t clk_cfg = ((int_time_sel & 0xFu) << WDT_CTRL_INTTIME_SHIFT) |
                       ((rst_time_sel & 0x7u) << WDT_CTRL_RSTTIME_SHIFT) |
                       ((use_apb_clk != 0) ? WDT_CTRL_APBCLK : 0u);

    /* Disable WDT before switching clock domain source, clear sticky W1C
     * IntExpired status, reload counter, then enable interrupt + reset stages. */
    mmio_write32(AE350_WDT_BASE + WDT_REG_WREN, WDT_WREN_MAGIC);
    mmio_write32(AE350_WDT_BASE + WDT_REG_CTRL, 0u);
    mmio_write32(AE350_WDT_BASE + WDT_REG_STATUS, 1u);
    mmio_write32(AE350_WDT_BASE + WDT_REG_WREN, WDT_WREN_MAGIC);
    mmio_write32(AE350_WDT_BASE + WDT_REG_CTRL, clk_cfg);
    wdt_kick();
    mmio_write32(AE350_WDT_BASE + WDT_REG_WREN, WDT_WREN_MAGIC);
    mmio_write32(AE350_WDT_BASE + WDT_REG_CTRL, clk_cfg | WDT_CTRL_EN | WDT_CTRL_RSTEN);
    wdt_kick();
}

void wdt_kick(void)
{
    mmio_write32(AE350_WDT_BASE + WDT_REG_WREN, WDT_WREN_MAGIC);
    mmio_write32(AE350_WDT_BASE + WDT_REG_RESTART, WDT_RESTART_MAGIC);
}

void wdt_disable(void)
{
    mmio_write32(AE350_WDT_BASE + WDT_REG_WREN, WDT_WREN_MAGIC);
    mmio_write32(AE350_WDT_BASE + WDT_REG_CTRL, 0u);
}
