// uart_top.v — lớp bọc UART cho hệ thống y tế
// Ch0 (RX): mẫu EMG @ 1000 Hz, khung AA, high byte, low byte, XOR checksum
// Ch1 (TX): đầu ra console gỡ lỗi @ 115200 baud
//
// Định dạng khung (EMG RX): {0xAA, data_hi, data_lo, checksum}
//   checksum = data_hi ^ data_lo
module uart_top #(
    parameter CLK_FRE  = 50,       // MHz (phải khớp sys_clk từ gowin_pll_sys)
    parameter BAUD_RATE = 115200,
    parameter integer INTERBYTE_TIMEOUT_CYCLES = CLK_FRE * 2000
)(
    input  sys_clk,
    input  rst_n,

    // Các chân vật lý
    input  uart_rx,
    output uart_tx,

    // Đầu ra mẫu EMG (tới FIFO)
    output reg [15:0] emg_sample,
    output reg        emg_valid,

    // Đầu vào TX gỡ lỗi
    input  [7:0]  dbg_data,
    input         dbg_valid,
    output        dbg_ready,
    output reg protocol_error,
    output reg [31:0] accepted_count, protocol_error_count,
    output reg [31:0] checksum_error_count, framing_error_count, timeout_error_count
);

// ── Đường RX ─────────────────────────────────────────────────────────────────

wire [7:0] rx_data;
wire       rx_valid;
wire       rx_ready;
wire framing_error;

uart_rx #(
    .CLK_FRE  (CLK_FRE),
    .BAUD_RATE(BAUD_RATE)
) u_rx (
    .clk          (sys_clk),
    .rst_n        (rst_n),
    .rx_data      (rx_data),
    .rx_data_valid(rx_valid),
    .rx_data_ready(rx_ready),
    .rx_pin       (uart_rx),
    .framing_error(framing_error)
);

// Bộ ráp lại khung: 0xAA | hi | lo | checksum → int16
localparam [1:0] F_SYNC = 2'd0, F_HI = 2'd1, F_LO = 2'd2, F_CHK = 2'd3;

reg [1:0] frame_st;
reg [7:0] byte_hi;
reg [7:0] byte_lo_r;

assign rx_ready = 1'b1;  // luôn chấp nhận byte

localparam integer TW = (INTERBYTE_TIMEOUT_CYCLES < 2) ? 1 : $clog2(INTERBYTE_TIMEOUT_CYCLES+1);
localparam integer TIMEOUT_LAST_I = INTERBYTE_TIMEOUT_CYCLES-1;
localparam [TW-1:0] TIMEOUT_LAST = TIMEOUT_LAST_I[TW-1:0];
reg [TW-1:0] gap_count;
function [31:0] sat_inc;
    input [31:0] x;
    begin sat_inc = (&x) ? x : x + 1'b1; end
endfunction
// Timeout expires on the Nth edge after the preceding accepted byte.
// A byte available on that edge wins; a later byte starts from F_SYNC.
always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        frame_st<=F_SYNC;emg_valid<=0;emg_sample<=0;byte_hi<=0;byte_lo_r<=0;
        gap_count<=0;protocol_error<=0;accepted_count<=0;protocol_error_count<=0;
        checksum_error_count<=0;framing_error_count<=0;timeout_error_count<=0;
    end else begin
        emg_valid<=0;protocol_error<=0;
        if (framing_error) begin
            frame_st<=F_SYNC;gap_count<=0;protocol_error<=1;
            framing_error_count<=sat_inc(framing_error_count);
            protocol_error_count<=sat_inc(protocol_error_count);
        end else if (rx_valid) begin
            gap_count<=0;
            case (frame_st)
                F_SYNC: if (rx_data == 8'hAA) frame_st<=F_HI;
                F_HI: begin byte_hi<=rx_data;frame_st<=F_LO;end
                F_LO: begin byte_lo_r<=rx_data;frame_st<=F_CHK;end
                F_CHK: begin
                    frame_st<=F_SYNC;
                    if (rx_data == (byte_hi ^ byte_lo_r)) begin
                        emg_sample<={byte_hi,byte_lo_r};emg_valid<=1;
                        accepted_count<=sat_inc(accepted_count);
                    end else begin
                        protocol_error<=1;protocol_error_count<=sat_inc(protocol_error_count);
                        checksum_error_count<=sat_inc(checksum_error_count);
                    end
                end
                default: frame_st<=F_SYNC;
            endcase
        end else if (frame_st != F_SYNC) begin
            if (gap_count >= TIMEOUT_LAST) begin
                gap_count<=0;frame_st<=F_SYNC;protocol_error<=1;
                timeout_error_count<=sat_inc(timeout_error_count);
                protocol_error_count<=sat_inc(protocol_error_count);
            end else gap_count<=gap_count+1'b1;
        end else gap_count<=0;
    end
end

// ── Đường TX ─────────────────────────────────────────────────────────────────

wire tx_busy_unused;

    (* syn_noprune = 1 *) uart_tx #(
        .CLK_FRE  (CLK_FRE),
        .BAUD_RATE(BAUD_RATE)
    ) u_tx (
    .clk          (sys_clk),
    .rst_n        (rst_n),
    .tx_data      (dbg_data),
    .tx_data_valid(dbg_valid),
	    .tx_data_ready(dbg_ready),
	    .tx_pin       (uart_tx),
	    .tx_busy      (tx_busy_unused)
	);

endmodule
