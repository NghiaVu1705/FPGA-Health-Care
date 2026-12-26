`default_nettype none
// =============================================================================
// stft_top.v — BSRAM-Backed Dual-Tap STFT + Live Signal-Quality Front-End
// =============================================================================
//
// Accumulates 2048 signed INT16 samples -> 32 hops x 64 samples (non-overlapping):
//   - Tap 1 (Raw-1D waveform branch): Exposes a 1-cycle synchronous read port
//     (`raw_rd_en`, `raw_rd_addr[10:0]` -> `raw_rd_data signed [15:0]`) directly
//     onto `u_sample_buf` (2048x16 = 2 BSRAMs, 0 additional sample BSRAMs).
//   - Tap 2 (32x32 UINT8 AC-Sqrt + Col-0 Hop Log2-Gain Spectrogram):
//       1. Pipelined Hamming window `(x[n] * ham[n]) >>> 8` -> `u_windowed`.
//       2. 64-point Radix-2 DIT FFT (`u_fft`).
//       3. Streaming Pass-1 alpha-max-beta-min magnitude on bins 0..31 into
//          `u_mag_buf`, tracking AC-only peak `max_ac = max_{k=1..31} mag[k]`
//          (excluding DC bin `k = 0`).
//       4. Pass-2 AC normalization + 128-entry integer `SQRT_LUT` on `k = 1..31`
//          (`spec[h,k] = SQRT_LUT[min(127, mag[k] >> sh_ac)]`) and hop log2-gain
//          `spec[h,0] = min(127, msb_pos(max_ac) * 5)` in column 0.
//       5. Stall-safe valid/ready streaming drain of all 1024 spectrogram bytes.
//   - Live Signal-Quality & Clipping Accumulators (latched per 2048-sample frame):
//       * `raw_mav_counts[15:0]`  = `(sum_{n=0..2047} abs_sat(sample_in[n])) >> 11`
//       * `adc_rail_count[11:0]`  = `count_{n=0..2047} (sample_in <= -2047 || >= 2046)`
//       * `spec_ac_mean_q4[15:0]` = `(sum_{h=0..31, k=1..31} spec[h,k]) >> 6`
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
    input  wire [31:0]        twiddle_rom_data,

    // Tap 1: Raw 2048xINT16 waveform 1-cycle sync read port (active outside ST_HAMMING)
    input  wire               raw_rd_en,
    input  wire [10:0]        raw_rd_addr,
    output wire signed [15:0] raw_rd_data,

    // Per-frame live OOD / signal-quality metrics
    output reg  [15:0]        raw_mav_counts,
    output reg  [15:0]        spec_ac_mean_q4,
    output reg  [11:0]        adc_rail_count
);

// ── Smallest right shift `s` in 0..25 such that `(value >> s) <= 127` ─────────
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

// ── Highest set bit index + 1 of `max_ac[24:0]` (`0..25`, saturating at 25) ──
function [4:0] calc_msb_pos;
    input [31:0] value;
    integer b;
    begin
        calc_msb_pos = 5'd0;
        for (b = 0; b < 24; b = b + 1) begin
            if (value[b]) begin
                calc_msb_pos = b[4:0] + 5'd1;
            end
        end
        if (|value[31:24]) begin
            calc_msb_pos = 5'd25;
        end
    end
endfunction

// ── Exact 128-entry integer sqrt LUT: `floor(sqrt(v * 127) + 0.5)` ───────────
function [6:0] sqrt_lut7;
    input [6:0] v;
    begin
        case (v)
            7'd0:   sqrt_lut7 = 7'd0;   7'd1:   sqrt_lut7 = 7'd11;  7'd2:   sqrt_lut7 = 7'd16;  7'd3:   sqrt_lut7 = 7'd20;
            7'd4:   sqrt_lut7 = 7'd23;  7'd5:   sqrt_lut7 = 7'd25;  7'd6:   sqrt_lut7 = 7'd28;  7'd7:   sqrt_lut7 = 7'd30;
            7'd8:   sqrt_lut7 = 7'd32;  7'd9:   sqrt_lut7 = 7'd34;  7'd10:  sqrt_lut7 = 7'd36;  7'd11:  sqrt_lut7 = 7'd37;
            7'd12:  sqrt_lut7 = 7'd39;  7'd13:  sqrt_lut7 = 7'd41;  7'd14:  sqrt_lut7 = 7'd42;  7'd15:  sqrt_lut7 = 7'd44;
            7'd16:  sqrt_lut7 = 7'd45;  7'd17:  sqrt_lut7 = 7'd46;  7'd18:  sqrt_lut7 = 7'd48;  7'd19:  sqrt_lut7 = 7'd49;
            7'd20:  sqrt_lut7 = 7'd50;  7'd21:  sqrt_lut7 = 7'd52;  7'd22:  sqrt_lut7 = 7'd53;  7'd23:  sqrt_lut7 = 7'd54;
            7'd24:  sqrt_lut7 = 7'd55;  7'd25:  sqrt_lut7 = 7'd56;  7'd26:  sqrt_lut7 = 7'd57;  7'd27:  sqrt_lut7 = 7'd59;
            7'd28:  sqrt_lut7 = 7'd60;  7'd29:  sqrt_lut7 = 7'd61;  7'd30:  sqrt_lut7 = 7'd62;  7'd31:  sqrt_lut7 = 7'd63;
            7'd32:  sqrt_lut7 = 7'd64;  7'd33:  sqrt_lut7 = 7'd65;  7'd34:  sqrt_lut7 = 7'd66;  7'd35:  sqrt_lut7 = 7'd67;
            7'd36:  sqrt_lut7 = 7'd68;  7'd37:  sqrt_lut7 = 7'd69;  7'd38:  sqrt_lut7 = 7'd69;  7'd39:  sqrt_lut7 = 7'd70;
            7'd40:  sqrt_lut7 = 7'd71;  7'd41:  sqrt_lut7 = 7'd72;  7'd42:  sqrt_lut7 = 7'd73;  7'd43:  sqrt_lut7 = 7'd74;
            7'd44:  sqrt_lut7 = 7'd75;  7'd45:  sqrt_lut7 = 7'd76;  7'd46:  sqrt_lut7 = 7'd76;  7'd47:  sqrt_lut7 = 7'd77;
            7'd48:  sqrt_lut7 = 7'd78;  7'd49:  sqrt_lut7 = 7'd79;  7'd50:  sqrt_lut7 = 7'd80;  7'd51:  sqrt_lut7 = 7'd80;
            7'd52:  sqrt_lut7 = 7'd81;  7'd53:  sqrt_lut7 = 7'd82;  7'd54:  sqrt_lut7 = 7'd83;  7'd55:  sqrt_lut7 = 7'd84;
            7'd56:  sqrt_lut7 = 7'd84;  7'd57:  sqrt_lut7 = 7'd85;  7'd58:  sqrt_lut7 = 7'd86;  7'd59:  sqrt_lut7 = 7'd87;
            7'd60:  sqrt_lut7 = 7'd87;  7'd61:  sqrt_lut7 = 7'd88;  7'd62:  sqrt_lut7 = 7'd89;  7'd63:  sqrt_lut7 = 7'd89;
            7'd64:  sqrt_lut7 = 7'd90;  7'd65:  sqrt_lut7 = 7'd91;  7'd66:  sqrt_lut7 = 7'd92;  7'd67:  sqrt_lut7 = 7'd92;
            7'd68:  sqrt_lut7 = 7'd93;  7'd69:  sqrt_lut7 = 7'd94;  7'd70:  sqrt_lut7 = 7'd94;  7'd71:  sqrt_lut7 = 7'd95;
            7'd72:  sqrt_lut7 = 7'd96;  7'd73:  sqrt_lut7 = 7'd96;  7'd74:  sqrt_lut7 = 7'd97;  7'd75:  sqrt_lut7 = 7'd98;
            7'd76:  sqrt_lut7 = 7'd98;  7'd77:  sqrt_lut7 = 7'd99;  7'd78:  sqrt_lut7 = 7'd100; 7'd79:  sqrt_lut7 = 7'd100;
            7'd80:  sqrt_lut7 = 7'd101; 7'd81:  sqrt_lut7 = 7'd101; 7'd82:  sqrt_lut7 = 7'd102; 7'd83:  sqrt_lut7 = 7'd103;
            7'd84:  sqrt_lut7 = 7'd103; 7'd85:  sqrt_lut7 = 7'd104; 7'd86:  sqrt_lut7 = 7'd105; 7'd87:  sqrt_lut7 = 7'd105;
            7'd88:  sqrt_lut7 = 7'd106; 7'd89:  sqrt_lut7 = 7'd106; 7'd90:  sqrt_lut7 = 7'd107; 7'd91:  sqrt_lut7 = 7'd108;
            7'd92:  sqrt_lut7 = 7'd108; 7'd93:  sqrt_lut7 = 7'd109; 7'd94:  sqrt_lut7 = 7'd109; 7'd95:  sqrt_lut7 = 7'd110;
            7'd96:  sqrt_lut7 = 7'd110; 7'd97:  sqrt_lut7 = 7'd111; 7'd98:  sqrt_lut7 = 7'd112; 7'd99:  sqrt_lut7 = 7'd112;
            7'd100: sqrt_lut7 = 7'd113; 7'd101: sqrt_lut7 = 7'd113; 7'd102: sqrt_lut7 = 7'd114; 7'd103: sqrt_lut7 = 7'd114;
            7'd104: sqrt_lut7 = 7'd115; 7'd105: sqrt_lut7 = 7'd115; 7'd106: sqrt_lut7 = 7'd116; 7'd107: sqrt_lut7 = 7'd117;
            7'd108: sqrt_lut7 = 7'd117; 7'd109: sqrt_lut7 = 7'd118; 7'd110: sqrt_lut7 = 7'd118; 7'd111: sqrt_lut7 = 7'd119;
            7'd112: sqrt_lut7 = 7'd119; 7'd113: sqrt_lut7 = 7'd120; 7'd114: sqrt_lut7 = 7'd120; 7'd115: sqrt_lut7 = 7'd121;
            7'd116: sqrt_lut7 = 7'd121; 7'd117: sqrt_lut7 = 7'd122; 7'd118: sqrt_lut7 = 7'd122; 7'd119: sqrt_lut7 = 7'd123;
            7'd120: sqrt_lut7 = 7'd123; 7'd121: sqrt_lut7 = 7'd124; 7'd122: sqrt_lut7 = 7'd124; 7'd123: sqrt_lut7 = 7'd125;
            7'd124: sqrt_lut7 = 7'd125; 7'd125: sqrt_lut7 = 7'd126; 7'd126: sqrt_lut7 = 7'd126; 7'd127: sqrt_lut7 = 7'd127;
        endcase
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

// ── 1. Sample accumulation buffer (2048x16 = 2 BSRAMs) & Raw-1D Read Port ─────
reg  [10:0] samp_cnt;
reg         buf_full;
reg  [26:0] raw_abs_acc;
reg  [11:0] rail_cnt_acc;

reg         hw_rd_active;
reg  [5:0]  hw_cnt;

wire        samp_buf_re_w    = (state == ST_HAMMING) ? hw_rd_active : raw_rd_en;
wire [10:0] samp_buf_raddr_w = (state == ST_HAMMING) ? {hop, hw_cnt} : raw_rd_addr;
wire [15:0] sample_rd_data_u;
wire signed [15:0] sample_rd_data = $signed(sample_rd_data_u);

assign raw_rd_data = sample_rd_data;

sdp_ram #(
    .DATA_W (16),
    .DEPTH  (2048),
    .ADDR_W (11)
) u_sample_buf (
    .clk   (sys_clk),
    .we    (sample_valid),
    .waddr (samp_cnt),
    .wdata (sample_in),
    .re    (samp_buf_re_w),
    .raddr (samp_buf_raddr_w),
    .rdata (sample_rd_data_u)
);

wire [15:0] sample_in_u   = sample_in;
wire [15:0] sample_abs_w  = (sample_in_u == 16'h8000) ? 16'd32767 :
                            (sample_in_u[15] ? (~sample_in_u + 16'd1) : sample_in_u);
wire        sample_rail_w = (sample_in <= -16'sd2047) || (sample_in >= 16'sd2046);

/* verilator lint_off UNUSEDSIGNAL */
wire [26:0] next_abs_acc_w  = (samp_cnt == 11'd0) ? {11'd0, sample_abs_w} :
                                                    (raw_abs_acc + {11'd0, sample_abs_w});
/* verilator lint_on UNUSEDSIGNAL */
wire [11:0] next_rail_acc_w = (samp_cnt == 11'd0) ? {11'd0, sample_rail_w} :
                                                    (rail_cnt_acc + {11'd0, sample_rail_w});

always @(posedge sys_clk) begin
    if (!rst_n) begin
        samp_cnt       <= 11'd0;
        buf_full       <= 1'b0;
        raw_abs_acc    <= 27'd0;
        rail_cnt_acc   <= 12'd0;
        raw_mav_counts <= 16'd0;
        adc_rail_count <= 12'd0;
    end else begin
        buf_full <= 1'b0;
        if (sample_valid) begin
            raw_abs_acc  <= next_abs_acc_w;
            rail_cnt_acc <= next_rail_acc_w;
            if (samp_cnt == 11'd2047) begin
                samp_cnt       <= 11'd0;
                buf_full       <= 1'b1;
                raw_mav_counts <= next_abs_acc_w[26:11];
                adc_rail_count <= next_rail_acc_w;
            end else begin
                samp_cnt <= samp_cnt + 11'd1;
            end
        end
    end
end

// ── 2. Pipelined Hamming Window -> `u_windowed` BSRAM (64x16 = 1 BSRAM) ───────
reg        hw_started;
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
wire signed [24:0] hw_prod_w = hw_samp_r * hw_coeff_s;
/* verilator lint_on UNUSEDSIGNAL */
/* verilator lint_on WIDTHEXPAND */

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

            hw_s1_v    <= hw_rd_active;
            hw_s1_last <= hw_rd_active && (hw_cnt == 6'd63);
            hw_s2_v    <= hw_s1_v;
            hw_s2_last <= hw_s1_last;
            hw_s3_v    <= hw_s2_v;
            hw_s3_last <= hw_s2_last;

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
// `max_mag_r` tracks AC-only peak `max_{k=1..31} mag[k]` (ignoring DC `k = 0`).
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

            if (mag_p2_v && (mag_p2_idx != 5'd0) && (mag_m_r > max_mag_r)) begin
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

// ── 4. Pass-2 AC-Sqrt + Col-0 Log2-Gain Normalization (ST_MAG) -> `u_spec_buf`
reg        mag_started;
reg        mag_rd_active;
reg  [4:0] mag_cnt;
reg        mag_s1_v;
reg        mag_s1_last;
reg  [4:0] mag_s1_idx;
reg        mag_s2_v;
reg        mag_s2_last;
reg  [4:0] mag_s2_idx;
reg  [6:0] mag_v_r;
reg        spec_wr_en_r;
reg        spec_wr_last_r;
reg  [9:0] spec_wr_addr_r;
reg  [7:0] spec_wr_data_r;
reg  [4:0] sh_r;
reg  [7:0] col0_gain_r;
reg [16:0] frame_ac_sum;
reg        mag_done;

wire [4:0]  msb_pos_w      = calc_msb_pos(max_mag_r);
wire [7:0]  msb_times5_w   = {1'b0, msb_pos_w, 2'b00} + {3'b000, msb_pos_w};
wire [7:0]  col0_gain_w    = (msb_times5_w > 8'd127) ? 8'd127 : msb_times5_w;

wire [31:0] norm_shifted_w = mag_rd_data_w >> sh_r;
wire [6:0]  norm_clamped_w = (norm_shifted_w > 32'd127) ? 7'd127 : norm_shifted_w[6:0];
wire [7:0]  spec_pix_w     = (mag_s2_idx == 5'd0) ? col0_gain_r : {1'b0, sqrt_lut7(mag_v_r)};
/* verilator lint_off UNUSEDSIGNAL */
wire [16:0] next_ac_sum_w  = frame_ac_sum + {9'd0, spec_wr_data_r};
/* verilator lint_on UNUSEDSIGNAL */

assign mag_rd_en_w   = (state == ST_MAG) && mag_rd_active;
assign mag_rd_addr_w = mag_cnt;

always @(posedge sys_clk) begin
    if (!rst_n) begin
        mag_started     <= 1'b0;
        mag_rd_active   <= 1'b0;
        mag_cnt         <= 5'd0;
        mag_s1_v        <= 1'b0;
        mag_s1_last     <= 1'b0;
        mag_s2_v        <= 1'b0;
        mag_s2_last     <= 1'b0;
        spec_wr_en_r    <= 1'b0;
        spec_wr_last_r  <= 1'b0;
        frame_ac_sum    <= 17'd0;
        spec_ac_mean_q4 <= 16'd0;
        mag_done        <= 1'b0;
    end else begin
        mag_done <= 1'b0;

        if ((state == ST_IDLE) && buf_full) begin
            frame_ac_sum <= 17'd0;
        end else if (spec_wr_en_r && (spec_wr_addr_r[4:0] != 5'd0)) begin
            frame_ac_sum <= next_ac_sum_w;
            if ((hop == 5'd31) && spec_wr_last_r) begin
                spec_ac_mean_q4 <= {5'd0, next_ac_sum_w[16:6]};
            end
        end

        if (state != ST_MAG) begin
            mag_started    <= 1'b0;
            mag_rd_active  <= 1'b0;
            mag_cnt        <= 5'd0;
            mag_s1_v       <= 1'b0;
            mag_s1_last    <= 1'b0;
            mag_s2_v       <= 1'b0;
            mag_s2_last    <= 1'b0;
            spec_wr_en_r   <= 1'b0;
            spec_wr_last_r <= 1'b0;
        end else begin
            if (!mag_started) begin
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
            mag_s2_v       <= mag_s1_v;
            mag_s2_last    <= mag_s1_last;
            spec_wr_en_r   <= mag_s2_v;
            spec_wr_last_r <= mag_s2_last;

            if (spec_wr_en_r && spec_wr_last_r) begin
                mag_done <= 1'b1;
            end
        end
    end
end

always @(posedge sys_clk) begin
    if (state == ST_MAG && !mag_started) begin
        sh_r        <= norm_shift(max_mag_r);
        col0_gain_r <= col0_gain_w;
    end
    mag_s1_idx <= mag_cnt;
    if (mag_s1_v) begin
        mag_s2_idx <= mag_s1_idx;
        mag_v_r    <= norm_clamped_w;
    end
    if (mag_s2_v) begin
        spec_wr_addr_r <= {hop, mag_s2_idx};
        spec_wr_data_r <= spec_pix_w;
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
                    spec_valid <= 1'b1;
                    out_cnt    <= 10'd1;
                end else if (spec_valid && !spec_ready) begin
                    spec_valid <= 1'b1;
                end else if (out_last_pending) begin
                    spec_valid       <= 1'b0;
                    out_last_pending <= 1'b0;
                    out_cnt          <= 10'd0;
                    state            <= ST_IDLE;
                end else begin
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
