`default_nettype none
// =============================================================================
// weight_cache.v — Dual-Access 2,048-Byte CNN Weight Tile BSRAM Cache
// =============================================================================
//
// Built from 4 byte-lane `sdp_ram` blocks (512 x 8 each = 4 BSRAMs, zero FFs
// for storage, zero IF0007 warnings):
//   - Port A (DDR3 prefetcher byte writes): wr_en, wr_addr[10:0], wr_data[7:0]
//   - Port B (APB3 32-bit word R/W at 0x1000..0x17FF): apb_we, apb_re,
//     apb_addr[8:0], apb_wstrb[3:0], apb_wdata[31:0], apb_rdata[31:0]
//   - Port C (cnn_top 8-bit 1-cycle sync read): rd_en, rd_addr[10:0], rd_data[7:0]
//
// Read latency: 1 clock cycle for both CNN 8-bit reads (rd_en) and APB3 32-bit
// reads (apb_re driven on APB SETUP cycle -> apb_rdata stable from BSRAM output
// registers on APB ACCESS cycle).
// =============================================================================
module weight_cache (
    input  wire        clk,

    // 8-bit write port from ddr3_weight_prefetcher
    input  wire        wr_en,
    input  wire [10:0] wr_addr,
    input  wire [7:0]  wr_data,

    // 32-bit APB3 window port (0x1000..0x17FF, word index 0..511)
    input  wire        apb_we,
    input  wire        apb_re,
    input  wire [8:0]  apb_addr,
    input  wire [3:0]  apb_wstrb,
    input  wire [31:0] apb_wdata,
    output wire [31:0] apb_rdata,

    // 8-bit 1-cycle synchronous read port to cnn_top
    input  wire        rd_en,
    input  wire [10:0] rd_addr,
    output reg  [7:0]  rd_data
);

(* syn_ramstyle = "block_ram" *) reg [31:0] mem [0:511];
reg [31:0] word_rdata;
reg [1:0]  rd_lane_r;

// Prevent APB3 reads/writes from colliding with active DDR3 prefetch writes (`wr_en`)
// or active CNN inference reads (`rd_en`), and pack all 2,048 bytes into a single
// 512x32 byte-write-enabled Gowin SDPB BSRAM (`BIT_WIDTH_0=32`, saving BSRAMs & power).
wire        apb_we_safe = apb_we && !wr_en && !rd_en;
wire        apb_re_safe = apb_re && !rd_en;
wire        lane_re     = rd_en || apb_re_safe;
wire [8:0]  lane_raddr  = rd_en ? rd_addr[10:2] : (apb_re_safe ? apb_addr : 9'd0);
wire [3:0]  wstrb_mux   = wr_en ? (4'b0001 << wr_addr[1:0]) : (apb_we_safe ? apb_wstrb : 4'b0000);
wire [8:0]  waddr_mux   = wr_en ? wr_addr[10:2] : (apb_we_safe ? apb_addr : 9'd0);
wire [31:0] wdata_mux   = wr_en ? {4{wr_data}}  : (apb_we_safe ? apb_wdata : 32'd0);

always @(posedge clk) begin
    if (wstrb_mux[0]) mem[waddr_mux][ 7: 0] <= wdata_mux[ 7: 0];
    if (wstrb_mux[1]) mem[waddr_mux][15: 8] <= wdata_mux[15: 8];
    if (wstrb_mux[2]) mem[waddr_mux][23:16] <= wdata_mux[23:16];
    if (wstrb_mux[3]) mem[waddr_mux][31:24] <= wdata_mux[31:24];
    if (lane_re)      word_rdata            <= mem[lane_raddr];
end

always @(posedge clk) begin
    if (rd_en) begin
        rd_lane_r <= rd_addr[1:0];
    end
end

always @(*) begin
    case (rd_lane_r)
        2'd0: rd_data = word_rdata[ 7: 0];
        2'd1: rd_data = word_rdata[15: 8];
        2'd2: rd_data = word_rdata[23:16];
        2'd3: rd_data = word_rdata[31:24];
    endcase
end

assign apb_rdata = word_rdata;

endmodule
`default_nettype wire
