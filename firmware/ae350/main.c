/*
 * main.c - Bare-metal RV32IMAC HealthCare_System AE350 SoC Controller
 *
 * Responsibilities:
 *   1. Take ownership of STFT+TinyCNN-v2 scheduler (clears SYS_CTRL.AUTO_SCHED_EN)
 *   2. Round-robin EEG/ECG/EMG frame dispatch with DDR3 weight tile prefetch and
 *      hardware CRC32 integrity verification (fail-closed on mismatch)
 *   3. Clinical 5-source fusion + 5-event tie-high voting + logit margin %
 *   4. Atomic OSD HUD mailbox publication (OSD_SUMMARY, OSD_VITALS, OSD_BANNER)
 *   5. 10 Hz byte-exact 133-byte healthcare.telemetry.v1 stream on UART2
 *   6. Non-blocking interactive CLI on onboard USB-UART1
 *   7. Watchdog servicing and Pro Dock LED heartbeat/status indication
 */

#include "app.h"
#include "ae350_periph.h"
#include "apb_regs.h"
#include "cli.h"
#include "coproc.h"
#include "fusion.h"
#include "hal_mmio.h"
#include "telemetry.h"

#include <stddef.h>

/* Shared 4 KB raw waveform staging buffer in DTCM .bss (read from REG_RAW_BUF_WIN) */
static int16_t g_raw_win_buf[COPROC_RAW_LEN];

#ifndef HOST_SIM
/* Freestanding memset/memcpy for GCC -O2 -nostdlib codegen safety */
void *memset(void *dst, int c, size_t n)
{
    uint8_t *p = (uint8_t *)dst;
    size_t i;
    for (i = 0u; i < n; i++) {
        p[i] = (uint8_t)c;
    }
    return dst;
}

void *memcpy(void *dst, const void *src, size_t n)
{
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    size_t i;
    for (i = 0u; i < n; i++) {
        d[i] = s[i];
    }
    return dst;
}
#endif

static uint32_t pack_banner_word(const char *s)
{
    return ((uint32_t)(uint8_t)s[0]) |
           (((uint32_t)(uint8_t)s[1]) << 8) |
           (((uint32_t)(uint8_t)s[2]) << 16) |
           (((uint32_t)(uint8_t)s[3]) << 24);
}

static void format_osd_banner(fw_context_t *ctx)
{
    static const char *const tag_tbl[4] = { "NORM", "ABNR", "CRIT", "ERR!" };
    const char *tag;
    uint8_t pct = ctx->fusion.logit_margin_pct;
    char *b = ctx->osd_banner;
    uint32_t i;

    /* 16-char fixed ASCII banner: "AE350 NORM 100% " or "AE350 FAULT ERR " */
    for (i = 0u; i < 16u; i++) {
        b[i] = ' ';
    }
    b[16] = '\0';

    b[0] = 'A'; b[1] = 'E'; b[2] = '3'; b[3] = '5'; b[4] = '0'; b[5] = ' ';

    if (ctx->health_state == HEALTH_FAULT) {
        b[6] = 'F'; b[7] = 'A'; b[8] = 'U'; b[9] = 'L'; b[10] = 'T';
        b[12] = 'E'; b[13] = 'R'; b[14] = 'R';
        return;
    }
    if ((ctx->health_state == HEALTH_ABSTAIN) || (ctx->fusion.ood_abstain != 0u)) {
        b[6] = 'A'; b[7] = 'B'; b[8] = 'S'; b[9] = 'T';
        b[10] = 'A'; b[11] = 'I'; b[12] = 'N';
        return;
    }
    if (ctx->health_state == HEALTH_STALE) {
        b[6] = 'S'; b[7] = 'T'; b[8] = 'A'; b[9] = 'L'; b[10] = 'E';
        return;
    }
    if (ctx->fusion.decision_valid == 0u) {
        b[6] = 'W'; b[7] = 'A'; b[8] = 'R'; b[9] = 'M'; b[10] = ' ';
        b[11] = (char)('0' + (ctx->fusion.warmup_count % 10u));
        b[12] = '/'; b[13] = '5';
        return;
    }

    tag = tag_tbl[ctx->fusion.final_class & 0x03u];
    b[6] = tag[0]; b[7] = tag[1]; b[8] = tag[2]; b[9] = tag[3];

    if (pct >= 100u) {
        b[11] = '1'; b[12] = '0'; b[13] = '0'; b[14] = '%';
    } else {
        b[11] = ' ';
        b[12] = (pct >= 10u) ? (char)('0' + (pct / 10u)) : ' ';
        b[13] = (char)('0' + (pct % 10u));
        b[14] = '%';
    }
}

