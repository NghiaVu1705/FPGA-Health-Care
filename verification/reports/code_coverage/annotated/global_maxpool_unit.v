//      // verilator_coverage annotation
        // global_maxpool_unit.v ↔ global_maxpool_unit.py
        // Lấy giá trị lớn nhất trên tất cả vị trí không gian H×W theo từng kênh.
        // Đầu vào: nối tiếp 8×8×16 (sau block2 + maxpool2)
        // Đầu ra: INT16[16] — giá trị lớn nhất mỗi kênh
        //
        // RTL: cây rút gọn bằng bộ so sánh, không cần dịch bit (GlobalMaxPool, không phải GlobalAvgPool).
        // CNN_GAP_SHIFT_LEGACY KHÔNG được dùng ở đây.
        module global_maxpool_unit #(
            parameter C = 16,
            parameter H = 8,
            parameter W = 8
        )(
            input  sys_clk,
            input  rst_n,
        
            input  [(C*16)-1:0] x_in,   // INT16 một vị trí không gian, tất cả các kênh
            input         x_valid,
            input         frame_start,
        
            output reg [(C*16)-1:0] gap_out,  // giá trị lớn nhất mỗi kênh
            output reg        gap_valid
        );
        
        localparam TOTAL = H * W;
        reg [$clog2(TOTAL):0] pixel_cnt;
        integer c;
        reg [15:0] x_ch;
        reg [15:0] max_ch;
        
 138139 always @(posedge sys_clk or negedge rst_n) begin
~132651     if (!rst_n) begin
~005488         pixel_cnt <= 0;
~005488         gap_valid <= 1'b0;
~005488         gap_out <= 0;
 132651     end else begin
 132651         gap_valid <= 1'b0;
        
~132648         if (frame_start) begin
%000003             pixel_cnt <= 0;
%000003             gap_out <= 0;
                end
        
~132459         if (x_valid) begin
                    /* verilator lint_off BLKSEQ */
~003072             for (c = 0; c < C; c = c+1) begin
~003072                 x_ch = x_in[(c*16)+:16];     // local temp read later in same cycle
~003072                 max_ch = gap_out[(c*16)+:16]; // local temp read later in same cycle
~002923                 if (x_ch > max_ch)
~000149                     gap_out[(c*16)+:16] <= x_ch;
                    end
                    /* verilator lint_on BLKSEQ */
~000189             if (pixel_cnt == TOTAL - 1) begin
%000003                 gap_valid <= 1'b1;
%000003                 pixel_cnt <= 0;
~000189             end else begin
~000189                 pixel_cnt <= pixel_cnt + 1'b1;
                    end
                end
            end
        end
        
        endmodule
        
