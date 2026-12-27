/*
 * fusion.c - Honest PhysioNet 5-source clinical fusion, voting, live OOD
 * abstention guard, freshness & logit margin engine
 */

#include "fusion.h"
#include "apb_regs.h"

static uint8_t safe_sev(uint8_t s)
{
    return (s <= SEV_CRITICAL) ? s : SEV_CRITICAL;
}

static uint8_t max2(uint8_t a, uint8_t b)
{
    return (a >= b) ? a : b;
}

static void reset_ood_envelope(ood_envelope_t *env)
{
    env->enabled        = 0u;
    env->margin_min     = 0u;
    env->margin_max     = 255u;
    env->active_classes = NUM_AI_CLASSES;
    env->ac_q4_min      = 0u;
    env->ac_q4_max      = 65535u;
    env->mav_min        = 0u;
    env->mav_max        = 65535u;
    env->max_rail_cnt   = 2048u;
}

void fusion_init(fusion_state_t *st)
{
    uint32_t i;
    uint32_t j;

    for (i = 0u; i < FUSION_WINDOW; i++) {
        st->win[i] = 0u;
    }
    st->warmup_count       = 0u;
    st->final_class        = 0u;
    st->confidence         = 0u;
    st->triggered_sensors  = 0u;
    st->decision_valid     = 0u;
    st->invalid_code_fault = 0u;
    st->logit_margin_pct   = 0u;

    st->eeg_class          = 0u;
    st->ecg_class          = 0u;
    st->emg_class          = 0u;
    st->spo2_raw           = 98u;
    st->temp_raw           = 73u;

    st->source_valid       = 0u;
    st->source_stale       = 0u;
    st->source_error       = 0u;
    st->fault_mask         = 0u;

    st->ts_eeg_ms          = 0u;
    st->ts_ecg_ms          = 0u;
    st->ts_emg_ms          = 0u;
    st->ts_spo2_ms         = 0u;
    st->ts_temp_ms         = 0u;

    st->ood_abstain        = 0u;
    st->last_frame_abstain = 0u;
    st->source_abstain     = 0u;
    st->abstain_count      = 0u;
    st->ecg_crit_override  = 0u;
    st->ecg_sqi_ood        = 0u;

    for (i = 0u; i < 3u; i++) {
        st->ch_margin_pct[i]     = 0u;
        st->ch_abstain_streak[i] = 0u;
        st->ch_raw_mav[i]        = 0u;
        st->ch_spec_ac_q4[i]     = 0u;
        st->ch_rail_cnt[i]       = 0u;
        st->ch_raw_margin[i]     = 0u;
        reset_ood_envelope(&st->ood_env[i]);
        for (j = 0u; j < 6u; j++) {
            st->logits[i][j] = 0;
        }
    }
}

void fusion_epoch_clear(fusion_state_t *st)
{
    uint32_t i;
    for (i = 0u; i < FUSION_WINDOW; i++) {
        st->win[i] = 0u;
    }
    st->warmup_count       = 0u;
    st->final_class        = 0u;
    st->confidence         = 0u;
    st->triggered_sensors  = 0u;
    st->decision_valid     = 0u;
    st->invalid_code_fault = 0u;
    st->logit_margin_pct   = 0u;
    st->source_valid       = 0u;
    st->source_stale       = 0u;
    st->source_error       = 0u;
    st->ood_abstain        = 0u;
    st->last_frame_abstain = 0u;
    st->source_abstain     = 0u;
    st->abstain_count      = 0u;
    st->ecg_crit_override  = 0u;
    st->ecg_sqi_ood        = 0u;
    for (i = 0u; i < 3u; i++) {
        st->ch_abstain_streak[i] = 0u;
    }
    st->fault_mask &= (uint8_t)(~(FAULT_INVALID_CODE | FAULT_CNN_INVALID_CLASS));
}

const char *fusion_class_label(uint8_t ch, uint8_t cls)
{
    static const char *const eeg_names[6] = {
        "WAKE", "STAGE N1", "STAGE N2", "STAGE N3", "REM", "RESERVED"
    };
    static const char *const ecg_names[6] = {
        "NORM", "AFIB AFL", "BRADY", "TACHY", "ECTOPIC", "RESERVED"
    };
    static const char *const emg_names[6] = {
        "REST", "WRST EXT", "WRST FLX", "SUPINAT", "HND OPEN", "HND CLOS"
    };

    if (cls == CLS_DISPLAY_ABSTAIN) {
        return "ABSTAIN";
    }
    if (cls >= NUM_AI_CLASSES) {
        return "UNAVAIL";
    }
    if (ch == CH_EEG) {
        return eeg_names[cls];
    }
    if (ch == CH_ECG) {
        return ecg_names[cls];
    }
    if (ch == CH_EMG) {
        return emg_names[cls];
    }
    return "UNAVAIL";
}