void fw_commit_osd(fw_context_t *ctx)
{
    const fusion_state_t *f = &ctx->fusion;
    uint8_t ai_err = (((f->fault_mask & 0x7Fu) != 0u) || (f->invalid_code_fault != 0u)) ? 1u : 0u;
    uint8_t ai_rdy = (ctx->boot_run_enable && ctx->ddr_calib_sys && (ai_err == 0u)) ? 1u : 0u;
    uint8_t disp_eeg = ((f->source_abstain & SRC_BIT_EEG) != 0u) ? CLS_DISPLAY_ABSTAIN : f->eeg_class;
    uint8_t disp_ecg = ((f->source_abstain & SRC_BIT_ECG) != 0u) ? CLS_DISPLAY_ABSTAIN : f->ecg_class;
    uint8_t disp_emg = ((f->source_abstain & SRC_BIT_EMG) != 0u) ? CLS_DISPLAY_ABSTAIN : f->emg_class;
    uint32_t summary;
    uint32_t vitals;

    format_osd_banner(ctx);

    summary = (((uint32_t)(ctx->health_state & 0x0Fu))         << OSD_SUM_HEALTH_SHIFT) |
              (((uint32_t)(f->final_class & 0x03u))            << OSD_SUM_FINAL_CLASS_SHIFT) |
              (((uint32_t)(f->confidence & 0x03u))             << OSD_SUM_CONFIDENCE_SHIFT) |
              (((uint32_t)(f->triggered_sensors & 0x1Fu))      << OSD_SUM_TRIGGERED_SHIFT) |
              (((uint32_t)(f->warmup_count & 0x07u))           << OSD_SUM_WARMUP_SHIFT) |
              ((f->decision_valid != 0u) ? OSD_SUM_DECISION_VALID : 0u) |
              ((ai_rdy != 0u)            ? OSD_SUM_AI_READY       : 0u) |
              ((ai_err != 0u)            ? OSD_SUM_AI_ERROR       : 0u) |
              (((uint32_t)(disp_eeg & 0x07u))                  << OSD_SUM_EEG_CLASS_SHIFT) |
              (((uint32_t)(disp_ecg & 0x07u))                  << OSD_SUM_ECG_CLASS_SHIFT) |
              (((uint32_t)(disp_emg & 0x07u))                  << OSD_SUM_EMG_CLASS_SHIFT);

    vitals  = (((uint32_t)f->spo2_raw)                         << OSD_VIT_SPO2_SHIFT) |
              (((uint32_t)f->temp_raw)                         << OSD_VIT_TEMP_SHIFT) |
              (((uint32_t)(f->source_valid & 0x1Fu))           << OSD_VIT_SRC_VALID_SHIFT) |
              (((uint32_t)(f->source_stale & 0x1Fu))           << OSD_VIT_SRC_STALE_SHIFT) |
              (((uint32_t)(f->source_error & 0x1Fu))           << OSD_VIT_SRC_ERROR_SHIFT) |
              ((ctx->mode_replay != 0u) ? OSD_VIT_MODE_REPLAY : 0u);

    mmio_write32(REG_OSD_SUMMARY,  summary);
    mmio_write32(REG_OSD_VITALS,   vitals);
    mmio_write32(REG_OSD_BANNER_0, pack_banner_word(&ctx->osd_banner[0]));
    mmio_write32(REG_OSD_BANNER_1, pack_banner_word(&ctx->osd_banner[4]));
    mmio_write32(REG_OSD_BANNER_2, pack_banner_word(&ctx->osd_banner[8]));
    mmio_write32(REG_OSD_BANNER_3, pack_banner_word(&ctx->osd_banner[12]));
    mmio_write32(REG_OSD_CTRL,     OSD_CTRL_SW_OVERRIDE | OSD_CTRL_COMMIT);
}

void fw_emit_telemetry(fw_context_t *ctx)
{
    telemetry_snapshot_t snap;
    uint8_t frame[TELEMETRY_FRAME_BYTES];
    const fusion_state_t *f = &ctx->fusion;

    snap.telemetry_sequence          = ctx->telemetry_seq;
    snap.timestamp_ms                = ctx->now_ms;
    snap.cycle_tick                  = ctx->cycle_tick;
    snap.health_state                = ctx->health_state;
    snap.source_valid                = f->source_valid;
    snap.source_stale                = f->source_stale;
    snap.source_error                = f->source_error;
    snap.mode_replay                 = ctx->mode_replay;
    snap.warmup_count                = f->warmup_count;
    snap.decision_valid              = f->decision_valid;
    snap.ddr_calib_sys               = ctx->ddr_calib_sys;
    snap.boot_run_enable             = ctx->boot_run_enable;
    snap.ai_model_ready              = ctx->ai_model_ready;

    snap.eeg_accepted_count          = ctx->ch_accepted[CH_EEG];
    snap.ecg_accepted_count          = ctx->ch_accepted[CH_ECG];
    snap.emg_accepted_count          = ctx->ch_accepted[CH_EMG];
    snap.eeg_drop_count              = ctx->ch_drop[CH_EEG];
    snap.ecg_drop_count              = ctx->ch_drop[CH_ECG];
    snap.emg_drop_count              = ctx->ch_drop[CH_EMG];
    snap.eeg_flush_count             = ctx->ch_flush[CH_EEG];
    snap.ecg_flush_count             = ctx->ch_flush[CH_ECG];
    snap.emg_flush_count             = ctx->ch_flush[CH_EMG];
    snap.eeg_occupancy               = ctx->ch_occ[CH_EEG];
    snap.ecg_occupancy               = ctx->ch_occ[CH_ECG];
    snap.emg_occupancy               = ctx->ch_occ[CH_EMG];
    snap.eeg_high_water              = ctx->ch_hw[CH_EEG];
    snap.ecg_high_water              = ctx->ch_hw[CH_ECG];
    snap.emg_high_water              = ctx->ch_hw[CH_EMG];

    snap.last_result_frame_id        = ctx->last_result_frame_id;
    snap.last_result_epoch           = ctx->last_result_epoch;
    snap.last_result_model_id        = ctx->last_result_model_id;
    snap.last_result_timestamp       = ctx->last_result_ts;
    snap.last_result_channel         = ctx->last_result_ch;
    snap.eeg_class_core              = ((f->source_abstain & SRC_BIT_EEG) != 0u) ? CLS_DISPLAY_ABSTAIN : f->eeg_class;
    snap.ecg_class_core              = ((f->source_abstain & SRC_BIT_ECG) != 0u) ? CLS_DISPLAY_ABSTAIN : f->ecg_class;
    snap.emg_class_core              = ((f->source_abstain & SRC_BIT_EMG) != 0u) ? CLS_DISPLAY_ABSTAIN : f->emg_class;

    snap.spi_protocol_error_count    = ctx->spi_err_cnt;
    snap.uart_protocol_error_count   = ctx->uart_err_cnt;
    snap.vitals_protocol_error_count = ctx->vitals_err_cnt;
    snap.mode_epoch                  = ctx->mode_epoch;
    snap.total_flushed_samples       = ctx->total_flushed;

    snap.final_class                 = f->final_class;
    snap.triggered_sensors           = f->triggered_sensors;
    snap.confidence                  = f->confidence;
    snap.fault_mask                  = f->fault_mask;

    telemetry_build_frame(&snap, frame);
    uart_write(AE350_UART2_BASE, frame, TELEMETRY_FRAME_BYTES);
    ctx->telemetry_seq++;
}

