/*
 * ae350_periph.h - Gowin RiscV_AE350_SOC (Andes AE350 / MUG1029) peripheral map
 *
 * Base addresses verified from Gowin libRiscV_AE350_SOC + MUG1029:
 *   DTCM (DDR_HADDR) : 0x0000_0000 (64 KB)
 *   ITCM (ROM_HADDR) : 0x8000_0000 (64 KB)
 *   PLIC             : 0xE400_0000
 *   SMU              : 0xF010_0000
 *   UART1 (ATCUART)  : 0xF020_0000 (onboard BL616 USB-UART CLI: P15/N16)
 *   UART2 (ATCUART)  : 0xF030_0000 (PMOD1 J24 telemetry: B24/H14)
 *   PIT (ATCPIT100)  : 0xF040_0000
 *   WDT (ATCWDT200)  : 0xF050_0000
 *   RTC (ATCRTC100)  : 0xF060_0000
 *   GPIO (ATCGPIO100): 0xF070_0000
 *   EXT APB3 Slave   : 0xF800_0000 .. 0xFBFF_FFFF
 */

#ifndef AE350_PERIPH_H
#define AE350_PERIPH_H

#include <stdint.h>

#define AE350_APB_CLK_HZ        50000000u

/* ---- Memory & Peripheral Base Addresses ---- */
#define AE350_DTCM_BASE         0x00000000u
#define AE350_ITCM_BASE         0x80000000u
#define AE350_ILM_BASE          0xA0000000u
#define AE350_DLM_BASE          0xA0200000u
#define AE350_PLIC_BASE         0xE4000000u
#define AE350_SMU_BASE          0xF0100000u
#define AE350_UART1_BASE        0xF0200000u
#define AE350_UART2_BASE        0xF0300000u
#define AE350_PIT_BASE          0xF0400000u
#define AE350_WDT_BASE          0xF0500000u
#define AE350_RTC_BASE          0xF0600000u
#define AE350_GPIO_BASE         0xF0700000u
#define AE350_APB_EXT_BASE      0xF8000000u

/* ---- ATCUART100 (16C550D-compatible with +0x20 base shift) ---- */
#define UART_REG_IDREV          0x00u
#define UART_REG_CFG            0x10u
#define UART_REG_OSCR           0x14u  /* Oversample control (default 16) */
#define UART_REG_RBR            0x20u  /* DLAB=0 read  */
#define UART_REG_THR            0x20u  /* DLAB=0 write */
#define UART_REG_DLL            0x20u  /* DLAB=1       */
#define UART_REG_IER            0x24u  /* DLAB=0       */
#define UART_REG_DLM            0x24u  /* DLAB=1       */
#define UART_REG_IIR            0x28u  /* read         */
#define UART_REG_FCR            0x28u  /* write        */
#define UART_REG_LCR            0x2Cu
#define UART_REG_MCR            0x30u
#define UART_REG_LSR            0x34u
#define UART_REG_MSR            0x38u

#define UART_LCR_8N1            0x03u
#define UART_LCR_DLAB           0x80u
#define UART_FCR_FIFO_EN        0x01u
#define UART_FCR_RX_RST         0x02u
#define UART_FCR_TX_RST         0x04u
#define UART_LSR_DR             0x01u  /* Receiver data ready */
#define UART_LSR_THRE           0x20u  /* TX holding register empty */
#define UART_LSR_TEMT           0x40u  /* TX empty */

/* ---- ATCGPIO100 ---- */
#define GPIO_REG_IDREV          0x00u
#define GPIO_REG_CFG            0x10u
#define GPIO_REG_DATAIN         0x20u
#define GPIO_REG_DATAOUT        0x24u  /* RO snapshot; write via DOUTSET/DOUTCLEAR */
#define GPIO_REG_CHANNELDIR     0x28u  /* 0=input, 1=output */
#define GPIO_REG_DOUTCLEAR      0x2Cu
#define GPIO_REG_DOUTSET        0x30u

/* ---- ATCWDT200 ---- */
#define WDT_REG_IDREV           0x00u
#define WDT_REG_CTRL            0x10u
#define WDT_REG_RESTART         0x14u
#define WDT_REG_WREN            0x18u
#define WDT_REG_STATUS          0x1Cu

#define WDT_WREN_MAGIC          0x5AA5u
#define WDT_RESTART_MAGIC       0xCAFEu
#define WDT_CTRL_EN             (1u << 0)
#define WDT_CTRL_APBCLK         (1u << 1)
#define WDT_CTRL_INTEN          (1u << 2)
#define WDT_CTRL_RSTEN          (1u << 3)
#define WDT_CTRL_INTTIME_SHIFT  4u
#define WDT_CTRL_RSTTIME_SHIFT  8u

/* ---- ATCPIT100 ---- */
#define PIT_REG_IDREV           0x00u
#define PIT_REG_CFG             0x10u
#define PIT_REG_INTEN           0x14u
#define PIT_REG_INTST           0x18u
#define PIT_REG_CHEN            0x1Cu
#define PIT_REG_CH0_CTRL        0x20u
#define PIT_REG_CH0_RELOAD      0x24u
#define PIT_REG_CH0_COUNTER     0x28u

/* ---- Driver APIs ---- */
void     uart_init(uint32_t base, uint32_t apb_clk_hz, uint32_t baud);
void     uart_putc(uint32_t base, uint8_t ch);
void     uart_write(uint32_t base, const uint8_t *buf, uint32_t len);
void     uart_puts(uint32_t base, const char *str);
int      uart_try_getc(uint32_t base, uint8_t *out_ch);

void     gpio_set_dir(uint32_t dir_mask);
void     gpio_set_bits(uint32_t mask);
void     gpio_clear_bits(uint32_t mask);
void     gpio_write_mask(uint32_t mask, uint32_t value);
uint32_t gpio_read(void);

void     wdt_init(uint32_t int_time_sel, uint32_t rst_time_sel, int use_apb_clk);
void     wdt_kick(void);
void     wdt_disable(void);

#endif /* AE350_PERIPH_H */
