`default_nettype none
// =============================================================================
// cnn_engine.v — Compact Ping-Pong BSRAM Pipelined TinyCNN Compute Engine
// =============================================================================
//
// Strictly implements the LOCKED TinyCNN-v2 Bit-Exact Contract:
//   - Input: 32x32 UINT8 spectrogram X[t][f] (row-major {t[4:0], f[4:0]})
//   - External 2048x8 weight tile (1-cycle sync read, zero weight FFs):
//       0..71     (72 B):  conv1_w[oc][ky][kx]  (oc*9 + ky*3 + kx)
//       72..143   (72 B):  dw2_w[c][ky][kx]     (72 + c*9 + ky*3 + kx)
//       144..271  (128 B): pw2_w[oc][ic]        (144 + oc*8 + ic)
//       272..1039 (768 B): fc_w[oc][k]          (272 + oc*128 + k)
//       1040..1071 (32 B): conv1_b[0..7]        (INT32 LE)
//       1072..1103 (32 B): dw2_b[0..7]          (INT32 LE)
//       1104..1167 (64 B): pw2_b[0..15]         (INT32 LE)
//       1168..1191 (24 B): fc_b[0..5]           (INT32 LE)
//       1192..1195 (4 B):  shift_c1, shift_dw2, shift_pw2, shift_fc ([3:0])
//   - Exact arithmetic: signed INT8 weight * UINT8 activation -> exact INT32
//     MAC + INT32 bias -> arithmetic right shift (>>> shift, 0..15) -> clamp.
//     NO 16-bit multiply wrap.
//   - Layers:
//       1. Conv1 (3x3, 1->8, pad=1, ReLU, shift_c1) + fused MaxPool1 (2x2) -> FM_A (16x16x8)
//       2. DW2   (3x3, 8->8, groups=8, pad=1, ReLU, shift_dw2) FM_A -> FM_B (16x16x8)
//       3. PW2   (1x1, 8->16, ReLU, shift_pw2) + fused MaxPool2 (2x2) FM_B -> FM_A (8x8x16)
//       4. Dual Time-Only Freq-Preserving Pool (8x8x16 FM_A -> 128 B FM_B):
//            b=0..3, c=0..15, pool over t=0..7, df=0..1 (f = 2*b + df):
//              feat[b*16 + c]      = max
//              feat[64 + b*16 + c] = sum[11:4] (sum >> 4)
//       5. FC (128->6, shift_fc): clamp((bias + sum feat*W) >>> shift_fc, -127, 127)
//       6. Sequential Argmax: lowest index 0..5 with strictly greatest signed logit.
//
// Resources: 1 DSP multiplier, 2 internal BSRAMs (FM_A/FM_B, 2048x8 each),
//            ~500 FF, ~1,100 LUT, ~127,400 cycles (~2.55 ms @ 50 MHz).
// =============================================================================
module cnn_engine (
    input  wire              sys_clk,
    input  wire              rst_n,

    input  wire              start,
    output wire              busy,
    output reg               done,

    // External spectrogram BSRAM read port (1024x8, 1-cycle sync read)
    output reg               spec_rd_en,
    output reg  [9:0]        spec_rd_addr,
    input  wire [7:0]        spec_rd_data,

    // External weight tile BSRAM read port (2048x8, 1-cycle sync read)
    output reg               wgt_rd_en,
    output reg  [10:0]       wgt_rd_addr,
    input  wire [7:0]        wgt_rd_data,

    // Classification results (latched on done)
    output reg  [2:0]        class_out,
    output reg  signed [7:0] max_score,
    output reg  [47:0]       logits_flat
);

// ── FSM & Layer encodings ─────────────────────────────────────────────────────
localparam [3:0]
    S_IDLE        = 4'd0,
    S_LOAD_SHIFTS = 4'd1,
    S_LOAD_BIAS   = 4'd2,
    S_CONV1_MP1   = 4'd3,
    S_DW2         = 4'd4,
    S_PW2_MP2     = 4'd5,
    S_DRAIN       = 4'd6,
    S_DUAL_POOL   = 4'd7,
    S_FC          = 4'd8,
    S_ARGMAX      = 4'd9;

localparam [1:0]
    L_CONV1 = 2'd0,
    L_DW2   = 2'd1,
    L_PW2   = 2'd2,
    L_FC    = 2'd3;

localparam [1:0]
    DP_READ   = 2'd0,
    DP_WR_MAX = 2'd1,
    DP_WR_AVG = 2'd2,
    DP_DONE   = 2'd3;

// ── Control state registers (synchronous reset only) ──────────────────────────
reg [3:0] state;
reg [1:0] layer_id;
reg [2:0] sub_cnt;
reg [3:0] oc_cnt;
reg [3:0] py;
reg [3:0] px;
reg       dy;
reg       dx;
reg [1:0] ky;
reg [1:0] kx;
reg [6:0] k_cnt;

// Dual-pool control registers
reg [1:0] dp_phase;
reg [1:0] dp_b;
reg [3:0] dp_c;
reg [4:0] dp_step;

// Argmax counter
reg [2:0] arg_cnt;

// Pipeline valid flags (synchronous reset only)
reg       p1_v;
reg       p2_v;
reg       p3_v;
reg       p4_v;
reg       wb_we_a;
reg       wb_we_b;

assign busy = (state != S_IDLE);

// ── Datapath registers (NO reset — low fanout, clean DSP packing) ─────────────
reg [3:0]         shift_c1;
reg [3:0]         shift_dw2;
reg [3:0]         shift_pw2;
reg [3:0]         shift_fc;
reg signed [31:0] cur_bias_r;

// Stage 1 metadata
reg        p1_first;
reg        p1_last;
reg        p1_zero;
reg        p1_pool_first;
reg        p1_pool_last;
reg [10:0] p1_wr_addr;

// Stage 2 operand & metadata regs
reg        [7:0]  p2_act_r;
reg signed [7:0]  p2_wgt_r;
reg               p2_first;
reg               p2_last;
reg               p2_pool_first;
reg               p2_pool_last;
reg        [10:0] p2_wr_addr;

// Stage 3 product & metadata regs
reg signed [16:0] p3_prod_r;
reg               p3_first;
reg               p3_last;
reg               p3_pool_first;
reg               p3_pool_last;
reg        [10:0] p3_wr_addr;

// Stage 3/4 accumulator & post-process regs
reg signed [31:0] acc_r;
reg signed [31:0] p4_acc_r;
reg               p4_pool_first;
reg               p4_pool_last;
reg        [10:0] p4_wr_addr;
reg        [7:0]  pool_max_r;

// Writeback staging regs
reg [10:0] wb_addr;
reg [7:0]  wb_data;

// Dual-pool accumulators
reg [7:0]  dp_max_r;
reg [11:0] dp_sum_r;

// FC logits & argmax scratchpad
reg signed [7:0] logits_r [0:5];
reg        [2:0] best_idx_r;
reg signed [7:0] best_val_r;

// ── Ping-pong Feature-Map BSRAMs (2 x 2048x8 = 2 BSRAMs) ──────────────────────
reg        fm_a_re;
reg [10:0] fm_a_raddr;
wire [7:0] fm_a_rdata;

reg        fm_b_re;
reg [10:0] fm_b_raddr;
wire [7:0] fm_b_rdata;

sdp_ram #(
    .DATA_W (8),
    .DEPTH  (2048),
    .ADDR_W (11)
) u_fm_a (
    .clk   (sys_clk),
    .we    (wb_we_a),
    .waddr (wb_addr),
    .wdata (wb_data),
    .re    (fm_a_re),
    .raddr (fm_a_raddr),
    .rdata (fm_a_rdata)
);

sdp_ram #(
    .DATA_W (8),
    .DEPTH  (2048),
    .ADDR_W (11)
) u_fm_b (
    .clk   (sys_clk),
    .we    (wb_we_b),
    .waddr (wb_addr),
    .wdata (wb_data),
    .re    (fm_b_re),
    .raddr (fm_b_raddr),
    .rdata (fm_b_rdata)
);

// ── Combinational Address Generation (Stage 0 — multiplier-free) ──────────────
// Conv1 32x32 coordinates
wire [4:0] c1_y     = {py[3:0], dy};
wire [4:0] c1_x     = {px[3:0], dx};
wire       c1_y_oob = ((c1_y == 5'd0) && (ky == 2'd0)) || ((c1_y == 5'd31) && (ky == 2'd2));
wire       c1_x_oob = ((c1_x == 5'd0) && (kx == 2'd0)) || ((c1_x == 5'd31) && (kx == 2'd2));
wire       c1_oob   = c1_y_oob || c1_x_oob;
wire [4:0] c1_in_y  = (ky == 2'd0) ? (c1_y - 5'd1) : ((ky == 2'd2) ? (c1_y + 5'd1) : c1_y);
wire [4:0] c1_in_x  = (kx == 2'd0) ? (c1_x - 5'd1) : ((kx == 2'd2) ? (c1_x + 5'd1) : c1_x);

// DW2 16x16 coordinates
wire       d2_y_oob = ((py == 4'd0) && (ky == 2'd0)) || ((py == 4'd15) && (ky == 2'd2));
wire       d2_x_oob = ((px == 4'd0) && (kx == 2'd0)) || ((px == 4'd15) && (kx == 2'd2));
wire       d2_oob   = d2_y_oob || d2_x_oob;
wire [3:0] d2_in_y  = (ky == 2'd0) ? (py - 4'd1) : ((ky == 2'd2) ? (py + 4'd1) : py);
wire [3:0] d2_in_x  = (kx == 2'd0) ? (px - 4'd1) : ((kx == 2'd2) ? (px + 4'd1) : px);

// Bias base address for active layer & channel
reg [10:0] bias_base_w;
always @(*) begin
    case (layer_id)
        L_CONV1: bias_base_w = 11'd1040 + {6'd0, oc_cnt[2:0], 2'b00};
        L_DW2:   bias_base_w = 11'd1072 + {6'd0, oc_cnt[2:0], 2'b00};
        L_PW2:   bias_base_w = 11'd1104 + {5'd0, oc_cnt[3:0], 2'b00};
        default: bias_base_w = 11'd1168 + {6'd0, oc_cnt[2:0], 2'b00};
    endcase
end

// Stage 0 read-port muxes & pipeline launch metadata
reg        s0_issue_w;
reg        s0_first_w;
reg        s0_last_w;
reg        s0_zero_w;
reg        s0_pool_first_w;
reg        s0_pool_last_w;
reg [10:0] s0_wr_addr_w;

wire [10:0] oc_times9_w = {5'd0, oc_cnt[2:0], 3'd0} + {8'd0, oc_cnt[2:0]};

always @(*) begin
    spec_rd_en      = 1'b0;
    spec_rd_addr    = 10'd0;
    wgt_rd_en       = 1'b0;
    wgt_rd_addr     = 11'd0;
    fm_a_re         = 1'b0;
    fm_a_raddr      = 11'd0;
    fm_b_re         = 1'b0;
    fm_b_raddr      = 11'd0;

    s0_issue_w      = 1'b0;
    s0_first_w      = 1'b0;
    s0_last_w       = 1'b0;
    s0_zero_w       = 1'b0;
    s0_pool_first_w = 1'b0;
    s0_pool_last_w  = 1'b0;
    s0_wr_addr_w    = 11'd0;

    case (state)
        S_LOAD_SHIFTS: begin
            if (sub_cnt < 3'd4) begin
                wgt_rd_en   = 1'b1;
                wgt_rd_addr = 11'd1192 + {9'd0, sub_cnt[1:0]};
            end
        end

        S_LOAD_BIAS: begin
            if (sub_cnt < 3'd4) begin
                wgt_rd_en   = 1'b1;
                wgt_rd_addr = bias_base_w + {9'd0, sub_cnt[1:0]};
            end
        end

        S_CONV1_MP1: begin
            spec_rd_en      = !c1_oob;
            spec_rd_addr    = {c1_in_y, c1_in_x};
            wgt_rd_en       = 1'b1;
            wgt_rd_addr     = oc_times9_w + {7'd0, k_cnt[3:0]};
            s0_issue_w      = 1'b1;
            s0_first_w      = (ky == 2'd0) && (kx == 2'd0);
            s0_last_w       = (ky == 2'd2) && (kx == 2'd2);
            s0_zero_w       = c1_oob;
            s0_pool_first_w = (!dy) && (!dx);
            s0_pool_last_w  = dy && dx;
            s0_wr_addr_w    = {oc_cnt[2:0], py[3:0], px[3:0]};
        end

        S_DW2: begin
            fm_a_re         = !d2_oob;
            fm_a_raddr      = {oc_cnt[2:0], d2_in_y, d2_in_x};
            wgt_rd_en       = 1'b1;
            wgt_rd_addr     = 11'd72 + oc_times9_w + {7'd0, k_cnt[3:0]};
            s0_issue_w      = 1'b1;
            s0_first_w      = (ky == 2'd0) && (kx == 2'd0);
            s0_last_w       = (ky == 2'd2) && (kx == 2'd2);
            s0_zero_w       = d2_oob;
            s0_pool_first_w = 1'b1;
            s0_pool_last_w  = 1'b1;
            s0_wr_addr_w    = {oc_cnt[2:0], py[3:0], px[3:0]};
        end

        S_PW2_MP2: begin
            fm_b_re         = 1'b1;
            fm_b_raddr      = {k_cnt[2:0], py[2:0], dy, px[2:0], dx};
            wgt_rd_en       = 1'b1;
            wgt_rd_addr     = 11'd144 + {4'd0, oc_cnt[3:0], k_cnt[2:0]};
            s0_issue_w      = 1'b1;
            s0_first_w      = (k_cnt[2:0] == 3'd0);
            s0_last_w       = (k_cnt[2:0] == 3'd7);
            s0_zero_w       = 1'b0;
            s0_pool_first_w = (!dy) && (!dx);
            s0_pool_last_w  = dy && dx;
            s0_wr_addr_w    = {1'b0, oc_cnt[3:0], py[2:0], px[2:0]};
        end

        S_DUAL_POOL: begin
            if ((dp_phase == DP_READ) && !dp_step[4]) begin
                fm_a_re    = 1'b1;
                fm_a_raddr = {1'b0, dp_c[3:0], dp_step[3:1], dp_b[1:0], dp_step[0]};
            end
        end

        S_FC: begin
            fm_b_re         = 1'b1;
            fm_b_raddr      = {4'd0, k_cnt[6:0]};
            wgt_rd_en       = 1'b1;
            wgt_rd_addr     = 11'd272 + {1'b0, oc_cnt[2:0], k_cnt[6:0]};
            s0_issue_w      = 1'b1;
            s0_first_w      = (k_cnt[6:0] == 7'd0);
            s0_last_w       = (k_cnt[6:0] == 7'd127);
            s0_zero_w       = 1'b0;
            s0_pool_first_w = 1'b1;
            s0_pool_last_w  = 1'b1;
            s0_wr_addr_w    = {8'd0, oc_cnt[2:0]};
        end

        default: ;
    endcase
end

// ── Pipeline Combinational Datapath (Stages 1..4) ─────────────────────────────
reg [7:0] raw_act_w;
always @(*) begin
    case (layer_id)
        L_CONV1: raw_act_w = spec_rd_data;
        L_DW2:   raw_act_w = fm_a_rdata;
        default: raw_act_w = fm_b_rdata;
    endcase
end

// Stage 2: Exact INT8 x UINT8 -> signed 17-bit product (1 DSP multiplier)
wire signed [8:0]  p2_act_s  = $signed({1'b0, p2_act_r});
wire signed [16:0] p2_prod_w;
/* verilator lint_off WIDTHEXPAND */
assign p2_prod_w = p2_wgt_r * p2_act_s;
/* verilator lint_on WIDTHEXPAND */

// Stage 3: Exact INT32 accumulation
wire signed [31:0] p3_prod32_w = {{15{p3_prod_r[16]}}, p3_prod_r};
wire signed [31:0] acc_base_w  = p3_first ? cur_bias_r : acc_r;
wire signed [31:0] acc_next_w  = acc_base_w + p3_prod32_w;

// Stage 4: Dynamic arithmetic right shift (>>> 0..15) + ReLU / clamp + pool max
reg [3:0] cur_shift_w;
always @(*) begin
    case (layer_id)
        L_CONV1: cur_shift_w = shift_c1;
        L_DW2:   cur_shift_w = shift_dw2;
        L_PW2:   cur_shift_w = shift_pw2;
        default: cur_shift_w = shift_fc;
    endcase
end

wire signed [31:0] shifted_w   = p4_acc_r >>> cur_shift_w;
wire        [7:0]  relu_val_w  = (shifted_w <= 32'sd0) ? 8'd0 :
                                 ((shifted_w > 32'sd127) ? 8'd127 : shifted_w[7:0]);
wire        [7:0]  pooled_w    = p4_pool_first ? relu_val_w :
                                 ((relu_val_w > pool_max_r) ? relu_val_w : pool_max_r);
wire signed [7:0]  fc_clamp_w  = (shifted_w > 32'sd127) ? 8'sd127 :
                                 ((shifted_w < -32'sd127) ? -8'sd127 : shifted_w[7:0]);

wire pipe_empty_w = !p1_v && !p2_v && !p3_v && !p4_v && !wb_we_a && !wb_we_b;

// ── Control FSM & Pipeline Valid Registers (synchronous reset) ────────────────
always @(posedge sys_clk) begin
    if (!rst_n) begin
        state    <= S_IDLE;
        layer_id <= L_CONV1;
        sub_cnt  <= 3'd0;
        oc_cnt   <= 4'd0;
        py       <= 4'd0;
        px       <= 4'd0;
        dy       <= 1'b0;
        dx       <= 1'b0;
        ky       <= 2'd0;
        kx       <= 2'd0;
        k_cnt    <= 7'd0;
        dp_phase <= DP_READ;
        dp_b     <= 2'd0;
        dp_c     <= 4'd0;
        dp_step  <= 5'd0;
        arg_cnt  <= 3'd0;
        p1_v     <= 1'b0;
        p2_v     <= 1'b0;
        p3_v     <= 1'b0;
        p4_v     <= 1'b0;
        wb_we_a  <= 1'b0;
        wb_we_b  <= 1'b0;
        done     <= 1'b0;
    end else begin
        done    <= 1'b0;
        wb_we_a <= 1'b0;
        wb_we_b <= 1'b0;

        // Advance MAC pipeline valid flags
        p1_v <= s0_issue_w;
        p2_v <= p1_v;
        p3_v <= p2_v;
        p4_v <= p3_v && p3_last;

        // MAC writeback enables (Stage 4 -> WB stage)
        if (p4_v && (layer_id != L_FC) && p4_pool_last) begin
            if ((layer_id == L_CONV1) || (layer_id == L_PW2)) begin
                wb_we_a <= 1'b1;
            end else begin
                wb_we_b <= 1'b1;
            end
        end

        case (state)
            S_IDLE: begin
                if (start) begin
                    state   <= S_LOAD_SHIFTS;
                    sub_cnt <= 3'd0;
                end
            end

            S_LOAD_SHIFTS: begin
                if (sub_cnt == 3'd4) begin
                    layer_id <= L_CONV1;
                    oc_cnt   <= 4'd0;
                    sub_cnt  <= 3'd0;
                    state    <= S_LOAD_BIAS;
                end else begin
                    sub_cnt <= sub_cnt + 3'd1;
                end
            end

            S_LOAD_BIAS: begin
                if (sub_cnt == 3'd4) begin
                    sub_cnt <= 3'd0;
                    py      <= 4'd0;
                    px      <= 4'd0;
                    dy      <= 1'b0;
                    dx      <= 1'b0;
                    ky      <= 2'd0;
                    kx      <= 2'd0;
                    k_cnt   <= 7'd0;
                    case (layer_id)
                        L_CONV1: state <= S_CONV1_MP1;
                        L_DW2:   state <= S_DW2;
                        L_PW2:   state <= S_PW2_MP2;
                        default: state <= S_FC;
                    endcase
                end else begin
                    sub_cnt <= sub_cnt + 3'd1;
                end
            end

            S_CONV1_MP1: begin
                if (kx == 2'd2) begin
                    kx <= 2'd0;
                    if (ky == 2'd2) begin
                        ky    <= 2'd0;
                        k_cnt <= 7'd0;
                        if (dx) begin
                            dx <= 1'b0;
                            if (dy) begin
                                dy <= 1'b0;
                                if (px == 4'd15) begin
                                    px <= 4'd0;
                                    if (py == 4'd15) begin
                                        py    <= 4'd0;
                                        state <= S_DRAIN;
                                    end else begin
                                        py <= py + 4'd1;
                                    end
                                end else begin
                                    px <= px + 4'd1;
                                end
                            end else begin
                                dy <= 1'b1;
                            end
                        end else begin
                            dx <= 1'b1;
                        end
                    end else begin
                        ky    <= ky + 2'd1;
                        k_cnt <= k_cnt + 7'd1;
                    end
                end else begin
                    kx    <= kx + 2'd1;
                    k_cnt <= k_cnt + 7'd1;
                end
            end

            S_DW2: begin
                if (kx == 2'd2) begin
                    kx <= 2'd0;
                    if (ky == 2'd2) begin
                        ky    <= 2'd0;
                        k_cnt <= 7'd0;
                        if (px == 4'd15) begin
                            px <= 4'd0;
                            if (py == 4'd15) begin
                                py    <= 4'd0;
                                state <= S_DRAIN;
                            end else begin
                                py <= py + 4'd1;
                            end
                        end else begin
                            px <= px + 4'd1;
                        end
                    end else begin
                        ky    <= ky + 2'd1;
                        k_cnt <= k_cnt + 7'd1;
                    end
                end else begin
                    kx    <= kx + 2'd1;
                    k_cnt <= k_cnt + 7'd1;
                end
            end

            S_PW2_MP2: begin
                if (k_cnt[2:0] == 3'd7) begin
                    k_cnt <= 7'd0;
                    if (dx) begin
                        dx <= 1'b0;
                        if (dy) begin
                            dy <= 1'b0;
                            if (px[2:0] == 3'd7) begin
                                px <= 4'd0;
                                if (py[2:0] == 3'd7) begin
                                    py    <= 4'd0;
                                    state <= S_DRAIN;
                                end else begin
                                    py <= py + 4'd1;
                                end
                            end else begin
                                px <= px + 4'd1;
                            end
                        end else begin
                            dy <= 1'b1;
                        end
                    end else begin
                        dx <= 1'b1;
                    end
                end else begin
                    k_cnt <= k_cnt + 7'd1;
                end
            end

            S_DRAIN: begin
                if (pipe_empty_w) begin
                    sub_cnt <= 3'd0;
                    case (layer_id)
                        L_CONV1: begin
                            if (oc_cnt == 4'd7) begin
                                layer_id <= L_DW2;
                                oc_cnt   <= 4'd0;
                            end else begin
                                oc_cnt <= oc_cnt + 4'd1;
                            end
                            state <= S_LOAD_BIAS;
                        end

                        L_DW2: begin
                            if (oc_cnt == 4'd7) begin
                                layer_id <= L_PW2;
                                oc_cnt   <= 4'd0;
                            end else begin
                                oc_cnt <= oc_cnt + 4'd1;
                            end
                            state <= S_LOAD_BIAS;
                        end

                        L_PW2: begin
                            if (oc_cnt == 4'd15) begin
                                state    <= S_DUAL_POOL;
                                dp_phase <= DP_READ;
                                dp_b     <= 2'd0;
                                dp_c     <= 4'd0;
                                dp_step  <= 5'd0;
                            end else begin
                                oc_cnt <= oc_cnt + 4'd1;
                                state  <= S_LOAD_BIAS;
                            end
                        end

                        default: begin
                            if (oc_cnt == 4'd5) begin
                                state   <= S_ARGMAX;
                                arg_cnt <= 3'd0;
                            end else begin
                                oc_cnt <= oc_cnt + 4'd1;
                                state  <= S_LOAD_BIAS;
                            end
                        end
                    endcase
                end
            end

            S_DUAL_POOL: begin
                case (dp_phase)
                    DP_READ: begin
                        if (dp_step == 5'd16) begin
                            dp_phase <= DP_WR_MAX;
                        end else begin
                            dp_step <= dp_step + 5'd1;
                        end
                    end

                    DP_WR_MAX: begin
                        wb_we_b  <= 1'b1;
                        dp_phase <= DP_WR_AVG;
                    end

                    DP_WR_AVG: begin
                        wb_we_b <= 1'b1;
                        if ((dp_c == 4'd15) && (dp_b == 2'd3)) begin
                            dp_phase <= DP_DONE;
                        end else begin
                            if (dp_c == 4'd15) begin
                                dp_c <= 4'd0;
                                dp_b <= dp_b + 2'd1;
                            end else begin
                                dp_c <= dp_c + 4'd1;
                            end
                            dp_step  <= 5'd0;
                            dp_phase <= DP_READ;
                        end
                    end

                    default: begin
                        // Final FM_B write has committed on this edge
                        layer_id <= L_FC;
                        oc_cnt   <= 4'd0;
                        sub_cnt  <= 3'd0;
                        state    <= S_LOAD_BIAS;
                    end
                endcase
            end

            S_FC: begin
                if (k_cnt == 7'd127) begin
                    k_cnt <= 7'd0;
                    state <= S_DRAIN;
                end else begin
                    k_cnt <= k_cnt + 7'd1;
                end
            end

            S_ARGMAX: begin
                if (arg_cnt == 3'd5) begin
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

// ── Datapath Registers (no reset) ─────────────────────────────────────────────
always @(posedge sys_clk) begin
    // Shift & bias capture from 1-cycle external weight BSRAM
    if (state == S_LOAD_SHIFTS) begin
        case (sub_cnt)
            3'd1: shift_c1  <= wgt_rd_data[3:0];
            3'd2: shift_dw2 <= wgt_rd_data[3:0];
            3'd3: shift_pw2 <= wgt_rd_data[3:0];
            3'd4: shift_fc  <= wgt_rd_data[3:0];
            default: ;
        endcase
    end

    if (state == S_LOAD_BIAS) begin
        case (sub_cnt)
            3'd1: cur_bias_r[7:0]   <= wgt_rd_data;
            3'd2: cur_bias_r[15:8]  <= wgt_rd_data;
            3'd3: cur_bias_r[23:16] <= wgt_rd_data;
            3'd4: cur_bias_r[31:24] <= wgt_rd_data;
            default: ;
        endcase
    end

    // Stage 0 -> Stage 1 metadata
    if (s0_issue_w) begin
        p1_first      <= s0_first_w;
        p1_last       <= s0_last_w;
        p1_zero       <= s0_zero_w;
        p1_pool_first <= s0_pool_first_w;
        p1_pool_last  <= s0_pool_last_w;
        p1_wr_addr    <= s0_wr_addr_w;
    end

    // Stage 1 -> Stage 2 operand capture
    if (p1_v) begin
        p2_act_r      <= p1_zero ? 8'd0 : raw_act_w;
        p2_wgt_r      <= $signed(wgt_rd_data);
        p2_first      <= p1_first;
        p2_last       <= p1_last;
        p2_pool_first <= p1_pool_first;
        p2_pool_last  <= p1_pool_last;
        p2_wr_addr    <= p1_wr_addr;
    end

    // Stage 2 -> Stage 3 multiply
    if (p2_v) begin
        p3_prod_r     <= p2_prod_w;
        p3_first      <= p2_first;
        p3_last       <= p2_last;
        p3_pool_first <= p2_pool_first;
        p3_pool_last  <= p2_pool_last;
        p3_wr_addr    <= p2_wr_addr;
    end

    // Stage 3 -> Stage 4 accumulate
    if (p3_v) begin
        acc_r <= acc_next_w;
        if (p3_last) begin
            p4_acc_r      <= acc_next_w;
            p4_pool_first <= p3_pool_first;
            p4_pool_last  <= p3_pool_last;
            p4_wr_addr    <= p3_wr_addr;
        end
    end

    // Stage 4 -> Writeback / FC logit capture
    if (p4_v) begin
        if (layer_id == L_FC) begin
            logits_r[p4_wr_addr[2:0]] <= fc_clamp_w;
        end else begin
            pool_max_r <= pooled_w;
            if (p4_pool_last) begin
                wb_addr <= p4_wr_addr;
                wb_data <= pooled_w;
            end
        end
    end

    // Dual-pool accumulate & FM_B writeback staging
    if (state == S_DUAL_POOL) begin
        case (dp_phase)
            DP_READ: begin
                if (dp_step == 5'd1) begin
                    dp_max_r <= fm_a_rdata;
                    dp_sum_r <= {4'd0, fm_a_rdata};
                end else if (dp_step >= 5'd2) begin
                    if (fm_a_rdata > dp_max_r) begin
                        dp_max_r <= fm_a_rdata;
                    end
                    dp_sum_r <= dp_sum_r + {4'd0, fm_a_rdata};
                end
            end

            DP_WR_MAX: begin
                wb_addr <= {5'b00000, dp_b, dp_c};
                wb_data <= dp_max_r;
            end

            DP_WR_AVG: begin
                wb_addr <= {5'b00001, dp_b, dp_c};
                wb_data <= dp_sum_r[11:4];
            end

            default: ;
        endcase
    end

    // Sequential Argmax (lowest index wins ties)
    if (state == S_ARGMAX) begin
        if (arg_cnt == 3'd0) begin
            best_idx_r <= 3'd0;
            best_val_r <= logits_r[0];
        end else if (arg_cnt < 3'd5) begin
            if ($signed(logits_r[arg_cnt]) > $signed(best_val_r)) begin
                best_idx_r <= arg_cnt;
                best_val_r <= logits_r[arg_cnt];
            end
        end else begin
            if ($signed(logits_r[3'd5]) > $signed(best_val_r)) begin
                class_out <= 3'd5;
                max_score <= logits_r[3'd5];
            end else begin
                class_out <= best_idx_r;
                max_score <= best_val_r;
            end
            logits_flat <= {logits_r[5], logits_r[4], logits_r[3],
                            logits_r[2], logits_r[1], logits_r[0]};
        end
    end
end

endmodule
`default_nettype wire