static uint32_t sat_inc32(uint32_t v)
{
    return (v == 0xFFFFFFFFu) ? v : (v + 1u);
}

static void record_all_flushes(fw_context_t *ctx)
{
    uint32_t ch;
    for (ch = 0u; ch < NUM_AI_CHANNELS; ch++) {
        ctx->ch_flush[ch] = sat_inc32(ctx->ch_flush[ch]);
        ctx->prev_q_disc[ch] = 0u;
    }
}

void fw_apply_mode(fw_context_t *ctx, uint8_t sw_override, uint8_t replay_case)
{
    uint32_t ctrl = ctx->sys_ctrl_shadow;
    uint16_t hw_ep;
    ctrl &= ~(SYS_CTRL_SW_MODE_OVERRIDE | SYS_CTRL_REPLAY_CASE_MASK | SYS_CTRL_SOFT_RESET_PULSE);
    if (sw_override != 0u) {
        ctrl |= SYS_CTRL_SW_MODE_OVERRIDE |
                (((uint32_t)(replay_case & 0x3u)) << SYS_CTRL_REPLAY_CASE_SHIFT);
    } else {
        /* Pulse SW_MODE_OVERRIDE with REPLAY_CASE=0 first so RTL resets hw_replay_case
         * to Live (0) even if physical S1 button had previously advanced it. */
        mmio_write32(REG_SYS_CTRL, ctrl | SYS_CTRL_SW_MODE_OVERRIDE);
    }
    ctx->sys_ctrl_shadow = ctrl;
    mmio_write32(REG_SYS_CTRL, ctrl);

    hw_ep = (uint16_t)((mmio_read32(REG_SYS_STATUS) & SYS_STAT_MODE_EPOCH_MASK) >> SYS_STAT_MODE_EPOCH_SHIFT);
    if (hw_ep != ctx->last_hw_epoch) {
        ctx->mode_epoch += (uint32_t)((uint16_t)(hw_ep - ctx->last_hw_epoch));
        ctx->last_hw_epoch = hw_ep;
    } else {
        ctx->mode_epoch++;
    }
    record_all_flushes(ctx);
    fusion_epoch_clear(&ctx->fusion);
    coproc_epoch_clear(&ctx->coproc);
    ctx->sched_state = SCHED_IDLE;
    fw_commit_osd(ctx);
}

void fw_trigger_soft_reset(fw_context_t *ctx)
{
    uint16_t hw_ep;
    mmio_write32(REG_SYS_CTRL, ctx->sys_ctrl_shadow | SYS_CTRL_SOFT_RESET_PULSE);
    mmio_write32(REG_SYS_CTRL, ctx->sys_ctrl_shadow);

    hw_ep = (uint16_t)((mmio_read32(REG_SYS_STATUS) & SYS_STAT_MODE_EPOCH_MASK) >> SYS_STAT_MODE_EPOCH_SHIFT);
    if (hw_ep != ctx->last_hw_epoch) {
        ctx->mode_epoch += (uint32_t)((uint16_t)(hw_ep - ctx->last_hw_epoch));
        ctx->last_hw_epoch = hw_ep;
    } else {
        ctx->mode_epoch++;
    }
    record_all_flushes(ctx);
    ctx->loaded_wgt_ch     = 0xFFu;
    ctx->sched_state       = SCHED_IDLE;
    ctx->fusion.fault_mask = 0u;
    fusion_epoch_clear(&ctx->fusion);
    coproc_epoch_clear(&ctx->coproc);
    fw_commit_osd(ctx);
}

static void unpack_logits(uint32_t l03, uint32_t l45, int8_t out[6])
{
    out[0] = (int8_t)(l03 & 0xFFu);
    out[1] = (int8_t)((l03 >> 8) & 0xFFu);
    out[2] = (int8_t)((l03 >> 16) & 0xFFu);
    out[3] = (int8_t)((l03 >> 24) & 0xFFu);
    out[4] = (int8_t)(l45 & 0xFFu);
    out[5] = (int8_t)((l45 >> 8) & 0xFFu);
}

