// Formal harness for rtl/common/sync_fifo.v, reduced DEPTH=4/AW=2,
// CLEAR_ENABLE=1.
// Honest scope & assumptions:
// - Parameterized at reduced DEPTH=4/AW=2, CLEAR_ENABLE=1 (does NOT prove
//   DEPTH=256/AW=8 synthesis parameters directly).
// - Startup Reset is assumed high on cycle 0 (!past_valid) and !Reset forever
//   thereafter; arbitrary in-flight/asynchronous Reset is NOT modeled here
//   (covered by simulation).
// - Synchronous WrEn, RdEn, Clear, and Data are unconstrained (* anyseq *).
// - Auxiliary inductive invariants bind DUT internal pointers (dut.wr_ptr,
//   dut.rd_ptr) and every currently occupied slot of dut.mem[] to the ghost
//   oracle so unbounded k-induction (sync_fifo_prove.sby) closes without
//   weakening any external contract assertions.
module sync_fifo_formal(input clk);
    localparam integer DEPTH = 4;
    localparam integer AW    = 2;

    (* anyseq *) reg        Reset, WrEn, RdEn, Clear;
    (* anyseq *) reg [15:0] Data;
    wire [15:0] Q;
    wire        Empty, Full, RdValid;
    wire [AW:0] Count;

    sync_fifo #(.DEPTH(DEPTH), .AW(AW), .CLEAR_ENABLE(1)) dut (
        .Reset (Reset),
        .clk   (clk),
        .WrEn  (WrEn),
        .RdEn  (RdEn),
        .Data  (Data),
        .Q     (Q),
        .Empty (Empty),
        .Full  (Full),
        .Count (Count),
        .RdValid(RdValid),
        .Clear (Clear)
    );

    reg          past_valid = 1'b0;
    reg [15:0]   oracle [0:DEPTH-1];
    reg [AW:0]   m_wptr, m_rptr;
    reg [15:0]   model_q;
    reg          model_rdvalid;

    wire [AW:0]   model_count = m_wptr - m_rptr;
    wire          model_empty = (m_wptr == m_rptr);
    wire          model_full  = (m_wptr[AW-1:0] == m_rptr[AW-1:0]) &&
                                (m_wptr[AW] != m_rptr[AW]);
    wire          do_write = !Clear && WrEn && !model_full;
    wire          do_read  = !Clear && RdEn && !model_empty;

    // Internal DUT observation wires bound by the Yosys formal script
    // (`flatten; memory_map; connect -set \obs_* \dut.*`) so rtl/common/sync_fifo.v
    // remains completely unmodified while k-induction binds oracle[] and pointers
    // directly to dut.wr_ptr, dut.rd_ptr, and dut.mem[0..3].
    (* anyseq *) reg [AW:0] obs_wr_ptr;
    (* anyseq *) reg [AW:0] obs_rd_ptr;
    (* anyseq *) reg [15:0] obs_mem0;
    (* anyseq *) reg [15:0] obs_mem1;
    (* anyseq *) reg [15:0] obs_mem2;
    (* anyseq *) reg [15:0] obs_mem3;

    wire [15:0] obs_mem [0:DEPTH-1];
    assign obs_mem[0] = obs_mem0;
    assign obs_mem[1] = obs_mem1;
    assign obs_mem[2] = obs_mem2;
    assign obs_mem[3] = obs_mem3;

    // Ghost-memory invariant: every currently occupied FIFO slot (modular
    // distance from rd_ptr strictly less than occupancy count) matches oracle[].
    genvar g;
    generate
        for (g = 0; g < DEPTH; g = g + 1) begin : g_slot_inv
            wire [AW-1:0] slot_addr = g[AW-1:0];
            wire [AW-1:0] slot_dist = slot_addr - m_rptr[AW-1:0];
            wire          slot_live = ({1'b0, slot_dist} < model_count);
            always @(posedge clk) begin
                if (past_valid && slot_live) begin
                    assert(obs_mem[g] == oracle[g]);
                end
            end
        end
    endgenerate

    always @(posedge clk) begin
        past_valid <= 1'b1;
        if (!past_valid) begin
            assume(Reset);
        end else begin
            assume(!Reset);
        end

        if (past_valid) begin
            // Inductive pointer & occupancy invariants tying DUT state to oracle.
            assert(obs_wr_ptr == m_wptr);
            assert(obs_rd_ptr == m_rptr);
            assert(Count == model_count);
            assert(Empty == model_empty);
            assert(Full == model_full);
            assert(!(Empty && Full));
            assert(model_count <= DEPTH);
            // Held output and registered read-valid behavior.
            assert(Q == model_q);
            assert(RdValid == model_rdvalid);
            // Covers show reachability/vacuity of the bounded trace.
            cover(Full);
            cover(model_empty && WrEn);
            cover(model_full && RdEn);
            cover(!model_empty && model_rdvalid);
            cover(Clear && !model_empty);
            cover(model_count == DEPTH && do_read);
            cover(do_read && do_write && model_count == (DEPTH - 1));
            cover(m_wptr[AW] && m_rptr[AW]);
        end

        if (Reset) begin
            m_wptr        <= {(AW+1){1'b0}};
            m_rptr        <= {(AW+1){1'b0}};
            model_q       <= 16'd0;
            model_rdvalid <= 1'b0;
        end else if (Clear) begin
            m_wptr        <= {(AW+1){1'b0}};
            m_rptr        <= {(AW+1){1'b0}};
            model_q       <= 16'd0;
            model_rdvalid <= 1'b0;
        end else begin
            if (do_write) begin
                oracle[m_wptr[AW-1:0]] <= Data;
                m_wptr <= m_wptr + 1'b1;
            end
            if (do_read) begin
                model_q       <= oracle[m_rptr[AW-1:0]];
                model_rdvalid <= 1'b1;
                m_rptr        <= m_rptr + 1'b1;
            end else begin
                model_rdvalid <= 1'b0;
            end
        end
    end
endmodule
