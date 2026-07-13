// stft_top.v ↔ stft_top.py
// Pipeline STFT: tích lũy 2048 mẫu → 32 hop × 64 mẫu
// Mỗi hop: cửa sổ Hamming → FFT 64 điểm → độ lớn → 32 bin UINT8
// Đầu ra: spectrogram 32×32 UINT8 (hàng=thời gian, cột=tần số)
//
// Bắt tay (handshake):
//   Đầu vào:  sample_in (INT16) + sample_valid (1 xung mỗi mẫu @ fs)
//   Đầu ra: spec_out (32×32 = 1024 byte, một byte mỗi chu kỳ)
//           spec_valid phát xung trong 1024 chu kỳ khi spectrogram sẵn sàng
//           spec_ready từ cnn_top — backpressure (chặn ngược)
module stft_top (
    input  sys_clk,
    input  rst_n,

    // Đầu vào mẫu (từ FIFO serial_comm)
    input  signed [15:0] sample_in,
    input                sample_valid,

    // Đầu ra spectrogram (tới cnn_top)
    output reg [7:0]  spec_out,
    output reg        spec_valid,
    input             spec_ready,

    // Giao diện pROM (kết nối tới các thực thể gowin_ip trong module cha)
    output [5:0]  hamming_rom_addr,
    input  [7:0]  hamming_rom_data,
    output [4:0]  twiddle_rom_addr,
    input  [31:0] twiddle_rom_data
);

