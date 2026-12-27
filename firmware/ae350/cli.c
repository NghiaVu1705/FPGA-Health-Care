/*
 * cli.c - Non-blocking USB-UART1 debug & clinical control CLI (zero libc)
 */

#include "cli.h"
#include "ae350_periph.h"
#include "apb_regs.h"

static int str_eq(const char *a, const char *b)
{
    while ((*a != '\0') && (*b != '\0')) {
        if (*a != *b) {
            return 0;
        }
        a++;
        b++;
    }
    return (*a == '\0') && (*b == '\0');
}

static void cli_puts(const cli_state_t *cli, const char *s)
{
    uart_puts(cli->uart_base, s);
}

static void cli_put_u32(const cli_state_t *cli, uint32_t v)
{
    char buf[12];
    uint32_t idx = 0u;
    if (v == 0u) {
        uart_putc(cli->uart_base, (uint8_t)'0');
        return;
    }
    while ((v > 0u) && (idx < sizeof(buf))) {
        buf[idx++] = (char)('0' + (v % 10u));
        v /= 10u;
    }
    while (idx > 0u) {
        idx--;
        uart_putc(cli->uart_base, (uint8_t)buf[idx]);
    }
}

static void cli_put_i32(const cli_state_t *cli, int32_t v)
{
    if (v < 0) {
        uart_putc(cli->uart_base, (uint8_t)'-');
        cli_put_u32(cli, 0u - (uint32_t)v);
    } else {
        cli_put_u32(cli, (uint32_t)v);
    }
}

static void cli_put_hex32(const cli_state_t *cli, uint32_t v)
{
    static const char hex[] = "0123456789ABCDEF";
    int32_t shift;
    cli_puts(cli, "0x");
    for (shift = 28; shift >= 0; shift -= 4) {
        uart_putc(cli->uart_base, (uint8_t)hex[(v >> (uint32_t)shift) & 0xFu]);
    }
}

static void cli_put_hex8(const cli_state_t *cli, uint8_t v)
{
    static const char hex[] = "0123456789ABCDEF";
    cli_puts(cli, "0x");
    uart_putc(cli->uart_base, (uint8_t)hex[(v >> 4) & 0xFu]);
    uart_putc(cli->uart_base, (uint8_t)hex[v & 0xFu]);
}

static void cmd_help(const cli_state_t *cli)
{
    cli_puts(cli,
        "Commands:\r\n"
        "  help                   - list commands\r\n"
        "  status                 - clinical state, masks, vitals, counters\r\n"
        "  logits                 - latest 6 INT8 logits for EEG/ECG/EMG\r\n"
        "  crc                    - boot model CRCs & last hardware tile CRC\r\n"
        "  mode live|norm|abn|crit- select acquisition/replay mode\r\n"
        "  cal status|reset|fit   - EMG online calibration status/reset/fit\r\n"
        "  cal mode off|center|proto|ridge - select EMG adaptation mode\r\n"
        "  cal capture <0..5>     - capture current EMG fc1+logits for gesture\r\n"
        "  eeg raw|hmm|gru|bigru  - select EEG sequence decoder mode\r\n"
        "  reset                  - soft-reset fabric & clear fusion epoch\r\n");
}

