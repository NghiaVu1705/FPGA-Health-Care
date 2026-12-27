/*
 * app.h - HealthCare_System AE350 firmware runtime context & exported API
 */

#ifndef APP_H
#define APP_H

#include <stdint.h>
#include "fusion.h"
#include "coproc.h"

#define CLI_BUF_SIZE            64u

#define SCHED_IDLE              0u
#define SCHED_WAIT_WGT          1u
#define SCHED_WAIT_INFER        2u

#define TELEM_PERIOD_MS         100u   /* 10 Hz healthcare.telemetry.v1 */
#define WDT_KICK_PERIOD_MS      50u
#define LED_HB_PERIOD_MS        500u

typedef struct {
    char     line[CLI_BUF_SIZE];
    uint32_t len;
    uint32_t uart_base;
} cli_state_t;

typedef struct {
    fusion_state_t fusion;
    coproc_state_t coproc;
    cli_state_t    cli;

    uint8_t  last_fc1[COPROC_FC1_DIM];
    uint8_t  last_tile_mode;

    uint32_t build_id;
    uint32_t sys_ctrl_shadow;
    uint32_t boot_model_crc[3];
    uint32_t last_wgt_crc32;
    uint32_t last_cycles;

    uint32_t telemetry_seq;
    uint32_t last_telem_ms;
    uint32_t last_wdt_ms;
    uint32_t last_hb_ms;
    uint32_t now_ms;
    uint64_t cycle_tick;
    uint32_t mode_epoch;

    uint32_t last_result_frame_id;
    uint32_t last_result_epoch;
    uint32_t last_result_model_id;
    uint32_t last_result_ts;

    uint32_t ch_accepted[3];
    uint32_t ch_drop[3];
    uint32_t ch_flush[3];
    uint32_t ch_occ[3];
    uint32_t ch_hw[3];

    uint32_t spi_err_cnt;
    uint32_t uart_err_cnt;
    uint32_t vitals_err_cnt;
    uint32_t total_flushed;

    uint8_t  last_result_ch;
    uint8_t  loaded_wgt_ch;
    uint8_t  next_rr_ch;
    uint8_t  active_ch;
    uint8_t  sched_state;
    uint8_t  hb_toggle;
    uint8_t  ddr_calib_sys;
    uint8_t  boot_run_enable;
    uint8_t  ai_model_ready;
    uint8_t  mode_replay;
    uint8_t  health_state;
    uint8_t  initialized;
    uint8_t  telem_started;
    uint8_t  prev_q_disc[3];
    uint16_t last_hw_epoch;

    char     osd_banner[17];
} fw_context_t;

void fw_init(fw_context_t *ctx);
void fw_step(fw_context_t *ctx);
void fw_commit_osd(fw_context_t *ctx);
void fw_emit_telemetry(fw_context_t *ctx);
void fw_apply_mode(fw_context_t *ctx, uint8_t sw_override, uint8_t replay_case);
void fw_trigger_soft_reset(fw_context_t *ctx);

#endif /* APP_H */
