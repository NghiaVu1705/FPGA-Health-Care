/*
 * SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * caravan_regs.h — Register Map & Caravan Management SoC Definitions
 *
 * Supports BOTH:
 *   1. Official Caravel/Caravan DV build (`-DUSE_CARAVEL_DEFS` includes `defs.h`)
 *   2. Standalone host/RISC-V syntax/unit compilation without external SDK
 *
 * Pre-Silicon Notice:
 *   Targets SKY130A Caravan `user_analog_project_wrapper` (Non-AI Wave 3).
 *   On-chip AFE+SAR is a bench/phantom test channel; clinical biopotential
 *   acquisition uses external ADS1299-4 / ADS131M04 over Sensor SPI (Slot 2).
 */

#ifndef HEALTHCARE_CARAVAN_REGS_H
#define HEALTHCARE_CARAVAN_REGS_H

#include <stdint.h>

#ifdef USE_CARAVEL_DEFS
#include <defs.h>
#else
/* Official Caravel/Caravan Management SoC MMIO addresses (caravel_mgmt_soc_litex) */
#define reg_wb_enable   (*(volatile uint32_t *)0x25000000u)
#define reg_mprj_xfer   (*(volatile uint32_t *)0x26000000u)
#define reg_mprj_io_5   (*(volatile uint32_t *)0x26000038u)
#define reg_mprj_io_6   (*(volatile uint32_t *)0x2600003Cu)
#define reg_mprj_io_7   (*(volatile uint32_t *)0x26000040u)
#define reg_mprj_io_8   (*(volatile uint32_t *)0x26000044u)
#define reg_mprj_io_9   (*(volatile uint32_t *)0x26000048u)
#define reg_mprj_io_10  (*(volatile uint32_t *)0x2600004Cu)
#define reg_mprj_io_11  (*(volatile uint32_t *)0x26000050u)
#define reg_mprj_io_12  (*(volatile uint32_t *)0x26000054u)
#define reg_mprj_io_13  (*(volatile uint32_t *)0x26000058u)
#define reg_mprj_io_25  (*(volatile uint32_t *)0x26000088u)
#define reg_mprj_io_26  (*(volatile uint32_t *)0x2600008Cu)
#define reg_mprj_io_27  (*(volatile uint32_t *)0x26000090u)
#define reg_mprj_io_28  (*(volatile uint32_t *)0x26000094u)
#define reg_mprj_io_29  (*(volatile uint32_t *)0x26000098u)
#define reg_mprj_io_30  (*(volatile uint32_t *)0x2600009Cu)
#define reg_mprj_io_31  (*(volatile uint32_t *)0x260000A0u)
#define reg_mprj_io_32  (*(volatile uint32_t *)0x260000A4u)
#define reg_mprj_io_33  (*(volatile uint32_t *)0x260000A8u)
#define reg_mprj_io_34  (*(volatile uint32_t *)0x260000ACu)
#define reg_mprj_io_35  (*(volatile uint32_t *)0x260000B0u)
#define reg_mprj_io_36  (*(volatile uint32_t *)0x260000B4u)
#define reg_mprj_io_37  (*(volatile uint32_t *)0x260000B8u)

#define reg_la0_oenb    (*(volatile uint32_t *)0x25000010u)
#define reg_la0_iena    (*(volatile uint32_t *)0x25000020u)
#define reg_la0_data    (*(volatile uint32_t *)0x25000000u)
#define reg_la0_data_in (*(volatile uint32_t *)0x25000000u)

#define reg_user_irq_enable (*(volatile uint32_t *)0x2F000000u)
#define reg_user_irq_pending (*(volatile uint32_t *)0x2F000004u)

/* GPIO modes matching asic/rtl/user_defines.v */
#define GPIO_MODE_MGMT_STD_INPUT_NOPULL   0x0403u
#define GPIO_MODE_MGMT_STD_OUTPUT         0x1809u
#define GPIO_MODE_USER_STD_INPUT_NOPULL   0x0402u
#define GPIO_MODE_USER_STD_INPUT_PULLDOWN 0x0C00u
#define GPIO_MODE_USER_STD_INPUT_PULLUP   0x0800u
#define GPIO_MODE_USER_STD_OUTPUT         0x1808u
#define GPIO_MODE_USER_STD_BIDIRECTIONAL  0x1800u
#endif /* USE_CARAVEL_DEFS */

