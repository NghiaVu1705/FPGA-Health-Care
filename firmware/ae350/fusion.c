/*
 * fusion.c - 5-source clinical fusion, voting, freshness & logit margin engine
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

    for (i = 0u; i < 3u; i++) {
        st->ch_margin_pct[i] = 0u;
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
    st->fault_mask        &= (uint8_t)(~(FAULT_INVALID_CODE | FAULT_CNN_INVALID_CLASS));
}

/* EEG: 0->Normal, 2 (Tonic-Clonic)->Critical, {1,3,4,5}->Abnormal, >=6->Invalid */
uint8_t fusion_map_eeg_severity(uint8_t cls)
{
    if (cls >= NUM_AI_CLASSES) {
        return SEV_INVALID;
    }
    if (cls == 0u) {
        return SEV_NORMAL;
    }
    if (cls == 2u) {
        return SEV_CRITICAL;
    }
    return SEV_ABNORMAL;
}

/* ECG: 0->Normal, 4 (Ischemia)->Critical, {1,2,3,5}->Abnormal, >=6->Invalid */
uint8_t fusion_map_ecg_severity(uint8_t cls)
{
    if (cls >= NUM_AI_CLASSES) {
        return SEV_INVALID;
    }
    if (cls == 0u) {
        return SEV_NORMAL;
    }
    if (cls == 4u) {
        return SEV_CRITICAL;
    }
    return SEV_ABNORMAL;
}

/* EMG: 0->Normal, 3 (ALS)->Critical, {1,2,4,5}->Abnormal, >=6->Invalid */
uint8_t fusion_map_emg_severity(uint8_t cls)
{
    if (cls >= NUM_AI_CLASSES) {
        return SEV_INVALID;
    }
    if (cls == 0u) {
        return SEV_NORMAL;
    }
    if (cls == 3u) {
        return SEV_CRITICAL;
    }
    return SEV_ABNORMAL;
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

/*
 * Convert top1 - top2 signed INT8 logit margin into an integer percentage [0..100].
 * A gap of >=64 counts (half of the [0..127] dynamic range) saturates at 100%.
 */
uint8_t fusion_compute_logit_margin_pct(const int8_t logits[6])
{
    int32_t top1 = -128;
    int32_t top2 = -128;
    uint32_t i;
    int32_t margin;
    int32_t pct;

    for (i = 0u; i < 6u; i++) {
        int32_t v = (int32_t)logits[i];
        if (v > top1) {
            top2 = top1;
            top1 = v;
        } else if (v > top2) {
            top2 = v;
        }
    }

    margin = top1 - top2;
    if (margin <= 0) {
        return 0u;
    }
    pct = (margin * 100) / 64;
    if (pct > 100) {
        pct = 100;
    }
    return (uint8_t)pct;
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

void fusion_record_channel(fusion_state_t *st, uint8_t ch, uint8_t cls,
                           const int8_t logits[6], uint32_t now_ms)
{
    uint32_t i;
    uint8_t src_bit;

    if (ch >= NUM_AI_CHANNELS) {
        return;
    }

    src_bit = (ch == CH_EEG) ? SRC_BIT_EEG :
              (ch == CH_ECG) ? SRC_BIT_ECG : SRC_BIT_EMG;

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
        return;
    }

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
    uint8_t s_eeg  = fusion_map_eeg_severity(st->eeg_class);
    uint8_t s_ecg  = fusion_map_ecg_severity(st->ecg_class);
    uint8_t s_emg  = fusion_map_emg_severity(st->emg_class);
    uint8_t s_spo2 = fusion_map_spo2_severity(st->spo2_raw, &spo2_inv);
    uint8_t s_temp = fusion_map_temp_severity(st->temp_raw, &temp_inv);

    uint8_t invalid_code = (s_eeg == SEV_INVALID) || (s_ecg == SEV_INVALID) ||
                           (s_emg == SEV_INVALID) || (s_spo2 == SEV_INVALID) ||
                           (s_temp == SEV_INVALID);

    uint8_t se_eeg  = safe_sev(s_eeg);
    uint8_t se_ecg  = safe_sev(s_ecg);
    uint8_t se_emg  = safe_sev(s_emg);
    uint8_t se_spo2 = safe_sev(s_spo2);
    uint8_t se_temp = safe_sev(s_temp);

    uint8_t combined = max2(max2(max2(se_eeg, se_ecg), max2(se_emg, se_spo2)), se_temp);
    uint8_t trig = (uint8_t)(((se_eeg  > 0u) ? SRC_BIT_EEG  : 0u) |
                             ((se_ecg  > 0u) ? SRC_BIT_ECG  : 0u) |
                             ((se_emg  > 0u) ? SRC_BIT_EMG  : 0u) |
                             ((se_spo2 > 0u) ? SRC_BIT_SPO2 : 0u) |
                             ((se_temp > 0u) ? SRC_BIT_TEMP : 0u));

    uint8_t metadata_ok;
    uint8_t cnt0 = 0u, cnt1 = 0u, cnt2 = 0u, best_cnt;
    uint8_t prev_warmup;
    int32_t k;

    fusion_refresh_freshness(st, now_ms);
    metadata_ok = (st->source_valid == SRC_MASK_ALL) &&
                  (st->source_stale == 0u) &&
                  (st->source_error == 0u) &&
                  ((st->fault_mask & (uint8_t)(~(FAULT_INVALID_CODE))) == 0u);

    if (invalid_code != 0u) {
        st->invalid_code_fault = 1u;
        st->fault_mask        |= FAULT_INVALID_CODE;
        if (metadata_ok != 0u) {
            /* Fail-closed provisional escalation without polluting vote history */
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

    /* Count existing valid window entries win[0..3] before shift + new combined */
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

    /* Shift sliding window */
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

    /* Aggregate logit margin confidence = mean across the 3 AI channels */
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
    if (mode_replay != 0u) {
        return HEALTH_REPLAY;
    }
    if (boot_run_enable == 0u) {
        return HEALTH_BOOTING;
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
