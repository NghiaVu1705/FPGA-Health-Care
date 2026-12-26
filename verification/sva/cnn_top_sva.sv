// SVA checker for cnn_top (TinyCNN-v2, Verilator --assert; bound).
// Properties:
//   - FSM state is always legal (ST_IDLE=0, ST_SPEC=1, ST_INFER=2).
//   - class_out is within [0, NUM_CLASSES-1] when done pulses.
//   - done is a single-cycle pulse.
module cnn_top_sva #(
    parameter integer NUM_CLASSES = 6,
    parameter integer CLASS_BITS  = 3
)(
    input                  sys_clk,
    input                  rst_n,
    input [1:0]            state,
    input [CLASS_BITS-1:0] class_out,
    input                  done,
    input                  spec_ready
);
    a_state_legal: assert property (@(posedge sys_clk) disable iff (!rst_n)
        state <= 2'd2);
    a_class_range: assert property (@(posedge sys_clk) disable iff (!rst_n)
        done |-> ({{(32-CLASS_BITS){1'b0}}, class_out} < NUM_CLASSES));
    a_done_pulse: assert property (@(posedge sys_clk) disable iff (!rst_n)
        done |=> !done);
    a_spec_ready_not_infer: assert property (@(posedge sys_clk) disable iff (!rst_n)
        (state == 2'd2) |-> !spec_ready);

    c_state_idle:  cover property (@(posedge sys_clk) disable iff (!rst_n) state == 2'd0);
    c_state_spec:  cover property (@(posedge sys_clk) disable iff (!rst_n) state == 2'd1);
    c_state_infer: cover property (@(posedge sys_clk) disable iff (!rst_n) state == 2'd2);
    c_done_pulse:  cover property (@(posedge sys_clk) disable iff (!rst_n) done);
endmodule

bind cnn_top cnn_top_sva #(
    .NUM_CLASSES(NUM_CLASSES),
    .CLASS_BITS(CLASS_BITS)
) u_sva (
    .sys_clk   (sys_clk),
    .rst_n     (rst_n),
    .state     (state),
    .class_out (class_out),
    .done      (done),
    .spec_ready(spec_ready)
);