/*
 * EEG (HMC Sleep Staging v1.1):
 *   0:WAKE, 1:STAGE N1, 2:STAGE N2, 3:STAGE N3, 4:REM, 5:RESERVED -> SEV_NORMAL
 *   (Physiological sleep stages do NOT escalate clinical emergency alarms; >=6 -> SEV_INVALID)
 */
uint8_t fusion_map_eeg_severity(uint8_t cls)
{
    if (cls >= NUM_AI_CLASSES) {
        return SEV_INVALID;
    }
    return SEV_NORMAL;
}

/*
 * ECG (250 Hz Rhythm/Arrhythmia Screening):
 *   0:NORM -> SEV_NORMAL
 *   1:AFIB AFL (Atrial Fibrillation / Flutter) -> SEV_CRITICAL
 *   2:BRADY, 3:TACHY, 4:ECTOPIC, 5:RESERVED -> SEV_ABNORMAL
 *   (escalated to SEV_CRITICAL in fusion_commit_event if HR<40, HR>150, or pause>2.5s)
 *   >=6 -> SEV_INVALID
 */
uint8_t fusion_map_ecg_severity(uint8_t cls)
{
    if (cls >= NUM_AI_CLASSES) {
        return SEV_INVALID;
    }
    if (cls == 0u) {
        return SEV_NORMAL;
    }
    if (cls == 1u) {
        return SEV_CRITICAL;
    }
    return SEV_ABNORMAL;
}

/*
 * EMG (GRABMyo forearm/hand gestures):
 *   0:REST, 1:WRST EXT, 2:WRST FLX, 3:SUPINAT, 4:HND OPEN, 5:HND CLOS -> SEV_NORMAL
 *   (Motor gestures are prosthetic/rehab telemetry, NOT acute medical alarms; >=6 -> SEV_INVALID)
 */
uint8_t fusion_map_emg_severity(uint8_t cls)
{
    if (cls >= NUM_AI_CLASSES) {
        return SEV_INVALID;
    }
    return SEV_NORMAL;
}

uint8_t fusion_map_spo2_severity(uint8_t spo2_raw, uint8_t *out_invalid)
{
    if (spo2_raw > SPO2_MAX_VALID) {
        if (out_invalid != 0) {
            *out_invalid = 1u;
        }
        return SEV_INVALID;
    }
    if (out_invalid != 0) {
        *out_invalid = 0u;
    }
    if (spo2_raw < SPO2_CRITICAL_LT) {
        return SEV_CRITICAL;
    }
    if (spo2_raw < SPO2_ABNORMAL_LT) {
        return SEV_ABNORMAL;
    }
    return SEV_NORMAL;
}

uint8_t fusion_map_temp_severity(uint8_t temp_raw, uint8_t *out_invalid)
{
    if ((temp_raw < TEMP_MIN_VALID) || (temp_raw > TEMP_MAX_VALID)) {
        if (out_invalid != 0) {
            *out_invalid = 1u;
        }
        return SEV_INVALID;
    }
    if (out_invalid != 0) {
        *out_invalid = 0u;
    }
    if ((temp_raw > TEMP_CRITICAL_H_GT) || (temp_raw < TEMP_CRITICAL_L_LT)) {
        return SEV_CRITICAL;
    }
    if ((temp_raw > TEMP_ABNORMAL_H_GT) || (temp_raw < TEMP_ABNORMAL_L_LT)) {
        return SEV_ABNORMAL;
    }
    return SEV_NORMAL;
}

uint8_t fusion_compute_raw_logit_margin(const int8_t logits[6], uint8_t active_classes)
{
    int32_t top1 = -128;
    int32_t top2 = -128;
    uint32_t limit = ((active_classes >= 2u) && (active_classes <= NUM_AI_CLASSES)) ?
                     (uint32_t)active_classes : NUM_AI_CLASSES;
    uint32_t i;
    int32_t diff;

    if (logits == 0) {
        return 0u;
    }
    for (i = 0u; i < limit; i++) {
        int32_t v = (int32_t)logits[i];
        if (v > top1) {
            top2 = top1;
            top1 = v;
        } else if (v > top2) {
            top2 = v;
        }
    }
    diff = top1 - top2;
    if (diff <= 0) {
        return 0u;
    }
    if (diff > 255) {
        diff = 255;
    }
    return (uint8_t)diff;
}