static void read_accel_fc1(uint8_t out[COPROC_FC1_DIM])
{
    uint32_t i;
    for (i = 0u; i < 12u; i++) {
        uint32_t w = mmio_read32(REG_ACCEL_FC1(i));
        out[(i * 4u) + 0u] = (uint8_t)(w & 0xFFu);
        out[(i * 4u) + 1u] = (uint8_t)((w >> 8) & 0xFFu);
        out[(i * 4u) + 2u] = (uint8_t)((w >> 16) & 0xFFu);
        out[(i * 4u) + 3u] = (uint8_t)((w >> 24) & 0xFFu);
    }
}

static uint8_t read_raw_buf_window(int16_t out[COPROC_RAW_LEN])
{
    uint32_t i;
    uint32_t nz = 0u;
    for (i = 0u; i < COPROC_RAW_LEN; i++) {
        int16_t s = (int16_t)(mmio_read32(REG_RAW_BUF_SAMPLE(i)) & 0xFFFFu);
        out[i] = s;
        if (s != 0) {
            nz++;
        }
    }
    return (nz != 0u) ? 1u : 0u;
}

static void update_leds(fw_context_t *ctx)
{
    uint8_t led = 0u;
    uint8_t fault_any = ((ctx->fusion.fault_mask & 0x7Fu) != 0u) ? 1u : 0u;

    /* Bit0: heartbeat, Bit1: ai_ready, Bit2: decision_valid,
     * Bit3: abnormal/critical alert, Bit4: critical alert, Bit5: fault */
    if (ctx->hb_toggle != 0u) {
        led |= (1u << 0);
    }
    if (ctx->ai_model_ready != 0u) {
        led |= (1u << 1);
    }
    if (ctx->fusion.decision_valid != 0u) {
        led |= (1u << 2);
        if (ctx->fusion.final_class >= SEV_ABNORMAL) {
            led |= (1u << 3);
        }
        if (ctx->fusion.final_class == SEV_CRITICAL) {
            led |= (1u << 4);
        }
    }
    if (fault_any != 0u) {
        led |= (1u << 5);
    }

    mmio_write32(REG_LED_OUT, (uint32_t)(led & 0x3Fu));
    gpio_write_mask(0x3Fu, (uint32_t)(led & 0x3Fu));
}

void fw_init(fw_context_t *ctx)
{
    uint32_t i;
    uint8_t *raw = (uint8_t *)ctx;
    for (i = 0u; i < sizeof(*ctx); i++) {
        raw[i] = 0u;
    }

    fusion_init(&ctx->fusion);
    coproc_init(&ctx->coproc);
    cli_init(&ctx->cli, AE350_UART1_BASE);

    ctx->loaded_wgt_ch = 0xFFu;
    ctx->sched_state   = SCHED_IDLE;

    /* Initialize UART1 (onboard USB-UART CLI) & UART2 (PMOD1 telemetry) @ 115200 8N1 */
    uart_init(AE350_UART1_BASE, AE350_APB_CLK_HZ, 115200u);
    uart_init(AE350_UART2_BASE, AE350_APB_CLK_HZ, 115200u);

    /* Configure GPIO[5:0] as outputs for board LEDs */
    gpio_set_dir(0x3Fu);

    /* Enable watchdog timer and service immediately */
    wdt_init(15u, 7u, 1);

    ctx->build_id = mmio_read32(REG_BUILD_ID);

    /* Take software ownership of scheduler (AUTO_SCHED_EN = 0), UART TX mux, and LEDs */
    ctx->sys_ctrl_shadow = SYS_CTRL_UART_TX_SEL | SYS_CTRL_LED_SW_OVERRIDE;
    mmio_write32(REG_SYS_CTRL, ctx->sys_ctrl_shadow);
    ctx->last_hw_epoch = (uint16_t)((mmio_read32(REG_SYS_STATUS) & SYS_STAT_MODE_EPOCH_MASK) >> SYS_STAT_MODE_EPOCH_SHIFT);
    ctx->mode_epoch    = (uint32_t)ctx->last_hw_epoch;
    update_leds(ctx);

    /* Enable fabric interrupts for accelerator completion & faults */
    mmio_write32(REG_IRQ_EN, IRQ_BIT_ACCEL_DONE | IRQ_BIT_FAULT);
    mmio_write32(REG_IRQ_STAT, 0x1Fu); /* Clear stale W1C flags */

    /* Read expected CRC32s populated by hardware weight_boot_loader */
    ctx->boot_model_crc[CH_EEG] = mmio_read32(REG_BOOT_MODEL_CRC_EEG);
    ctx->boot_model_crc[CH_ECG] = mmio_read32(REG_BOOT_MODEL_CRC_ECG);
    ctx->boot_model_crc[CH_EMG] = mmio_read32(REG_BOOT_MODEL_CRC_EMG);

    ctx->now_ms        = mmio_read32(REG_TICK_MS);
    ctx->last_telem_ms = ctx->now_ms;
    ctx->last_wdt_ms   = ctx->now_ms;
    ctx->last_hb_ms    = ctx->now_ms;
    ctx->cycle_tick    = (uint64_t)ctx->now_ms * 50000ULL;
    ctx->initialized   = 1u;

    fw_commit_osd(ctx);
    uart_puts(AE350_UART1_BASE, "AE350 HealthCare SoC HCV2 ready\r\n");
}

