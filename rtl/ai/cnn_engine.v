`default_nettype none
// =============================================================================
// cnn_engine.v — Unified 8-DSP SIMD BioTF-MinGRU Compute Engine
// =============================================================================
//
// Strictly implements the LOCKED BioTF-MinGRU Bit-Exact Hardware Contract:
//   - Tap 1 (Raw-1D): 2048 x signed INT16 -> Multi-Scale Stem (k=3,7,15, s=2)
//     + Pool(2) -> 4x Dilated DWS-TCN Stages (d=1,2,4,8; residual scale-locked
//     skips on Stage 2 & Stage 4) -> TCN Max Skip (48 B) + 0-LUT Q0.7
//     Shift-Convex Bi-MinGRU (T=64, H=24 fwd + 24 bwd -> Max + Avg(>>6) = 96 B).
//   - Tap 2 (2D AC-Log STFT): 32x32 UINT8 -> Conv2d(1->8,3x3)+Pool2 ->
//     DW2d(8,3x3) -> PW2d(8->16,1x1)+Pool2 -> 4-Band Dual Max+Avg(>>4) (128 B).
//   - Fusion Head: Concat(272 UINT8) -> FC1(272->48, ReLU) -> FC2(48->6, INT8)
//     -> Sequential Argmax + Top1-Top2 Margin over `active_classes`.
//
// Hardware Discipline:
//   - Exactly 8 parallel `signed [15:0] x signed [7:0] -> signed [23:0]` DSP
//     multiplier lanes (reused across 1D 1-ch/4-ch Stem, DWS-TCN, Bi-MinGRU
//     projections & convex lerp recurrence, 2D-CNN, and FC1/FC2). Zero LUT ROMs.
//   - 2 x 8 KB (`1024 x 64-bit` = 4 + 4 = 8 BSRAMs) ping-pong feature-map RAMs
//     + 1 bias BSRAM (`32 x 64-bit`) + 128 B FF-register kernel scratchpad.
//   - Exposes `fc1_flat[383:0]` (48 x uint8) and `tile_mode[7:0]` (zero BSRAMs).
//   - Demand-gated BSRAM `re`/`we`, zero latches, zero reset on datapath FFs.
// =============================================================================
module cnn_engine (
    input  wire               sys_clk,
    input  wire               rst_n,

    input  wire               start,
    output wire               busy,
    output reg                done,

    // Tap 1: External raw waveform BSRAM read port (2048x16, 1-cycle sync read)
    output reg                raw_rd_en,
    output reg  [10:0]        raw_rd_addr,
    input  wire signed [15:0] raw_rd_data,

    // Tap 2: External spectrogram BSRAM read port (1024x8, 1-cycle sync read)
    output reg                spec_rd_en,
    output reg  [9:0]         spec_rd_addr,
    input  wire [7:0]         spec_rd_data,

    // External 26,624 B (in 32 KB cache) weight tile BSRAM read port (1-cycle sync read)
    output reg                wgt_rd_en,
    output reg  [14:0]        wgt_rd_addr,
    input  wire [63:0]        wgt_rd_data,

    // Classification, OOD confidence, and AE350 co-processing outputs
    output reg  [2:0]         class_out,
    output reg  signed [7:0]  max_score,
    output reg  [47:0]        logits_flat,
    output reg  [7:0]         top1_top2_margin,
    output wire [383:0]       fc1_flat,
    output wire [7:0]         tile_mode
);

// ── Sequential Operation Table (0..18) ────────────────────────────────────────
localparam [4:0]
    OP_STEM_G0    = 5'd0,
    OP_STEM_G1    = 5'd1,
    OP_DW1        = 5'd2,
    OP_PW1        = 5'd3,
    OP_DW2        = 5'd4,
    OP_PW2_RES    = 5'd5,
    OP_DW3        = 5'd6,
    OP_PW3        = 5'd7,
    OP_DW4        = 5'd8,
    OP_PW4_RES    = 5'd9,
    OP_POOL_TCN   = 5'd10,
    OP_MINGRU_FWD = 5'd11,
    OP_MINGRU_BWD = 5'd12,
    OP_C2D1       = 5'd13,
    OP_DW2D2      = 5'd14,
    OP_PW2D2      = 5'd15,
    OP_POOL_2D    = 5'd16,
    OP_FC1        = 5'd17,
    OP_FC2        = 5'd18;

// ── Top Engine FSM States ─────────────────────────────────────────────────────
localparam [3:0]
    S_IDLE       = 4'd0,
    S_INIT       = 4'd1,
    S_SETUP_OP   = 4'd2,
    S_LOAD_BIAS  = 4'd3,
    S_LOAD_KBUF  = 4'd4,
    S_RUN_SPAT   = 4'd5,
    S_PRE_SKIP   = 4'd6,
    S_RUN_DOT    = 4'd7,
    S_WAIT_PIPE  = 4'd8,
    S_MINGRU     = 4'd9,
    S_POOL_SCAN  = 4'd10,
    S_ARGMAX     = 4'd11;

// ── MinGRU Sub-States ─────────────────────────────────────────────────────────
localparam [2:0]
    MG_LOAD_B = 3'd0,
    MG_PROJ_Z = 3'd1,
    MG_WAIT_Z = 3'd2,
    MG_PROJ_H = 3'd3,
    MG_WAIT_H = 3'd4,
    MG_LERP   = 3'd5,
    MG_COMMIT = 3'd6;

// ── Pool-Scan Sub-States ──────────────────────────────────────────────────────
localparam [1:0]
    PS_READ   = 2'd0,
    PS_WR_MAX = 2'd1,
    PS_WR_AVG = 2'd2;

// ── Exact Bit-Exact Integer Quantization Helpers ──────────────────────────────
function [7:0] relu_u8;
    input signed [31:0] acc;
    input [4:0]         sh;
    reg signed [31:0]   s;
    begin
        s = acc >>> sh;
        if (s <= 32'sd0)       relu_u8 = 8'd0;
        else if (s > 32'sd127) relu_u8 = 8'd127;
        else                   relu_u8 = s[7:0];
    end
endfunction

function signed [7:0] clip_i8;
    input signed [31:0] acc;
    input [4:0]         sh;
    reg signed [31:0]   s;
    begin
        s = acc >>> sh;
        if (s > 32'sd127)       clip_i8 = 8'sd127;
        else if (s < -32'sd127) clip_i8 = -8'sd127;
        else                    clip_i8 = s[7:0];
    end
endfunction

function [7:0] gate_u8;
    input signed [31:0] acc;
    input [4:0]         sh;
    reg signed [31:0]   s;
    reg signed [32:0]   g;
    begin
        s = acc >>> sh;
        g = {s[31], s} + 33'sd64;
        if (g <= 33'sd0)       gate_u8 = 8'd0;
        else if (g > 33'sd128) gate_u8 = 8'd128;
        else                   gate_u8 = g[7:0];
    end
endfunction

function [7:0] res_add_u8;
    input [7:0]        skip_u;
    input signed [7:0] delta_s;
    reg signed [9:0]   sum_s;
    begin
        sum_s = $signed({2'b00, skip_u}) + {{2{delta_s[7]}}, delta_s};
        if (sum_s <= 10'sd0)       res_add_u8 = 8'd0;
        else if (sum_s > 10'sd127) res_add_u8 = 8'd127;
        else                       res_add_u8 = sum_s[7:0];
    end
endfunction

// ── Control Registers (synchronous reset) ─────────────────────────────────────
reg [3:0] state;
reg [4:0] op_id;
reg [2:0] grp_idx;
reg [5:0] sub_cnt;

// Spatial conv loop counters
reg [8:0] sp_p;
reg [1:0] sp_d;
reg [3:0] sp_k;

// Kernel-buffer preload counters
reg [3:0] kb_k;
reg [2:0] kb_l;
reg       kb_v_r;

// Dot-product loop counters
reg [7:0] dt_p;
reg [2:0] dt_og;
reg [1:0] dt_d;
reg [2:0] dt_lane;
reg [5:0] dt_ig;

// MinGRU counters
reg [2:0] mg_sub;
reg [1:0] mg_hg;
reg [2:0] mg_hlane;
reg [5:0] mg_step;
reg [2:0] mg_cnt;

// Pool-scan counters
reg [1:0] ps_sub;
reg [2:0] ps_grp;
reg [6:0] ps_step;

// Argmax counter
reg [2:0] arg_cnt;

// Pipeline valid flags (synchronous reset)
reg sp_v1, sp_v2, sp_v3, sp_v4;
reg dt_v1, dt_v2, dt_v3a, dt_v3b, dt_v4, dt_v5;
reg wb_we_a;
reg wb_we_b;

assign busy = (state != S_IDLE);

// ── Datapath Registers (NO reset — optimal LUT/FF/DSP packing) ────────────────
reg [4:0]  shift_tbl [0:19];
reg [2:0]  active_classes_r;
reg [1:0]  mode_in_ch_r;
reg        ch_pool_2d_r;
reg [4:0]  flag_active_classes_r;
reg [63:0] fc1_r [0:5];

wire stem_4ch_w = (mode_in_ch_r == 2'd2);

assign fc1_flat  = {fc1_r[5], fc1_r[4], fc1_r[3], fc1_r[2], fc1_r[1], fc1_r[0]};
assign tile_mode = {2'b00, active_classes_r, ch_pool_2d_r, mode_in_ch_r};

// Per-operation configuration decoded in S_SETUP_OP
reg        op_is_spatial;
reg        op_is_res;
reg        op_wb_to_b;
reg [2:0]  op_num_grps;
reg [8:0]  op_t_last;
reg [1:0]  op_pool_last;
reg [3:0]  op_k_last;
reg [5:0]  op_gin_last;
reg [2:0]  op_lane_last;
reg [5:0]  op_bias_qwords;
(* syn_maxfan = 16 *) reg [4:0]  sp_shift_r;
(* syn_maxfan = 16 *) reg [4:0]  sp_shift_k3_r;
(* syn_maxfan = 16 *) reg [4:0]  dt_shift_r;
reg [14:0] op_w_base;

// Bias & kernel-preload pointers
reg [14:0] b_ptr_r;
reg [14:0] kb_g_base_r;
reg [14:0] kb_l_ptr_r;
reg [2:0]  kb_byte_sel_r;
reg        kb_zero_r;
reg        kb_last_l_r;
reg [3:0]  kb_waddr_r;
reg [55:0] kbuf_pack_r;
reg signed [31:0] b_lane_r [0:7];

// Dot / MinGRU weight pointers & residual skip holding regs
reg [14:0] w_og_base_r;
reg [14:0] w_ptr_r;
reg [14:0] mg_wz_ptr_r;
reg [14:0] mg_wh_ptr_r;
reg [63:0] skip0_r;
reg [63:0] skip1_r;

// Unified 8-DSP Multiplier Stage Registers (`16 x 8 -> 24` signed, NO reset)
reg signed [15:0] mul_a_r [0:7];
reg signed [7:0]  mul_b_r [0:7];
reg signed [23:0] mul_p_r [0:7];

// Spatial pipeline metadata & accumulators
reg        sp_oob_1;
reg        sp_first_1, sp_first_2, sp_first_3;
reg        sp_last_1,  sp_last_2,  sp_last_3;
reg        sp_pf_1,    sp_pf_2,    sp_pf_3,    sp_pf_4;
reg        sp_pl_1,    sp_pl_2,    sp_pl_3,    sp_pl_4;
reg [9:0]  sp_wa_1,    sp_wa_2,    sp_wa_3,    sp_wa_4;
reg signed [31:0] sp_acc_r  [0:7];
reg signed [31:0] sp_acc4_r [0:7];
reg [7:0]         sp_pool_r [0:7];

// Dot-product / MinGRU reduction pipeline metadata & accumulators
reg        dt_first_1, dt_first_2, dt_first_3a, dt_first_3b;
reg        dt_last_1,  dt_last_2,  dt_last_3a,  dt_last_3b;
reg        dt_oc_lsb_1;
reg        dt_use_mg_b_1;
reg [2:0]  dt_lane_1,  dt_lane_2,  dt_lane_3a,  dt_lane_3b,  dt_lane_4,  dt_lane_5;
reg [1:0]  dt_d_1,     dt_d_2,     dt_d_3a,     dt_d_3b,     dt_d_4,     dt_d_5;
reg        dt_gdone_1, dt_gdone_2, dt_gdone_3a, dt_gdone_3b, dt_gdone_4, dt_gdone_5;
reg [9:0]  dt_wa_1,    dt_wa_2,    dt_wa_3a,    dt_wa_3b,    dt_wa_4,    dt_wa_5;
reg signed [31:0] dt_bias_2, dt_bias_3a, dt_bias_3b;
reg signed [26:0] quad_sum_r [0:1];
reg signed [31:0] dot_acc_r;
reg signed [31:0] dot_acc4_r;
reg signed [7:0]  dt_clip4_r;
reg [7:0]         dt_relu4_r;
reg [7:0]         dt_skip4_r;
reg [7:0]         out_pack_r [0:7];

// MinGRU datapath registers
reg signed [31:0] mg_bz_r;
reg signed [31:0] mg_bh_r;
reg signed [31:0] mg_cur_b_r;
reg [7:0]         mg_z_r;
reg signed [7:0]  mg_ht_r;
reg signed [7:0]  gru_state_r;
reg [7:0]         gru_max_cur;
reg [13:0]        gru_sum_cur;
reg [7:0]         mg_pack_max [0:7];
reg [7:0]         mg_pack_avg [0:7];

// Pool-scan 8-lane accumulators
reg [7:0]  ps_max_r [0:7];
reg [11:0] ps_sum_r [0:7];

// Writeback staging registers (`FM_A` / `FM_B`)
reg [9:0]  wb_addr_r;
reg [63:0] wb_data_r;

// FC2 logits & Argmax/Margin scratchpad
reg signed [7:0] logits_r [0:5];
reg [2:0]        best_idx_r;
reg signed [7:0] best_val_r;
reg signed [8:0] top1_r;
reg signed [8:0] top2_r;

// ── Internal BSRAMs (4 + 4 + 2 = 10 BSRAMs; 128 B kernel scratch in FFs) ─────
reg         fm_a_re;
reg  [9:0]  fm_a_raddr;
wire [63:0] fm_a_rdata;

reg         fm_b_re;
reg  [9:0]  fm_b_raddr;
wire [63:0] fm_b_rdata;

reg         bias_we;
reg  [4:0]  bias_waddr;
reg  [63:0] bias_wdata;
reg         bias_re;
reg  [4:0]  bias_raddr;
wire [63:0] bias_rdata;

reg         kbuf_we;
reg  [3:0]  kbuf_waddr;
reg  [63:0] kbuf_wdata;
reg         kbuf_re;
reg  [3:0]  kbuf_raddr;
wire [63:0] kbuf_rdata;

sdp_ram #(.DATA_W(64), .DEPTH(1024), .ADDR_W(10)) u_fm_a (
    .clk(sys_clk), .we(wb_we_a), .waddr(wb_addr_r), .wdata(wb_data_r),
    .re(fm_a_re), .raddr(fm_a_raddr), .rdata(fm_a_rdata)
);

sdp_ram #(.DATA_W(64), .DEPTH(1024), .ADDR_W(10)) u_fm_b (
    .clk(sys_clk), .we(wb_we_b), .waddr(wb_addr_r), .wdata(wb_data_r),
    .re(fm_b_re), .raddr(fm_b_raddr), .rdata(fm_b_rdata)
);

sdp_ram #(.DATA_W(64), .DEPTH(32), .ADDR_W(5)) u_bias_ram (
    .clk(sys_clk), .we(bias_we), .waddr(bias_waddr), .wdata(bias_wdata),
    .re(bias_re), .raddr(bias_raddr), .rdata(bias_rdata)
);

// H3: 16 x 64 (128 B) kernel scratchpad in registers (-2 SDPB BSRAMs)
(* syn_ramstyle = "registers" *) reg [63:0] kbuf_mem [0:15];
reg [63:0] kbuf_rdata_r;
assign kbuf_rdata = kbuf_rdata_r;

always @(posedge sys_clk) begin
    if (kbuf_we) begin
        kbuf_mem[kbuf_waddr] <= kbuf_wdata;
    end
    if (kbuf_re) begin
        kbuf_rdata_r <= kbuf_mem[kbuf_raddr];
    end
end

// ── Spatial Coordinate & Address Helpers (multiplier-free) ────────────────────
function [9:0] mul6_add3;
    input [5:0] t;
    input [2:0] g;
    begin
        mul6_add3 = {2'd0, t, 2'b00} + {3'd0, t, 1'b0} + {7'd0, g};
    end
endfunction

// Decode 0..8 -> (ky, kx) in {0..2}x{0..2}
reg [1:0] sp_ky_w;
reg [1:0] sp_kx_w;
always @(*) begin
    case (sp_k)
        4'd0: begin sp_ky_w = 2'd0; sp_kx_w = 2'd0; end
        4'd1: begin sp_ky_w = 2'd0; sp_kx_w = 2'd1; end
        4'd2: begin sp_ky_w = 2'd0; sp_kx_w = 2'd2; end
        4'd3: begin sp_ky_w = 2'd1; sp_kx_w = 2'd0; end
        4'd4: begin sp_ky_w = 2'd1; sp_kx_w = 2'd1; end
        4'd5: begin sp_ky_w = 2'd1; sp_kx_w = 2'd2; end
        4'd6: begin sp_ky_w = 2'd2; sp_kx_w = 2'd0; end
        4'd7: begin sp_ky_w = 2'd2; sp_kx_w = 2'd1; end
        default: begin sp_ky_w = 2'd2; sp_kx_w = 2'd2; end
    endcase
end

wire [9:0] sp_ts_stem_w = {sp_p[8:0], sp_d[0]};
wire signed [12:0] stem0_inx_w     = $signed({2'b00, sp_ts_stem_w, 1'b0}) + $signed({9'd0, sp_k}) - 13'sd3;
wire signed [12:0] stem1_inx_w     = $signed({2'b00, sp_ts_stem_w, 1'b0}) + $signed({9'd0, sp_k}) - 13'sd7;
wire signed [12:0] stem0_4ch_inx_w = $signed({4'd0, sp_p[8:0]}) + $signed({11'd0, sp_k[3:2]}) - 13'sd1;
wire signed [12:0] stem1_4ch_inx_w = $signed({4'd0, sp_p[8:0]}) + $signed({10'd0, sp_k[3:2], 1'b0}) - 13'sd2;
wire signed [12:0] dw1_inx_w       = $signed({4'd0, sp_p[8:0]}) + $signed({9'd0, sp_k})          - 13'sd3;
wire signed [12:0] dw2_inx_w       = $signed({5'd0, sp_p[7:0]}) + $signed({8'd0, sp_k, 1'b0})    - 13'sd6;
wire signed [12:0] dw3_inx_w       = $signed({6'd0, sp_p[6:0]}) + $signed({7'd0, sp_k, 2'b00})   - 13'sd12;
wire signed [12:0] dw4_inx_w       = $signed({7'd0, sp_p[5:0]}) + $signed({6'd0, sp_k, 3'b000})  - 13'sd16;

wire signed [5:0] c2d1_iny_w   = $signed({1'b0, sp_p[7:4], sp_d[1]}) + $signed({4'd0, sp_ky_w}) - 6'sd1;
wire signed [5:0] c2d1_inx_w   = $signed({1'b0, sp_p[3:0], sp_d[0]}) + $signed({4'd0, sp_kx_w}) - 6'sd1;
wire signed [5:0] dw2d_iny_w   = $signed({2'b00, sp_p[7:4]})         + $signed({4'd0, sp_ky_w}) - 6'sd1;
wire signed [5:0] dw2d_inx_w   = $signed({2'b00, sp_p[3:0]})         + $signed({4'd0, sp_kx_w}) - 6'sd1;

reg        sp_oob_w;
reg [10:0] sp_raw_addr_w;
reg [9:0]  sp_spec_addr_w;
reg [9:0]  sp_fma_raddr_w;
reg [9:0]  sp_dst_addr_w;

always @(*) begin
    sp_oob_w       = 1'b0;
    sp_raw_addr_w  = 11'd0;
    sp_spec_addr_w = 10'd0;
    sp_fma_raddr_w = 10'd0;
    sp_dst_addr_w  = 10'd0;

    case (op_id)
        OP_STEM_G0: begin
            sp_oob_w      = stem_4ch_w ? (stem0_4ch_inx_w[12] || (|stem0_4ch_inx_w[11:9])) :
                                         (stem0_inx_w[12] || (|stem0_inx_w[11]));
            sp_raw_addr_w = stem_4ch_w ? {sp_k[1:0], stem0_4ch_inx_w[8:0]} : stem0_inx_w[10:0];
            sp_dst_addr_w = {sp_p[8:0], 1'b0};
        end
        OP_STEM_G1: begin
            sp_oob_w      = stem_4ch_w ? (stem1_4ch_inx_w[12] || (|stem1_4ch_inx_w[11:9])) :
                                         (stem1_inx_w[12] || (|stem1_inx_w[11]));
            sp_raw_addr_w = stem_4ch_w ? {sp_k[1:0], stem1_4ch_inx_w[8:0]} : stem1_inx_w[10:0];
            sp_dst_addr_w = {sp_p[8:0], 1'b1};
        end
        OP_DW1: begin
            sp_oob_w       = dw1_inx_w[12] || (|dw1_inx_w[11:9]);
            sp_fma_raddr_w = {dw1_inx_w[8:0], grp_idx[0]};
            sp_dst_addr_w  = {sp_p[8:0], grp_idx[0]};
        end
        OP_DW2: begin
            sp_oob_w       = dw2_inx_w[12] || (|dw2_inx_w[11:8]);
            sp_fma_raddr_w = {dw2_inx_w[7:0], grp_idx[1:0]};
            sp_dst_addr_w  = {sp_p[7:0], grp_idx[1:0]};
        end
        OP_DW3: begin
            sp_oob_w       = dw3_inx_w[12] || (|dw3_inx_w[11:7]);
            sp_fma_raddr_w = {1'b0, dw3_inx_w[6:0], grp_idx[1:0]};
            sp_dst_addr_w  = {1'b0, sp_p[6:0], grp_idx[1:0]};
        end
        OP_DW4: begin
            sp_oob_w       = dw4_inx_w[12] || (|dw4_inx_w[11:6]);
            sp_fma_raddr_w = mul6_add3(dw4_inx_w[5:0], grp_idx);
            sp_dst_addr_w  = mul6_add3(sp_p[5:0], grp_idx);
        end
        OP_C2D1: begin
            sp_oob_w       = c2d1_iny_w[5] || c2d1_inx_w[5];
            sp_spec_addr_w = {c2d1_iny_w[4:0], c2d1_inx_w[4:0]};
            sp_dst_addr_w  = {2'd0, sp_p[7:0]};
        end
        default: begin // OP_DW2D2
            sp_oob_w       = (dw2d_iny_w[5:4] != 2'b00) || (dw2d_inx_w[5:4] != 2'b00);
            sp_fma_raddr_w = {2'd0, dw2d_iny_w[3:0], dw2d_inx_w[3:0]};
            sp_dst_addr_w  = {2'd0, sp_p[7:0]};
        end
    endcase
end

// ── Dot-Product Input / Output Address Helpers ────────────────────────────────
reg [9:0] dt_in_addr_w;
reg [9:0] dt_dst_addr_w;
wire [5:0] dt_oc_w = {dt_og, dt_lane};

always @(*) begin
    dt_in_addr_w  = 10'd0;
    dt_dst_addr_w = 10'd0;

    case (op_id)
        OP_PW1: begin
            dt_in_addr_w  = {dt_p[7:0], dt_d[0], dt_ig[0]};
            dt_dst_addr_w = {dt_p[7:0], dt_og[1:0]};
        end
        OP_PW2_RES: begin
            dt_in_addr_w  = {dt_p[6:0], dt_d[0], dt_ig[1:0]};
            dt_dst_addr_w = {1'b0, dt_p[6:0], dt_og[1:0]};
        end
        OP_PW3: begin
            dt_in_addr_w  = {1'b0, dt_p[5:0], dt_d[0], dt_ig[1:0]};
            dt_dst_addr_w = mul6_add3(dt_p[5:0], dt_og);
        end
        OP_PW4_RES: begin
            dt_in_addr_w  = mul6_add3(dt_p[5:0], dt_ig[2:0]);
            dt_dst_addr_w = mul6_add3(dt_p[5:0], dt_og);
        end
        OP_PW2D2: begin
            dt_in_addr_w  = {2'd0, dt_p[5:3], dt_d[1], dt_p[2:0], dt_d[0]};
            dt_dst_addr_w = {3'd0, dt_p[5:0], dt_og[0]};
        end
        OP_FC1: begin
            dt_in_addr_w  = 10'd960 + {4'd0, dt_ig};
            dt_dst_addr_w = 10'd960 + {7'd0, dt_og};
        end
        default: begin // OP_FC2
            dt_in_addr_w  = 10'd960 + {4'd0, dt_ig};
            dt_dst_addr_w = 10'd0;
        end
    endcase
end

// Kernel preload byte address helper
reg        kb_zero_w;
reg [14:0] kb_addr_w;
always @(*) begin
    kb_zero_w = 1'b0;
    kb_addr_w = kb_l_ptr_r;
    if ((op_id == OP_STEM_G0) && !stem_4ch_w) begin
        if (kb_l < 3'd4) begin
            if ((kb_k >= 4'd2) && (kb_k <= 4'd4)) begin
                kb_zero_w = 1'b0;
                kb_addr_w = {11'd0, kb_l, 1'b0} + {12'd0, kb_l} + {11'd0, (kb_k - 4'd2)};
            end else begin
                kb_zero_w = 1'b1;
                kb_addr_w = 15'd0;
            end
        end else begin
            kb_zero_w = 1'b0;
            kb_addr_w = 15'd12 + ({10'd0, (kb_l - 3'd4), 2'b00} + {11'd0, (kb_l - 3'd4), 1'b0} + {12'd0, (kb_l - 3'd4)}) + {11'd0, kb_k};
        end
    end
end

// MinGRU active time index & hidden index
wire       mg_is_bwd_w = (op_id == OP_MINGRU_BWD);
wire [5:0] mg_t_w      = mg_is_bwd_w ? (6'd63 - mg_step) : mg_step;
wire [4:0] mg_h_w      = {mg_hg, mg_hlane};
wire [5:0] mg_h_bh_w   = {1'b0, mg_h_w} + 6'd24;

// ── Combinational BSRAM Read-Port Muxes ───────────────────────────────────────
always @(*) begin
    raw_rd_en    = 1'b0;
    raw_rd_addr  = 11'd0;
    spec_rd_en   = 1'b0;
    spec_rd_addr = 10'd0;
    wgt_rd_en    = 1'b0;
    wgt_rd_addr  = 15'd0;
    fm_a_re      = 1'b0;
    fm_a_raddr   = 10'd0;
    fm_b_re      = 1'b0;
    fm_b_raddr   = 10'd0;
    bias_re      = 1'b0;
    bias_raddr   = 5'd0;
    kbuf_re      = 1'b0;
    kbuf_raddr   = 4'd0;

    case (state)
        S_INIT: begin
            case (sub_cnt[2:0])
                3'd0: begin wgt_rd_en = 1'b1; wgt_rd_addr = 15'd26536; end
                3'd1: begin wgt_rd_en = 1'b1; wgt_rd_addr = 15'd26544; end
                3'd2: begin wgt_rd_en = 1'b1; wgt_rd_addr = 15'd26552; end
                3'd3: begin wgt_rd_en = 1'b1; wgt_rd_addr = 15'd26616; end
                default: ;
            endcase
        end

        S_LOAD_BIAS: begin
            if (sub_cnt < op_bias_qwords) begin
                wgt_rd_en   = 1'b1;
                wgt_rd_addr = b_ptr_r;
            end
        end

        S_LOAD_KBUF: begin
            if (kb_k <= op_k_last) begin
                wgt_rd_en   = !kb_zero_w;
                wgt_rd_addr = kb_addr_w;
            end
        end

        S_RUN_SPAT: begin
            kbuf_re    = 1'b1;
            kbuf_raddr = sp_k;
            if (!sp_oob_w) begin
                if ((op_id == OP_STEM_G0) || (op_id == OP_STEM_G1)) begin
                    raw_rd_en   = 1'b1;
                    raw_rd_addr = sp_raw_addr_w;
                end else if (op_id == OP_C2D1) begin
                    spec_rd_en   = 1'b1;
                    spec_rd_addr = sp_spec_addr_w;
                end else begin
                    fm_a_re    = 1'b1;
                    fm_a_raddr = sp_fma_raddr_w;
                end
            end
        end

        S_PRE_SKIP: begin
            if (sub_cnt == 6'd0) begin
                fm_a_re    = 1'b1;
                fm_a_raddr = (op_id == OP_PW2_RES) ? {dt_p[6:0], 1'b0, dt_og[1:0]} :
                                                     mul6_add3(dt_p[5:0], dt_og);
            end else if ((sub_cnt == 6'd1) && (op_id == OP_PW2_RES)) begin
                fm_a_re    = 1'b1;
                fm_a_raddr = {dt_p[6:0], 1'b1, dt_og[1:0]};
            end
        end

        S_RUN_DOT: begin
            wgt_rd_en   = 1'b1;
            wgt_rd_addr = w_ptr_r;
            if (dt_ig == 6'd0) begin
                bias_re    = 1'b1;
                bias_raddr = dt_oc_w[5:1];
            end
            if (op_id == OP_FC2) begin
                fm_a_re    = 1'b1;
                fm_a_raddr = dt_in_addr_w;
            end else begin
                fm_b_re    = 1'b1;
                fm_b_raddr = dt_in_addr_w;
            end
        end

        S_MINGRU: begin
            case (mg_sub)
                MG_LOAD_B: begin
                    if (mg_cnt == 3'd0) begin
                        bias_re    = 1'b1;
                        bias_raddr = {1'b0, mg_h_w[4:1]};
                    end else if (mg_cnt == 3'd1) begin
                        bias_re    = 1'b1;
                        bias_raddr = mg_h_bh_w[5:1];
                    end
                end
                MG_PROJ_Z: begin
                    fm_a_re     = 1'b1;
                    fm_a_raddr  = mul6_add3(mg_t_w, mg_cnt);
                    wgt_rd_en   = 1'b1;
                    wgt_rd_addr = mg_wz_ptr_r + {9'd0, mg_cnt, 3'b000};
                end
                MG_PROJ_H: begin
                    fm_a_re     = 1'b1;
                    fm_a_raddr  = mul6_add3(mg_t_w, mg_cnt);
                    wgt_rd_en   = 1'b1;
                    wgt_rd_addr = mg_wh_ptr_r + {9'd0, mg_cnt, 3'b000};
                end
                default: ;
            endcase
        end

        S_POOL_SCAN: begin
            if (ps_sub == PS_READ) begin
                if ((op_id == OP_POOL_TCN) && !ps_step[6]) begin
                    fm_a_re    = 1'b1;
                    fm_a_raddr = mul6_add3(ps_step[5:0], ps_grp);
                end else if ((op_id == OP_POOL_2D) && !ps_step[4]) begin
                    fm_a_re    = 1'b1;
                    fm_a_raddr = ch_pool_2d_r ?
                                 {3'd0, ps_grp[2:1], ps_step[3:0], ps_grp[0]} :
                                 {3'd0, ps_step[3:1], ps_grp[2:1], ps_step[0], ps_grp[0]};
                end
            end
        end

        default: ;
    endcase
end

// ── Shared 8-Lane DSP Multiplier Array (ONLY 8 Multipliers in Engine!) ────────
wire signed [23:0] mul_prod_w [0:7];
genvar ml;
generate
    for (ml = 0; ml < 8; ml = ml + 1) begin : g_dsp_lane
        /* verilator lint_off WIDTHEXPAND */
        assign mul_prod_w[ml] = mul_a_r[ml] * mul_b_r[ml];
        /* verilator lint_on WIDTHEXPAND */
    end
endgenerate

// Balanced 8-way adder tree for dot-product & MinGRU
wire signed [24:0] pair0_w = {mul_p_r[0][23], mul_p_r[0]} + {mul_p_r[1][23], mul_p_r[1]};
wire signed [24:0] pair1_w = {mul_p_r[2][23], mul_p_r[2]} + {mul_p_r[3][23], mul_p_r[3]};
wire signed [24:0] pair2_w = {mul_p_r[4][23], mul_p_r[4]} + {mul_p_r[5][23], mul_p_r[5]};
wire signed [24:0] pair3_w = {mul_p_r[6][23], mul_p_r[6]} + {mul_p_r[7][23], mul_p_r[7]};

wire signed [26:0] quad0_w = {{2{pair0_w[24]}}, pair0_w} + {{2{pair1_w[24]}}, pair1_w};
wire signed [26:0] quad1_w = {{2{pair2_w[24]}}, pair2_w} + {{2{pair3_w[24]}}, pair3_w};

wire signed [31:0] sum8_w        = {{5{quad_sum_r[0][26]}}, quad_sum_r[0]} + {{5{quad_sum_r[1][26]}}, quad_sum_r[1]};
wire signed [31:0] dot_acc_next  = (dt_first_3b ? dt_bias_3b : dot_acc_r) + sum8_w;

wire signed [31:0] lerp_sum_w    = {{8{mul_p_r[0][23]}}, mul_p_r[0]} + {{8{mul_p_r[1][23]}}, mul_p_r[1]} + 32'sd64;
/* verilator lint_off UNUSEDSIGNAL */
wire signed [31:0] lerp_shift_w  = lerp_sum_w >>> 7;
/* verilator lint_on UNUSEDSIGNAL */
wire        [7:0]  lerp_relu_w   = lerp_shift_w[31] ? 8'd0 : lerp_shift_w[7:0];

// Spatial Stage-4 post-process combinational wires
wire [7:0] sp_pooled_w [0:7];
generate
    for (ml = 0; ml < 8; ml = ml + 1) begin : g_sp_post
        wire [4:0] lane_sh_w = ((op_id == OP_STEM_G0) && !stem_4ch_w && (ml < 4)) ? sp_shift_k3_r : sp_shift_r;
        wire [7:0] rv_w      = relu_u8(sp_acc4_r[ml], lane_sh_w);
        assign sp_pooled_w[ml] = sp_pf_4 ? rv_w : ((rv_w > sp_pool_r[ml]) ? rv_w : sp_pool_r[ml]);
    end
endgenerate

// Dot Stage-4 (barrel shift + clamp) -> Stage-5 (residual add + max-pool)
wire       [63:0] dt_skip_word_w = dt_d_4[0] ? skip1_r : skip0_r;
wire        [7:0] dt_skip_byte_w = dt_skip_word_w[{dt_lane_4, 3'b000} +: 8];
wire signed [7:0] dt_clip_w      = clip_i8(dot_acc4_r, dt_shift_r);
wire        [7:0] dt_relu_w      = relu_u8(dot_acc4_r, dt_shift_r);
wire        [7:0] dt_val5_w      = op_is_res ? res_add_u8(dt_skip4_r, dt_clip4_r) : dt_relu4_r;
wire        [7:0] dt_pooled5_w   = (dt_d_5 == 2'd0) ? dt_val5_w :
                                   ((dt_val5_w > out_pack_r[dt_lane_5]) ? dt_val5_w : out_pack_r[dt_lane_5]);

wire pipe_empty_w = !sp_v1 && !sp_v2 && !sp_v3 && !sp_v4 &&
                    !dt_v1 && !dt_v2 && !dt_v3a && !dt_v3b && !dt_v4 && !dt_v5 &&
                    !wb_we_a && !wb_we_b;

wire dt_last_p_w = ((op_id == OP_PW1)     && (dt_p == 8'd255)) ||
                   ((op_id == OP_PW2_RES) && (dt_p == 8'd127)) ||
                   (((op_id == OP_PW3) || (op_id == OP_PW4_RES) || (op_id == OP_PW2D2)) && (dt_p == 8'd63)) ||
                   ((op_id == OP_FC1) || (op_id == OP_FC2));

// ── Control FSM & Pipeline Valid Advancement (synchronous reset) ──────────────
always @(posedge sys_clk) begin
    if (!rst_n) begin
        state   <= S_IDLE;
        op_id   <= OP_STEM_G0;
        grp_idx <= 3'd0;
        sub_cnt <= 6'd0;
        sp_p    <= 9'd0;
        sp_d    <= 2'd0;
        sp_k    <= 4'd0;
        kb_k    <= 4'd0;
        kb_l    <= 3'd0;
        kb_v_r  <= 1'b0;
        dt_p    <= 8'd0;
        dt_og   <= 3'd0;
        dt_d    <= 2'd0;
        dt_lane <= 3'd0;
        dt_ig   <= 6'd0;
        mg_sub  <= MG_LOAD_B;
        mg_hg   <= 2'd0;
        mg_hlane<= 3'd0;
        mg_step <= 6'd0;
        mg_cnt  <= 3'd0;
        ps_sub  <= PS_READ;
        ps_grp  <= 3'd0;
        ps_step <= 7'd0;
        arg_cnt <= 3'd0;
        sp_v1   <= 1'b0; sp_v2 <= 1'b0; sp_v3 <= 1'b0; sp_v4 <= 1'b0;
        dt_v1   <= 1'b0; dt_v2 <= 1'b0; dt_v3a<= 1'b0; dt_v3b<= 1'b0; dt_v4 <= 1'b0; dt_v5 <= 1'b0;
        wb_we_a <= 1'b0;
        wb_we_b <= 1'b0;
        done    <= 1'b0;
    end else begin
        done    <= 1'b0;
        wb_we_a <= 1'b0;
        wb_we_b <= 1'b0;
        kb_v_r  <= (state == S_LOAD_KBUF) && (kb_k <= op_k_last);

        // Advance spatial pipeline valids
        sp_v1 <= (state == S_RUN_SPAT);
        sp_v2 <= sp_v1;
        sp_v3 <= sp_v2;
        sp_v4 <= sp_v3 && sp_last_3;

        // Advance dot-product / MinGRU projection pipeline valids
        dt_v1  <= (state == S_RUN_DOT) ||
                  ((state == S_MINGRU) && ((mg_sub == MG_PROJ_Z) || (mg_sub == MG_PROJ_H)));
        dt_v2  <= dt_v1;
        dt_v3a <= dt_v2;
        dt_v3b <= dt_v3a;
        dt_v4  <= dt_v3b && dt_last_3b && (state != S_MINGRU);
        dt_v5  <= dt_v4;

        // Stage 4/5 -> FM writeback strobes
        if (sp_v4 && sp_pl_4) begin
            if (op_wb_to_b) wb_we_b <= 1'b1;
            else            wb_we_a <= 1'b1;
        end
        if (dt_v5 && (op_id != OP_FC2) && dt_gdone_5) begin
            wb_we_a <= 1'b1;
        end

        case (state)
            S_IDLE: begin
                if (start) begin
                    state   <= S_INIT;
                    sub_cnt <= 6'd0;
                end
            end

            S_INIT: begin
                if (sub_cnt == 6'd4) begin
                    op_id   <= OP_STEM_G0;
                    grp_idx <= 3'd0;
                    sub_cnt <= 6'd0;
                    state   <= S_SETUP_OP;
                end else begin
                    sub_cnt <= sub_cnt + 6'd1;
                end
            end

            S_SETUP_OP: begin
                sub_cnt <= 6'd0;
                if ((op_id == OP_POOL_TCN) || (op_id == OP_POOL_2D)) begin
                    ps_sub  <= PS_READ;
                    ps_grp  <= 3'd0;
                    ps_step <= 7'd0;
                    state   <= S_POOL_SCAN;
                end else begin
                    state <= S_LOAD_BIAS;
                end
            end

            S_LOAD_BIAS: begin
                if (sub_cnt == op_bias_qwords) begin
                    sub_cnt <= 6'd0;
                    if (op_is_spatial) begin
                        kb_k  <= 4'd0;
                        kb_l  <= 3'd0;
                        state <= S_LOAD_KBUF;
                    end else if ((op_id == OP_MINGRU_FWD) || (op_id == OP_MINGRU_BWD)) begin
                        mg_sub   <= MG_LOAD_B;
                        mg_hg    <= 2'd0;
                        mg_hlane <= 3'd0;
                        mg_step  <= 6'd0;
                        mg_cnt   <= 3'd0;
                        state    <= S_MINGRU;
                    end else begin
                        dt_p    <= 8'd0;
                        dt_og   <= 3'd0;
                        dt_d    <= 2'd0;
                        dt_lane <= 3'd0;
                        dt_ig   <= 6'd0;
                        state   <= op_is_res ? S_PRE_SKIP : S_RUN_DOT;
                    end
                end else begin
                    sub_cnt <= sub_cnt + 6'd1;
                end
            end

            S_LOAD_KBUF: begin
                if (kb_k <= op_k_last) begin
                    if (kb_l == 3'd7) begin
                        kb_l <= 3'd0;
                        kb_k <= kb_k + 4'd1;
                    end else begin
                        kb_l <= kb_l + 3'd1;
                    end
                end else if (!kb_v_r) begin
                    sp_p  <= 9'd0;
                    sp_d  <= 2'd0;
                    sp_k  <= 4'd0;
                    state <= S_RUN_SPAT;
                end
            end

            S_RUN_SPAT: begin
                if (sp_k == op_k_last) begin
                    sp_k <= 4'd0;
                    if (sp_d == op_pool_last) begin
                        sp_d <= 2'd0;
                        if (sp_p == op_t_last) begin
                            sp_p  <= 9'd0;
                            state <= S_WAIT_PIPE;
                        end else begin
                            sp_p <= sp_p + 9'd1;
                        end
                    end else begin
                        sp_d <= sp_d + 2'd1;
                    end
                end else begin
                    sp_k <= sp_k + 4'd1;
                end
            end

            S_PRE_SKIP: begin
                if (sub_cnt == ((op_id == OP_PW2_RES) ? 6'd2 : 6'd1)) begin
                    sub_cnt <= 6'd0;
                    dt_d    <= 2'd0;
                    dt_lane <= 3'd0;
                    dt_ig   <= 6'd0;
                    state   <= S_RUN_DOT;
                end else begin
                    sub_cnt <= sub_cnt + 6'd1;
                end
            end

            S_RUN_DOT: begin
                if (dt_ig == op_gin_last) begin
                    dt_ig <= 6'd0;
                    if (dt_lane == op_lane_last) begin
                        dt_lane <= 3'd0;
                        if (dt_d == op_pool_last) begin
                            dt_d <= 2'd0;
                            if (op_is_res) begin
                                state <= S_WAIT_PIPE;
                            end else if (dt_og == (op_num_grps - 3'd1)) begin
                                dt_og <= 3'd0;
                                if (dt_last_p_w) begin
                                    dt_p  <= 8'd0;
                                    state <= S_WAIT_PIPE;
                                end else begin
                                    dt_p <= dt_p + 8'd1;
                                end
                            end else begin
                                dt_og <= dt_og + 3'd1;
                            end
                        end else begin
                            dt_d <= dt_d + 2'd1;
                        end
                    end else begin
                        dt_lane <= dt_lane + 3'd1;
                    end
                end else begin
                    dt_ig <= dt_ig + 6'd1;
                end
            end

            S_WAIT_PIPE: begin
                if (pipe_empty_w) begin
                    sub_cnt <= 6'd0;
                    if (op_is_spatial) begin
                        if (grp_idx == (op_num_grps - 3'd1)) begin
                            grp_idx <= 3'd0;
                            op_id   <= op_id + 5'd1;
                            state   <= S_SETUP_OP;
                        end else begin
                            grp_idx <= grp_idx + 3'd1;
                            state   <= S_LOAD_BIAS;
                        end
                    end else if (op_is_res) begin
                        if (dt_og == (op_num_grps - 3'd1)) begin
                            dt_og <= 3'd0;
                            if (dt_last_p_w) begin
                                dt_p  <= 8'd0;
                                op_id <= op_id + 5'd1;
                                state <= S_SETUP_OP;
                            end else begin
                                dt_p  <= dt_p + 8'd1;
                                state <= S_PRE_SKIP;
                            end
                        end else begin
                            dt_og <= dt_og + 3'd1;
                            state <= S_PRE_SKIP;
                        end
                    end else if (op_id == OP_FC2) begin
                        arg_cnt <= 3'd0;
                        state   <= S_ARGMAX;
                    end else begin
                        op_id <= op_id + 5'd1;
                        state <= S_SETUP_OP;
                    end
                end
            end

            S_MINGRU: begin
                case (mg_sub)
                    MG_LOAD_B: begin
                        if (mg_cnt == 3'd2) begin
                            mg_cnt <= 3'd0;
                            mg_sub <= MG_PROJ_Z;
                        end else begin
                            mg_cnt <= mg_cnt + 3'd1;
                        end
                    end

                    MG_PROJ_Z: begin
                        if (mg_cnt == 3'd5) begin
                            mg_cnt <= 3'd0;
                            mg_sub <= MG_WAIT_Z;
                        end else begin
                            mg_cnt <= mg_cnt + 3'd1;
                        end
                    end

                    MG_WAIT_Z: begin
                        if (!dt_v1 && !dt_v2 && !dt_v3a && !dt_v3b) begin
                            mg_cnt <= 3'd0;
                            mg_sub <= MG_PROJ_H;
                        end
                    end

                    MG_PROJ_H: begin
                        if (mg_cnt == 3'd5) begin
                            mg_cnt <= 3'd0;
                            mg_sub <= MG_WAIT_H;
                        end else begin
                            mg_cnt <= mg_cnt + 3'd1;
                        end
                    end

                    MG_WAIT_H: begin
                        if (!dt_v1 && !dt_v2 && !dt_v3a && !dt_v3b) begin
                            mg_cnt <= 3'd0;
                            mg_sub <= MG_LERP;
                        end
                    end

                    MG_LERP: begin
                        if (mg_cnt == 3'd2) begin
                            mg_cnt <= 3'd0;
                            if (mg_step == 6'd63) begin
                                mg_step <= 6'd0;
                                mg_sub  <= MG_COMMIT;
                            end else begin
                                mg_step <= mg_step + 6'd1;
                                mg_sub  <= MG_PROJ_Z;
                            end
                        end else begin
                            mg_cnt <= mg_cnt + 3'd1;
                        end
                    end

                    default: begin // MG_COMMIT
                        if (mg_hlane == 3'd7) begin
                            if (mg_cnt == 3'd0) begin
                                wb_we_b <= 1'b1;
                                mg_cnt  <= 3'd1;
                            end else begin
                                wb_we_b  <= 1'b1;
                                mg_cnt   <= 3'd0;
                                mg_hlane <= 3'd0;
                                if (mg_hg == 2'd2) begin
                                    mg_hg <= 2'd0;
                                    op_id <= op_id + 5'd1;
                                    state <= S_SETUP_OP;
                                end else begin
                                    mg_hg  <= mg_hg + 2'd1;
                                    mg_sub <= MG_LOAD_B;
                                end
                            end
                        end else begin
                            mg_hlane <= mg_hlane + 3'd1;
                            mg_cnt   <= 3'd0;
                            mg_sub   <= MG_LOAD_B;
                        end
                    end
                endcase
            end

            S_POOL_SCAN: begin
                case (ps_sub)
                    PS_READ: begin
                        if (ps_step == ((op_id == OP_POOL_TCN) ? 7'd64 : 7'd16)) begin
                            ps_sub <= PS_WR_MAX;
                        end else begin
                            ps_step <= ps_step + 7'd1;
                        end
                    end

                    PS_WR_MAX: begin
                        wb_we_b <= 1'b1;
                        if (op_id == OP_POOL_TCN) begin
                            if (ps_grp == 3'd5) begin
                                ps_grp <= 3'd0;
                                op_id  <= op_id + 5'd1;
                                state  <= S_SETUP_OP;
                            end else begin
                                ps_grp  <= ps_grp + 3'd1;
                                ps_step <= 7'd0;
                                ps_sub  <= PS_READ;
                            end
                        end else begin
                            ps_sub <= PS_WR_AVG;
                        end
                    end

                    default: begin // PS_WR_AVG (OP_POOL_2D)
                        wb_we_b <= 1'b1;
                        if (ps_grp == 3'd7) begin
                            ps_grp <= 3'd0;
                            op_id  <= op_id + 5'd1;
                            state  <= S_SETUP_OP;
                        end else begin
                            ps_grp  <= ps_grp + 3'd1;
                            ps_step <= 7'd0;
                            ps_sub  <= PS_READ;
                        end
                    end
                endcase
            end

            S_ARGMAX: begin
                if (arg_cnt == 3'd6) begin
                    done  <= 1'b1;
                    state <= S_IDLE;
                end else begin
                    arg_cnt <= arg_cnt + 3'd1;
                end
            end

            default: state <= S_IDLE;
        endcase
    end
end

// ── Datapath Register Updates (NO reset) ──────────────────────────────────────
integer dl;
wire signed [8:0] arg_v9_w   = {logits_r[arg_cnt][7], logits_r[arg_cnt]};
wire signed [8:0] arg_diff_w = top1_r - top2_r;

always @(posedge sys_clk) begin
    bias_we <= 1'b0;
    kbuf_we <= 1'b0;

    // 1. Capture 20 layer shifts, tile_mode_flags (0x67BC), & active_classes (0x67FE) in S_INIT
    if (state == S_INIT) begin
        case (sub_cnt[2:0])
            3'd1: begin
                shift_tbl[0] <= wgt_rd_data[ 4: 0]; shift_tbl[1] <= wgt_rd_data[12: 8];
                shift_tbl[2] <= wgt_rd_data[20:16]; shift_tbl[3] <= wgt_rd_data[28:24];
                shift_tbl[4] <= wgt_rd_data[36:32]; shift_tbl[5] <= wgt_rd_data[44:40];
                shift_tbl[6] <= wgt_rd_data[52:48]; shift_tbl[7] <= wgt_rd_data[60:56];
            end
            3'd2: begin
                shift_tbl[8]  <= wgt_rd_data[ 4: 0]; shift_tbl[9]  <= wgt_rd_data[12: 8];
                shift_tbl[10] <= wgt_rd_data[20:16]; shift_tbl[11] <= wgt_rd_data[28:24];
                shift_tbl[12] <= wgt_rd_data[36:32]; shift_tbl[13] <= wgt_rd_data[44:40];
                shift_tbl[14] <= wgt_rd_data[52:48]; shift_tbl[15] <= wgt_rd_data[60:56];
            end
            3'd3: begin
                shift_tbl[16]         <= wgt_rd_data[ 4: 0];
                shift_tbl[17]         <= wgt_rd_data[12: 8];
                shift_tbl[18]         <= wgt_rd_data[20:16];
                shift_tbl[19]         <= wgt_rd_data[28:24];
                mode_in_ch_r          <= wgt_rd_data[33:32];
                ch_pool_2d_r          <= wgt_rd_data[34];
                flag_active_classes_r <= wgt_rd_data[39:35];
            end
            3'd4: begin
                if ((wgt_rd_data[55:48] >= 8'd2) && (wgt_rd_data[55:48] <= 8'd6)) begin
                    active_classes_r <= wgt_rd_data[50:48];
                end else if ((flag_active_classes_r >= 5'd2) && (flag_active_classes_r <= 5'd6)) begin
                    active_classes_r <= flag_active_classes_r[2:0];
                end else begin
                    active_classes_r <= 3'd6;
                end
            end
            default: ;
        endcase
    end

    // 2. Per-operation parameter decode in S_SETUP_OP (BMEDWGT1 v5 uniform 192 B stem slot)
    if (state == S_SETUP_OP) begin
        sp_shift_k3_r <= shift_tbl[0];
        case (op_id)
            OP_STEM_G0: begin
                op_is_spatial <= 1'b1; op_is_res <= 1'b0; op_wb_to_b <= 1'b0;
                op_num_grps <= 3'd1; op_t_last <= 9'd511;
                op_pool_last <= stem_4ch_w ? 2'd0 : 2'd1;
                op_k_last <= stem_4ch_w ? 4'd11 : 4'd6;
                op_gin_last <= 6'd0; op_lane_last <= 3'd7; op_bias_qwords <= 6'd4;
                sp_shift_r <= shift_tbl[1]; op_w_base <= 15'd0;
            end
            OP_STEM_G1: begin
                op_is_spatial <= 1'b1; op_is_res <= 1'b0; op_wb_to_b <= 1'b0;
                op_num_grps <= 3'd1; op_t_last <= 9'd511;
                op_pool_last <= stem_4ch_w ? 2'd0 : 2'd1;
                op_k_last <= stem_4ch_w ? 4'd11 : 4'd14;
                op_gin_last <= 6'd0; op_lane_last <= 3'd7; op_bias_qwords <= 6'd4;
                sp_shift_r <= shift_tbl[2]; op_w_base <= stem_4ch_w ? 15'd96 : 15'd40;
            end
            OP_DW1: begin
                op_is_spatial <= 1'b1; op_is_res <= 1'b0; op_wb_to_b <= 1'b1;
                op_num_grps <= 3'd2; op_t_last <= 9'd511; op_pool_last <= 2'd0; op_k_last <= 4'd6;
                op_gin_last <= 6'd0; op_lane_last <= 3'd7; op_bias_qwords <= 6'd4;
                sp_shift_r <= shift_tbl[3]; op_w_base <= 15'd192;
            end
            OP_PW1: begin
                op_is_spatial <= 1'b0; op_is_res <= 1'b0; op_wb_to_b <= 1'b0;
                op_num_grps <= 3'd4; op_t_last <= 9'd255; op_pool_last <= 2'd1; op_k_last <= 4'd0;
                op_gin_last <= 6'd1; op_lane_last <= 3'd7; op_bias_qwords <= 6'd16;
                dt_shift_r <= shift_tbl[4]; op_w_base <= 15'd304;
            end
            OP_DW2: begin
                op_is_spatial <= 1'b1; op_is_res <= 1'b0; op_wb_to_b <= 1'b1;
                op_num_grps <= 3'd4; op_t_last <= 9'd255; op_pool_last <= 2'd0; op_k_last <= 4'd6;
                op_gin_last <= 6'd0; op_lane_last <= 3'd7; op_bias_qwords <= 6'd4;
                sp_shift_r <= shift_tbl[5]; op_w_base <= 15'd816;
            end
            OP_PW2_RES: begin
                op_is_spatial <= 1'b0; op_is_res <= 1'b1; op_wb_to_b <= 1'b0;
                op_num_grps <= 3'd4; op_t_last <= 9'd127; op_pool_last <= 2'd1; op_k_last <= 4'd0;
                op_gin_last <= 6'd3; op_lane_last <= 3'd7; op_bias_qwords <= 6'd16;
                dt_shift_r <= shift_tbl[6]; op_w_base <= 15'd1040;
            end
            OP_DW3: begin
                op_is_spatial <= 1'b1; op_is_res <= 1'b0; op_wb_to_b <= 1'b1;
                op_num_grps <= 3'd4; op_t_last <= 9'd127; op_pool_last <= 2'd0; op_k_last <= 4'd6;
                op_gin_last <= 6'd0; op_lane_last <= 3'd7; op_bias_qwords <= 6'd4;
                sp_shift_r <= shift_tbl[7]; op_w_base <= 15'd2064;
            end
            OP_PW3: begin
                op_is_spatial <= 1'b0; op_is_res <= 1'b0; op_wb_to_b <= 1'b0;
                op_num_grps <= 3'd6; op_t_last <= 9'd63; op_pool_last <= 2'd1; op_k_last <= 4'd0;
                op_gin_last <= 6'd3; op_lane_last <= 3'd7; op_bias_qwords <= 6'd24;
                dt_shift_r <= shift_tbl[8]; op_w_base <= 15'd2288;
            end
            OP_DW4: begin
                op_is_spatial <= 1'b1; op_is_res <= 1'b0; op_wb_to_b <= 1'b1;
                op_num_grps <= 3'd6; op_t_last <= 9'd63; op_pool_last <= 2'd0; op_k_last <= 4'd4;
                op_gin_last <= 6'd0; op_lane_last <= 3'd7; op_bias_qwords <= 6'd4;
                sp_shift_r <= shift_tbl[9]; op_w_base <= 15'd3824;
            end
            OP_PW4_RES: begin
                op_is_spatial <= 1'b0; op_is_res <= 1'b1; op_wb_to_b <= 1'b0;
                op_num_grps <= 3'd6; op_t_last <= 9'd63; op_pool_last <= 2'd0; op_k_last <= 4'd0;
                op_gin_last <= 6'd5; op_lane_last <= 3'd7; op_bias_qwords <= 6'd24;
                dt_shift_r <= shift_tbl[10]; op_w_base <= 15'd4064;
            end
            OP_MINGRU_FWD: begin
                op_is_spatial <= 1'b0; op_is_res <= 1'b0; op_wb_to_b <= 1'b1;
                op_bias_qwords <= 6'd24; op_w_base <= 15'd6368;
                mg_wz_ptr_r <= 15'd6368; mg_wh_ptr_r <= 15'd7520;
            end
            OP_MINGRU_BWD: begin
                op_is_spatial <= 1'b0; op_is_res <= 1'b0; op_wb_to_b <= 1'b1;
                op_bias_qwords <= 6'd24; op_w_base <= 15'd8672;
                mg_wz_ptr_r <= 15'd8672; mg_wh_ptr_r <= 15'd9824;
            end
            OP_C2D1: begin
                op_is_spatial <= 1'b1; op_is_res <= 1'b0; op_wb_to_b <= 1'b0;
                op_num_grps <= 3'd1; op_t_last <= 9'd255; op_pool_last <= 2'd3; op_k_last <= 4'd8;
                op_gin_last <= 6'd0; op_lane_last <= 3'd7; op_bias_qwords <= 6'd4;
                sp_shift_r <= shift_tbl[15]; op_w_base <= 15'd10976;
            end
            OP_DW2D2: begin
                op_is_spatial <= 1'b1; op_is_res <= 1'b0; op_wb_to_b <= 1'b1;
                op_num_grps <= 3'd1; op_t_last <= 9'd255; op_pool_last <= 2'd0; op_k_last <= 4'd8;
                op_gin_last <= 6'd0; op_lane_last <= 3'd7; op_bias_qwords <= 6'd4;
                sp_shift_r <= shift_tbl[16]; op_w_base <= 15'd11048;
            end
            OP_PW2D2: begin
                op_is_spatial <= 1'b0; op_is_res <= 1'b0; op_wb_to_b <= 1'b0;
                op_num_grps <= 3'd2; op_t_last <= 9'd63; op_pool_last <= 2'd3; op_k_last <= 4'd0;
                op_gin_last <= 6'd0; op_lane_last <= 3'd7; op_bias_qwords <= 6'd8;
                dt_shift_r <= shift_tbl[17]; op_w_base <= 15'd11120;
            end
            OP_FC1: begin
                op_is_spatial <= 1'b0; op_is_res <= 1'b0; op_wb_to_b <= 1'b0;
                op_num_grps <= 3'd6; op_t_last <= 9'd0; op_pool_last <= 2'd0; op_k_last <= 4'd0;
                op_gin_last <= 6'd33; op_lane_last <= 3'd7; op_bias_qwords <= 6'd24;
                dt_shift_r <= shift_tbl[18]; op_w_base <= 15'd11248;
            end
            default: begin // OP_FC2 / pool ops
                op_is_spatial <= 1'b0; op_is_res <= 1'b0; op_wb_to_b <= 1'b0;
                op_num_grps <= 3'd1; op_t_last <= 9'd0; op_pool_last <= 2'd0; op_k_last <= 4'd0;
                op_gin_last <= 6'd5; op_lane_last <= 3'd5; op_bias_qwords <= 6'd3;
                dt_shift_r <= shift_tbl[19]; op_w_base <= 15'd24304;
            end
        endcase
    end

    // Initialize bias & weight base pointers when entering S_LOAD_BIAS from S_SETUP_OP
    if ((state == S_SETUP_OP) && (op_id != OP_POOL_TCN) && (op_id != OP_POOL_2D)) begin
        case (op_id)
            OP_STEM_G0:    begin b_ptr_r <= 15'd24592; kb_g_base_r <= 15'd0; end
            OP_STEM_G1:    begin b_ptr_r <= 15'd24624; kb_g_base_r <= stem_4ch_w ? 15'd96 : 15'd40; end
            OP_DW1:        begin b_ptr_r <= 15'd24656; kb_g_base_r <= 15'd192; end
            OP_PW1:        begin b_ptr_r <= 15'd24720; w_og_base_r <= 15'd304;   w_ptr_r <= 15'd304; end
            OP_DW2:        begin b_ptr_r <= 15'd24848; kb_g_base_r <= 15'd816; end
            OP_PW2_RES:    begin b_ptr_r <= 15'd24976; w_og_base_r <= 15'd1040;  w_ptr_r <= 15'd1040; end
            OP_DW3:        begin b_ptr_r <= 15'd25104; kb_g_base_r <= 15'd2064; end
            OP_PW3:        begin b_ptr_r <= 15'd25232; w_og_base_r <= 15'd2288;  w_ptr_r <= 15'd2288; end
            OP_DW4:        begin b_ptr_r <= 15'd25424; kb_g_base_r <= 15'd3824; end
            OP_PW4_RES:    begin b_ptr_r <= 15'd25616; w_og_base_r <= 15'd4064;  w_ptr_r <= 15'd4064; end
            OP_MINGRU_FWD: begin b_ptr_r <= 15'd25808; end
            OP_MINGRU_BWD: begin b_ptr_r <= 15'd26000; end
            OP_C2D1:       begin b_ptr_r <= 15'd26192; kb_g_base_r <= 15'd10976; end
            OP_DW2D2:      begin b_ptr_r <= 15'd26224; kb_g_base_r <= 15'd11048; end
            OP_PW2D2:      begin b_ptr_r <= 15'd26256; w_og_base_r <= 15'd11120; w_ptr_r <= 15'd11120; end
            OP_FC1:        begin b_ptr_r <= 15'd26320; w_og_base_r <= 15'd11248; w_ptr_r <= 15'd11248; end
            default:       begin b_ptr_r <= 15'd26512; w_og_base_r <= 15'd24304; w_ptr_r <= 15'd24304; end
        endcase
    end

    // 3. Bias loading (`b_lane_r[0..7]` for spatial, `u_bias_ram[0..23]` for dot/MinGRU)
    if (state == S_LOAD_BIAS) begin
        if (sub_cnt < op_bias_qwords) begin
            b_ptr_r <= b_ptr_r + 15'd8;
        end
        if ((sub_cnt >= 6'd1) && (sub_cnt <= op_bias_qwords)) begin
            if (op_is_spatial) begin
                b_lane_r[{sub_cnt[1:0] - 2'd1, 1'b0}] <= $signed(wgt_rd_data[31:0]);
                b_lane_r[{sub_cnt[1:0] - 2'd1, 1'b1}] <= $signed(wgt_rd_data[63:32]);
            end else begin
                bias_we    <= 1'b1;
                bias_waddr <= sub_cnt[4:0] - 5'd1;
                bias_wdata <= wgt_rd_data;
            end
        end
        if ((sub_cnt == op_bias_qwords) && op_is_spatial) begin
            kb_l_ptr_r <= kb_g_base_r;
        end
    end

    // Advance spatial group kernel base when moving to next 8-channel group
    if ((state == S_WAIT_PIPE) && pipe_empty_w && op_is_spatial && (grp_idx != (op_num_grps - 3'd1))) begin
        kb_g_base_r <= kb_g_base_r + ({8'd0, op_k_last + 4'd1, 3'b000});
    end

    // 4. Spatial kernel preload (`S_LOAD_KBUF`)
    if ((state == S_LOAD_KBUF) && (kb_k <= op_k_last)) begin
        kb_byte_sel_r <= kb_addr_w[2:0];
        kb_zero_r     <= kb_zero_w;
        kb_last_l_r   <= (kb_l == 3'd7);
        kb_waddr_r    <= kb_k;
        if (kb_l == 3'd7) begin
            kb_l_ptr_r <= kb_g_base_r + {11'd0, kb_k + 4'd1};
        end else begin
            kb_l_ptr_r <= kb_l_ptr_r + {11'd0, op_k_last + 4'd1};
        end
    end
    if (kb_v_r) begin
        kbuf_pack_r <= {(kb_zero_r ? 8'd0 : wgt_rd_data[{kb_byte_sel_r, 3'b000} +: 8]), kbuf_pack_r[55:8]};
        if (kb_last_l_r) begin
            kbuf_we    <= 1'b1;
            kbuf_waddr <= kb_waddr_r;
            kbuf_wdata <= {(kb_zero_r ? 8'd0 : wgt_rd_data[{kb_byte_sel_r, 3'b000} +: 8]), kbuf_pack_r};
        end
    end

    // 5. Capture residual skip words in S_PRE_SKIP
    if (state == S_PRE_SKIP) begin
        if (sub_cnt == 6'd1) begin
            skip0_r <= fm_a_rdata;
        end else if ((sub_cnt == 6'd2) && (op_id == OP_PW2_RES)) begin
            skip1_r <= fm_a_rdata;
        end
    end

    // 6. Dot-product weight pointer stepping (multiplier-free!)
    if (state == S_RUN_DOT) begin
        if ((dt_ig == op_gin_last) && (dt_lane == op_lane_last)) begin
            if (dt_d == op_pool_last) begin
                if (dt_og == (op_num_grps - 3'd1)) begin
                    w_og_base_r <= op_w_base;
                    w_ptr_r     <= op_w_base;
                end else begin
                    w_og_base_r <= w_ptr_r + 15'd8;
                    w_ptr_r     <= w_ptr_r + 15'd8;
                end
            end else begin
                w_ptr_r <= w_og_base_r;
            end
        end else begin
            w_ptr_r <= w_ptr_r + 15'd8;
        end
    end

    // 7. Spatial Pipeline Stages 0 -> 4
    if (state == S_RUN_SPAT) begin
        sp_oob_1   <= sp_oob_w;
        sp_first_1 <= (sp_k == 4'd0);
        sp_last_1  <= (sp_k == op_k_last);
        sp_pf_1    <= (sp_d == 2'd0);
        sp_pl_1    <= (sp_d == op_pool_last);
        sp_wa_1    <= sp_dst_addr_w;
    end
    if (sp_v1) begin
        sp_first_2 <= sp_first_1;
        sp_last_2  <= sp_last_1;
        sp_pf_2    <= sp_pf_1;
        sp_pl_2    <= sp_pl_1;
        sp_wa_2    <= sp_wa_1;
        for (dl = 0; dl < 8; dl = dl + 1) begin
            mul_b_r[dl] <= $signed(kbuf_rdata[dl*8 +: 8]);
            if (sp_oob_1) begin
                mul_a_r[dl] <= 16'sd0;
            end else if ((op_id == OP_STEM_G0) || (op_id == OP_STEM_G1)) begin
                mul_a_r[dl] <= raw_rd_data;
            end else if (op_id == OP_C2D1) begin
                mul_a_r[dl] <= $signed({8'd0, spec_rd_data});
            end else begin
                mul_a_r[dl] <= $signed({8'd0, fm_a_rdata[dl*8 +: 8]});
            end
        end
    end
    if (sp_v2) begin
        sp_first_3 <= sp_first_2;
        sp_last_3  <= sp_last_2;
        sp_pf_3    <= sp_pf_2;
        sp_pl_3    <= sp_pl_2;
        sp_wa_3    <= sp_wa_2;
    end
    if (sp_v3) begin
        for (dl = 0; dl < 8; dl = dl + 1) begin
            sp_acc_r[dl] <= (sp_first_3 ? b_lane_r[dl] : sp_acc_r[dl]) + {{8{mul_p_r[dl][23]}}, mul_p_r[dl]};
            if (sp_last_3) begin
                sp_acc4_r[dl] <= (sp_first_3 ? b_lane_r[dl] : sp_acc_r[dl]) + {{8{mul_p_r[dl][23]}}, mul_p_r[dl]};
            end
        end
        if (sp_last_3) begin
            sp_pf_4 <= sp_pf_3;
            sp_pl_4 <= sp_pl_3;
            sp_wa_4 <= sp_wa_3;
        end
    end
    if (sp_v4) begin
        for (dl = 0; dl < 8; dl = dl + 1) begin
            sp_pool_r[dl] <= sp_pooled_w[dl];
        end
        if (sp_pl_4) begin
            wb_addr_r <= sp_wa_4;
            wb_data_r <= {
                sp_pooled_w[7], sp_pooled_w[6], sp_pooled_w[5], sp_pooled_w[4],
                sp_pooled_w[3], sp_pooled_w[2], sp_pooled_w[1], sp_pooled_w[0]
            };
        end
    end

    // 8. Dot-Product & MinGRU Projection Pipeline Stages 0 -> 4
    if (state == S_RUN_DOT) begin
        dt_first_1    <= (dt_ig == 6'd0);
        dt_last_1     <= (dt_ig == op_gin_last);
        dt_oc_lsb_1   <= dt_oc_w[0];
        dt_use_mg_b_1 <= 1'b0;
        dt_lane_1     <= dt_lane;
        dt_d_1        <= dt_d;
        dt_gdone_1    <= (dt_d == op_pool_last) && (dt_lane == op_lane_last);
        dt_wa_1       <= dt_dst_addr_w;
    end else if ((state == S_MINGRU) && ((mg_sub == MG_PROJ_Z) || (mg_sub == MG_PROJ_H))) begin
        dt_first_1    <= (mg_cnt == 3'd0);
        dt_last_1     <= (mg_cnt == 3'd5);
        dt_oc_lsb_1   <= 1'b0;
        dt_use_mg_b_1 <= 1'b1;
        mg_cur_b_r    <= (mg_sub == MG_PROJ_Z) ? mg_bz_r : mg_bh_r;
    end

    if (dt_v1) begin
        dt_first_2 <= dt_first_1;
        dt_last_2  <= dt_last_1;
        dt_lane_2  <= dt_lane_1;
        dt_d_2     <= dt_d_1;
        dt_gdone_2 <= dt_gdone_1;
        dt_wa_2    <= dt_wa_1;
        if (dt_first_1) begin
            dt_bias_2 <= dt_use_mg_b_1 ? mg_cur_b_r :
                         (dt_oc_lsb_1 ? $signed(bias_rdata[63:32]) : $signed(bias_rdata[31:0]));
        end
        for (dl = 0; dl < 8; dl = dl + 1) begin
            mul_b_r[dl] <= $signed(wgt_rd_data[dl*8 +: 8]);
            if ((op_id == OP_FC2) || (state == S_MINGRU)) begin
                mul_a_r[dl] <= $signed({8'd0, fm_a_rdata[dl*8 +: 8]});
            end else begin
                mul_a_r[dl] <= $signed({8'd0, fm_b_rdata[dl*8 +: 8]});
            end
        end
    end

    // Shared 8-DSP output pipeline register (used by Spatial, Dot, AND MinGRU Lerp!)
    for (dl = 0; dl < 8; dl = dl + 1) begin
        mul_p_r[dl] <= mul_prod_w[dl];
    end

    if (dt_v2) begin
        dt_first_3a <= dt_first_2;
        dt_last_3a  <= dt_last_2;
        dt_lane_3a  <= dt_lane_2;
        dt_d_3a     <= dt_d_2;
        dt_gdone_3a <= dt_gdone_2;
        dt_wa_3a    <= dt_wa_2;
        dt_bias_3a  <= dt_bias_2;
    end
    if (dt_v3a) begin
        dt_first_3b   <= dt_first_3a;
        dt_last_3b    <= dt_last_3a;
        dt_lane_3b    <= dt_lane_3a;
        dt_d_3b       <= dt_d_3a;
        dt_gdone_3b   <= dt_gdone_3a;
        dt_wa_3b      <= dt_wa_3a;
        dt_bias_3b    <= dt_bias_3a;
        quad_sum_r[0] <= quad0_w;
        quad_sum_r[1] <= quad1_w;
    end
    if (dt_v3b) begin
        dot_acc_r <= dot_acc_next;
        if (dt_last_3b) begin
            dot_acc4_r <= dot_acc_next;
            dt_lane_4  <= dt_lane_3b;
            dt_d_4     <= dt_d_3b;
            dt_gdone_4 <= dt_gdone_3b;
            dt_wa_4    <= dt_wa_3b;
        end
    end
    if (dt_v4) begin
        dt_clip4_r <= dt_clip_w;
        dt_relu4_r <= dt_relu_w;
        dt_skip4_r <= dt_skip_byte_w;
        dt_lane_5  <= dt_lane_4;
        dt_d_5     <= dt_d_4;
        dt_gdone_5 <= dt_gdone_4;
        dt_wa_5    <= dt_wa_4;
    end
    if (dt_v5) begin
        if (op_id == OP_FC2) begin
            logits_r[dt_lane_5] <= dt_clip4_r;
        end else begin
            out_pack_r[dt_lane_5] <= dt_pooled5_w;
            if (dt_gdone_5) begin
                wb_addr_r <= dt_wa_5;
                wb_data_r <= {
                    dt_pooled5_w,  out_pack_r[6], out_pack_r[5], out_pack_r[4],
                    out_pack_r[3], out_pack_r[2], out_pack_r[1], out_pack_r[0]
                };
                if (op_id == OP_FC1) begin
                    case (dt_wa_5[2:0])
                        3'd0: fc1_r[0] <= {dt_pooled5_w, out_pack_r[6], out_pack_r[5], out_pack_r[4], out_pack_r[3], out_pack_r[2], out_pack_r[1], out_pack_r[0]};
                        3'd1: fc1_r[1] <= {dt_pooled5_w, out_pack_r[6], out_pack_r[5], out_pack_r[4], out_pack_r[3], out_pack_r[2], out_pack_r[1], out_pack_r[0]};
                        3'd2: fc1_r[2] <= {dt_pooled5_w, out_pack_r[6], out_pack_r[5], out_pack_r[4], out_pack_r[3], out_pack_r[2], out_pack_r[1], out_pack_r[0]};
                        3'd3: fc1_r[3] <= {dt_pooled5_w, out_pack_r[6], out_pack_r[5], out_pack_r[4], out_pack_r[3], out_pack_r[2], out_pack_r[1], out_pack_r[0]};
                        3'd4: fc1_r[4] <= {dt_pooled5_w, out_pack_r[6], out_pack_r[5], out_pack_r[4], out_pack_r[3], out_pack_r[2], out_pack_r[1], out_pack_r[0]};
                        3'd5: fc1_r[5] <= {dt_pooled5_w, out_pack_r[6], out_pack_r[5], out_pack_r[4], out_pack_r[3], out_pack_r[2], out_pack_r[1], out_pack_r[0]};
                        default: ;
                    endcase
                end
            end
        end
    end

    // 9. MinGRU Q0.7 Shift-Convex Recurrence & Pooling
    if (state == S_MINGRU) begin
        case (mg_sub)
            MG_LOAD_B: begin
                if (mg_cnt == 3'd1) begin
                    mg_bz_r <= mg_h_w[0] ? $signed(bias_rdata[63:32]) : $signed(bias_rdata[31:0]);
                end else if (mg_cnt == 3'd2) begin
                    mg_bh_r     <= mg_h_bh_w[0] ? $signed(bias_rdata[63:32]) : $signed(bias_rdata[31:0]);
                    gru_state_r <= 8'sd0;
                    gru_max_cur <= 8'd0;
                    gru_sum_cur <= 14'd0;
                end
            end

            MG_WAIT_Z: begin
                if (dt_v3b && dt_last_3b) begin
                    mg_z_r <= gate_u8(dot_acc_next, mg_is_bwd_w ? shift_tbl[13] : shift_tbl[11]);
                end
            end

            MG_WAIT_H: begin
                if (dt_v3b && dt_last_3b) begin
                    mg_ht_r <= clip_i8(dot_acc_next, mg_is_bwd_w ? shift_tbl[14] : shift_tbl[12]);
                end
            end

            MG_LERP: begin
                if (mg_cnt == 3'd0) begin
                    mul_a_r[0] <= $signed({8'd0, (8'd128 - mg_z_r)});
                    mul_b_r[0] <= gru_state_r;
                    mul_a_r[1] <= $signed({8'd0, mg_z_r});
                    mul_b_r[1] <= mg_ht_r;
                    for (dl = 2; dl < 8; dl = dl + 1) begin
                        mul_a_r[dl] <= 16'sd0;
                        mul_b_r[dl] <= 8'sd0;
                    end
                end else if (mg_cnt == 3'd2) begin
                    gru_state_r <= lerp_shift_w[7:0];
                    if (lerp_relu_w > gru_max_cur) begin
                        gru_max_cur <= lerp_relu_w;
                    end
                    gru_sum_cur <= gru_sum_cur + {6'd0, lerp_relu_w};
                end
            end

            MG_COMMIT: begin
                mg_pack_max[mg_hlane] <= gru_max_cur;
                mg_pack_avg[mg_hlane] <= gru_sum_cur[13:6];
                if (mg_hlane == 3'd7) begin
                    if (mg_cnt == 3'd0) begin
                        wb_addr_r <= 10'd960 + (mg_is_bwd_w ? 10'd3 : 10'd0) + {8'd0, mg_hg};
                        wb_data_r <= {
                            gru_max_cur,    mg_pack_max[6], mg_pack_max[5], mg_pack_max[4],
                            mg_pack_max[3], mg_pack_max[2], mg_pack_max[1], mg_pack_max[0]
                        };
                    end else begin
                        wb_addr_r <= 10'd966 + (mg_is_bwd_w ? 10'd3 : 10'd0) + {8'd0, mg_hg};
                        wb_data_r <= {
                            gru_sum_cur[13:6], mg_pack_avg[6], mg_pack_avg[5], mg_pack_avg[4],
                            mg_pack_avg[3],    mg_pack_avg[2], mg_pack_avg[1], mg_pack_avg[0]
                        };
                        mg_wz_ptr_r <= mg_wz_ptr_r + 15'd48;
                        mg_wh_ptr_r <= mg_wh_ptr_r + 15'd48;
                    end
                end else begin
                    mg_wz_ptr_r <= mg_wz_ptr_r + 15'd48;
                    mg_wh_ptr_r <= mg_wh_ptr_r + 15'd48;
                end
            end

            default: ;
        endcase
    end

    // 10. 8-Lane Parallel TCN Max Pool (`OP_POOL_TCN`) & 2D Dual Pool (`OP_POOL_2D`)
    if (state == S_POOL_SCAN) begin
        case (ps_sub)
            PS_READ: begin
                if (ps_step == 7'd1) begin
                    for (dl = 0; dl < 8; dl = dl + 1) begin
                        ps_max_r[dl] <= fm_a_rdata[dl*8 +: 8];
                        ps_sum_r[dl] <= {4'd0, fm_a_rdata[dl*8 +: 8]};
                    end
                end else if (ps_step >= 7'd2) begin
                    for (dl = 0; dl < 8; dl = dl + 1) begin
                        if (fm_a_rdata[dl*8 +: 8] > ps_max_r[dl]) begin
                            ps_max_r[dl] <= fm_a_rdata[dl*8 +: 8];
                        end
                        ps_sum_r[dl] <= ps_sum_r[dl] + {4'd0, fm_a_rdata[dl*8 +: 8]};
                    end
                end
            end

            PS_WR_MAX: begin
                wb_addr_r <= ((op_id == OP_POOL_TCN) ? 10'd972 : 10'd978) + {7'd0, ps_grp};
                wb_data_r <= {
                    ps_max_r[7], ps_max_r[6], ps_max_r[5], ps_max_r[4],
                    ps_max_r[3], ps_max_r[2], ps_max_r[1], ps_max_r[0]
                };
            end

            PS_WR_AVG: begin
                wb_addr_r <= 10'd986 + {7'd0, ps_grp};
                wb_data_r <= {
                    ps_sum_r[7][11:4], ps_sum_r[6][11:4], ps_sum_r[5][11:4], ps_sum_r[4][11:4],
                    ps_sum_r[3][11:4], ps_sum_r[2][11:4], ps_sum_r[1][11:4], ps_sum_r[0][11:4]
                };
            end

            default: ;
        endcase
    end

    // 11. Sequential Argmax (0..5, lowest index wins ties) & Top1-Top2 Margin
    if (state == S_ARGMAX) begin
        if (arg_cnt == 3'd0) begin
            best_idx_r <= 3'd0;
            best_val_r <= logits_r[0];
            top1_r     <= arg_v9_w;
            top2_r     <= -9'sd128;
        end else if (arg_cnt <= 3'd5) begin
            if ($signed(logits_r[arg_cnt]) > $signed(best_val_r)) begin
                best_idx_r <= arg_cnt;
                best_val_r <= logits_r[arg_cnt];
            end
            if ({1'b0, arg_cnt} < {1'b0, active_classes_r}) begin
                if ($signed(arg_v9_w) > $signed(top1_r)) begin
                    top2_r <= top1_r;
                    top1_r <= arg_v9_w;
                end else if ($signed(arg_v9_w) > $signed(top2_r)) begin
                    top2_r <= arg_v9_w;
                end
            end
        end else begin
            class_out        <= best_idx_r;
            max_score        <= best_val_r;
            logits_flat      <= {logits_r[5], logits_r[4], logits_r[3],
                                 logits_r[2], logits_r[1], logits_r[0]};
            top1_top2_margin <= arg_diff_w[8] ? 8'd0 : arg_diff_w[7:0];
        end
    end
end

endmodule
`default_nettype wire