/*
 * Convert top1 - top2 signed INT8 logit margin into an integer percentage [0..100].
 * A gap of >=64 counts (half of the [0..127] dynamic range) saturates at 100%.
 */
uint8_t fusion_compute_logit_margin_pct(const int8_t logits[6])
{
    int32_t margin = (int32_t)fusion_compute_raw_logit_margin(logits, NUM_AI_CLASSES);
    int32_t pct;

    if (margin <= 0) {
        return 0u;
    }
    pct = (margin * 100) / 64;
    if (pct > 100) {
        pct = 100;
    }
    return (uint8_t)pct;
}

int fusion_decode_ood_words(const uint32_t words[4], ood_envelope_t *out_env)
{
    uint16_t magic;
    uint8_t  act_cls;
    uint8_t  rsv;

    if ((words == 0) || (out_env == 0)) {
        return 0;
    }
    if ((words[0] == 0u) && (words[1] == 0u) && (words[2] == 0u) && (words[3] == 0u)) {
        reset_ood_envelope(out_env);
        return 0;
    }

    magic   = (uint16_t)(words[0] & 0xFFFFu);
    act_cls = (uint8_t)((words[3] >> 16) & 0xFFu);
    rsv     = (uint8_t)((words[3] >> 24) & 0xFFu);

    if ((magic != OOD_ENV_MAGIC) || (rsv != 0u) || (act_cls < 2u) || (act_cls > NUM_AI_CLASSES)) {
        reset_ood_envelope(out_env);
        return 0;
    }

    out_env->enabled        = 1u;
    out_env->margin_min     = (uint8_t)((words[0] >> 16) & 0xFFu);
    out_env->margin_max     = (uint8_t)((words[0] >> 24) & 0xFFu);
    out_env->ac_q4_min      = (uint16_t)(words[1] & 0xFFFFu);
    out_env->ac_q4_max      = (uint16_t)((words[1] >> 16) & 0xFFFFu);
    out_env->mav_min        = (uint16_t)(words[2] & 0xFFFFu);
    out_env->mav_max        = (uint16_t)((words[2] >> 16) & 0xFFFFu);
    out_env->max_rail_cnt   = (uint16_t)(words[3] & 0xFFFFu);
    out_env->active_classes = act_cls;
    return 1;
}

void fusion_set_ood_envelope(fusion_state_t *st, uint8_t ch, const ood_envelope_t *env)
{
    if ((st == 0) || (ch >= NUM_AI_CHANNELS)) {
        return;
    }
    if (env == 0) {
        reset_ood_envelope(&st->ood_env[ch]);
    } else {
        st->ood_env[ch] = *env;
    }
}

void fusion_set_ecg_clinical_flags(fusion_state_t *st, uint8_t crit_override, uint8_t sqi_ood)
{
    if (st == 0) {
        return;
    }
    st->ecg_crit_override = (crit_override != 0u) ? 1u : 0u;
    st->ecg_sqi_ood       = (sqi_ood != 0u) ? 1u : 0u;
}

void fusion_update_vitals(fusion_state_t *st, uint8_t spo2_raw, uint8_t temp_raw,
                          uint8_t spo2_valid, uint8_t temp_valid,
                          uint8_t hw_vitals_invalid, uint32_t now_ms)
{
    uint8_t spo2_inv = 0u;
    uint8_t temp_inv = 0u;

    st->spo2_raw = spo2_raw;
    st->temp_raw = temp_raw;

    (void)fusion_map_spo2_severity(spo2_raw, &spo2_inv);
    (void)fusion_map_temp_severity(temp_raw, &temp_inv);

    if (spo2_valid != 0u) {
        st->source_valid |= SRC_BIT_SPO2;
        st->ts_spo2_ms    = now_ms;
    }
    if (temp_valid != 0u) {
        st->source_valid |= SRC_BIT_TEMP;
        st->ts_temp_ms    = now_ms;
    }

    if ((spo2_inv != 0u) || (hw_vitals_invalid != 0u)) {
        st->source_error |= SRC_BIT_SPO2;
        st->fault_mask   |= FAULT_VITALS_INVALID;
    } else {
        st->source_error &= (uint8_t)(~SRC_BIT_SPO2);
    }

    if ((temp_inv != 0u) || (hw_vitals_invalid != 0u)) {
        st->source_error |= SRC_BIT_TEMP;
        st->fault_mask   |= FAULT_VITALS_INVALID;
    } else {
        st->source_error &= (uint8_t)(~SRC_BIT_TEMP);
    }

    if ((spo2_inv == 0u) && (temp_inv == 0u) && (hw_vitals_invalid == 0u)) {
        st->fault_mask &= (uint8_t)(~FAULT_VITALS_INVALID);
    }
}

