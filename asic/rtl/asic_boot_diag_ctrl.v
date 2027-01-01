// SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
// SPDX-License-Identifier: Apache-2.0
`timescale 1ns/1ps
`default_nettype none
// =============================================================================
// asic_boot_diag_ctrl.v — Fail-Safe SPI Flash Boot, SRAM BIST, WDT Latch & DFT
// =============================================================================
//
// APB3 slave (Slot 0: 0x0000) providing:
//   1. Fail-safe boot FSM reading a 16-byte header from external SPI Flash
//      (JEDEC 0x03 READ @ 0x000000):
//        Word 0 (bytes 0..3):  MAGIC = 32'h4843_4254 ("HCBT")
//        Word 1 (bytes 4..7):  BOOT_FLAGS ([0]=release_cpu, [1]=run_bist_on_boot)
//        Word 2 (bytes 8..11): BOOT_ENTRY (32-bit entry/config word)
//        Word 3 (bytes 12..15): IEEE 802.3 CRC-32 of bytes 0..11
//      Falls back to SAFE DIAGNOSTIC MODE (`safe_mode_o=1`, `cpu_hold_rst_o=1`)
//      on bad magic, bad CRC-32, boot timeout, or boot-time BIST failure.
//   2. March-C- and Checkerboard SRAM self-test (BIST) master port driving
//      `sram_wrapper_sky130`, capturing first failing address/expected/observed
//      and total error count.
//   3. Watchdog reset/IRQ status, reset-cause sticky latch, and bus timeout counter.
//   4. Read-only CHIP_ID, REV_ID, and CAPABILITY identification registers.
//   5. DFT/loopback diagnostic control accessible over Wishbone/APB even while
//      the CPU is held in reset (`cpu_hold_rst_o == 1`).
// =============================================================================
module asic_boot_diag_ctrl #(
    parameter integer SRAM_ADDR_W         = 9,     // 9 -> 512 x 32b = 2 KiB scratch SRAM
    parameter [7:0]   AI_SRAM_TILE_KB     = 8'd32, // Parameterized AI tile SRAM metadata
    parameter [7:0]   NONAI_SRAM_KB       = 8'd2,
    parameter integer AI_ADDR_WIDTH       = 15,
    parameter [7:0]   DEFAULT_SPI_DIV     = 8'd1,
    parameter [15:0]  DEFAULT_BOOT_TOUT   = 16'd4096,
    parameter [15:0]  DEFAULT_UART_LB_DIV = 16'd27
)(
    input  wire                     pclk,
    input  wire                     presetn,

    // APB3 slave interface (Slot 0: 0x0000..0x00FF)
    input  wire                     psel,
    input  wire                     penable,
    input  wire                     pwrite,
    input  wire [7:0]               paddr,
    input  wire [31:0]              pwdata,
    input  wire [3:0]               pstrb,
    output reg  [31:0]              prdata,
    output wire                     pready,
    output reg                      pslverr,

    // Boot & system status inputs
    input  wire                     boot_auto_en_i,
    input  wire                     flash_wait_i,    // Optional stall input (0 for normal flash)
    input  wire                     wdt_reset_i,
    input  wire                     wdt_irq_i,
    input  wire                     ext_rst_i,
    input  wire                     bus_timeout_i,

    // External SPI Flash boot read master (Mode 0, MSB first)
    output reg                      flash_cs_n_o,
    output reg                      flash_sck_o,
    output reg                      flash_mosi_o,
    input  wire                     flash_miso_i,

    // SRAM BIST master port (active-low csb/web matching sram_wrapper_sky130)
    output wire                     bist_active_o,
    output reg                      bist_csb_o,
    output reg                      bist_web_o,
    output reg  [3:0]               bist_wmask_o,
    output reg  [SRAM_ADDR_W-1:0]   bist_addr_o,
    output reg  [31:0]              bist_din_o,
    input  wire [31:0]              bist_dout_i,

    // AI boundary control & sample-handoff backpressure status
    input  wire [3:0]               ai_handoff_level_i,
    input  wire                     ai_sample_ovf_i,
    output wire [AI_ADDR_WIDTH-1:0] ai_sram_tile_base_o,

    // UART TX loopback diagnostic input (wired from uart_stream_tx_o in DFT mode)
    input  wire                     uart_tx_lb_i,

    // Boot / Reset / DFT control outputs
    output wire                     cpu_hold_rst_o,
    output wire                     safe_mode_o,
    output reg                      sw_rst_pulse_o,
    output wire                     dft_mode_o,
    output wire                     spi_loopback_o,
    output wire                     uart_loopback_o,
    output wire                     i2c_loopback_o,
    output wire [7:0]               diag_obs_o,
    output wire                     diag_irq_o
);

    // -------------------------------------------------------------------------
    // Constants & CSR addresses
    // -------------------------------------------------------------------------
    localparam [31:0] CHIP_ID_VAL    = 32'h4843_5331; // "HCS1"
    localparam [31:0] REV_ID_VAL     = 32'h0130_0100; // SKY130 rev 1.0
    localparam [31:0] BOOT_MAGIC_EXP = 32'h4843_4254; // "HCBT"
    localparam [31:0] SW_RST_KEY     = 32'hA55A_5AA5;

    localparam [31:0] CAPABILITY_VAL = {
        NONAI_SRAM_KB,
        AI_SRAM_TILE_KB,
        6'd0,
        1'b1, // [9] AI boundary parameterized
        1'b1, // [8] UART waveform streamer
        1'b1, // [7] SPI TFT controller
        1'b1, // [6] Sensor acquisition controller
        1'b1, // [5] I2C master
        1'b1, // [4] SPI master
        1'b1, // [3] Watchdog timer
        1'b1, // [2] SRAM BIST (March-C- + Checkerboard)
        1'b1, // [1] Fail-safe SPI Flash CRC-32 boot
        1'b1  // [0] Wishbone-to-APB3 bridge
    };

    localparam [7:0]
        ADDR_CHIP_ID        = 8'h00,
        ADDR_REV_ID         = 8'h04,
        ADDR_CAPABILITY     = 8'h08,
        ADDR_BOOT_CTRL      = 8'h0C,
        ADDR_BOOT_STATUS    = 8'h10,
        ADDR_BOOT_ENTRY     = 8'h14,
        ADDR_BOOT_CRC_CALC  = 8'h18,
        ADDR_BOOT_FLAGS     = 8'h1C,
        ADDR_RST_CAUSE      = 8'h20,
        ADDR_BIST_CTRL      = 8'h24,
        ADDR_BIST_STATUS    = 8'h28,
        ADDR_BIST_FAIL_ADDR = 8'h2C,
        ADDR_BIST_FAIL_EXP  = 8'h30,
        ADDR_BIST_FAIL_OBS  = 8'h34,
        ADDR_DFT_CTRL           = 8'h38,
        ADDR_DFT_STATUS         = 8'h3C,
        ADDR_SW_RST_CTRL        = 8'h40,
        ADDR_AI_TILE_BASE       = 8'h44,
        ADDR_AI_HANDOFF_STAT    = 8'h48,
        ADDR_UART_LOOPBACK_STAT = 8'h4C;

    localparam [1:0]
        ULB_IDLE  = 2'd0,
        ULB_START = 2'd1,
        ULB_DATA  = 2'd2,
        ULB_STOP  = 2'd3;

    /* verilator lint_off WIDTHTRUNC */
    localparam [SRAM_ADDR_W-1:0] SRAM_MAX_ADDR = (1 << SRAM_ADDR_W) - 1;
    /* verilator lint_on WIDTHTRUNC */

    // Boot FSM states
    localparam [3:0]
        BOOT_IDLE       = 4'd0,
        BOOT_FLASH_XFER = 4'd1,
        BOOT_VERIFY     = 4'd2,
        BOOT_WAIT_BIST  = 4'd3,
        BOOT_OK         = 4'd4,
        BOOT_SAFE_DIAG  = 4'd5;

    // BIST FSM states
    localparam [3:0]
        BIST_IDLE    = 4'd0,
        BIST_ISSUE   = 4'd1,
        BIST_RD_WAIT = 4'd2,
        BIST_RD_CHK  = 4'd3,
        BIST_WR_NEXT = 4'd4,
        BIST_DONE    = 4'd5;

    // BIST phase IDs:
    //   March-C- (phases 0..5):
    //     0: up   w0
    //     1: up   r0, w1
    //     2: up   r1, w0
    //     3: down r0, w1
    //     4: down r1, w0
    //     5: up   r0
    //   Checkerboard (phases 6..8):
    //     6: up   w_chk
    //     7: up   r_chk, w_inv
    //     8: down r_inv
    localparam [3:0]
        PH_MC_W0     = 4'd0,
        PH_MC_R0W1   = 4'd1,
        PH_MC_R1W0   = 4'd2,
        PH_MC_DR0W1  = 4'd3,
        PH_MC_DR1W0  = 4'd4,
        PH_MC_R0     = 4'd5,
        PH_CHK_W     = 4'd6,
        PH_CHK_RWINV = 4'd7,
        PH_CHK_DRINV = 4'd8;

    // -------------------------------------------------------------------------
    // IEEE 802.3 CRC-32 byte update function
    // -------------------------------------------------------------------------
    function [31:0] crc32_byte;
        input [31:0] crc_in;
        input [7:0]  data_byte;
        reg   [31:0] c;
        integer      k;
        begin
            c = crc_in ^ {24'd0, data_byte};
            for (k = 0; k < 8; k = k + 1) begin
                c = c[0] ? ((c >> 1) ^ 32'hEDB8_8320) : (c >> 1);
            end
            crc32_byte = c;
        end
    endfunction

    // -------------------------------------------------------------------------
    // Control / Status Registers
    // -------------------------------------------------------------------------
    reg [7:0]  boot_spi_div;
    reg [15:0] boot_timeout_cfg;
    reg        boot_force_safe;
    reg [3:0]  boot_state;
    reg        boot_done;
    reg        boot_ok;
    reg        boot_err_magic;
    reg        boot_err_crc;
    reg        boot_err_timeout;
    reg        boot_err_bist;
    reg        boot_auto_pending;
    reg        boot_bist_req;

    reg [31:0] hdr_magic;
    reg [31:0] hdr_flags;
    reg [31:0] hdr_entry;
    reg [31:0] hdr_crc_exp;
    reg [31:0] boot_crc_accum;
    reg [15:0] boot_timer;

    // SPI Flash shifter state (4 cmd bytes + 16 header bytes = 20 bytes total)
    reg [4:0]  flash_byte_idx;
    reg [2:0]  flash_bit_idx;
    reg [7:0]  flash_div_cnt;
    reg [6:0]  flash_rx_shift;
    reg [7:0]  flash_tx_byte;

    // Reset cause & counters
    reg        rst_por_seen;
    reg        rst_wdt_seen;
    reg        rst_sw_seen;
    reg        rst_ext_seen;
    reg        rst_safe_seen;
    reg [7:0]  wdt_rst_cnt;
    reg [7:0]  bus_tout_cnt;
    reg        wdt_reset_d;
    reg        ext_rst_d;

    // BIST state
    reg [3:0]              bist_state;
    reg [3:0]              bist_phase;
    reg [1:0]              bist_mode_cfg;
    reg                    bist_stop_on_err;
    reg [SRAM_ADDR_W-1:0]  bist_end_addr_cfg;
    reg [SRAM_ADDR_W-1:0]  bist_cur_addr;
    reg                    bist_done_r;
    reg                    bist_pass_r;
    reg                    bist_fail_r;
    reg [15:0]             bist_err_cnt;
    reg [SRAM_ADDR_W-1:0]  bist_fail_addr;
    reg [31:0]             bist_fail_exp;
    reg [31:0]             bist_fail_obs;

    // DFT control register
    reg        dft_mode_en;
    reg        dft_spi_lb;
    reg        dft_uart_lb;
    reg        dft_i2c_lb;
    reg        dft_force_cpu_hold;
    reg        dft_obs_en;
    reg [1:0]  dft_obs_sel;
    reg [7:0]  dft_pattern;

    // AI boundary tile base & sample-handoff backpressure overflow status
    reg [AI_ADDR_WIDTH-1:0] ai_tile_base_r;
    reg                     ai_sample_ovf_sticky;
    reg [7:0]               ai_sample_ovf_cnt;

    // UART DFT loopback RX sampler & byte-capture engine
    reg [15:0] uart_lb_baud_div;
    reg        uart_lb_prev;
    reg        uart_lb_activity;
    reg        uart_lb_byte_valid;
    reg [3:0]  uart_lb_byte_cnt;
    reg [7:0]  uart_lb_last_byte;
    reg [11:0] uart_lb_edge_cnt;
    reg [3:0]  uart_lb_ferr_cnt;
    reg [1:0]  uart_lb_state;
    reg [15:0] uart_lb_cnt;
    reg [2:0]  uart_lb_bit_idx;
    reg [7:0]  uart_lb_shift;

    wire [15:0] uart_lb_baud_eff = (uart_lb_baud_div < 16'd2) ? 16'd2 : uart_lb_baud_div;
    wire        uart_lb_in_eff   = uart_loopback_o ? uart_tx_lb_i : 1'b1;

    // -------------------------------------------------------------------------
    // Helper wires for BIST phase behavior
    // -------------------------------------------------------------------------
    wire bist_phase_is_down = (bist_phase == PH_MC_DR0W1) ||
                              (bist_phase == PH_MC_DR1W0) ||
                              (bist_phase == PH_CHK_DRINV);

    wire bist_phase_has_read = (bist_phase != PH_MC_W0) && (bist_phase != PH_CHK_W);

    wire bist_phase_has_write = (bist_phase != PH_MC_R0) && (bist_phase != PH_CHK_DRINV);

    wire [31:0] chk_pat_normal = bist_cur_addr[0] ? 32'h5555_5555 : 32'hAAAA_AAAA;
    wire [31:0] chk_pat_invert = bist_cur_addr[0] ? 32'hAAAA_AAAA : 32'h5555_5555;

    reg [31:0] bist_exp_word;
    reg [31:0] bist_wr_word;
    always @(*) begin
        bist_exp_word = 32'd0;
        bist_wr_word  = 32'd0;
        case (bist_phase)
            PH_MC_W0: begin
                bist_wr_word  = 32'h0000_0000;
            end
            PH_MC_R0W1: begin
                bist_exp_word = 32'h0000_0000;
                bist_wr_word  = 32'hFFFF_FFFF;
            end
            PH_MC_R1W0: begin
                bist_exp_word = 32'hFFFF_FFFF;
                bist_wr_word  = 32'h0000_0000;
            end
            PH_MC_DR0W1: begin
                bist_exp_word = 32'h0000_0000;
                bist_wr_word  = 32'hFFFF_FFFF;
            end
            PH_MC_DR1W0: begin
                bist_exp_word = 32'hFFFF_FFFF;
                bist_wr_word  = 32'h0000_0000;
            end
            PH_MC_R0: begin
                bist_exp_word = 32'h0000_0000;
            end
            PH_CHK_W: begin
                bist_wr_word  = chk_pat_normal;
            end
            PH_CHK_RWINV: begin
                bist_exp_word = chk_pat_normal;
                bist_wr_word  = chk_pat_invert;
            end
            PH_CHK_DRINV: begin
                bist_exp_word = chk_pat_invert;
            end
            default: begin
                bist_exp_word = 32'd0;
                bist_wr_word  = 32'd0;
            end
        endcase
    end

    wire [3:0] bist_start_phase = (bist_mode_cfg == 2'd1) ? PH_CHK_W : PH_MC_W0;
    wire [3:0] bist_last_phase  = (bist_mode_cfg == 2'd0) ? PH_MC_R0 : PH_CHK_DRINV;

    wire bist_at_phase_end = bist_phase_is_down ?
                             (bist_cur_addr == {SRAM_ADDR_W{1'b0}}) :
                             (bist_cur_addr == bist_end_addr_cfg);

    wire [3:0] next_phase_id = bist_phase + 4'd1;
    wire next_phase_is_down  = (next_phase_id == PH_MC_DR0W1) ||
                               (next_phase_id == PH_MC_DR1W0) ||
                               (next_phase_id == PH_CHK_DRINV);

    // -------------------------------------------------------------------------
    // Output assignments
    // -------------------------------------------------------------------------
    assign pready              = 1'b1;
    assign bist_active_o       = (bist_state != BIST_IDLE) && (bist_state != BIST_DONE);
    assign safe_mode_o         = (boot_state == BOOT_SAFE_DIAG) || boot_force_safe;
    assign cpu_hold_rst_o      = dft_force_cpu_hold || safe_mode_o || (boot_state != BOOT_OK) || !hdr_flags[0];
    assign dft_mode_o          = dft_mode_en;
    assign spi_loopback_o      = dft_mode_en && dft_spi_lb;
    assign uart_loopback_o     = dft_mode_en && dft_uart_lb;
    assign i2c_loopback_o      = dft_mode_en && dft_i2c_lb;
    assign ai_sram_tile_base_o = ai_tile_base_r;
    assign diag_irq_o          = safe_mode_o || bist_fail_r || wdt_irq_i;

    reg [7:0] diag_obs_mux;
    always @(*) begin
        case (dft_obs_sel)
            2'd0:    diag_obs_mux = {cpu_hold_rst_o, safe_mode_o, boot_ok, boot_done, boot_state};
            2'd1:    diag_obs_mux = {bist_phase, bist_fail_r, bist_pass_r, bist_done_r, bist_active_o};
            2'd2:    diag_obs_mux = {2'b00, wdt_irq_i, rst_safe_seen, rst_ext_seen, rst_sw_seen, rst_wdt_seen, rst_por_seen};
            default: diag_obs_mux = dft_pattern;
        endcase
    end
    assign diag_obs_o = dft_obs_en ? diag_obs_mux : 8'h00;

    // -------------------------------------------------------------------------
    // APB3 decode helpers
    // -------------------------------------------------------------------------
    wire apb_write = psel && penable && pwrite && (|pstrb);
    wire apb_setup = psel && !penable;
    wire addr_valid = (paddr[1:0] == 2'b00) && (paddr <= ADDR_UART_LOOPBACK_STAT);

    // -------------------------------------------------------------------------
    // Main Sequential Logic (APB3 CSRs + Boot FSM + BIST FSM + Reset Latch)
    // -------------------------------------------------------------------------
    wire        apb_start_boot  = apb_write && addr_valid && (paddr == ADDR_BOOT_CTRL) && pstrb[0] && pwdata[0];
    wire        apb_release_cpu = apb_write && addr_valid && (paddr == ADDR_BOOT_CTRL) && pstrb[0] && pwdata[2];
    wire        apb_start_bist  = apb_write && addr_valid && (paddr == ADDR_BIST_CTRL) && !bist_active_o && pstrb[0] && pwdata[0];
    wire [7:0]  rx_byte_done    = {flash_rx_shift[6:0], flash_miso_i};
    wire [31:0] boot_crc_final  = ~boot_crc_accum;
    integer     tb_bit;

    always @(posedge pclk) begin
        if (!presetn) begin
            prdata             <= 32'd0;
            pslverr            <= 1'b0;
            boot_spi_div       <= DEFAULT_SPI_DIV;
            boot_timeout_cfg   <= DEFAULT_BOOT_TOUT;
            boot_force_safe    <= 1'b0;
            boot_state         <= BOOT_IDLE;
            boot_done          <= 1'b0;
            boot_ok            <= 1'b0;
            boot_err_magic     <= 1'b0;
            boot_err_crc       <= 1'b0;
            boot_err_timeout   <= 1'b0;
            boot_err_bist      <= 1'b0;
            boot_auto_pending  <= 1'b1;
            boot_bist_req      <= 1'b0;
            hdr_magic          <= 32'd0;
            hdr_flags          <= 32'd0;
            hdr_entry          <= 32'd0;
            hdr_crc_exp        <= 32'd0;
            boot_crc_accum     <= 32'hFFFF_FFFF;
            boot_timer         <= 16'd0;
            flash_cs_n_o       <= 1'b1;
            flash_sck_o        <= 1'b0;
            flash_mosi_o       <= 1'b0;
            flash_byte_idx     <= 5'd0;
            flash_bit_idx      <= 3'd7;
            flash_div_cnt      <= 8'd0;
            flash_rx_shift     <= 7'd0;
            flash_tx_byte      <= 8'h03;
            rst_por_seen       <= 1'b1;
            rst_wdt_seen       <= 1'b0;
            rst_sw_seen        <= 1'b0;
            rst_ext_seen       <= 1'b0;
            rst_safe_seen      <= 1'b0;
            wdt_rst_cnt        <= 8'd0;
            bus_tout_cnt       <= 8'd0;
            wdt_reset_d        <= 1'b0;
            ext_rst_d          <= 1'b0;
            sw_rst_pulse_o     <= 1'b0;
            bist_state         <= BIST_IDLE;
            bist_phase         <= PH_MC_W0;
            bist_mode_cfg      <= 2'd0;
            bist_stop_on_err   <= 1'b1;
            bist_end_addr_cfg  <= SRAM_MAX_ADDR;
            bist_cur_addr      <= {SRAM_ADDR_W{1'b0}};
            bist_done_r        <= 1'b0;
            bist_pass_r        <= 1'b0;
            bist_fail_r        <= 1'b0;
            bist_err_cnt       <= 16'd0;
            bist_fail_addr     <= {SRAM_ADDR_W{1'b0}};
            bist_fail_exp      <= 32'd0;
            bist_fail_obs      <= 32'd0;
            bist_csb_o         <= 1'b1;
            bist_web_o         <= 1'b1;
            bist_wmask_o       <= 4'b0000;
            bist_addr_o        <= {SRAM_ADDR_W{1'b0}};
            bist_din_o         <= 32'd0;
            dft_mode_en        <= 1'b0;
            dft_spi_lb         <= 1'b0;
            dft_uart_lb        <= 1'b0;
            dft_i2c_lb         <= 1'b0;
            dft_force_cpu_hold <= 1'b0;
            dft_obs_en         <= 1'b0;
            dft_obs_sel        <= 2'd0;
            dft_pattern        <= 8'hA5;
            ai_tile_base_r     <= {AI_ADDR_WIDTH{1'b0}};
            ai_sample_ovf_sticky <= 1'b0;
            ai_sample_ovf_cnt  <= 8'd0;
            uart_lb_baud_div   <= DEFAULT_UART_LB_DIV;
            uart_lb_prev       <= 1'b1;
            uart_lb_activity   <= 1'b0;
            uart_lb_byte_valid <= 1'b0;
            uart_lb_byte_cnt   <= 4'd0;
            uart_lb_last_byte  <= 8'd0;
            uart_lb_edge_cnt   <= 12'd0;
            uart_lb_ferr_cnt   <= 4'd0;
            uart_lb_state      <= ULB_IDLE;
            uart_lb_cnt        <= 16'd0;
            uart_lb_bit_idx    <= 3'd0;
            uart_lb_shift      <= 8'd0;
        end else begin
            sw_rst_pulse_o  <= 1'b0;
            boot_bist_req   <= 1'b0;

            // Edge-detect external reset / watchdog reset / bus timeout events
            wdt_reset_d <= wdt_reset_i;
            ext_rst_d   <= ext_rst_i;
            if (wdt_reset_i && !wdt_reset_d) begin
                rst_wdt_seen <= 1'b1;
                if (wdt_rst_cnt != 8'hFF) begin
                    wdt_rst_cnt <= wdt_rst_cnt + 8'd1;
                end
            end
            if (ext_rst_i && !ext_rst_d) begin
                rst_ext_seen <= 1'b1;
            end
            if (bus_timeout_i) begin
                if (bus_tout_cnt != 8'hFF) begin
                    bus_tout_cnt <= bus_tout_cnt + 8'd1;
                end
            end

            // Latch AI sample-handoff overflow pulse
            if (ai_sample_ovf_i) begin
                ai_sample_ovf_sticky <= 1'b1;
                if (ai_sample_ovf_cnt != 8'hFF) begin
                    ai_sample_ovf_cnt <= ai_sample_ovf_cnt + 8'd1;
                end
            end

            // UART DFT loopback edge detector + 8N1 byte-capture diagnostic path
            uart_lb_prev <= uart_lb_in_eff;
            if (!uart_loopback_o) begin
                uart_lb_state <= ULB_IDLE;
                uart_lb_cnt   <= 16'd0;
            end else begin
                if (uart_lb_in_eff != uart_lb_prev) begin
                    if (uart_lb_edge_cnt != 12'hFFF) begin
                        uart_lb_edge_cnt <= uart_lb_edge_cnt + 12'd1;
                    end
                end
                case (uart_lb_state)
                    ULB_IDLE: begin
                        if (uart_lb_prev && !uart_lb_in_eff) begin
                            uart_lb_activity <= 1'b1;
                            uart_lb_bit_idx  <= 3'd0;
                            uart_lb_shift    <= 8'd0;
                            if (uart_lb_baud_eff <= 16'd3) begin
                                uart_lb_cnt   <= uart_lb_baud_eff - 16'd1;
                                uart_lb_state <= ULB_DATA;
                            end else begin
                                uart_lb_cnt   <= {1'b0, uart_lb_baud_eff[15:1]} - 16'd2;
                                uart_lb_state <= ULB_START;
                            end
                        end
                    end

                    ULB_START: begin
                        if (uart_lb_cnt == 16'd0) begin
                            if (!uart_lb_in_eff) begin
                                uart_lb_cnt     <= uart_lb_baud_eff - 16'd1;
                                uart_lb_bit_idx <= 3'd0;
                                uart_lb_state   <= ULB_DATA;
                            end else begin
                                uart_lb_state <= ULB_IDLE;
                            end
                        end else begin
                            uart_lb_cnt <= uart_lb_cnt - 16'd1;
                        end
                    end

                    ULB_DATA: begin
                        if (uart_lb_cnt == 16'd0) begin
                            uart_lb_shift <= {uart_lb_in_eff, uart_lb_shift[7:1]};
                            uart_lb_cnt   <= uart_lb_baud_eff - 16'd1;
                            if (uart_lb_bit_idx == 3'd7) begin
                                uart_lb_state <= ULB_STOP;
                            end else begin
                                uart_lb_bit_idx <= uart_lb_bit_idx + 3'd1;
                            end
                        end else begin
                            uart_lb_cnt <= uart_lb_cnt - 16'd1;
                        end
                    end

                    ULB_STOP: begin
                        if (uart_lb_cnt == 16'd0) begin
                            if (uart_lb_in_eff) begin
                                uart_lb_last_byte  <= uart_lb_shift;
                                uart_lb_byte_valid <= 1'b1;
                                if (uart_lb_byte_cnt != 4'hF) begin
                                    uart_lb_byte_cnt <= uart_lb_byte_cnt + 4'd1;
                                end
                            end else begin
                                if (uart_lb_ferr_cnt != 4'hF) begin
                                    uart_lb_ferr_cnt <= uart_lb_ferr_cnt + 4'd1;
                                end
                            end
                            uart_lb_state <= ULB_IDLE;
                        end else begin
                            uart_lb_cnt <= uart_lb_cnt - 16'd1;
                        end
                    end

                    default: begin
                        uart_lb_state <= ULB_IDLE;
                    end
                endcase
            end

            // -----------------------------------------------------------------
            // APB3 Setup Read & Error Decode
            // -----------------------------------------------------------------
            if (apb_setup) begin
                pslverr <= !addr_valid;
                if (!pwrite) begin
                    if (!addr_valid) begin
                        prdata <= 32'd0;
                    end else begin
                        case (paddr)
                            ADDR_CHIP_ID:       prdata <= CHIP_ID_VAL;
                            ADDR_REV_ID:        prdata <= REV_ID_VAL;
                            ADDR_CAPABILITY:    prdata <= CAPABILITY_VAL;
                            ADDR_BOOT_CTRL:     prdata <= {boot_timeout_cfg, boot_spi_div, 6'd0, boot_force_safe, 1'b0};
                            ADDR_BOOT_STATUS:   prdata <= {20'd0, boot_err_bist, boot_err_timeout, boot_err_crc, boot_err_magic,
                                                           cpu_hold_rst_o, safe_mode_o, boot_ok, boot_done, boot_state};
                            ADDR_BOOT_ENTRY:    prdata <= hdr_entry;
                            ADDR_BOOT_CRC_CALC: prdata <= boot_crc_final;
                            ADDR_BOOT_FLAGS:    prdata <= hdr_flags;
                            ADDR_RST_CAUSE:     prdata <= {8'd0, bus_tout_cnt, wdt_rst_cnt, 2'd0, wdt_irq_i,
                                                           rst_safe_seen, rst_ext_seen, rst_sw_seen, rst_wdt_seen, rst_por_seen};
                            ADDR_BIST_CTRL:     prdata <= {{{(16-SRAM_ADDR_W){1'b0}}, bist_end_addr_cfg},
                                                           12'd0, bist_stop_on_err, bist_mode_cfg, 1'b0};
                            ADDR_BIST_STATUS:   prdata <= {8'd0, bist_err_cnt, bist_phase,
                                                           bist_fail_r, bist_pass_r, bist_done_r, bist_active_o};
                            ADDR_BIST_FAIL_ADDR: prdata <= {{(32-SRAM_ADDR_W){1'b0}}, bist_fail_addr};
                            ADDR_BIST_FAIL_EXP:  prdata <= bist_fail_exp;
                            ADDR_BIST_FAIL_OBS:  prdata <= bist_fail_obs;
                            ADDR_DFT_CTRL:       prdata <= {16'd0, dft_pattern, dft_obs_sel, dft_obs_en,
                                                            dft_force_cpu_hold, dft_i2c_lb, dft_uart_lb, dft_spi_lb, dft_mode_en};
                            ADDR_DFT_STATUS:         prdata <= {6'd0, safe_mode_o, cpu_hold_rst_o,
                                                                diag_obs_o, dft_pattern, ~dft_pattern};
                            ADDR_AI_TILE_BASE:       prdata <= {{(32-AI_ADDR_WIDTH){1'b0}}, ai_tile_base_r};
                            ADDR_AI_HANDOFF_STAT:    prdata <= {8'd0, 8'd8, ai_sample_ovf_cnt,
                                                                2'd0, ai_sample_ovf_sticky,
                                                                (ai_handoff_level_i >= 4'd8),
                                                                ai_handoff_level_i};
                            ADDR_UART_LOOPBACK_STAT: prdata <= {uart_lb_ferr_cnt, uart_lb_edge_cnt,
                                                                uart_lb_last_byte, uart_lb_byte_cnt,
                                                                uart_lb_byte_valid, uart_lb_activity,
                                                                uart_lb_prev, uart_loopback_o};
                            default:                 prdata <= 32'd0;
                        endcase
                    end
                end
            end else if (!psel) begin
                pslverr <= 1'b0;
            end

            // -----------------------------------------------------------------
            // APB3 Register Writes (honoring pstrb byte lanes)
            // -----------------------------------------------------------------
            if (apb_write && addr_valid) begin
                case (paddr)
                    ADDR_BOOT_CTRL: begin
                        if (pstrb[0]) begin
                            boot_force_safe <= pwdata[1];
                        end
                        if (pstrb[1]) begin
                            boot_spi_div <= pwdata[15:8];
                        end
                        if (pstrb[2]) begin
                            boot_timeout_cfg[7:0] <= pwdata[23:16];
                        end
                        if (pstrb[3]) begin
                            boot_timeout_cfg[15:8] <= pwdata[31:24];
                        end
                    end

                    ADDR_BOOT_STATUS: begin
                        // W1C fault bits [11:8]
                        if (pstrb[1]) begin
                            if (pwdata[8])  boot_err_magic   <= 1'b0;
                            if (pwdata[9])  boot_err_crc     <= 1'b0;
                            if (pwdata[10]) boot_err_timeout <= 1'b0;
                            if (pwdata[11]) boot_err_bist    <= 1'b0;
                        end
                    end

                    ADDR_RST_CAUSE: begin
                        // W1C sticky reset-cause bits [4:0]
                        if (pstrb[0]) begin
                            if (pwdata[0]) rst_por_seen  <= 1'b0;
                            if (pwdata[1]) rst_wdt_seen  <= 1'b0;
                            if (pwdata[2]) rst_sw_seen   <= 1'b0;
                            if (pwdata[3]) rst_ext_seen  <= 1'b0;
                            if (pwdata[4]) rst_safe_seen <= 1'b0;
                        end
                    end

                    ADDR_BIST_CTRL: begin
                        if (!bist_active_o) begin
                            if (pstrb[0]) begin
                                bist_mode_cfg    <= pwdata[2:1];
                                bist_stop_on_err <= pwdata[3];
                            end
                            if (pstrb[2] || pstrb[3]) begin
                                bist_end_addr_cfg <= pwdata[16 +: SRAM_ADDR_W];
                            end
                        end
                    end

                    ADDR_DFT_CTRL: begin
                        if (pstrb[0]) begin
                            dft_mode_en        <= pwdata[0];
                            dft_spi_lb         <= pwdata[1];
                            dft_uart_lb        <= pwdata[2];
                            dft_i2c_lb         <= pwdata[3];
                            dft_force_cpu_hold <= pwdata[4];
                            dft_obs_en         <= pwdata[5];
                            dft_obs_sel        <= pwdata[7:6];
                        end
                        if (pstrb[1]) begin
                            dft_pattern <= pwdata[15:8];
                        end
                    end

                    ADDR_SW_RST_CTRL: begin
                        if ((pstrb == 4'b1111) && (pwdata == SW_RST_KEY)) begin
                            sw_rst_pulse_o <= 1'b1;
                            rst_sw_seen    <= 1'b1;
                        end
                    end

                    ADDR_AI_TILE_BASE: begin
                        for (tb_bit = 0; tb_bit < AI_ADDR_WIDTH; tb_bit = tb_bit + 1) begin
                            if (pstrb[tb_bit >> 3]) begin
                                ai_tile_base_r[tb_bit] <= pwdata[tb_bit];
                            end
                        end
                    end

                    ADDR_AI_HANDOFF_STAT: begin
                        // W1C sticky overflow flag [5], W1P overflow counter clear [7]
                        if (pstrb[0]) begin
                            if (pwdata[5] && !ai_sample_ovf_i) begin
                                ai_sample_ovf_sticky <= 1'b0;
                            end
                            if (pwdata[7]) begin
                                ai_sample_ovf_cnt <= ai_sample_ovf_i ? 8'd1 : 8'd0;
                            end
                        end
                    end

                    ADDR_UART_LOOPBACK_STAT: begin
                        // [15:0]: baud_div config (when non-zero); [31]: W1P clear capture stats
                        if (pstrb[0] && (pwdata[15:0] != 16'd0)) begin
                            uart_lb_baud_div[7:0] <= pwdata[7:0];
                        end
                        if (pstrb[1] && (pwdata[15:0] != 16'd0)) begin
                            uart_lb_baud_div[15:8] <= pwdata[15:8];
                        end
                        if (pstrb[3] && pwdata[31]) begin
                            uart_lb_activity   <= 1'b0;
                            uart_lb_byte_valid <= 1'b0;
                            uart_lb_byte_cnt   <= 4'd0;
                            uart_lb_last_byte  <= 8'd0;
                            uart_lb_edge_cnt   <= 12'd0;
                            uart_lb_ferr_cnt   <= 4'd0;
                        end
                    end

                    default: begin
                        // RO registers ignore writes cleanly
                    end
                endcase
            end

            // -----------------------------------------------------------------
            // Fail-Safe SPI Flash Boot FSM
            // -----------------------------------------------------------------
            if (apb_start_boot) begin
                boot_auto_pending <= 1'b0;
                boot_state        <= BOOT_FLASH_XFER;
                boot_done         <= 1'b0;
                boot_ok           <= 1'b0;
                boot_err_magic    <= 1'b0;
                boot_err_crc      <= 1'b0;
                boot_err_timeout  <= 1'b0;
                boot_err_bist     <= 1'b0;
                boot_crc_accum    <= 32'hFFFF_FFFF;
                boot_timer        <= 16'd0;
                flash_cs_n_o      <= 1'b0;
                flash_sck_o       <= 1'b0;
                flash_byte_idx    <= 5'd0;
                flash_bit_idx     <= 3'd7;
                flash_div_cnt     <= 8'd0;
                flash_rx_shift    <= 7'd0;
                flash_tx_byte     <= 8'h03;
                flash_mosi_o      <= 1'b0; // MSB of 0x03 is 0
            end else begin
                case (boot_state)
                    BOOT_IDLE: begin
                        flash_cs_n_o <= 1'b1;
                        flash_sck_o  <= 1'b0;
                        if (boot_auto_pending && boot_auto_en_i) begin
                            boot_auto_pending <= 1'b0;
                            boot_state        <= BOOT_FLASH_XFER;
                            boot_done         <= 1'b0;
                            boot_ok           <= 1'b0;
                            boot_crc_accum    <= 32'hFFFF_FFFF;
                            boot_timer        <= 16'd0;
                            flash_cs_n_o      <= 1'b0;
                            flash_sck_o       <= 1'b0;
                            flash_byte_idx    <= 5'd0;
                            flash_bit_idx     <= 3'd7;
                            flash_div_cnt     <= 8'd0;
                            flash_rx_shift    <= 7'd0;
                            flash_tx_byte     <= 8'h03;
                            flash_mosi_o      <= 1'b0;
                        end
                    end

                    BOOT_FLASH_XFER: begin
                        if ((boot_timeout_cfg != 16'd0) && (boot_timer >= boot_timeout_cfg)) begin
                            flash_cs_n_o     <= 1'b1;
                            flash_sck_o      <= 1'b0;
                            boot_err_timeout <= 1'b1;
                            boot_done        <= 1'b1;
                            boot_ok          <= 1'b0;
                            rst_safe_seen    <= 1'b1;
                            boot_state       <= BOOT_SAFE_DIAG;
                        end else begin
                            boot_timer <= boot_timer + 16'd1;
                            if (!flash_wait_i) begin
                                if (flash_div_cnt < boot_spi_div) begin
                                    flash_div_cnt <= flash_div_cnt + 8'd1;
                                end else begin
                                    flash_div_cnt <= 8'd0;
                                    if (!flash_sck_o) begin
                                        // Rising edge of SCK: sample MISO
                                        flash_sck_o    <= 1'b1;
                                        flash_rx_shift <= rx_byte_done[6:0];
                                        if (flash_bit_idx == 3'd0) begin
                                            // Completed one byte (indices 0..3 cmd, 4..19 header)
                                            if (flash_byte_idx >= 5'd4 && flash_byte_idx <= 5'd15) begin
                                                boot_crc_accum <= crc32_byte(boot_crc_accum, rx_byte_done);
                                            end
                                            case (flash_byte_idx)
                                                5'd4:  hdr_magic[7:0]     <= rx_byte_done;
                                                5'd5:  hdr_magic[15:8]    <= rx_byte_done;
                                                5'd6:  hdr_magic[23:16]   <= rx_byte_done;
                                                5'd7:  hdr_magic[31:24]   <= rx_byte_done;
                                                5'd8:  hdr_flags[7:0]     <= rx_byte_done;
                                                5'd9:  hdr_flags[15:8]    <= rx_byte_done;
                                                5'd10: hdr_flags[23:16]   <= rx_byte_done;
                                                5'd11: hdr_flags[31:24]   <= rx_byte_done;
                                                5'd12: hdr_entry[7:0]     <= rx_byte_done;
                                                5'd13: hdr_entry[15:8]    <= rx_byte_done;
                                                5'd14: hdr_entry[23:16]   <= rx_byte_done;
                                                5'd15: hdr_entry[31:24]   <= rx_byte_done;
                                                5'd16: hdr_crc_exp[7:0]   <= rx_byte_done;
                                                5'd17: hdr_crc_exp[15:8]  <= rx_byte_done;
                                                5'd18: hdr_crc_exp[23:16] <= rx_byte_done;
                                                5'd19: hdr_crc_exp[31:24] <= rx_byte_done;
                                                default: ;
                                            endcase
                                        end
                                    end else begin
                                        // Falling edge of SCK: shift next MOSI bit or advance byte
                                        flash_sck_o <= 1'b0;
                                        if (flash_bit_idx == 3'd0) begin
                                            if (flash_byte_idx == 5'd19) begin
                                                flash_cs_n_o <= 1'b1;
                                                boot_state   <= BOOT_VERIFY;
                                            end else begin
                                                flash_byte_idx <= flash_byte_idx + 5'd1;
                                                flash_bit_idx  <= 3'd7;
                                                flash_tx_byte  <= 8'h00; // bytes 1..19 transmit 0x00
                                                flash_mosi_o   <= 1'b0;
                                            end
                                        end else begin
                                            flash_bit_idx <= flash_bit_idx - 3'd1;
                                            flash_mosi_o  <= flash_tx_byte[flash_bit_idx - 3'd1];
                                        end
                                    end
                                end
                            end
                        end
                    end

                    BOOT_VERIFY: begin
                        flash_cs_n_o <= 1'b1;
                        flash_sck_o  <= 1'b0;
                        if (hdr_magic != BOOT_MAGIC_EXP) begin
                            boot_err_magic <= 1'b1;
                            boot_done      <= 1'b1;
                            boot_ok        <= 1'b0;
                            rst_safe_seen  <= 1'b1;
                            boot_state     <= BOOT_SAFE_DIAG;
                        end else if (boot_crc_final != hdr_crc_exp) begin
                            boot_err_crc  <= 1'b1;
                            boot_done     <= 1'b1;
                            boot_ok       <= 1'b0;
                            rst_safe_seen <= 1'b1;
                            boot_state    <= BOOT_SAFE_DIAG;
                        end else if (hdr_flags[1]) begin
                            // Header requested boot-time SRAM BIST before releasing CPU
                            boot_bist_req <= 1'b1;
                            boot_state    <= BOOT_WAIT_BIST;
                        end else begin
                            boot_done  <= 1'b1;
                            boot_ok    <= 1'b1;
                            boot_state <= BOOT_OK;
                        end
                    end

                    BOOT_WAIT_BIST: begin
                        if (!boot_bist_req && (bist_state == BIST_DONE)) begin
                            if (bist_pass_r) begin
                                boot_done  <= 1'b1;
                                boot_ok    <= 1'b1;
                                boot_state <= BOOT_OK;
                            end else begin
                                boot_err_bist <= 1'b1;
                                boot_done     <= 1'b1;
                                boot_ok       <= 1'b0;
                                rst_safe_seen <= 1'b1;
                                boot_state    <= BOOT_SAFE_DIAG;
                            end
                        end
                    end

                    BOOT_OK: begin
                        flash_cs_n_o <= 1'b1;
                        flash_sck_o  <= 1'b0;
                    end

                    BOOT_SAFE_DIAG: begin
                        flash_cs_n_o <= 1'b1;
                        flash_sck_o  <= 1'b0;
                        if (apb_release_cpu && !boot_force_safe) begin
                            hdr_flags[0] <= 1'b1;
                            boot_ok      <= 1'b1;
                            boot_state   <= BOOT_OK;
                        end
                    end

                    default: begin
                        boot_state <= BOOT_SAFE_DIAG;
                    end
                endcase
            end

            // -----------------------------------------------------------------
            // March-C- / Checkerboard SRAM BIST Master FSM
            // -----------------------------------------------------------------
            if ((apb_start_bist || boot_bist_req) && !bist_active_o) begin
                bist_phase     <= apb_start_bist ?
                                  ((pwdata[2:1] == 2'd1) ? PH_CHK_W : PH_MC_W0) :
                                  bist_start_phase;
                bist_cur_addr  <= {SRAM_ADDR_W{1'b0}};
                bist_done_r    <= 1'b0;
                bist_pass_r    <= 1'b0;
                bist_fail_r    <= 1'b0;
                bist_err_cnt   <= 16'd0;
                bist_fail_addr <= {SRAM_ADDR_W{1'b0}};
                bist_fail_exp  <= 32'd0;
                bist_fail_obs  <= 32'd0;
                bist_csb_o     <= 1'b1;
                bist_web_o     <= 1'b1;
                bist_wmask_o   <= 4'b1111;
                bist_state     <= BIST_ISSUE;
            end else begin
                case (bist_state)
                    BIST_IDLE, BIST_DONE: begin
                        bist_csb_o   <= 1'b1;
                        bist_web_o   <= 1'b1;
                        bist_wmask_o <= 4'b0000;
                    end

                    BIST_ISSUE: begin
                        bist_addr_o <= bist_cur_addr;
                        if (bist_phase_has_read) begin
                            // Issue synchronous read
                            bist_csb_o   <= 1'b0;
                            bist_web_o   <= 1'b1;
                            bist_wmask_o <= 4'b0000;
                            bist_state   <= BIST_RD_WAIT;
                        end else begin
                            // Write-only phase (w0 or w_chk)
                            bist_csb_o   <= 1'b0;
                            bist_web_o   <= 1'b0;
                            bist_wmask_o <= 4'b1111;
                            bist_din_o   <= bist_wr_word;
                            bist_state   <= BIST_WR_NEXT;
                        end
                    end

                    BIST_RD_WAIT: begin
                        // SRAM registers dout0 on the posedge where csb0=0, web0=1
                        bist_csb_o   <= 1'b1;
                        bist_web_o   <= 1'b1;
                        bist_wmask_o <= 4'b0000;
                        bist_state   <= BIST_RD_CHK;
                    end

                    BIST_RD_CHK: begin
                        if (bist_dout_i != bist_exp_word) begin
                            if (!bist_fail_r) begin
                                bist_fail_addr <= bist_cur_addr;
                                bist_fail_exp  <= bist_exp_word;
                                bist_fail_obs  <= bist_dout_i;
                            end
                            bist_fail_r <= 1'b1;
                            if (bist_err_cnt != 16'hFFFF) begin
                                bist_err_cnt <= bist_err_cnt + 16'd1;
                            end
                            if (bist_stop_on_err) begin
                                bist_csb_o  <= 1'b1;
                                bist_web_o  <= 1'b1;
                                bist_done_r <= 1'b1;
                                bist_pass_r <= 1'b0;
                                bist_state  <= BIST_DONE;
                            end else if (bist_phase_has_write) begin
                                bist_csb_o   <= 1'b0;
                                bist_web_o   <= 1'b0;
                                bist_wmask_o <= 4'b1111;
                                bist_addr_o  <= bist_cur_addr;
                                bist_din_o   <= bist_wr_word;
                                bist_state   <= BIST_WR_NEXT;
                            end else begin
                                bist_state <= BIST_WR_NEXT;
                            end
                        end else if (bist_phase_has_write) begin
                            // Read matched; issue complement write to same address
                            bist_csb_o   <= 1'b0;
                            bist_web_o   <= 1'b0;
                            bist_wmask_o <= 4'b1111;
                            bist_addr_o  <= bist_cur_addr;
                            bist_din_o   <= bist_wr_word;
                            bist_state   <= BIST_WR_NEXT;
                        end else begin
                            // Read-only verify phase matched; advance address/phase
                            bist_csb_o <= 1'b1;
                            bist_web_o <= 1'b1;
                            if (bist_at_phase_end) begin
                                if (bist_phase == bist_last_phase) begin
                                    bist_done_r <= 1'b1;
                                    bist_pass_r <= ~bist_fail_r;
                                    bist_state  <= BIST_DONE;
                                end else begin
                                    bist_phase    <= next_phase_id;
                                    bist_cur_addr <= next_phase_is_down ? bist_end_addr_cfg : {SRAM_ADDR_W{1'b0}};
                                    bist_state    <= BIST_ISSUE;
                                end
                            end else begin
                                bist_cur_addr <= bist_phase_is_down ?
                                                 (bist_cur_addr - {{(SRAM_ADDR_W-1){1'b0}}, 1'b1}) :
                                                 (bist_cur_addr + {{(SRAM_ADDR_W-1){1'b0}}, 1'b1});
                                bist_state <= BIST_ISSUE;
                            end
                        end
                    end

                    BIST_WR_NEXT: begin
                        // Write was sampled on this posedge; advance address/phase
                        bist_csb_o   <= 1'b1;
                        bist_web_o   <= 1'b1;
                        bist_wmask_o <= 4'b0000;
                        if (bist_at_phase_end) begin
                            if (bist_phase == bist_last_phase) begin
                                bist_done_r <= 1'b1;
                                bist_pass_r <= ~bist_fail_r;
                                bist_state  <= BIST_DONE;
                            end else begin
                                bist_phase    <= next_phase_id;
                                bist_cur_addr <= next_phase_is_down ? bist_end_addr_cfg : {SRAM_ADDR_W{1'b0}};
                                bist_state    <= BIST_ISSUE;
                            end
                        end else begin
                            bist_cur_addr <= bist_phase_is_down ?
                                             (bist_cur_addr - {{(SRAM_ADDR_W-1){1'b0}}, 1'b1}) :
                                             (bist_cur_addr + {{(SRAM_ADDR_W-1){1'b0}}, 1'b1});
                            bist_state <= BIST_ISSUE;
                        end
                    end

                    default: begin
                        bist_state <= BIST_IDLE;
                    end
                endcase
            end
        end
    end

endmodule
`default_nettype wire
