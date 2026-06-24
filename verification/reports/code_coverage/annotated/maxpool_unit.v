//      // verilator_coverage annotation
        // maxpool_unit.v ↔ maxpool_unit.py
        // Max pooling 2×2, bước nhảy (stride) 2, không chồng lấn.
        //
        // === Cấu trúc thân thiện BSRAM (regfile đa cổng -> SDPB) ===
        // Bản cũ row_buf [0:W*C-1] (16-bit, col*C+ch) bị ghi C cổng + đọc 2C cổng song song
        // mỗi chu kỳ → hint block_ram bị bỏ qua → LUT regfile lớn, địa chỉ fanout cao bị đẩy
        // lên clock toàn cục (LW) → nghẽn định tuyến DDR.
        //
        // LƯU Ý quan trọng (giới hạn Gowin GW5A): BSRAM dual-port với ĐỊA CHỈ ĐỌC KHÁC ĐỊA CHỈ
        // GHI bị suy luận thành DPB/DPX9B với WRITE_MODE=2'b10 (read-before-write) — GW5A KHÔNG
        // hỗ trợ (lỗi PA2122). Chỉ địa chỉ-đọc-TRÙNG-địa-chỉ-ghi mới ra SDPB hợp lệ.
        //
        // Vì vậy thay vì đọc 2 cột liền kề (col-1, col) của hàng chẵn (=> 2 địa chỉ khác nhau),
        // ta PHÂN RÃ max 2×2 = max( max-ngang hàng chẵn , max-ngang hàng lẻ ):
        //   - Hàng CHẴN: tính max-ngang từng cặp cột (x_in, h_prev) rồi GHI vào rb[pair].
        //   - Hàng LẺ : tính max-ngang cặp cột hiện tại, ĐỌC rb[pair] (max-ngang hàng chẵn) và
        //               max hai giá trị -> kết quả pooling.
        // rb được GHI (hàng chẵn) và ĐỌC (hàng lẻ) CÙNG chỉ số `pair = col_cnt>>1` → một địa
        // chỉ duy nhất → suy luận sạch thành SDPB BSRAM (sâu W/2). Đọc có thanh ghi, phát địa
        // chỉ ở cột chẵn (ngay trước cột lẻ hoàn tất) nên KHÔNG thêm độ trễ.
        //
        // Tương thích Verilog-2001: bus đóng gói phẳng; biến tạm ở mức module; mảng từ-rộng.
        module maxpool_unit #(
            parameter C = 8,
            parameter H = 32,
            parameter W = 32
        )(
            input  sys_clk,
            input  rst_n,
        
            // Đóng gói phẳng: x_in[(ch*16)+:16] = kênh ch
            input  [(C*16)-1:0] x_in,
            input               x_valid,
            input               frame_start,
        
            output reg [(C*16)-1:0] y_out,
            output reg              y_valid
        );
        
        localparam CW = C*16;          // độ rộng một từ (cả C kênh của một cột)
        localparam PW = W/2;           // số cặp cột = số cột đầu ra
        
        reg [$clog2(H)-1:0] row_cnt;
        reg [$clog2(W)-1:0] col_cnt;
        
        // Bộ đệm max-ngang hàng chẵn, sâu W/2, GHI và ĐỌC cùng chỉ số `pair` → SDPB BSRAM.
        (* syn_ramstyle = "block_ram" *) reg [CW-1:0] rb [0:PW-1];
        reg [CW-1:0] rb_rdata;         // dữ liệu đọc có thanh ghi (max-ngang hàng chẵn của pair)
        
        reg [CW-1:0] h_prev;           // pixel cột trước (mọi kênh) để tính max-ngang
        
        // Pha pipeline: tầng A chốt 2 max-ngang (chẵn/lẻ), tầng B max cuối -> y_out.
        reg [CW-1:0] sa_even;          // max-ngang hàng chẵn (từ rb_rdata)
        reg [CW-1:0] sa_odd;           // max-ngang hàng lẻ  (tính ở cột lẻ)
        reg          sa_valid;
        
        // Verilog-2001: biến tạm ở mức module
        integer    mp_c;
        reg [15:0] mp_a, mp_b;
        reg [CW-1:0] hmax_w;           // max-ngang cặp hiện tại (tổ hợp, blocking)
        
        // pair = col_cnt >> 1 (chung cho cả ghi hàng chẵn lẫn đọc hàng lẻ). Dùng dịch phải
        // (không part-select) để hợp lệ kể cả khi W nhỏ trong testbench đơn vị.
        wire [$clog2(W)-1:0] pair = col_cnt >> 1;
        
 138139 always @(posedge sys_clk or negedge rst_n) begin
