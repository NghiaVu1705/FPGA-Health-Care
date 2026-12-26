#pragma once
// ESP32-side GPIO numbers; confirm these against your actual S3 devkit.
namespace config {
constexpr int CS = 4, SCK = 5, MOSI = 6;
constexpr int TX_EMG = 7, RX_TELEMETRY = 8, SDA = 9, SCL = 10;
constexpr unsigned SPI_HZ = 500000, UART_BAUD = 115200, I2C_HZ = 100000;
constexpr unsigned START_DELAY_MS = 5000;
constexpr unsigned FAST_LATE_US = 200, VITAL_LATE_US = 10000;
// Runtime guards, not a claim of measured hardware execution time.
constexpr unsigned SPI_BUDGET_US = 100, UART_BUDGET_US = 100;
constexpr unsigned I2C_BUDGET_US = 450, I2C_GAP_US = 500;
constexpr unsigned SPO2 = 98, TEMP_HALF_C = 72;
constexpr bool CAPTURE_TELEMETRY = true;
}
static_assert(config::SPI_HZ <= 1000000, "FPGA SPI profile maximum is 1MHz");
static_assert(config::SPO2 <= 100 && config::TEMP_HALF_C <= 255, "Invalid vital values");