function [4:0] norm_shift;
    input [31:0] value;
    integer ns;
    begin
        // Shift nhỏ nhất sao cho value>>shift <=127. Bản cũ so với 2^n nên
        // thường dịch thừa một bit, làm mất một nửa dynamic range.
        norm_shift = 5'd0;
        for (ns = 0; ns < 25; ns = ns + 1)
            if (value > (32'd127 << ns))
                norm_shift = ns[4:0] + 5'd1;
    end
endfunction

// ── Bộ đệm tích lũy mẫu (2048 INT16) ──────────────────────────────────────────
// syn_ramstyle buộc bộ tổng hợp Gowin suy luận thành BSRAM (2048×16 = 32K bit = 2 khối).
// Không có thuộc tính này, GowinSynthesis ánh xạ mảng lớn thành flip-flop → lỗi định tuyến.
(* syn_ramstyle = "block_ram" *) reg signed [15:0] sample_buf [0:2047];
reg [10:0] samp_cnt;        // 0..2047
reg        buf_full;

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        samp_cnt <= 0; buf_full <= 0;
    end else begin
        buf_full <= 0;
        if (sample_valid) begin
            sample_buf[samp_cnt] <= sample_in;
            if (samp_cnt == 2047) begin
                samp_cnt <= 0;
                buf_full <= 1;
            end else begin
                samp_cnt <= samp_cnt + 1'b1;
            end
        end
    end
end

// ── Bộ đệm spectrogram (32×32 UINT8) ─────────────────────────────────────────
(* syn_ramstyle = "block_ram" *) reg [7:0]  spec_buf [0:1023];

// ── FSM của STFT ──────────────────────────────────────────────────────────────
localparam [2:0]
    ST_IDLE    = 3'd0,
    ST_HAMMING = 3'd1,   // áp cửa sổ Hamming lên hop 64 mẫu hiện tại
    ST_FFT     = 3'd2,   // chạy FFT
    ST_MAG     = 3'd3,   // tính độ lớn
    ST_NEXT    = 3'd4,   // tăng bộ đếm hop
    ST_OUTPUT  = 3'd5;   // truyền ra 1024 byte tới cnn_top

reg [2:0] state;
reg [4:0] hop;           // 0..31 (32 hop)
reg [5:0] idx;           // chỉ số mẫu trong hop 0..63

// ── Các mẫu đã áp cửa sổ Hamming (64 INT16) ──────────────────────────────────
reg signed [15:0] windowed [0:63];

// ── Đầu ra FFT (Re/Im INT32 cho 64 bin) ──────────────────────────────────────
(* syn_ramstyle = "block_ram" *) reg signed [31:0] fft_re [0:63];
(* syn_ramstyle = "block_ram" *) reg signed [31:0] fft_im [0:63];

wire signed [31:0] fft_re_serial;
wire signed [31:0] fft_im_serial;
wire               fft_bin_valid_w;
wire               fft_done;
wire [4:0]         fft_twiddle_w;
reg [5:0]          fft_feed_cnt;
reg                fft_feed_valid;
reg                fft_frame_start_r;
reg                fft_started;
reg signed [15:0]  fft_x_mux;
reg [5:0]          fft_bin_cnt;
integer            ci_fft;

// ── Đầu ra độ lớn (UINT8 cho bin 0..31) ──────────────────────────────────────
// Giữ độ lớn đầy đủ tới SAU bước chuẩn hóa. Cắt còn 8 bit trước chuẩn hóa làm
// phổ cuộn modulo 256 ở biên độ lớn và phá hủy quan hệ năng lượng giữa các bin.
reg [31:0] mag [0:31];
reg        fft_done_d;  // trễ 1 chu kỳ: căn fft_done với state==ST_MAG

// ── Bộ đếm đầu ra ─────────────────────────────────────────────────────────────
reg [9:0] out_cnt;
reg       out_last_pending;  // byte 1023 đã nạp ra spec_out, đang chờ consumer nhận

// ── Khởi tạo module con ───────────────────────────────────────────────────────
// hamming_window, fft_radix2_64, magnitude_calc được điều khiển tuần tự
// bởi FSM STFT bên dưới.

// ── Hamming nội tuyến (đơn giản: một phép nhân mỗi chu kỳ) ────────────────────
reg [6:0] hw_cnt;
reg       hw_done;
reg       hw_running;
reg [10:0] sample_rd_addr;
reg signed [15:0] sample_rd_data;

assign hamming_rom_addr = hw_cnt[5:0];
wire [5:0] hw_cnt_next = hw_cnt[5:0] + 1'b1;
wire [5:0] hw_cnt_prev = hw_cnt[5:0] - 1'b1;
// Ép tích sang 25 bit trước khi dịch. Nếu để biểu thức tự suy diễn trong ngữ
// cảnh đích 16 bit, Verilog có thể cắt tích trước >>>8 và gây wrap modulo 2^16.
wire signed [24:0] hw_product_w =
    $signed(sample_rd_data) * $signed({1'b0, hamming_rom_data});
wire signed [24:0] hw_scaled_w = hw_product_w >>> 8;

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        hw_cnt <= 0; hw_done <= 0; hw_running <= 0;
        sample_rd_addr <= 11'd0;
        sample_rd_data <= 16'sd0;
    end else begin
        hw_done <= 0;
        if (state == ST_HAMMING && !hw_running) begin
            hw_running <= 1; hw_cnt <= 0;
            sample_rd_addr <= {hop, 6'd0};
        end else if (hw_running) begin
            if (hw_cnt < 7'd63)
                sample_rd_addr <= {hop, hw_cnt_next};
            sample_rd_data <= sample_buf[sample_rd_addr];

            // Độ trễ RAM/ROM 1 chu kỳ: áp dụng ở chu kỳ sau địa chỉ
            if (hw_cnt > 0) begin
                windowed[hw_cnt_prev] <= hw_scaled_w[15:0];
            end
            if (hw_cnt == 7'd64) begin
                hw_running <= 0;
                hw_done    <= 1;
            end else begin
                hw_cnt <= hw_cnt + 1'b1;
            end
        end
    end
end

// ── Lõi FFT ──────────────────────────────────────────────────────────────────
reg fft_running;

assign twiddle_rom_addr = fft_twiddle_w;

always @(*) begin
    fft_x_mux = windowed[fft_feed_cnt];
end

fft_radix2_64 u_fft (
    .sys_clk          (sys_clk),
    .rst_n            (rst_n),
    .x_in             (fft_x_mux),
    .x_valid          (fft_feed_valid),
    .frame_start      (fft_frame_start_r),
    .re_out           (fft_re_serial),
    .im_out           (fft_im_serial),
    .bin_valid        (fft_bin_valid_w),
    .frame_done       (fft_done),
    .twiddle_addr_out (fft_twiddle_w),
    .twiddle_data     (twiddle_rom_data)
);

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        fft_running <= 1'b0;
        fft_started <= 1'b0;
        fft_feed_cnt <= 6'd0;
        fft_feed_valid <= 1'b0;
        fft_frame_start_r <= 1'b0;
    end else begin
        fft_feed_valid    <= 1'b0;
        fft_frame_start_r <= 1'b0;

        if (state != ST_FFT) begin
            fft_running <= 1'b0;
            fft_started <= 1'b0;
            fft_feed_cnt <= 6'd0;
        end else if (!fft_started) begin
            fft_started       <= 1'b1;
            fft_running       <= 1'b1;
            fft_feed_cnt      <= 6'd0;
            fft_frame_start_r <= 1'b1;
        end else if (fft_running) begin
            fft_feed_valid <= 1'b1;
            // Chu kỳ đầu sau frame_start chỉ prime x_valid và GIỮ địa chỉ 0.
            // FFT core nhìn thấy x_valid ở cạnh kế tiếp, khi mux vẫn là mẫu 0.
            if (fft_feed_valid) begin
                if (fft_feed_cnt == 6'd63) begin
                    fft_running  <= 1'b0;
                    fft_feed_cnt <= 6'd0;
                end else begin
                    fft_feed_cnt <= fft_feed_cnt + 1'b1;
                end
            end
        end
    end
end

always @(posedge sys_clk or negedge rst_n) begin : fft_capture
    if (!rst_n) begin
        fft_bin_cnt <= 6'd0;
        for (ci_fft = 0; ci_fft < 64; ci_fft = ci_fft+1) begin
            fft_re[ci_fft] <= 32'd0;
            fft_im[ci_fft] <= 32'd0;
        end
    end else begin
        if (fft_bin_valid_w) begin
            fft_re[fft_bin_cnt] <= fft_re_serial;
            fft_im[fft_bin_cnt] <= fft_im_serial;
            fft_bin_cnt <= fft_bin_cnt + 1'b1;
        end
        if (fft_done) begin
            fft_bin_cnt <= 6'd0;
        end
    end
end

// ── Độ lớn nội tuyến (alpha-max, bin 0..31) — tuần tự 1 bin/chu kỳ ────────────
// SỬA ĐƯỜNG TỚI HẠN: vòng for cũ bị triển khai phẳng thành 38 mức logic (28 MHz).
// Phiên bản tuần tự: 1 bin/chu kỳ → ~6 mức logic → đạt được 100+ MHz.
reg mag_done;
reg mag_pass1;  // Lượt 1 đang chạy: tính alpha-max cho mỗi bin
reg mag_pass2;  // Lượt 2 đang chạy: chuẩn hóa mỗi bin
reg [4:0] mag_cnt;
reg [31:0] max_mag_r;
reg [4:0]  sh_r;
reg [31:0] tmp_r;
reg        mag_fetch_valid, mag_fetch_last;
reg        mag_calc_valid, mag_calc_last;
reg [4:0]  mag_fetch_idx, mag_calc_idx;
reg signed [31:0] mag_re_r, mag_im_r;
reg [31:0] mag_m_r;

wire [31:0] mag_abs_re_w = mag_re_r[31] ? (~mag_re_r + 32'd1) : mag_re_r;
wire [31:0] mag_abs_im_w = mag_im_r[31] ? (~mag_im_r + 32'd1) : mag_im_r;
wire [31:0] mag_mx_w     = (mag_abs_re_w >= mag_abs_im_w) ? mag_abs_re_w : mag_abs_im_w;
wire [31:0] mag_mn_w     = (mag_abs_re_w >= mag_abs_im_w) ? mag_abs_im_w : mag_abs_re_w;
wire [31:0] mag_m_w      = mag_mx_w + (mag_mn_w >> 1);
wire [31:0] max_next_w   = (mag_m_r > max_mag_r) ? mag_m_r : max_mag_r;

// fft_done (wire) kích hoạt cùng chu kỳ với chuyển trạng thái ST_FFT→ST_MAG.
// Trễ 1 chu kỳ để nó căn với state==ST_MAG.
always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) fft_done_d <= 1'b0;
    else        fft_done_d <= fft_done;
end

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        mag_done  <= 0; mag_pass1 <= 0; mag_pass2 <= 0;
        mag_cnt   <= 0; max_mag_r <= 0;
        mag_fetch_valid <= 1'b0;
        mag_fetch_last  <= 1'b0;
        mag_calc_valid  <= 1'b0;
        mag_calc_last   <= 1'b0;
        mag_fetch_idx   <= 5'd0;
        mag_calc_idx    <= 5'd0;
        mag_re_r        <= 32'sd0;
        mag_im_r        <= 32'sd0;
        mag_m_r         <= 32'd0;
        sh_r            <= 5'd0;
        tmp_r           <= 32'd0;
    end else begin
        mag_done <= 0;

        if (state == ST_MAG && fft_done_d && !mag_pass1 && !mag_pass2) begin
            // Bắt đầu Lượt 1 ở chu kỳ đầu tiên của ST_MAG
            mag_pass1      <= 1'b1;
            mag_cnt        <= 5'd0;
            max_mag_r      <= 32'd0;
            mag_fetch_valid <= 1'b0;
            mag_fetch_last  <= 1'b0;
            mag_calc_valid  <= 1'b0;
            mag_calc_last   <= 1'b0;
        end else if (mag_pass1) begin
            // Pipeline Lượt 1:
            //   nạp bin FFT -> tính alpha-max -> cập nhật bộ đệm max/mag.
            if (mag_calc_valid && mag_calc_last) begin
                mag[mag_calc_idx] <= mag_m_r;
                max_mag_r         <= max_next_w;
                sh_r              <= norm_shift(max_next_w);
                mag_pass1         <= 1'b0;
                mag_pass2         <= 1'b1;
                mag_cnt           <= 5'd0;
                mag_fetch_valid   <= 1'b0;
                mag_calc_valid    <= 1'b0;
            end else begin
                if (mag_calc_valid) begin
                    mag[mag_calc_idx] <= mag_m_r;
                    max_mag_r         <= max_next_w;
                end

                mag_calc_valid <= mag_fetch_valid;
                mag_calc_last  <= mag_fetch_last;
                mag_calc_idx   <= mag_fetch_idx;
                mag_m_r        <= mag_m_w;

                if (!mag_fetch_valid || !mag_fetch_last) begin
                    /* verilator lint_off WIDTHEXPAND */
                    mag_re_r        <= fft_re[mag_cnt];  // mag_cnt (5-bit, max 31) zero-extended to 6-bit for 64-entry array — safe
                    mag_im_r        <= fft_im[mag_cnt];
                    /* verilator lint_on WIDTHEXPAND */
                    mag_fetch_idx   <= mag_cnt;
                    mag_fetch_last  <= (mag_cnt == 5'd31);
                    mag_fetch_valid <= 1'b1;
                    if (mag_cnt != 5'd31)
                        mag_cnt <= mag_cnt + 1'b1;
                end else begin
                    mag_fetch_valid <= 1'b0;
                end
            end
        end else if (mag_pass2) begin
            // Lượt 2: một bin mỗi chu kỳ — chuẩn hóa về [0,127]
            /* verilator lint_off BLKSEQ */
            tmp_r = mag[mag_cnt] >> sh_r;  // local temp computed and used in same cycle
            /* verilator lint_on BLKSEQ */
            spec_buf[{hop, mag_cnt}] <= (tmp_r > 32'd127) ? 8'd127 : tmp_r[7:0];
            if (mag_cnt == 5'd31) begin
                mag_pass2 <= 0;
                mag_done  <= 1;
            end else begin
                mag_cnt <= mag_cnt + 1'b1;
            end
        end
    end
end

// ── Main STFT FSM ─────────────────────────────────────────────────────────────
always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        state     <= ST_IDLE;
        hop       <= 0;
        spec_valid <= 0;
        out_cnt   <= 0;
        out_last_pending <= 1'b0;
    end else begin
        spec_valid <= 0;

        case (state)
            ST_IDLE: begin
                if (buf_full) begin
                    hop   <= 0;
                    state <= ST_HAMMING;
                end
            end
            ST_HAMMING: if (hw_done)  state <= ST_FFT;
            ST_FFT:     if (fft_done) state <= ST_MAG;
            ST_MAG:     if (mag_done) state <= ST_NEXT;
            ST_NEXT: begin
                if (hop == 31) begin
                    state   <= ST_OUTPUT;
                    out_cnt <= 0;
                end else begin
                    hop   <= hop + 1'b1;
                    state <= ST_HAMMING;
                end
            end
            ST_OUTPUT: begin
                // Handshake valid/ready chuẩn: byte đang trình (spec_valid=1) phải
                // được GIỮ NGUYÊN tới khi consumer nhận (spec_ready=1 cùng chu kỳ).
                // Chỉ rời ST_OUTPUT sau khi byte 1023 đã THỰC SỰ được nhận — bản cũ
                // rời ngay khi vừa nạp byte 1023, nên nếu spec_ready hạ đúng chu kỳ
                // trình byte cuối thì byte đó bị mất (spec_valid bị ST_IDLE xoá).
                // Với spec_ready buộc =1 (tích hợp hiện tại) hành vi trùng khít
                // từng chu kỳ với bản cũ: 1024 chu kỳ spec_valid liên tục.
                if (spec_valid && !spec_ready) begin
                    spec_valid <= 1'b1;                 // giữ byte đang chờ nhận
                end else if (out_last_pending) begin
                    out_last_pending <= 1'b0;           // byte 1023 vừa được nhận
                    state            <= ST_IDLE;
                end else begin
                    spec_out   <= spec_buf[out_cnt];
                    spec_valid <= 1'b1;
                    if (out_cnt == 1023) begin
                        out_last_pending <= 1'b1;
                        out_cnt          <= 0;
                    end else begin
                        out_cnt <= out_cnt + 1'b1;
                    end
                end
            end

            default: begin
                state     <= ST_IDLE;
                hop       <= 0;
                out_cnt   <= 0;
                spec_valid <= 0;
                out_last_pending <= 1'b0;
            end
        endcase
    end
end

endmodule
