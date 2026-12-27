/*
 * apb_regs.h - Locked APB3 Register Map Contract (Base 0xF800_0000)
 *
 * Shared hardware/software contract between `biomed_ai_subsystem.v` (RTL) and
 * `firmware/ae350/` (RV32IMAC C firmware + host co-sim).
 *
 * All registers are 32-bit word-aligned; PRDATA is registered on the APB SETUP
 * cycle (psel && !penable) to achieve >=85 MHz timing closure against AE350_SOC.
 */

#ifndef APB_REGS_H
#define APB_REGS_H

#include <stdint.h>

#define APB_BASE                        0xF8000000u
#define APB_BUILD_ID_EXPECTED           0x48435632u  /* "HCV2" */

/* =========================================================================
 * 0x0000 .. 0x001C : System / IRQ / Mode / Heartbeat CSRs
 * ========================================================================= */
#define REG_BUILD_ID                    (APB_BASE + 0x0000u)
#define REG_SYS_CTRL                    (APB_BASE + 0x0004u)
#define REG_SYS_STATUS                  (APB_BASE + 0x0008u)
#define REG_IRQ_EN                      (APB_BASE + 0x000Cu)
#define REG_IRQ_STAT                    (APB_BASE + 0x0010u) /* W1C */
#define REG_TICK_MS                     (APB_BASE + 0x0014u)
#define REG_LED_OUT                     (APB_BASE + 0x0018u)
#define REG_RESET_COUNT                 (APB_BASE + 0x001Cu)

/* SYS_CTRL bits */
#define SYS_CTRL_AUTO_SCHED_EN          (1u << 0)
#define SYS_CTRL_SW_MODE_OVERRIDE       (1u << 1)
#define SYS_CTRL_REPLAY_CASE_SHIFT      2u
#define SYS_CTRL_REPLAY_CASE_MASK       (0x3u << SYS_CTRL_REPLAY_CASE_SHIFT)
#define SYS_CTRL_SOFT_RESET_PULSE       (1u << 4)
#define SYS_CTRL_UART_TX_SEL            (1u << 5)
#define SYS_CTRL_LED_SW_OVERRIDE        (1u << 6)

/* SYS_STATUS bits */
#define SYS_STAT_DDR_CALIB_SYS          (1u << 0)
#define SYS_STAT_BOOT_RUN_ENABLE        (1u << 1)
#define SYS_STAT_AI_MODEL_READY         (1u << 2)
#define SYS_STAT_MODE_REPLAY            (1u << 3)
#define SYS_STAT_REPLAY_CASE_SHIFT      4u
#define SYS_STAT_REPLAY_CASE_MASK       (0x3u << SYS_STAT_REPLAY_CASE_SHIFT)
#define SYS_STAT_DDR_BRIDGE_ERR         (1u << 6)
#define SYS_STAT_MODEL_INTEGRITY_ERR    (1u << 7)
#define SYS_STAT_SENSOR_OVERFLOW_ERR    (1u << 8)
#define SYS_STAT_VITALS_INVALID         (1u << 9)
#define SYS_STAT_CNN_TIMEOUT_ERR        (1u << 10)
#define SYS_STAT_CNN_INVALID_CLASS_ERR  (1u << 11)
#define SYS_STAT_BTN_SHIFT              12u
#define SYS_STAT_BTN_MASK               (0xFu << SYS_STAT_BTN_SHIFT)
#define SYS_STAT_MODE_EPOCH_SHIFT       16u
#define SYS_STAT_MODE_EPOCH_MASK        (0xFFFFu << SYS_STAT_MODE_EPOCH_SHIFT)

/* IRQ_EN / IRQ_STAT bits */
#define IRQ_BIT_ACCEL_DONE              (1u << 0)
#define IRQ_BIT_EEG_READY               (1u << 1)
#define IRQ_BIT_ECG_READY               (1u << 2)
#define IRQ_BIT_EMG_READY               (1u << 3)
#define IRQ_BIT_FAULT                   (1u << 4)

/* =========================================================================
 * 0x0100 .. 0x011C : Sensor Queue, Vitals & Frame Metadata CSRs
 * ========================================================================= */
