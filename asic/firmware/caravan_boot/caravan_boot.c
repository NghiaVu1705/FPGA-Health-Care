/*
 * SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
 * SPDX-License-Identifier: Apache-2.0
 *
 * caravan_boot.c — Caravan Management RISC-V Bring-Up & Initialization Firmware
 *
 * Executes from external QSPI Flash on the Caravel/Caravan Management RISC-V:
 *   1. Configures mprj_io[5..13, 25..37] matching `asic/rtl/user_defines.v`
 *      while keeping mprj_io[0..4] (JTAG/HKSPI) and mprj_io[5..6] (Management
 *      UART) strictly owned by Management SoC (zero boot contention).
 *   2. Triggers `reg_mprj_xfer = 1` serial GPIO configuration chain load and
 *      waits for completion.
 *   3. Enables the user-project Wishbone bus (`reg_wb_enable = 1`) and
 *      configures Logic Analyzer defaults (Wishbone hang timeout + AI ready).
 *   4. Verifies `CHIP_ID` ("HCS1") and `ANALOG_ID` ("ANA1"), then runs
 *      hardware March-C- + Checkerboard SRAM BIST over the scratch SRAM.
 *   5. Verifies mid-code analog trims (`0x888`) and executes safe analog
 *      startup sequencing:
 *        wait POR_OK == 1 -> BIAS_EN = 1 -> wait BGR_OK == 1 ->
 *        LDO_EN = 1 -> AFE_EN = 1 -> ADC_EN = 1
 *      preventing the unsequenced closed-loop high-current startup latch.
 *   6. Acquires back-to-back SAR ADC conversions (using hardware auto-rearm)
 *      and provides a non-blocking Wishbone fault / `user_irq[2]` handler.
 *
 * NOTE: Pre-silicon bring-up firmware; prototype/bench/phantom use ONLY.
 */

#include "caravan_regs.h"

#define HC_POLL_TIMEOUT_CYCLES  100000u

/* Optional host/testbench hook for recording boot diagnostics */
typedef struct {
    int32_t  status;
    uint32_t chip_id;
    uint32_t analog_id;
    uint32_t trim_reset;
    uint32_t bist_status;
    uint32_t wb_err_status;
    uint32_t wb_err_addr;
    uint16_t sar_samples[2];
} hc_boot_report_t;

