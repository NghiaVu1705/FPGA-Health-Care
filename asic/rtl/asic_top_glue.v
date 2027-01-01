// SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
// SPDX-License-Identifier: Apache-2.0
`timescale 1ns/1ps
`default_nettype none
// =============================================================================
// asic_top_glue.v — Compact Top-Level Glue Logic for user_analog_project_wrapper
// =============================================================================
//
// Consolidates ALL inter-macro glue between the 9 digital hard macros, the
// SKY130 OpenRAM 64x256x8 (2 KiB) macro, the analog subsystem, and the Caravan
// wrapper pins so `user_analog_project_wrapper.v` is 100% pure structural.
//
// Functions:
//   1. APB3 address decoder & response mux:
//        0x00000..0x0004F : Slot 0 — asic_boot_diag_ctrl
//        0x00050..0x00058 : Slot 0 (glue) — WB_ERR_STATUS, WB_ERR_ADDR,
//                           CARAVAN_PINMUX_CTRL (sticky WB fault + HKSPI gate)
//        0x00100..0x001FF : Slot 1 — watchdog_timer
//        0x00200..0x002FF : Slot 2 — spi_master
//        0x00300..0x003FF : Slot 3 — i2c_master
//        0x00400..0x004FF : Slot 4 — sensor_acq_ctrl
//        0x00500..0x005FF : Slot 5 — spi_tft_ctrl (lightweight APB3 adapter)
//        0x00600..0x006FF : Slot 6 — uart_waveform_streamer
//        0x00700..0x007FF : Unmapped (returns pslverr=1)
//        0x00800..0x008FF : Slot 8 — analog_ctrl_if
//        0x01000..0x017FF : Scratch SRAM (2 KiB, 512x32 <-> 256x64 adapter)
//        0x10000..0x1FFFF : Reserved AI window (returns pslverr=1 until AI macro placed)
//   2. 32b <-> 64b adapter for sky130_sram_1rw1r_64x256_8 (256x64 = 512x32 = 2 KiB)
//      with BIST ownership mux and Port 1 safe tie-off.
//   3. Lightweight APB3 CSR adapter + registered reset for spi_tft_ctrl.
//   4. DFT internal loopback muxes (SPI MOSI->MISO, UART TX->diag, I2C open-drain).
//   5. Hardware acquisition priority arbiter (sensor_acq_ctrl preempts TFT & UART).
//   6. Pending 1-entry buffer bridging analog_ctrl_if SAR ADC -> sensor_acq_ctrl.
//   7. Registered UART handoff + parameterized backpressured AI handoff FIFO.
//   8. Boot-safe Caravan pin mapping (zero contention on mprj_io[0..6] JTAG/HKSPI/UART):
//        io_oeb[6:0]=7'b111_1111 at reset (user HKSPI only enabled via CSR 0x0058[0]);
//        io[20..21]=I2C open-drain (out=0, oeb=~oe);
//        io[23]=sensor_connected_i, io[24]=ext_wdt_kick_i, io[25]=ext_rst_i,
//        io[26]=wdt_reset_i || diag_irq_i || safe_mode_i;
//        la_data_in[31:0] / la_data_out[31:0];
//        user_irq[2:0] (user_irq[2] holds sticky Wishbone error until W1C clear).
// =============================================================================
module asic_top_glue #(
    parameter integer AI_FIFO_DEPTH = 4, // Compact 4-deep default (~850-1000 stdcells)
    parameter integer AI_FIFO_AW    = 2
)(
    input  wire        pclk,
    input  wire        wb_rst_i,
    output wire        presetn_o,

    // Wishbone-to-APB3 bridge side
    input  wire [31:0] apb_paddr_i,
    input  wire        apb_psel_i,
    input  wire        apb_penable_i,
    input  wire        apb_pwrite_i,
    input  wire [31:0] apb_pwdata_i,
    input  wire [3:0]  apb_pstrb_i,
    output reg  [31:0] apb_prdata_o,
    output reg         apb_pready_o,
    output reg         apb_pslverr_o,
    input  wire        wb_bus_timeout_i,
    input  wire        wbs_err_i,
    output wire [15:0] cfg_wb_timeout_o,

    // Per-slot APB3 select outputs
    output wire        psel_boot_o,
    output wire        psel_wdt_o,
    output wire        psel_spi_o,
    output wire        psel_i2c_o,
    output wire        psel_acq_o,
    output wire        psel_uart_o,
    output wire        psel_analog_o,

    // Per-slot APB3 slave response inputs
    input  wire [31:0] prdata_boot_i,
    input  wire        pready_boot_i,
    input  wire        pslverr_boot_i,
    input  wire [31:0] prdata_wdt_i,
    input  wire        pready_wdt_i,
    input  wire        pslverr_wdt_i,
    input  wire [31:0] prdata_spi_i,
    input  wire        pready_spi_i,
    input  wire        pslverr_spi_i,
    input  wire [31:0] prdata_i2c_i,
    input  wire        pready_i2c_i,
    input  wire        pslverr_i2c_i,
    input  wire [31:0] prdata_acq_i,
    input  wire        pready_acq_i,
    input  wire        pslverr_acq_i,
    input  wire [31:0] prdata_uart_i,
    input  wire        pready_uart_i,
    input  wire        pslverr_uart_i,
    input  wire [31:0] prdata_analog_i,
    input  wire        pready_analog_i,
    input  wire        pslverr_analog_i,

    // BIST <-> Scratch SRAM adapter (OpenRAM 64x256x8 default OR CF_SRAM_1024x32 when defined)
    input  wire        bist_active_i,
    input  wire        bist_csb_i,
    input  wire        bist_web_i,
    input  wire [3:0]  bist_wmask_i,
    input  wire [8:0]  bist_addr_i,
    input  wire [31:0] bist_din_i,
    output wire [31:0] bist_dout_o,

`ifdef USE_CF_SRAM_1024X32
    output wire        cf_sram_en_o,
    output wire        cf_sram_r_wb_o,
    output wire [31:0] cf_sram_ben_o,
    output wire [9:0]  cf_sram_ad_o,
    output wire [31:0] cf_sram_di_o,
    input  wire [31:0] cf_sram_do_i,
    output wire        cf_sram_tie_lo_o,
    output wire        cf_sram_tie_hi_o,
`else
    output wire        sram_csb0_o,
    output wire        sram_web0_o,
    output wire [7:0]  sram_wmask0_o,
    output wire [7:0]  sram_addr0_o,
    output wire [63:0] sram_din0_o,
    input  wire [63:0] sram_dout0_i,
    output wire        sram_csb1_o,
    output wire [7:0]  sram_addr1_o,
`endif

    // Boot / diag / DFT status & loopback
    input  wire        cpu_hold_rst_i,
    input  wire        safe_mode_i,
    input  wire        sw_rst_pulse_i,
    input  wire        dft_mode_i,
    input  wire        spi_loopback_i,
    input  wire        uart_loopback_i,
    input  wire        i2c_loopback_i,
    input  wire [7:0]  diag_obs_i,
    input  wire        diag_irq_i,
    output wire        uart_tx_lb_o,
    output wire [3:0]  ai_handoff_level_o,
    output wire        ai_sample_ovf_o,
    input  wire [14:0] ai_sram_tile_base_i,

    // Watchdog / SPI / I2C / Flash signals
    input  wire        wdt_irq_i,
    input  wire        wdt_reset_i,
    output wire        wdt_hw_kick_o,
    output wire        boot_auto_en_o,
    output wire        flash_wait_o,
    output wire        ext_rst_o,
    input  wire        flash_cs_n_i,
    input  wire        flash_sck_i,
    input  wire        flash_mosi_i,
    output wire        flash_miso_o,

    input  wire        spi_sclk_i,
    input  wire        spi_mosi_i,
    output wire        spi_miso_o,
    input  wire [3:0]  spi_cs_n_i,
    input  wire        spi_irq_i,

    output wire        i2c_scl_in_o,
    input  wire        i2c_scl_oe_i,
    output wire        i2c_sda_in_o,
    input  wire        i2c_sda_oe_i,
    input  wire        i2c_irq_i,

    // Sensor acquisition & priority arbiter
    input  wire        acq_sample_req_i,
    output wire        acq_sample_grant_o,
    output wire        acq_drdy_o,
    output wire        acq_sample_valid_o,
    output wire [15:0] acq_sample_data_o,
    output wire [3:0]  acq_sample_ch_o,
    output wire        acq_sensor_connected_o,
    input  wire        acq_irq_i,
    input  wire        acq_wdt_kick_i,

    // Analog control handoff (from analog_ctrl_if)
    input  wire        ana_adc_to_acq_en_i,
    input  wire        ana_adc_sample_valid_i,
    input  wire [15:0] ana_adc_sample_data_i,
    input  wire [3:0]  ana_adc_sample_ch_i,
    input  wire        ana_irq_i,

    // SPI TFT native handshake (adapted from APB3 Slot 5)
    output wire        tft_rst_o,
    input  wire        tft_rst_n_i,
    input  wire        tft_cs_n_i,
    input  wire        tft_dc_i,
    input  wire        tft_sck_i,
    input  wire        tft_mosi_i,
    input  wire        tft_busy_i,
    input  wire        tft_ready_i,
    input  wire        tft_init_done_i,
    input  wire        tft_frame_done_i,
    output wire        tft_win_valid_o,
    input  wire        tft_win_ready_i,
    output wire [15:0] tft_win_x0_o,
    output wire [15:0] tft_win_x1_o,
    output wire [15:0] tft_win_y0_o,
    output wire [15:0] tft_win_y1_o,
    output wire        tft_pix_valid_o,
    input  wire        tft_pix_ready_i,
    output wire [15:0] tft_pix_rgb565_o,
    input  wire        tft_sample_grant_i,
    input  wire        tft_pix_pause_i,

    // UART waveform streamer handoff
    output wire        uart_sample_valid_o,
    output wire [15:0] uart_sample_data_o,
    output wire [3:0]  uart_sample_ch_o,
    output wire [7:0]  uart_tech_status_o,
    input  wire        uart_tx_i,
    input  wire        uart_busy_i,
    input  wire        uart_frame_done_irq_i,

    // Caravan wrapper GPIOs, Logic Analyzer (32b slice), and IRQs
    input  wire [26:0] io_in_i,
    output wire [26:0] io_out_o,
    output wire [26:0] io_oeb_o,
    input  wire [31:0] la_data_in_i,
    output wire [31:0] la_data_out_o,
    output wire [2:0]  user_irq_o
);

    // Active-low APB presetn generated inside macro (keeps wrapper pure structural)
    assign presetn_o = ~wb_rst_i;
    /* verilator lint_off SYNCASYNCNET */
    wire   presetn   = presetn_o;
    /* verilator lint_on SYNCASYNCNET */

    // -------------------------------------------------------------------------
    // 1. Boot-Safe Caravan GPIO & Logic Analyzer Mapping
    //    io[13:0] <-> mprj_io[13:0], io[26:14] <-> mprj_io[37:25]
    //    mprj_io[0]    = JTAG (user strictly Hi-Z: oeb=1, out=0)
    //    mprj_io[1..4] = Management HKSPI (user Hi-Z oeb=1 at reset; optional
    //                    firmware handover via CARAVAN_PINMUX_CTRL[0])
    //    mprj_io[5..6] = Management UART RX/TX (user strictly Hi-Z: oeb=1, out=0)
    // -------------------------------------------------------------------------
    // Caravan Top-Glue CSRs (Slot 0 extensions: 0x0050, 0x0054, 0x0058)
    reg        wb_err_sticky_r;
    reg        wb_tout_sticky_r;
    reg [7:0]  wb_err_cnt_r;
    reg [16:0] wb_last_err_addr_r;
    reg        user_hkspi_en_r;
    reg        user_boot_auto_en_r;

    // Inputs (oeb=1, out=0):
    //   io[0]=JTAG, io[1..4]=HKSPI (boot-safe), io[5..6]=MGMT UART,
    //   io[9]=spi_miso, io[13]=sensor_drdy, io[23]=sensor_connected,
    //   io[24]=ext_wdt_kick, io[25]=ext_rst
    wire flash_miso_pin           = io_in_i[2];
    wire spi_miso_pin             = io_in_i[9];
    wire sensor_drdy_pin          = io_in_i[13];
    assign acq_sensor_connected_o = io_in_i[23];
    wire ext_wdt_kick             = io_in_i[24];
    assign boot_auto_en_o         = user_boot_auto_en_r;
    assign ext_rst_o              = io_in_i[25];

    // Driven outputs (oeb=0) & input/boot-safe Hi-Z pads (oeb=1, out=0)
    assign io_out_o[0]    = 1'b0;                                        assign io_oeb_o[0]  = 1'b1; // JTAG (MGMT)
    assign io_out_o[1]    = user_hkspi_en_r ? flash_mosi_i : 1'b0;       assign io_oeb_o[1]  = ~user_hkspi_en_r; // HKSPI SDO (boot-safe Hi-Z)
    assign io_out_o[2]    = 1'b0;                                        assign io_oeb_o[2]  = 1'b1; // HKSPI SDI / flash_miso
    assign io_out_o[3]    = user_hkspi_en_r ? flash_cs_n_i : 1'b0;       assign io_oeb_o[3]  = ~user_hkspi_en_r; // HKSPI CSB (boot-safe Hi-Z)
    assign io_out_o[4]    = user_hkspi_en_r ? flash_sck_i  : 1'b0;       assign io_oeb_o[4]  = ~user_hkspi_en_r; // HKSPI SCK (boot-safe Hi-Z)
    assign io_out_o[5]    = 1'b0;                                        assign io_oeb_o[5]  = 1'b1; // MGMT UART RX (boot-safe Hi-Z)
    assign io_out_o[6]    = 1'b0;                                        assign io_oeb_o[6]  = 1'b1; // MGMT UART TX (boot-safe Hi-Z)
    assign io_out_o[7]    = spi_sclk_i;                                  assign io_oeb_o[7]  = 1'b0;
    assign io_out_o[8]    = spi_mosi_i;                                  assign io_oeb_o[8]  = 1'b0;
    assign io_out_o[9]    = 1'b0;                                        assign io_oeb_o[9]  = 1'b1; // spi_miso
    assign io_out_o[10]   = spi_cs_n_i[0];                               assign io_oeb_o[10] = 1'b0;
    assign io_out_o[11]   = spi_cs_n_i[1];                               assign io_oeb_o[11] = 1'b0;
    assign io_out_o[12]   = spi_cs_n_i[2];                               assign io_oeb_o[12] = 1'b0;
    assign io_out_o[13]   = 1'b0;                                        assign io_oeb_o[13] = 1'b1; // sensor_drdy
    assign io_out_o[14]   = tft_sck_i;                                   assign io_oeb_o[14] = 1'b0;
    assign io_out_o[15]   = tft_mosi_i;                                  assign io_oeb_o[15] = 1'b0;
    assign io_out_o[16]   = tft_cs_n_i;                                  assign io_oeb_o[16] = 1'b0;
    assign io_out_o[17]   = tft_dc_i;                                    assign io_oeb_o[17] = 1'b0;
    assign io_out_o[18]   = tft_rst_n_i;                                 assign io_oeb_o[18] = 1'b0;
    assign io_out_o[19]   = tft_busy_i;                                  assign io_oeb_o[19] = 1'b0;
    // Open-drain I2C on io[20]=SCL (mprj_io[31]), io[21]=SDA (mprj_io[32])
    assign io_out_o[20]   = 1'b0;                                        assign io_oeb_o[20] = ~i2c_scl_oe_i;
    assign io_out_o[21]   = 1'b0;                                        assign io_oeb_o[21] = ~i2c_sda_oe_i;
    assign io_out_o[22]   = uart_tx_i;                                   assign io_oeb_o[22] = 1'b0;
    assign io_out_o[23]   = 1'b0;                                        assign io_oeb_o[23] = 1'b1; // sensor_connected
    assign io_out_o[24]   = 1'b0;                                        assign io_oeb_o[24] = 1'b1; // ext_wdt_kick
    assign io_out_o[25]   = 1'b0;                                        assign io_oeb_o[25] = 1'b1; // ext_rst
    assign io_out_o[26]   = wdt_reset_i || diag_irq_i || safe_mode_i;    assign io_oeb_o[26] = 1'b0;

    // Logic Analyzer inputs (LA[31:0])
    wire [15:0] la_sample_data  = la_data_in_i[15:0];
    wire [3:0]  la_sample_ch    = la_data_in_i[19:16];
    wire        la_sample_valid = la_data_in_i[20];
    wire        ai_sample_ready = la_data_in_i[21];
    wire        ai_irq          = la_data_in_i[22];
    wire        ai_busy         = la_data_in_i[23];
    assign flash_wait_o         = la_data_in_i[24];
    assign cfg_wb_timeout_o     = {9'd0, la_data_in_i[31:25]};

    // DFT loopback muxes
    assign flash_miso_o = flash_miso_pin;
    assign spi_miso_o   = spi_loopback_i  ? spi_mosi_i    : spi_miso_pin;
    assign uart_tx_lb_o = uart_loopback_i ? uart_tx_i     : 1'b1;
    assign i2c_scl_in_o = i2c_loopback_i  ? ~i2c_scl_oe_i : io_in_i[20];
    assign i2c_sda_in_o = i2c_loopback_i  ? ~i2c_sda_oe_i : io_in_i[21];
    assign wdt_hw_kick_o = acq_wdt_kick_i || ext_wdt_kick;

    // -------------------------------------------------------------------------
    // 2. APB3 Address Decoder & Response Mux
    // -------------------------------------------------------------------------
    wire       is_ai_win     = apb_paddr_i[16];
    wire [2:0] slot_sel      = apb_paddr_i[10:8];
    wire       is_periph_win = !is_ai_win && (apb_paddr_i[15:11] == 5'b00000) && (slot_sel != 3'd7);
    wire       is_glue_csr   = is_periph_win && (slot_sel == 3'd0) &&
                               ((apb_paddr_i[7:0] == 8'h50) ||
                                (apb_paddr_i[7:0] == 8'h54) ||
                                (apb_paddr_i[7:0] == 8'h58));
    wire       is_analog_win = !is_ai_win && (apb_paddr_i[15:8] == 8'h08);
    // Expose exact 512 words (0x01000..0x017FF, 2 KiB, 0 alias for 0x01800..0x01FFF)
    wire       is_sram_win   = !is_ai_win && (apb_paddr_i[15:11] == 5'b00010) && (apb_paddr_i[1:0] == 2'b00);

    assign psel_boot_o   = apb_psel_i && is_periph_win && (slot_sel == 3'd0) && !is_glue_csr;
    assign psel_wdt_o    = apb_psel_i && is_periph_win && (slot_sel == 3'd1);
    assign psel_spi_o    = apb_psel_i && is_periph_win && (slot_sel == 3'd2);
    assign psel_i2c_o    = apb_psel_i && is_periph_win && (slot_sel == 3'd3);
    assign psel_acq_o    = apb_psel_i && is_periph_win && (slot_sel == 3'd4);
    wire   psel_tft      = apb_psel_i && is_periph_win && (slot_sel == 3'd5);
    assign psel_uart_o   = apb_psel_i && is_periph_win && (slot_sel == 3'd6);
    assign psel_analog_o = apb_psel_i && is_analog_win;
    wire   psel_sram     = apb_psel_i && is_sram_win;
    wire   psel_glue_csr = apb_psel_i && is_glue_csr;

    reg  [31:0] prdata_glue_csr;
    reg  [31:0] prdata_tft;
    reg         pslverr_tft;
    wire [31:0] prdata_sram;
    wire        pslverr_sram;

    always @(*) begin
        prdata_glue_csr = 32'd0;
        case (apb_paddr_i[7:0])
            8'h50: prdata_glue_csr = {16'd0, wb_err_cnt_r, 6'd0, wb_tout_sticky_r, wb_err_sticky_r};
            8'h54: prdata_glue_csr = {15'd0, wb_last_err_addr_r};
            8'h58: prdata_glue_csr = {30'd0, user_boot_auto_en_r, user_hkspi_en_r};
            default: prdata_glue_csr = 32'd0;
        endcase
    end

    wire glue_csr_wr = psel_glue_csr && apb_penable_i && apb_pwrite_i && (|apb_pstrb_i);
    always @(posedge pclk) begin
        if (!presetn) begin
            wb_err_sticky_r     <= 1'b0;
            wb_tout_sticky_r    <= 1'b0;
            wb_err_cnt_r        <= 8'd0;
            wb_last_err_addr_r  <= 17'd0;
            user_hkspi_en_r     <= 1'b0;
            user_boot_auto_en_r <= 1'b0;
        end else begin
            if (glue_csr_wr) begin
                case (apb_paddr_i[7:0])
                    8'h50: begin
                        if (apb_pstrb_i[0]) begin
                            if (apb_pwdata_i[0]) wb_err_sticky_r  <= 1'b0;
                            if (apb_pwdata_i[1]) wb_tout_sticky_r <= 1'b0;
                            if (apb_pwdata_i[7]) wb_err_cnt_r     <= 8'd0;
                        end
                    end
                    8'h58: begin
                        if (apb_pstrb_i[0]) begin
                            user_hkspi_en_r     <= apb_pwdata_i[0];
                            user_boot_auto_en_r <= apb_pwdata_i[1];
                        end
                    end
                    default: ;
                endcase
            end
            // Hardware Wishbone error/timeout capture takes priority over W1C
            if (wbs_err_i) begin
                wb_err_sticky_r    <= 1'b1;
                wb_last_err_addr_r <= apb_paddr_i[16:0];
                if (wb_err_cnt_r != 8'hFF) begin
                    wb_err_cnt_r <= wb_err_cnt_r + 8'd1;
                end
            end
            if (wb_bus_timeout_i) begin
                wb_tout_sticky_r <= 1'b1;
            end
        end
    end

    always @(*) begin
        apb_prdata_o  = 32'd0;
        apb_pready_o  = 1'b1;
        apb_pslverr_o = 1'b1; // Default unmapped (incl. Slot 7 & unpopulated AI window)
        if (is_glue_csr) begin
            apb_prdata_o  = prdata_glue_csr;
            apb_pready_o  = 1'b1;
            apb_pslverr_o = 1'b0;
        end else if (is_periph_win) begin
            case (slot_sel)
                3'd0: begin apb_prdata_o = prdata_boot_i; apb_pready_o = pready_boot_i; apb_pslverr_o = pslverr_boot_i; end
                3'd1: begin apb_prdata_o = prdata_wdt_i;  apb_pready_o = pready_wdt_i;  apb_pslverr_o = pslverr_wdt_i;  end
                3'd2: begin apb_prdata_o = prdata_spi_i;  apb_pready_o = pready_spi_i;  apb_pslverr_o = pslverr_spi_i;  end
                3'd3: begin apb_prdata_o = prdata_i2c_i;  apb_pready_o = pready_i2c_i;  apb_pslverr_o = pslverr_i2c_i;  end
                3'd4: begin apb_prdata_o = prdata_acq_i;  apb_pready_o = pready_acq_i;  apb_pslverr_o = pslverr_acq_i;  end
                3'd5: begin apb_prdata_o = prdata_tft;    apb_pready_o = 1'b1;          apb_pslverr_o = pslverr_tft;    end
                3'd6: begin apb_prdata_o = prdata_uart_i; apb_pready_o = pready_uart_i; apb_pslverr_o = pslverr_uart_i; end
                default: begin apb_prdata_o = 32'd0; apb_pready_o = 1'b1; apb_pslverr_o = 1'b1; end
            endcase
        end else if (is_analog_win) begin
            apb_prdata_o  = prdata_analog_i;
            apb_pready_o  = pready_analog_i;
            apb_pslverr_o = pslverr_analog_i;
        end else if (is_sram_win) begin
            apb_prdata_o  = prdata_sram;
            apb_pready_o  = 1'b1;
            apb_pslverr_o = pslverr_sram;
        end
    end

    // -------------------------------------------------------------------------
    // 3. Scratch SRAM Adapter (OpenRAM 64x256x8 default OR CF_SRAM_1024x32)
    // -------------------------------------------------------------------------
    wire        apb_sram_rd_req = psel_sram && !apb_penable_i && !apb_pwrite_i && !bist_active_i;
    wire        apb_sram_wr_req = psel_sram && apb_penable_i && apb_pwrite_i && !bist_active_i;
    wire [3:0]  sram_wmask32    = bist_active_i ? bist_wmask_i : apb_pstrb_i;
    wire [31:0] sram_din32      = bist_active_i ? bist_din_i   : apb_pwdata_i;

`ifdef USE_CF_SRAM_1024X32
    // Native 32-bit 1RW adapter for ChipFoundry CF_SRAM_1024x32 (exposes exact
    // 512 words 0x01000..0x017FF with AD[9]=0 -> 0 alias on 0x01800..0x01FFF).
    // Active-high EN, R_WB (1=Rd, 0=Wr), per-bit active-high BEN[31:0], AD[9:0].
    assign cf_sram_en_o     = bist_active_i ? !bist_csb_i : (apb_sram_rd_req || apb_sram_wr_req);
    assign cf_sram_r_wb_o   = bist_active_i ? bist_web_i  : !apb_sram_wr_req;
    assign cf_sram_ben_o    = {
        {8{sram_wmask32[3]}}, {8{sram_wmask32[2]}},
        {8{sram_wmask32[1]}}, {8{sram_wmask32[0]}}
    };
    assign cf_sram_ad_o     = {1'b0, (bist_active_i ? bist_addr_i : apb_paddr_i[10:2])};
    assign cf_sram_di_o     = sram_din32;
    assign cf_sram_tie_lo_o = 1'b0;
    assign cf_sram_tie_hi_o = 1'b1;

    assign prdata_sram  = cf_sram_do_i;
    assign bist_dout_o  = cf_sram_do_i;
    assign pslverr_sram = bist_active_i;
`else
    // 32b <-> 64b adapter for sky130_sram_1rw1r_64x256_8 (512x32 = 2 KiB)
    wire [8:0]  sram_waddr   = bist_active_i ? bist_addr_i  : apb_paddr_i[10:2];
    wire        sram_half    = sram_waddr[0];

    assign sram_csb0_o   = bist_active_i ? bist_csb_i : !(apb_sram_rd_req || apb_sram_wr_req);
    assign sram_web0_o   = bist_active_i ? bist_web_i : !apb_sram_wr_req;
    assign sram_wmask0_o = sram_half ? {sram_wmask32, 4'b0000} : {4'b0000, sram_wmask32};
    assign sram_addr0_o  = sram_waddr[8:1];
    assign sram_din0_o   = {sram_din32, sram_din32};
    assign sram_csb1_o   = 1'b1;
    assign sram_addr1_o  = 8'd0;

    reg sram_half_q;
    always @(posedge pclk) begin
        if (!presetn) begin
            sram_half_q <= 1'b0;
        end else if (!sram_csb0_o && sram_web0_o) begin
            sram_half_q <= sram_half;
        end
    end

    wire [31:0] sram_dout32 = sram_half_q ? sram_dout0_i[63:32] : sram_dout0_i[31:0];
    assign prdata_sram  = sram_dout32;
    assign bist_dout_o  = sram_dout32;
    assign pslverr_sram = bist_active_i;
`endif

    // -------------------------------------------------------------------------
    // 4. Slot 5 (0x0500): Lightweight APB3 Adapter for spi_tft_ctrl
    // -------------------------------------------------------------------------
    reg        tft_soft_rst_r;
    reg        tft_irq_en_r;
    reg        tft_frame_done_sticky;
    reg        tft_win_valid_r;
    reg [15:0] tft_win_x0_r, tft_win_x1_r, tft_win_y0_r, tft_win_y1_r;
    reg        tft_pix_valid_r;
    reg [15:0] tft_pix_rgb565_r;
    reg        tft_rst_q;

    wire tft_apb_access = psel_tft && apb_penable_i;
    wire tft_apb_wr     = tft_apb_access && apb_pwrite_i;

    always @(*) begin
        pslverr_tft = 1'b0;
        prdata_tft  = 32'd0;
        case (apb_paddr_i[7:0])
            8'h00: prdata_tft = {22'd0, tft_pix_valid_r, tft_win_valid_r,
                                 tft_ready_i, tft_pix_pause_i, tft_sample_grant_i,
                                 tft_pix_ready_i, tft_win_ready_i,
                                 tft_frame_done_sticky, tft_init_done_i, tft_busy_i};
            8'h04: prdata_tft = {tft_win_x1_r, tft_win_x0_r};
            8'h08: prdata_tft = {tft_win_y1_r, tft_win_y0_r};
            8'h0C: prdata_tft = {31'd0, tft_win_valid_r};
            8'h10: prdata_tft = {15'd0, tft_pix_valid_r, tft_pix_rgb565_r};
            8'h14: prdata_tft = {30'd0, tft_irq_en_r, tft_soft_rst_r};
            default: begin
                prdata_tft  = 32'd0;
                pslverr_tft = tft_apb_access;
            end
        endcase
    end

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
            tft_rst_q             <= 1'b1;
        end else begin
            tft_rst_q <= tft_soft_rst_r;
            if (tft_frame_done_i) begin
                tft_frame_done_sticky <= 1'b1;
            end
            if (tft_win_valid_r && tft_win_ready_i) begin
                tft_win_valid_r <= 1'b0;
            end
            if (tft_pix_valid_r && tft_pix_ready_i) begin
                tft_pix_valid_r <= 1'b0;
            end
            if (tft_apb_wr) begin
                case (apb_paddr_i[7:0])
                    8'h00: if (apb_pwdata_i[2]) tft_frame_done_sticky <= 1'b0;
                    8'h04: begin tft_win_x0_r <= apb_pwdata_i[15:0]; tft_win_x1_r <= apb_pwdata_i[31:16]; end
                    8'h08: begin tft_win_y0_r <= apb_pwdata_i[15:0]; tft_win_y1_r <= apb_pwdata_i[31:16]; end
                    8'h0C: if (apb_pwdata_i[0]) tft_win_valid_r <= 1'b1;
                    8'h10: begin tft_pix_rgb565_r <= apb_pwdata_i[15:0]; tft_pix_valid_r <= 1'b1; end
                    8'h14: begin tft_soft_rst_r <= apb_pwdata_i[0]; tft_irq_en_r <= apb_pwdata_i[1]; end
                    default: ;
                endcase
            end
        end
    end

    assign tft_rst_o        = tft_rst_q;
    assign tft_win_valid_o  = tft_win_valid_r;
    assign tft_win_x0_o     = tft_win_x0_r;
    assign tft_win_x1_o     = tft_win_x1_r;
    assign tft_win_y0_o     = tft_win_y0_r;
    assign tft_win_y1_o     = tft_win_y1_r;
    assign tft_pix_valid_o  = tft_pix_valid_r;
    assign tft_pix_rgb565_o = tft_pix_rgb565_r;
    wire   tft_irq          = tft_frame_done_sticky && tft_irq_en_r;

    // -------------------------------------------------------------------------
    // 5. Priority Arbiter + Analog SAR ADC Pending Buffer -> Acq/UART/AI FIFO
    // -------------------------------------------------------------------------
    // Priority arbiter: acquisition preempts TFT at pixel boundaries when
    // initialized+busy, and is never starved during TFT init/SLPOUT/soft-reset.
    assign acq_sample_grant_o = acq_sample_req_i && (!tft_busy_i || !tft_init_done_i || tft_sample_grant_i);

    reg        ana_acq_pend_r;
    reg [15:0] ana_acq_data_r;
    reg [3:0]  ana_acq_ch_r;

    always @(posedge pclk) begin
        if (!presetn) begin
            ana_acq_pend_r <= 1'b0;
            ana_acq_data_r <= 16'd0;
            ana_acq_ch_r   <= 4'd0;
        end else if (!ana_adc_to_acq_en_i) begin
            ana_acq_pend_r <= 1'b0;
        end else if (ana_adc_sample_valid_i) begin
            ana_acq_pend_r <= 1'b1;
            ana_acq_data_r <= ana_adc_sample_data_i;
            ana_acq_ch_r   <= ana_adc_sample_ch_i;
        end else if (ana_acq_pend_r && acq_sample_grant_o) begin
            ana_acq_pend_r <= 1'b0;
        end
    end

    assign acq_drdy_o         = ana_adc_to_acq_en_i ? ana_acq_pend_r : sensor_drdy_pin;
    assign acq_sample_valid_o = ana_adc_to_acq_en_i ? (ana_acq_pend_r && acq_sample_grant_o) : la_sample_valid;
    assign acq_sample_data_o  = ana_adc_to_acq_en_i ? ana_acq_data_r : la_sample_data;
    assign acq_sample_ch_o    = ana_adc_to_acq_en_i ? ana_acq_ch_r   : la_sample_ch;

    // Registered UART waveform streamer handoff
    reg        handoff_valid_r;
    reg [15:0] handoff_data_r;
    reg [3:0]  handoff_ch_r;

    always @(posedge pclk) begin
        if (!presetn) begin
            handoff_valid_r <= 1'b0;
            handoff_data_r  <= 16'd0;
            handoff_ch_r    <= 4'd0;
        end else begin
            handoff_valid_r <= acq_sample_valid_o && acq_sample_grant_o;
            if (acq_sample_valid_o && acq_sample_grant_o) begin
                handoff_data_r <= acq_sample_data_o;
                handoff_ch_r   <= acq_sample_ch_o;
            end
        end
    end

    assign uart_sample_valid_o = handoff_valid_r;
    assign uart_sample_data_o  = handoff_data_r;
    assign uart_sample_ch_o    = handoff_ch_r;
    assign uart_tech_status_o  = {
        safe_mode_i, cpu_hold_rst_i, wdt_irq_i, acq_irq_i,
        dft_mode_i, tft_busy_i, bist_active_i, ai_busy
    };

    // Compact backpressured AI handoff FIFO (valid/ready compliant)
    localparam [AI_FIFO_AW:0] AI_FIFO_DEPTH_VAL = AI_FIFO_DEPTH[AI_FIFO_AW:0];
    reg [19:0]           ai_fifo_mem [0:AI_FIFO_DEPTH-1];
    reg [AI_FIFO_AW-1:0] ai_fifo_wr_ptr;
    reg [AI_FIFO_AW-1:0] ai_fifo_rd_ptr;
    reg [AI_FIFO_AW:0]   ai_fifo_cnt;

    wire ai_fifo_empty    = (ai_fifo_cnt == {(AI_FIFO_AW+1){1'b0}});
    wire ai_fifo_full     = (ai_fifo_cnt == AI_FIFO_DEPTH_VAL);
    wire ai_fifo_push_req = acq_sample_valid_o && acq_sample_grant_o;
    wire ai_fifo_pop      = !ai_fifo_empty && ai_sample_ready;
    wire ai_fifo_do_push  = ai_fifo_push_req && (!ai_fifo_full || ai_fifo_pop);

    assign ai_sample_ovf_o    = ai_fifo_push_req && ai_fifo_full && !ai_fifo_pop;
    assign ai_handoff_level_o = {{(3-AI_FIFO_AW){1'b0}}, ai_fifo_cnt};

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
                ai_fifo_mem[ai_fifo_wr_ptr] <= {acq_sample_ch_o, acq_sample_data_o};
                ai_fifo_wr_ptr              <= ai_fifo_wr_ptr + {{(AI_FIFO_AW-1){1'b0}}, 1'b1};
            end
            if (ai_fifo_pop) begin
                ai_fifo_rd_ptr <= ai_fifo_rd_ptr + {{(AI_FIFO_AW-1){1'b0}}, 1'b1};
            end
            case ({ai_fifo_do_push, ai_fifo_pop})
                2'b10:   ai_fifo_cnt <= ai_fifo_cnt + {{AI_FIFO_AW{1'b0}}, 1'b1};
                2'b01:   ai_fifo_cnt <= ai_fifo_cnt - {{AI_FIFO_AW{1'b0}}, 1'b1};
                default: ai_fifo_cnt <= ai_fifo_cnt;
            endcase
        end
    end

    wire [19:0] ai_fifo_head = ai_fifo_mem[ai_fifo_rd_ptr];
    wire        ai_sample_valid = !ai_fifo_empty;

    // -------------------------------------------------------------------------
    // 6. Logic Analyzer Outputs (LA[31:0]) & Caravan User IRQs
    // -------------------------------------------------------------------------
    wire [7:0] irq_vec = {
        ai_irq, uart_frame_done_irq_i, tft_irq, acq_irq_i,
        i2c_irq_i, spi_irq_i, wdt_irq_i, diag_irq_i
    };

    assign la_data_out_o = {
        ai_fifo_head[15:11], // [31:27]
        ai_fifo_head[19:16], // [26:23] ai_sample_ch
        ai_sample_valid,     // [22]
        wbs_err_i,           // [21]
        dft_mode_i,          // [20]
        sw_rst_pulse_i,      // [19]
        wdt_reset_i,         // [18]
        cpu_hold_rst_i,      // [17]
        ana_irq_i,           // [16]
        irq_vec,             // [15:8]
        diag_obs_i           // [7:0]
    };

    assign user_irq_o[0] = |irq_vec[6:0];                    // Non-AI digital peripherals IRQ
    assign user_irq_o[1] = ana_irq_i;                        // Analog AFE/SAR ADC IRQ
    assign user_irq_o[2] = ai_irq || wbs_err_i || wb_err_sticky_r;

    /* verilator lint_off UNUSEDSIGNAL */
    wire _unused_glue = (^apb_paddr_i[31:17]) ^
                        (^ai_sram_tile_base_i) ^ uart_busy_i ^ (^ai_fifo_head[10:0]) ^
                        spi_cs_n_i[3] ^ acq_sample_req_i ^
                        io_in_i[0] ^ io_in_i[1] ^ io_in_i[3] ^ io_in_i[4] ^
                        (^io_in_i[8:5]) ^ (^io_in_i[12:10]) ^ (^io_in_i[19:14]) ^
                        io_in_i[22] ^ io_in_i[26];
    /* verilator lint_on UNUSEDSIGNAL */

endmodule
`default_nettype wire
