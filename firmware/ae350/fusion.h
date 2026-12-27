/*
 * fusion.h - Honest clinical 5-source fusion, severity escalation, 5-event
 * tie-high temporal majority voting, live OOD abstention guard, freshness /
 * fault fail-closed gating, and logit margin confidence calculation.
 *
 * Mirrors rtl/decision/decision_layer.v, rtl/decision/threshold_proc.v, and
 * rtl/soc/biomed_ai_subsystem.v bit-for-bit.
 */

#ifndef FUSION_H
#define FUSION_H

#include <stdint.h>

#define SEV_NORMAL              0u
#define SEV_ABNORMAL            1u
#define SEV_CRITICAL            2u
#define SEV_INVALID             3u

#define CONF_LOW                0u
#define CONF_MEDIUM             1u
#define CONF_HIGH               2u

#define FUSION_WINDOW           5u
#define OOD_PERSIST_DROP_FRAMES 3u

/* Source mask bits: {bit4 EEG, bit3 ECG, bit2 EMG, bit1 SpO2, bit0 Temp} */
#define SRC_BIT_TEMP            (1u << 0)
#define SRC_BIT_SPO2            (1u << 1)
#define SRC_BIT_EMG             (1u << 2)
#define SRC_BIT_ECG             (1u << 3)
#define SRC_BIT_EEG             (1u << 4)
#define SRC_MASK_ALL            0x1Fu

/* Fault mask bits (matches telemetry_schema.json byte 127) */
#define FAULT_DDR_BRIDGE        (1u << 0)
#define FAULT_CNN_TIMEOUT       (1u << 1)
#define FAULT_SENSOR_OVERFLOW   (1u << 2)
#define FAULT_VITALS_INVALID    (1u << 3)
#define FAULT_INVALID_CODE      (1u << 4)
#define FAULT_CNN_INVALID_CLASS (1u << 5)
#define FAULT_MODEL_INTEGRITY   (1u << 6)

/* Freshness thresholds (milliseconds, matching biomed_ai_subsystem.v) */
#define STALE_MS_EEG            16020u
#define STALE_MS_ECG            8212u
#define STALE_MS_EMG            4116u
#define STALE_MS_VITALS         3000u

/* Vitals thresholds (matching threshold_proc.v) */
#define SPO2_CRITICAL_LT        90u
#define SPO2_ABNORMAL_LT        95u
#define SPO2_MAX_VALID          100u
#define TEMP_CRITICAL_H_GT      78u   /* > 39.0 C */
#define TEMP_CRITICAL_L_LT      70u   /* < 35.0 C */
#define TEMP_ABNORMAL_H_GT      75u   /* > 37.5 C */
#define TEMP_ABNORMAL_L_LT      72u   /* < 36.0 C */
#define TEMP_MIN_VALID          40u   /* 20.0 C */
#define TEMP_MAX_VALID          100u  /* 50.0 C */

/* Health states (matching healthcare_soc_top.v + osd_overlay.v::health_char) */
#define HEALTH_BOOTING          0u
#define HEALTH_WARMUP           1u
#define HEALTH_READY            2u
#define HEALTH_BUSY             3u
#define HEALTH_PARTIAL          4u
#define HEALTH_STALE            5u
#define HEALTH_FAULT            6u
#define HEALTH_REPLAY           7u
#define HEALTH_ABSTAIN          8u

/* Per-modality CRC-protected 16-byte validation OOD calibration envelope */
typedef struct {
    uint8_t  enabled;
    uint8_t  margin_min;
    uint8_t  margin_max;
    uint8_t  active_classes;
    uint16_t ac_q4_min;
    uint16_t ac_q4_max;
    uint16_t mav_min;
    uint16_t mav_max;
    uint16_t max_rail_cnt;
} ood_envelope_t;

