`default_nettype none
// =============================================================================
// cnn_top.v — TinyCNN-v2 Accelerator Top Wrapper (BSRAM Spectrogram + Engine)
// =============================================================================
//
// Receives a 32x32 (1024-byte) UINT8 spectrogram stream (row-major: t=0..31,
// f=0..31) into a single BSRAM (`u_spec_buf`, zero FFs), then runs `cnn_engine`
// reading weights on the fly from an external 2048x8 1-cycle-latency BSRAM port
// (zero weight FFs).
//
// Handshake:
//   - `spec_ready` is high in ST_IDLE and ST_SPEC, low during ST_INFER.
//   - Accepts both `spec_start=1` simultaneous with byte 0 (`spec_valid=1`)
//     and `spec_start=1` one or more cycles before byte 0 (`spec_valid=0`),
//     with arbitrary `spec_valid=0` gaps between bytes.
//   - Asserts `done` for 1 clock cycle upon inference completion; `class_out`,
//     `max_score`, `logits_flat` (6 x signed INT8, class 0 in [7:0] .. class 5
//     in [47:40]), and `cycle_count` remain latched until the next completion.
// =============================================================================
module cnn_top #(
    /* verilator lint_off UNUSEDPARAM */
    parameter integer NUM_CLASSES = 6,
    /* verilator lint_on UNUSEDPARAM */
    parameter integer CLASS_BITS  = 3
)(
    input  wire                  sys_clk,
    input  wire                  rst_n,

    // Spectrogram ingress: 32x32 UINT8, row-major (t=0..31, f=0..31)
    input  wire [7:0]            spec_in,
    input  wire                  spec_valid,
    input  wire                  spec_start,
    output wire                  spec_ready,

    // External 2048x8 weight tile BSRAM read port (1-cycle synchronous read)
    output wire                  wgt_rd_en,
    output wire [10:0]           wgt_rd_addr,
    input  wire [7:0]            wgt_rd_data,

    // Classification outputs
    output reg  [CLASS_BITS-1:0] class_out,
    output reg  signed [7:0]     max_score,
    output reg  [47:0]           logits_flat,
    output reg                   done,
    output wire                  busy,
    output reg  [19:0]           cycle_count
);

localparam [1:0]
    ST_IDLE  = 2'd0,
    ST_SPEC  = 2'd1,
    ST_INFER = 2'd2;

reg  [1:0] state;
reg  [9:0] spec_cnt;
reg        eng_start;

wire              eng_busy;
wire              eng_done;
wire [2:0]        eng_class_out;
wire signed [7:0] eng_max_score;
wire [47:0]       eng_logits_flat;

assign spec_ready = (state == ST_IDLE) || (state == ST_SPEC);
assign busy       = (state != ST_IDLE) || eng_busy;

// ── Spectrogram BSRAM (1024x8 = 1 BSRAM, zero FFs) ────────────────────────────
wire       spec_wr_en   = ((state == ST_IDLE) && spec_start && spec_valid) ||
                          ((state == ST_SPEC) && spec_valid);
wire [9:0] spec_wr_addr = (state == ST_IDLE) ? 10'd0 : spec_cnt;

wire       eng_spec_rd_en;
wire [9:0] eng_spec_rd_addr;
wire [7:0] eng_spec_rd_data;

sdp_ram #(
    .DATA_W (8),
    .DEPTH  (1024),
    .ADDR_W (10)
) u_spec_buf (
    .clk   (sys_clk),
    .we    (spec_wr_en),
    .waddr (spec_wr_addr),
    .wdata (spec_in),
    .re    (eng_spec_rd_en),
    .raddr (eng_spec_rd_addr),
    .rdata (eng_spec_rd_data)
);

// ── TinyCNN Compute Engine ────────────────────────────────────────────────────
cnn_engine u_engine (
    .sys_clk      (sys_clk),
    .rst_n        (rst_n),
    .start        (eng_start),
    .busy         (eng_busy),
    .done         (eng_done),
    .spec_rd_en   (eng_spec_rd_en),
    .spec_rd_addr (eng_spec_rd_addr),
    .spec_rd_data (eng_spec_rd_data),
    .wgt_rd_en    (wgt_rd_en),
    .wgt_rd_addr  (wgt_rd_addr),
    .wgt_rd_data  (wgt_rd_data),
    .class_out    (eng_class_out),
    .max_score    (eng_max_score),
    .logits_flat  (eng_logits_flat)
);

// ── Top Ingress & Inference Control FSM (synchronous reset) ───────────────────
always @(posedge sys_clk) begin
    if (!rst_n) begin
        state       <= ST_IDLE;
        spec_cnt    <= 10'd0;
        eng_start   <= 1'b0;
        class_out   <= {CLASS_BITS{1'b0}};
        max_score   <= 8'sd0;
        logits_flat <= 48'd0;
        done        <= 1'b0;
        cycle_count <= 20'd0;
    end else begin
        eng_start <= 1'b0;
        done      <= 1'b0;

        case (state)
            ST_IDLE: begin
                if (spec_start) begin
                    state    <= ST_SPEC;
                    spec_cnt <= spec_valid ? 10'd1 : 10'd0;
                end
            end

            ST_SPEC: begin
                if (spec_valid) begin
                    if (spec_cnt == 10'd1023) begin
                        spec_cnt    <= 10'd0;
                        eng_start   <= 1'b1;
                        cycle_count <= 20'd0;
                        state       <= ST_INFER;
                    end else begin
                        spec_cnt <= spec_cnt + 10'd1;
                    end
                end
            end

            ST_INFER: begin
                if (eng_done) begin
                    class_out   <= eng_class_out[CLASS_BITS-1:0];
                    max_score   <= eng_max_score;
                    logits_flat <= eng_logits_flat;
                    done        <= 1'b1;
                    state       <= ST_IDLE;
                end else if (cycle_count != 20'hFFFFF) begin
                    cycle_count <= cycle_count + 20'd1;
                end
            end

            default: begin
                state    <= ST_IDLE;
                spec_cnt <= 10'd0;
            end
        endcase
    end
end

endmodule
`default_nettype wire
