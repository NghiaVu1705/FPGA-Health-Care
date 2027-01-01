`timescale 1ns/1ps
`default_nettype none
// spi_tft_waveform -- deterministic SYNTHETIC test-pattern pixel source.
//
// This is a test pattern, not a medical waveform and not data from any
// dataset/ROM/model. For a win_w x win_h raster (row-major from (0,0)) it
// emits RGB565 pixels computed only from the pixel coordinates:
//   * white border
//   * red diagonal (x == y)
//   * green centre row (y == win_h/2)
//   * grey ramp repeating every 32 columns on even 8x8 checker tiles
//   * dark blue-grey (0x0841) on odd 8x8 checker tiles
// The pattern is a pure function of (x, y, win_w, win_h) so cocotb can
// predict every transmitted byte exactly. No framebuffer RAM is used.
//
// Handshake mirrors spi_tft_ctrl: pix_valid/pix_ready, one pixel accepted
// per clk edge where both are high. `start` is a one-cycle pulse sampled
// in IDLE; win_w/win_h are latched at that moment (zero disables start).
module spi_tft_waveform (
    input  wire        clk,
    input  wire        rst,
    input  wire        start,
    input  wire [15:0] win_w,
    input  wire [15:0] win_h,
    output wire        pix_valid,
    input  wire        pix_ready,
    output wire [15:0] pix_data,
    output wire        busy,
    output wire        done,
    output wire [15:0] x_pos,
    output wire [15:0] y_pos
);
    localparam W_IDLE = 1'b0;
    localparam W_RUN  = 1'b1;

    reg        state;
    reg [15:0] lat_w;
    reg [15:0] lat_h;
    reg [15:0] x_cnt;
    reg [15:0] y_cnt;
    reg        done_r;

    reg [15:0] pat;
    always @* begin
        if ((x_cnt == 16'd0) || (y_cnt == 16'd0) ||
            (x_cnt == (lat_w - 16'd1)) || (y_cnt == (lat_h - 16'd1))) begin
            pat = 16'hFFFF;                                  // white border
        end else if (x_cnt == y_cnt) begin
            pat = 16'hF800;                                  // red diagonal
        end else if (y_cnt == (lat_h >> 1)) begin
            pat = 16'h07E0;                                  // green centre row
        end else if ((((x_cnt >> 3) ^ (y_cnt >> 3)) & 16'd1) == 16'd0) begin
            pat = 16'd0;                                     // grey ramp tile
            pat[15:11] = x_cnt[4:0];
            pat[10:5]  = {1'b0, x_cnt[4:0]};
            pat[4:0]   = x_cnt[4:0];
        end else begin
            pat = 16'h0841;                                  // dark odd tile
        end
    end

    assign pix_valid = (state == W_RUN);
    assign pix_data  = pat;
    assign busy      = (state == W_RUN);
    assign done      = done_r;
    assign x_pos     = x_cnt;
    assign y_pos     = y_cnt;

    always @(posedge clk or posedge rst) begin
        if (rst) begin
            state  <= W_IDLE;
            lat_w  <= 16'd0;
            lat_h  <= 16'd0;
            x_cnt  <= 16'd0;
            y_cnt  <= 16'd0;
            done_r <= 1'b0;
        end else begin
            done_r <= 1'b0;
            case (state)
                W_IDLE: begin
                    if (start && (win_w != 16'd0) && (win_h != 16'd0)) begin
                        lat_w <= win_w;
                        lat_h <= win_h;
                        x_cnt <= 16'd0;
                        y_cnt <= 16'd0;
                        state <= W_RUN;
                    end
                end

                default: begin  // W_RUN
                    if (pix_ready) begin
                        if ((x_cnt == (lat_w - 16'd1)) &&
                            (y_cnt == (lat_h - 16'd1))) begin
                            x_cnt  <= 16'd0;
                            y_cnt  <= 16'd0;
                            done_r <= 1'b1;
                            state  <= W_IDLE;
                        end else if (x_cnt == (lat_w - 16'd1)) begin
                            x_cnt <= 16'd0;
                            y_cnt <= y_cnt + 16'd1;
                        end else begin
                            x_cnt <= x_cnt + 16'd1;
                        end
                    end
                end
            endcase
        end
    end
endmodule

`default_nettype wire
