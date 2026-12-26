`default_nettype none
// =============================================================================
// weight_cache.v — Dual-Access 32,768-Byte (32 KB) BioTF-MinGRU Weight Cache
// =============================================================================
//
// Built from 8 byte-lane `sdp_ram` blocks (4096 x 8 each = 16 SDPB BSRAMs,
// zero storage FFs, zero IF0007 warnings, demand-gated read enables):
//   - Port A (DDR3 prefetcher byte writes): wr_en, wr_addr[14:0], wr_data[7:0]
//   - Port B (APB3 32-bit word R/W at 0xF800_8000..0xF800_FFFF, word 0..8191):
//     apb_we, apb_re, apb_addr[12:0], apb_wstrb[3:0], apb_wdata[31:0],
//     apb_rdata[31:0]
//   - Port C (cnn_top 64-bit SIMD + 8-bit scalar 1-cycle sync read):
//     rd_en, rd_addr[14:0] -> rd_data64[63:0] (aligned qword at rd_addr[14:3])
//     and rd_data[7:0] (selected byte at rd_addr[2:0])
// =============================================================================
module weight_cache (
    input  wire        clk,

    // 8-bit write port from ddr3_weight_prefetcher (0..32767)
    input  wire        wr_en,
    input  wire [14:0] wr_addr,
    input  wire [7:0]  wr_data,

    // 32-bit APB3 window port (0x8000..0xFFFF, word index 0..8191)
    input  wire        apb_we,
    input  wire        apb_re,
    input  wire [12:0] apb_addr,
    input  wire [3:0]  apb_wstrb,
    input  wire [31:0] apb_wdata,
    output wire [31:0] apb_rdata,

    // 64-bit SIMD + 8-bit scalar 1-cycle synchronous read port to cnn_top
    input  wire        rd_en,
    input  wire [14:0] rd_addr,
    output wire [63:0] rd_data64,
    output reg  [7:0]  rd_data
);

wire        apb_we_safe = apb_we && !wr_en && !rd_en;
wire        apb_re_safe = apb_re && !rd_en;
wire        qword_re    = rd_en || apb_re_safe;
wire [11:0] qword_raddr = rd_en ? rd_addr[14:3] : (apb_re_safe ? apb_addr[12:1] : 12'd0);
wire [11:0] qword_waddr = wr_en ? wr_addr[14:3] : (apb_we_safe ? apb_addr[12:1] : 12'd0);

wire [7:0]  lane_rdata [0:7];
reg  [2:0]  rd_lane_r;
reg         apb_upper_r;

genvar g;
generate
    for (g = 0; g < 8; g = g + 1) begin : g_byte_lane
        localparam [2:0] LANE_IDX  = g[2:0];
        localparam       LANE_HALF = g[2];
        localparam [1:0] LANE_WORD = g[1:0];

        wire       lane_we_w    = wr_en ? (wr_addr[2:0] == LANE_IDX) :
                                  (apb_we_safe && (apb_addr[0] == LANE_HALF) && apb_wstrb[LANE_WORD]);
        wire [7:0] lane_wdata_w = wr_en ? wr_data : apb_wdata[{LANE_WORD, 3'b000} +: 8];

        sdp_ram #(
            .DATA_W (8),
            .DEPTH  (4096),
            .ADDR_W (12)
        ) u_lane_ram (
            .clk   (clk),
            .we    (lane_we_w),
            .waddr (qword_waddr),
            .wdata (lane_wdata_w),
            .re    (qword_re),
            .raddr (qword_raddr),
            .rdata (lane_rdata[g])
        );
    end
endgenerate

assign rd_data64 = {
    lane_rdata[7], lane_rdata[6], lane_rdata[5], lane_rdata[4],
    lane_rdata[3], lane_rdata[2], lane_rdata[1], lane_rdata[0]
};

always @(posedge clk) begin
    if (rd_en) begin
        rd_lane_r <= rd_addr[2:0];
    end
    if (apb_re_safe) begin
        apb_upper_r <= apb_addr[0];
    end
end

always @(*) begin
    case (rd_lane_r)
        3'd0: rd_data = lane_rdata[0];
        3'd1: rd_data = lane_rdata[1];
        3'd2: rd_data = lane_rdata[2];
        3'd3: rd_data = lane_rdata[3];
        3'd4: rd_data = lane_rdata[4];
        3'd5: rd_data = lane_rdata[5];
        3'd6: rd_data = lane_rdata[6];
        3'd7: rd_data = lane_rdata[7];
    endcase
end

assign apb_rdata = apb_upper_r ? rd_data64[63:32] : rd_data64[31:0];

endmodule
`default_nettype wire