uint8_t fusion_record_channel_ex(fusion_state_t *st, uint8_t ch, uint8_t cls,
                                 const int8_t logits[6], uint16_t raw_mav,
                                 uint16_t spec_ac_q4, uint16_t rail_cnt,
                                 uint8_t hw_margin, uint8_t has_hw_stats,
                                 uint32_t now_ms)
{
    uint32_t i;
    uint8_t src_bit;
    uint8_t margin_eff;
    uint8_t abstain = 0u;
    const ood_envelope_t *env;

    if ((st == 0) || (ch >= NUM_AI_CHANNELS)) {
        return 0u;
    }

    src_bit = (ch == CH_EEG) ? SRC_BIT_EEG :
              (ch == CH_ECG) ? SRC_BIT_ECG : SRC_BIT_EMG;
    env = &st->ood_env[ch];

    if (logits != 0) {
        for (i = 0u; i < 6u; i++) {
            st->logits[ch][i] = logits[i];
        }
        st->ch_margin_pct[ch] = fusion_compute_logit_margin_pct(logits);
    }

    if (cls >= NUM_AI_CLASSES) {
        st->source_error       |= src_bit;
        st->fault_mask         |= (FAULT_CNN_INVALID_CLASS | FAULT_INVALID_CODE);
        st->invalid_code_fault  = 1u;
        st->decision_valid      = 0u;
        st->last_frame_abstain  = 0u;
        return 0u;
    }

    margin_eff = (has_hw_stats != 0u) ? hw_margin :
                 fusion_compute_raw_logit_margin(logits, env->active_classes);

    st->ch_raw_mav[ch]    = raw_mav;
    st->ch_spec_ac_q4[ch] = spec_ac_q4;
    st->ch_rail_cnt[ch]   = rail_cnt;
    st->ch_raw_margin[ch] = margin_eff;

    /* Live On-Chip OOD Abstention Guard (7 HW axes + ECG Pan-Tompkins SQI axis) */
    if ((env->enabled != 0u) && (has_hw_stats != 0u)) {
        if ((margin_eff < env->margin_min) ||
            ((env->margin_max > 0u) && (margin_eff > env->margin_max)) ||
            (spec_ac_q4 < env->ac_q4_min) ||
            ((env->ac_q4_max > 0u) && (spec_ac_q4 > env->ac_q4_max)) ||
            (raw_mav < env->mav_min) ||
            ((env->mav_max > 0u) && (raw_mav > env->mav_max)) ||
            (rail_cnt > env->max_rail_cnt)) {
            abstain = 1u;
        }
    }
    if ((ch == CH_ECG) && (st->ecg_sqi_ood != 0u)) {
        abstain = 1u;
    }

    if (abstain != 0u) {
        st->source_abstain     |= src_bit;
        st->ood_abstain         = 1u;
        st->last_frame_abstain  = 1u;
        if (st->abstain_count < 0xFFFFFFFFu) {
            st->abstain_count++;
        }
        if (st->ch_abstain_streak[ch] < 255u) {
            st->ch_abstain_streak[ch]++;
        }
        if (st->ch_abstain_streak[ch] >= OOD_PERSIST_DROP_FRAMES) {
            st->source_valid  &= (uint8_t)(~src_bit);
            st->decision_valid = 0u;
        }
        return 1u;
    }

    st->source_abstain        &= (uint8_t)(~src_bit);
    st->ch_abstain_streak[ch]  = 0u;
    st->last_frame_abstain     = 0u;
    st->ood_abstain            = (st->source_abstain != 0u) ? 1u : 0u;

    if (ch == CH_EEG) {
        st->eeg_class = cls;
        st->ts_eeg_ms = now_ms;
    } else if (ch == CH_ECG) {
        st->ecg_class = cls;
        st->ts_ecg_ms = now_ms;
    } else {
        st->emg_class = cls;
        st->ts_emg_ms = now_ms;
    }

    st->source_valid |= src_bit;
    st->source_error &= (uint8_t)(~src_bit);
    return 0u;
}

