/*
 * coproc.c - Pure Fixed-Point C99 Biomedical Co-Processors for AE350 RV32IMAC
 *
 * Zero libm / zero libgcc soft-float dependency: uses RV32M hardware 32-bit
 * integer multiply/divide + 64-bit accumulators + 65-entry Q12 sigmoid LUT.
 */

#include "coproc.h"
#include "coproc_weights.h"

/* Shared static scratch union in DTCM .bss (reused across ECG/EEG/EMG -> 16 KB) */
static union {
    struct {
        int16_t  hp_q2[COPROC_RAW_LEN];   /* 4 KB */
        uint32_t mwi_q4[COPROC_RAW_LEN];  /* 8 KB */
    } ecg;
    struct {
        int16_t  h_fwd_q12[EEG_BIGRU_WIN][EEG_GRU_HIDDEN]; /* 2.3 KB */
        int16_t  proj_seq_q12[EEG_BIGRU_WIN][EEG_GRU_HIDDEN]; /* 2.3 KB */
    } eeg;
    struct {
        int16_t  z_q12[EMG_MAX_CAL_SAMPLES][EMG_FEAT_DIM]; /* 3.2 KB */
        int32_t  L_q12[EMG_MAX_CAL_SAMPLES][EMG_MAX_CAL_SAMPLES]; /* 3.6 KB */
        int32_t  alpha_q12[EMG_MAX_CAL_SAMPLES];           /* 120 B */
        int32_t  y_q12[EMG_MAX_CAL_SAMPLES];               /* 120 B */
    } emg;
} g_cp_scratch;

/* ── Fixed-Point Math Primitives (Zero libgcc / Zero libm) ──────────────── */
static uint64_t udiv64_u32(uint64_t num, uint32_t den)
{
    uint64_t q = 0ULL;
    uint64_t rem = 0ULL;
    uint32_t b;

    if (den == 0u) {
        return 0ULL;
    }
    if ((num >> 32) == 0ULL) {
        return (uint64_t)((uint32_t)num / den);
    }
    for (b = 0u; b < 64u; b++) {
        rem = (rem << 1) | ((num >> 63) & 1ULL);
        num <<= 1;
        q <<= 1;
        if (rem >= (uint64_t)den) {
            rem -= (uint64_t)den;
            q |= 1ULL;
        }
    }
    return q;
}

static int32_t sdiv64_i32(int64_t num, int32_t den)
{
    uint64_t unum;
    uint32_t uden;
    uint64_t uq;
    int neg = 0;

    if (den == 0) {
        return 0;
    }
    if (num < 0) {
        neg = !neg;
        unum = (uint64_t)(-num);
    } else {
        unum = (uint64_t)num;
    }
    if (den < 0) {
        neg = !neg;
        uden = (uint32_t)(-den);
    } else {
        uden = (uint32_t)den;
    }
    uq = udiv64_u32(unum, uden);
    return neg ? -(int32_t)uq : (int32_t)uq;
}

/* Dot product of a 6-bit packed signed weight row (4 weights / 3 bytes) with int16 vector */
static int64_t dot_q6_i16(const uint8_t *w_q6, const int16_t *x, uint32_t n_groups4)
{
    int64_t acc = 0;
    uint32_t g;
    for (g = 0u; g < n_groups4; g++) {
        uint32_t p = g * 3u;
        uint32_t v = ((uint32_t)w_q6[p]) |
                     (((uint32_t)w_q6[p + 1u]) << 8) |
                     (((uint32_t)w_q6[p + 2u]) << 16);
        int32_t w0 = ((int32_t)(v << 26)) >> 26;
        int32_t w1 = ((int32_t)(v << 20)) >> 26;
        int32_t w2 = ((int32_t)(v << 14)) >> 26;
        int32_t w3 = ((int32_t)(v <<  8)) >> 26;
        uint32_t xi = g * 4u;
        acc += (int64_t)(w0 * (int32_t)x[xi + 0u] +
                         w1 * (int32_t)x[xi + 1u] +
                         w2 * (int32_t)x[xi + 2u] +
                         w3 * (int32_t)x[xi + 3u]);
    }
    return acc;
}

uint32_t coproc_isqrt64(uint64_t x)
{
    uint64_t res = 0ULL;
    uint64_t bit = 1ULL << 62;

    while (bit > x) {
        bit >>= 2;
    }
    while (bit != 0ULL) {
        if (x >= (res + bit)) {
            x -= res + bit;
            res = (res >> 1) + bit;
        } else {
            res >>= 1;
        }
        bit >>= 2;
    }
    return (uint32_t)res;
}

/* Exact 65-entry sigmoid LUT for x in [-8.0, +8.0] at step 0.25 (Q12: 4096 = 1.0) */
static const int16_t g_sigmoid_q12[65] = {
       1,    2,    2,    3,    4,    5,    6,    8,
      10,   13,   17,   22,   28,   36,   46,   58,
      74,   94,  120,  153,  194,  246,  311,  391,
     488,  606,  747,  912, 1102, 1314, 1546, 1793,
    2048,
    2303, 2550, 2782, 2994, 3184, 3349, 3490, 3608,
    3705, 3785, 3850, 3902, 3943, 3976, 4002, 4022,
    4038, 4050, 4060, 4068, 4074, 4079, 4083, 4086,
    4088, 4090, 4091, 4092, 4093, 4094, 4094, 4095
};

int16_t coproc_sigmoid_q12(int32_t x_q12)
{
    int32_t shifted;
    int32_t idx;
    int32_t frac;
    int32_t y0;
    int32_t y1;

    if (x_q12 <= -32768) {
        return 1;
    }
    if (x_q12 >= 32768) {
        return 4095;
    }
    shifted = x_q12 + 32768;          /* [0 .. 65536], step 1024 = 0.25 */
    idx     = shifted >> 10;          /* 0 .. 64 */
    frac    = shifted & 1023;         /* 0 .. 1023 */
    if (idx >= 64) {
        return 4095;
    }
    y0 = (int32_t)g_sigmoid_q12[idx];
    y1 = (int32_t)g_sigmoid_q12[idx + 1];
    return (int16_t)(y0 + (((y1 - y0) * frac) >> 10));
}

int16_t coproc_tanh_q12(int32_t x_q12)
{
    int32_t s = (int32_t)coproc_sigmoid_q12(x_q12 * 2);
    return (int16_t)((s * 2) - 4096);
}