void fw_step(fw_context_t *ctx)
{
    uint32_t sys_stat;
    uint32_t vitals_raw;
    uint32_t proto_err;
    uint32_t qstat[3];
    uint32_t accel_stat;
    uint32_t hw_epoch;
    uint64_t next_tick;
    uint32_t ch;
    int      osd_dirty = 0;

    ctx->now_ms = mmio_read32(REG_TICK_MS);
    next_tick   = (uint64_t)ctx->now_ms * 50000ULL;
    if (next_tick <= ctx->cycle_tick) {
        ctx->cycle_tick++;
    } else {
        ctx->cycle_tick = next_tick;
    }

    /* Periodic WDT service */
    if ((ctx->now_ms - ctx->last_wdt_ms) >= WDT_KICK_PERIOD_MS) {
        wdt_kick();
        ctx->last_wdt_ms = ctx->now_ms;
    }

    /* Poll SYS_STATUS & sync hardware fault / epoch flags */
    sys_stat             = mmio_read32(REG_SYS_STATUS);
    ctx->ddr_calib_sys   = ((sys_stat & SYS_STAT_DDR_CALIB_SYS) != 0u) ? 1u : 0u;
    ctx->boot_run_enable = ((sys_stat & SYS_STAT_BOOT_RUN_ENABLE) != 0u) ? 1u : 0u;
    ctx->mode_replay     = ((sys_stat & SYS_STAT_MODE_REPLAY) != 0u) ? 1u : 0u;

    hw_epoch = (sys_stat & SYS_STAT_MODE_EPOCH_MASK) >> SYS_STAT_MODE_EPOCH_SHIFT;
    if ((uint16_t)hw_epoch != ctx->last_hw_epoch) {
        uint16_t delta = (uint16_t)((uint16_t)hw_epoch - ctx->last_hw_epoch);
        ctx->last_hw_epoch = (uint16_t)hw_epoch;
        ctx->mode_epoch   += (uint32_t)delta;
        record_all_flushes(ctx);
        fusion_epoch_clear(&ctx->fusion);
        coproc_epoch_clear(&ctx->coproc);
        ctx->sched_state = SCHED_IDLE;
        osd_dirty = 1;
    }

    if ((sys_stat & SYS_STAT_DDR_BRIDGE_ERR) != 0u) {
        ctx->fusion.fault_mask |= FAULT_DDR_BRIDGE;
    }
    if ((sys_stat & SYS_STAT_MODEL_INTEGRITY_ERR) != 0u) {
        ctx->fusion.fault_mask |= FAULT_MODEL_INTEGRITY;
    }
    if ((sys_stat & SYS_STAT_SENSOR_OVERFLOW_ERR) != 0u) {
        ctx->fusion.fault_mask |= FAULT_SENSOR_OVERFLOW;
    }
    if ((sys_stat & SYS_STAT_CNN_TIMEOUT_ERR) != 0u) {
        ctx->fusion.fault_mask |= FAULT_CNN_TIMEOUT;
    }
    if ((sys_stat & SYS_STAT_CNN_INVALID_CLASS_ERR) != 0u) {
        ctx->fusion.fault_mask |= FAULT_CNN_INVALID_CLASS;
    }

    /* Refresh boot model CRCs once boot loader finishes */
    if ((ctx->boot_run_enable != 0u) &&
        (ctx->boot_model_crc[CH_EEG] == 0u) &&
        (ctx->boot_model_crc[CH_ECG] == 0u) &&
        (ctx->boot_model_crc[CH_EMG] == 0u)) {
        ctx->boot_model_crc[CH_EEG] = mmio_read32(REG_BOOT_MODEL_CRC_EEG);
        ctx->boot_model_crc[CH_ECG] = mmio_read32(REG_BOOT_MODEL_CRC_ECG);
        ctx->boot_model_crc[CH_EMG] = mmio_read32(REG_BOOT_MODEL_CRC_EMG);
    }

    /* Poll vitals & protocol error counters */
    vitals_raw = mmio_read32(REG_VITALS_RAW);
    if ((vitals_raw & (VITALS_SPO2_VALID | VITALS_TEMP_VALID | VITALS_UPDATED | VITALS_INPUT_INVALID)) != 0u) {
        fusion_update_vitals(
            &ctx->fusion,
            (uint8_t)((vitals_raw >> VITALS_SPO2_SHIFT) & 0xFFu),
            (uint8_t)((vitals_raw >> VITALS_TEMP_SHIFT) & 0xFFu),
            ((vitals_raw & VITALS_SPO2_VALID) != 0u) ? 1u : 0u,
            ((vitals_raw & VITALS_TEMP_VALID) != 0u) ? 1u : 0u,
            ((vitals_raw & VITALS_INPUT_INVALID) != 0u) ? 1u : 0u,
            ctx->now_ms
        );
    }

    proto_err           = mmio_read32(REG_PROTO_ERR_CNT);
    ctx->spi_err_cnt    = (proto_err >> PROTO_ERR_SPI_SHIFT) & 0xFFu;
    ctx->uart_err_cnt   = (proto_err >> PROTO_ERR_UART_SHIFT) & 0xFFu;
    ctx->vitals_err_cnt = (proto_err >> PROTO_ERR_VITALS_SHIFT) & 0xFFu;
    ctx->total_flushed  = (proto_err >> PROTO_ERR_FLUSH_SHIFT) & 0xFFu;

    /* Poll sensor queue statuses */
    for (ch = 0u; ch < NUM_AI_CHANNELS; ch++) {
        uint8_t disc;
        qstat[ch]        = mmio_read32(REG_CH_QUEUE_STAT(ch));
        ctx->ch_occ[ch]  = qstat[ch] & QSTAT_OCCUPANCY_MASK;
        ctx->ch_hw[ch]   = (qstat[ch] & QSTAT_HIGH_WATER_MASK) >> QSTAT_HIGH_WATER_SHIFT;
        ctx->ch_drop[ch] = (qstat[ch] & QSTAT_DROP_SAT_MASK) >> QSTAT_DROP_SAT_SHIFT;
        disc             = ((qstat[ch] & QSTAT_DISCONTINUITY) != 0u) ? 1u : 0u;
        if ((disc != 0u) && (ctx->prev_q_disc[ch] == 0u)) {
            ctx->ch_flush[ch] = sat_inc32(ctx->ch_flush[ch]);
        }
        ctx->prev_q_disc[ch] = disc;
        if ((qstat[ch] & QSTAT_OVERFLOW) != 0u) {
            ctx->fusion.fault_mask |= FAULT_SENSOR_OVERFLOW;
        }
    }

    /* Round-robin STFT + TinyCNN-v2 scheduler */
    accel_stat = mmio_read32(REG_ACCEL_STATUS);

    if (ctx->sched_state == SCHED_IDLE) {
        if ((ctx->boot_run_enable != 0u) &&
            (ctx->ddr_calib_sys != 0u) &&
            ((accel_stat & ACCEL_STAT_BUSY) == 0u)) {
            uint32_t probe;
            for (probe = 0u; probe < NUM_AI_CHANNELS; probe++) {
                uint32_t cand = (ctx->next_rr_ch + probe) % NUM_AI_CHANNELS;
                if ((qstat[cand] & QSTAT_FRAME_READY) != 0u) {
                    ctx->active_ch = (uint8_t)cand;
                    if (ctx->loaded_wgt_ch != (uint8_t)cand) {
                        mmio_write32(
                            REG_ACCEL_CTRL,
                            ((cand & 0x3u) << ACCEL_CTRL_CH_SEL_SHIFT) |
                            ACCEL_CTRL_LOAD_WEIGHT_DDR |
                            ACCEL_CTRL_CRC_RESET
                        );
                        ctx->sched_state = SCHED_WAIT_WGT;
                    } else {
                        mmio_write32(
                            REG_ACCEL_CTRL,
                            ((cand & 0x3u) << ACCEL_CTRL_CH_SEL_SHIFT) |
                            ACCEL_CTRL_START
                        );
                        ctx->sched_state = SCHED_WAIT_INFER;
                    }
                    break;
                }
            }
        }
    } else if (ctx->sched_state == SCHED_WAIT_WGT) {
        if ((accel_stat & ACCEL_STAT_WGT_PREFETCH_ERR) != 0u) {
            ctx->fusion.fault_mask |= FAULT_DDR_BRIDGE;
            ctx->loaded_wgt_ch      = 0xFFu;
            ctx->sched_state        = SCHED_IDLE;
            osd_dirty               = 1;
        } else if (((accel_stat & ACCEL_STAT_WGT_LOADING) == 0u) &&
                   ((accel_stat & ACCEL_STAT_WGT_READY) != 0u)) {
            uint32_t hw_crc = mmio_read32(REG_ACCEL_WGT_CRC32);
            uint32_t exp_crc = ctx->boot_model_crc[ctx->active_ch];
            ctx->last_wgt_crc32 = hw_crc;

            if ((exp_crc != 0u) && (hw_crc != exp_crc)) {
                /* Fail closed: never run CNN on corrupted weight tile */
                ctx->fusion.fault_mask |= FAULT_MODEL_INTEGRITY;
                ctx->loaded_wgt_ch      = 0xFFu;
                ctx->sched_state        = SCHED_IDLE;
                osd_dirty               = 1;
            } else {
                uint32_t ood_words[4];
                ood_envelope_t env;
                ctx->fusion.fault_mask &= (uint8_t)(~FAULT_MODEL_INTEGRITY);
                ctx->loaded_wgt_ch      = ctx->active_ch;

                /* Read CRC-verified 16-byte validation OOD envelope from 0xF800_E7F0..0xE7FC */
                ood_words[0] = mmio_read32(REG_CNN_WGT_OOD_ENV_BASE + 0u);
                ood_words[1] = mmio_read32(REG_CNN_WGT_OOD_ENV_BASE + 4u);
                ood_words[2] = mmio_read32(REG_CNN_WGT_OOD_ENV_BASE + 8u);
                ood_words[3] = mmio_read32(REG_CNN_WGT_OOD_ENV_BASE + 12u);
                (void)fusion_decode_ood_words(ood_words, &env);
                fusion_set_ood_envelope(&ctx->fusion, ctx->active_ch, &env);

                mmio_write32(
                    REG_ACCEL_CTRL,
                    ((((uint32_t)ctx->active_ch) & 0x3u) << ACCEL_CTRL_CH_SEL_SHIFT) |
                    ACCEL_CTRL_START
                );
                ctx->sched_state = SCHED_WAIT_INFER;
            }
        } else if ((accel_stat & (ACCEL_STAT_WGT_LOADING | ACCEL_STAT_BUSY | ACCEL_STAT_WGT_READY)) == 0u) {
            /* Hardware prefetch was cancelled/aborted back to IDLE; recover without deadlock */
            ctx->loaded_wgt_ch = 0xFFu;
            ctx->sched_state   = SCHED_IDLE;
        }
    } else if (ctx->sched_state == SCHED_WAIT_INFER) {
        if ((accel_stat & ACCEL_STAT_TIMEOUT_ERR) != 0u) {
            ctx->fusion.fault_mask |= FAULT_CNN_TIMEOUT;
            ctx->sched_state        = SCHED_IDLE;
            osd_dirty               = 1;
        } else if ((accel_stat & ACCEL_STAT_INVALID_CLASS_ERR) != 0u) {
            ctx->fusion.fault_mask        |= FAULT_CNN_INVALID_CLASS;
            ctx->fusion.invalid_code_fault = 1u;
            ctx->fusion.decision_valid     = 0u;
            ctx->sched_state               = SCHED_IDLE;
            osd_dirty                      = 1;
        } else if ((accel_stat & ACCEL_STAT_WGT_PREFETCH_ERR) != 0u) {
            ctx->fusion.fault_mask |= FAULT_DDR_BRIDGE;
            ctx->loaded_wgt_ch      = 0xFFu;
            ctx->sched_state        = SCHED_IDLE;
            osd_dirty               = 1;
        } else if ((accel_stat & ACCEL_STAT_DONE) != 0u) {
            uint8_t  cls = (uint8_t)((accel_stat & ACCEL_STAT_CLASS_OUT_MASK) >> ACCEL_STAT_CLASS_OUT_SHIFT);
            uint32_t l03 = mmio_read32(REG_ACCEL_LOGITS_0_3);
            uint32_t l45 = mmio_read32(REG_ACCEL_LOGITS_4_5);
            uint32_t sig_e = mmio_read32(REG_ACCEL_SIG_ENERGY);
            uint32_t clip_s = mmio_read32(REG_ACCEL_CLIP_STAT);
            uint32_t finfo = mmio_read32(REG_CH_FRAME_INFO(ctx->active_ch));
            uint16_t raw_mav = (uint16_t)((sig_e & ACCEL_ENERGY_RAW_MAV_MASK) >> ACCEL_ENERGY_RAW_MAV_SHIFT);
            uint16_t ac_q4   = (uint16_t)(sig_e & ACCEL_ENERGY_SPEC_AC_Q4_MASK);
            uint16_t rail_c  = (uint16_t)(clip_s & ACCEL_CLIP_RAIL_CNT_MASK);
            uint8_t  hw_mrg  = (uint8_t)((clip_s & ACCEL_CLIP_MARGIN_MASK) >> ACCEL_CLIP_MARGIN_SHIFT);
            int8_t   hw_logits[6];
            int8_t   eff_logits[6];
            uint8_t  eff_cls = cls;

            ctx->last_cycles    = mmio_read32(REG_ACCEL_CYCLES);
            ctx->last_tile_mode = (uint8_t)(mmio_read32(REG_ACCEL_TILE_MODE) & 0xFFu);
            read_accel_fc1(ctx->last_fc1);
            mmio_write32(REG_IRQ_STAT, IRQ_BIT_ACCEL_DONE);

            unpack_logits(l03, l45, hw_logits);
            {
                uint32_t k;
                for (k = 0u; k < 6u; k++) {
                    eff_logits[k] = hw_logits[k];
                }
            }

            /* Run modality-specific AE350 co-processor on valid HW class (< 6) */
            if (cls < NUM_AI_CLASSES) {
                if (ctx->active_ch == CH_ECG) {
                    uint8_t has_raw = read_raw_buf_window(g_raw_win_buf);
                    if (has_raw != 0u) {
                        eff_cls = coproc_ecg_process(&ctx->coproc.ecg, g_raw_win_buf, 1u, hw_logits, eff_logits);
                        fusion_set_ecg_clinical_flags(&ctx->fusion,
                                                      ctx->coproc.ecg.crit_override,
                                                      ctx->coproc.ecg.sqi_ood);
                    } else {
                        fusion_set_ecg_clinical_flags(&ctx->fusion, 0u, 0u);
                    }
                } else if (ctx->active_ch == CH_EEG) {
                    uint8_t has_raw = read_raw_buf_window(g_raw_win_buf);
                    if (has_raw != 0u) {
                        uint8_t eeg_cls;
                        (void)coproc_eeg_rms_update(&ctx->coproc.eeg, g_raw_win_buf);
                        eeg_cls = coproc_eeg_process(&ctx->coproc.eeg, ctx->last_fc1, hw_logits, eff_logits);
                        if (ctx->coproc.eeg.decoder_mode != EEG_DEC_RAW) {
                            eff_cls = eeg_cls;
                        }
                    }
                } else if (ctx->active_ch == CH_EMG) {
                    uint8_t emg_cls = coproc_emg_process(&ctx->coproc.emg, ctx->last_fc1, hw_logits, eff_logits);
                    if (ctx->coproc.emg.mode != EMG_CAL_OFF) {
                        eff_cls = emg_cls;
                    }
                }
            }

            (void)fusion_record_channel_ex(
                &ctx->fusion,
                ctx->active_ch,
                eff_cls,
                eff_logits,
                raw_mav,
                ac_q4,
                rail_c,
                hw_mrg,
                1u,
                ctx->now_ms
            );
            (void)fusion_commit_event(&ctx->fusion, ctx->now_ms);

            ctx->ch_accepted[ctx->active_ch] = sat_inc32(ctx->ch_accepted[ctx->active_ch]);
            ctx->last_result_ch       = ctx->active_ch;
            ctx->last_result_frame_id = finfo & FINFO_FRAME_ID_MASK;
            ctx->last_result_epoch    = (finfo & FINFO_EPOCH_MASK) >> FINFO_EPOCH_SHIFT;
            ctx->last_result_model_id = (ctx->last_wgt_crc32 != 0u) ?
                                        ctx->last_wgt_crc32 :
                                        ctx->boot_model_crc[ctx->active_ch];
            ctx->last_result_ts       = ctx->now_ms;

            ctx->next_rr_ch  = (uint8_t)((ctx->active_ch + 1u) % NUM_AI_CHANNELS);
            ctx->sched_state = SCHED_IDLE;
            osd_dirty        = 1;
        } else if ((accel_stat & ACCEL_STAT_BUSY) == 0u) {
            /* Hardware aborted transaction (queue discontinuity/flush); advance RR cleanly */
            ctx->next_rr_ch  = (uint8_t)((ctx->active_ch + 1u) % NUM_AI_CHANNELS);
            ctx->sched_state = SCHED_IDLE;
        }
    }

    /* Update live freshness, readiness, and health state */
    fusion_refresh_freshness(&ctx->fusion, ctx->now_ms);
    ctx->ai_model_ready = (ctx->boot_run_enable &&
                           ctx->ddr_calib_sys &&
                           ((ctx->fusion.fault_mask & 0x7Fu) == 0u)) ? 1u : 0u;
    ctx->health_state   = fusion_compute_health_state(
        &ctx->fusion,
        ctx->boot_run_enable,
        ctx->mode_replay,
        ((accel_stat & ACCEL_STAT_BUSY) != 0u) ? 1u : 0u
    );

    if (osd_dirty != 0) {
        fw_commit_osd(ctx);
    }

    /* 500 ms LED heartbeat + live status update */
    if ((ctx->now_ms - ctx->last_hb_ms) >= LED_HB_PERIOD_MS) {
        ctx->hb_toggle  ^= 1u;
        ctx->last_hb_ms  = ctx->now_ms;
        update_leds(ctx);
    } else if (osd_dirty != 0) {
        update_leds(ctx);
    }

    /* 10 Hz healthcare.telemetry.v1 stream on UART2 */
    if ((ctx->telem_started == 0u) || ((ctx->now_ms - ctx->last_telem_ms) >= TELEM_PERIOD_MS)) {
        fw_emit_telemetry(ctx);
        ctx->last_telem_ms = ctx->now_ms;
        ctx->telem_started = 1u;
    }

    /* Non-blocking USB-UART1 interactive CLI */
    cli_poll(&ctx->cli, ctx);
}

