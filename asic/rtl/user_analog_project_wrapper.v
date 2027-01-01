// SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
// SPDX-License-Identifier: Apache-2.0
`timescale 1ns/1ps
`default_nettype none
// =============================================================================
// user_analog_project_wrapper.v — Pure Structural Caravan Tape-Out Wrapper
// =============================================================================
//
// Exact port signature matching official Efabless/Caravan
// `caravel_user_project_analog/verilog/rtl/user_analog_project_wrapper.v`
// (27 GPIOs, 18 gpio_analog/noesd, 11 io_analog, 3 clamps, 128 LA, 3 IRQs).
//
// PURE STRUCTURAL HIERARCHY (0 standalone glue logic — all decode/mux/arbiters
// live inside `asic_top_glue`, and `la_data_out[127:32]` are driven by 96
// independent `conb_1/LO` tie cells in `asic_la_tie_bank` with 0 metal shorts
// to `vssd1` for full-chip Netgen LVS):
//   - 9 Digital Hard Macros:
//       wishbone_apb_bridge (ACK_ON_ERR=1 non-hang Caravan mode),
//       asic_boot_diag_ctrl, watchdog_timer, spi_master, i2c_master,
//       sensor_acq_ctrl, spi_tft_ctrl, uart_waveform_streamer, analog_ctrl_if
//   - 1 Top Glue Hard Macro:  asic_top_glue
//   - 1 South Tie-Low Strip:  asic_la_tie_bank (96x conb_1 LO)
//   - 1 SRAM Macro:           sky130_sram_1rw1r_64x256_8 (2 KiB, direct pclk)
//   - 1 Analog Macro:         sky130_analog_subsystem_top
// =============================================================================
`ifndef MPRJ_IO_PADS
`define MPRJ_IO_PADS 38
`endif
`ifndef ANALOG_PADS
`define ANALOG_PADS 11
`endif

