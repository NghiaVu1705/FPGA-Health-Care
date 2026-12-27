`default_nettype none
// =============================================================================
// cnn_top.v — BioTF-MinGRU Unified Time-Frequency Accelerator Top Wrapper
// =============================================================================
//
// Dual-tap biomedical AI inference wrapper:
//   - Tap 1 (Raw-1D): 1-cycle synchronous read port (`raw_rd_en`, `raw_rd_addr`,
//     `raw_rd_data`) directly addressing `stft_top.u_sample_buf` (2048 x INT16,
//     0 extra sample BSRAMs).
//   - Tap 2 (2D Spectral): Receives 32x32 (1024-byte) UINT8 AC-Sqrt + Hop-Log2
//     spectrogram stream into `u_spec_buf` (1 BSRAM), then launches `cnn_engine`
//     reading weights from the external 32 KB (4096 x 64-bit) `weight_cache`.
//
// Outputs:
//   - `class_out` (0..5), `max_score` (signed INT8), `logits_flat` (6 x INT8),
//     `top1_top2_margin` (unsigned UINT8 `top1 - top2` over `active_classes`),
//     1-cycle `done` pulse, `busy`, and `cycle_count` (`[19:0]`).
// =============================================================================
module cnn_top #(
    /* verilator lint_off UNUSEDPARAM */
    parameter integer NUM_CLASSES = 6,
    /* verilator lint_on UNUSEDPARAM */
    parameter integer CLASS_BITS  = 3
)(
    input  wire                  sys_clk,
    input  wire                  rst_n,

    // Tap 1: Raw 2048xINT16 waveform 1-cycle sync read port
    output wire                  raw_rd_en,
    output wire [10:0]           raw_rd_addr,
    input  wire signed [15:0]    raw_rd_data,

    // Tap 2: Spectrogram ingress (32x32 UINT8, row-major t=0..31, f=0..31)
    input  wire [7:0]            spec_in,
    input  wire                  spec_valid,
    input  wire                  spec_start,
    output wire                  spec_ready,

    // External 32 KB (4096x64) weight tile BSRAM read port (1-cycle sync read)
    output wire                  wgt_rd_en,
    output wire [14:0]           wgt_rd_addr,
    input  wire [63:0]           wgt_rd_data,

    // Classification, OOD confidence, and AE350 co-processing outputs
    output reg  [CLASS_BITS-1:0] class_out,
    output reg  signed [7:0]     max_score,
    output reg  [47:0]           logits_flat,
    output reg  [7:0]            top1_top2_margin,
    output wire [383:0]          fc1_flat,
    output wire [7:0]            tile_mode,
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
wire [7:0]        eng_margin;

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

// ── BioTF-MinGRU Unified 8-DSP SIMD Compute Engine ───────────────────────────
cnn_engine u_engine (
    .sys_clk          (sys_clk),
    .rst_n            (rst_n),
    .start            (eng_start),
    .busy             (eng_busy),
    .done             (eng_done),
    .raw_rd_en        (raw_rd_en),
    .raw_rd_addr      (raw_rd_addr),
    .raw_rd_data      (raw_rd_data),
    .spec_rd_en       (eng_spec_rd_en),
    .spec_rd_addr     (eng_spec_rd_addr),
    .spec_rd_data     (eng_spec_rd_data),
    .wgt_rd_en        (wgt_rd_en),
    .wgt_rd_addr      (wgt_rd_addr),
    .wgt_rd_data      (wgt_rd_data),
    .class_out        (eng_class_out),
    .max_score        (eng_max_score),
    .logits_flat      (eng_logits_flat),
    .top1_top2_margin (eng_margin),
    .fc1_flat         (fc1_flat),
    .tile_mode        (tile_mode)
);

// ── Top Ingress & Inference Control FSM (synchronous reset) ───────────────────
always @(posedge sys_clk) begin
    if (!rst_n) begin
        state            <= ST_IDLE;
        spec_cnt         <= 10'd0;
        eng_start        <= 1'b0;
        class_out        <= {CLASS_BITS{1'b0}};
        max_score        <= 8'sd0;
        logits_flat      <= 48'd0;
        top1_top2_margin <= 8'd0;
        done             <= 1'b0;
        cycle_count      <= 20'd0;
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
                    class_out        <= eng_class_out[CLASS_BITS-1:0];
                    max_score        <= eng_max_score;
                    logits_flat      <= eng_logits_flat;
                    top1_top2_margin <= eng_margin;
                    done             <= 1'b1;
                    state            <= ST_IDLE;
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
