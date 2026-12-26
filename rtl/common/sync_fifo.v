// sync_fifo.v — FIFO đồng bộ (một clock), độ sâu tham số hóa được.
//
// Cả phía ghi và phía đọc đều chạy trên MỘT clock (`clk`): đây là FIFO đồng bộ
// thuần túy. Con trỏ đọc/ghi nhị phân được so sánh trực tiếp để suy ra
// Empty/Full, điều này CHỈ đúng vì chỉ có một miền clock duy nhất — KHÔNG có mã
// hóa Gray và KHÔNG có đồng bộ 2-FF. KHÔNG tái sử dụng module này qua hai clock
// bất đồng bộ; một FIFO CDC thực thụ cần con trỏ mã hóa Gray + các bộ đồng bộ
// (xem sync_2ff / cdc_bus_handshake để biết các khối CDC nguyên thủy dùng ở nơi
// khác).
//
// syn_ramstyle = "block_ram" ép suy luận thành BSRAM.
//
// Tham số:
//   DEPTH : số phần tử (lũy thừa của hai). Mặc định 256.
//   AW    : độ rộng địa chỉ, phải thỏa mãn DEPTH == (1<<AW). Mặc định 8.
// Con trỏ rộng AW+1 bit: bit MSB dư ra là bit vòng (wrap) dùng để phân biệt FIFO
// đầy với FIFO rỗng (sơ đồ kinh điển dùng một bit dư).
module sync_fifo #(
    parameter DEPTH = 256,
    parameter AW    = 8,
    parameter CLEAR_ENABLE = 0
)(
    input             Reset,
    input             clk,
    input             WrEn,
    input             RdEn,
    input  [15:0]     Data,
    output [15:0]     Q,
    output            Empty,
    output            Full,
    output [AW:0]     Count,
    output reg        RdValid,
    input             Clear
);

(* syn_ramstyle = "block_ram" *) reg [15:0] mem [0:DEPTH-1];
reg [15:0] mem_rdata;
reg        q_has_data;
reg [AW:0] wr_ptr;
reg [AW:0] rd_ptr;

wire mem_we = !(CLEAR_ENABLE && Clear) && WrEn && !Full;
wire mem_re = !(CLEAR_ENABLE && Clear) && RdEn && !Empty;

// Q holds until the next accepted read; RdValid pulses after that edge.
// Separating the reset-free synchronous BSRAM read register (`mem_rdata`) from
// the 1-bit reset/clear validity flag (`q_has_data`) lets GowinSynthesis bind
// `SDPB.CEB = mem_re` instead of tying `CEB = VCC` on all 12 sample-queue BSRAMs.
assign Q     = q_has_data ? mem_rdata : 16'd0;
assign Count = wr_ptr - rd_ptr;
assign Empty = (wr_ptr == rd_ptr);
assign Full  = (wr_ptr[AW-1:0] == rd_ptr[AW-1:0]) && (wr_ptr[AW] != rd_ptr[AW]);

always @(posedge clk) begin
    if (mem_we) begin
        mem[wr_ptr[AW-1:0]] <= Data;
    end
    if (mem_re) begin
        mem_rdata <= mem[rd_ptr[AW-1:0]];
    end
end

always @(posedge clk or posedge Reset) begin
    if (Reset) begin
        wr_ptr <= {(AW+1){1'b0}};
    end else if (CLEAR_ENABLE && Clear) begin
        wr_ptr <= {(AW+1){1'b0}};
    end else if (WrEn && !Full) begin
        wr_ptr <= wr_ptr + 1'b1;
    end
end

always @(posedge clk or posedge Reset) begin
    if (Reset) begin
        rd_ptr     <= {(AW+1){1'b0}};
        q_has_data <= 1'b0;
        RdValid    <= 1'b0;
    end else if (CLEAR_ENABLE && Clear) begin
        rd_ptr     <= {(AW+1){1'b0}};
        q_has_data <= 1'b0;
        RdValid    <= 1'b0;
    end else begin
        RdValid <= RdEn && !Empty;
        if (RdEn && !Empty) begin
            q_has_data <= 1'b1;
            rd_ptr     <= rd_ptr + 1'b1;
        end
    end
end

endmodule
