/*
 * gpio.c - ATCGPIO100 driver for AE350 GPIO (0xF070_0000)
 * Note: GPIO_REG_DATAOUT is read-only snapshot; outputs are modified via
 * DOUTSET (0x30) and DOUTCLEAR (0x2C).
 */

#include "ae350_periph.h"
#include "hal_mmio.h"

void gpio_set_dir(uint32_t dir_mask)
{
    mmio_write32(AE350_GPIO_BASE + GPIO_REG_CHANNELDIR, dir_mask);
}

void gpio_set_bits(uint32_t mask)
{
    if (mask != 0u) {
        mmio_write32(AE350_GPIO_BASE + GPIO_REG_DOUTSET, mask);
    }
}

void gpio_clear_bits(uint32_t mask)
{
    if (mask != 0u) {
        mmio_write32(AE350_GPIO_BASE + GPIO_REG_DOUTCLEAR, mask);
    }
}

void gpio_write_mask(uint32_t mask, uint32_t value)
{
    uint32_t set_bits = mask & value;
    uint32_t clr_bits = mask & (~value);
    if (clr_bits != 0u) {
        mmio_write32(AE350_GPIO_BASE + GPIO_REG_DOUTCLEAR, clr_bits);
    }
    if (set_bits != 0u) {
        mmio_write32(AE350_GPIO_BASE + GPIO_REG_DOUTSET, set_bits);
    }
}

uint32_t gpio_read(void)
{
    return mmio_read32(AE350_GPIO_BASE + GPIO_REG_DATAIN);
}