/* -------------------------------------------------------------------------- */
/* Step 1: Configure Caravan GPIO ownership & load serial shift chain         */
/* -------------------------------------------------------------------------- */
void hc_caravan_configure_gpios(void)
{
    /* Preserve Management UART on mprj_io[5..6] for bring-up console.
     * Note: mprj_io[0..4] remain Management JTAG + HKSPI (never overwritten). */
    reg_mprj_io_5  = GPIO_MODE_MGMT_STD_INPUT_NOPULL;
    reg_mprj_io_6  = GPIO_MODE_MGMT_STD_OUTPUT;

    /* Sensor SPI Master (ADS1299-4 / ADS131M04) & External DRDY */
    reg_mprj_io_7  = GPIO_MODE_USER_STD_OUTPUT;
    reg_mprj_io_8  = GPIO_MODE_USER_STD_OUTPUT;
    reg_mprj_io_9  = GPIO_MODE_USER_STD_INPUT_NOPULL;
    reg_mprj_io_10 = GPIO_MODE_USER_STD_OUTPUT;
    reg_mprj_io_11 = GPIO_MODE_USER_STD_OUTPUT;
    reg_mprj_io_12 = GPIO_MODE_USER_STD_OUTPUT;
    reg_mprj_io_13 = GPIO_MODE_USER_STD_INPUT_NOPULL;

    /* mprj_io[14..24] are Caravan bare analog pads io_analog[0..10] */

    /* Independent 4-line SPI TFT Display (ASIC-only) */
    reg_mprj_io_25 = GPIO_MODE_USER_STD_OUTPUT;
    reg_mprj_io_26 = GPIO_MODE_USER_STD_OUTPUT;
    reg_mprj_io_27 = GPIO_MODE_USER_STD_OUTPUT;
    reg_mprj_io_28 = GPIO_MODE_USER_STD_OUTPUT;
    reg_mprj_io_29 = GPIO_MODE_USER_STD_OUTPUT;
    reg_mprj_io_30 = GPIO_MODE_USER_STD_OUTPUT;

    /* Open-drain I2C Master (out=0, oeb=~oe; requires external pull-ups) */
    reg_mprj_io_31 = GPIO_MODE_USER_STD_BIDIRECTIONAL;
    reg_mprj_io_32 = GPIO_MODE_USER_STD_BIDIRECTIONAL;

    /* UART Waveform Streamer 8N1 TX */
    reg_mprj_io_33 = GPIO_MODE_USER_STD_OUTPUT;

    /* Sensor presence, ext WDT kick, ext reset, and combined diag IRQ out */
    reg_mprj_io_34 = GPIO_MODE_USER_STD_INPUT_NOPULL;
    reg_mprj_io_35 = GPIO_MODE_USER_STD_INPUT_PULLDOWN;
    reg_mprj_io_36 = GPIO_MODE_USER_STD_INPUT_PULLDOWN;
    reg_mprj_io_37 = GPIO_MODE_USER_STD_OUTPUT;

    /* Shift configuration bits into padframe shift registers */
    reg_mprj_xfer = 1u;
    while ((reg_mprj_xfer & 1u) != 0u) {
        /* Wait for Caravan housekeeping serial loader to complete */
    }
}

/* -------------------------------------------------------------------------- */
/* Step 2: Wishbone Bus Error / `user_irq[2]` Service Routine                 */
/* -------------------------------------------------------------------------- */
uint32_t hc_handle_wb_error_irq(uint32_t *out_err_addr)
{
    uint32_t err_st = hc_mmio_read32(HC_REG_WB_ERR_STATUS);
    if (out_err_addr != (uint32_t *)0) {
        *out_err_addr = hc_mmio_read32(HC_REG_WB_ERR_ADDR);
    }
    if ((err_st & (HC_WB_ERR_STICKY_BIT | HC_WB_TOUT_STICKY_BIT)) != 0u) {
        /* W1C clear sticky error/timeout flags so user_irq[2] deasserts */
        hc_mmio_write32(HC_REG_WB_ERR_STATUS,
                        HC_WB_ERR_STICKY_BIT | HC_WB_TOUT_STICKY_BIT);
    }
    return err_st;
}

/* -------------------------------------------------------------------------- */
/* Step 3: Run Scratch SRAM BIST (March-C- + Checkerboard)                    */
/* -------------------------------------------------------------------------- */
int32_t hc_run_sram_bist(uint16_t end_word_addr, uint32_t *out_bist_status)
{
    uint32_t ctrl = ((uint32_t)end_word_addr << 16)
                  | HC_BIST_STOP_ON_ERR
                  | HC_BIST_MODE_BOTH
                  | HC_BIST_START_BIT;
    uint32_t st = 0u;
    uint32_t guard;

    hc_mmio_write32(HC_REG_BIST_CTRL, ctrl);
    for (guard = 0u; guard < HC_POLL_TIMEOUT_CYCLES; ++guard) {
        st = hc_mmio_read32(HC_REG_BIST_STATUS);
        if ((st & HC_BIST_DONE_BIT) != 0u) {
            break;
        }
    }
    if (out_bist_status != (uint32_t *)0) {
        *out_bist_status = st;
    }
    if (((st & HC_BIST_DONE_BIT) == 0u) ||
        ((st & HC_BIST_PASS_BIT) == 0u) ||
        ((st & HC_BIST_FAIL_BIT) != 0u)) {
        return HC_BOOT_ERR_BIST;
    }
    return HC_BOOT_OK;
}

