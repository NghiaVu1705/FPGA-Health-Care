/*
 * telemetry.h - Byte-exact 133-byte `healthcare.telemetry.v1` packet builder
 *
 * Wire format (verified against software/hil/telemetry_schema.v1.json):
 *   Bytes   0..3   : Prefix 0xC3, 0x3C, 0x01, 0x80
 *   Bytes   4..131 : 128-byte little-endian payload
 *   Byte    132    : XOR checksum of bytes 0..131 (so XOR of all 133 bytes == 0)
 */

#ifndef TELEMETRY_H
#define TELEMETRY_H

#include <stdint.h>

#define TELEMETRY_FRAME_BYTES   133u
#define TELEMETRY_PAYLOAD_BYTES 128u

typedef struct {
    uint32_t telemetry_sequence;
    uint32_t timestamp_ms;
    uint64_t cycle_tick;
    uint8_t  health_state;
    uint8_t  source_valid;
    uint8_t  source_stale;
    uint8_t  source_error;
    uint8_t  mode_replay;
    uint8_t  warmup_count;
    uint8_t  decision_valid;
    uint8_t  ddr_calib_sys;
    uint8_t  boot_run_enable;
    uint8_t  ai_model_ready;

    uint32_t eeg_accepted_count;
    uint32_t ecg_accepted_count;
    uint32_t emg_accepted_count;
    uint32_t eeg_drop_count;
    uint32_t ecg_drop_count;
    uint32_t emg_drop_count;
    uint32_t eeg_flush_count;
    uint32_t ecg_flush_count;
    uint32_t emg_flush_count;
    uint32_t eeg_occupancy;
    uint32_t ecg_occupancy;
    uint32_t emg_occupancy;
    uint32_t eeg_high_water;
    uint32_t ecg_high_water;
    uint32_t emg_high_water;

    uint32_t last_result_frame_id;
    uint32_t last_result_epoch;
    uint32_t last_result_model_id;
    uint32_t last_result_timestamp;
    uint8_t  last_result_channel;
    uint8_t  eeg_class_core;
    uint8_t  ecg_class_core;
    uint8_t  emg_class_core;

    uint32_t spi_protocol_error_count;
    uint32_t uart_protocol_error_count;
    uint32_t vitals_protocol_error_count;
    uint32_t mode_epoch;
    uint32_t total_flushed_samples;

    uint8_t  final_class;
    uint8_t  triggered_sensors;
    uint8_t  confidence;
    uint8_t  fault_mask; /* [6:0], bit 7 forced 0 */
} telemetry_snapshot_t;

void telemetry_build_frame(const telemetry_snapshot_t *snap, uint8_t out_frame[TELEMETRY_FRAME_BYTES]);

#endif /* TELEMETRY_H */
