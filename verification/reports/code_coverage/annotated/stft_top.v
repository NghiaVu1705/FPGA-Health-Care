//      // verilator_coverage annotation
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
        
 000096 function [4:0] norm_shift;
            input [31:0] value;
 000096     begin
 000096         if      (value <= 32'd127)        norm_shift = 5'd0;
%000000         else if (value <= 32'd128)        norm_shift = 5'd1;
%000000         else if (value <= 32'd256)        norm_shift = 5'd2;
%000000         else if (value <= 32'd512)        norm_shift = 5'd3;
%000000         else if (value <= 32'd1024)       norm_shift = 5'd4;
%000000         else if (value <= 32'd2048)       norm_shift = 5'd5;
%000000         else if (value <= 32'd4096)       norm_shift = 5'd6;
%000000         else if (value <= 32'd8192)       norm_shift = 5'd7;
%000000         else if (value <= 32'd16384)      norm_shift = 5'd8;
%000000         else if (value <= 32'd32768)      norm_shift = 5'd9;
%000000         else if (value <= 32'd65536)      norm_shift = 5'd10;
%000000         else if (value <= 32'd131072)     norm_shift = 5'd11;
%000000         else if (value <= 32'd262144)     norm_shift = 5'd12;
%000000         else if (value <= 32'd524288)     norm_shift = 5'd13;
%000000         else if (value <= 32'd1048576)    norm_shift = 5'd14;
%000000         else if (value <= 32'd2097152)    norm_shift = 5'd15;
%000000         else if (value <= 32'd4194304)    norm_shift = 5'd16;
%000000         else if (value <= 32'd8388608)    norm_shift = 5'd17;
%000000         else if (value <= 32'd16777216)   norm_shift = 5'd18;
%000000         else if (value <= 32'd33554432)   norm_shift = 5'd19;
%000000         else if (value <= 32'd67108864)   norm_shift = 5'd20;
%000000         else if (value <= 32'd134217728)  norm_shift = 5'd21;
%000000         else if (value <= 32'd268435456)  norm_shift = 5'd22;
%000000         else if (value <= 32'd536870912)  norm_shift = 5'd23;
%000000         else if (value <= 32'd1073741824) norm_shift = 5'd24;
%000000         else if (value <= 32'd2147483648) norm_shift = 5'd25;
%000000         else                              norm_shift = 5'd26;
            end
        endfunction
        
        // ── Bộ đệm tích lũy mẫu (2048 INT16) ──────────────────────────────────────────
        // syn_ramstyle buộc bộ tổng hợp Gowin suy luận thành BSRAM (2048×16 = 32K bit = 2 khối).
        // Không có thuộc tính này, GowinSynthesis ánh xạ mảng lớn thành flip-flop → lỗi định tuyến.
        (* syn_ramstyle = "block_ram" *) reg signed [15:0] sample_buf [0:2047];
        reg [10:0] samp_cnt;        // 0..2047
        reg        buf_full;
        
 138139 always @(posedge sys_clk or negedge rst_n) begin
 132651     if (!rst_n) begin
 005488         samp_cnt <= 0; buf_full <= 0;
 132651     end else begin
 132651         buf_full <= 0;
 126507         if (sample_valid) begin
 006144             sample_buf[samp_cnt] <= sample_in;
~006141             if (samp_cnt == 2047) begin
%000003                 samp_cnt <= 0;
%000003                 buf_full <= 1;
 006141             end else begin
 006141                 samp_cnt <= samp_cnt + 1'b1;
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
        reg [7:0] mag [0:31];
        reg        fft_done_d;  // trễ 1 chu kỳ: căn fft_done với state==ST_MAG
        
        // ── Bộ đếm đầu ra ─────────────────────────────────────────────────────────────
        reg [9:0] out_cnt;
        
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
        
 138139 always @(posedge sys_clk or negedge rst_n) begin
 132651     if (!rst_n) begin
 005488         hw_cnt <= 0; hw_done <= 0; hw_running <= 0;
 005488         sample_rd_addr <= 11'd0;
 005488         sample_rd_data <= 16'sd0;
 132651     end else begin
 132651         hw_done <= 0;
 000192         if (state == ST_HAMMING && !hw_running) begin
 000192             hw_running <= 1; hw_cnt <= 0;
 000192             sample_rd_addr <= {hop, 6'd0};
 119979         end else if (hw_running) begin
 012096             if (hw_cnt < 7'd63)
 012096                 sample_rd_addr <= {hop, hw_cnt_next};
 012480             sample_rd_data <= sample_buf[sample_rd_addr];
        
                    // Độ trễ RAM/ROM 1 chu kỳ: áp dụng ở chu kỳ sau địa chỉ
 012288             if (hw_cnt > 0) begin
 012288                 windowed[hw_cnt_prev] <=
 012288                     $signed(sample_rd_data) *
 012288                     $signed({1'b0, hamming_rom_data}) >>> 8;
                    end
 012288             if (hw_cnt == 7'd64) begin
 000192                 hw_running <= 0;
 000192                 hw_done    <= 1;
 012288             end else begin
 012288                 hw_cnt <= hw_cnt + 1'b1;
                    end
                end
            end
        end
        
        // ── Lõi FFT ──────────────────────────────────────────────────────────────────
        reg fft_running;
        
        assign twiddle_rom_addr = fft_twiddle_w;
        
%000001 always @(*) begin
%000001     fft_x_mux = windowed[fft_feed_cnt];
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
        
 138139 always @(posedge sys_clk or negedge rst_n) begin
 132651     if (!rst_n) begin
 005488         fft_running <= 1'b0;
 005488         fft_started <= 1'b0;
 005488         fft_feed_cnt <= 6'd0;
 005488         fft_feed_valid <= 1'b0;
 005488         fft_frame_start_r <= 1'b0;
 132651     end else begin
 132651         fft_feed_valid    <= 1'b0;
 132651         fft_frame_start_r <= 1'b0;
        
 027915         if (state != ST_FFT) begin
 027915             fft_running <= 1'b0;
 027915             fft_started <= 1'b0;
 027915             fft_feed_cnt <= 6'd0;
 000096         end else if (!fft_started) begin
 000096             fft_started       <= 1'b1;
 000096             fft_running       <= 1'b1;
 000096             fft_feed_cnt      <= 6'd0;
 000096             fft_frame_start_r <= 1'b1;
 098496         end else if (fft_running) begin
 006144             fft_feed_valid <= 1'b1;
 006048             if (fft_feed_cnt == 6'd63) begin
 000096                 fft_running  <= 1'b0;
 000096                 fft_feed_cnt <= 6'd0;
 006048             end else begin
 006048                 fft_feed_cnt <= fft_feed_cnt + 1'b1;
                    end
                end
            end
        end
        
 138139 always @(posedge sys_clk or negedge rst_n) begin : fft_capture
 132651     if (!rst_n) begin
 005488         fft_bin_cnt <= 6'd0;
 351232         for (ci_fft = 0; ci_fft < 64; ci_fft = ci_fft+1) begin
 351232             fft_re[ci_fft] <= 32'd0;
 351232             fft_im[ci_fft] <= 32'd0;
                end
 132651     end else begin
 126507         if (fft_bin_valid_w) begin
 006144             fft_re[fft_bin_cnt] <= fft_re_serial;
 006144             fft_im[fft_bin_cnt] <= fft_im_serial;
 006144             fft_bin_cnt <= fft_bin_cnt + 1'b1;
                end
 132555         if (fft_done) begin
 000096             fft_bin_cnt <= 6'd0;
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
        
 382327 wire [31:0] mag_abs_re_w = mag_re_r[31] ? (~mag_re_r + 32'd1) : mag_re_r;
 504698 wire [31:0] mag_abs_im_w = mag_im_r[31] ? (~mag_im_r + 32'd1) : mag_im_r;
 511423 wire [31:0] mag_mx_w     = (mag_abs_re_w >= mag_abs_im_w) ? mag_abs_re_w : mag_abs_im_w;
 511423 wire [31:0] mag_mn_w     = (mag_abs_re_w >= mag_abs_im_w) ? mag_abs_im_w : mag_abs_re_w;
        wire [31:0] mag_m_w      = mag_mx_w + (mag_mn_w >> 1);
 699743 wire [31:0] max_next_w   = (mag_m_r > max_mag_r) ? mag_m_r : max_mag_r;
        
        // fft_done (wire) kích hoạt cùng chu kỳ với chuyển trạng thái ST_FFT→ST_MAG.
        // Trễ 1 chu kỳ để nó căn với state==ST_MAG.
 138139 always @(posedge sys_clk or negedge rst_n) begin
 132651     if (!rst_n) fft_done_d <= 1'b0;
 132651     else        fft_done_d <= fft_done;
        end
        
 138139 always @(posedge sys_clk or negedge rst_n) begin
 132651     if (!rst_n) begin
 005488         mag_done  <= 0; mag_pass1 <= 0; mag_pass2 <= 0;
 005488         mag_cnt   <= 0; max_mag_r <= 0;
 005488         mag_fetch_valid <= 1'b0;
 005488         mag_fetch_last  <= 1'b0;
 005488         mag_calc_valid  <= 1'b0;
 005488         mag_calc_last   <= 1'b0;
 005488         mag_fetch_idx   <= 5'd0;
 005488         mag_calc_idx    <= 5'd0;
 005488         mag_re_r        <= 32'sd0;
 005488         mag_im_r        <= 32'sd0;
 005488         mag_m_r         <= 32'd0;
 005488         sh_r            <= 5'd0;
 005488         tmp_r           <= 32'd0;
 132651     end else begin
 132651         mag_done <= 0;
        
 000096         if (state == ST_MAG && fft_done_d && !mag_pass1 && !mag_pass2) begin
                    // Bắt đầu Lượt 1 ở chu kỳ đầu tiên của ST_MAG
 000096             mag_pass1      <= 1'b1;
 000096             mag_cnt        <= 5'd0;
 000096             max_mag_r      <= 32'd0;
 000096             mag_fetch_valid <= 1'b0;
 000096             mag_fetch_last  <= 1'b0;
 000096             mag_calc_valid  <= 1'b0;
 000096             mag_calc_last   <= 1'b0;
 003264         end else if (mag_pass1) begin
                    // Pipeline Lượt 1:
                    //   nạp bin FFT -> tính alpha-max -> cập nhật bộ đệm max/mag.
 003168             if (mag_calc_valid && mag_calc_last) begin
 000096                 mag[mag_calc_idx] <= mag_m_r[7:0];
 000096                 max_mag_r         <= max_next_w;
 000096                 sh_r              <= norm_shift(max_next_w);
 000096                 mag_pass1         <= 1'b0;
 000096                 mag_pass2         <= 1'b1;
 000096                 mag_cnt           <= 5'd0;
 000096                 mag_fetch_valid   <= 1'b0;
 000096                 mag_calc_valid    <= 1'b0;
 003168             end else begin
 002976                 if (mag_calc_valid) begin
 002976                     mag[mag_calc_idx] <= mag_m_r[7:0];
 002976                     max_mag_r         <= max_next_w;
                        end
        
 003168                 mag_calc_valid <= mag_fetch_valid;
 003168                 mag_calc_last  <= mag_fetch_last;
 003168                 mag_calc_idx   <= mag_fetch_idx;
 003168                 mag_m_r        <= mag_m_w;
        
 003072                 if (!mag_fetch_valid || !mag_fetch_last) begin
 003072                     mag_re_r        <= fft_re[mag_cnt];
 003072                     mag_im_r        <= fft_im[mag_cnt];
 003072                     mag_fetch_idx   <= mag_cnt;
 003072                     mag_fetch_last  <= (mag_cnt == 5'd31);
 003072                     mag_fetch_valid <= 1'b1;
 002976                     if (mag_cnt != 5'd31)
 002976                         mag_cnt <= mag_cnt + 1'b1;
 000096                 end else begin
 000096                     mag_fetch_valid <= 1'b0;
                        end
                    end
 126219         end else if (mag_pass2) begin
                    // Lượt 2: một bin mỗi chu kỳ — chuẩn hóa về [0,127]
 003072             tmp_r = {24'd0, mag[mag_cnt]} >> sh_r;
~003072             mag[mag_cnt] <= (tmp_r > 32'd127) ? 8'd127 : tmp_r[7:0];
~003072             spec_buf[{hop, mag_cnt}] <= (tmp_r > 32'd127) ? 8'd127 : tmp_r[7:0];
 002976             if (mag_cnt == 5'd31) begin
 000096                 mag_pass2 <= 0;
 000096                 mag_done  <= 1;
 002976             end else begin
 002976                 mag_cnt <= mag_cnt + 1'b1;
                    end
                end
            end
        end
        
        // ── Main STFT FSM ─────────────────────────────────────────────────────────────
 138139 always @(posedge sys_clk or negedge rst_n) begin
 132651     if (!rst_n) begin
 005488         state     <= ST_IDLE;
 005488         hop       <= 0;
 005488         spec_valid <= 0;
 005488         out_cnt   <= 0;
 132651     end else begin
 132651         spec_valid <= 0;
        
 132651         case (state)
 011787             ST_IDLE: begin
~011784                 if (buf_full) begin
%000003                     hop   <= 0;
%000003                     state <= ST_HAMMING;
                        end
                    end
 006432             ST_HAMMING: if (hw_done)  state <= ST_FFT;
 104736             ST_FFT:     if (fft_done) state <= ST_MAG;
 006528             ST_MAG:     if (mag_done) state <= ST_NEXT;
 000096             ST_NEXT: begin
~000093                 if (hop == 31) begin
%000003                     state   <= ST_OUTPUT;
%000003                     out_cnt <= 0;
 000093                 end else begin
 000093                     hop   <= hop + 1'b1;
 000093                     state <= ST_HAMMING;
                        end
                    end
 003072             ST_OUTPUT: begin
~003072                 if (spec_ready || !spec_valid) begin
 003072                     spec_out   <= spec_buf[out_cnt];
 003072                     spec_valid <= 1;
~003069                     if (out_cnt == 1023) begin
%000003                         state <= ST_IDLE;
 003069                     end else begin
 003069                         out_cnt <= out_cnt + 1'b1;
                            end
                        end
                    end
        
%000000             default: begin
%000000                 state     <= ST_IDLE;
%000000                 hop       <= 0;
%000000                 out_cnt   <= 0;
%000000                 spec_valid <= 0;
                    end
                endcase
            end
        end
        
        endmodule
        