static int32_t clamp_i32(int32_t v, int32_t lo, int32_t hi)
{
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

static uint8_t argmax_i32(const int32_t *arr, uint32_t n)
{
    uint32_t i;
    uint8_t best = 0u;
    int32_t best_v = arr[0];
    for (i = 1u; i < n; i++) {
        if (arr[i] > best_v) {
            best_v = arr[i];
            best   = (uint8_t)i;
        }
    }
    return best;
}

/* Convert Q12 class scores back to signed INT8 logits [-127, 127] preserving argmax & relative gaps */
static void scores_q12_to_i8(const int32_t *scores_q12, uint32_t n_active, int8_t out[6])
{
    uint32_t i;
    int32_t max_abs = 1;
    for (i = 0u; i < n_active; i++) {
        int32_t a = (scores_q12[i] < 0) ? -scores_q12[i] : scores_q12[i];
        if (a > max_abs) {
            max_abs = a;
        }
    }
    for (i = 0u; i < 6u; i++) {
        if (i < n_active) {
            int32_t scaled;
            if (max_abs > (127 * 128)) {
                scaled = sdiv64_i32((int64_t)scores_q12[i] * 120LL, max_abs);
            } else {
                scaled = scores_q12[i] >> 7; /* Q12 -> ~Q5 (~32 counts per 1.0) */
            }
            out[i] = (int8_t)clamp_i32(scaled, -127, 127);
        } else {
            out[i] = -127;
        }
    }
}

/* Zero-RAM exact order statistic on uint32_t array via binary search over value range */
static uint32_t u32_percentile_zero_ram(const uint32_t *arr, uint32_t n, uint32_t rank)
{
    uint32_t lo = arr[0];
    uint32_t hi = arr[0];
    uint32_t i;

    for (i = 1u; i < n; i++) {
        if (arr[i] < lo) lo = arr[i];
        if (arr[i] > hi) hi = arr[i];
    }
    while (lo < hi) {
        uint32_t mid = lo + ((hi - lo) >> 1);
        uint32_t cnt = 0u;
        for (i = 0u; i < n; i++) {
            if (arr[i] <= mid) {
                cnt++;
            }
        }
        if (cnt > rank) {
            hi = mid;
        } else {
            lo = mid + 1u;
        }
    }
    return lo;
}

static void sort_i32_small(int32_t *a, uint32_t n)
{
    uint32_t i, j;
    for (i = 1u; i < n; i++) {
        int32_t key = a[i];
        j = i;
        while ((j > 0u) && (a[j - 1u] > key)) {
            a[j] = a[j - 1u];
            j--;
        }
        a[j] = key;
    }
}

/* =========================================================================
 * 1. ECG Pan-Tompkins R-Peak Detector + 12-Feat + 2-Win Fusion MLP
 * ========================================================================= */
void coproc_ecg_pan_tompkins(const int16_t raw[COPROC_RAW_LEN],
                             int32_t out_feats_q10[ECG_RR_FEATS])
{
    int16_t  *hp_q2  = g_cp_scratch.ecg.hp_q2;
    uint32_t *mwi_q4 = g_cp_scratch.ecg.mwi_q4;
    const int32_t win_hp  = 37;
    const int32_t pad_hp  = 18;
    const int32_t win_mwi = 30;
    const int32_t pad_ml  = 15;
    const int32_t pad_mr  = 14;
    const int32_t refrac  = 55;
    int32_t sum = 0;
    int32_t n;
    uint64_t sq_sum = 0ULL;
    uint32_t p95;
    uint32_t med;
    uint32_t thr;
    int16_t  peaks[64];
    uint32_t n_peaks = 0u;
    int32_t  i;
    uint32_t sqi_q10;

    /* 1. High-pass: subtract 37-tap edge-padded boxcar moving average -> Q2 */
    for (n = -pad_hp; n <= pad_hp; n++) {
        int32_t idx = (n < 0) ? 0 : n;
        sum += (int32_t)raw[idx];
    }
    for (n = 0; n < (int32_t)COPROC_RAW_LEN; n++) {
        int32_t diff = ((int32_t)raw[n] * win_hp) - sum;
        hp_q2[n] = (int16_t)((diff * 4) / win_hp);
        {
            int32_t rm_idx  = n - pad_hp;
            int32_t add_idx = n + pad_hp + 1;
            if (rm_idx < 0) rm_idx = 0;
            if (add_idx >= (int32_t)COPROC_RAW_LEN) add_idx = (int32_t)COPROC_RAW_LEN - 1;
            sum += (int32_t)raw[add_idx] - (int32_t)raw[rm_idx];
        }
    }

    /* 2 & 3. 5-point derivative squared + 30-tap moving window integration -> Q4 */
    {
        uint32_t sq_ring[32];
        uint32_t rhead = 0u;
        int32_t k;

        /* Pre-fill sliding window for n = 0 (indices -15..14 clamped to [0..2047]) */
        sq_sum = 0ULL;
        for (k = 0; k < win_mwi; k++) {
            int32_t idx = k - pad_ml;
            uint32_t sq_v = 0u;
            if (idx < 0) idx = 0;
            if ((idx >= 2) && (idx < (int32_t)COPROC_RAW_LEN - 2)) {
                int32_t d = (2 * (int32_t)hp_q2[idx + 2] + (int32_t)hp_q2[idx + 1] -
                             (int32_t)hp_q2[idx - 1] - 2 * (int32_t)hp_q2[idx - 2]) / 8;
                sq_v = (uint32_t)(d * d);
            }
            sq_ring[k] = sq_v;
            sq_sum += (uint64_t)sq_v;
        }
        rhead = 0u;
        for (n = 0; n < (int32_t)COPROC_RAW_LEN; n++) {
            int32_t add_idx = n + pad_mr + 1;
            uint32_t sq_new = 0u;
            mwi_q4[n] = (uint32_t)udiv64_u32(sq_sum, (uint32_t)win_mwi);
            if (add_idx >= (int32_t)COPROC_RAW_LEN) add_idx = (int32_t)COPROC_RAW_LEN - 1;
            if ((add_idx >= 2) && (add_idx < (int32_t)COPROC_RAW_LEN - 2)) {
                int32_t d = (2 * (int32_t)hp_q2[add_idx + 2] + (int32_t)hp_q2[add_idx + 1] -
                             (int32_t)hp_q2[add_idx - 1] - 2 * (int32_t)hp_q2[add_idx - 2]) / 8;
                sq_new = (uint32_t)(d * d);
            }
            sq_sum = sq_sum + (uint64_t)sq_new - (uint64_t)sq_ring[rhead];
            sq_ring[rhead] = sq_new;
            rhead++;
            if (rhead >= (uint32_t)win_mwi) {
                rhead = 0u;
            }
        }
    }

    /* 4. Exact p95 & median of mwi_q4 (0 extra bytes!) */
    p95 = u32_percentile_zero_ram(mwi_q4, COPROC_RAW_LEN, 1945u);
    med = u32_percentile_zero_ram(mwi_q4, COPROC_RAW_LEN, 1024u);
    thr = (uint32_t)udiv64_u32((uint64_t)p95 * 28ULL + (uint64_t)med * 50ULL, 100u);
    if (thr < 1u) thr = 1u;

    /* Pass 1: primary adaptive peak detection with 220 ms refractory */
    i = 2;
    while (i < (int32_t)COPROC_RAW_LEN - 2) {
        if ((mwi_q4[i] > thr) && (mwi_q4[i] >= mwi_q4[i - 1]) && (mwi_q4[i] >= mwi_q4[i + 1])) {
            int32_t w0 = (i > 15) ? (i - 15) : 0;
            int32_t w1 = ((i + 15) < (int32_t)COPROC_RAW_LEN) ? (i + 15) : ((int32_t)COPROC_RAW_LEN - 1);
            int32_t mwi_idx = w0;
            int32_t k;
            int32_t r0, r1, r_idx;
            int32_t best_abs = -1;

            for (k = w0 + 1; k <= w1; k++) {
                if (mwi_q4[k] > mwi_q4[mwi_idx]) {
                    mwi_idx = k;
                }
            }
            r0 = (mwi_idx > 12) ? (mwi_idx - 12) : 0;
            r1 = ((mwi_idx + 12) < (int32_t)COPROC_RAW_LEN) ? (mwi_idx + 12) : ((int32_t)COPROC_RAW_LEN - 1);
            r_idx = r0;
            for (k = r0; k <= r1; k++) {
                int32_t a = (hp_q2[k] < 0) ? -(int32_t)hp_q2[k] : (int32_t)hp_q2[k];
                if (a > best_abs) {
                    best_abs = a;
                    r_idx = k;
                }
            }
            if ((n_peaks == 0u) || ((r_idx - (int32_t)peaks[n_peaks - 1u]) >= refrac)) {
                if (n_peaks < 64u) {
                    peaks[n_peaks++] = (int16_t)r_idx;
                }
                i = mwi_idx + refrac;
                continue;
            }
        }
        i++;
    }

    /* Pass 2: search-back for missed beats (gap > 1.66 * median_RR) at 0.5 * thr */
    if (n_peaks >= 3u) {
        int32_t rr_tmp[64];
        int32_t med_rr;
        int16_t new_peaks[64];
        uint32_t n_new = 0u;
        uint32_t k;

        for (k = 0u; k < (n_peaks - 1u); k++) {
            rr_tmp[k] = (int32_t)peaks[k + 1u] - (int32_t)peaks[k];
        }
        sort_i32_small(rr_tmp, n_peaks - 1u);
        med_rr = rr_tmp[(n_peaks - 1u) >> 1];

        new_peaks[n_new++] = peaks[0];
        for (k = 1u; k < n_peaks; k++) {
            int32_t prev_p = (int32_t)new_peaks[n_new - 1u];
            int32_t cur_p  = (int32_t)peaks[k];
            int32_t gap    = cur_p - prev_p;
            if (((gap * 100) > (med_rr * 166)) && (gap > (2 * refrac))) {
                int32_t s0 = prev_p + refrac;
                int32_t s1 = cur_p - refrac;
                if (s1 > s0) {
                    int32_t j;
                    int32_t best_j = s0;
                    for (j = s0 + 1; j < s1; j++) {
                        if (mwi_q4[j] > mwi_q4[best_j]) {
                            best_j = j;
                        }
                    }
                    if ((mwi_q4[best_j] * 2u) > thr) {
                        int32_t r0 = (best_j > 12) ? (best_j - 12) : 0;
                        int32_t r1 = ((best_j + 12) < (int32_t)COPROC_RAW_LEN) ? (best_j + 12) : ((int32_t)COPROC_RAW_LEN - 1);
                        int32_t r_idx = r0;
                        int32_t best_abs = -1;
                        for (j = r0; j <= r1; j++) {
                            int32_t a = (hp_q2[j] < 0) ? -(int32_t)hp_q2[j] : (int32_t)hp_q2[j];
                            if (a > best_abs) {
                                best_abs = a;
                                r_idx = j;
                            }
                        }
                        if ((n_new < 64u) && (r_idx > prev_p) && (r_idx < cur_p)) {
                            new_peaks[n_new++] = (int16_t)r_idx;
                        }
                    }
                }
            }
            if ((n_new < 64u) && (cur_p > (int32_t)new_peaks[n_new - 1u])) {
                new_peaks[n_new++] = (int16_t)cur_p;
            }
        }
        n_peaks = n_new;
        for (k = 0u; k < n_peaks; k++) {
            peaks[k] = new_peaks[k];
        }
    }

    /* SQI = min(500.0, p95 / (med + 0.001)) in Q10 */
    {
        if (med == 0u) {
            sqi_q10 = (p95 > 0u) ? (500u * 1024u) : 0u;
        } else {
            uint64_t val = udiv64_u32((uint64_t)p95 << 10, med);
            sqi_q10 = (val > (500ULL * 1024ULL)) ? (500u * 1024u) : (uint32_t)val;
        }
    }

    if (n_peaks < 3u) {
        out_feats_q10[0]  = 70 * 1024;
        out_feats_q10[1]  = 857 * 1024;
        out_feats_q10[2]  = 0;
        out_feats_q10[3]  = 0;
        out_feats_q10[4]  = 0;
        out_feats_q10[5]  = 0;
        out_feats_q10[6]  = 0;
        out_feats_q10[7]  = 0;
        out_feats_q10[8]  = 857 * 1024;
        out_feats_q10[9]  = 857 * 1024;
        out_feats_q10[10] = (int32_t)(n_peaks << 10);
        out_feats_q10[11] = (int32_t)sqi_q10;
        return;
    }

    /* Compute 12 exact RR/HRV features in Q10 (1000/250 Hz = 4 ms/sample exact!) */
    {
        int32_t rr_ms[64];
        int32_t rr_sorted[64];
        uint32_t n_rr = n_peaks - 1u;
        uint32_t k;
        int64_t rr_sum = 0;
        int32_t rr_min = 0x7FFFFFFF;
        int32_t rr_max = 0;
        int32_t rr_mean_q10;
        int32_t rr_med_ms;
        int32_t hr_q10;
        uint64_t var_acc = 0ULL;
        uint32_t rr_std_q10;
        uint64_t drr_sq_acc = 0ULL;
        uint32_t nn50_cnt = 0u;
        uint32_t rmssd_q10 = 0u;
        int32_t  pnn50_q10 = 0;
        int32_t  cv_q10;
        int32_t  rmssd_ratio_q10;
        int32_t  iqr_ratio_q10;

        for (k = 0u; k < n_rr; k++) {
            int32_t ms = ((int32_t)peaks[k + 1u] - (int32_t)peaks[k]) * 4;
            rr_ms[k]     = ms;
            rr_sorted[k] = ms;
            rr_sum      += (int64_t)ms;
            if (ms < rr_min) rr_min = ms;
            if (ms > rr_max) rr_max = ms;
        }
        sort_i32_small(rr_sorted, n_rr);
        rr_mean_q10 = sdiv64_i32(rr_sum << 10, (int32_t)n_rr);
        if ((n_rr & 1u) != 0u) {
            rr_med_ms = rr_sorted[n_rr >> 1];
        } else {
            rr_med_ms = (rr_sorted[(n_rr >> 1) - 1u] + rr_sorted[n_rr >> 1]) / 2;
        }
        {
            int32_t med_clamped = (rr_med_ms < 200) ? 200 : rr_med_ms;
            hr_q10 = clamp_i32(sdiv64_i32(60000LL << 10, med_clamped),
                               25 * 1024, 240 * 1024);
        }

        for (k = 0u; k < n_rr; k++) {
            int64_t d = ((int64_t)rr_ms[k] << 10) - (int64_t)rr_mean_q10;
            var_acc += (uint64_t)(d * d);
        }
        rr_std_q10 = coproc_isqrt64(udiv64_u32(var_acc, n_rr));

        if (n_rr >= 2u) {
            uint32_t n_drr = n_rr - 1u;
            for (k = 0u; k < n_drr; k++) {
                int32_t d = rr_ms[k + 1u] - rr_ms[k];
                int32_t ad = (d < 0) ? -d : d;
                if (ad > 50) {
                    nn50_cnt++;
                }
                drr_sq_acc += (uint64_t)((int64_t)d * (int64_t)d);
            }
            rmssd_q10 = coproc_isqrt64(udiv64_u32(drr_sq_acc << 20, n_drr));
            pnn50_q10 = (int32_t)udiv64_u32((uint64_t)nn50_cnt << 10, n_drr);
        }

        {
            int32_t mean_den = (rr_mean_q10 < 1024) ? 1024 : rr_mean_q10;
            int32_t med_den  = (rr_med_ms < 1) ? 1 : rr_med_ms;
            int32_t q25      = rr_sorted[(n_rr - 1u) / 4u];
            int32_t q75      = rr_sorted[((n_rr - 1u) * 3u) / 4u];
            cv_q10           = sdiv64_i32((int64_t)rr_std_q10 << 10, mean_den);
            rmssd_ratio_q10  = sdiv64_i32((int64_t)rmssd_q10 << 10, mean_den);
            iqr_ratio_q10    = sdiv64_i32((int64_t)(q75 - q25) << 10, med_den);
        }

        out_feats_q10[0]  = hr_q10;
        out_feats_q10[1]  = rr_mean_q10;
        out_feats_q10[2]  = (int32_t)rr_std_q10;
        out_feats_q10[3]  = (int32_t)rmssd_q10;
        out_feats_q10[4]  = pnn50_q10;
        out_feats_q10[5]  = cv_q10;
        out_feats_q10[6]  = rmssd_ratio_q10;
        out_feats_q10[7]  = iqr_ratio_q10;
        out_feats_q10[8]  = rr_min << 10;
        out_feats_q10[9]  = rr_max << 10;
        out_feats_q10[10] = (int32_t)(n_peaks << 10);
        out_feats_q10[11] = (int32_t)sqi_q10;
    }
}

uint8_t coproc_ecg_process(ecg_coproc_state_t *st,
                           const int16_t raw[COPROC_RAW_LEN],
                           uint8_t has_raw,
                           const int8_t hw_logits[6],
                           int8_t out_logits[6])
{
    int32_t lg_q12[ECG_N_CLASSES];
    int32_t lg_ctx[ECG_N_CLASSES];
    int32_t rr_ctx[ECG_RR_FEATS];
    int32_t x_in[ECG_MLP_IN];
    int32_t h1[ECG_MLP_HIDDEN];
    uint32_t i, j;

    for (i = 0u; i < 6u; i++) {
        out_logits[i] = hw_logits[i];
    }
    st->sqi_ood       = 0u;
    st->crit_override = 0u;

    for (i = 0u; i < ECG_N_CLASSES; i++) {
        lg_q12[i] = (int32_t)hw_logits[i] * ECG_W_LOGIT_INV_STD_Q12;
    }

    if ((st->enabled == 0u) || (has_raw == 0u)) {
        st->pred_class = argmax_i32(lg_q12, ECG_N_CLASSES);
        return st->pred_class;
    }

    coproc_ecg_pan_tompkins(raw, st->rr_feats_q10);
    st->hr_bpm_x10 = (uint16_t)((st->rr_feats_q10[0] * 10) >> 10);
    st->rr_max_ms  = (uint16_t)(st->rr_feats_q10[9] >> 10);
    st->n_beats    = (uint8_t)(st->rr_feats_q10[10] >> 10);
    st->sqi_x10    = (uint16_t)((st->rr_feats_q10[11] * 10) >> 10);

    /* ECG SQI OOD check (always active when raw ECG window is present) */
    if ((st->rr_feats_q10[11] < ECG_W_SQI_MIN_Q10) ||
        (st->n_beats < ECG_W_MIN_BEATS) ||
        (st->n_beats > ECG_W_MAX_BEATS)) {
        st->sqi_ood = 1u;
    }

    /* 2-window (16.38 s) context averaging */
    for (i = 0u; i < ECG_N_CLASSES; i++) {
        lg_ctx[i] = (st->has_prev != 0u) ? ((lg_q12[i] + st->prev_lg_q12[i]) / 2) : lg_q12[i];
        st->prev_lg_q12[i] = lg_q12[i];
    }
    for (i = 0u; i < ECG_RR_FEATS; i++) {
        rr_ctx[i] = (st->has_prev != 0u) ? ((st->rr_feats_q10[i] + st->prev_rr_q10[i]) / 2) : st->rr_feats_q10[i];
        st->prev_rr_q10[i] = st->rr_feats_q10[i];
    }
    st->has_prev = 1u;

    /* Pack standardized 17-dim input [lg_ctx[5], rr_n[12]] in Q12 */
    for (i = 0u; i < ECG_N_CLASSES; i++) {
        x_in[i] = lg_ctx[i];
    }
    for (i = 0u; i < ECG_RR_FEATS; i++) {
        int64_t diff = (int64_t)rr_ctx[i] - (int64_t)g_ecg_rr_mean_q10[i];
        int32_t z = (int32_t)((diff * (int64_t)g_ecg_rr_inv_std_q12[i]) >> 10);
        x_in[ECG_N_CLASSES + i] = clamp_i32(z, -6 * 4096, 6 * 4096);
    }

    /* Residual MLP: out = lg_ctx + W2 * ReLU(W1 * x_in + b1) + b2 */
    for (j = 0u; j < ECG_MLP_HIDDEN; j++) {
        int64_t acc = 0;
        for (i = 0u; i < ECG_MLP_IN; i++) {
            acc += (int64_t)g_ecg_mlp_w1[j][i] * (int64_t)x_in[i];
        }
        {
            int32_t v = (int32_t)((acc * (int64_t)g_ecg_mlp_w1_scale_q16[j]) >> 16) +
                        (int32_t)g_ecg_mlp_b1_q12[j];
            h1[j] = (v > 0) ? v : 0;
        }
    }
    for (i = 0u; i < ECG_N_CLASSES; i++) {
        int64_t acc = 0;
        for (j = 0u; j < ECG_MLP_HIDDEN; j++) {
            acc += (int64_t)g_ecg_mlp_w2[i][j] * (int64_t)h1[j];
        }
        st->fused_q12[i] = lg_ctx[i] +
                           (int32_t)((acc * (int64_t)g_ecg_mlp_w2_scale_q16[i]) >> 16) +
                           (int32_t)g_ecg_mlp_b2_q12[i];
    }

    /* Cost-sensitive AFib sensitivity bias */
    st->fused_q12[1] += ECG_W_AFIB_BIAS_Q12;

    st->pred_class = argmax_i32(st->fused_q12, ECG_N_CLASSES);
    if (COPROC_WEIGHTS_TRAINED != 0u) {
        scores_q12_to_i8(st->fused_q12, ECG_N_CLASSES, out_logits);
    }

    /* Clinical severity escalation rules */
    if ((st->pred_class == 2u) && (st->rr_feats_q10[0] < ECG_W_BRADY_CRIT_HR_Q10)) {
        st->crit_override = 1u;
    } else if ((st->pred_class == 3u) && (st->rr_feats_q10[0] > ECG_W_TACHY_CRIT_HR_Q10)) {
        st->crit_override = 1u;
    } else if ((st->pred_class == 4u) && (st->rr_feats_q10[9] > ECG_W_PAUSE_CRIT_MS_Q10)) {
        st->crit_override = 1u;
    }

    return st->pred_class;
}

/* =========================================================================
 * 2. EEG Causal Running-RMS + Causal GRU (0-Lag) + Fixed-Lag L=4 BiGRU
 * ========================================================================= */
uint16_t coproc_eeg_rms_update(eeg_coproc_state_t *st,
                               const int16_t raw[COPROC_RAW_LEN])
{
    uint64_t sum_sq = 0ULL;
    uint32_t i;
    uint32_t rms_q8;
    int32_t  sorted[EEG_RMS_WIN];
    uint32_t cnt;
    int32_t  med_q8;
    int32_t  ref_q8;
    int32_t  scale_q12;

    for (i = 0u; i < COPROC_RAW_LEN; i++) {
        int32_t v = (int32_t)raw[i];
        sum_sq += (uint64_t)((int64_t)v * (int64_t)v);
    }
    /* rms_q8 = sqrt((sum_sq / 2048) * 65536) = sqrt(sum_sq << 5) */
    rms_q8 = coproc_isqrt64(sum_sq << 5);
    if (rms_q8 > 65535u) rms_q8 = 65535u;

    st->rms_ring_q8[st->rms_head] = (uint16_t)rms_q8;
    st->rms_head = (uint8_t)((st->rms_head + 1u) % EEG_RMS_WIN);
    if (st->rms_count < EEG_RMS_WIN) {
        st->rms_count++;
    }

    cnt = (uint32_t)st->rms_count;
    for (i = 0u; i < cnt; i++) {
        sorted[i] = (int32_t)st->rms_ring_q8[i];
    }
    sort_i32_small(sorted, cnt);
    if ((cnt & 1u) != 0u) {
        med_q8 = sorted[cnt >> 1];
    } else {
        med_q8 = (sorted[(cnt >> 1) - 1u] + sorted[cnt >> 1]) / 2;
    }

    ref_q8 = (med_q8 < EEG_W_RMS_MIN_REF_Q8) ? EEG_W_RMS_MIN_REF_Q8 : med_q8;
    scale_q12 = sdiv64_i32((int64_t)EEG_W_RMS_TARGET_Q8 * 4096LL, ref_q8);
    scale_q12 = clamp_i32(scale_q12, EEG_W_RMS_SCALE_MIN_Q12, EEG_W_RMS_SCALE_MAX_Q12);
    st->last_rms_scale_q12 = (uint16_t)scale_q12;
    return st->last_rms_scale_q12;
}

void coproc_eeg_rms_apply(const int16_t raw[COPROC_RAW_LEN],
                          int16_t out[COPROC_RAW_LEN],
                          uint16_t scale_q12)
{
    uint32_t i;
    for (i = 0u; i < COPROC_RAW_LEN; i++) {
        int32_t prod = (int32_t)raw[i] * (int32_t)scale_q12;
        int32_t rounded = (prod >= 0) ? ((prod + 2048) >> 12) : -(((-prod) + 2048) >> 12);
        out[i] = (int16_t)clamp_i32(rounded, -2048, 2047);
    }
}

/* Linear(53->48, Q6 packed) + LayerNorm(48) + ReLU in Q12 */
static void eeg_proj_ln_relu(const eeg_gru_params_t *p,
                             const int16_t x_q10[EEG_IN_DIM],
                             int16_t out_q12[EEG_GRU_HIDDEN])
{
    int16_t x_pad[56];
    int32_t y[EEG_GRU_HIDDEN];
    int64_t sum = 0;
    int32_t mean;
    uint64_t var_acc = 0ULL;
    uint32_t sd;
    uint32_t i, j;

    for (i = 0u; i < EEG_IN_DIM; i++) {
        x_pad[i] = x_q10[i];
    }
    x_pad[53] = 0; x_pad[54] = 0; x_pad[55] = 0;

    for (j = 0u; j < EEG_GRU_HIDDEN; j++) {
        int64_t acc = dot_q6_i16(&p->proj_w_q6[j * EEG_PROJ_ROW_BYTES_Q6], x_pad, 14u);
        /* acc is Q10 * Q6_int; multiply by scale_q16[j] -> Q26; >> 14 gives Q12 */
        y[j] = (int32_t)((acc * (int64_t)p->proj_w_scale_q16[j]) >> 14) + (int32_t)p->proj_b_q12[j];
        sum += (int64_t)y[j];
    }

    mean = sdiv64_i32(sum, (int32_t)EEG_GRU_HIDDEN);
    for (j = 0u; j < EEG_GRU_HIDDEN; j++) {
        int64_t d = (int64_t)(y[j] - mean);
        var_acc += (uint64_t)(d * d);
    }
    /* eps = 1e-5 in Q12^2 = ~168; clamp sd >= 16 */
    sd = coproc_isqrt64(udiv64_u32(var_acc, EEG_GRU_HIDDEN) + 168ULL);
    if (sd < 16u) sd = 16u;

    for (j = 0u; j < EEG_GRU_HIDDEN; j++) {
        int32_t norm_q12 = sdiv64_i32((int64_t)(y[j] - mean) << 12, (int32_t)sd);
        int32_t v = (int32_t)(((int64_t)norm_q12 * (int64_t)p->ln_w_q12[j]) >> 12) +
                    (int32_t)p->ln_b_q12[j];
        out_q12[j] = (int16_t)clamp_i32((v > 0) ? v : 0, 0, 32767);
    }
}

/* Single GRU step in Q12 (Q6 packed matrices + per-row Q16 scales, PyTorch gate order r,z,n) */
static void eeg_gru_step_q12(const uint8_t *w_ih_q6, const int16_t *b_ih, const uint16_t *ih_scale_q16,
                             const uint8_t *w_hh_q6, const int16_t *b_hh, const uint16_t *hh_scale_q16,
                             const int16_t x_q12[EEG_GRU_HIDDEN],
                             int16_t h_q12[EEG_GRU_HIDDEN])
{
    int16_t h_next[EEG_GRU_HIDDEN];
    uint32_t j;

    for (j = 0u; j < EEG_GRU_HIDDEN; j++) {
        uint32_t jz = j + EEG_GRU_HIDDEN;
        uint32_t jn = j + (2u * EEG_GRU_HIDDEN);
        int64_t ir  = dot_q6_i16(&w_ih_q6[j  * EEG_GRU_ROW_BYTES_Q6], x_q12, 12u);
        int64_t iz  = dot_q6_i16(&w_ih_q6[jz * EEG_GRU_ROW_BYTES_Q6], x_q12, 12u);
        int64_t in_ = dot_q6_i16(&w_ih_q6[jn * EEG_GRU_ROW_BYTES_Q6], x_q12, 12u);
        int64_t hr  = dot_q6_i16(&w_hh_q6[j  * EEG_GRU_ROW_BYTES_Q6], h_q12, 12u);
        int64_t hz  = dot_q6_i16(&w_hh_q6[jz * EEG_GRU_ROW_BYTES_Q6], h_q12, 12u);
        int64_t hn  = dot_q6_i16(&w_hh_q6[jn * EEG_GRU_ROW_BYTES_Q6], h_q12, 12u);
        {
            int32_t gir = (int32_t)((ir  * (int64_t)ih_scale_q16[j ]) >> 16) + (int32_t)b_ih[j ];
            int32_t giz = (int32_t)((iz  * (int64_t)ih_scale_q16[jz]) >> 16) + (int32_t)b_ih[jz];
            int32_t gin = (int32_t)((in_ * (int64_t)ih_scale_q16[jn]) >> 16) + (int32_t)b_ih[jn];
            int32_t ghr = (int32_t)((hr  * (int64_t)hh_scale_q16[j ]) >> 16) + (int32_t)b_hh[j ];
            int32_t ghz = (int32_t)((hz  * (int64_t)hh_scale_q16[jz]) >> 16) + (int32_t)b_hh[jz];
            int32_t ghn = (int32_t)((hn  * (int64_t)hh_scale_q16[jn]) >> 16) + (int32_t)b_hh[jn];

            int32_t r_g = (int32_t)coproc_sigmoid_q12(gir + ghr);
            int32_t z_g = (int32_t)coproc_sigmoid_q12(giz + ghz);
            int32_t n_g = (int32_t)coproc_tanh_q12(gin + (int32_t)(((int64_t)r_g * (int64_t)ghn) >> 12));
            int32_t hn_v = (int32_t)((((int64_t)(4096 - z_g) * (int64_t)n_g) +
                                      ((int64_t)z_g * (int64_t)h_q12[j])) >> 12);
            h_next[j] = (int16_t)clamp_i32(hn_v, -4096, 4096);
        }
    }
    for (j = 0u; j < EEG_GRU_HIDDEN; j++) {
        h_q12[j] = h_next[j];
    }
}

static void eeg_hmm_step(eeg_coproc_state_t *st, const int32_t lg_q12[EEG_N_CLASSES])
{
    int32_t next_a[EEG_N_CLASSES];
    int32_t max_a = -0x3FFFFFFF;
    uint32_t c, p;

    for (c = 0u; c < EEG_N_CLASSES; c++) {
        int32_t emit = (int32_t)(((int64_t)lg_q12[c] * (int64_t)EEG_W_HMM_INV_TEMP_Q12) >> 12) -
                       (int32_t)g_eeg_hmm_prior_pen_q12[c];
        if (st->hmm_init == 0u) {
            next_a[c] = (int32_t)g_eeg_hmm_log_init_q12[c] + emit;
        } else {
            int32_t best_prev = -0x3FFFFFFF;
            for (p = 0u; p < EEG_N_CLASSES; p++) {
                int32_t cand = st->hmm_log_alpha_q12[p] + (int32_t)g_eeg_hmm_log_trans_q12[p][c];
                if (cand > best_prev) {
                    best_prev = cand;
                }
            }
            next_a[c] = best_prev + emit;
        }
        if (next_a[c] > max_a) {
            max_a = next_a[c];
        }
    }
    for (c = 0u; c < EEG_N_CLASSES; c++) {
        st->hmm_log_alpha_q12[c] = next_a[c] - max_a;
    }
    st->hmm_init = 1u;
}

uint8_t coproc_eeg_process(eeg_coproc_state_t *st,
                           const uint8_t fc1[COPROC_FC1_DIM],
                           const int8_t hw_logits[6],
                           int8_t out_logits[6])
{
    int32_t lg_q12[EEG_N_CLASSES];
    int16_t feat_q10[EEG_IN_DIM];
    int16_t proj_q12[EEG_GRU_HIDDEN];
    uint32_t i, j;

    for (i = 0u; i < 6u; i++) {
        out_logits[i] = hw_logits[i];
    }

    /* 1. Pack normalized 53-dim feature [lg_n[5], fc1_n[48]] in Q10 */
    for (i = 0u; i < EEG_N_CLASSES; i++) {
        lg_q12[i]   = (int32_t)hw_logits[i] * EEG_W_LOGIT_INV_STD_Q12;
        feat_q10[i] = (int16_t)clamp_i32(lg_q12[i] >> 2, -32767, 32767);
    }
    for (i = 0u; i < COPROC_FC1_DIM; i++) {
        int32_t diff_q8 = ((int32_t)fc1[i] << 8) - (int32_t)g_eeg_fc1_mean_q8[i];
        int32_t z_q10   = (int32_t)(((int64_t)diff_q8 * (int64_t)g_eeg_fc1_inv_std_q12[i]) >> 10);
        feat_q10[EEG_N_CLASSES + i] = (int16_t)clamp_i32(z_q10, -5 * 1024, 5 * 1024);
    }

    /* 2. Push into 24-epoch sliding ring buffer */
    for (i = 0u; i < EEG_IN_DIM; i++) {
        st->ring_x_q10[st->ring_head][i] = feat_q10[i];
    }
    for (i = 0u; i < EEG_N_CLASSES; i++) {
        st->ring_lg_q10[st->ring_head][i] = feat_q10[i];
    }
    st->ring_head = (uint8_t)((st->ring_head + 1u) % EEG_BIGRU_WIN);
    if (st->ring_count < EEG_BIGRU_WIN) {
        st->ring_count++;
    }

    /* 3. Update HMM fallback */
    eeg_hmm_step(st, lg_q12);

    /* 4. Run 0-lag Causal GRU step (always updates st->live_class) */
    eeg_proj_ln_relu(&g_eeg_causal_gru, feat_q10, proj_q12);
    eeg_gru_step_q12(g_eeg_causal_gru.fwd_ih_q6, g_eeg_causal_gru.fwd_bih_q12, g_eeg_causal_gru.fwd_ih_scale_q16,
                     g_eeg_causal_gru.fwd_hh_q6, g_eeg_causal_gru.fwd_bhh_q12, g_eeg_causal_gru.fwd_hh_scale_q16,
                     proj_q12, st->h_causal_q12);
    for (i = 0u; i < EEG_N_CLASSES; i++) {
        int64_t acc = 0;
        const int8_t *wrow = &g_eeg_causal_gru.head_w[i * EEG_GRU_HIDDEN];
        for (j = 0u; j < EEG_GRU_HIDDEN; j++) {
            acc += (int64_t)wrow[j] * (int64_t)st->h_causal_q12[j];
        }
        st->live_scores_q12[i] = lg_q12[i] +
                                 (int32_t)((acc * (int64_t)g_eeg_causal_gru.head_scale_q16[i]) >> 16) +
                                 (int32_t)g_eeg_causal_gru.head_b_q12[i];
    }
    st->live_class = argmax_i32(st->live_scores_q12, EEG_N_CLASSES);

    /* 5. Run Fixed-Lag L=4 BiGRU over sliding window (len = ring_count <= 24) */
    {
        uint32_t len    = (uint32_t)st->ring_count;
        uint32_t oldest = (st->ring_count == EEG_BIGRU_WIN) ? (uint32_t)st->ring_head : 0u;
        uint32_t target = (len > EEG_BIGRU_LAG) ? (len - 1u - EEG_BIGRU_LAG) : 0u;
        int16_t  h_cur[EEG_GRU_HIDDEN];
        int16_t  h_bwd_target[EEG_GRU_HIDDEN];
        uint32_t t;

        for (j = 0u; j < EEG_GRU_HIDDEN; j++) {
            h_cur[j]        = 0;
            h_bwd_target[j] = 0;
        }
        /* Precompute projections + forward GRU pass */
        for (t = 0u; t < len; t++) {
            uint32_t slot = (oldest + t) % EEG_BIGRU_WIN;
            eeg_proj_ln_relu(&g_eeg_bigru_l4, st->ring_x_q10[slot], g_cp_scratch.eeg.proj_seq_q12[t]);
            eeg_gru_step_q12(g_eeg_bigru_l4.fwd_ih_q6, g_eeg_bigru_l4.fwd_bih_q12, g_eeg_bigru_l4.fwd_ih_scale_q16,
                             g_eeg_bigru_l4.fwd_hh_q6, g_eeg_bigru_l4.fwd_bhh_q12, g_eeg_bigru_l4.fwd_hh_scale_q16,
                             g_cp_scratch.eeg.proj_seq_q12[t], h_cur);
            for (j = 0u; j < EEG_GRU_HIDDEN; j++) {
                g_cp_scratch.eeg.h_fwd_q12[t][j] = h_cur[j];
            }
        }
        /* Backward GRU pass from len-1 down to target */
        for (j = 0u; j < EEG_GRU_HIDDEN; j++) {
            h_cur[j] = 0;
        }
        for (t = len; t > target; t--) {
            uint32_t idx = t - 1u;
            eeg_gru_step_q12(g_eeg_bigru_l4.bwd_ih_q6, g_eeg_bigru_l4.bwd_bih_q12, g_eeg_bigru_l4.bwd_ih_scale_q16,
                             g_eeg_bigru_l4.bwd_hh_q6, g_eeg_bigru_l4.bwd_bhh_q12, g_eeg_bigru_l4.bwd_hh_scale_q16,
                             g_cp_scratch.eeg.proj_seq_q12[idx], h_cur);
        }
        for (j = 0u; j < EEG_GRU_HIDDEN; j++) {
            h_bwd_target[j] = h_cur[j];
        }
        /* Linear head(96->5) + residual base logit at target */
        {
            uint32_t tslot = (oldest + target) % EEG_BIGRU_WIN;
            for (i = 0u; i < EEG_N_CLASSES; i++) {
                int64_t acc = 0;
                const int8_t *wrow = &g_eeg_bigru_l4.head_w[i * (2u * EEG_GRU_HIDDEN)];
                for (j = 0u; j < EEG_GRU_HIDDEN; j++) {
                    acc += (int64_t)wrow[j] * (int64_t)g_cp_scratch.eeg.h_fwd_q12[target][j];
                    acc += (int64_t)wrow[EEG_GRU_HIDDEN + j] * (int64_t)h_bwd_target[j];
                }
                st->hypno_scores_q12[i] = ((int32_t)st->ring_lg_q10[tslot][i] << 2) +
                                          (int32_t)((acc * (int64_t)g_eeg_bigru_l4.head_scale_q16[i]) >> 16) +
                                          (int32_t)g_eeg_bigru_l4.head_b_q12[i];
            }
        }
        st->hypno_class = argmax_i32(st->hypno_scores_q12, EEG_N_CLASSES);
        st->hypno_valid = (len > EEG_BIGRU_LAG) ? 1u : 0u;
    }

    if (st->decoder_mode == EEG_DEC_RAW) {
        return argmax_i32(lg_q12, EEG_N_CLASSES);
    }
    if (st->decoder_mode == EEG_DEC_HMM) {
        if (COPROC_WEIGHTS_TRAINED != 0u) {
            scores_q12_to_i8(st->hmm_log_alpha_q12, EEG_N_CLASSES, out_logits);
        }
        return argmax_i32(st->hmm_log_alpha_q12, EEG_N_CLASSES);
    }
    if ((st->decoder_mode == EEG_DEC_BIGRU_L4) && (st->hypno_valid != 0u)) {
        if (COPROC_WEIGHTS_TRAINED != 0u) {
            scores_q12_to_i8(st->hypno_scores_q12, EEG_N_CLASSES, out_logits);
        }
        return st->hypno_class;
    }
    if (COPROC_WEIGHTS_TRAINED != 0u) {
        scores_q12_to_i8(st->live_scores_q12, EEG_N_CLASSES, out_logits);
    }
    return st->live_class;
}

/* =========================================================================
 * 3. EMG 0-Label Running Centering + Cosine-Proto + Cholesky Dual-Ridge
 * ========================================================================= */
void coproc_emg_cal_reset(emg_coproc_state_t *st)
{
    uint32_t i, j;
    st->ema_init  = 0u;
    st->cal_count = 0u;
    st->fitted    = 0u;
    for (i = 0u; i < EMG_N_CLASSES; i++) {
        st->ema_lg_q8[i]     = 0;
        st->cal_per_class[i] = 0u;
        st->cal_lg_mu_q8[i]  = 0;
        for (j = 0u; j < COPROC_FC1_DIM; j++) {
            st->proto_q12[i][j] = 0;
        }
    }
    st->cal_lg_std_q8 = 256;
    for (i = 0u; i < COPROC_FC1_DIM; i++) {
        st->mu_all_q8[i] = 0;
    }
    for (i = 0u; i < EMG_FEAT_DIM; i++) {
        for (j = 0u; j < EMG_N_CLASSES; j++) {
            st->ridge_w_q12[i][j] = 0;
        }
    }
}

int coproc_emg_cal_add(emg_coproc_state_t *st, uint8_t label,
                       const uint8_t fc1[COPROC_FC1_DIM],
                       const int8_t hw_logits[6])
{
    uint32_t i;
    uint8_t idx;

    if ((label >= EMG_N_CLASSES) || (st->cal_count >= EMG_MAX_CAL_SAMPLES)) {
        return 0;
    }
    idx = st->cal_count;
    for (i = 0u; i < COPROC_FC1_DIM; i++) {
        st->cal_fc1[idx][i] = fc1[i];
    }
    for (i = 0u; i < EMG_N_CLASSES; i++) {
        st->cal_lg[idx][i] = hw_logits[i];
    }
    st->cal_y[idx] = label;
    st->cal_count++;
    st->cal_per_class[label]++;
    st->fitted = 0u;
    return 1;
}

int coproc_emg_cal_fit(emg_coproc_state_t *st)
{
    uint32_t n = (uint32_t)st->cal_count;
    uint32_t i, j, k, c;
    int64_t  lg_all_sum = 0;
    int32_t  lg_all_mean_q8;
    uint64_t lg_var = 0ULL;
    int32_t  lg_std_q8;

    if (n < 2u) {
        return 0;
    }

    /* 1. Compute global fc1 mean (mu_all_q8) & global logit mean/std */
    for (j = 0u; j < COPROC_FC1_DIM; j++) {
        int32_t s = 0;
        for (i = 0u; i < n; i++) {
            s += (int32_t)st->cal_fc1[i][j];
        }
        st->mu_all_q8[j] = (int16_t)((s << 8) / (int32_t)n);
    }
    for (c = 0u; c < EMG_N_CLASSES; c++) {
        int32_t s = 0;
        for (i = 0u; i < n; i++) {
            s += (int32_t)st->cal_lg[i][c];
        }
        st->cal_lg_mu_q8[c] = (s << 8) / (int32_t)n;
        lg_all_sum += (int64_t)s;
    }
    lg_all_mean_q8 = sdiv64_i32(lg_all_sum << 8, (int32_t)(n * EMG_N_CLASSES));
    for (i = 0u; i < n; i++) {
        for (c = 0u; c < EMG_N_CLASSES; c++) {
            int64_t d = ((int64_t)st->cal_lg[i][c] << 8) - (int64_t)lg_all_mean_q8;
            lg_var += (uint64_t)(d * d);
        }
    }
    lg_std_q8 = (int32_t)coproc_isqrt64(udiv64_u32(lg_var, n * EMG_N_CLASSES));
    if (lg_std_q8 < 16) lg_std_q8 = 16;
    st->cal_lg_std_q8 = lg_std_q8;

    /* 2. Fit Cosine-Prototype unit centroids proto_q12[c][48] */
    for (c = 0u; c < EMG_N_CLASSES; c++) {
        int32_t v_q8[COPROC_FC1_DIM];
        uint32_t cnt_c = 0u;
        uint64_t norm_sq = 0ULL;
        uint32_t norm_q8;

        for (j = 0u; j < COPROC_FC1_DIM; j++) {
            v_q8[j] = 0;
        }
        for (i = 0u; i < n; i++) {
            if (st->cal_y[i] == (uint8_t)c) {
                for (j = 0u; j < COPROC_FC1_DIM; j++) {
                    v_q8[j] += ((int32_t)st->cal_fc1[i][j] << 8);
                }
                cnt_c++;
            }
        }
        if (cnt_c == 0u) {
            for (j = 0u; j < COPROC_FC1_DIM; j++) {
                st->proto_q12[c][j] = 0;
            }
            continue;
        }
        for (j = 0u; j < COPROC_FC1_DIM; j++) {
            v_q8[j] = (v_q8[j] / (int32_t)cnt_c) - (int32_t)st->mu_all_q8[j];
            norm_sq += (uint64_t)((int64_t)v_q8[j] * (int64_t)v_q8[j]);
        }
        norm_q8 = coproc_isqrt64(norm_sq);
        if (norm_q8 < 1u) norm_q8 = 1u;
        for (j = 0u; j < COPROC_FC1_DIM; j++) {
            st->proto_q12[c][j] = (int16_t)clamp_i32(sdiv64_i32((int64_t)v_q8[j] << 12, (int32_t)norm_q8), -4096, 4096);
        }
    }

    /* 3. Fit Closed-Form Dual-Ridge W[54][6] = Z^T (Z Z^T + lambda I)^-1 Y_oh via Cholesky */
    for (i = 0u; i < n; i++) {
        uint64_t h_nsq = 0ULL;
        uint32_t h_n;
        for (j = 0u; j < COPROC_FC1_DIM; j++) {
            int32_t hv = (int32_t)st->cal_fc1[i][j];
            h_nsq += (uint64_t)((int64_t)hv * (int64_t)hv);
        }
        h_n = coproc_isqrt64(h_nsq << 16); /* norm in Q8 */
        if (h_n < 1u) h_n = 1u;
        for (j = 0u; j < COPROC_FC1_DIM; j++) {
            g_cp_scratch.emg.z_q12[i][j] = (int16_t)clamp_i32(
                sdiv64_i32((int64_t)st->cal_fc1[i][j] << 20, (int32_t)h_n), -4096, 4096);
        }
        for (c = 0u; c < EMG_N_CLASSES; c++) {
            int32_t lz_q12 = sdiv64_i32((int64_t)st->cal_lg[i][c] << 20, lg_std_q8);
            int32_t scaled = (int32_t)(((int64_t)lz_q12 * (int64_t)EMG_W_RIDGE_LOGIT_SCALE_Q12) >> 12);
            g_cp_scratch.emg.z_q12[i][COPROC_FC1_DIM + c] = (int16_t)clamp_i32(scaled, -32767, 32767);
        }
    }

    /* Build lower-triangular Cholesky L of K = Z Z^T + lambda I (Q12) */
    for (i = 0u; i < n; i++) {
        for (j = 0u; j <= i; j++) {
            int64_t dot = 0;
            int64_t sum_l = 0;
            for (k = 0u; k < EMG_FEAT_DIM; k++) {
                dot += (int64_t)g_cp_scratch.emg.z_q12[i][k] * (int64_t)g_cp_scratch.emg.z_q12[j][k];
            }
            {
                int32_t kij = (int32_t)(dot >> 12);
                if (i == j) {
                    kij += EMG_W_RIDGE_LAMBDA_Q12;
                }
                for (k = 0u; k < j; k++) {
                    sum_l += (int64_t)g_cp_scratch.emg.L_q12[i][k] * (int64_t)g_cp_scratch.emg.L_q12[j][k];
                }
                {
                    int32_t rem = kij - (int32_t)(sum_l >> 12);
                    if (i == j) {
                        if (rem < 16) rem = 16;
                        g_cp_scratch.emg.L_q12[i][i] = (int32_t)coproc_isqrt64((uint64_t)rem << 12);
                    } else {
                        int32_t diag = g_cp_scratch.emg.L_q12[j][j];
                        if (diag < 1) diag = 1;
                        g_cp_scratch.emg.L_q12[i][j] = sdiv64_i32((int64_t)rem << 12, diag);
                    }
                }
            }
        }
    }

    /* Solve L L^T alpha = Y_oh[:, c] and pre-multiply W[:, c] = Z^T alpha for each class c */
    for (c = 0u; c < EMG_N_CLASSES; c++) {
        /* Forward solve L y = e_c */
        for (i = 0u; i < n; i++) {
            int64_t s = (st->cal_y[i] == (uint8_t)c) ? 4096LL : 0LL;
            int32_t diag = g_cp_scratch.emg.L_q12[i][i];
            for (k = 0u; k < i; k++) {
                s -= ((int64_t)g_cp_scratch.emg.L_q12[i][k] * (int64_t)g_cp_scratch.emg.y_q12[k]) >> 12;
            }
            if (diag < 1) diag = 1;
            g_cp_scratch.emg.y_q12[i] = sdiv64_i32(s << 12, diag);
        }
        /* Backward solve L^T alpha = y */
        for (i = n; i > 0u; i--) {
            uint32_t row = i - 1u;
            int64_t s = (int64_t)g_cp_scratch.emg.y_q12[row];
            int32_t diag = g_cp_scratch.emg.L_q12[row][row];
            for (k = row + 1u; k < n; k++) {
                s -= ((int64_t)g_cp_scratch.emg.L_q12[k][row] * (int64_t)g_cp_scratch.emg.alpha_q12[k]) >> 12;
            }
            if (diag < 1) diag = 1;
            g_cp_scratch.emg.alpha_q12[row] = sdiv64_i32(s << 12, diag);
        }
        /* W[f][c] = sum_i Z[i][f] * alpha[i] */
        for (k = 0u; k < EMG_FEAT_DIM; k++) {
            int64_t wsum = 0;
            for (i = 0u; i < n; i++) {
                wsum += (int64_t)g_cp_scratch.emg.z_q12[i][k] * (int64_t)g_cp_scratch.emg.alpha_q12[i];
            }
            st->ridge_w_q12[k][c] = (int32_t)(wsum >> 12);
        }
    }

    st->fitted = 1u;
    return 1;
}

uint8_t coproc_emg_process(emg_coproc_state_t *st,
                           const uint8_t fc1[COPROC_FC1_DIM],
                           const int8_t hw_logits[6],
                           int8_t out_logits[6])
{
    uint32_t i, c;

    for (i = 0u; i < COPROC_FC1_DIM; i++) {
        st->last_fc1[i] = fc1[i];
    }
    for (c = 0u; c < EMG_N_CLASSES; c++) {
        st->last_lg[c] = hw_logits[c];
        out_logits[c]  = hw_logits[c];
    }
    st->has_last_frame = 1u;

    /* Always maintain causal zero-label running EMA mean (Q8), starting from 0
     * so the very first frame retains 98% of its raw logit separation. */
    for (c = 0u; c < EMG_N_CLASSES; c++) {
        int64_t keep = (int64_t)(32768 - EMG_W_EMA_ALPHA_Q15) * (int64_t)st->ema_lg_q8[c];
        int64_t add  = (int64_t)EMG_W_EMA_ALPHA_Q15 * ((int64_t)hw_logits[c] << 8);
        st->ema_lg_q8[c] = (int32_t)((keep + add) >> 15);
    }
    st->ema_init = 1u;

    if (st->mode == EMG_CAL_OFF) {
        for (c = 0u; c < EMG_N_CLASSES; c++) {
            st->scores_q12[c] = (int32_t)hw_logits[c] << 5;
        }
        st->pred_class = argmax_i32(st->scores_q12, EMG_N_CLASSES);
        return st->pred_class;
    }

    if ((st->mode == EMG_CAL_CENTER) || (st->fitted == 0u)) {
        for (c = 0u; c < EMG_N_CLASSES; c++) {
            st->scores_q12[c] = (((int32_t)hw_logits[c] << 8) - st->ema_lg_q8[c]) << 4;
        }
        st->pred_class = argmax_i32(st->scores_q12, EMG_N_CLASSES);
        scores_q12_to_i8(st->scores_q12, EMG_N_CLASSES, out_logits);
        return st->pred_class;
    }

    if (st->mode == EMG_CAL_PROTO) {
        int32_t hc_q8[COPROC_FC1_DIM];
        uint64_t nsq = 0ULL;
        uint32_t norm_q8;

        for (i = 0u; i < COPROC_FC1_DIM; i++) {
            hc_q8[i] = ((int32_t)fc1[i] << 8) - (int32_t)st->mu_all_q8[i];
            nsq += (uint64_t)((int64_t)hc_q8[i] * (int64_t)hc_q8[i]);
        }
        norm_q8 = coproc_isqrt64(nsq);
        if (norm_q8 < 1u) norm_q8 = 1u;

        for (c = 0u; c < EMG_N_CLASSES; c++) {
            int64_t dot = 0;
            int32_t cos_q12;
            int32_t lgz_q12;
            for (i = 0u; i < COPROC_FC1_DIM; i++) {
                int32_t hn_q12 = sdiv64_i32((int64_t)hc_q8[i] << 12, (int32_t)norm_q8);
                dot += (int64_t)hn_q12 * (int64_t)st->proto_q12[c][i];
            }
            cos_q12 = (int32_t)(dot >> 12);
            lgz_q12 = sdiv64_i32((((int64_t)hw_logits[c] << 8) - (int64_t)st->cal_lg_mu_q8[c]) * 4096LL,
                                 st->cal_lg_std_q8);
            st->scores_q12[c] = lgz_q12 + (int32_t)(((int64_t)EMG_W_PROTO_COS_WEIGHT_Q10 * (int64_t)cos_q12) >> 10);
        }
        st->pred_class = argmax_i32(st->scores_q12, EMG_N_CLASSES);
        scores_q12_to_i8(st->scores_q12, EMG_N_CLASSES, out_logits);
        return st->pred_class;
    }

    /* EMG_CAL_RIDGE: fused = 0.4 * lg_z + 3.0 * (W^T z) */
    {
        int16_t z_q12[EMG_FEAT_DIM];
        uint64_t h_nsq = 0ULL;
        uint32_t h_n;

        for (i = 0u; i < COPROC_FC1_DIM; i++) {
            int32_t hv = (int32_t)fc1[i];
            h_nsq += (uint64_t)((int64_t)hv * (int64_t)hv);
        }
        h_n = coproc_isqrt64(h_nsq << 16);
        if (h_n < 1u) h_n = 1u;

        for (i = 0u; i < COPROC_FC1_DIM; i++) {
            z_q12[i] = (int16_t)clamp_i32(sdiv64_i32((int64_t)fc1[i] << 20, (int32_t)h_n), -4096, 4096);
        }
        for (c = 0u; c < EMG_N_CLASSES; c++) {
            int32_t lz_q12 = sdiv64_i32((int64_t)hw_logits[c] << 20, st->cal_lg_std_q8);
            int32_t sc     = (int32_t)(((int64_t)lz_q12 * (int64_t)EMG_W_RIDGE_LOGIT_SCALE_Q12) >> 12);
            z_q12[COPROC_FC1_DIM + c] = (int16_t)clamp_i32(sc, -32767, 32767);
        }

        for (c = 0u; c < EMG_N_CLASSES; c++) {
            int64_t rdot = 0;
            int32_t ridge_q12;
            int32_t lgz_q12;
            for (i = 0u; i < EMG_FEAT_DIM; i++) {
                rdot += (int64_t)z_q12[i] * (int64_t)st->ridge_w_q12[i][c];
            }
            ridge_q12 = (int32_t)(rdot >> 12);
            lgz_q12 = sdiv64_i32((((int64_t)hw_logits[c] << 8) - (int64_t)st->cal_lg_mu_q8[c]) * 4096LL,
                                 st->cal_lg_std_q8);
            st->scores_q12[c] = (int32_t)((((int64_t)EMG_W_RIDGE_BASE_WEIGHT_Q10 * (int64_t)lgz_q12) +
                                           ((int64_t)EMG_W_RIDGE_WEIGHT_Q10 * (int64_t)ridge_q12)) >> 10);
        }
        st->pred_class = argmax_i32(st->scores_q12, EMG_N_CLASSES);
        scores_q12_to_i8(st->scores_q12, EMG_N_CLASSES, out_logits);
        return st->pred_class;
    }
}

/* =========================================================================
 * Lifecycle Init & Epoch Clear
 * ========================================================================= */
void coproc_init(coproc_state_t *cp)
{
    uint32_t i;
    uint8_t *p = (uint8_t *)cp;
    for (i = 0u; i < sizeof(*cp); i++) {
        p[i] = 0u;
    }
    cp->ecg.enabled          = 1u;
    cp->eeg.last_rms_scale_q12 = 4096u;
    cp->eeg.decoder_mode     = EEG_DEC_CAUSAL_GRU;
    cp->emg.mode             = EMG_CAL_OFF;
    cp->emg.cal_lg_std_q8    = 256;
}

void coproc_epoch_clear(coproc_state_t *cp)
{
    uint32_t i, j;

    /* Reset temporal context for ECG & EEG on mode/epoch switch; preserve user EMG calibration! */
    cp->ecg.has_prev      = 0u;
    cp->ecg.sqi_ood       = 0u;
    cp->ecg.crit_override = 0u;

    cp->eeg.rms_head      = 0u;
    cp->eeg.rms_count     = 0u;
    cp->eeg.last_rms_scale_q12 = 4096u;
    cp->eeg.hmm_init      = 0u;
    cp->eeg.ring_head     = 0u;
    cp->eeg.ring_count    = 0u;
    cp->eeg.hypno_valid   = 0u;
    for (i = 0u; i < EEG_GRU_HIDDEN; i++) {
        cp->eeg.h_causal_q12[i] = 0;
    }
    for (i = 0u; i < EEG_BIGRU_WIN; i++) {
        for (j = 0u; j < EEG_IN_DIM; j++) {
            cp->eeg.ring_x_q10[i][j] = 0;
        }
        for (j = 0u; j < EEG_N_CLASSES; j++) {
            cp->eeg.ring_lg_q10[i][j] = 0;
        }
    }
    cp->emg.ema_init = 0u;
}