void fusion_record_channel(fusion_state_t *st, uint8_t ch, uint8_t cls,
                           const int8_t logits[6], uint32_t now_ms)
{
    uint8_t raw_m = fusion_compute_raw_logit_margin(logits, NUM_AI_CLASSES);
    (void)fusion_record_channel_ex(st, ch, cls, logits, 0u, 0u, 0u, raw_m, 0u, now_ms);
}

void fusion_refresh_freshness(fusion_state_t *st, uint32_t now_ms)
{
    uint8_t stale = 0u;

    if (((st->source_valid & SRC_BIT_EEG) != 0u) && ((now_ms - st->ts_eeg_ms) > STALE_MS_EEG)) {
        stale |= SRC_BIT_EEG;
    }
    if (((st->source_valid & SRC_BIT_ECG) != 0u) && ((now_ms - st->ts_ecg_ms) > STALE_MS_ECG)) {
        stale |= SRC_BIT_ECG;
    }
    if (((st->source_valid & SRC_BIT_EMG) != 0u) && ((now_ms - st->ts_emg_ms) > STALE_MS_EMG)) {
        stale |= SRC_BIT_EMG;
    }
    if (((st->source_valid & SRC_BIT_SPO2) != 0u) && ((now_ms - st->ts_spo2_ms) > STALE_MS_VITALS)) {
        stale |= SRC_BIT_SPO2;
    }
    if (((st->source_valid & SRC_BIT_TEMP) != 0u) && ((now_ms - st->ts_temp_ms) > STALE_MS_VITALS)) {
        stale |= SRC_BIT_TEMP;
    }

    st->source_stale = stale;

    /* Live qualification: immediately drop decision_valid on any stale/fault */
    if ((st->warmup_count < FUSION_WINDOW) ||
        (st->source_valid != SRC_MASK_ALL) ||
        (st->source_stale != 0u) ||
        (st->source_error != 0u) ||
        (st->invalid_code_fault != 0u) ||
        ((st->fault_mask & 0x7Fu) != 0u)) {
        st->decision_valid = 0u;
    } else {
        st->decision_valid = 1u;
    }
}

