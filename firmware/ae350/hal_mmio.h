/*
 * hal_mmio.h - Dual-target MMIO abstraction for RV32 silicon and HOST_SIM co-sim
 *
 * On RV32 target: compiles to direct volatile 32-bit loads/stores.
 * With -DHOST_SIM: routes every MMIO access through registered C callbacks so
 * pytest / cocotb can drive the exact same firmware against mock or RTL APB3.
 */

#ifndef HAL_MMIO_H
#define HAL_MMIO_H

#include <stdint.h>

#ifdef HOST_SIM

typedef uint32_t (*hal_mmio_read32_fn)(uint32_t addr, void *user_ctx);
typedef void     (*hal_mmio_write32_fn)(uint32_t addr, uint32_t val, void *user_ctx);

void     hal_set_mmio_hooks(hal_mmio_read32_fn rd, hal_mmio_write32_fn wr, void *user_ctx);
uint32_t mmio_read32(uint32_t addr);
void     mmio_write32(uint32_t addr, uint32_t val);

#else

static inline uint32_t mmio_read32(uint32_t addr)
{
    return *(volatile uint32_t *)(uintptr_t)addr;
}

static inline void mmio_write32(uint32_t addr, uint32_t val)
{
    *(volatile uint32_t *)(uintptr_t)addr = val;
}

#endif /* HOST_SIM */

#endif /* HAL_MMIO_H */