module user_analog_project_wrapper (
`ifdef USE_POWER_PINS
    inout  wire vdda1,
    inout  wire vdda2,
    inout  wire vssa1,
    inout  wire vssa2,
    inout  wire vccd1,
    inout  wire vccd2,
    inout  wire vssd1,
    inout  wire vssd2,
`endif

    // Wishbone Slave ports (WB MI A)
    input  wire                                 wb_clk_i,
    input  wire                                 wb_rst_i,
    input  wire                                 wbs_stb_i,
    input  wire                                 wbs_cyc_i,
    input  wire                                 wbs_we_i,
    input  wire [3:0]                           wbs_sel_i,
    input  wire [31:0]                          wbs_dat_i,
    input  wire [31:0]                          wbs_adr_i,
    output wire                                 wbs_ack_o,
    output wire [31:0]                          wbs_dat_o,

    // Logic Analyzer Signals
    input  wire [127:0]                         la_data_in,
    output wire [127:0]                         la_data_out,
    input  wire [127:0]                         la_oenb,

    // GPIOs (27 digital pads: io[26:14] <-> mprj_io[37:25], io[13:0] <-> mprj_io[13:0])
    input  wire [`MPRJ_IO_PADS-`ANALOG_PADS-1:0] io_in,
    input  wire [`MPRJ_IO_PADS-`ANALOG_PADS-1:0] io_in_3v3,
    output wire [`MPRJ_IO_PADS-`ANALOG_PADS-1:0] io_out,
    output wire [`MPRJ_IO_PADS-`ANALOG_PADS-1:0] io_oeb,

    // Analog connections via GPIO pads (direct, no ESD)
    inout  wire [`MPRJ_IO_PADS-`ANALOG_PADS-10:0] gpio_analog,
    inout  wire [`MPRJ_IO_PADS-`ANALOG_PADS-10:0] gpio_noesd,

    // Dedicated analog pads (mprj_io[24:14])
    inout  wire [`ANALOG_PADS-1:0]              io_analog,

    // Analog pad ESD clamps (mprj_io[20:18])
    inout  wire [2:0]                           io_clamp_high,
    inout  wire [2:0]                           io_clamp_low,

    // Independent clock
    input  wire                                 user_clock2,

    // User maskable interrupt signals
    output wire [2:0]                           user_irq
);

    // Pure structural wiring: clock alias and reset net generated inside asic_top_glue
    wire pclk = wb_clk_i;
    wire presetn;

    // Internal APB3 fabric nets
    wire [31:0] apb_paddr, apb_pwdata, apb_prdata;
    wire [3:0]  apb_pstrb;
    wire        apb_psel, apb_penable, apb_pwrite, apb_pready, apb_pslverr;
    wire        wb_bus_timeout, wbs_err;
    wire [15:0] cfg_wb_timeout;

    wire psel_boot, psel_wdt, psel_spi, psel_i2c, psel_acq, psel_uart, psel_analog;
    wire [31:0] prdata_boot, prdata_wdt, prdata_spi, prdata_i2c;
    wire [31:0] prdata_acq, prdata_uart, prdata_analog;
    wire pready_boot, pready_wdt, pready_spi, pready_i2c;
    wire pready_acq, pready_uart, pready_analog;
    wire pslverr_boot, pslverr_wdt, pslverr_spi, pslverr_i2c;
    wire pslverr_acq, pslverr_uart, pslverr_analog;

    // BIST <-> Scratch SRAM nets (OpenRAM default OR CF_SRAM_1024x32 compile-time option)
    wire        bist_active, bist_csb, bist_web;
    wire [3:0]  bist_wmask;
    wire [8:0]  bist_addr;
    wire [31:0] bist_din, bist_dout;

`ifdef USE_CF_SRAM_1024X32
    wire        cf_sram_en, cf_sram_r_wb, cf_sram_tie_lo, cf_sram_tie_hi;
    wire [31:0] cf_sram_ben, cf_sram_di, cf_sram_do;
    wire [9:0]  cf_sram_ad;
    /* verilator lint_off UNUSEDSIGNAL */
    wire        cf_sram_scan_out_unused;
    /* verilator lint_on UNUSEDSIGNAL */
`else
    wire        sram_csb0, sram_web0, sram_csb1;
    wire [7:0]  sram_wmask0, sram_addr0, sram_addr1;
    wire [63:0] sram_din0, sram_dout0;
    /* verilator lint_off UNUSEDSIGNAL */
    wire [63:0] sram_dout1_unused;
    /* verilator lint_on UNUSEDSIGNAL */
`endif

    // Boot / diag / DFT / WDT
    wire        boot_auto_en, flash_wait, ext_rst;
    wire        flash_cs_n, flash_sck, flash_mosi, flash_miso;
    wire        cpu_hold_rst, safe_mode, sw_rst_pulse, dft_mode;
    wire        spi_loopback, uart_loopback, i2c_loopback;
    wire [7:0]  diag_obs;
    wire        diag_irq, uart_tx_lb;
    wire [3:0]  ai_handoff_level;
    wire        ai_sample_ovf;
    wire [14:0] ai_sram_tile_base;
    wire        wdt_irq, wdt_reset, wdt_hw_kick;

    // Peripherals
    wire        spi_sclk, spi_mosi, spi_miso, spi_irq;
    wire [3:0]  spi_cs_n;
    wire        i2c_scl_in, i2c_scl_oe, i2c_sda_in, i2c_sda_oe, i2c_irq;

    // Acquisition / TFT / UART
    wire        acq_sample_req, acq_sample_grant, acq_drdy, acq_sample_valid;
    wire [15:0] acq_sample_data;
    wire [3:0]  acq_sample_ch;
    wire        acq_sensor_connected, acq_irq, acq_wdt_kick;

    wire        tft_rst, tft_rst_n, tft_cs_n, tft_dc, tft_sck, tft_mosi;
    wire        tft_busy, tft_ready, tft_init_done, tft_frame_done;
    wire        tft_win_valid, tft_win_ready, tft_pix_valid, tft_pix_ready;
    wire [15:0] tft_win_x0, tft_win_x1, tft_win_y0, tft_win_y1, tft_pix_rgb565;
    wire        tft_sample_grant, tft_pix_pause;

    wire        uart_sample_valid, uart_tx, uart_busy, uart_frame_done_irq;
    wire [15:0] uart_sample_data;
    wire [3:0]  uart_sample_ch;
    wire [7:0]  uart_tech_status;

    // Analog control & status nets (digital <-> analog island)
    wire        ana_afe_en, ana_pga_gain_sel, ana_rld_en;
    wire        ana_afe_bypass, ana_afe_bypass_n;
    wire [1:0]  ana_cal_mux_sel;
    wire        ana_ldo_en, ana_bias_en;
    wire [3:0]  ana_bias_trim, ana_bgr_trim, ana_ldo_trim;
    wire        ana_adc_en, ana_adc_start, ana_adc_clk, ana_adc_eoc;
    wire [11:0] ana_adc_data;
    wire        ana_clip_flag, ana_lead_off_flag, ana_por_ok, ana_bgr_ok;
    wire        ana_adc_to_acq_en, ana_adc_sample_valid;
    wire [15:0] ana_adc_sample_data;
    wire [3:0]  ana_adc_sample_ch;
    wire        ana_irq;

    // -------------------------------------------------------------------------
    // 0. Clean Tie-Low Cell Bank for Unused Upper Logic Analyzer Outputs [127:32]
    //    (Zero metal short to vssd1; preserves all 96 distinct subckt ports in LVS)
    // -------------------------------------------------------------------------
    asic_la_tie_bank u_asic_la_tie_bank (
`ifdef USE_POWER_PINS
        .VPWR    (vccd1),
        .VGND    (vssd1),
`endif
        .la_lo_o (la_data_out[127:32])
    );

    // -------------------------------------------------------------------------
    // 1. Wishbone B4 Slave -> APB3 Master Bridge (Caravan Non-Hang Mode)
    //    Caravan wrapper lacks wbs_err_o back to Management SoC: ACK_ON_ERR=1
    //    guarantees a single-cycle wbs_ack_o + 32'hDEAD_BEEF on pslverr/timeout
    //    while latching sticky fault status + user_irq[2] inside asic_top_glue.
    // -------------------------------------------------------------------------
    wishbone_apb_bridge #(
        .ACK_ON_ERR (1'b1),
        .ERR_RDATA  (32'hDEAD_BEEF)
    ) u_wishbone_apb_bridge (
`ifdef USE_POWER_PINS
        .VPWR           (vccd1),
        .VGND           (vssd1),
`endif
        .wb_clk_i       (wb_clk_i),
        .wb_rst_i       (wb_rst_i),
        .wbs_stb_i      (wbs_stb_i),
        .wbs_cyc_i      (wbs_cyc_i),
        .wbs_we_i       (wbs_we_i),
        .wbs_sel_i      (wbs_sel_i),
        .wbs_adr_i      (wbs_adr_i),
        .wbs_dat_i      (wbs_dat_i),
        .wbs_ack_o      (wbs_ack_o),
        .wbs_dat_o      (wbs_dat_o),
        .wbs_err_o      (wbs_err),
        .cfg_timeout_i  (cfg_wb_timeout),
        .timeout_flag_o (wb_bus_timeout),
        .paddr          (apb_paddr),
        .psel           (apb_psel),
        .penable        (apb_penable),
        .pwrite         (apb_pwrite),
        .pwdata         (apb_pwdata),
        .pstrb          (apb_pstrb),
        .prdata         (apb_prdata),
        .pready         (apb_pready),
        .pslverr        (apb_pslverr)
    );

    // -------------------------------------------------------------------------
    // 2. Top-Level Glue Hard Macro
    // -------------------------------------------------------------------------
    asic_top_glue u_asic_top_glue (
`ifdef USE_POWER_PINS
        .VPWR                   (vccd1),
        .VGND                   (vssd1),
`endif
        .pclk                   (pclk),
        .wb_rst_i               (wb_rst_i),
        .presetn_o              (presetn),
        .apb_paddr_i            (apb_paddr),
        .apb_psel_i             (apb_psel),
        .apb_penable_i          (apb_penable),
        .apb_pwrite_i           (apb_pwrite),
        .apb_pwdata_i           (apb_pwdata),
        .apb_pstrb_i            (apb_pstrb),
        .apb_prdata_o           (apb_prdata),
        .apb_pready_o           (apb_pready),
        .apb_pslverr_o          (apb_pslverr),
        .wb_bus_timeout_i       (wb_bus_timeout),
        .wbs_err_i              (wbs_err),
        .cfg_wb_timeout_o       (cfg_wb_timeout),
        .psel_boot_o            (psel_boot),
        .psel_wdt_o             (psel_wdt),
        .psel_spi_o             (psel_spi),
        .psel_i2c_o             (psel_i2c),
        .psel_acq_o             (psel_acq),
        .psel_uart_o            (psel_uart),
        .psel_analog_o          (psel_analog),
        .prdata_boot_i          (prdata_boot),
        .pready_boot_i          (pready_boot),
        .pslverr_boot_i         (pslverr_boot),
        .prdata_wdt_i           (prdata_wdt),
        .pready_wdt_i           (pready_wdt),
        .pslverr_wdt_i          (pslverr_wdt),
        .prdata_spi_i           (prdata_spi),
        .pready_spi_i           (pready_spi),
        .pslverr_spi_i          (pslverr_spi),
        .prdata_i2c_i           (prdata_i2c),
        .pready_i2c_i           (pready_i2c),
        .pslverr_i2c_i          (pslverr_i2c),
        .prdata_acq_i           (prdata_acq),
        .pready_acq_i           (pready_acq),
        .pslverr_acq_i          (pslverr_acq),
        .prdata_uart_i          (prdata_uart),
        .pready_uart_i          (pready_uart),
        .pslverr_uart_i         (pslverr_uart),
        .prdata_analog_i        (prdata_analog),
        .pready_analog_i        (pready_analog),
        .pslverr_analog_i       (pslverr_analog),
        .bist_active_i          (bist_active),
        .bist_csb_i             (bist_csb),
        .bist_web_i             (bist_web),
        .bist_wmask_i           (bist_wmask),
        .bist_addr_i            (bist_addr),
        .bist_din_i             (bist_din),
        .bist_dout_o            (bist_dout),
`ifdef USE_CF_SRAM_1024X32
        .cf_sram_en_o           (cf_sram_en),
        .cf_sram_r_wb_o         (cf_sram_r_wb),
        .cf_sram_ben_o          (cf_sram_ben),
        .cf_sram_ad_o           (cf_sram_ad),
        .cf_sram_di_o           (cf_sram_di),
        .cf_sram_do_i           (cf_sram_do),
        .cf_sram_tie_lo_o       (cf_sram_tie_lo),
        .cf_sram_tie_hi_o       (cf_sram_tie_hi),
`else
        .sram_csb0_o            (sram_csb0),
        .sram_web0_o            (sram_web0),
        .sram_wmask0_o          (sram_wmask0),
        .sram_addr0_o           (sram_addr0),
        .sram_din0_o            (sram_din0),
        .sram_dout0_i           (sram_dout0),
        .sram_csb1_o            (sram_csb1),
        .sram_addr1_o           (sram_addr1),
`endif
        .cpu_hold_rst_i         (cpu_hold_rst),
        .safe_mode_i            (safe_mode),
        .sw_rst_pulse_i         (sw_rst_pulse),
        .dft_mode_i             (dft_mode),
        .spi_loopback_i         (spi_loopback),
        .uart_loopback_i        (uart_loopback),
        .i2c_loopback_i         (i2c_loopback),
        .diag_obs_i             (diag_obs),
        .diag_irq_i             (diag_irq),
        .uart_tx_lb_o           (uart_tx_lb),
        .ai_handoff_level_o     (ai_handoff_level),
        .ai_sample_ovf_o        (ai_sample_ovf),
        .ai_sram_tile_base_i    (ai_sram_tile_base),
        .wdt_irq_i              (wdt_irq),
        .wdt_reset_i            (wdt_reset),
        .wdt_hw_kick_o          (wdt_hw_kick),
        .boot_auto_en_o         (boot_auto_en),
        .flash_wait_o           (flash_wait),
        .ext_rst_o              (ext_rst),
        .flash_cs_n_i           (flash_cs_n),
        .flash_sck_i            (flash_sck),
        .flash_mosi_i           (flash_mosi),
        .flash_miso_o           (flash_miso),
        .spi_sclk_i             (spi_sclk),
        .spi_mosi_i             (spi_mosi),
        .spi_miso_o             (spi_miso),
        .spi_cs_n_i             (spi_cs_n),
        .spi_irq_i              (spi_irq),
        .i2c_scl_in_o           (i2c_scl_in),
        .i2c_scl_oe_i           (i2c_scl_oe),
        .i2c_sda_in_o           (i2c_sda_in),
        .i2c_sda_oe_i           (i2c_sda_oe),
        .i2c_irq_i              (i2c_irq),
        .acq_sample_req_i       (acq_sample_req),
        .acq_sample_grant_o     (acq_sample_grant),
        .acq_drdy_o             (acq_drdy),
        .acq_sample_valid_o     (acq_sample_valid),
        .acq_sample_data_o      (acq_sample_data),
        .acq_sample_ch_o        (acq_sample_ch),
        .acq_sensor_connected_o (acq_sensor_connected),
        .acq_irq_i              (acq_irq),
        .acq_wdt_kick_i         (acq_wdt_kick),
        .ana_adc_to_acq_en_i    (ana_adc_to_acq_en),
        .ana_adc_sample_valid_i (ana_adc_sample_valid),
        .ana_adc_sample_data_i  (ana_adc_sample_data),
        .ana_adc_sample_ch_i    (ana_adc_sample_ch),
        .ana_irq_i              (ana_irq),
        .tft_rst_o              (tft_rst),
        .tft_rst_n_i            (tft_rst_n),
        .tft_cs_n_i             (tft_cs_n),
        .tft_dc_i               (tft_dc),
        .tft_sck_i              (tft_sck),
        .tft_mosi_i             (tft_mosi),
        .tft_busy_i             (tft_busy),
        .tft_ready_i            (tft_ready),
        .tft_init_done_i        (tft_init_done),
        .tft_frame_done_i       (tft_frame_done),
        .tft_win_valid_o        (tft_win_valid),
        .tft_win_ready_i        (tft_win_ready),
        .tft_win_x0_o           (tft_win_x0),
        .tft_win_x1_o           (tft_win_x1),
        .tft_win_y0_o           (tft_win_y0),
        .tft_win_y1_o           (tft_win_y1),
        .tft_pix_valid_o        (tft_pix_valid),
        .tft_pix_ready_i        (tft_pix_ready),
        .tft_pix_rgb565_o       (tft_pix_rgb565),
        .tft_sample_grant_i     (tft_sample_grant),
        .tft_pix_pause_i        (tft_pix_pause),
        .uart_sample_valid_o    (uart_sample_valid),
        .uart_sample_data_o     (uart_sample_data),
        .uart_sample_ch_o       (uart_sample_ch),
        .uart_tech_status_o     (uart_tech_status),
        .uart_tx_i              (uart_tx),
        .uart_busy_i            (uart_busy),
        .uart_frame_done_irq_i  (uart_frame_done_irq),
        .io_in_i                (io_in),
        .io_out_o               (io_out),
        .io_oeb_o               (io_oeb),
        .la_data_in_i           (la_data_in[31:0]),
        .la_data_out_o          (la_data_out[31:0]),
        .user_irq_o             (user_irq)
    );

    // -------------------------------------------------------------------------
    // 3. Remaining 8 Digital Hard Macros
    // -------------------------------------------------------------------------
    asic_boot_diag_ctrl u_asic_boot_diag_ctrl (
`ifdef USE_POWER_PINS
        .VPWR                (vccd1),
        .VGND                (vssd1),
`endif
        .pclk                (pclk),
        .presetn             (presetn),
        .psel                (psel_boot),
        .penable             (apb_penable),
        .pwrite              (apb_pwrite),
        .paddr               (apb_paddr[7:0]),
        .pwdata              (apb_pwdata),
        .pstrb               (apb_pstrb),
        .prdata              (prdata_boot),
        .pready              (pready_boot),
        .pslverr             (pslverr_boot),
        .boot_auto_en_i      (boot_auto_en),
        .flash_wait_i        (flash_wait),
        .wdt_reset_i         (wdt_reset),
        .wdt_irq_i           (wdt_irq),
        .ext_rst_i           (ext_rst),
        .bus_timeout_i       (wb_bus_timeout),
        .flash_cs_n_o        (flash_cs_n),
        .flash_sck_o         (flash_sck),
        .flash_mosi_o        (flash_mosi),
        .flash_miso_i        (flash_miso),
        .bist_active_o       (bist_active),
        .bist_csb_o          (bist_csb),
        .bist_web_o          (bist_web),
        .bist_wmask_o        (bist_wmask),
        .bist_addr_o         (bist_addr),
        .bist_din_o          (bist_din),
        .bist_dout_i         (bist_dout),
        .ai_handoff_level_i  (ai_handoff_level),
        .ai_sample_ovf_i     (ai_sample_ovf),
        .ai_sram_tile_base_o (ai_sram_tile_base),
        .uart_tx_lb_i        (uart_tx_lb),
        .cpu_hold_rst_o      (cpu_hold_rst),
        .safe_mode_o         (safe_mode),
        .sw_rst_pulse_o      (sw_rst_pulse),
        .dft_mode_o          (dft_mode),
        .spi_loopback_o      (spi_loopback),
        .uart_loopback_o     (uart_loopback),
        .i2c_loopback_o      (i2c_loopback),
        .diag_obs_o          (diag_obs),
        .diag_irq_o          (diag_irq)
    );

    watchdog_timer u_watchdog_timer (
`ifdef USE_POWER_PINS
        .VPWR        (vccd1),
        .VGND        (vssd1),
`endif
        .pclk        (pclk),
        .presetn     (presetn),
        .psel        (psel_wdt),
        .penable     (apb_penable),
        .pwrite      (apb_pwrite),
        .paddr       (apb_paddr[7:0]),
        .pwdata      (apb_pwdata),
        .prdata      (prdata_wdt),
        .pready      (pready_wdt),
        .pslverr     (pslverr_wdt),
        .hw_kick_i   (wdt_hw_kick),
        .wdt_irq_o   (wdt_irq),
        .wdt_reset_o (wdt_reset)
    );

    spi_master u_spi_master (
`ifdef USE_POWER_PINS
        .VPWR       (vccd1),
        .VGND       (vssd1),
`endif
        .pclk       (pclk),
        .presetn    (presetn),
        .psel       (psel_spi),
        .penable    (apb_penable),
        .pwrite     (apb_pwrite),
        .paddr      (apb_paddr[7:0]),
        .pwdata     (apb_pwdata),
        .prdata     (prdata_spi),
        .pready     (pready_spi),
        .pslverr    (pslverr_spi),
        .spi_sclk_o (spi_sclk),
        .spi_mosi_o (spi_mosi),
        .spi_miso_i (spi_miso),
        .spi_cs_n_o (spi_cs_n),
        .irq_o      (spi_irq)
    );

    i2c_master u_i2c_master (
`ifdef USE_POWER_PINS
        .VPWR     (vccd1),
        .VGND     (vssd1),
`endif
        .pclk     (pclk),
        .presetn  (presetn),
        .psel     (psel_i2c),
        .penable  (apb_penable),
        .pwrite   (apb_pwrite),
        .paddr    (apb_paddr[7:0]),
        .pwdata   (apb_pwdata),
        .prdata   (prdata_i2c),
        .pready   (pready_i2c),
        .pslverr  (pslverr_i2c),
        .scl_i    (i2c_scl_in),
        .scl_oe_o (i2c_scl_oe),
        .sda_i    (i2c_sda_in),
        .sda_oe_o (i2c_sda_oe),
        .irq_o    (i2c_irq)
    );

    sensor_acq_ctrl u_sensor_acq_ctrl (
`ifdef USE_POWER_PINS
        .VPWR               (vccd1),
        .VGND               (vssd1),
`endif
        .pclk               (pclk),
        .presetn            (presetn),
        .psel               (psel_acq),
        .penable            (apb_penable),
        .pwrite             (apb_pwrite),
        .paddr              (apb_paddr[7:0]),
        .pwdata             (apb_pwdata),
        .prdata             (prdata_acq),
        .pready             (pready_acq),
        .pslverr            (pslverr_acq),
        .drdy_i             (acq_drdy),
        .sample_req_o       (acq_sample_req),
        .sample_grant_i     (acq_sample_grant),
        .sample_in_valid_i  (acq_sample_valid),
        .sample_in_data_i   (acq_sample_data),
        .sample_in_ch_i     (acq_sample_ch),
        .sensor_connected_i (acq_sensor_connected),
        .irq_o              (acq_irq),
        .wdt_kick_o         (acq_wdt_kick)
    );

    spi_tft_ctrl u_spi_tft_ctrl (
`ifdef USE_POWER_PINS
        .VPWR         (vccd1),
        .VGND         (vssd1),
`endif
        .clk          (pclk),
        .rst          (tft_rst),
        .tft_rst_n    (tft_rst_n),
        .cs_n         (tft_cs_n),
        .dc           (tft_dc),
        .sck          (tft_sck),
        .mosi         (tft_mosi),
        .busy         (tft_busy),
        .ready        (tft_ready),
        .init_done    (tft_init_done),
        .frame_done   (tft_frame_done),
        .win_valid    (tft_win_valid),
        .win_ready    (tft_win_ready),
        .win_x0       (tft_win_x0),
        .win_x1       (tft_win_x1),
        .win_y0       (tft_win_y0),
        .win_y1       (tft_win_y1),
        .pix_valid    (tft_pix_valid),
        .pix_ready    (tft_pix_ready),
        .pix_rgb565   (tft_pix_rgb565),
        .sample_req   (acq_sample_req),
        .sample_grant (tft_sample_grant),
        .pix_pause    (tft_pix_pause)
    );

    uart_waveform_streamer u_uart_waveform_streamer (
`ifdef USE_POWER_PINS
        .VPWR             (vccd1),
        .VGND             (vssd1),
`endif
        .pclk             (pclk),
        .presetn          (presetn),
        .psel             (psel_uart),
        .penable          (apb_penable),
        .pwrite           (apb_pwrite),
        .paddr            (apb_paddr[7:0]),
        .pwdata           (apb_pwdata),
        .prdata           (prdata_uart),
        .pready           (pready_uart),
        .pslverr          (pslverr_uart),
        .sample_valid_i   (uart_sample_valid),
        .sample_data_i    (uart_sample_data),
        .sample_ch_i      (uart_sample_ch),
        .tech_status_i    (uart_tech_status),
        .priority_pause_i (acq_sample_req),
        .uart_tx_o        (uart_tx),
        .busy_o           (uart_busy),
        .frame_done_irq_o (uart_frame_done_irq)
    );

    analog_ctrl_if u_analog_ctrl_if (
`ifdef USE_POWER_PINS
        .VPWR               (vccd1),
        .VGND               (vssd1),
`endif
        .pclk               (pclk),
        .presetn            (presetn),
        .psel               (psel_analog),
        .penable            (apb_penable),
        .pwrite             (apb_pwrite),
        .paddr              (apb_paddr[7:0]),
        .pwdata             (apb_pwdata),
        .prdata             (prdata_analog),
        .pready             (pready_analog),
        .pslverr            (pslverr_analog),
        .adc_eoc_i          (ana_adc_eoc),
        .adc_data_i         (ana_adc_data),
        .clip_flag_i        (ana_clip_flag),
        .lead_off_flag_i    (ana_lead_off_flag),
        .por_ok_i           (ana_por_ok),
        .bgr_ok_i           (ana_bgr_ok),
        .afe_en_o           (ana_afe_en),
        .pga_gain_sel_o     (ana_pga_gain_sel),
        .rld_en_o           (ana_rld_en),
        .afe_bypass_o       (ana_afe_bypass),
        .afe_bypass_n_o     (ana_afe_bypass_n),
        .cal_mux_sel_o      (ana_cal_mux_sel),
        .ldo_en_o           (ana_ldo_en),
        .bias_en_o          (ana_bias_en),
        .bias_trim_o        (ana_bias_trim),
        .bgr_trim_o         (ana_bgr_trim),
        .ldo_trim_o         (ana_ldo_trim),
        .adc_en_o           (ana_adc_en),
        .adc_start_o        (ana_adc_start),
        .adc_clk_o          (ana_adc_clk),
        .adc_to_acq_en_o    (ana_adc_to_acq_en),
        .adc_sample_valid_o (ana_adc_sample_valid),
        .adc_sample_data_o  (ana_adc_sample_data),
        .adc_sample_ch_o    (ana_adc_sample_ch),
        .irq_o              (ana_irq)
    );

    // -------------------------------------------------------------------------
    // 4. Scratch SRAM Macro (direct top-level pclk for zero-skew clock tree)
    //    - Define USE_CF_SRAM_1024X32 once Gate 1 unlocks ChipFoundry IPM macro
    //    - Default retains sky130_sram_1rw1r_64x256_8 for baseline compatibility
    // -------------------------------------------------------------------------
`ifdef USE_CF_SRAM_1024X32
    CF_SRAM_1024x32 u_cf_sram_4kb (
`ifdef USE_POWER_PINS
        .vgnd      (vssd1),
        .vnb       (vssd1),
        .vpb       (vccd1),
        .vpwra     (vccd1),
        .vpwrm     (vccd1),
        .vpwrp     (vccd1),
`endif
        .CLKin     (pclk),
        .EN        (cf_sram_en),
        .R_WB      (cf_sram_r_wb),
        .BEN       (cf_sram_ben),
        .AD        (cf_sram_ad),
        .DI        (cf_sram_di),
        .DO        (cf_sram_do),
        .TM        (cf_sram_tie_lo),
        .SM        (cf_sram_tie_lo),
        .WLBI      (cf_sram_tie_lo),
        .WLOFF     (cf_sram_tie_lo),
        .ScanInCC  (cf_sram_tie_lo),
        .ScanInDL  (cf_sram_tie_lo),
        .ScanInDR  (cf_sram_tie_lo),
        .ScanOutCC (cf_sram_scan_out_unused),
        .vpwrac    (cf_sram_tie_hi),
        .vpwrpc    (cf_sram_tie_hi)
    );
`else
    sky130_sram_1rw1r_64x256_8 u_openram_2kb (
`ifdef USE_POWER_PINS
        .vdd    (vccd1),
        .gnd    (vssd1),
`endif
        .clk0   (pclk),
        .csb0   (sram_csb0),
        .web0   (sram_web0),
        .wmask0 (sram_wmask0),
        .addr0  (sram_addr0),
        .din0   (sram_din0),
        .dout0  (sram_dout0),
        .clk1   (pclk),
        .csb1   (sram_csb1),
        .addr1  (sram_addr1),
        .dout1  (sram_dout1_unused)
    );
`endif

    // -------------------------------------------------------------------------
    // 5. Analog Subsystem Macro (isolated DNW + Double Guard Ring domain)
    // -------------------------------------------------------------------------
    sky130_analog_subsystem_top u_sky130_analog_subsystem_top (
`ifdef USE_POWER_PINS
        .vdda1           (vdda1),
        .vssa1           (vssa1),
`endif
        .afe_in_p        (io_analog[0]),
        .afe_in_n        (io_analog[1]),
        .vbg_ref_out     (io_analog[2]),
        .afe_rld_out     (io_analog[3]),
        .afe_vcm_buf     (io_analog[4]),
        .afe_cal_in      (io_analog[5]),
        .afe_pga_out_mon (io_analog[6]),
        .afe_lpf_out_mon (io_analog[7]),
        .afe_ibias_ext   (io_analog[8]),
        .afe_bypass_p    (io_analog[9]),
        .ldo_vout_mon    (io_analog[10]),
        .afe_en          (ana_afe_en),
        .pga_gain_sel    (ana_pga_gain_sel),
        .rld_en          (ana_rld_en),
        .afe_bypass      (ana_afe_bypass),
        .afe_bypass_n    (ana_afe_bypass_n),
        .cal_mux_sel     (ana_cal_mux_sel),
        .ldo_en          (ana_ldo_en),
        .bias_en         (ana_bias_en),
        .bias_trim       (ana_bias_trim),
        .bgr_trim        (ana_bgr_trim),
        .ldo_trim        (ana_ldo_trim),
        .adc_en          (ana_adc_en),
        .adc_start       (ana_adc_start),
        .adc_clk         (ana_adc_clk),
        .adc_eoc         (ana_adc_eoc),
        .adc_data        (ana_adc_data),
        .clip_flag       (ana_clip_flag),
        .lead_off_flag   (ana_lead_off_flag),
        .por_ok          (ana_por_ok),
        .bgr_ok          (ana_bgr_ok)
    );

    /* verilator lint_off UNUSEDSIGNAL */
`ifdef USE_CF_SRAM_1024X32
    wire _unused_wrap = (^la_data_in[127:32]) ^ (^la_oenb) ^ (^io_in_3v3) ^
                        user_clock2 ^ cf_sram_scan_out_unused ^
                        (^gpio_analog) ^ (^gpio_noesd) ^
                        (^io_clamp_high) ^ (^io_clamp_low);
`else
    wire _unused_wrap = (^la_data_in[127:32]) ^ (^la_oenb) ^ (^io_in_3v3) ^
                        user_clock2 ^ (^sram_dout1_unused) ^
                        (^gpio_analog) ^ (^gpio_noesd) ^
                        (^io_clamp_high) ^ (^io_clamp_low);
`endif
    /* verilator lint_on UNUSEDSIGNAL */

endmodule
`default_nettype wire