/* ========================================================================== */
/* User Project Wishbone Slave Base Addresses (`user_analog_project_wrapper`) */
/* ========================================================================== */
#define HC_WB_BASE          0x30000000u
#define HC_SLOT_BOOT        (HC_WB_BASE + 0x0000u) /* Slot 0: asic_boot_diag_ctrl + top glue CSRs */
#define HC_SLOT_WDT         (HC_WB_BASE + 0x0100u) /* Slot 1: watchdog_timer                      */
#define HC_SLOT_SPI         (HC_WB_BASE + 0x0200u) /* Slot 2: spi_master (ADS1299 / ADS131M04)    */
#define HC_SLOT_I2C         (HC_WB_BASE + 0x0300u) /* Slot 3: i2c_master (PPG/SpO2 + TMP117)      */
#define HC_SLOT_ACQ         (HC_WB_BASE + 0x0400u) /* Slot 4: sensor_acq_ctrl                     */
#define HC_SLOT_TFT         (HC_WB_BASE + 0x0500u) /* Slot 5: spi_tft_ctrl APB adapter            */
#define HC_SLOT_UART        (HC_WB_BASE + 0x0600u) /* Slot 6: uart_waveform_streamer              */
#define HC_SLOT_UNMAPPED    (HC_WB_BASE + 0x0700u) /* Slot 7: intentionally unmapped (ERR_RDATA)  */
#define HC_SLOT_ANALOG      (HC_WB_BASE + 0x0800u) /* Slot 8: analog_ctrl_if                      */
#define HC_SRAM_BASE        (HC_WB_BASE + 0x1000u) /* Scratch / BIST SRAM window                  */
#define HC_AI_KEEPOUT_BASE  (HC_WB_BASE + 0x10000u)/* Reserved AI BioTF-MinGRU window             */

/* Slot 0: asic_boot_diag_ctrl & Caravan Top Glue CSRs */
#define HC_REG_CHIP_ID          (HC_SLOT_BOOT + 0x00u)
#define HC_REG_REV_ID           (HC_SLOT_BOOT + 0x04u)
#define HC_REG_CAPABILITY       (HC_SLOT_BOOT + 0x08u)
#define HC_REG_BOOT_CTRL        (HC_SLOT_BOOT + 0x0Cu)
#define HC_REG_BOOT_STATUS      (HC_SLOT_BOOT + 0x10u)
#define HC_REG_RST_CAUSE        (HC_SLOT_BOOT + 0x20u)
#define HC_REG_BIST_CTRL        (HC_SLOT_BOOT + 0x24u)
#define HC_REG_BIST_STATUS      (HC_SLOT_BOOT + 0x28u)
#define HC_REG_BIST_FAIL_ADDR   (HC_SLOT_BOOT + 0x2Cu)
#define HC_REG_DFT_CTRL         (HC_SLOT_BOOT + 0x38u)
#define HC_REG_WB_ERR_STATUS    (HC_SLOT_BOOT + 0x50u) /* Sticky WB err/timeout + count (W1C) */
#define HC_REG_WB_ERR_ADDR      (HC_SLOT_BOOT + 0x54u) /* Last failing WB offset [16:0]       */
#define HC_REG_CARAVAN_PINMUX   (HC_SLOT_BOOT + 0x58u) /* [0]=user_hkspi_en (reset 0 = safe)  */

#define HC_CHIP_ID_EXPECTED     0x48435331u /* "HCS1" */
#define HC_ANALOG_ID_EXPECTED   0x414E4131u /* "ANA1" */
#define HC_WB_ERR_RDATA         0xDEADBEEFu

/* WB_ERR_STATUS (0x50) bitfields */
#define HC_WB_ERR_STICKY_BIT    (1u << 0)
#define HC_WB_TOUT_STICKY_BIT   (1u << 1)
#define HC_WB_ERR_CNT_CLR_BIT   (1u << 7)

