`default_nettype none
// =============================================================================
// scheduler_formal_stubs.sv — Abstract Formal Submodule Stubs for
//                             biomed_ai_subsystem Control Verification
// =============================================================================
//
// Replaces the heavy datapath/memory leaf modules (`ddr3_weight_prefetcher`,
// `weight_cache`, `stft_top`, `cnn_top`) with clean, port-exact formal
// abstractions while keeping the REAL `biomed_ai_subsystem`,
// `threshold_proc`, and `decision_layer` RTL intact.
//
// Two compilation modes:
//   - Default (safety: P-SCH-01 / P-SCH-02): Maximally permissive / adversarial
//     leaf behavior — arbitrary prefetch latency/data/errors (including
//     unsolicited fault), arbitrary STFT valid, arbitrary premature or
//     invalid-class CNN completions, and arbitrary weight cache reads while
//     `pipe_run_cnn` is high. Zero fairness assumptions.
//   - `-DFORMAL_LIVENESS` (liveness: P-LIVE-01): Bounded downstream fairness
//     envelope — prefetch finishes in 1..2 cycles with valid modality weight
//     bytes from `ddr_rd_data`, STFT asserts `spec_valid` after 2 samples, and
//     CNN asserts `done` within 1..2 cycles with legal `class_out < NUM_CLASSES`.
// =============================================================================

module ddr3_weight_prefetcher #(
    parameter [2:0]   CMD_READ       = 3'b001,
    parameter integer BEATS          = 832,
    parameter integer ADDR_W         = 15,
    parameter integer TIMEOUT_CYCLES = 65536
)(
    input  wire              sys_clk,
    input  wire              rst_n,
    input  wire              start,
    input  wire [28:0]       base_addr,
    output reg               busy,
    output reg               done,
    output reg               error,

    input  wire              ddr_cmd_ready,
    output wire [2:0]        ddr_cmd,
    output wire              ddr_cmd_en,
    output wire [28:0]       ddr_addr,
    input  wire [255:0]      ddr_rd_data,
    input  wire              ddr_rd_data_valid,
    input  wire              ddr_rd_data_end,

    output wire              cache_wr_en,
    output wire [ADDR_W-1:0] cache_wr_addr,
    output wire [7:0]        cache_wr_data
);

`ifdef FORMAL_LIVENESS
    // Bounded-fairness prefetch stub: writes 1 modality-keyed byte from
    // ddr_rd_data (with 0 or 1 symbolic stall cycle), then pulses `done` on
    // the cycle strictly after `cache_wr_en` so model_crc is finalized.
    localparam [1:0]
        S_IDLE  = 2'd0,
        S_WRITE = 2'd1;

    reg [1:0]  st;
    reg [28:0] base_r;
    reg        stalled;
    (* anyseq *) reg f_stall_once;

    wire [7:0] lane_byte =
        (base_r == 29'h0000_0000) ? ddr_rd_data[7:0]   :
        (base_r == 29'h0001_0000) ? ddr_rd_data[15:8]  :
                                    ddr_rd_data[23:16];

    wire do_stall = (st == S_WRITE) && f_stall_once && !stalled;
    wire do_emit  = (st == S_WRITE) && !do_stall;

    assign ddr_cmd       = CMD_READ;
    assign ddr_cmd_en    = (st == S_WRITE);
    assign ddr_addr      = base_r;
    assign cache_wr_en   = do_emit;
    assign cache_wr_addr = {ADDR_W{1'b0}};
    assign cache_wr_data = lane_byte;

    always @(posedge sys_clk or negedge rst_n) begin
        if (!rst_n) begin
            st      <= S_IDLE;
            base_r  <= 29'd0;
            stalled <= 1'b0;
            busy    <= 1'b0;
            done    <= 1'b0;
            error   <= 1'b0;
        end else begin
            done  <= 1'b0;
            error <= 1'b0;
            case (st)
                S_IDLE: begin
                    busy    <= 1'b0;
                    stalled <= 1'b0;
                    if (start) begin
                        base_r <= base_addr;
                        busy   <= 1'b1;
                        st     <= S_WRITE;
                    end
                end
                S_WRITE: begin
                    if (do_stall) begin
                        stalled <= 1'b1;
                    end else begin
                        done    <= 1'b1;
                        busy    <= 1'b0;
                        stalled <= 1'b0;
                        st      <= S_IDLE;
                    end
                end
                default: begin
                    st   <= S_IDLE;
                    busy <= 1'b0;
                end
            endcase
        end
    end
`else
    // Unconstrained safety stub: models arbitrary latency, symbolic write bytes,
    // normal completion (done strictly after last cache_wr_en), and sticky
    // errors from IDLE or RUN (matching real ddr3_weight_prefetcher contract).
    localparam [1:0]
        S_IDLE  = 2'd0,
        S_RUN   = 2'd1,
        S_DONE  = 2'd2,
        S_FAULT = 2'd3;

    reg [1:0]        st;
    reg [28:0]       base_r;
    reg [ADDR_W-1:0] wr_addr_r;

    (* anyseq *) reg       f_emit_byte;
    (* anyseq *) reg       f_finish_now;
    (* anyseq *) reg       f_raise_err;
    (* anyseq *) reg [7:0] f_byte_data;

    assign ddr_cmd       = CMD_READ;
    assign ddr_cmd_en    = (st == S_RUN) && !error;
    assign ddr_addr      = base_r;
    assign cache_wr_en   = (st == S_RUN) && !error && !f_raise_err && f_emit_byte;
    assign cache_wr_addr = wr_addr_r;
    assign cache_wr_data = f_byte_data;

    always @(posedge sys_clk or negedge rst_n) begin
        if (!rst_n) begin
            st        <= S_IDLE;
            base_r    <= 29'd0;
            wr_addr_r <= {ADDR_W{1'b0}};
            busy      <= 1'b0;
            done      <= 1'b0;
            error     <= 1'b0;
        end else begin
            done <= 1'b0;
            if (f_raise_err) begin
                error <= 1'b1;
                busy  <= 1'b0;
                st    <= S_FAULT;
            end else begin
                case (st)
                    S_IDLE: begin
                        busy <= 1'b0;
                        if (start) begin
                            base_r    <= base_addr;
                            wr_addr_r <= {ADDR_W{1'b0}};
                            busy      <= 1'b1;
                            st        <= S_RUN;
                        end
                    end
                    S_RUN: begin
                        if (f_emit_byte) begin
                            wr_addr_r <= wr_addr_r + {{(ADDR_W-1){1'b0}}, 1'b1};
                        end
                        if (f_finish_now) begin
                            st <= S_DONE;
                        end
                    end
                    S_DONE: begin
                        done <= 1'b1;
                        busy <= 1'b0;
                        st   <= S_IDLE;
                    end
                    S_FAULT: begin
                        busy <= 1'b0;
                    end
                    default: begin
                        error <= 1'b1;
                        busy  <= 1'b0;
                        st    <= S_FAULT;
                    end
                endcase
            end
        end
    end
`endif

endmodule


module weight_cache (
    input  wire        clk,
    input  wire        wr_en,
    input  wire [14:0] wr_addr,
    input  wire [7:0]  wr_data,
    input  wire        apb_we,
    input  wire        apb_re,
    input  wire [12:0] apb_addr,
    input  wire [3:0]  apb_wstrb,
    input  wire [31:0] apb_wdata,
    output reg  [31:0] apb_rdata,
    input  wire        rd_en,
    input  wire [14:0] rd_addr,
    output reg  [63:0] rd_data64,
    output reg  [7:0]  rd_data
);
    reg [7:0] last_written;

    always @(posedge clk) begin
        if (wr_en) begin
            last_written <= wr_data;
        end
        if (rd_en) begin
            rd_data   <= last_written;
            rd_data64 <= {8{last_written}};
        end
        if (apb_re) begin
            apb_rdata <= 32'd0;
        end
    end
endmodule


module stft_top (
    input  wire               sys_clk,
    input  wire               rst_n,
    input  wire signed [15:0] sample_in,
    input  wire               sample_valid,
    output reg  [7:0]         spec_out,
    output reg                spec_valid,
    input  wire               spec_ready,
    output wire [5:0]         hamming_rom_addr,
    input  wire [7:0]         hamming_rom_data,
    output wire [4:0]         twiddle_rom_addr,
    input  wire [31:0]        twiddle_rom_data,
    input  wire               raw_rd_en,
    input  wire [10:0]        raw_rd_addr,
    output wire signed [15:0] raw_rd_data,
    output reg  [15:0]        raw_mav_counts,
    output reg  [15:0]        spec_ac_mean_q4,
    output reg  [11:0]        adc_rail_count
);
    assign hamming_rom_addr = 6'd0;
    assign twiddle_rom_addr = 5'd0;
    assign raw_rd_data      = 16'sd0;

`ifdef FORMAL_LIVENESS
    // Frame-count abstraction matches FRAME_SAMPLES=2 in run-local DUT copy.
    reg [1:0] cnt;

    always @(posedge sys_clk or negedge rst_n) begin
        if (!rst_n) begin
            cnt             <= 2'd0;
            spec_valid      <= 1'b0;
            spec_out        <= 8'd0;
            raw_mav_counts  <= 16'd0;
            spec_ac_mean_q4 <= 16'd0;
            adc_rail_count  <= 12'd0;
        end else begin
            if (sample_valid && cnt < 2'd2) begin
                cnt <= cnt + 2'd1;
                if (cnt == 2'd1) begin
                    spec_valid <= 1'b1;
                    spec_out   <= sample_in[7:0];
                end
            end else if (spec_valid && spec_ready) begin
                spec_valid <= 1'b0;
            end
        end
    end
`else
    (* anyseq *) reg        f_spec_valid;
    (* anyseq *) reg [7:0]  f_spec_out;
    (* anyseq *) reg [15:0] f_raw_mav;
    (* anyseq *) reg [15:0] f_spec_ac_q4;
    (* anyseq *) reg [11:0] f_rail_cnt;

    always @(posedge sys_clk or negedge rst_n) begin
        if (!rst_n) begin
            spec_valid      <= 1'b0;
            spec_out        <= 8'd0;
            raw_mav_counts  <= 16'd0;
            spec_ac_mean_q4 <= 16'd0;
            adc_rail_count  <= 12'd0;
        end else begin
            spec_valid      <= f_spec_valid;
            spec_out        <= f_spec_out;
            raw_mav_counts  <= f_raw_mav;
            spec_ac_mean_q4 <= f_spec_ac_q4;
            adc_rail_count  <= f_rail_cnt;
        end
    end
`endif
endmodule


module cnn_top #(
    parameter integer NUM_CLASSES = 6,
    parameter integer CLASS_BITS  = 3
)(
    input  wire                  sys_clk,
    input  wire                  rst_n,
    output wire                  raw_rd_en,
    output wire [10:0]           raw_rd_addr,
    input  wire signed [15:0]    raw_rd_data,
    input  wire [7:0]            spec_in,
    input  wire                  spec_valid,
    input  wire                  spec_start,
    output wire                  spec_ready,
    output wire                  wgt_rd_en,
    output wire [14:0]           wgt_rd_addr,
    input  wire [63:0]           wgt_rd_data,
    output reg  [CLASS_BITS-1:0] class_out,
    output reg  signed [7:0]     max_score,
    output reg  [47:0]           logits_flat,
    output reg  [7:0]            top1_top2_margin,
    output wire [383:0]          fc1_flat,
    output wire [7:0]            tile_mode,
    output reg                   done,
    output reg                   busy,
    output reg  [19:0]           cycle_count
);
    assign fc1_flat  = 384'd0;
    assign tile_mode = 8'd0;
`ifdef FORMAL_LIVENESS
    // Bounded-fairness CNN stub: after spec_valid, completes in 1..2 cycles
    // with a symbolic legal class_out < NUM_CLASSES.
    localparam [1:0]
        C_IDLE  = 2'd0,
        C_STALL = 2'd1,
        C_DONE  = 2'd2;

    reg [1:0] st;
    (* anyseq *) reg                  f_cnn_stall;
    (* anyseq *) reg [CLASS_BITS-1:0] f_legal_class;

    wire [CLASS_BITS-1:0] safe_cls =
        ({{(32-CLASS_BITS){1'b0}}, f_legal_class} < NUM_CLASSES) ? f_legal_class : {CLASS_BITS{1'b0}};

    assign raw_rd_en   = 1'b0;
    assign raw_rd_addr = 11'd0;
    assign spec_ready  = (st == C_IDLE);
    assign wgt_rd_en   = rst_n && (st != C_IDLE);
    assign wgt_rd_addr = 15'd0;

    always @(posedge sys_clk or negedge rst_n) begin
        if (!rst_n) begin
            st               <= C_IDLE;
            done             <= 1'b0;
            busy             <= 1'b0;
            class_out        <= {CLASS_BITS{1'b0}};
            max_score        <= 8'sd0;
            logits_flat      <= 48'd0;
            top1_top2_margin <= 8'd0;
            cycle_count      <= 20'd0;
        end else begin
            done <= 1'b0;
            case (st)
                C_IDLE: begin
                    busy <= 1'b0;
                    if (spec_valid) begin
                        busy <= 1'b1;
                        if (f_cnn_stall) begin
                            st <= C_STALL;
                        end else begin
                            done      <= 1'b1;
                            class_out <= safe_cls;
                            st        <= C_DONE;
                        end
                    end
                end
                C_STALL: begin
                    done      <= 1'b1;
                    class_out <= safe_cls;
                    st        <= C_DONE;
                end
                C_DONE: begin
                    busy <= 1'b0;
                end
                default: begin
                    st   <= C_IDLE;
                    busy <= 1'b0;
                end
            endcase
        end
    end
`else
    // Unconstrained safety stub: while pipe_run_cnn (rst_n) is high, CNN may
    // assert wgt_rd_en and pulse done on ANY cycle (including prematurely during
    // ST_COLLECT) with ANY class_out (including invalid codes >= NUM_CLASSES).
    (* anyseq *) reg                  f_wgt_rd_en;
    (* anyseq *) reg [14:0]           f_wgt_rd_addr;
    (* anyseq *) reg                  f_cnn_done;
    (* anyseq *) reg [CLASS_BITS-1:0] f_cnn_class;
    (* anyseq *) reg signed [7:0]     f_max_score;
    (* anyseq *) reg [7:0]            f_margin;

    assign raw_rd_en   = 1'b0;
    assign raw_rd_addr = 11'd0;
    assign spec_ready  = 1'b1;
    assign wgt_rd_en   = rst_n && f_wgt_rd_en;
    assign wgt_rd_addr = f_wgt_rd_addr;

    always @(posedge sys_clk or negedge rst_n) begin
        if (!rst_n) begin
            done             <= 1'b0;
            busy             <= 1'b0;
            class_out        <= {CLASS_BITS{1'b0}};
            max_score        <= 8'sd0;
            logits_flat      <= 48'd0;
            top1_top2_margin <= 8'd0;
            cycle_count      <= 20'd0;
        end else begin
            done             <= f_cnn_done;
            busy             <= !f_cnn_done;
            class_out        <= f_cnn_class;
            max_score        <= f_max_score;
            logits_flat      <= 48'd0;
            top1_top2_margin <= f_margin;
            cycle_count      <= 20'd1;
        end
    end
`endif
endmodule
`default_nettype wire
