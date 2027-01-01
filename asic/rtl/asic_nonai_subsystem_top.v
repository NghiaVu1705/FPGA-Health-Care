// SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
// SPDX-License-Identifier: Apache-2.0
`timescale 1ns/1ps
`default_nettype none
// =============================================================================
// asic_nonai_subsystem_top.v — SKY130 Digital ASIC Non-AI Subsystem Top
// =============================================================================
//
// Integrates the Caravel/Caravan Wishbone B4 classic slave interface, APB3
// fabric, fail-safe SPI Flash boot/BIST/DFT controller, peripheral masters,
// priority sensor acquisition controller, SPI TFT + UART waveform display
// paths, non-AI scratch/BIST SRAM wrapper, and parameterized AI boundary ports
// (explicitly decoupled from the parallel BioTF-MinGRU 32 KiB/tile AI branch).
//
// Address Map (offset within Wishbone slave window, paddr[16:0]):
//   0x00000..0x000FF : Slot 0 — asic_boot_diag_ctrl (Boot/BIST/WDT-latch/ID/DFT/AI-cfg)
//   0x00100..0x001FF : Slot 1 — watchdog_timer
//   0x00200..0x002FF : Slot 2 — spi_master
//   0x00300..0x003FF : Slot 3 — i2c_master
//   0x00400..0x004FF : Slot 4 — sensor_acq_ctrl
//   0x00500..0x005FF : Slot 5 — spi_tft_ctrl (via lightweight APB3 adapter, ASIC-only)
//   0x00600..0x006FF : Slot 6 — uart_waveform_streamer
//   0x00700..0x007FF : Unmapped (reserved; returns pslverr/wbs_err_o = 1)
//   0x00800..0x008FF : Slot 8 — analog_ctrl_if (AFE/PGA/RLD/LDO/BGR/Bias/SAR ADC)
//   0x01000..0x017FF : Non-AI Scratch SRAM window (word addr paddr[2 +: NONAI_SRAM_AW])
//   0x10000..0x1FFFF : Full 64 KiB Parameterized AI Boundary APB3 Pass-Through
//                      (`wbs_adr_i[16] == 1'b1` -> `ai_apb_paddr_o[15:0]`, covering
//                      both AI CSRs 0x0000..0x0228 and weight upload 0x8000..0xFFFF)
//
// Priority Policy:
//   `sensor_acq_ctrl.sample_req_o` has strict hardware priority over display:
//     - Drives `spi_tft_ctrl.sample_req` (TFT pauses at pixel boundary)
//     - Drives `uart_waveform_streamer.priority_pause_i` (UART yields at byte boundary)
//     - `sensor_acq_ctrl.sample_grant_i = sample_req_o && (!tft_busy || tft_sample_grant)`
// =============================================================================
module asic_nonai_subsystem_top #(
    parameter integer NONAI_SRAM_AW            = 9,      // 9 -> 2 KiB non-AI scratch SRAM
    parameter integer SRAM_BACKEND             = 0,      // 0 = behavioral/FPGA, 1 = SKY130 OpenRAM banked
    parameter [15:0]  WB_DEFAULT_TIMEOUT       = 16'd256,
    parameter integer TFT_SPI_DIV              = 2,
    parameter integer TFT_RESET_ASSERT_CYCLES  = 1000,
    parameter integer TFT_RESET_RELEASE_CYCLES = 1000,
    parameter integer TFT_SLPOUT_WAIT_CYCLES   = 3000000,
    parameter integer TFT_WIDTH                = 240,
    parameter integer TFT_HEIGHT               = 320,
    parameter [15:0]  UART_DEFAULT_BAUD_DIV    = 16'd27, // ~925.9 kbps @ 25 MHz
    // Parameterized AI boundary contract (BioTF-MinGRU 32 KiB weight/act tile SRAM)
    parameter [7:0]   AI_SRAM_TILE_KB          = 8'd32,
    parameter integer AI_DATA_WIDTH            = 16,
    parameter integer AI_ADDR_WIDTH            = 15
)(
    // Caravel / Caravan Wishbone B4 classic slave interface
    input  wire                     wb_clk_i,
    input  wire                     wb_rst_i,
    input  wire                     wbs_stb_i,
    input  wire                     wbs_cyc_i,
    input  wire                     wbs_we_i,
    input  wire [3:0]               wbs_sel_i,
    input  wire [31:0]              wbs_adr_i,
    input  wire [31:0]              wbs_dat_i,
    output wire                     wbs_ack_o,
    output wire [31:0]              wbs_dat_o,
    output wire                     wbs_err_o,

    // System boot / reset / timeout configuration inputs
    input  wire [15:0]              cfg_wb_timeout_i,
    input  wire                     boot_auto_en_i,
    input  wire                     flash_wait_i,
    input  wire                     ext_rst_i,
    input  wire                     ext_wdt_kick_i,

    // External SPI Flash boot pins
    output wire                     flash_cs_n_o,
    output wire                     flash_sck_o,
    output wire                     flash_mosi_o,
    input  wire                     flash_miso_i,

    // Sensor SPI Master pins
    output wire                     spi_sclk_o,
    output wire                     spi_mosi_o,
    input  wire                     spi_miso_i,
    output wire [3:0]               spi_cs_n_o,

    // Sensor I2C Master open-drain split pins (no internal tristate)
    input  wire                     i2c_scl_i,
    output wire                     i2c_scl_oe_o,
    input  wire                     i2c_sda_i,
    output wire                     i2c_sda_oe_o,

    // Sensor Acquisition external pins
    input  wire                     sensor_drdy_i,
    input  wire                     sensor_sample_valid_i,
    input  wire [15:0]              sensor_sample_data_i,
    input  wire [3:0]               sensor_sample_ch_i,
    input  wire                     sensor_connected_i,
    output wire                     sensor_sample_req_o,

    // Independent 4-line SPI TFT display pins
    output wire                     tft_rst_n_o,
    output wire                     tft_cs_n_o,
    output wire                     tft_dc_o,
    output wire                     tft_sck_o,
    output wire                     tft_mosi_o,

    // Independent UART Waveform Streamer pin
    output wire                     uart_stream_tx_o,

    // Boot / Reset / WDT / DFT observability outputs
    output wire                     cpu_hold_rst_o,
    output wire                     safe_mode_o,
    output wire                     wdt_reset_o,
    output wire                     sw_rst_pulse_o,
    output wire                     dft_mode_o,
    output wire [7:0]               diag_obs_o,
    output wire [7:0]               irq_o,

    // -------------------------------------------------------------------------
    // Parameterized AI Boundary Ports (64 KiB window 0x10000..0x1FFFF +
    // backpressured 8-deep sample handoff FIFO + programmable tile base + IRQ)
    // Explicitly decoupled from AI accelerator internals (BioTF-MinGRU / 32 KiB)
    // -------------------------------------------------------------------------
    output wire                     ai_apb_psel_o,
    output wire                     ai_apb_penable_o,
    output wire                     ai_apb_pwrite_o,
    output wire [15:0]              ai_apb_paddr_o,
    output wire [31:0]              ai_apb_pwdata_o,
    output wire [3:0]               ai_apb_pstrb_o,
    input  wire [31:0]              ai_apb_prdata_i,
    input  wire                     ai_apb_pready_i,
    input  wire                     ai_apb_pslverr_i,

    output wire                     ai_sample_valid_o,
    output wire [AI_DATA_WIDTH-1:0] ai_sample_data_o,
    output wire [3:0]               ai_sample_ch_o,
    input  wire                     ai_sample_ready_i,
    output wire [AI_ADDR_WIDTH-1:0] ai_sram_tile_base_o,
    input  wire                     ai_irq_i,
    input  wire                     ai_busy_i,

    // -------------------------------------------------------------------------
    // Analog Macro Control & SAR ADC Interface (Slot 8: 0x00800..0x008FF)
    // -------------------------------------------------------------------------
    output wire                     ana_afe_en_o,
    output wire                     ana_pga_gain_sel_o,
    output wire                     ana_rld_en_o,
    output wire                     ana_afe_bypass_o,
    output wire                     ana_afe_bypass_n_o,
    output wire [1:0]               ana_cal_mux_sel_o,
    output wire                     ana_ldo_en_o,
    output wire                     ana_bias_en_o,
    output wire [3:0]               ana_bias_trim_o,
    output wire [3:0]               ana_bgr_trim_o,
    output wire [3:0]               ana_ldo_trim_o,
    output wire                     ana_adc_en_o,
    output wire                     ana_adc_start_o,
    output wire                     ana_adc_clk_o,
    output wire                     ana_irq_o,
    input  wire                     ana_adc_eoc_i,
    input  wire [11:0]              ana_adc_data_i,
    input  wire                     ana_clip_flag_i,
    input  wire                     ana_lead_off_flag_i,
    input  wire                     ana_por_ok_i,
    input  wire                     ana_bgr_ok_i
);

    localparam [7:0] NONAI_SRAM_KB_PARAM = (NONAI_SRAM_AW >= 8) ?
                                           (8'd1 << (NONAI_SRAM_AW - 8)) : 8'd1;

    wire pclk    = wb_clk_i;
    /* verilator lint_off SYNCASYNCNET */
    wire presetn = ~wb_rst_i;
    /* verilator lint_on SYNCASYNCNET */

    // -------------------------------------------------------------------------
    // 1. Wishbone B4 Slave -> APB3 Master Bridge
    // -------------------------------------------------------------------------
    wire [31:0] apb_paddr;
    wire        apb_psel;
    wire        apb_penable;
    wire        apb_pwrite;
    wire [31:0] apb_pwdata;
    wire [3:0]  apb_pstrb;
    reg  [31:0] apb_prdata;
    reg         apb_pready;
    reg         apb_pslverr;
    wire        wb_bus_timeout;

    wishbone_apb_bridge #(
        .DEFAULT_TIMEOUT (WB_DEFAULT_TIMEOUT)
    ) u_wb_apb_bridge (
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
        .wbs_err_o      (wbs_err_o),
        .cfg_timeout_i  (cfg_wb_timeout_i),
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
    // 2. APB3 Address Decoder
    //    - Non-AI (`apb_paddr[16] == 0`): Slots 0..6 @ 0x0000..0x06FF,
    //                                     Slot 8 (analog_ctrl_if) @ 0x0800..0x08FF,
    //                                     Scratch SRAM @ 0x1000..0x17FF
    //    - Slot 7 (0x0700..0x07FF) intentionally remains unmapped (pslverr=1).
    //    - AI     (`apb_paddr[16] == 1`): Full 64 KiB window @ 0x10000..0x1FFFF
    // -------------------------------------------------------------------------
    wire is_ai_win = apb_paddr[16];
    wire sram_hi_ok;
    generate
        if (NONAI_SRAM_AW < 10) begin : g_sram_hi_chk
            assign sram_hi_ok = (apb_paddr[11:(NONAI_SRAM_AW + 2)] == {(10 - NONAI_SRAM_AW){1'b0}});
        end else begin : g_sram_hi_full
            assign sram_hi_ok = 1'b1;
        end
    endgenerate

    wire [2:0] slot_sel      = apb_paddr[10:8];
    wire       is_periph_win = !is_ai_win && (apb_paddr[15:11] == 5'b00000) && (slot_sel != 3'd7);
    wire       is_analog_win = !is_ai_win && (apb_paddr[15:8] == 8'h08);
    wire       is_sram_win   = !is_ai_win && (apb_paddr[15:12] == 4'b0001) &&
                               (apb_paddr[1:0] == 2'b00) && sram_hi_ok;

    wire psel_boot   = apb_psel && is_periph_win && (slot_sel == 3'd0);
    wire psel_wdt    = apb_psel && is_periph_win && (slot_sel == 3'd1);
    wire psel_spi    = apb_psel && is_periph_win && (slot_sel == 3'd2);
    wire psel_i2c    = apb_psel && is_periph_win && (slot_sel == 3'd3);
    wire psel_acq    = apb_psel && is_periph_win && (slot_sel == 3'd4);
    wire psel_tft    = apb_psel && is_periph_win && (slot_sel == 3'd5);
    wire psel_uart   = apb_psel && is_periph_win && (slot_sel == 3'd6);
    wire psel_analog = apb_psel && is_analog_win;
    wire psel_ai     = apb_psel && is_ai_win;
    wire psel_sram   = apb_psel && is_sram_win;

    wire [31:0] prdata_boot, prdata_wdt, prdata_spi, prdata_i2c;
    wire [31:0] prdata_acq, prdata_tft, prdata_uart, prdata_analog, prdata_sram;
    wire        pready_boot, pready_wdt, pready_spi, pready_i2c;
    wire        pready_acq, pready_tft, pready_uart, pready_analog, pready_sram;
    wire        pslverr_boot, pslverr_wdt, pslverr_spi, pslverr_i2c;
    wire        pslverr_acq, pslverr_tft, pslverr_uart, pslverr_analog, pslverr_sram;

    always @(*) begin
        apb_prdata  = 32'd0;
        apb_pready  = 1'b1;
        apb_pslverr = 1'b1; // Default unmapped address -> clean pslverr
        if (is_ai_win) begin
            apb_prdata  = ai_apb_prdata_i;
            apb_pready  = ai_apb_pready_i;
            apb_pslverr = ai_apb_pslverr_i;
        end else if (is_periph_win) begin
            case (slot_sel)
                3'd0: begin apb_prdata = prdata_boot; apb_pready = pready_boot; apb_pslverr = pslverr_boot; end
                3'd1: begin apb_prdata = prdata_wdt;  apb_pready = pready_wdt;  apb_pslverr = pslverr_wdt;  end
                3'd2: begin apb_prdata = prdata_spi;  apb_pready = pready_spi;  apb_pslverr = pslverr_spi;  end
                3'd3: begin apb_prdata = prdata_i2c;  apb_pready = pready_i2c;  apb_pslverr = pslverr_i2c;  end
                3'd4: begin apb_prdata = prdata_acq;  apb_pready = pready_acq;  apb_pslverr = pslverr_acq;  end
                3'd5: begin apb_prdata = prdata_tft;  apb_pready = pready_tft;  apb_pslverr = pslverr_tft;  end
                3'd6: begin apb_prdata = prdata_uart; apb_pready = pready_uart; apb_pslverr = pslverr_uart; end
                default: begin apb_prdata = 32'd0; apb_pready = 1'b1; apb_pslverr = 1'b1; end
            endcase
        end else if (is_analog_win) begin
            apb_prdata  = prdata_analog;
            apb_pready  = pready_analog;
            apb_pslverr = pslverr_analog;
        end else if (is_sram_win) begin
            apb_prdata  = prdata_sram;
            apb_pready  = pready_sram;
            apb_pslverr = pslverr_sram;
        end
    end

    // -------------------------------------------------------------------------
    // 3. Slot 0 (0x0000): Fail-Safe Boot, SRAM BIST, WDT Latch, AI Cfg & DFT
    // -------------------------------------------------------------------------
    wire                       bist_active;
    wire                       bist_csb;
    wire                       bist_web;
    wire [3:0]                 bist_wmask;
    wire [NONAI_SRAM_AW-1:0]   bist_addr;
    wire [31:0]                bist_din;
    wire [31:0]                sram_dout0;
    wire                       spi_loopback;
    wire                       uart_loopback;
    wire                       i2c_loopback;
    wire                       diag_irq;
    wire                       wdt_irq;
    wire [3:0]                 ai_handoff_level;
    wire                       ai_sample_ovf_pulse;
    wire                       uart_tx_lb_eff = uart_loopback ? uart_stream_tx_o : 1'b1;

    asic_boot_diag_ctrl #(
        .SRAM_ADDR_W         (NONAI_SRAM_AW),
        .AI_SRAM_TILE_KB     (AI_SRAM_TILE_KB),
        .NONAI_SRAM_KB       (NONAI_SRAM_KB_PARAM),
        .AI_ADDR_WIDTH       (AI_ADDR_WIDTH),
        .DEFAULT_UART_LB_DIV (UART_DEFAULT_BAUD_DIV)
    ) u_boot_diag (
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
        .boot_auto_en_i      (boot_auto_en_i),
        .flash_wait_i        (flash_wait_i),
        .wdt_reset_i         (wdt_reset_o),
        .wdt_irq_i           (wdt_irq),
        .ext_rst_i           (ext_rst_i),
        .bus_timeout_i       (wb_bus_timeout),
        .flash_cs_n_o        (flash_cs_n_o),
        .flash_sck_o         (flash_sck_o),
        .flash_mosi_o        (flash_mosi_o),
        .flash_miso_i        (flash_miso_i),
        .bist_active_o       (bist_active),
        .bist_csb_o          (bist_csb),
        .bist_web_o          (bist_web),
        .bist_wmask_o        (bist_wmask),
        .bist_addr_o         (bist_addr),
        .bist_din_o          (bist_din),
        .bist_dout_i         (sram_dout0),
        .ai_handoff_level_i  (ai_handoff_level),
        .ai_sample_ovf_i     (ai_sample_ovf_pulse),
        .ai_sram_tile_base_o (ai_sram_tile_base_o),
        .uart_tx_lb_i        (uart_tx_lb_eff),
        .cpu_hold_rst_o      (cpu_hold_rst_o),
        .safe_mode_o         (safe_mode_o),
        .sw_rst_pulse_o      (sw_rst_pulse_o),
        .dft_mode_o          (dft_mode_o),
        .spi_loopback_o      (spi_loopback),
        .uart_loopback_o     (uart_loopback),
        .i2c_loopback_o      (i2c_loopback),
        .diag_obs_o          (diag_obs_o),
        .diag_irq_o          (diag_irq)
    );

    // -------------------------------------------------------------------------
    // 4. Non-AI Scratch / BIST SRAM (sram_wrapper_sky130, 0x1000 window + BIST)
    // -------------------------------------------------------------------------
    wire apb_sram_rd_req = psel_sram && !apb_penable && !apb_pwrite && !bist_active;
    wire apb_sram_wr_req = psel_sram && apb_penable && apb_pwrite && !bist_active;

    wire                     sram_csb0   = bist_active ? bist_csb   : !(apb_sram_rd_req || apb_sram_wr_req);
    wire                     sram_web0   = bist_active ? bist_web   : !apb_sram_wr_req;
    wire [3:0]               sram_wmask0 = bist_active ? bist_wmask : apb_pstrb;
    wire [NONAI_SRAM_AW-1:0] sram_addr0  = bist_active ? bist_addr  : apb_paddr[2 +: NONAI_SRAM_AW];
    wire [31:0]              sram_din0   = bist_active ? bist_din   : apb_pwdata;

    /* verilator lint_off UNUSEDSIGNAL */
    wire [31:0] sram_dout1_unused;
    /* verilator lint_on UNUSEDSIGNAL */

    sram_wrapper_sky130 #(
        .ADDR_WIDTH (NONAI_SRAM_AW),
        .DATA_WIDTH (32),
        .NUM_PORTS  (2),
        .BACKEND    (SRAM_BACKEND)
    ) u_nonai_scratch_sram (
        .clk0   (pclk),
        .csb0   (sram_csb0),
        .web0   (sram_web0),
        .wmask0 (sram_wmask0),
        .addr0  (sram_addr0),
        .din0   (sram_din0),
        .dout0  (sram_dout0),
        .clk1   (pclk),
        .csb1   (1'b1),
        .addr1  ({NONAI_SRAM_AW{1'b0}}),
        .dout1  (sram_dout1_unused)
    );

    assign prdata_sram  = sram_dout0;
    assign pready_sram  = 1'b1; // Read issued on SETUP is latched at ACCESS posedge
    assign pslverr_sram = bist_active; // Reject host SRAM access while BIST owns SRAM

    // -------------------------------------------------------------------------
    // 5. Slot 1 (0x0100): Watchdog Timer
    // -------------------------------------------------------------------------
    wire acq_wdt_kick;

    watchdog_timer u_watchdog (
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
        .hw_kick_i   (acq_wdt_kick || ext_wdt_kick_i),
        .wdt_irq_o   (wdt_irq),
        .wdt_reset_o (wdt_reset_o)
    );

    // -------------------------------------------------------------------------
    // 6. Slot 2 (0x0200): SPI Master (with DFT internal MOSI->MISO loopback)
    // -------------------------------------------------------------------------
    wire spi_irq;
    wire spi_miso_eff = spi_loopback ? spi_mosi_o : spi_miso_i;

    spi_master u_spi_master (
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
        .spi_sclk_o (spi_sclk_o),
        .spi_mosi_o (spi_mosi_o),
        .spi_miso_i (spi_miso_eff),
        .spi_cs_n_o (spi_cs_n_o),
        .irq_o      (spi_irq)
    );

    // -------------------------------------------------------------------------
    // 7. Slot 3 (0x0300): I2C Master (open-drain split + DFT loopback)
    // -------------------------------------------------------------------------
    wire i2c_irq;
    wire i2c_scl_in_eff = i2c_loopback ? ~i2c_scl_oe_o : i2c_scl_i;
    wire i2c_sda_in_eff = i2c_loopback ? ~i2c_sda_oe_o : i2c_sda_i;

    i2c_master u_i2c_master (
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
        .scl_i    (i2c_scl_in_eff),
        .scl_oe_o (i2c_scl_oe_o),
        .sda_i    (i2c_sda_in_eff),
        .sda_oe_o (i2c_sda_oe_o),
        .irq_o    (i2c_irq)
    );

    // -------------------------------------------------------------------------
    // 8. Slot 4 (0x0400): Priority Sensor Acquisition Controller
    //    When ana_adc_to_acq_en == 1 (Slot 8 AFE_CTRL[12]), internal SAR ADC
    //    samples are held in a 1-entry registered pending buffer until
    //    sensor_acq_ctrl receives sample_grant_i (zero dropped samples across
    //    the 2-FF drdy synchronizer and TFT pixel-pause latency).
    // -------------------------------------------------------------------------
    wire        ana_adc_to_acq_en;
    wire        ana_adc_sample_valid;
    wire [15:0] ana_adc_sample_data;
    wire [3:0]  ana_adc_sample_ch;

    reg         ana_acq_pend_r;
    reg  [15:0] ana_acq_data_r;
    reg  [3:0]  ana_acq_ch_r;

    wire acq_sample_req;
    wire acq_irq;
    wire tft_busy;
    wire tft_sample_grant;

    // Hardware priority arbiter: acquisition always preempts display updates;
    // grant asserts immediately if TFT is idle or once TFT reaches pixel pause.
    wire acq_sample_grant = acq_sample_req && (!tft_busy || tft_sample_grant);
    assign sensor_sample_req_o = acq_sample_req;

    wire        acq_drdy_in         = ana_adc_to_acq_en ? ana_acq_pend_r : sensor_drdy_i;
    wire        acq_sample_valid_in = ana_adc_to_acq_en ? (ana_acq_pend_r && acq_sample_grant) : sensor_sample_valid_i;
    wire [15:0] acq_sample_data_in  = ana_adc_to_acq_en ? ana_acq_data_r : sensor_sample_data_i;
    wire [3:0]  acq_sample_ch_in    = ana_adc_to_acq_en ? ana_acq_ch_r   : sensor_sample_ch_i;

    always @(posedge pclk) begin
        if (!presetn) begin
            ana_acq_pend_r <= 1'b0;
            ana_acq_data_r <= 16'd0;
            ana_acq_ch_r   <= 4'd0;
        end else if (!ana_adc_to_acq_en) begin
            ana_acq_pend_r <= 1'b0;
        end else if (ana_adc_sample_valid) begin
            ana_acq_pend_r <= 1'b1;
            ana_acq_data_r <= ana_adc_sample_data;
            ana_acq_ch_r   <= ana_adc_sample_ch;
        end else if (ana_acq_pend_r && acq_sample_grant) begin
            ana_acq_pend_r <= 1'b0;
        end
    end

    sensor_acq_ctrl u_sensor_acq (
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
        .drdy_i             (acq_drdy_in),
        .sample_req_o       (acq_sample_req),
        .sample_grant_i     (acq_sample_grant),
        .sample_in_valid_i  (acq_sample_valid_in),
        .sample_in_data_i   (acq_sample_data_in),
        .sample_in_ch_i     (acq_sample_ch_in),
        .sensor_connected_i (sensor_connected_i),
        .irq_o              (acq_irq),
        .wdt_kick_o         (acq_wdt_kick)
    );

    // -------------------------------------------------------------------------
    // 8b. Slot 8 (0x0800): Analog Macro Control & SAR ADC Interface
    // -------------------------------------------------------------------------
    analog_ctrl_if u_analog_ctrl_if (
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
        .adc_eoc_i          (ana_adc_eoc_i),
        .adc_data_i         (ana_adc_data_i),
        .clip_flag_i        (ana_clip_flag_i),
        .lead_off_flag_i    (ana_lead_off_flag_i),
        .por_ok_i           (ana_por_ok_i),
        .bgr_ok_i           (ana_bgr_ok_i),
        .afe_en_o           (ana_afe_en_o),
        .pga_gain_sel_o     (ana_pga_gain_sel_o),
        .rld_en_o           (ana_rld_en_o),
        .afe_bypass_o       (ana_afe_bypass_o),
        .afe_bypass_n_o     (ana_afe_bypass_n_o),
        .cal_mux_sel_o      (ana_cal_mux_sel_o),
        .ldo_en_o           (ana_ldo_en_o),
        .bias_en_o          (ana_bias_en_o),
        .bias_trim_o        (ana_bias_trim_o),
        .bgr_trim_o         (ana_bgr_trim_o),
        .ldo_trim_o         (ana_ldo_trim_o),
        .adc_en_o           (ana_adc_en_o),
        .adc_start_o        (ana_adc_start_o),
        .adc_clk_o          (ana_adc_clk_o),
        .adc_to_acq_en_o    (ana_adc_to_acq_en),
        .adc_sample_valid_o (ana_adc_sample_valid),
        .adc_sample_data_o  (ana_adc_sample_data),
        .adc_sample_ch_o    (ana_adc_sample_ch),
        .irq_o              (ana_irq_o)
    );

    // -------------------------------------------------------------------------
    // 9. Slot 5 (0x0500): Lightweight APB3 Adapter + Native spi_tft_ctrl
    // -------------------------------------------------------------------------
    reg         tft_soft_rst_r;
    reg         tft_irq_en_r;
    reg         tft_frame_done_sticky;
    reg         tft_win_valid_r;
    reg  [15:0] tft_win_x0_r, tft_win_x1_r, tft_win_y0_r, tft_win_y1_r;
    reg         tft_pix_valid_r;
    reg  [15:0] tft_pix_rgb565_r;
    reg  [31:0] prdata_tft_r;
    reg         pslverr_tft_r;

    wire        tft_ready;
    wire        tft_init_done;
    wire        tft_frame_done;
    wire        tft_win_ready;
    wire        tft_pix_ready;
    wire        tft_pix_pause;

    wire tft_apb_wr   = psel_tft && apb_penable && apb_pwrite;
    wire tft_addr_ok  = (apb_paddr[7:0] == 8'h00) || (apb_paddr[7:0] == 8'h04) ||
                        (apb_paddr[7:0] == 8'h08) || (apb_paddr[7:0] == 8'h0C) ||
                        (apb_paddr[7:0] == 8'h10) || (apb_paddr[7:0] == 8'h14);

    always @(posedge pclk) begin
        if (!presetn) begin
            tft_soft_rst_r        <= 1'b0;
            tft_irq_en_r          <= 1'b0;
            tft_frame_done_sticky <= 1'b0;
            tft_win_valid_r       <= 1'b0;
            tft_win_x0_r          <= 16'd0;
            tft_win_x1_r          <= 16'd0;
            tft_win_y0_r          <= 16'd0;
            tft_win_y1_r          <= 16'd0;
            tft_pix_valid_r       <= 1'b0;
            tft_pix_rgb565_r      <= 16'd0;
            prdata_tft_r          <= 32'd0;
            pslverr_tft_r         <= 1'b0;
        end else begin
            if (tft_frame_done) begin
                tft_frame_done_sticky <= 1'b1;
            end
            if (tft_win_valid_r && tft_win_ready) begin
                tft_win_valid_r <= 1'b0;
            end
            if (tft_pix_valid_r && tft_pix_ready) begin
                tft_pix_valid_r <= 1'b0;
            end

            if (psel_tft && !apb_penable) begin
                pslverr_tft_r <= !tft_addr_ok;
                if (!apb_pwrite) begin
                    case (apb_paddr[7:0])
                        8'h00: prdata_tft_r <= {22'd0, tft_pix_valid_r, tft_win_valid_r,
                                                tft_ready, tft_pix_pause, tft_sample_grant,
                                                tft_pix_ready, tft_win_ready,
                                                tft_frame_done_sticky, tft_init_done, tft_busy};
                        8'h04: prdata_tft_r <= {tft_win_x1_r, tft_win_x0_r};
                        8'h08: prdata_tft_r <= {tft_win_y1_r, tft_win_y0_r};
                        8'h0C: prdata_tft_r <= {31'd0, tft_win_valid_r};
                        8'h10: prdata_tft_r <= {15'd0, tft_pix_valid_r, tft_pix_rgb565_r};
                        8'h14: prdata_tft_r <= {30'd0, tft_irq_en_r, tft_soft_rst_r};
                        default: prdata_tft_r <= 32'd0;
                    endcase
                end
            end else if (!psel_tft) begin
                pslverr_tft_r <= 1'b0;
            end

            if (tft_apb_wr && tft_addr_ok) begin
                case (apb_paddr[7:0])
                    8'h00: begin
                        if (apb_pwdata[2]) tft_frame_done_sticky <= 1'b0; // W1C
                    end
                    8'h04: begin
                        tft_win_x0_r <= apb_pwdata[15:0];
                        tft_win_x1_r <= apb_pwdata[31:16];
                    end
                    8'h08: begin
                        tft_win_y0_r <= apb_pwdata[15:0];
                        tft_win_y1_r <= apb_pwdata[31:16];
                    end
                    8'h0C: begin
                        if (apb_pwdata[0]) tft_win_valid_r <= 1'b1;
                    end
                    8'h10: begin
                        tft_pix_rgb565_r <= apb_pwdata[15:0];
                        tft_pix_valid_r  <= 1'b1;
                    end
                    8'h14: begin
                        tft_soft_rst_r <= apb_pwdata[0];
                        tft_irq_en_r   <= apb_pwdata[1];
                    end
                    default: ;
                endcase
            end
        end
    end

    assign prdata_tft  = prdata_tft_r;
    assign pready_tft  = 1'b1;
    assign pslverr_tft = pslverr_tft_r;
    wire   tft_irq     = tft_frame_done_sticky && tft_irq_en_r;

    // Glitch-free registered reset feeding u_spi_tft.rst (eliminates combinational OR)
    reg tft_rst_q;
    always @(posedge wb_clk_i) begin
        if (wb_rst_i) begin
            tft_rst_q <= 1'b1;
        end else begin
            tft_rst_q <= tft_soft_rst_r;
        end
    end

    spi_tft_ctrl #(
        .SPI_DIV              (TFT_SPI_DIV),
        .RESET_ASSERT_CYCLES  (TFT_RESET_ASSERT_CYCLES),
        .RESET_RELEASE_CYCLES (TFT_RESET_RELEASE_CYCLES),
        .SLPOUT_WAIT_CYCLES   (TFT_SLPOUT_WAIT_CYCLES),
        .TFT_WIDTH            (TFT_WIDTH),
        .TFT_HEIGHT           (TFT_HEIGHT)
    ) u_spi_tft (
        .clk          (pclk),
        .rst          (tft_rst_q),
        .tft_rst_n    (tft_rst_n_o),
        .cs_n         (tft_cs_n_o),
        .dc           (tft_dc_o),
        .sck          (tft_sck_o),
        .mosi         (tft_mosi_o),
        .busy         (tft_busy),
        .ready        (tft_ready),
        .init_done    (tft_init_done),
        .frame_done   (tft_frame_done),
        .win_valid    (tft_win_valid_r),
        .win_ready    (tft_win_ready),
        .win_x0       (tft_win_x0_r),
        .win_x1       (tft_win_x1_r),
        .win_y0       (tft_win_y0_r),
        .win_y1       (tft_win_y1_r),
        .pix_valid    (tft_pix_valid_r),
        .pix_ready    (tft_pix_ready),
        .pix_rgb565   (tft_pix_rgb565_r),
        .sample_req   (acq_sample_req),
        .sample_grant (tft_sample_grant),
        .pix_pause    (tft_pix_pause)
    );

    // -------------------------------------------------------------------------
    // 10. Slot 6 (0x0600): UART Waveform Streamer (yields to acq_sample_req)
    // -------------------------------------------------------------------------
    // Register accepted sensor sample handoff for clean flop-to-flop timing
    // into UART streamer and parameterized AI boundary ports.
    reg                     handoff_valid_r;
    reg  [15:0]             handoff_data_r;
    reg  [3:0]              handoff_ch_r;

    always @(posedge pclk) begin
        if (!presetn) begin
            handoff_valid_r <= 1'b0;
            handoff_data_r  <= 16'd0;
            handoff_ch_r    <= 4'd0;
        end else begin
            handoff_valid_r <= acq_sample_valid_in && acq_sample_grant;
            if (acq_sample_valid_in && acq_sample_grant) begin
                handoff_data_r <= acq_sample_data_in;
                handoff_ch_r   <= acq_sample_ch_in;
            end
        end
    end

    wire uart_busy_unused;
    wire uart_frame_done_irq;
    wire [7:0] uart_tech_status = {
        safe_mode_o, cpu_hold_rst_o, wdt_irq, acq_irq,
        dft_mode_o, tft_busy, bist_active, ai_busy_i
    };

    uart_waveform_streamer #(
        .DEFAULT_BAUD_DIV (UART_DEFAULT_BAUD_DIV)
    ) u_uart_streamer (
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
        .sample_valid_i   (handoff_valid_r),
        .sample_data_i    (handoff_data_r),
        .sample_ch_i      (handoff_ch_r),
        .tech_status_i    (uart_tech_status),
        .priority_pause_i (acq_sample_req),
        .uart_tx_o        (uart_stream_tx_o),
        .busy_o           (uart_busy_unused),
        .frame_done_irq_o (uart_frame_done_irq)
    );

    // -------------------------------------------------------------------------
    // 11. Parameterized AI Boundary: 64 KiB APB3 Window + 8-Deep Backpressured
    //     Synchronous Sample Handoff FIFO (valid/ready compliant)
    // -------------------------------------------------------------------------
    assign ai_apb_psel_o    = psel_ai;
    assign ai_apb_penable_o = apb_penable;
    assign ai_apb_pwrite_o  = apb_pwrite;
    assign ai_apb_paddr_o   = apb_paddr[15:0];
    assign ai_apb_pwdata_o  = apb_pwdata;
    assign ai_apb_pstrb_o   = apb_pstrb;

    localparam integer AI_FIFO_DEPTH = 8;
    localparam integer AI_FIFO_AW    = 3;

    reg [19:0]           ai_fifo_mem [0:AI_FIFO_DEPTH-1];
    reg [AI_FIFO_AW-1:0] ai_fifo_wr_ptr;
    reg [AI_FIFO_AW-1:0] ai_fifo_rd_ptr;
    reg [AI_FIFO_AW:0]   ai_fifo_cnt;

    wire ai_fifo_empty    = (ai_fifo_cnt == 4'd0);
    wire ai_fifo_full     = (ai_fifo_cnt == 4'd8);
    wire ai_fifo_push_req = acq_sample_valid_in && acq_sample_grant;
    wire ai_fifo_pop      = !ai_fifo_empty && ai_sample_ready_i;
    wire ai_fifo_do_push  = ai_fifo_push_req && (!ai_fifo_full || ai_fifo_pop);

    assign ai_sample_ovf_pulse = ai_fifo_push_req && ai_fifo_full && !ai_fifo_pop;
    assign ai_handoff_level    = ai_fifo_cnt;

    integer ai_fi;
    always @(posedge pclk) begin
        if (!presetn) begin
            ai_fifo_wr_ptr <= {AI_FIFO_AW{1'b0}};
            ai_fifo_rd_ptr <= {AI_FIFO_AW{1'b0}};
            ai_fifo_cnt    <= {(AI_FIFO_AW+1){1'b0}};
            for (ai_fi = 0; ai_fi < AI_FIFO_DEPTH; ai_fi = ai_fi + 1) begin
                ai_fifo_mem[ai_fi] <= 20'd0;
            end
        end else begin
            if (ai_fifo_do_push) begin
                ai_fifo_mem[ai_fifo_wr_ptr] <= {acq_sample_ch_in, acq_sample_data_in};
                ai_fifo_wr_ptr              <= ai_fifo_wr_ptr + 3'd1;
            end
            if (ai_fifo_pop) begin
                ai_fifo_rd_ptr <= ai_fifo_rd_ptr + 3'd1;
            end
            case ({ai_fifo_do_push, ai_fifo_pop})
                2'b10:   ai_fifo_cnt <= ai_fifo_cnt + 4'd1;
                2'b01:   ai_fifo_cnt <= ai_fifo_cnt - 4'd1;
                default: ai_fifo_cnt <= ai_fifo_cnt;
            endcase
        end
    end

    wire [19:0] ai_fifo_head = ai_fifo_mem[ai_fifo_rd_ptr];
    assign ai_sample_valid_o = !ai_fifo_empty;
    assign ai_sample_ch_o    = ai_fifo_head[19:16];

    generate
        if (AI_DATA_WIDTH >= 16) begin : g_ai_data_ext
            assign ai_sample_data_o = {{(AI_DATA_WIDTH-16){ai_fifo_head[15]}}, ai_fifo_head[15:0]};
        end else begin : g_ai_data_trunc
            assign ai_sample_data_o = ai_fifo_head[AI_DATA_WIDTH-1:0];
        end
    endgenerate

    // Aggregated interrupt vector
    assign irq_o = {
        ai_irq_i,
        uart_frame_done_irq,
        tft_irq,
        acq_irq,
        i2c_irq,
        spi_irq,
        wdt_irq,
        diag_irq
    };

    /* verilator lint_off UNUSEDSIGNAL */
    wire _unused_top = (^apb_paddr[31:17]) ^ uart_busy_unused;
    /* verilator lint_on UNUSEDSIGNAL */

endmodule
`default_nettype wire
