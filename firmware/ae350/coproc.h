/*
 * coproc.h - AE350 RV32IMAC Biomedical Co-Processors (Pure Fixed-Point C99)
 *
 * Implements the three real-world post-processing engines running on the
 * 800 MHz RV32IMAC core using REG_ACCEL_FC1_0..11 (48 uint8) and
 * REG_RAW_BUF_WIN (2048 INT16):
 *   1. ECG (250 Hz, 8.192 s): Pan-Tompkins R-peak detector + 12 HRV/RR/SQI
 *      features + 2-window context + residual 17->24->5 fusion MLP +
 *      cost-sensitive AFib bias + clinical HR/pause escalation + SQI OOD gate.
 *   2. EEG (64 Hz, 32.0 s): Causal Running-RMS Gain Normalization (40-ep median)
 *      + 0-lag Causal GRU (H=48) + Fixed-Lag L=4 BiGRU (H=48, 24-ep sliding
 *      window) + HMM causal-forward fallback over (fc1[48] + logits[5]).
 *   3. EMG (4-ch 4x512 @ 500 Hz): Mode 0 zero-label EMA logit centering,
 *      Mode 1 cosine-prototype (fc1[48]), Mode 2 closed-form Cholesky
 *      dual-ridge (54->6, <0.05 ms fit, <0.01 ms infer).
 */

#ifndef COPROC_H
#define COPROC_H

#include <stdint.h>

#define COPROC_FC1_DIM          48u
#define COPROC_RAW_LEN          2048u

/* ECG constants */
#define ECG_N_CLASSES           5u
#define ECG_RR_FEATS            12u
#define ECG_MLP_IN              17u
#define ECG_MLP_HIDDEN          24u

/* EEG constants */
#define EEG_N_CLASSES           5u
#define EEG_IN_DIM              53u
#define EEG_GRU_HIDDEN          48u
#define EEG_RMS_WIN             40u
#define EEG_BIGRU_WIN           24u
#define EEG_BIGRU_LAG           4u

#define EEG_DEC_RAW             0u
#define EEG_DEC_HMM             1u
#define EEG_DEC_CAUSAL_GRU      2u
#define EEG_DEC_BIGRU_L4        3u

/* EMG adaptation modes */
#define EMG_N_CLASSES           6u
#define EMG_FEAT_DIM            54u
#define EMG_MAX_CAL_SAMPLES     30u

#define EMG_CAL_OFF             0u
#define EMG_CAL_CENTER          1u
#define EMG_CAL_PROTO           2u
#define EMG_CAL_RIDGE           3u

/* ── ECG Co-Processor State ─────────────────────────────────────────────── */
typedef struct {
    int32_t  rr_feats_q10[ECG_RR_FEATS]; /* Latest Pan-Tompkins 12 features (Q10) */
    int32_t  prev_rr_q10[ECG_RR_FEATS];  /* Previous window RR features (Q10) */
    int32_t  prev_lg_q12[ECG_N_CLASSES]; /* Previous window normalized logits (Q12) */
    int32_t  fused_q12[ECG_N_CLASSES];   /* Latest fused scores (Q12) */
    uint16_t hr_bpm_x10;                 /* Heart rate in 0.1 bpm units */
    uint16_t rr_max_ms;                  /* Max detected RR interval (ms) */
    uint16_t sqi_x10;                    /* Pan-Tompkins peak SNR in 0.1 units */
    uint8_t  n_beats;                    /* R-peaks detected in 8.192 s window */
    uint8_t  has_prev;                   /* 1 once >= 1 prior window buffered */
    uint8_t  sqi_ood;                    /* 1 if SQI / beat-count OOD tripped */
    uint8_t  crit_override;              /* 1 if HR<40, HR>150, or pause>2500ms */
    uint8_t  pred_class;                 /* Final ECG rhythm class (0..4) */
    uint8_t  enabled;                    /* 1 to run MLP/PT fusion (default 1) */
} ecg_coproc_state_t;

/* ── EEG Co-Processor State ─────────────────────────────────────────────── */
typedef struct {
    uint16_t rms_ring_q8[EEG_RMS_WIN];   /* Causal running-RMS ring (Q8 counts) */
    uint8_t  rms_head;
    uint8_t  rms_count;
    uint16_t last_rms_scale_q12;         /* Latest causal gain scale (Q12, 4096=1.0) */

    int16_t  h_causal_q12[EEG_GRU_HIDDEN]; /* 0-lag Causal GRU recurrent state */
    int32_t  hmm_log_alpha_q12[EEG_N_CLASSES];
    uint8_t  hmm_init;

    /* 24-epoch sliding ring for Fixed-Lag L=4 BiGRU */
    int16_t  ring_x_q10[EEG_BIGRU_WIN][EEG_IN_DIM];
    int16_t  ring_lg_q10[EEG_BIGRU_WIN][EEG_N_CLASSES];
    uint8_t  ring_head;                  /* Next write slot (0..23) */
    uint8_t  ring_count;                 /* Valid epochs buffered (0..24) */

    int32_t  live_scores_q12[EEG_N_CLASSES];
    int32_t  hypno_scores_q12[EEG_N_CLASSES];
    uint8_t  live_class;                 /* 0-lag real-time stage (0..4) */
    uint8_t  hypno_class;                /* Finalized lag-4 hypnogram stage (0..4) */
    uint8_t  hypno_valid;                /* 1 once >= EEG_BIGRU_LAG+1 epochs seen */
    uint8_t  decoder_mode;               /* EEG_DEC_* */
} eeg_coproc_state_t;