int fusion_commit_event(fusion_state_t *st, uint32_t now_ms)
{
    uint8_t spo2_inv = 0u;
    uint8_t temp_inv = 0u;
    uint8_t s_eeg;
    uint8_t s_ecg;
    uint8_t s_emg;
    uint8_t s_spo2;
    uint8_t s_temp;
    uint8_t invalid_code;
    uint8_t se_eeg, se_ecg, se_emg, se_spo2, se_temp;
    uint8_t combined;
    uint8_t trig;
    uint8_t metadata_ok;
    uint8_t cnt0 = 0u, cnt1 = 0u, cnt2 = 0u, best_cnt;
    uint8_t prev_warmup;
    int32_t k;

    /* OOD Abstention Gate: hold temporal vote window without polluting vote history */
    if (st->last_frame_abstain != 0u) {
        st->last_frame_abstain = 0u;
        fusion_refresh_freshness(st, now_ms);
        return 0;
    }

    s_eeg  = fusion_map_eeg_severity(st->eeg_class);
    s_ecg  = fusion_map_ecg_severity(st->ecg_class);
    if ((s_ecg == SEV_ABNORMAL) && (st->ecg_crit_override != 0u)) {
        s_ecg = SEV_CRITICAL;
    }
    s_emg  = fusion_map_emg_severity(st->emg_class);
    s_spo2 = fusion_map_spo2_severity(st->spo2_raw, &spo2_inv);
    s_temp = fusion_map_temp_severity(st->temp_raw, &temp_inv);

    invalid_code = (s_eeg == SEV_INVALID) || (s_ecg == SEV_INVALID) ||
                   (s_emg == SEV_INVALID) || (s_spo2 == SEV_INVALID) ||
                   (s_temp == SEV_INVALID);

    se_eeg  = safe_sev(s_eeg);
    se_ecg  = safe_sev(s_ecg);
    se_emg  = safe_sev(s_emg);
    se_spo2 = safe_sev(s_spo2);
    se_temp = safe_sev(s_temp);

    combined = max2(max2(max2(se_eeg, se_ecg), max2(se_emg, se_spo2)), se_temp);
    trig = (uint8_t)(((se_eeg  > 0u) ? SRC_BIT_EEG  : 0u) |
                     ((se_ecg  > 0u) ? SRC_BIT_ECG  : 0u) |
                     ((se_emg  > 0u) ? SRC_BIT_EMG  : 0u) |
                     ((se_spo2 > 0u) ? SRC_BIT_SPO2 : 0u) |
                     ((se_temp > 0u) ? SRC_BIT_TEMP : 0u));

    fusion_refresh_freshness(st, now_ms);
    metadata_ok = (st->source_valid == SRC_MASK_ALL) &&
                  (st->source_stale == 0u) &&
                  (st->source_error == 0u) &&
                  ((st->fault_mask & (uint8_t)(~(FAULT_INVALID_CODE))) == 0u);

    if (invalid_code != 0u) {
        st->invalid_code_fault = 1u;
        st->fault_mask        |= FAULT_INVALID_CODE;
        if (metadata_ok != 0u) {
            st->final_class       = combined;
            st->confidence        = CONF_LOW;
            st->triggered_sensors = trig;
        }
        st->decision_valid = 0u;
        return 0;
    }

    if ((metadata_ok == 0u) || (st->invalid_code_fault != 0u)) {
        st->decision_valid = 0u;
        return 0;
    }

    prev_warmup = st->warmup_count;
    if (st->warmup_count < FUSION_WINDOW) {
        st->warmup_count++;
    }

    st->triggered_sensors = trig;

    for (k = 0; k < (int32_t)(FUSION_WINDOW - 1u); k++) {
        if ((uint8_t)k < prev_warmup) {
            if (st->win[k] == SEV_NORMAL) {
                cnt0++;
            } else if (st->win[k] == SEV_ABNORMAL) {
                cnt1++;
            } else {
                cnt2++;
            }
        }
    }
    if (combined == SEV_NORMAL) {
        cnt0++;
    } else if (combined == SEV_ABNORMAL) {
        cnt1++;
    } else {
        cnt2++;
    }

    for (k = (int32_t)(FUSION_WINDOW - 1u); k >= 1; k--) {
        st->win[k] = st->win[k - 1];
    }
    st->win[0] = combined;

    /* Tie-high majority decision (matches decision_layer.v) */
    if ((cnt2 >= cnt1) && (cnt2 >= cnt0)) {
        st->final_class = SEV_CRITICAL;
        best_cnt = cnt2;
    } else if (cnt1 >= cnt0) {
        st->final_class = SEV_ABNORMAL;
        best_cnt = cnt1;
    } else {
        st->final_class = SEV_NORMAL;
        best_cnt = cnt0;
    }

    st->confidence = (best_cnt >= 4u) ? CONF_HIGH :
                     (best_cnt == 3u) ? CONF_MEDIUM : CONF_LOW;

    st->logit_margin_pct = (uint8_t)(((uint32_t)st->ch_margin_pct[0] +
                                      (uint32_t)st->ch_margin_pct[1] +
                                      (uint32_t)st->ch_margin_pct[2]) / 3u);

    fusion_refresh_freshness(st, now_ms);
    return 1;
}

uint8_t fusion_compute_health_state(const fusion_state_t *st, uint8_t boot_run_enable,
                                    uint8_t mode_replay, uint8_t ai_busy)
{
    if (((st->fault_mask & 0x7Fu) != 0u) || (st->source_error != 0u) || (st->invalid_code_fault != 0u)) {
        return HEALTH_FAULT;
    }
    if (boot_run_enable == 0u) {
        return HEALTH_BOOTING;
    }
    if (st->ood_abstain != 0u) {
        return HEALTH_ABSTAIN;
    }
    if (mode_replay != 0u) {
        return HEALTH_REPLAY;
    }
    if (st->source_stale != 0u) {
        return HEALTH_STALE;
    }
    if (st->decision_valid != 0u) {
        return (ai_busy != 0u) ? HEALTH_BUSY : HEALTH_READY;
    }
    if (st->source_valid == SRC_MASK_ALL) {
        return HEALTH_WARMUP;
    }
    if (st->source_valid != 0u) {
        return HEALTH_PARTIAL;
    }
    return HEALTH_WARMUP;
}