#define REG_EEG_QUEUE_STAT              (APB_BASE + 0x0100u)
#define REG_ECG_QUEUE_STAT              (APB_BASE + 0x0104u)
#define REG_EMG_QUEUE_STAT              (APB_BASE + 0x0108u)
#define REG_VITALS_RAW                  (APB_BASE + 0x010Cu)
#define REG_PROTO_ERR_CNT               (APB_BASE + 0x0110u)
#define REG_EEG_FRAME_INFO              (APB_BASE + 0x0114u)
#define REG_ECG_FRAME_INFO              (APB_BASE + 0x0118u)
#define REG_EMG_FRAME_INFO              (APB_BASE + 0x011Cu)

#define REG_CH_QUEUE_STAT(ch)           (REG_EEG_QUEUE_STAT + ((uint32_t)(ch) * 4u))
#define REG_CH_FRAME_INFO(ch)           (REG_EEG_FRAME_INFO + ((uint32_t)(ch) * 4u))

/* {EEG,ECG,EMG}_QUEUE_STAT bitfields */
#define QSTAT_OCCUPANCY_MASK            0x00000FFFu  /* [11:0] current queue occupancy */
#define QSTAT_HIGH_WATER_SHIFT          12u
#define QSTAT_HIGH_WATER_MASK           (0xFFFu << QSTAT_HIGH_WATER_SHIFT) /* [23:12] */
#define QSTAT_FRAME_READY               (1u << 24)
#define QSTAT_OVERFLOW                  (1u << 25)
#define QSTAT_DISCONTINUITY             (1u << 26)
#define QSTAT_DROP_SAT_SHIFT            27u
#define QSTAT_DROP_SAT_MASK             (0x1Fu << QSTAT_DROP_SAT_SHIFT) /* [31:27] */

/* VITALS_RAW bitfields */
#define VITALS_SPO2_SHIFT               0u
#define VITALS_TEMP_SHIFT               8u
#define VITALS_SPO2_VALID               (1u << 16)
#define VITALS_TEMP_VALID               (1u << 17)
#define VITALS_UPDATED                  (1u << 18)
#define VITALS_INPUT_INVALID            (1u << 19)

/* PROTO_ERR_CNT bitfields (8-bit saturating counters) */
#define PROTO_ERR_SPI_SHIFT             0u
#define PROTO_ERR_UART_SHIFT            8u
#define PROTO_ERR_VITALS_SHIFT          16u
#define PROTO_ERR_FLUSH_SHIFT           24u

/* {EEG,ECG,EMG}_FRAME_INFO bitfields */
#define FINFO_FRAME_ID_MASK             0x0000FFFFu
#define FINFO_EPOCH_SHIFT               16u
#define FINFO_EPOCH_MASK                0xFFFF0000u

/* =========================================================================
 * 0x0200 .. 0x0260 : STFT + BioTF-MinGRU Accelerator, FC1 & Co-Proc CSRs
 * ========================================================================= */
#define REG_ACCEL_CTRL                  (APB_BASE + 0x0200u)
#define REG_ACCEL_STATUS                (APB_BASE + 0x0204u)
#define REG_ACCEL_LOGITS_0_3            (APB_BASE + 0x0208u)
#define REG_ACCEL_LOGITS_4_5            (APB_BASE + 0x020Cu)
#define REG_ACCEL_CYCLES                (APB_BASE + 0x0210u)
#define REG_ACCEL_WGT_CRC32             (APB_BASE + 0x0214u)
#define REG_BOOT_MODEL_CRC_EEG          (APB_BASE + 0x0218u)
#define REG_BOOT_MODEL_CRC_ECG          (APB_BASE + 0x021Cu)
#define REG_BOOT_MODEL_CRC_EMG          (APB_BASE + 0x0220u)
#define REG_ACCEL_SIG_ENERGY            (APB_BASE + 0x0224u)
#define REG_ACCEL_CLIP_STAT             (APB_BASE + 0x0228u)
#define REG_ACCEL_FC1_0                 (APB_BASE + 0x0230u)
#define REG_ACCEL_FC1_1                 (APB_BASE + 0x0234u)
#define REG_ACCEL_FC1_2                 (APB_BASE + 0x0238u)
#define REG_ACCEL_FC1_3                 (APB_BASE + 0x023Cu)
#define REG_ACCEL_FC1_4                 (APB_BASE + 0x0240u)
#define REG_ACCEL_FC1_5                 (APB_BASE + 0x0244u)
#define REG_ACCEL_FC1_6                 (APB_BASE + 0x0248u)
#define REG_ACCEL_FC1_7                 (APB_BASE + 0x024Cu)
#define REG_ACCEL_FC1_8                 (APB_BASE + 0x0250u)
#define REG_ACCEL_FC1_9                 (APB_BASE + 0x0254u)
#define REG_ACCEL_FC1_10                (APB_BASE + 0x0258u)
#define REG_ACCEL_FC1_11                (APB_BASE + 0x025Cu)
#define REG_ACCEL_TILE_MODE             (APB_BASE + 0x0260u)