#ifndef HOST_SIM
static fw_context_t g_fw_ctx;

int main(void)
{
    fw_init(&g_fw_ctx);
    for (;;) {
        fw_step(&g_fw_ctx);
    }
    return 0;
}
#else
static fw_context_t g_host_ctx;

void fw_host_init(void)
{
    fw_init(&g_host_ctx);
}

void fw_host_step(void)
{
    fw_step(&g_host_ctx);
}

void fw_host_get_metrics(uint32_t out[22])
{
    const fusion_state_t *f = &g_host_ctx.fusion;
    out[0]  = g_host_ctx.build_id;
    out[1]  = g_host_ctx.health_state;
    out[2]  = f->final_class;
    out[3]  = f->confidence;
    out[4]  = f->logit_margin_pct;
    out[5]  = f->decision_valid;
    out[6]  = f->warmup_count;
    out[7]  = f->triggered_sensors;
    out[8]  = f->source_valid;
    out[9]  = f->source_stale;
    out[10] = f->source_error;
    out[11] = f->fault_mask;
    out[12] = f->eeg_class;
    out[13] = f->ecg_class;
    out[14] = f->emg_class;
    out[15] = g_host_ctx.telemetry_seq;
    out[16] = g_host_ctx.loaded_wgt_ch;
    out[17] = g_host_ctx.sched_state;
    out[18] = g_host_ctx.mode_epoch;
    out[19] = g_host_ctx.ch_accepted[0];
    out[20] = g_host_ctx.ch_accepted[1];
    out[21] = g_host_ctx.ch_accepted[2];
}