/* -------------------------------------------------------------------------- */
/* Step 4: Safe Analog Startup Sequencing & Back-to-Back SAR Readout          */
/* -------------------------------------------------------------------------- */
int32_t hc_analog_safe_startup_and_sar(uint16_t out_samples[2],
                                       uint32_t *out_trim_reset)
{
    uint32_t guard;
    uint32_t st;
    uint32_t i;

    /* Confirm mid-code trim defaults (bias=8, bgr=8, ldo=8) */
    uint32_t trim = hc_mmio_read32(HC_REG_ANALOG_TRIM);
    if (out_trim_reset != (uint32_t *)0) {
        *out_trim_reset = trim;
    }
    if ((trim & 0x0FFFu) != HC_ANA_TRIM_MIDCODE) {
        hc_mmio_write32(HC_REG_ANALOG_TRIM, HC_ANA_TRIM_MIDCODE);
    }

    /* 4a. Wait for analog POR_OK == 1 before enabling BiasGen */
    for (guard = 0u; guard < HC_POLL_TIMEOUT_CYCLES; ++guard) {
        st = hc_mmio_read32(HC_REG_ANALOG_STATUS);
        if ((st & HC_ANA_POR_OK_BIT) != 0u) {
            break;
        }
    }
    if ((st & HC_ANA_POR_OK_BIT) == 0u) {
        return HC_BOOT_ERR_POR_TIMEOUT;
    }

    /* 4b. Enable BIAS_EN first (supplies IBIAS_BGR to bandgap) */
    hc_mmio_write32(HC_REG_AFE_CTRL, HC_AFE_BIAS_EN_BIT);

    /* 4c. Wait for windowed BGR_OK == 1 (0.95 V <= Vbg <= 1.40 V) */
    for (guard = 0u; guard < HC_POLL_TIMEOUT_CYCLES; ++guard) {
        st = hc_mmio_read32(HC_REG_ANALOG_STATUS);
        if ((st & HC_ANA_BGR_OK_BIT) != 0u) {
            break;
        }
    }
    if ((st & HC_ANA_BGR_OK_BIT) == 0u) {
        return HC_BOOT_ERR_BGR_TIMEOUT;
    }

    /* 4d. Enable LDO_EN, then AFE_EN + RLD_EN (40 dB ECG default) */
    hc_mmio_write32(HC_REG_AFE_CTRL, HC_AFE_BIAS_EN_BIT | HC_AFE_LDO_EN_BIT);
    hc_mmio_write32(HC_REG_AFE_CTRL,
                    HC_AFE_BIAS_EN_BIT | HC_AFE_LDO_EN_BIT |
                    HC_AFE_RLD_EN_BIT  | HC_AFE_EN_BIT);

    /* Clear any power-up fault stickies before starting SAR conversions */
    hc_mmio_write32(HC_REG_ANALOG_STATUS, HC_ANA_STICKY_ALL_W1C);

    /* 4e. Enable SAR ADC (clk_div=4 -> ~3.125 MHz @ 25 MHz) and capture
     *     two back-to-back samples; analog_ctrl_if hardware auto-rearm
     *     pulses adc_en_o low (160 ns) + settle (160 ns) between samples. */
    hc_mmio_write32(HC_REG_ADC_CTRL,
                    HC_ADC_CLK_DIV(4u) | HC_ADC_IRQ_EN_BIT | HC_ADC_EN_BIT);

    for (i = 0u; i < 2u; ++i) {
        uint32_t adc_word = 0u;
        hc_mmio_write32(HC_REG_ADC_CTRL,
                        HC_ADC_CLK_DIV(4u) | HC_ADC_IRQ_EN_BIT |
                        HC_ADC_START_BIT | HC_ADC_EN_BIT);
        for (guard = 0u; guard < HC_POLL_TIMEOUT_CYCLES; ++guard) {
            adc_word = hc_mmio_read32(HC_REG_ADC_DATA);
            if ((adc_word & HC_ADC_VALID_BIT) != 0u) {
                break;
            }
        }
        if ((adc_word & HC_ADC_VALID_BIT) == 0u) {
            return HC_BOOT_ERR_SAR_TIMEOUT;
        }
        out_samples[i] = (uint16_t)(adc_word & HC_ADC_DATA_MASK);
    }

    return HC_BOOT_OK;
}

