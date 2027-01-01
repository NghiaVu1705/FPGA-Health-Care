// SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
// SPDX-License-Identifier: Apache-2.0
// =============================================================================
// user_defines.v — Caravan SKY130A Power-On GPIO Configuration Defines
// =============================================================================
//
// Official Caravel/Caravan (`caravel_user_project_analog`) user GPIO power-on
// initialization defines matching `asic/rtl/asic_top_glue.v` and
// `asic/rtl/user_analog_project_wrapper.v`.
//
// Boot / Bring-Up Safety Rules:
//   - mprj_io[0]     : Management JTAG (hardwired by Caravan at power-on)
//   - mprj_io[1..4]  : Management Housekeeping SPI (hardwired by Caravan at
//                      power-on; user wrapper keeps io_oeb[4:0]=5'b11111 at
//                      reset so flash programming / HKSPI bring-up is never
//                      contended)
//   - mprj_io[5..6]  : Management UART RX/TX (kept MGMT_STD_* at boot for
//                      bring-up console; user wrapper keeps io_oeb[6:5]=2'b11)
//   - mprj_io[14..24]: Dedicated bare analog pads `io_analog[0..10]` (Caravan
//                      skips digital GPIO control on 14..24; valid 13-bit
//                      `GPIO_MODE_USER_STD_ANALOG` assigned for precheck)
// =============================================================================

`default_nettype none

`ifndef __USER_DEFINES_H
`define __USER_DEFINES_H

`ifndef GPIO_MODE_INVALID
`define GPIO_MODE_INVALID                  13'hXXXX
`endif

`ifndef GPIO_MODE_MGMT_STD_INPUT_NOPULL
`define GPIO_MODE_MGMT_STD_INPUT_NOPULL    13'h0403
`define GPIO_MODE_MGMT_STD_INPUT_PULLDOWN  13'h0c01
`define GPIO_MODE_MGMT_STD_INPUT_PULLUP    13'h0801
`define GPIO_MODE_MGMT_STD_OUTPUT          13'h1809
`define GPIO_MODE_MGMT_STD_BIDIRECTIONAL   13'h1801
`define GPIO_MODE_MGMT_STD_ANALOG          13'h000b

`define GPIO_MODE_USER_STD_INPUT_NOPULL    13'h0402
`define GPIO_MODE_USER_STD_INPUT_PULLDOWN  13'h0c00
`define GPIO_MODE_USER_STD_INPUT_PULLUP    13'h0800
`define GPIO_MODE_USER_STD_OUTPUT          13'h1808
`define GPIO_MODE_USER_STD_BIDIRECTIONAL   13'h1800
`define GPIO_MODE_USER_STD_OUT_MONITORED   13'h1802
`define GPIO_MODE_USER_STD_ANALOG          13'h000a
`endif

// Management UART console preserved at boot (zero contention with user logic)
`define USER_CONFIG_GPIO_5_INIT  `GPIO_MODE_MGMT_STD_INPUT_NOPULL
`define USER_CONFIG_GPIO_6_INIT  `GPIO_MODE_MGMT_STD_OUTPUT

// Sensor SPI Master (ADS1299-4 / ADS131M04 / MCP3204) & External ADC DRDY
`define USER_CONFIG_GPIO_7_INIT  `GPIO_MODE_USER_STD_OUTPUT
`define USER_CONFIG_GPIO_8_INIT  `GPIO_MODE_USER_STD_OUTPUT
`define USER_CONFIG_GPIO_9_INIT  `GPIO_MODE_USER_STD_INPUT_NOPULL
`define USER_CONFIG_GPIO_10_INIT `GPIO_MODE_USER_STD_OUTPUT
`define USER_CONFIG_GPIO_11_INIT `GPIO_MODE_USER_STD_OUTPUT
`define USER_CONFIG_GPIO_12_INIT `GPIO_MODE_USER_STD_OUTPUT
`define USER_CONFIG_GPIO_13_INIT `GPIO_MODE_USER_STD_INPUT_NOPULL

// Caravan bare analog pads io_analog[0..10] (unused by Caravan digital GPIO chain)
`define USER_CONFIG_GPIO_14_INIT `GPIO_MODE_USER_STD_ANALOG
`define USER_CONFIG_GPIO_15_INIT `GPIO_MODE_USER_STD_ANALOG
`define USER_CONFIG_GPIO_16_INIT `GPIO_MODE_USER_STD_ANALOG
`define USER_CONFIG_GPIO_17_INIT `GPIO_MODE_USER_STD_ANALOG
`define USER_CONFIG_GPIO_18_INIT `GPIO_MODE_USER_STD_ANALOG
`define USER_CONFIG_GPIO_19_INIT `GPIO_MODE_USER_STD_ANALOG
`define USER_CONFIG_GPIO_20_INIT `GPIO_MODE_USER_STD_ANALOG
`define USER_CONFIG_GPIO_21_INIT `GPIO_MODE_USER_STD_ANALOG
`define USER_CONFIG_GPIO_22_INIT `GPIO_MODE_USER_STD_ANALOG
`define USER_CONFIG_GPIO_23_INIT `GPIO_MODE_USER_STD_ANALOG
`define USER_CONFIG_GPIO_24_INIT `GPIO_MODE_USER_STD_ANALOG

// Independent 4-line SPI TFT Display (ASIC-only, ILI9341 / ST7789)
`define USER_CONFIG_GPIO_25_INIT `GPIO_MODE_USER_STD_OUTPUT
`define USER_CONFIG_GPIO_26_INIT `GPIO_MODE_USER_STD_OUTPUT
`define USER_CONFIG_GPIO_27_INIT `GPIO_MODE_USER_STD_OUTPUT
`define USER_CONFIG_GPIO_28_INIT `GPIO_MODE_USER_STD_OUTPUT
`define USER_CONFIG_GPIO_29_INIT `GPIO_MODE_USER_STD_OUTPUT
`define USER_CONFIG_GPIO_30_INIT `GPIO_MODE_USER_STD_OUTPUT

// Open-drain I2C Master (out=0, oeb=~oe; requires external pull-up resistors)
`define USER_CONFIG_GPIO_31_INIT `GPIO_MODE_USER_STD_BIDIRECTIONAL
`define USER_CONFIG_GPIO_32_INIT `GPIO_MODE_USER_STD_BIDIRECTIONAL

// UART Waveform Streamer 8N1 TX (0xAA 0x55 CRC-8 telemetry)
`define USER_CONFIG_GPIO_33_INIT `GPIO_MODE_USER_STD_OUTPUT

// Sensor presence, external watchdog kick, external reset & combined diag IRQ
`define USER_CONFIG_GPIO_34_INIT `GPIO_MODE_USER_STD_INPUT_NOPULL
`define USER_CONFIG_GPIO_35_INIT `GPIO_MODE_USER_STD_INPUT_PULLDOWN
`define USER_CONFIG_GPIO_36_INIT `GPIO_MODE_USER_STD_INPUT_PULLDOWN
`define USER_CONFIG_GPIO_37_INIT `GPIO_MODE_USER_STD_OUTPUT

`endif // __USER_DEFINES_H
`default_nettype wire
