/**
 * @file esp32_sensor_node.h
 * @brief Portable C99/ESP-IDF/Arduino sensor-read header mirroring Python scheduler.
 *
 * Completely independent of firmware/esp32_stimulus/ (preserves replay/stimulus).
 *
 * BOARD-PINOUT-CONFIGURABLE:
 *   All GPIO pin fields default to ESP32_SENSOR_PIN_TBD (-1). Never assume a
 *   hardcoded pinout is final until confirmed against an assembled board schematic.
 *
 * SAFETY DISCLAIMER:
 *   BENCH_PHANTOM_ONLY — For laboratory signal-generator or phantom testing only.
 *   NEVER connect non-isolated development hardware or electrodes to a real human.
 */

#ifndef HEALTHCARE_ESP32_SENSOR_NODE_H
#define HEALTHCARE_ESP32_SENSOR_NODE_H

#include <stdint.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

#define ESP32_SENSOR_PIN_TBD                 (-1)
#define ESP32_SENSOR_WATCHDOG_KICK_KEY       (0x5A5AA5A5u)

/* Shared FPGA/ASIC CSR relative base offsets (matches reg_hal.py bit-for-bit). */
#define HC_WATCHDOG_BASE                     (0x0100u)
#define HC_SPI_MASTER_BASE                   (0x0200u)
#define HC_I2C_MASTER_BASE                   (0x0300u)
#define HC_SENSOR_ACQ_BASE                   (0x0400u)

/* Multi-rate biomedical acquisition targets (Hz). */
#define HC_RATE_EEG_HZ                       (256u)
#define HC_RATE_ECG_HZ                       (500u)
#define HC_RATE_EMG_HZ                       (1000u)
#define HC_RATE_PPG_RAW_HZ                   (100u)
#define HC_RATE_SPO2_SUMMARY_HZ              (1u)
#define HC_RATE_TEMP_SUMMARY_HZ              (1u)

/* Operating mode enum preserving coexistence with firmware/esp32_stimulus/. */
typedef enum {
    HC_NODE_MODE_STIMULUS_REPLAY = 0,
    HC_NODE_MODE_LIVE_SENSOR_READ = 1
} hc_node_mode_t;

/* Per-sample fault/quality flags (matches Python SampleFlag IntFlag). */
typedef enum {
    HC_FLAG_NONE               = 0u,
    HC_FLAG_CLIPPED            = (1u << 0),
    HC_FLAG_DISCONNECT         = (1u << 1),
    HC_FLAG_TIMEOUT            = (1u << 2),
    HC_FLAG_CRC_ERROR          = (1u << 3),
    HC_FLAG_LEAD_OFF_P         = (1u << 4),
    HC_FLAG_LEAD_OFF_N         = (1u << 5),
    HC_FLAG_OVERFLOW           = (1u << 6),
    HC_FLAG_SATURATED          = (1u << 7),
    HC_FLAG_LOW_SIGNAL_QUALITY = (1u << 8),
    HC_FLAG_FINGER_OFF         = (1u << 9),
    HC_FLAG_STALE_SAMPLE       = (1u << 10),
    HC_FLAG_MOCK_DATA          = (1u << 11)
} hc_sample_flag_t;

/* Unpinned, board-configurable bus descriptor (all pins default to TBD = -1). */
typedef struct {
    int spi_sclk_pin;
    int spi_mosi_pin;
    int spi_miso_pin;
    int spi_cs_eeg_pin;
    int spi_cs_ecg_pin;
    int spi_cs_emg_pin;
    int drdy_eeg_pin;
    int drdy_ecg_pin;
    int drdy_emg_pin;
    int i2c_sda_pin;
    int i2c_scl_pin;
    int i2c_int_ppg_pin;
} hc_sensor_pinmap_t;

#define HC_SENSOR_PINMAP_TBD_INIT { \
    ESP32_SENSOR_PIN_TBD, ESP32_SENSOR_PIN_TBD, ESP32_SENSOR_PIN_TBD, \
    ESP32_SENSOR_PIN_TBD, ESP32_SENSOR_PIN_TBD, ESP32_SENSOR_PIN_TBD, \
    ESP32_SENSOR_PIN_TBD, ESP32_SENSOR_PIN_TBD, ESP32_SENSOR_PIN_TBD, \
    ESP32_SENSOR_PIN_TBD, ESP32_SENSOR_PIN_TBD, ESP32_SENSOR_PIN_TBD  \
}

/* High-resolution raw sample record (preserves exact 12/16/18/24-bit codes). */
typedef struct {
    uint32_t seq;
    uint64_t timestamp_us;
    int64_t  raw_code;
    uint8_t  ch_id;
    uint8_t  bit_width;
    uint16_t flags;
} hc_raw_sample_t;

/* Raw optical PPG sample (strictly separate from derived %SpO2). */
typedef struct {
    uint32_t seq;
    uint64_t timestamp_us;
    uint32_t red_raw;
    uint32_t ir_raw;
    uint8_t  bit_width;
    uint8_t  overflow_count;
    uint16_t flags;
} hc_raw_ppg_sample_t;

/* Derived empirical SpO2 estimate (UNVALIDATED_EMPIRICAL_APPROX). */
typedef struct {
    uint64_t timestamp_us;
    float    spo2_pct;
    float    ratio_r;
    uint16_t window_samples;
    uint16_t flags;
    bool     quality_ok;
} hc_derived_spo2_t;

/* Watchdog safety gate: kick only while consecutive hard faults remain bounded. */
static inline bool hc_should_kick_watchdog(uint32_t consecutive_faults,
                                           uint32_t max_faults_before_hold) {
    return consecutive_faults < max_faults_before_hold;
}

#ifdef __cplusplus
}
#endif

#endif /* HEALTHCARE_ESP32_SENSOR_NODE_H */