/* BIST_CTRL (0x24) / BIST_STATUS (0x28) bitfields */
#define HC_BIST_START_BIT       (1u << 0)
#define HC_BIST_MODE_MARCH_C    (0u << 1)
#define HC_BIST_MODE_CHKB       (1u << 1)
#define HC_BIST_MODE_BOTH       (2u << 1)
#define HC_BIST_STOP_ON_ERR     (1u << 3)
#define HC_BIST_ACTIVE_BIT      (1u << 0)
#define HC_BIST_DONE_BIT        (1u << 1)
#define HC_BIST_PASS_BIT        (1u << 2)
#define HC_BIST_FAIL_BIT        (1u << 3)

/* Slot 8: analog_ctrl_if CSRs */
#define HC_REG_AFE_CTRL         (HC_SLOT_ANALOG + 0x00u)
#define HC_REG_ADC_CTRL         (HC_SLOT_ANALOG + 0x04u)
#define HC_REG_ADC_DATA         (HC_SLOT_ANALOG + 0x08u)
#define HC_REG_ANALOG_STATUS    (HC_SLOT_ANALOG + 0x0Cu)
#define HC_REG_ANALOG_TRIM      (HC_SLOT_ANALOG + 0x10u)
#define HC_REG_ANALOG_ID        (HC_SLOT_ANALOG + 0x14u)

/* AFE_CTRL (0x00) bitfields */
#define HC_AFE_EN_BIT           (1u << 0)
#define HC_AFE_PGA_60DB_BIT     (1u << 1)
#define HC_AFE_RLD_EN_BIT       (1u << 2)
#define HC_AFE_BYPASS_BIT       (1u << 3)
#define HC_AFE_LDO_EN_BIT       (1u << 6)
#define HC_AFE_BIAS_EN_BIT      (1u << 7)
#define HC_AFE_ADC_TO_ACQ_BIT   (1u << 12)

/* ADC_CTRL (0x04) bitfields */
#define HC_ADC_EN_BIT           (1u << 0)
#define HC_ADC_START_BIT        (1u << 1)
#define HC_ADC_CONT_BIT         (1u << 2)
#define HC_ADC_IRQ_EN_BIT       (1u << 3)
#define HC_ADC_FAULT_IRQ_EN_BIT (1u << 4)
#define HC_ADC_CLK_DIV(d)       (((uint32_t)(d) & 0xFFu) << 8)
#define HC_ADC_CONV_GAP(g)      (((uint32_t)(g) & 0xFFu) << 16)

/* ADC_DATA (0x08) bitfields */
#define HC_ADC_DATA_MASK        0x0FFFu
#define HC_ADC_VALID_BIT        (1u << 12)
#define HC_ADC_EOC_SYNC_BIT     (1u << 13)
#define HC_ADC_BUSY_BIT         (1u << 14)
#define HC_ADC_OVERRUN_BIT      (1u << 15)

/* ANALOG_STATUS (0x0C) bitfields */
#define HC_ANA_CLIP_LIVE_BIT    (1u << 0)
#define HC_ANA_LOFF_LIVE_BIT    (1u << 1)
#define HC_ANA_POR_OK_BIT       (1u << 2)
#define HC_ANA_BGR_OK_BIT       (1u << 3)
#define HC_ANA_STICKY_ALL_W1C   0x000000F0u
#define HC_ANA_TRIM_MIDCODE     0x00000888u /* bias=8, bgr=8, ldo=8 */

/* Boot result codes */
#define HC_BOOT_OK              0
#define HC_BOOT_ERR_CHIP_ID     -1
#define HC_BOOT_ERR_ANALOG_ID   -2
#define HC_BOOT_ERR_BIST        -3
#define HC_BOOT_ERR_POR_TIMEOUT -4
#define HC_BOOT_ERR_BGR_TIMEOUT -5
#define HC_BOOT_ERR_SAR_TIMEOUT -6
#define HC_BOOT_ERR_WB_IRQ      -7

static inline void hc_mmio_write32(uint32_t addr, uint32_t val)
{
    *(volatile uint32_t *)(uintptr_t)addr = val;
}

static inline uint32_t hc_mmio_read32(uint32_t addr)
{
    return *(volatile uint32_t *)(uintptr_t)addr;
}

#endif /* HEALTHCARE_CARAVAN_REGS_H */