static void cmd_status(const cli_state_t *cli, const fw_context_t *ctx)
{
    const fusion_state_t *f = &ctx->fusion;
    cli_puts(cli, "BUILD=");
    cli_put_hex32(cli, ctx->build_id);
    cli_puts(cli, " TICK_MS=");
    cli_put_u32(cli, ctx->now_ms);
    cli_puts(cli, " HEALTH=");
    cli_put_u32(cli, ctx->health_state);
    cli_puts(cli, " CLASS=");
    cli_put_u32(cli, f->final_class);
    cli_puts(cli, " CONF=");
    cli_put_u32(cli, f->confidence);
    cli_puts(cli, " MARGIN=");
    cli_put_u32(cli, f->logit_margin_pct);
    cli_puts(cli, "% DVAL=");
    cli_put_u32(cli, f->decision_valid);
    cli_puts(cli, " ABSTAIN=");
    cli_put_u32(cli, f->ood_abstain);
    cli_puts(cli, "(");
    cli_put_hex8(cli, f->source_abstain);
    cli_puts(cli, ",cnt=");
    cli_put_u32(cli, f->abstain_count);
    cli_puts(cli, ")\r\nCH[EEG,ECG,EMG]=");
    cli_put_u32(cli, f->eeg_class);
    cli_puts(cli, ",");
    cli_put_u32(cli, f->ecg_class);
    cli_puts(cli, ",");
    cli_put_u32(cli, f->emg_class);
    cli_puts(cli, " SPO2=");
    cli_put_u32(cli, f->spo2_raw);
    cli_puts(cli, " TEMP2X=");
    cli_put_u32(cli, f->temp_raw);
    cli_puts(cli, " MASK[V,S,E,F]=");
    cli_put_hex8(cli, f->source_valid);
    cli_puts(cli, ",");
    cli_put_hex8(cli, f->source_stale);
    cli_puts(cli, ",");
    cli_put_hex8(cli, f->source_error);
    cli_puts(cli, ",");
    cli_put_hex8(cli, f->fault_mask);
    cli_puts(cli, " SEQ=");
    cli_put_u32(cli, ctx->telemetry_seq);
    cli_puts(cli, "\r\n");
}

static void cmd_logits(const cli_state_t *cli, const fw_context_t *ctx)
{
    static const char *const names[3] = { "EEG", "ECG", "EMG" };
    static const uint8_t src_bits[3]  = { SRC_BIT_EEG, SRC_BIT_ECG, SRC_BIT_EMG };
    uint32_t ch, k;

    for (ch = 0u; ch < 3u; ch++) {
        uint8_t cls_cur = (ch == 0u) ? ctx->fusion.eeg_class :
                          (ch == 1u) ? ctx->fusion.ecg_class : ctx->fusion.emg_class;
        uint8_t is_abst = ((ctx->fusion.source_abstain & src_bits[ch]) != 0u) ? 1u : 0u;
        cli_puts(cli, names[ch]);
        cli_puts(cli, "[");
        cli_puts(cli, fusion_class_label((uint8_t)ch, (is_abst != 0u) ? CLS_DISPLAY_ABSTAIN : cls_cur));
        cli_puts(cli, "]:");
        for (k = 0u; k < 6u; k++) {
            cli_puts(cli, " ");
            cli_put_i32(cli, (int32_t)ctx->fusion.logits[ch][k]);
        }
        cli_puts(cli, " (margin=");
        cli_put_u32(cli, ctx->fusion.ch_margin_pct[ch]);
        cli_puts(cli, "% mav=");
        cli_put_u32(cli, ctx->fusion.ch_raw_mav[ch]);
        cli_puts(cli, " ac_q4=");
        cli_put_u32(cli, ctx->fusion.ch_spec_ac_q4[ch]);
        cli_puts(cli, " rail=");
        cli_put_u32(cli, ctx->fusion.ch_rail_cnt[ch]);
        cli_puts(cli, ")\r\n");
    }
}

static void cmd_crc(const cli_state_t *cli, const fw_context_t *ctx)
{
    cli_puts(cli, "BOOT_CRC EEG=");
    cli_put_hex32(cli, ctx->boot_model_crc[CH_EEG]);
    cli_puts(cli, " ECG=");
    cli_put_hex32(cli, ctx->boot_model_crc[CH_ECG]);
    cli_puts(cli, " EMG=");
    cli_put_hex32(cli, ctx->boot_model_crc[CH_EMG]);
    cli_puts(cli, "\r\nLAST_HW_CRC=");
    cli_put_hex32(cli, ctx->last_wgt_crc32);
    cli_puts(cli, " LOADED_CH=");
    cli_put_u32(cli, ctx->loaded_wgt_ch);
    cli_puts(cli, " INTEGRITY_ERR=");
    cli_put_u32(cli, ((ctx->fusion.fault_mask & FAULT_MODEL_INTEGRITY) != 0u) ? 1u : 0u);
    cli_puts(cli, "\r\n");
}