/* -------------------------------------------------------------------------- */
/* Full Caravan Bring-Up Sequence                                             */
/* -------------------------------------------------------------------------- */
int32_t hc_caravan_boot_sequence(hc_boot_report_t *rep)
{
    int32_t rc;
    uint32_t probe_unmapped;

    /* 1. Hand over user GPIOs while keeping mprj_io[0..6] management-owned */
    hc_caravan_configure_gpios();

    /* 2. Enable user Wishbone slave window (0x3000_0000) */
    reg_wb_enable = 1u;

    /* Configure LA[31:0] inputs: cfg_wb_timeout=32 (bits [31:25]), ai_ready=1 ([21]) */
    reg_la0_oenb = 0x00000000u;
    reg_la0_iena = 0xFFFFFFFFu;
    reg_la0_data = (32u << 25) | (1u << 21);

    /* Ensure user HKSPI takeover remains disabled (mprj_io[0..6] stay Hi-Z from user) */
    hc_mmio_write32(HC_REG_CARAVAN_PINMUX, 0u);

    /* 3. Verify CHIP_ID and ANALOG_ID */
    rep->chip_id = hc_mmio_read32(HC_REG_CHIP_ID);
    if (rep->chip_id != HC_CHIP_ID_EXPECTED) {
        rep->status = HC_BOOT_ERR_CHIP_ID;
        return rep->status;
    }

    rep->analog_id = hc_mmio_read32(HC_REG_ANALOG_ID);
    if (rep->analog_id != HC_ANALOG_ID_EXPECTED) {
        rep->status = HC_BOOT_ERR_ANALOG_ID;
        return rep->status;
    }

    /* 4. Self-test Wishbone non-hang error handling on unmapped Slot 7:
     *    ACK_ON_ERR=1 guarantees single-cycle ACK with 0xDEAD_BEEF and
     *    asserts sticky WB_ERR_STATUS + user_irq[2], cleared via W1C. */
    probe_unmapped = hc_mmio_read32(HC_SLOT_UNMAPPED);
    rep->wb_err_status = hc_handle_wb_error_irq(&rep->wb_err_addr);
    if ((probe_unmapped != HC_WB_ERR_RDATA) ||
        ((rep->wb_err_status & HC_WB_ERR_STICKY_BIT) == 0u)) {
        rep->status = HC_BOOT_ERR_WB_IRQ;
        return rep->status;
    }

    /* 5. Run SRAM BIST over full 512 x 32-bit scratch SRAM (2 KiB) */
    rc = hc_run_sram_bist(511u, &rep->bist_status);
    if (rc != HC_BOOT_OK) {
        rep->status = rc;
        return rc;
    }

    /* 6. Safe Analog startup & 2x back-to-back SAR readout */
    rc = hc_analog_safe_startup_and_sar(rep->sar_samples, &rep->trim_reset);
    rep->status = rc;
    return rc;
}

#ifndef HC_CARAVAN_BOOT_LIB_ONLY
int main(void)
{
    hc_boot_report_t report;
    (void)hc_caravan_boot_sequence(&report);

    /* Enable user_irq[2:0] in management SoC and service Wishbone errors */
    reg_user_irq_enable = 0x7u;
    for (;;) {
        if ((reg_user_irq_pending & (1u << 2)) != 0u) {
            (void)hc_handle_wb_error_irq((uint32_t *)0);
        }
    }
    return 0;
}
#endif
