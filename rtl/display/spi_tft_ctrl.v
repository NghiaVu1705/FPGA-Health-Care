// SPDX-FileCopyrightText: 2026 Vu Hieu Nghia
// SPDX-License-Identifier: MIT
`timescale 1ns/1ps
`default_nettype none
// spi_tft_ctrl -- independent 4-line SPI TFT (ST7789V) reference controller.
//
// Scope: standalone reference path only. This module is NOT wired into any
// top level, does not touch the HDMI/VGA path, and knows nothing about AI
// inference, weights, datasets or medical interpretation. It streams
// RGB565 pixels into a rectangular controller window.
//
// Command set is the ST7789V MIPI-DCS subset over 4-line SPI (DC pin):
//   SLPOUT  0x11  sleep out (120 ms class wait, scaled by parameter)
//   MADCTL  0x36  = 0x00 (portrait scan, RGB order, no mirroring)
//   COLMOD  0x3A  = 0x55 (16-bit/pixel, RGB565)
//   PORCTRL 0xB2  = 0x0C, 0x0C, 0x00, 0x33, 0x33
//                    (normal FP/BP; idle FP/BP = 3/3; partial FP/BP = 3/3,
//                     values cross-checked against the Linux
//                     panel-sitronix-st7789v driver, which documents the
//                     PORCTRL field layout from the ST7789V datasheet)
//   CASET   0x2A  full-width column window at init
//   RASET   0x2B  full-height row window at init
//   DISPON  0x29  display on
// Panel-specific analogue tuning (gate/VCOM/gamma/power trim) is
// deliberately omitted: those values are panel-board specific and must be
// supplied per panel before any physical use.
//
// SPI: mode 0 (CPOL=0, CPHA=0), MSB first. SCK frequency is
// clk / (2*SPI_DIV_SAFE), where SPI_DIV_SAFE clamps SPI_DIV to >= 1
// (SPI_DIV=0 would otherwise never produce an SCK edge). MOSI changes
// while SCK is low; the slave samples on the rising edge. CS is held
// across a whole command+parameters burst and across the RAMWR pixel
// stream (deasserted between bursts).
//
// Parameters TFT_WIDTH/TFT_HEIGHT must satisfy 1 <= dim <= 65535
// (LAST_COL/LAST_ROW are 16-bit; out-of-range values are clamped).
// A window is accepted only when x0 <= x1 <= TFT_WIDTH-1 and
// y0 <= y1 <= TFT_HEIGHT-1; with those bounds win_w/win_h <= 65535,
// so win_w*win_h always fits in 32 bits and cannot overflow to zero.
//
// Reset: `rst` is active high. Assertion is asynchronous (the two-flop
// release synchroniser is asynchronously cleared); deassertion is
// synchronised to `clk`. The FSM then pulses tft_rst_n low for
// RESET_ASSERT_CYCLES and waits RESET_RELEASE_CYCLES before SLPOUT.
// Cycle-count parameters must be scaled to the real clk frequency
// (e.g. SLPOUT_WAIT_CYCLES = 12_000_000 gives 120 ms at 100 MHz).
//
// Flow control / sampling priority:
//   * win_valid/win_ready latches an inclusive window (x0..x1, y0..y1)
//     only inside the panel (see bounds above); an out-of-range window
//     is refused (win_ready stays low, the FSM stays in IDLE and no SPI
//     byte is emitted).
//   * After CASET/RASET/RAMWR the module accepts exactly
//     (x1-x0+1)*(y1-y0+1) pixels on pix_valid/pix_ready (RGB565, high byte
//     first) and pulses frame_done when the last pixel byte completes.
//   * sample_req is a *local coordination* input only (it is not connected
//     to any acquisition/AI path here). When asserted, no new pixel is
//     accepted and an in-flight pixel always finishes its two bytes first
//     (pause granularity is one pixel, never mid-byte). sample_grant and
//     pix_pause report the granted pause; the pause ends when sample_req
//     drops. While sample_req is high in IDLE the window port is blocked.
module spi_tft_ctrl #(
    parameter integer SPI_DIV              = 4,
    parameter integer RESET_ASSERT_CYCLES  = 1000,
    parameter integer RESET_RELEASE_CYCLES = 1000,
    parameter integer SLPOUT_WAIT_CYCLES   = 12000000,
    parameter integer TFT_WIDTH            = 240,
    parameter integer TFT_HEIGHT           = 320
) (
    input  wire        clk,
    input  wire        rst,
    // Physical TFT pins (4-line SPI + reset).
    output reg         tft_rst_n,
    output reg         cs_n,
    output reg         dc,
    output reg         sck,
    output reg         mosi,
    // Status / handshake to the local producer of pixels.
    output wire        busy,
    output wire        ready,
    output wire        init_done,
    output wire        frame_done,
    input  wire        win_valid,
    output wire        win_ready,
    input  wire [15:0] win_x0,
    input  wire [15:0] win_x1,
    input  wire [15:0] win_y0,
    input  wire [15:0] win_y1,
    input  wire        pix_valid,
    output wire        pix_ready,
    input  wire [15:0] pix_rgb565,
    // Local sampling-priority coordination (see header).
    input  wire        sample_req,
    output wire        sample_grant,
    output wire        pix_pause
);
    // ---------------------------------------------------------------
    // Reset release synchroniser: async assert, sync deassert.
    // ---------------------------------------------------------------
    reg [1:0] rst_pipe;
    /* verilator lint_off SYNCASYNCNET */
    always @(posedge clk or posedge rst) begin
        if (rst)
            rst_pipe <= 2'b00;
        else
            rst_pipe <= {rst_pipe[0], 1'b1};
    end
    /* verilator lint_on SYNCASYNCNET */
    wire rst_sync_n = rst_pipe[1];

    localparam integer SPI_DIV_SAFE = (SPI_DIV < 1) ? 1 : SPI_DIV;
    localparam integer TFT_W_SAFE = (TFT_WIDTH < 1) ? 1 :
                                    ((TFT_WIDTH > 65535) ? 65535 : TFT_WIDTH);
    localparam integer TFT_H_SAFE = (TFT_HEIGHT < 1) ? 1 :
                                    ((TFT_HEIGHT > 65535) ? 65535 : TFT_HEIGHT);
    /* verilator lint_off WIDTHTRUNC */
    localparam [15:0] LAST_COL = TFT_W_SAFE - 1;
    localparam [15:0] LAST_ROW = TFT_H_SAFE - 1;
    /* verilator lint_on WIDTHTRUNC */

    // ---------------------------------------------------------------
    // SPI byte engine (one byte per tx_start/tx_done handshake).
    // ---------------------------------------------------------------
    reg        engine_busy;
    reg        tx_done;
    reg [31:0] phase_cnt;
    reg [2:0]  bit_idx;
    reg [7:0]  shift_reg;
    reg        keep_cs;

    // Requests from the command FSM (registered pulses).
    reg        tx_start;
    reg [7:0]  tx_byte;
    reg        tx_dc;
    reg        tx_keep_cs;

    always @(posedge clk or negedge rst_sync_n) begin
        if (!rst_sync_n) begin
            engine_busy <= 1'b0;
            tx_done     <= 1'b0;
            phase_cnt   <= 32'd0;
            bit_idx     <= 3'd0;
            shift_reg   <= 8'd0;
            keep_cs     <= 1'b0;
            cs_n        <= 1'b1;
            dc          <= 1'b0;
            sck         <= 1'b0;
            mosi        <= 1'b0;
        end else begin
            tx_done <= 1'b0;
            if (!engine_busy) begin
                sck <= 1'b0;
                if (tx_start) begin
                    engine_busy <= 1'b1;
                    cs_n        <= 1'b0;
                    dc          <= tx_dc;
                    mosi        <= tx_byte[7];
                    shift_reg   <= tx_byte;
                    keep_cs     <= tx_keep_cs;
                    bit_idx     <= 3'd7;
                    phase_cnt   <= 32'd0;
                end else begin
                    cs_n <= keep_cs ? 1'b0 : 1'b1;
                end
            end else if (phase_cnt < SPI_DIV_SAFE - 1) begin
                phase_cnt <= phase_cnt + 32'd1;
            end else if (phase_cnt == SPI_DIV_SAFE - 1) begin
                phase_cnt <= phase_cnt + 32'd1;
                sck         <= 1'b1;  // rising edge: slave samples MOSI
            end else if (phase_cnt < (2 * SPI_DIV_SAFE - 1)) begin
                phase_cnt <= phase_cnt + 32'd1;
            end else begin
                phase_cnt <= 32'd0;
                sck         <= 1'b0;  // falling edge: MOSI may change
                if (bit_idx == 3'd0) begin
                    engine_busy <= 1'b0;
                    tx_done     <= 1'b1;
                    cs_n        <= keep_cs ? 1'b0 : 1'b1;
                end else begin
                    bit_idx <= bit_idx - 3'd1;
                    mosi    <= shift_reg[bit_idx - 3'd1];
                end
            end
        end
    end

    // ---------------------------------------------------------------
    // Command sequences (init and window) as step tables.
    // ---------------------------------------------------------------
    localparam SEQ_INIT = 1'b0;
    localparam SEQ_WIN  = 1'b1;

    function [7:0] init_cmd;
        input [2:0] step;
        begin
            case (step)
                3'd0:    init_cmd = 8'h11;  // SLPOUT
                3'd1:    init_cmd = 8'h36;  // MADCTL
                3'd2:    init_cmd = 8'h3A;  // COLMOD
                3'd3:    init_cmd = 8'hB2;  // PORCTRL
                3'd4:    init_cmd = 8'h2A;  // CASET (full width)
                3'd5:    init_cmd = 8'h2B;  // RASET (full height)
                default: init_cmd = 8'h29;  // DISPON
            endcase
        end
    endfunction

    function [2:0] init_nparams;
        input [2:0] step;
        begin
            case (step)
                3'd0:    init_nparams = 3'd0;  // SLPOUT
                3'd1:    init_nparams = 3'd1;  // MADCTL
                3'd2:    init_nparams = 3'd1;  // COLMOD
                3'd3:    init_nparams = 3'd5;  // PORCTRL
                3'd4:    init_nparams = 3'd4;  // CASET
                3'd5:    init_nparams = 3'd4;  // RASET
                default: init_nparams = 3'd0;  // DISPON
            endcase
        end
    endfunction

    function [7:0] init_param;
        input [2:0] step;
        input [2:0] idx;
        begin
            case (step)
                3'd1:    init_param = 8'h00;                       // MADCTL = 0x00
                3'd2:    init_param = 8'h55;                       // COLMOD = RGB565
                3'd3: begin                                        // PORCTRL
                    case (idx)
                        3'd0:    init_param = 8'h0C;
                        3'd1:    init_param = 8'h0C;
                        3'd2:    init_param = 8'h00;
                        3'd3:    init_param = 8'h33;  // idle FP/BP = 3/3
                        default: init_param = 8'h33;  // partial FP/BP = 3/3
                    endcase
                end
                3'd4: begin                                        // CASET
                    case (idx)
                        3'd0:    init_param = 8'h00;
                        3'd1:    init_param = 8'h00;
                        3'd2:    init_param = LAST_COL[15:8];
                        default: init_param = LAST_COL[7:0];
                    endcase
                end
                3'd5: begin                                        // RASET
                    case (idx)
                        3'd0:    init_param = 8'h00;
                        3'd1:    init_param = 8'h00;
                        3'd2:    init_param = LAST_ROW[15:8];
                        default: init_param = LAST_ROW[7:0];
                    endcase
                end
                default: init_param = 8'h00;
            endcase
        end
    endfunction

    function [7:0] win_cmd;
        input [2:0] step;
        begin
            case (step)
                3'd0:    win_cmd = 8'h2A;  // CASET
                3'd1:    win_cmd = 8'h2B;  // RASET
                default: win_cmd = 8'h2C;  // RAMWR
            endcase
        end
    endfunction

    function [2:0] win_nparams;
        input [2:0] step;
        begin
            case (step)
                3'd0:    win_nparams = 3'd4;
                3'd1:    win_nparams = 3'd4;
                default: win_nparams = 3'd0;
            endcase
        end
    endfunction

    reg [15:0] lat_x0;
    reg [15:0] lat_x1;
    reg [15:0] lat_y0;
    reg [15:0] lat_y1;

    function [7:0] win_param;
        input [2:0] step;
        input [2:0] idx;
        begin
            case (step)
                3'd0: begin  // CASET: x0_hi, x0_lo, x1_hi, x1_lo
                    case (idx)
                        3'd0:    win_param = lat_x0[15:8];
                        3'd1:    win_param = lat_x0[7:0];
                        3'd2:    win_param = lat_x1[15:8];
                        default: win_param = lat_x1[7:0];
                    endcase
                end
                default: begin  // RASET: y0_hi, y0_lo, y1_hi, y1_lo
                    case (idx)
                        3'd0:    win_param = lat_y0[15:8];
                        3'd1:    win_param = lat_y0[7:0];
                        3'd2:    win_param = lat_y1[15:8];
                        default: win_param = lat_y1[7:0];
                    endcase
                end
            endcase
        end
    endfunction

    // ---------------------------------------------------------------
    // Command / pixel FSM.
    // ---------------------------------------------------------------
    localparam [3:0]
        S_RST_LOW    = 4'd0,
        S_RST_HIGH   = 4'd1,
        S_SEND_CMD   = 4'd2,
        S_WAIT_CMD   = 4'd3,
        S_SEND_PARAM = 4'd4,
        S_WAIT_PARAM = 4'd5,
        S_STEP_WAIT  = 4'd6,
        S_IDLE       = 4'd7,
        S_PIX_WAIT   = 4'd8,
        S_PIX_HI     = 4'd9,
        S_PIX_LO     = 4'd10,
        S_PAUSE      = 4'd11;

    reg [3:0]  state;
    reg        seq_kind;
    reg [2:0]  seq_step;
    reg [2:0]  seq_idx;
    reg [31:0] wait_cnt;
    reg        init_done_r;
    reg        frame_done_r;
    reg        sample_paused;
    reg [31:0] total_pixels;
    reg [31:0] pixels_sent;
    reg [7:0]  pix_lo;

    wire [7:0] cur_cmd   = (seq_kind == SEQ_INIT) ? init_cmd(seq_step)
                                                 : win_cmd(seq_step);
    wire [2:0] cur_n     = (seq_kind == SEQ_INIT) ? init_nparams(seq_step)
                                                 : win_nparams(seq_step);
    wire [7:0] cur_param = (seq_kind == SEQ_INIT) ? init_param(seq_step, seq_idx)
                                                 : win_param(seq_step, seq_idx);
    wire window_in_range = (win_x0 <= win_x1) && (win_y0 <= win_y1) &&
                           (win_x1 <= LAST_COL) && (win_y1 <= LAST_ROW);
    wire [15:0] win_w    = (win_x1 - win_x0) + 16'd1;
    wire [15:0] win_h    = (win_y1 - win_y0) + 16'd1;

    assign busy         = (state != S_IDLE);
    assign ready        = (state == S_IDLE) && !sample_req;
    assign init_done    = init_done_r;
    assign frame_done   = frame_done_r;
    assign win_ready    = (state == S_IDLE) && window_in_range && !sample_req;
    assign pix_ready    = (state == S_PIX_WAIT) && !sample_req;
    assign sample_grant = sample_paused;
    assign pix_pause    = sample_paused;

    always @(posedge clk or negedge rst_sync_n) begin
        if (!rst_sync_n) begin
            state        <= S_RST_LOW;
            seq_kind     <= SEQ_INIT;
            seq_step     <= 3'd0;
            seq_idx      <= 3'd0;
            wait_cnt     <= 32'd0;
            init_done_r  <= 1'b0;
            frame_done_r <= 1'b0;
            sample_paused <= 1'b0;
            total_pixels <= 32'd0;
            pixels_sent  <= 32'd0;
            pix_lo       <= 8'd0;
            lat_x0       <= 16'd0;
            lat_x1       <= 16'd0;
            lat_y0       <= 16'd0;
            lat_y1       <= 16'd0;
            tft_rst_n    <= 1'b0;
            tx_start     <= 1'b0;
            tx_byte      <= 8'd0;
            tx_dc        <= 1'b0;
            tx_keep_cs   <= 1'b0;
        end else begin
            tx_start     <= 1'b0;
            frame_done_r <= 1'b0;
            case (state)
                S_RST_LOW: begin
                    tft_rst_n <= 1'b0;
                    if (wait_cnt >= RESET_ASSERT_CYCLES - 1) begin
                        wait_cnt  <= 32'd0;
                        tft_rst_n <= 1'b1;
                        state     <= S_RST_HIGH;
                    end else begin
                        wait_cnt <= wait_cnt + 32'd1;
                    end
                end

                S_RST_HIGH: begin
                    tft_rst_n <= 1'b1;
                    if (wait_cnt >= RESET_RELEASE_CYCLES - 1) begin
                        wait_cnt <= 32'd0;
                        seq_kind <= SEQ_INIT;
                        seq_step <= 3'd0;
                        seq_idx  <= 3'd0;
                        state    <= S_SEND_CMD;
                    end else begin
                        wait_cnt <= wait_cnt + 32'd1;
                    end
                end

                S_SEND_CMD: begin
                    tx_byte    <= cur_cmd;
                    tx_dc      <= 1'b0;
                    tx_keep_cs <= (cur_n != 3'd0) ||
                                  ((seq_kind == SEQ_WIN) && (seq_step == 3'd2));
                    tx_start   <= 1'b1;
                    state      <= S_WAIT_CMD;
                end

                S_WAIT_CMD: begin
                    if (tx_done) begin
                        if (cur_n != 3'd0) begin
                            seq_idx <= 3'd0;
                            state   <= S_SEND_PARAM;
                        end else if ((seq_kind == SEQ_INIT) && (seq_step == 3'd0)) begin
                            // SLPOUT finished: long settle wait before MADCTL.
                            wait_cnt <= 32'd0;
                            state    <= S_STEP_WAIT;
                        end else if ((seq_kind == SEQ_INIT) && (seq_step == 3'd6)) begin
                            init_done_r <= 1'b1;  // DISPON sent
                            state       <= S_IDLE;
                        end else if ((seq_kind == SEQ_WIN) && (seq_step == 3'd2)) begin
                            pixels_sent <= 32'd0;  // RAMWR sent: stream pixels
                            state       <= S_PIX_WAIT;
                        end else begin
                            seq_step <= seq_step + 3'd1;
                            state    <= S_SEND_CMD;
                        end
                    end
                end

                S_SEND_PARAM: begin
                    tx_byte    <= cur_param;
                    tx_dc      <= 1'b1;
                    tx_keep_cs <= (seq_idx != (cur_n - 3'd1));
                    tx_start   <= 1'b1;
                    state      <= S_WAIT_PARAM;
                end

                S_WAIT_PARAM: begin
                    if (tx_done) begin
                        if (seq_idx == (cur_n - 3'd1)) begin
                            if ((seq_kind == SEQ_INIT) && (seq_step == 3'd6)) begin
                                init_done_r <= 1'b1;
                                state       <= S_IDLE;
                            end else begin
                                seq_step <= seq_step + 3'd1;
                                seq_idx  <= 3'd0;
                                state    <= S_SEND_CMD;
                            end
                        end else begin
                            seq_idx <= seq_idx + 3'd1;
                            state   <= S_SEND_PARAM;
                        end
                    end
                end

                S_STEP_WAIT: begin
                    if (wait_cnt >= SLPOUT_WAIT_CYCLES - 1) begin
                        wait_cnt <= 32'd0;
                        seq_step <= seq_step + 3'd1;
                        state    <= S_SEND_CMD;
                    end else begin
                        wait_cnt <= wait_cnt + 32'd1;
                    end
                end

                S_IDLE: begin
                    sample_paused <= sample_req;
                    if (win_valid && win_ready) begin
                        lat_x0       <= win_x0;
                        lat_x1       <= win_x1;
                        lat_y0       <= win_y0;
                        lat_y1       <= win_y1;
                        total_pixels <= {16'd0, win_w} * {16'd0, win_h};
                        seq_kind     <= SEQ_WIN;
                        seq_step     <= 3'd0;
                        seq_idx      <= 3'd0;
                        state        <= S_SEND_CMD;
                    end
                end

                S_PIX_WAIT: begin
                    if (sample_req) begin
                        sample_paused <= 1'b1;
                        state         <= S_PAUSE;
                    end else if (pix_valid) begin
                        // pix_ready is combinationally high in this state
                        // when sample_req is low, so this is a handshake.
                        pix_lo     <= pix_rgb565[7:0];
                        tx_byte    <= pix_rgb565[15:8];
                        tx_dc      <= 1'b1;
                        tx_keep_cs <= 1'b1;
                        tx_start   <= 1'b1;
                        state      <= S_PIX_HI;
                    end
                end

                S_PIX_HI: begin
                    if (tx_done) begin
                        tx_byte    <= pix_lo;
                        tx_dc      <= 1'b1;
                        tx_keep_cs <= !((pixels_sent + 32'd1) >= total_pixels);
                        tx_start   <= 1'b1;
                        state      <= S_PIX_LO;
                    end
                end

                S_PIX_LO: begin
                    if (tx_done) begin
                        if ((pixels_sent + 32'd1) >= total_pixels) begin
                            pixels_sent  <= pixels_sent + 32'd1;
                            frame_done_r <= 1'b1;
                            state        <= S_IDLE;
                        end else if (sample_req) begin
                            // Pause only at a pixel boundary (never
                            // mid-byte); CS stays low, SCK stays idle.
                            pixels_sent   <= pixels_sent + 32'd1;
                            sample_paused <= 1'b1;
                            state         <= S_PAUSE;
                        end else begin
                            pixels_sent <= pixels_sent + 32'd1;
                            state       <= S_PIX_WAIT;
                        end
                    end
                end

                S_PAUSE: begin
                    sample_paused <= 1'b1;
                    if (!sample_req) begin
                        sample_paused <= 1'b0;
                        state         <= S_PIX_WAIT;
                    end
                end

                default: begin
                    state <= S_IDLE;
                end
            endcase
        end
    end
endmodule

`default_nettype wire
