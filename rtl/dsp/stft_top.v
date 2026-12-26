`default_nettype none
// =============================================================================
// stft_top.v — BSRAM-Backed 32x32 STFT Front-End (Bit-Exact stft64-corrected-v2)
// =============================================================================
//
// Accumulates 2048 signed INT16 samples -> 32 hops x 64 samples (non-overlapping).
// Per hop:
//   1. Pipelined Hamming window: w[n] = (x[n] * ham[n]) >>> 8 (25-bit product)
//      stored into BSRAM `u_windowed` (64x16) with registered multiplier output
//      to eliminate the BSRAM->DSP->RAMREG critical path.
//   2. 64-point Radix-2 DIT FFT (`u_fft`) using 2 BSRAM banks.
//   3. Streaming Pass-1 alpha-max magnitude directly on `u_fft` bin outputs
//      0..31 into `u_mag_buf` (32x32 BSRAM), completely eliminating the 4096-FF
//      `fft_re`/`fft_im` buffers and their async-reset clearing loop.
//   4. Pass-2 normalization: sh = norm_shift(max_mag), spec = min(127, mag >> sh)
//      stored into `u_spec_buf` (1024x8 BSRAM).
//   5. Valid/ready streaming drain of all 1024 spectrogram bytes (row-major:
//      row = hop 0..31, col = bin 0..31) directly from `u_spec_buf` with full
//      stall-safe backpressure including byte 1023.
//
// Port list & order preserved 100% unchanged for downstream integration.
// =============================================================================
module stft_top (
    input  wire               sys_clk,
    input  wire               rst_n,

    // Sample stream input (INT16)
    input  wire signed [15:0] sample_in,
    input  wire               sample_valid,

    // Spectrogram output (32x32 = 1024 UINT8 bytes, valid/ready handshake)
    output wire [7:0]         spec_out,
    output reg                spec_valid,
    input  wire               spec_ready,

    // External synchronous pROM interfaces (1-cycle latency)
    output wire [5:0]         hamming_rom_addr,
    input  wire [7:0]         hamming_rom_data,
    output wire [4:0]         twiddle_rom_addr,
    input  wire [31:0]        twiddle_rom_data
);

// ── Smallest right shift such that (value >> shift) <= 127 ────────────────────
function [4:0] norm_shift;
    input [31:0] value;
    integer ns;
    begin
        norm_shift = 5'd0;
        for (ns = 0; ns < 25; ns = ns + 1) begin
            if (value > (32'd127 << ns)) begin
                norm_shift = ns[4:0] + 5'd1;
            end
        end
    end
endfunction

// ── Main STFT FSM encoding (0..5 preserved for SVA compatibility) ─────────────
localparam [2:0]
    ST_IDLE    = 3'd0,
    ST_HAMMING = 3'd1,
    ST_FFT     = 3'd2,
    ST_MAG     = 3'd3,
    ST_NEXT    = 3'd4,
    ST_OUTPUT  = 3'd5;

reg [2:0] state;
reg [4:0] hop;

// ── 1. Sample accumulation buffer (2048x16 = 2 BSRAMs) ────────────────────────
reg  [10:0] samp_cnt;
reg         buf_full;
wire        hw_rd_en_w;
wire [10:0] hw_rd_addr_w;
wire [15:0] sample_rd_data_u;
wire signed [15:0] sample_rd_data = $signed(sample_rd_data_u);

sdp_ram #(
    .DATA_W (16),
    .DEPTH  (2048),
    .ADDR_W (11)
) u_sample_buf (
    .clk   (sys_clk),
    .we    (sample_valid),
    .waddr (samp_cnt),
    .wdata (sample_in),
    .re    (hw_rd_en_w),
    .raddr (hw_rd_addr_w),
    .rdata (sample_rd_data_u)
);

always @(posedge sys_clk) begin
    if (!rst_n) begin
        samp_cnt <= 11'd0;
        buf_full <= 1'b0;
    end else begin
        buf_full <= 1'b0;
        if (sample_valid) begin
            if (samp_cnt == 11'd2047) begin
                samp_cnt <= 11'd0;
                buf_full <= 1'b1;
            end else begin
                samp_cnt <= samp_cnt + 11'd1;
            end
        end
    end
end

// ── 2. Pipelined Hamming Window -> `u_windowed` BSRAM (64x16 = 1 BSRAM) ───────
// Stage 0: Drive u_sample_buf & hamming ROM address (hw_cnt = 0..63)
// Stage 1: Capture BSRAM/ROM outputs into FFs (hw_samp_r, hw_coeff_r)
// Stage 2: Multiply 16x9 -> signed [24:0] FF (hw_prod_r)
// Stage 3: Write hw_prod_r[23:8] (exact >>> 8) into u_windowed
reg        hw_started;
reg        hw_rd_active;
reg  [5:0] hw_cnt;
reg        hw_s1_v;
reg        hw_s1_last;
reg  [5:0] hw_s1_idx;
reg        hw_s2_v;
reg        hw_s2_last;
reg  [5:0] hw_s2_idx;
reg        hw_s3_v;
reg        hw_s3_last;
reg  [5:0] hw_s3_idx;
reg        hw_done;

// Datapath regs (no reset)
reg signed [15:0] hw_samp_r;
reg        [7:0]  hw_coeff_r;
reg        [15:0] hw_scaled_r;

wire signed [8:0]  hw_coeff_s = $signed({1'b0, hw_coeff_r});
/* verilator lint_off WIDTHEXPAND */
/* verilator lint_off UNUSEDSIGNAL */
// Full 25-bit signed product; bits [23:8] are exact (product >>> 8) fitting in INT16.
wire signed [24:0] hw_prod_w = hw_samp_r * hw_coeff_s;
/* verilator lint_on UNUSEDSIGNAL */
/* verilator lint_on WIDTHEXPAND */

assign hw_rd_en_w       = (state == ST_HAMMING) && hw_rd_active;
assign hw_rd_addr_w     = {hop, hw_cnt};
assign hamming_rom_addr = hw_cnt;

wire        win_rd_en_w;
wire [5:0]  win_rd_addr_w;
wire [15:0] win_rd_data_u;
wire signed [15:0] win_rd_data = $signed(win_rd_data_u);

sdp_ram #(
    .DATA_W (16),
    .DEPTH  (64),
    .ADDR_W (6)
) u_windowed (
    .clk   (sys_clk),
    .we    (hw_s3_v),
    .waddr (hw_s3_idx),
    .wdata (hw_scaled_r),
    .re    (win_rd_en_w),
    .raddr (win_rd_addr_w),
    .rdata (win_rd_data_u)
);

always @(posedge sys_clk) begin
    if (!rst_n) begin
        hw_started   <= 1'b0;
        hw_rd_active <= 1'b0;
        hw_cnt       <= 6'd0;
        hw_s1_v      <= 1'b0;
        hw_s1_last   <= 1'b0;
        hw_s2_v      <= 1'b0;
        hw_s2_last   <= 1'b0;
        hw_s3_v      <= 1'b0;
        hw_s3_last   <= 1'b0;
        hw_done      <= 1'b0;
    end else begin
        hw_done <= 1'b0;

        if (state != ST_HAMMING) begin
            hw_started   <= 1'b0;
            hw_rd_active <= 1'b0;
            hw_cnt       <= 6'd0;
            hw_s1_v      <= 1'b0;
            hw_s1_last   <= 1'b0;
            hw_s2_v      <= 1'b0;
            hw_s2_last   <= 1'b0;
            hw_s3_v      <= 1'b0;
            hw_s3_last   <= 1'b0;
        end else begin
            if (!hw_started) begin
                hw_started   <= 1'b1;
                hw_rd_active <= 1'b1;
                hw_cnt       <= 6'd0;
            end else if (hw_rd_active) begin
                if (hw_cnt == 6'd63) begin
                    hw_rd_active <= 1'b0;
                end else begin
                    hw_cnt <= hw_cnt + 6'd1;
                end
            end

            // Pipeline valid/last advancement
            hw_s1_v    <= hw_rd_active;
            hw_s1_last <= hw_rd_active && (hw_cnt == 6'd63);
            hw_s2_v    <= hw_s1_v;
            hw_s2_last <= hw_s1_last;
            hw_s3_v    <= hw_s2_v;
            hw_s3_last <= hw_s2_last;

            // hw_s3_v & hw_s3_last writes bin 63 at this posedge; assert hw_done
            // on the same edge so ST_FFT begins on the following cycle.
            if (hw_s3_v && hw_s3_last) begin
                hw_done <= 1'b1;
            end
        end
    end
end

always @(posedge sys_clk) begin
    hw_s1_idx <= hw_cnt;
    hw_s2_idx <= hw_s1_idx;
    hw_s3_idx <= hw_s2_idx;

    if (hw_s1_v) begin
        hw_samp_r  <= sample_rd_data;
        hw_coeff_r <= hamming_rom_data;
    end
    if (hw_s2_v) begin
        hw_scaled_r <= hw_prod_w[23:8];
    end
end

// ── 3. 64-Point FFT Core + Streaming Pass-1 Alpha-Max Magnitude ───────────────
wire signed [31:0] fft_re_serial;
wire signed [31:0] fft_im_serial;
wire               fft_bin_valid_w;
wire               fft_done;
wire [4:0]         fft_twiddle_w;

reg        fft_started;
reg        fft_feed_rd_active;
reg  [5:0] fft_feed_cnt;
reg        fft_feed_valid;
reg        fft_frame_start_r;

assign twiddle_rom_addr = fft_twiddle_w;
assign win_rd_en_w      = (state == ST_FFT) && fft_feed_rd_active;
assign win_rd_addr_w    = fft_feed_cnt;

fft_radix2_64 u_fft (
    .sys_clk          (sys_clk),
    .rst_n            (rst_n),
    .x_in             (win_rd_data),
    .x_valid          (fft_feed_valid),
    .frame_start      (fft_frame_start_r),
    .re_out           (fft_re_serial),
    .im_out           (fft_im_serial),
    .bin_valid        (fft_bin_valid_w),
    .frame_done       (fft_done),
    .twiddle_addr_out (fft_twiddle_w),
    .twiddle_data     (twiddle_rom_data)
);

always @(posedge sys_clk) begin
    if (!rst_n) begin
        fft_started        <= 1'b0;
        fft_feed_rd_active <= 1'b0;
        fft_feed_cnt       <= 6'd0;
        fft_feed_valid     <= 1'b0;
        fft_frame_start_r  <= 1'b0;
    end else begin
        fft_frame_start_r <= 1'b0;
        fft_feed_valid    <= 1'b0;

        if (state != ST_FFT) begin
            fft_started        <= 1'b0;
            fft_feed_rd_active <= 1'b0;
            fft_feed_cnt       <= 6'd0;
        end else if (!fft_started) begin
            fft_started        <= 1'b1;
            fft_frame_start_r  <= 1'b1;
            fft_feed_rd_active <= 1'b1;
            fft_feed_cnt       <= 6'd0;
        end else if (fft_feed_rd_active) begin
            // Read issued on this cycle; win_rd_data valid on next cycle when
            // fft_feed_valid == 1.
            fft_feed_valid <= 1'b1;
            if (fft_feed_cnt == 6'd63) begin
                fft_feed_rd_active <= 1'b0;
            end else begin
                fft_feed_cnt <= fft_feed_cnt + 6'd1;
            end
        end
    end
end

// Streaming Pass-1 alpha-max on FFT output bins 0..31 -> `u_mag_buf` (32x32)
// Bins 32..63 continue streaming out of u_fft for 32 cycles after bin 31, so
// Pass-1 finishes 29 cycles before fft_done arrives!
reg  [5:0] fft_bin_cnt;
reg        mag_p1_v;
reg  [4:0] mag_p1_idx;
reg        mag_p2_v;
reg  [4:0] mag_p2_idx;
reg [31:0] max_mag_r;

// Datapath regs (no reset)
reg [31:0] mag_abs_re_r;
reg [31:0] mag_abs_im_r;
reg [31:0] mag_m_r;

wire [31:0] fft_re_u     = fft_re_serial;
wire [31:0] fft_im_u     = fft_im_serial;
wire [31:0] fft_abs_re_w = fft_re_u[31] ? (~fft_re_u + 32'd1) : fft_re_u;
wire [31:0] fft_abs_im_w = fft_im_u[31] ? (~fft_im_u + 32'd1) : fft_im_u;

wire [31:0] mag_mx_w = (mag_abs_re_r >= mag_abs_im_r) ? mag_abs_re_r : mag_abs_im_r;
/* verilator lint_off UNUSEDSIGNAL */
// Bit 0 is intentionally truncated by >> 1 in alpha-max-beta-min (max + min/2).
wire [31:0] mag_mn_w = (mag_abs_re_r >= mag_abs_im_r) ? mag_abs_im_r : mag_abs_re_r;
/* verilator lint_on UNUSEDSIGNAL */
wire [31:0] mag_m_w  = mag_mx_w + {1'b0, mag_mn_w[31:1]};

wire        mag_rd_en_w;
wire [4:0]  mag_rd_addr_w;
wire [31:0] mag_rd_data_w;

sdp_ram #(
    .DATA_W (32),
    .DEPTH  (32),
    .ADDR_W (5)
) u_mag_buf (
    .clk   (sys_clk),
    .we    (mag_p2_v),
    .waddr (mag_p2_idx),
    .wdata (mag_m_r),
    .re    (mag_rd_en_w),
    .raddr (mag_rd_addr_w),
    .rdata (mag_rd_data_w)
);

always @(posedge sys_clk) begin
    if (!rst_n) begin
        fft_bin_cnt <= 6'd0;
        mag_p1_v    <= 1'b0;
        mag_p2_v    <= 1'b0;
        max_mag_r   <= 32'd0;
    end else begin
        if (state == ST_HAMMING) begin
            // Clear accumulator before each hop's FFT begins
            fft_bin_cnt <= 6'd0;
            mag_p1_v    <= 1'b0;
            mag_p2_v    <= 1'b0;
            max_mag_r   <= 32'd0;
        end else if (state == ST_FFT) begin
            if (fft_bin_valid_w) begin
                mag_p1_v    <= ~fft_bin_cnt[5];
                fft_bin_cnt <= fft_bin_cnt + 6'd1;
            end else begin
                mag_p1_v <= 1'b0;
            end

            mag_p2_v <= mag_p1_v;

            if (mag_p2_v && (mag_m_r > max_mag_r)) begin
                max_mag_r <= mag_m_r;
            end
        end else begin
            mag_p1_v <= 1'b0;
            mag_p2_v <= 1'b0;
        end
    end
end

always @(posedge sys_clk) begin
    if (fft_bin_valid_w && !fft_bin_cnt[5]) begin
        mag_abs_re_r <= fft_abs_re_w;
        mag_abs_im_r <= fft_abs_im_w;
        mag_p1_idx   <= fft_bin_cnt[4:0];
    end
    if (mag_p1_v) begin
        mag_m_r    <= mag_m_w;
        mag_p2_idx <= mag_p1_idx;
    end
end

// ── 4. Pass-2 Normalization (ST_MAG) -> `u_spec_buf` BSRAM (1024x8 = 1 BSRAM) ─
reg       mag_started;
reg       mag_rd_active;
reg [4:0] mag_cnt;
reg       mag_s1_v;
reg       mag_s1_last;
reg [4:0] mag_s1_idx;
reg       spec_wr_en_r;
reg       spec_wr_last_r;
reg [9:0] spec_wr_addr_r;
reg [7:0] spec_wr_data_r;
reg [4:0] sh_r;
reg       mag_done;

wire [31:0] norm_shifted_w = mag_rd_data_w >> sh_r;
wire [7:0]  norm_clamped_w = (norm_shifted_w > 32'd127) ? 8'd127 : norm_shifted_w[7:0];

assign mag_rd_en_w   = (state == ST_MAG) && mag_rd_active;
assign mag_rd_addr_w = mag_cnt;

always @(posedge sys_clk) begin
    if (!rst_n) begin
        mag_started    <= 1'b0;
        mag_rd_active  <= 1'b0;
        mag_cnt        <= 5'd0;
        mag_s1_v       <= 1'b0;
        mag_s1_last    <= 1'b0;
        spec_wr_en_r   <= 1'b0;
        spec_wr_last_r <= 1'b0;
        mag_done       <= 1'b0;
    end else begin
        mag_done <= 1'b0;

        if (state != ST_MAG) begin
            mag_started    <= 1'b0;
            mag_rd_active  <= 1'b0;
            mag_cnt        <= 5'd0;
            mag_s1_v       <= 1'b0;
            mag_s1_last    <= 1'b0;
            spec_wr_en_r   <= 1'b0;
            spec_wr_last_r <= 1'b0;
        end else begin
            if (!mag_started) begin
                // Cycle 0 of ST_MAG: compute norm_shift into sh_r, start Pass-2 read
                mag_started   <= 1'b1;
                mag_rd_active <= 1'b1;
                mag_cnt       <= 5'd0;
            end else if (mag_rd_active) begin
                if (mag_cnt == 5'd31) begin
                    mag_rd_active <= 1'b0;
                end else begin
                    mag_cnt <= mag_cnt + 5'd1;
                end
            end

            mag_s1_v       <= mag_rd_active;
            mag_s1_last    <= mag_rd_active && (mag_cnt == 5'd31);
            spec_wr_en_r   <= mag_s1_v;
            spec_wr_last_r <= mag_s1_last;

            if (spec_wr_en_r && spec_wr_last_r) begin
                mag_done <= 1'b1;
            end
        end
    end
end

always @(posedge sys_clk) begin
    if (state == ST_MAG && !mag_started) begin
        sh_r <= norm_shift(max_mag_r);
    end
    mag_s1_idx <= mag_cnt;
    if (mag_s1_v) begin
        spec_wr_addr_r <= {hop, mag_s1_idx};
        spec_wr_data_r <= norm_clamped_w;
    end
end

// ── 5. Spectrogram Buffer (1024x8 BSRAM) & Valid/Ready Drain ──────────────────
reg [9:0] out_cnt;
reg       out_last_pending;

wire spec_ram_re_w = (state == ST_OUTPUT) && (
    (!spec_valid && !out_last_pending) ||
    (spec_valid && spec_ready && !out_last_pending)
);
wire [9:0] spec_ram_raddr_w = (!spec_valid && !out_last_pending) ? 10'd0 : out_cnt;

sdp_ram #(
    .DATA_W (8),
    .DEPTH  (1024),
    .ADDR_W (10)
) u_spec_buf (
    .clk   (sys_clk),
    .we    (spec_wr_en_r),
    .waddr (spec_wr_addr_r),
    .wdata (spec_wr_data_r),
    .re    (spec_ram_re_w),
    .raddr (spec_ram_raddr_w),
    .rdata (spec_out)
);

// ── Main STFT FSM ─────────────────────────────────────────────────────────────
always @(posedge sys_clk) begin
    if (!rst_n) begin
        state            <= ST_IDLE;
        hop              <= 5'd0;
        spec_valid       <= 1'b0;
        out_cnt          <= 10'd0;
        out_last_pending <= 1'b0;
    end else begin
        case (state)
            ST_IDLE: begin
                spec_valid       <= 1'b0;
                out_last_pending <= 1'b0;
                if (buf_full) begin
                    hop   <= 5'd0;
                    state <= ST_HAMMING;
                end
            end

            ST_HAMMING: begin
                if (hw_done) state <= ST_FFT;
            end

            ST_FFT: begin
                if (fft_done) state <= ST_MAG;
            end

            ST_MAG: begin
                if (mag_done) state <= ST_NEXT;
            end

            ST_NEXT: begin
                if (hop == 5'd31) begin
                    state            <= ST_OUTPUT;
                    out_cnt          <= 10'd0;
                    out_last_pending <= 1'b0;
                    spec_valid       <= 1'b0;
                end else begin
                    hop   <= hop + 5'd1;
                    state <= ST_HAMMING;
                end
            end

            ST_OUTPUT: begin
                if (!spec_valid && !out_last_pending) begin
                    // Prime byte 0 into u_spec_buf output register
                    spec_valid <= 1'b1;
                    out_cnt    <= 10'd1;
                end else if (spec_valid && !spec_ready) begin
                    // Hold spec_valid and spec_out (u_spec_buf re == 0)
                    spec_valid <= 1'b1;
                end else if (out_last_pending) begin
                    // Final byte 1023 was accepted on this clock edge
                    spec_valid       <= 1'b0;
                    out_last_pending <= 1'b0;
                    out_cnt          <= 10'd0;
                    state            <= ST_IDLE;
                end else begin
                    // Current byte accepted; u_spec_buf latches byte out_cnt
                    spec_valid <= 1'b1;
                    if (out_cnt == 10'd1023) begin
                        out_last_pending <= 1'b1;
                        out_cnt          <= 10'd0;
                    end else begin
                        out_cnt <= out_cnt + 10'd1;
                    end
                end
            end

            default: begin
                state            <= ST_IDLE;
                hop              <= 5'd0;
                spec_valid       <= 1'b0;
                out_cnt          <= 10'd0;
                out_last_pending <= 1'b0;
            end
        endcase
    end
end

endmodule
`default_nettype wire