static void cmd_cal_status(const cli_state_t *cli, const fw_context_t *ctx)
{
    static const char *const mnames[4] = { "off", "center", "proto", "ridge" };
    const emg_coproc_state_t *em = &ctx->coproc.emg;
    uint32_t c;
    cli_puts(cli, "EMG_CAL mode=");
    cli_puts(cli, mnames[em->mode & 3u]);
    cli_puts(cli, " samples=");
    cli_put_u32(cli, em->cal_count);
    cli_puts(cli, " fitted=");
    cli_put_u32(cli, em->fitted);
    cli_puts(cli, " per_cls=[");
    for (c = 0u; c < EMG_N_CLASSES; c++) {
        if (c > 0u) cli_puts(cli, ",");
        cli_put_u32(cli, em->cal_per_class[c]);
    }
    cli_puts(cli, "] ECG_HRx10=");
    cli_put_u32(cli, ctx->coproc.ecg.hr_bpm_x10);
    cli_puts(cli, " BEATS=");
    cli_put_u32(cli, ctx->coproc.ecg.n_beats);
    cli_puts(cli, " EEG_RMS_Q12=");
    cli_put_u32(cli, ctx->coproc.eeg.last_rms_scale_q12);
    cli_puts(cli, "\r\n");
}

static void cli_exec_line(cli_state_t *cli, fw_context_t *ctx)
{
    char *s = cli->line;

    /* Trim leading spaces */
    while (*s == ' ') {
        s++;
    }
    /* Trim trailing spaces */
    {
        uint32_t l = 0u;
        while (s[l] != '\0') {
            l++;
        }
        while ((l > 0u) && (s[l - 1u] == ' ')) {
            s[l - 1u] = '\0';
            l--;
        }
    }

    if (*s == '\0') {
        return;
    }

    if (str_eq(s, "help")) {
        cmd_help(cli);
    } else if (str_eq(s, "status")) {
        cmd_status(cli, ctx);
    } else if (str_eq(s, "logits")) {
        cmd_logits(cli, ctx);
    } else if (str_eq(s, "crc")) {
        cmd_crc(cli, ctx);
    } else if (str_eq(s, "mode live")) {
        fw_apply_mode(ctx, 0u, 0u);
        cli_puts(cli, "OK mode=live\r\n");
    } else if (str_eq(s, "mode norm")) {
        fw_apply_mode(ctx, 1u, 1u);
        cli_puts(cli, "OK mode=norm\r\n");
    } else if (str_eq(s, "mode abn")) {
        fw_apply_mode(ctx, 1u, 2u);
        cli_puts(cli, "OK mode=abn\r\n");
    } else if (str_eq(s, "mode crit")) {
        fw_apply_mode(ctx, 1u, 3u);
        cli_puts(cli, "OK mode=crit\r\n");
    } else if (str_eq(s, "cal status")) {
        cmd_cal_status(cli, ctx);
    } else if (str_eq(s, "cal reset")) {
        coproc_emg_cal_reset(&ctx->coproc.emg);
        cli_puts(cli, "OK cal=reset\r\n");
    } else if (str_eq(s, "cal mode off")) {
        ctx->coproc.emg.mode = EMG_CAL_OFF;
        cli_puts(cli, "OK cal_mode=off\r\n");
    } else if (str_eq(s, "cal mode center")) {
        ctx->coproc.emg.mode = EMG_CAL_CENTER;
        cli_puts(cli, "OK cal_mode=center\r\n");
    } else if (str_eq(s, "cal mode proto")) {
        ctx->coproc.emg.mode = EMG_CAL_PROTO;
        cli_puts(cli, "OK cal_mode=proto\r\n");
    } else if (str_eq(s, "cal mode ridge")) {
        ctx->coproc.emg.mode = EMG_CAL_RIDGE;
        cli_puts(cli, "OK cal_mode=ridge\r\n");
    } else if (str_eq(s, "cal fit")) {
        if (coproc_emg_cal_fit(&ctx->coproc.emg) != 0) {
            ctx->coproc.emg.mode = EMG_CAL_RIDGE;
            cli_puts(cli, "OK cal=fitted mode=ridge\r\n");
        } else {
            cli_puts(cli, "ERR cal fit needs >=2 samples\r\n");
        }
    } else if ((s[0] == 'c') && (s[1] == 'a') && (s[2] == 'l') && (s[3] == ' ') &&
               (s[4] == 'c') && (s[5] == 'a') && (s[6] == 'p') && (s[7] == 't') &&
               (s[8] == 'u') && (s[9] == 'r') && (s[10] == 'e') && (s[11] == ' ') &&
               (s[12] >= '0') && (s[12] <= '5') && (s[13] == '\0')) {
        uint8_t cls_id = (uint8_t)(s[12] - '0');
        if (ctx->coproc.emg.has_last_frame == 0u) {
            cli_puts(cli, "ERR no EMG frame captured yet\r\n");
        } else if (coproc_emg_cal_add(&ctx->coproc.emg, cls_id,
                                      ctx->coproc.emg.last_fc1, ctx->coproc.emg.last_lg) != 0) {
            cli_puts(cli, "OK cal_capture cls=");
            cli_put_u32(cli, cls_id);
            cli_puts(cli, " total=");
            cli_put_u32(cli, ctx->coproc.emg.cal_count);
            cli_puts(cli, "\r\n");
        } else {
            cli_puts(cli, "ERR cal buffer full\r\n");
        }
    } else if (str_eq(s, "eeg raw")) {
        ctx->coproc.eeg.decoder_mode = EEG_DEC_RAW;
        cli_puts(cli, "OK eeg=raw\r\n");
    } else if (str_eq(s, "eeg hmm")) {
        ctx->coproc.eeg.decoder_mode = EEG_DEC_HMM;
        cli_puts(cli, "OK eeg=hmm\r\n");
    } else if (str_eq(s, "eeg gru")) {
        ctx->coproc.eeg.decoder_mode = EEG_DEC_CAUSAL_GRU;
        cli_puts(cli, "OK eeg=gru\r\n");
    } else if (str_eq(s, "eeg bigru")) {
        ctx->coproc.eeg.decoder_mode = EEG_DEC_BIGRU_L4;
        cli_puts(cli, "OK eeg=bigru\r\n");
    } else if (str_eq(s, "reset")) {
        fw_trigger_soft_reset(ctx);
        cli_puts(cli, "OK reset\r\n");
    } else {
        cli_puts(cli, "ERR unknown cmd: ");
        cli_puts(cli, s);
        cli_puts(cli, "\r\n");
    }
}