typedef struct {
    uint8_t  win[FUSION_WINDOW];
    uint8_t  warmup_count;
    uint8_t  final_class;          /* 0=Normal, 1=Abnormal, 2=Critical */
    uint8_t  confidence;           /* 0=Low, 1=Med, 2=High */
    uint8_t  triggered_sensors;    /* {EEG,ECG,EMG,SpO2,Temp} */
    uint8_t  decision_valid;
    uint8_t  invalid_code_fault;
    uint8_t  logit_margin_pct;     /* 0..100 integer confidence from top1-top2 logit gap */

    uint8_t  eeg_class;            /* 0..5 */
    uint8_t  ecg_class;            /* 0..5 */
    uint8_t  emg_class;            /* 0..5 */
    uint8_t  spo2_raw;
    uint8_t  temp_raw;

    uint8_t  source_valid;         /* 5-bit mask */
    uint8_t  source_stale;         /* 5-bit mask */
    uint8_t  source_error;         /* 5-bit mask */
    uint8_t  fault_mask;           /* 7-bit mask */

    uint32_t ts_eeg_ms;
    uint32_t ts_ecg_ms;
    uint32_t ts_emg_ms;
    uint32_t ts_spo2_ms;
    uint32_t ts_temp_ms;

    int8_t   logits[3][6];         /* Latest 6 signed logits per AI channel */
    uint8_t  ch_margin_pct[3];     /* Per-channel logit margin % */

    /* Live On-Chip OOD Abstention Guard state & signal-quality telemetry */
    uint8_t        ood_abstain;           /* 1 if any AI channel is currently abstaining */
    uint8_t        last_frame_abstain;    /* 1 if most recent recorded frame abstained (holds vote window) */
    uint8_t        source_abstain;        /* 5-bit mask of channels currently abstaining */
    uint8_t        ch_abstain_streak[3];  /* Consecutive OOD frames per AI channel */
    uint32_t       abstain_count;         /* Total OOD abstained frames in current epoch */
    uint16_t       ch_raw_mav[3];         /* Latest RAW_MAV_COUNTS per channel */
    uint16_t       ch_spec_ac_q4[3];      /* Latest SPEC_AC_MEAN_Q4 per channel */
    uint16_t       ch_rail_cnt[3];        /* Latest ADC_RAIL_COUNT per channel */
    uint8_t        ch_raw_margin[3];      /* Latest TOP1_TOP2_MARGIN counts (0..254) per channel */
    ood_envelope_t ood_env[3];            /* Per-channel validation OOD calibration envelope */
    uint8_t        ecg_crit_override;     /* 1 if Pan-Tompkins HR<40, HR>150, or pause>2.5s */
    uint8_t        ecg_sqi_ood;           /* 1 if ECG Pan-Tompkins SQI/beat-count OOD tripped */
} fusion_state_t;

void    fusion_init(fusion_state_t *st);
void    fusion_epoch_clear(fusion_state_t *st);

const char *fusion_class_label(uint8_t ch, uint8_t cls);

uint8_t fusion_map_eeg_severity(uint8_t cls);
uint8_t fusion_map_ecg_severity(uint8_t cls);
uint8_t fusion_map_emg_severity(uint8_t cls);
uint8_t fusion_map_spo2_severity(uint8_t spo2_raw, uint8_t *out_invalid);
uint8_t fusion_map_temp_severity(uint8_t temp_raw, uint8_t *out_invalid);

uint8_t fusion_compute_raw_logit_margin(const int8_t logits[6], uint8_t active_classes);
uint8_t fusion_compute_logit_margin_pct(const int8_t logits[6]);

int     fusion_decode_ood_words(const uint32_t words[4], ood_envelope_t *out_env);
void    fusion_set_ood_envelope(fusion_state_t *st, uint8_t ch, const ood_envelope_t *env);
void    fusion_set_ecg_clinical_flags(fusion_state_t *st, uint8_t crit_override, uint8_t sqi_ood);

void    fusion_update_vitals(fusion_state_t *st, uint8_t spo2_raw, uint8_t temp_raw,
                             uint8_t spo2_valid, uint8_t temp_valid,
                             uint8_t hw_vitals_invalid, uint32_t now_ms);

void    fusion_record_channel(fusion_state_t *st, uint8_t ch, uint8_t cls,
                              const int8_t logits[6], uint32_t now_ms);

uint8_t fusion_record_channel_ex(fusion_state_t *st, uint8_t ch, uint8_t cls,
                                 const int8_t logits[6], uint16_t raw_mav,
                                 uint16_t spec_ac_q4, uint16_t rail_cnt,
                                 uint8_t hw_margin, uint8_t has_hw_stats,
                                 uint32_t now_ms);

void    fusion_refresh_freshness(fusion_state_t *st, uint32_t now_ms);

int     fusion_commit_event(fusion_state_t *st, uint32_t now_ms);

uint8_t fusion_compute_health_state(const fusion_state_t *st, uint8_t boot_run_enable,
                                    uint8_t mode_replay, uint8_t ai_busy);

#endif /* FUSION_H */