void fw_host_get_banner(char out[17])
{
    uint32_t i;
    for (i = 0u; i < 17u; i++) {
        out[i] = g_host_ctx.osd_banner[i];
    }
}

void fw_host_get_logits(int8_t out[18])
{
    uint32_t ch, k;
    for (ch = 0u; ch < 3u; ch++) {
        for (k = 0u; k < 6u; k++) {
            out[(ch * 6u) + k] = g_host_ctx.fusion.logits[ch][k];
        }
    }
}

void fw_host_get_fc1(uint8_t out[48])
{
    uint32_t i;
    for (i = 0u; i < COPROC_FC1_DIM; i++) {
        out[i] = g_host_ctx.last_fc1[i];
    }
}

void fw_host_get_coproc_info(uint32_t out[12])
{
    out[0]  = g_host_ctx.coproc.ecg.hr_bpm_x10;
    out[1]  = g_host_ctx.coproc.ecg.n_beats;
    out[2]  = g_host_ctx.coproc.ecg.sqi_x10;
    out[3]  = g_host_ctx.coproc.ecg.sqi_ood;
    out[4]  = g_host_ctx.coproc.ecg.crit_override;
    out[5]  = g_host_ctx.coproc.eeg.last_rms_scale_q12;
    out[6]  = g_host_ctx.coproc.eeg.live_class;
    out[7]  = g_host_ctx.coproc.eeg.hypno_class;
    out[8]  = g_host_ctx.coproc.eeg.hypno_valid;
    out[9]  = g_host_ctx.coproc.emg.mode;
    out[10] = g_host_ctx.coproc.emg.cal_count;
    out[11] = g_host_ctx.coproc.emg.fitted;
}
#endif
