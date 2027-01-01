// spi_tft_waveform_bfm -- cocotb harness (test-only glue, not a board top).
//
// Instantiates the synthesizable spi_tft_ctrl + spi_tft_waveform pair and
// exposes both pixel sources:
//   * pix_src_ext=1: cocotb drives ext_pix_valid/ext_pix_data directly
//     (used to check exact pixel bytes, backpressure and sample pause).
//   * pix_src_ext=0: the synthetic spi_tft_waveform pattern feeds the
//     controller (used to check the deterministic test pattern end to end).
// start_req pulses the window latch in the controller; wf_start_req
// pulses the waveform generator. Window end coordinates are derived as
// x0+win_w-1 / y0+win_h-1 in 17 bits and saturated to 0xFFFF on overflow
// (never wrapped), so an oversized request is refused by the controller
// panel bounds check instead of aliasing to a small valid window.
// Callers should still keep win_x0+win_w-1 <= 65535. Timing parameters
// default to simulation-fast values and are overridden from
// spi_tft_ctrl.mk.
`timescale 1ns/1ps
`default_nettype none
module spi_tft_waveform_bfm #(
    parameter integer SPI_DIV              = 2,
    parameter integer RESET_ASSERT_CYCLES  = 3,
    parameter integer RESET_RELEASE_CYCLES = 3,
    parameter integer SLPOUT_WAIT_CYCLES   = 8
) (
    input  wire        clk,
    input  wire        rst,
    output wire        cs_n,
    output wire        dc,
    output wire        sck,
    output wire        mosi,
    output wire        tft_rst_n,
    output wire        init_done,
    output wire        busy,
    output wire        ready,
    output wire        frame_done,
    input  wire        sample_req,
    output wire        sample_grant,
    output wire        pix_pause,
    // Window request (latched by start_req pulse).
    input  wire        start_req,
    input  wire [15:0] win_x0,
    input  wire [15:0] win_y0,
    input  wire [15:0] win_w,
    input  wire [15:0] win_h,
    // Waveform generator trigger.
    input  wire        wf_start_req,
    output wire        wf_busy,
    output wire        wf_done,
    output wire [15:0] wf_x,
    output wire [15:0] wf_y,
    // External pixel source mux.
    input  wire        pix_src_ext,
    input  wire        ext_pix_valid,
    input  wire [15:0] ext_pix_data,
    output wire        pix_ready
);
    reg        win_valid_r;
    reg [15:0] lat_win_x0;
    reg [15:0] lat_win_y0;
    reg [15:0] lat_win_w;
    reg [15:0] lat_win_h;
    reg        wf_start_r;
    reg [15:0] lat_wf_w;
    reg [15:0] lat_wf_h;

    wire [16:0] win_x1_wide = ({1'b0, lat_win_x0} + {1'b0, lat_win_w}) - 17'd1;
    wire [16:0] win_y1_wide = ({1'b0, lat_win_y0} + {1'b0, lat_win_h}) - 17'd1;
    wire [15:0] win_x1 = win_x1_wide[16] ? 16'hFFFF : win_x1_wide[15:0];
    wire [15:0] win_y1 = win_y1_wide[16] ? 16'hFFFF : win_y1_wide[15:0];

    wire ctrl_win_ready;
    wire ctrl_pix_ready;
    wire ctrl_pix_valid;
    wire [15:0] ctrl_pix_data;
    wire wf_pix_valid;
    wire [15:0] wf_pix_data;
    wire wf_pix_ready;

    assign ctrl_pix_valid = pix_src_ext ? ext_pix_valid : wf_pix_valid;
    assign ctrl_pix_data  = pix_src_ext ? ext_pix_data : wf_pix_data;
    assign wf_pix_ready   = ctrl_pix_ready && !pix_src_ext;
    assign pix_ready      = ctrl_pix_ready;

    always @(posedge clk or posedge rst) begin
        if (rst) begin
            win_valid_r <= 1'b0;
            lat_win_x0  <= 16'd0;
            lat_win_y0  <= 16'd0;
            lat_win_w   <= 16'd0;
            lat_win_h   <= 16'd0;
            wf_start_r  <= 1'b0;
            lat_wf_w    <= 16'd0;
            lat_wf_h    <= 16'd0;
        end else begin
            wf_start_r <= 1'b0;
            if (wf_start_req) begin
                wf_start_r <= 1'b1;
                lat_wf_w   <= win_w;
                lat_wf_h   <= win_h;
            end
            if (start_req && (!win_valid_r || ctrl_win_ready)) begin
                win_valid_r <= 1'b1;
                lat_win_x0  <= win_x0;
                lat_win_y0  <= win_y0;
                lat_win_w   <= win_w;
                lat_win_h   <= win_h;
            end else if (win_valid_r && ctrl_win_ready) begin
                win_valid_r <= 1'b0;
            end
        end
    end

    spi_tft_ctrl #(
        .SPI_DIV              (SPI_DIV),
        .RESET_ASSERT_CYCLES  (RESET_ASSERT_CYCLES),
        .RESET_RELEASE_CYCLES (RESET_RELEASE_CYCLES),
        .SLPOUT_WAIT_CYCLES   (SLPOUT_WAIT_CYCLES)
    ) u_ctrl (
        .clk          (clk),
        .rst          (rst),
        .tft_rst_n    (tft_rst_n),
        .cs_n         (cs_n),
        .dc           (dc),
        .sck          (sck),
        .mosi         (mosi),
        .busy         (busy),
        .ready        (ready),
        .init_done    (init_done),
        .frame_done   (frame_done),
        .win_valid    (win_valid_r),
        .win_ready    (ctrl_win_ready),
        .win_x0       (lat_win_x0),
        .win_x1       (win_x1),
        .win_y0       (lat_win_y0),
        .win_y1       (win_y1),
        .pix_valid    (ctrl_pix_valid),
        .pix_ready    (ctrl_pix_ready),
        .pix_rgb565   (ctrl_pix_data),
        .sample_req   (sample_req),
        .sample_grant (sample_grant),
        .pix_pause    (pix_pause)
    );

    spi_tft_waveform u_wave (
        .clk       (clk),
        .rst       (rst),
        .start     (wf_start_r),
        .win_w     (lat_wf_w),
        .win_h     (lat_wf_h),
        .pix_valid (wf_pix_valid),
        .pix_ready (wf_pix_ready),
        .pix_data  (wf_pix_data),
        .busy      (wf_busy),
        .done      (wf_done),
        .x_pos     (wf_x),
        .y_pos     (wf_y)
    );
endmodule

`default_nettype wire