/* ── EMG Co-Processor State ─────────────────────────────────────────────── */
typedef struct {
    uint8_t  mode;                       /* EMG_CAL_OFF / CENTER / PROTO / RIDGE */
    uint8_t  ema_init;
    int32_t  ema_lg_q8[EMG_N_CLASSES];   /* Zero-label running EMA logit mean (Q8) */

    /* User calibration capture buffer (up to 30 frames = 5 trials x 6 classes) */
    uint8_t  cal_fc1[EMG_MAX_CAL_SAMPLES][COPROC_FC1_DIM];
    int8_t   cal_lg[EMG_MAX_CAL_SAMPLES][EMG_N_CLASSES];
    uint8_t  cal_y[EMG_MAX_CAL_SAMPLES];
    uint8_t  cal_count;
    uint8_t  cal_per_class[EMG_N_CLASSES];
    uint8_t  fitted;                     /* 1 once proto & ridge weights fitted */

    /* Fitted Cosine-Prototype parameters */
    int16_t  mu_all_q8[COPROC_FC1_DIM];
    int16_t  proto_q12[EMG_N_CLASSES][COPROC_FC1_DIM];
    int32_t  cal_lg_mu_q8[EMG_N_CLASSES];
    int32_t  cal_lg_std_q8;

    /* Fitted Dual-Ridge primal head W[54][6] (Q12) */
    int32_t  ridge_w_q12[EMG_FEAT_DIM][EMG_N_CLASSES];

    /* Latest live frame cached for CLI `cal capture <cls>` */
    uint8_t  last_fc1[COPROC_FC1_DIM];
    int8_t   last_lg[EMG_N_CLASSES];
    uint8_t  has_last_frame;
    uint8_t  pred_class;
    int32_t  scores_q12[EMG_N_CLASSES];
} emg_coproc_state_t;

/* Combined co-processor container inside fw_context_t */
typedef struct {
    ecg_coproc_state_t ecg;
    eeg_coproc_state_t eeg;
    emg_coproc_state_t emg;
} coproc_state_t;

/* ── Public API ─────────────────────────────────────────────────────────── */
void     coproc_init(coproc_state_t *cp);
void     coproc_epoch_clear(coproc_state_t *cp);

/* Fixed-point math utilities (exported for unit tests) */
uint32_t coproc_isqrt64(uint64_t x);
int16_t  coproc_sigmoid_q12(int32_t x_q12);
int16_t  coproc_tanh_q12(int32_t x_q12);

/* ECG Pan-Tompkins + 12-feat + 2-win Fusion MLP + SQI OOD */
void     coproc_ecg_pan_tompkins(const int16_t raw[COPROC_RAW_LEN],
                                 int32_t out_feats_q10[ECG_RR_FEATS]);
uint8_t  coproc_ecg_process(ecg_coproc_state_t *st,
                            const int16_t raw[COPROC_RAW_LEN],
                            uint8_t has_raw,
                            const int8_t hw_logits[6],
                            int8_t out_logits[6]);

/* EEG Causal Running-RMS + Causal GRU (0-lag) + Fixed-Lag L=4 BiGRU */
uint16_t coproc_eeg_rms_update(eeg_coproc_state_t *st,
                               const int16_t raw[COPROC_RAW_LEN]);
void     coproc_eeg_rms_apply(const int16_t raw[COPROC_RAW_LEN],
                              int16_t out[COPROC_RAW_LEN],
                              uint16_t scale_q12);
uint8_t  coproc_eeg_process(eeg_coproc_state_t *st,
                            const uint8_t fc1[COPROC_FC1_DIM],
                            const int8_t hw_logits[6],
                            int8_t out_logits[6]);

/* EMG 0-label centering + 1/2-trial Cosine-Proto & Cholesky Dual-Ridge */
void     coproc_emg_cal_reset(emg_coproc_state_t *st);
int      coproc_emg_cal_add(emg_coproc_state_t *st, uint8_t label,
                            const uint8_t fc1[COPROC_FC1_DIM],
                            const int8_t hw_logits[6]);
int      coproc_emg_cal_fit(emg_coproc_state_t *st);
uint8_t  coproc_emg_process(emg_coproc_state_t *st,
                            const uint8_t fc1[COPROC_FC1_DIM],
                            const int8_t hw_logits[6],
                            int8_t out_logits[6]);

#endif /* COPROC_H */
