`timescale 1ns/1ps
`default_nettype none
// =============================================================================
// serial_protocols_tb.v — Combined SPI + UART + I2C Testbench Wrapper for pyuvm
// =============================================================================
// Instantiates the three synthesizable biomedical serial peripherals side by
// side so `test_uvm_serial_protocols.py` can exercise SpiAgent, UartAgent, and
// I2cAgent concurrently with constrained-random jitter & negative fault injection.
module serial_protocols_tb #(
    parameter integer UART_CLK_FRE   = 1,
    parameter integer UART_BAUD_RATE = 100000,
    parameter [6:0]   I2C_ADDR       = 7'h48
)(
    input  wire        sys_clk,
    input  wire        rst_n,

    // SPI Mode-0 (EEG/ECG)
    input  wire        spi_sck,
    input  wire        spi_mosi,
    input  wire        spi_cs_n,
    output wire [15:0] spi_rx_data,
    output wire        spi_rx_valid,
    output wire [1:0]  spi_channel,
    output wire        spi_protocol_error,
    output wire [31:0] spi_accepted_count,
    output wire [31:0] spi_protocol_error_count,
    output wire [31:0] spi_eeg_accepted_count,
    output wire [31:0] spi_ecg_accepted_count,
    output wire [31:0] spi_eeg_error_count,
    output wire [31:0] spi_ecg_error_count,

    // UART (EMG RX + Debug/Telemetry TX)
    input  wire        uart_rx,
    output wire        uart_tx,
    output wire [15:0] uart_emg_sample,
    output wire        uart_emg_valid,
    input  wire [7:0]  uart_dbg_data,
    input  wire        uart_dbg_valid,
    output wire        uart_dbg_ready,
    output wire        uart_protocol_error,
    output wire [31:0] uart_accepted_count,
    output wire [31:0] uart_protocol_error_count,
    output wire [31:0] uart_checksum_error_count,
    output wire [31:0] uart_framing_error_count,
    output wire [31:0] uart_timeout_error_count,

    // I2C (SpO2 / Temp open-drain slave)
    input  wire        i2c_scl,
    input  wire        i2c_sda_drive_low,
    output wire        i2c_sda_in,
    output wire [7:0]  i2c_spo2_raw,
    output wire [7:0]  i2c_temp_raw,
    output wire        i2c_data_updated,
    output wire        i2c_spo2_valid,
    output wire        i2c_temp_valid,
    output wire        i2c_spo2_updated,
    output wire        i2c_temp_updated,
    output wire [31:0] i2c_spo2_timestamp,
    output wire [31:0] i2c_temp_timestamp,
    output wire        i2c_input_invalid,
    output wire [31:0] i2c_accepted_count,
    output wire [31:0] i2c_protocol_error_count
);

spi_slave u_spi (
    .sys_clk              (sys_clk),
    .rst_n                (rst_n),
    .spi_sck              (spi_sck),
    .spi_mosi             (spi_mosi),
    .spi_cs_n             (spi_cs_n),
    .rx_data              (spi_rx_data),
    .rx_valid             (spi_rx_valid),
    .channel              (spi_channel),
    .protocol_error       (spi_protocol_error),
    .accepted_count       (spi_accepted_count),
    .protocol_error_count (spi_protocol_error_count),
    .eeg_accepted_count   (spi_eeg_accepted_count),
    .ecg_accepted_count   (spi_ecg_accepted_count),
    .eeg_error_count      (spi_eeg_error_count),
    .ecg_error_count      (spi_ecg_error_count)
);

uart_top #(
    .CLK_FRE                  (UART_CLK_FRE),
    .BAUD_RATE                (UART_BAUD_RATE),
    .INTERBYTE_TIMEOUT_CYCLES (2000)
) u_uart (
    .sys_clk              (sys_clk),
    .rst_n                (rst_n),
    .uart_rx              (uart_rx),
    .uart_tx              (uart_tx),
    .emg_sample           (uart_emg_sample),
    .emg_valid            (uart_emg_valid),
    .dbg_data             (uart_dbg_data),
    .dbg_valid            (uart_dbg_valid),
    .dbg_ready            (uart_dbg_ready),
    .protocol_error       (uart_protocol_error),
    .accepted_count       (uart_accepted_count),
    .protocol_error_count (uart_protocol_error_count),
    .checksum_error_count (uart_checksum_error_count),
    .framing_error_count  (uart_framing_error_count),
    .timeout_error_count  (uart_timeout_error_count)
);

tri1 i2c_bus_sda;
assign i2c_bus_sda = i2c_sda_drive_low ? 1'b0 : 1'bz;
assign i2c_sda_in  = i2c_bus_sda;

i2c_slave #(
    .I2C_ADDR (I2C_ADDR),
    .CLK_FRE  (UART_CLK_FRE)
) u_i2c (
    .sys_clk              (sys_clk),
    .rst_n                (rst_n),
    .scl                  (i2c_scl),
    .sda                  (i2c_bus_sda),
    .spo2_raw             (i2c_spo2_raw),
    .temp_raw             (i2c_temp_raw),
    .data_updated         (i2c_data_updated),
    .spo2_valid           (i2c_spo2_valid),
    .temp_valid           (i2c_temp_valid),
    .spo2_updated         (i2c_spo2_updated),
    .temp_updated         (i2c_temp_updated),
    .spo2_timestamp       (i2c_spo2_timestamp),
    .temp_timestamp       (i2c_temp_timestamp),
    .input_invalid        (i2c_input_invalid),
    .accepted_count       (i2c_accepted_count),
    .protocol_error_count (i2c_protocol_error_count)
);

endmodule
`default_nettype wire