~132651     if (!rst_n) begin
~005488         row_cnt   <= 0;
~005488         col_cnt   <= 0;
~005488         h_prev    <= {CW{1'b0}};
~005488         rb_rdata  <= {CW{1'b0}};
~005488         sa_even   <= {CW{1'b0}};
~005488         sa_odd    <= {CW{1'b0}};
~005488         sa_valid  <= 1'b0;
~005488         y_valid   <= 1'b0;
~005488         y_out     <= {CW{1'b0}};
                /* verilator lint_off BLKSEQ */
~005488         hmax_w    = {CW{1'b0}};
                /* verilator lint_on BLKSEQ */
 132651     end else begin
                // ---- Tầng B: max cuối hai max-ngang -> y_out ----
 132651         y_valid  <= sa_valid;
 132651         sa_valid <= 1'b0;
        
~132648         if (frame_start) begin
%000003             row_cnt  <= 0;
%000003             col_cnt  <= 0;
%000003             sa_valid <= 1'b0;
%000003             y_valid  <= 1'b0;
                end
        
~131883         if (x_valid) begin
                    // max-ngang cặp hiện tại = max(x_in, h_prev) theo từng kênh (hợp lệ ở cột lẻ)
                    /* verilator lint_off BLKSEQ */
~024576             for (mp_c = 0; mp_c < C; mp_c = mp_c+1) begin
~024576                 mp_a = x_in  [(mp_c*16)+:16];
~024576                 mp_b = h_prev[(mp_c*16)+:16];
~024576                 hmax_w[(mp_c*16)+:16] = (mp_a >= mp_b) ? mp_a : mp_b;
                    end
                    /* verilator lint_on BLKSEQ */
        
~001536             if (!col_cnt[0]) begin
                        // Cột CHẴN: ở hàng lẻ, phát địa chỉ đọc rb[pair] cho cột lẻ kế tiếp
                        // (cùng `pair` với cột lẻ). Đọc có thanh ghi -> dout sẵn ở cột lẻ.
~000768                 if (row_cnt[0])
                            /* verilator lint_off WIDTHTRUNC */
~000768                     rb_rdata <= rb[pair];  // pair high bit is always 0 — safe truncation (PW=W/2)
                            /* verilator lint_on WIDTHTRUNC */
~001536             end else begin
                        // Cột LẺ: cặp ngang hoàn tất.
~000768                 if (!row_cnt[0]) begin
                            // Hàng chẵn: lưu max-ngang vào rb[pair] (GHI cùng chỉ số `pair`).
                            /* verilator lint_off WIDTHTRUNC */
~000768                     rb[pair] <= hmax_w;  // pair high bit is always 0 — safe truncation (PW=W/2)
                            /* verilator lint_on WIDTHTRUNC */
~000768                 end else begin
                            // Hàng lẻ: chốt max-ngang hàng lẻ + max-ngang hàng chẵn đã đọc.
~000768                     sa_odd   <= hmax_w;
~000768                     sa_even  <= rb_rdata;
~000768                     sa_valid <= 1'b1;
                        end
                    end
        
~003072             h_prev <= x_in;
        
                    /* verilator lint_off WIDTHEXPAND */
~002976             if (col_cnt == W-1) begin
~000096                 col_cnt <= 0;
~000093                 if (row_cnt == H-1) row_cnt <= 0;
                        /* verilator lint_on WIDTHEXPAND */
~000093                 else row_cnt <= row_cnt + 1'b1;
~002976             end else begin
~002976                 col_cnt <= col_cnt + 1'b1;
                    end
                end
        
                // ---- Tầng B: max cuối theo từng kênh ----
~132459         if (sa_valid) begin
~006144             for (mp_c = 0; mp_c < C; mp_c = mp_c+1)
~006144                 y_out[(mp_c*16)+:16] <=
                            (sa_even[(mp_c*16)+:16] >= sa_odd[(mp_c*16)+:16])
~004985                         ? sa_even[(mp_c*16)+:16]
~001159                         : sa_odd[(mp_c*16)+:16];
                end
            end
        end
        
        endmodule
        
