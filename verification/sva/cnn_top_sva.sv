// SVA checker for cnn_top (Verilator --assert; bound).
// Properties:
//   - FSM state is always legal (ST_LOAD=0..ST_DONE=4).
//   - class_out is within [0, NUM_CLASSES-1] when class_valid.
module cnn_top_sva #(
    parameter NUM_CLASSES = 3,
    parameter CLASS_BITS = (NUM_CLASSES <= 2) ? 1 : $clog2(NUM_CLASSES)
)(
    input                       sys_clk,
    input                       rst_n,
    input [2:0]                 state,
    input [CLASS_BITS-1:0]      class_out,
    input                       class_valid
);
    localparam integer MAX_CLASS = NUM_CLASSES - 1;

    a_state_legal: assert property (@(posedge sys_clk) disable iff (!rst_n)
        state <= 3'd4);
    a_class_range: assert property (@(posedge sys_clk) disable iff (!rst_n)
        class_valid |-> class_out < NUM_CLASSES);

    c_state_load:  cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd0);
    c_state_ready: cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd1);
    c_state_spec:  cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd2);
    c_state_infer: cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd3);
    c_state_done:  cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd4);
endmodule

bind cnn_top cnn_top_sva #(
    .NUM_CLASSES(NUM_CLASSES),
    .CLASS_BITS(CLASS_BITS)
) u_sva (
    .sys_clk     (sys_clk),
    .rst_n       (rst_n),
    .state       (state),
    .class_out   (class_out),
    .class_valid (class_valid)
);
