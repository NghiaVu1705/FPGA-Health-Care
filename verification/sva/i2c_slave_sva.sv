// SVA checker for i2c_slave (Verilator --assert; bound).
// Properties:
//   - FSM state is legal including readback/read-ACK states.
module i2c_slave_sva (
    input             sys_clk,
    input             rst_n,
    input [3:0]       state
);
    a_state_legal: assert property (@(posedge sys_clk) disable iff (!rst_n)
        state <= 4'd8);

    c_state_idle:  cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd0);
    c_state_addr:  cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd1);
    c_state_ack_a: cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd2);
    c_state_reg:   cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd3);
    c_state_ack_r: cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd4);
    c_state_data:  cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd5);
    c_state_ack_d: cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd6);
endmodule

bind i2c_slave i2c_slave_sva u_sva (
    .sys_clk(sys_clk),
    .rst_n  (rst_n),
    .state  (state)
);