#define REG_ACCEL_FC1(idx)              (REG_ACCEL_FC1_0 + ((uint32_t)(idx) * 4u))
#define REG_BOOT_MODEL_CRC(ch)          (REG_BOOT_MODEL_CRC_EEG + ((uint32_t)(ch) * 4u))

/* REG_ACCEL_TILE_MODE bitfields */
#define TILE_MODE_IN_CH_MASK            0x00000003u
#define TILE_MODE_CH_POOL_2D            (1u << 2)
#define TILE_MODE_ACTIVE_CLS_SHIFT      3u
#define TILE_MODE_ACTIVE_CLS_MASK       (0x1Fu << TILE_MODE_ACTIVE_CLS_SHIFT)

/* =========================================================================
 * 0x4000 .. 0x5FFF : Read-Only Raw Waveform Buffer Window (2048 x 32b SE16)
 *   Returns sign-extended INT16 sample[i] when !cnn_busy && !stft_busy, else 0
 * ========================================================================= */
#define REG_RAW_BUF_WIN_BASE            (APB_BASE + 0x4000u)
#define REG_RAW_BUF_WIN_SAMPLES         2048u
#define REG_RAW_BUF_SAMPLE(idx)         (REG_RAW_BUF_WIN_BASE + ((uint32_t)(idx) * 4u))

/* REG_ACCEL_SIG_ENERGY bitfields: {RAW_MAV_COUNTS[31:16], SPEC_AC_MEAN_Q4[15:0]} */
#define ACCEL_ENERGY_SPEC_AC_Q4_MASK    0x0000FFFFu
#define ACCEL_ENERGY_RAW_MAV_SHIFT      16u
#define ACCEL_ENERGY_RAW_MAV_MASK       0xFFFF0000u

/* REG_ACCEL_CLIP_STAT bitfields: {12'd0, TOP1_TOP2_MARGIN[19:12], ADC_RAIL_COUNT[11:0]} */
#define ACCEL_CLIP_RAIL_CNT_MASK        0x00000FFFu
#define ACCEL_CLIP_MARGIN_SHIFT         12u
#define ACCEL_CLIP_MARGIN_MASK          (0xFFu << ACCEL_CLIP_MARGIN_SHIFT)

/* ACCEL_CTRL bits */
#define ACCEL_CTRL_START                (1u << 0)
#define ACCEL_CTRL_CH_SEL_SHIFT         1u
#define ACCEL_CTRL_CH_SEL_MASK          (0x3u << ACCEL_CTRL_CH_SEL_SHIFT)
#define ACCEL_CTRL_LOAD_WEIGHT_DDR      (1u << 3)
#define ACCEL_CTRL_CRC_RESET            (1u << 4)