void cli_init(cli_state_t *cli, uint32_t uart_base)
{
    cli->len       = 0u;
    cli->line[0]   = '\0';
    cli->uart_base = uart_base;
}

void cli_feed_char(cli_state_t *cli, fw_context_t *ctx, uint8_t ch)
{
    if ((ch == (uint8_t)'\r') || (ch == (uint8_t)'\n')) {
        cli->line[cli->len] = '\0';
        cli_exec_line(cli, ctx);
        cli->len = 0u;
        cli->line[0] = '\0';
    } else if ((ch == 0x08u) || (ch == 0x7Fu)) {
        if (cli->len > 0u) {
            cli->len--;
            cli->line[cli->len] = '\0';
        }
    } else if ((ch >= 0x20u) && (ch <= 0x7Eu)) {
        if (cli->len < (CLI_BUF_SIZE - 1u)) {
            cli->line[cli->len++] = (char)ch;
            cli->line[cli->len]   = '\0';
        }
    }
}

void cli_poll(cli_state_t *cli, fw_context_t *ctx)
{
    uint8_t ch = 0u;
    uint32_t budget = 16u; /* Bound work per step so scheduler stays real-time */

    while ((budget > 0u) && (uart_try_getc(cli->uart_base, &ch) != 0)) {
        cli_feed_char(cli, ctx, ch);
        budget--;
    }
}
