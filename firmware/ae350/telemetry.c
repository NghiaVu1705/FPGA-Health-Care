/*
 * telemetry.c - Byte-exact 133-byte healthcare.telemetry.v1 serializer
 */

#include "telemetry.h"

static void put_u32_le(uint8_t *dst, uint32_t v)
{
    dst[0] = (uint8_t)(v & 0xFFu);
    dst[1] = (uint8_t)((v >> 8) & 0xFFu);
    dst[2] = (uint8_t)((v >> 16) & 0xFFu);
    dst[3] = (uint8_t)((v >> 24) & 0xFFu);
}

static void put_u64_le(uint8_t *dst, uint64_t v)
{
    put_u32_le(dst, (uint32_t)(v & 0xFFFFFFFFu));
    put_u32_le(dst + 4, (uint32_t)((v >> 32) & 0xFFFFFFFFu));
}

void telemetry_build_frame(const telemetry_snapshot_t *snap, uint8_t out_frame[TELEMETRY_FRAME_BYTES])
{
    uint8_t *p = &out_frame[4];
    uint8_t  xsum = 0u;
    uint32_t i;

    /* Prefix: C3 3C 01 80 */
    out_frame[0] = 0xC3u;
    out_frame[1] = 0x3Cu;
    out_frame[2] = 0x01u;
    out_frame[3] = 0x80u;

    /* Zero entire 128-byte payload first */
    for (i = 0u; i < TELEMETRY_PAYLOAD_BYTES; i++) {
        p[i] = 0u;
    }

    put_u32_le(p + 0,   snap->telemetry_sequence);
    put_u32_le(p + 4,   snap->timestamp_ms);
    put_u64_le(p + 8,   snap->cycle_tick);
    p[16] = snap->health_state & 0x0Fu;
    p[17] = snap->source_valid & 0x1Fu;
    p[18] = snap->source_stale & 0x1Fu;
    p[19] = snap->source_error & 0x1Fu;
    p[20] = snap->mode_replay & 0x01u;
    p[21] = snap->warmup_count & 0x07u;
    p[22] = snap->decision_valid & 0x01u;
    /* Byte 23: {5'd0, ai_model_ready, boot_run_enable, ddr_calib_sys} */
    p[23] = (uint8_t)(((snap->ai_model_ready  & 0x01u) << 2) |
                      ((snap->boot_run_enable & 0x01u) << 1) |
                      ((snap->ddr_calib_sys   & 0x01u) << 0));

    put_u32_le(p + 24,  snap->eeg_accepted_count);
    put_u32_le(p + 28,  snap->ecg_accepted_count);
    put_u32_le(p + 32,  snap->emg_accepted_count);
    put_u32_le(p + 36,  snap->eeg_drop_count);
    put_u32_le(p + 40,  snap->ecg_drop_count);
    put_u32_le(p + 44,  snap->emg_drop_count);
    put_u32_le(p + 48,  snap->eeg_flush_count);
    put_u32_le(p + 52,  snap->ecg_flush_count);
    put_u32_le(p + 56,  snap->emg_flush_count);
    put_u32_le(p + 60,  snap->eeg_occupancy);
    put_u32_le(p + 64,  snap->ecg_occupancy);
    put_u32_le(p + 68,  snap->emg_occupancy);
    put_u32_le(p + 72,  snap->eeg_high_water);
    put_u32_le(p + 76,  snap->ecg_high_water);
    put_u32_le(p + 80,  snap->emg_high_water);

    put_u32_le(p + 84,  snap->last_result_frame_id);
    put_u32_le(p + 88,  snap->last_result_epoch);
    put_u32_le(p + 92,  snap->last_result_model_id);
    put_u32_le(p + 96,  snap->last_result_timestamp);
    p[100] = snap->last_result_channel & 0x03u;
    p[101] = snap->eeg_class_core & 0x07u;
    p[102] = snap->ecg_class_core & 0x07u;
    p[103] = snap->emg_class_core & 0x07u;

    put_u32_le(p + 104, snap->spi_protocol_error_count);
    put_u32_le(p + 108, snap->uart_protocol_error_count);
    put_u32_le(p + 112, snap->vitals_protocol_error_count);
    put_u32_le(p + 116, snap->mode_epoch);
    put_u32_le(p + 120, snap->total_flushed_samples);

    p[124] = snap->final_class & 0x03u;
    p[125] = snap->triggered_sensors & 0x1Fu;
    p[126] = snap->confidence & 0x03u;
    /* Byte 127: {1'd0, model_integrity, cnn_invalid_class, invalid_code, vitals_invalid, overflow, timeout, ddr_bridge} */
    p[127] = snap->fault_mask & 0x7Fu;

    for (i = 0u; i < (TELEMETRY_FRAME_BYTES - 1u); i++) {
        xsum ^= out_frame[i];
    }
    out_frame[TELEMETRY_FRAME_BYTES - 1u] = xsum;
}
