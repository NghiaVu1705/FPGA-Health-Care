/*
 * hal_mmio_host.c - Host simulation MMIO callback dispatch (-DHOST_SIM)
 */

#ifdef HOST_SIM

#include "hal_mmio.h"
#include <stddef.h>

static hal_mmio_read32_fn  g_rd_fn  = NULL;
static hal_mmio_write32_fn g_wr_fn  = NULL;
static void               *g_ctx    = NULL;

void hal_set_mmio_hooks(hal_mmio_read32_fn rd, hal_mmio_write32_fn wr, void *user_ctx)
{
    g_rd_fn = rd;
    g_wr_fn = wr;
    g_ctx   = user_ctx;
}

uint32_t mmio_read32(uint32_t addr)
{
    if (g_rd_fn != NULL) {
        return g_rd_fn(addr, g_ctx);
    }
    return 0u;
}

void mmio_write32(uint32_t addr, uint32_t val)
{
    if (g_wr_fn != NULL) {
        g_wr_fn(addr, val, g_ctx);
    }
}

#endif /* HOST_SIM */
