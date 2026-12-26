`default_nettype none
// =============================================================================
// sdp_ram.v — Synthesizable Simple Dual-Port Block RAM (Verilog-2001)
// =============================================================================
//
// 1 write port (we/waddr/wdata) + 1 synchronous registered read port
// (re/raddr/rdata), with ZERO reset on the memory array or output register.
// Follows the standard Gowin SDPB BSRAM inference template (`syn_ramstyle`).
//
// Read latency: 1 clock cycle (rdata reflects mem[raddr] on the cycle after
// a rising edge where re == 1). Callers must avoid reading and writing the
// same address on the same clock edge.
// =============================================================================
module sdp_ram #(
    parameter integer DATA_W = 8,
    parameter integer DEPTH  = 1024,
    parameter integer ADDR_W = 10
)(
    input  wire                clk,
    input  wire                we,
    input  wire [ADDR_W-1:0]   waddr,
    input  wire [DATA_W-1:0]   wdata,
    input  wire                re,
    input  wire [ADDR_W-1:0]   raddr,
    output reg  [DATA_W-1:0]   rdata
);

(* syn_ramstyle = "block_ram" *) reg [DATA_W-1:0] mem [0:DEPTH-1];

always @(posedge clk) begin
    if (we) begin
        mem[waddr] <= wdata;
    end
    if (re) begin
        rdata <= mem[raddr];
    end
end

endmodule
`default_nettype wire