/* ACCEL_STATUS bits */
#define ACCEL_STAT_BUSY                 (1u << 0)
#define ACCEL_STAT_DONE                 (1u << 1)
#define ACCEL_STAT_WGT_READY            (1u << 2)
#define ACCEL_STAT_WGT_LOADING          (1u << 3)
#define ACCEL_STAT_TIMEOUT_ERR          (1u << 4)
#define ACCEL_STAT_INVALID_CLASS_ERR    (1u << 5)
#define ACCEL_STAT_WGT_PREFETCH_ERR     (1u << 6)
#define ACCEL_STAT_CLASS_OUT_SHIFT      8u
#define ACCEL_STAT_CLASS_OUT_MASK       (0x7u << ACCEL_STAT_CLASS_OUT_SHIFT)
#define ACCEL_STAT_MAX_SCORE_SHIFT      11u
#define ACCEL_STAT_MAX_SCORE_MASK       (0xFFu << ACCEL_STAT_MAX_SCORE_SHIFT)
#define ACCEL_STAT_ACTIVE_CH_SHIFT      19u
#define ACCEL_STAT_ACTIVE_CH_MASK       (0x3u << ACCEL_STAT_ACTIVE_CH_SHIFT)

/* =========================================================================
 * 0x8000 .. 0xFFFF : 32 KB Weight Cache Window holding compact 26,624 B v5 Tile
 *   Bytes 0x67F0..0x67FF (APB 0xE7F0..0xE7FF) hold CRC-protected OOD Envelope
 * ========================================================================= */
#define REG_CNN_WGT_WINDOW_BASE         (APB_BASE + 0x8000u)
#define REG_CNN_WGT_WINDOW_WORDS        8192u
#define REG_CNN_WGT_WINDOW_BYTES        32768u
#define REG_CNN_WGT_TILE_BYTES          26624u
#define REG_CNN_WGT_TILE_WORDS          6656u
#define REG_CNN_WGT_OOD_ENV_BASE        (APB_BASE + 0xE7F0u)
#define OOD_ENV_MAGIC                   0x4F44u

/* =========================================================================
 * 0x2000 .. 0x2018 : OSD / HUD Control & Text Mailbox
 * ========================================================================= */
#define REG_OSD_CTRL                    (APB_BASE + 0x2000u)
#define REG_OSD_SUMMARY                 (APB_BASE + 0x2004u)
#define REG_OSD_VITALS                  (APB_BASE + 0x2008u)
#define REG_OSD_BANNER_0                (APB_BASE + 0x200Cu)
#define REG_OSD_BANNER_1                (APB_BASE + 0x2010u)
#define REG_OSD_BANNER_2                (APB_BASE + 0x2014u)
#define REG_OSD_BANNER_3                (APB_BASE + 0x2018u)

#define OSD_CTRL_SW_OVERRIDE            (1u << 0)
#define OSD_CTRL_COMMIT                 (1u << 1)

/* OSD_SUMMARY bitfields */
#define OSD_SUM_HEALTH_SHIFT            0u   /* [3:0]   */
#define OSD_SUM_FINAL_CLASS_SHIFT       4u   /* [5:4]   */
#define OSD_SUM_CONFIDENCE_SHIFT        6u   /* [7:6]   */
#define OSD_SUM_TRIGGERED_SHIFT         8u   /* [12:8]  */
#define OSD_SUM_WARMUP_SHIFT            13u  /* [15:13] */
#define OSD_SUM_DECISION_VALID          (1u << 16)
#define OSD_SUM_AI_READY                (1u << 17)
#define OSD_SUM_AI_ERROR                (1u << 18)
#define OSD_SUM_EEG_CLASS_SHIFT         19u  /* [21:19] */
#define OSD_SUM_ECG_CLASS_SHIFT         22u  /* [24:22] */
#define OSD_SUM_EMG_CLASS_SHIFT         25u  /* [27:25] */

/* OSD_VITALS bitfields */
#define OSD_VIT_SPO2_SHIFT              0u   /* [7:0]   */
#define OSD_VIT_TEMP_SHIFT              8u   /* [15:8]  */
#define OSD_VIT_SRC_VALID_SHIFT         16u  /* [20:16] */
#define OSD_VIT_SRC_STALE_SHIFT         21u  /* [25:21] */
#define OSD_VIT_SRC_ERROR_SHIFT         26u  /* [30:26] */
#define OSD_VIT_MODE_REPLAY             (1u << 31)

/* Channel indices */
#define CH_EEG                          0u
#define CH_ECG                          1u
#define CH_EMG                          2u
#define NUM_AI_CHANNELS                 3u
#define NUM_AI_CLASSES                  6u
#define CLS_DISPLAY_ABSTAIN             7u

#endif /* APB_REGS_H */
