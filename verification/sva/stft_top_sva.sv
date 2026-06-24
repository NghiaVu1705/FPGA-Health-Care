// SVA checker for stft_top (Verilator --assert; bound).
// Properties:
//   - FSM state is always legal (ST_IDLE=0..ST_OUTPUT=5).
//   - spec_valid is never X.
module stft_top_sva (
    input       sys_clk,
    input       rst_n,
    input [2:0] state,
    input       spec_valid
);
    a_state_legal: assert property (@(posedge sys_clk) disable iff (!rst_n)
        state <= 3'd5);
    a_valid_no_x:  assert property (@(posedge sys_clk) disable iff (!rst_n)
        !$isunknown(spec_valid));

    c_state_idle:    cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd0);
    c_state_hamming: cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd1);
    c_state_fft:     cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd2);
    c_state_mag:     cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd3);
    c_state_next:    cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd4);
    c_state_output:  cover property (@(posedge sys_clk) disable iff (!rst_n) state == 3'd5);
endmodule

bind stft_top stft_top_sva u_sva (
    .sys_clk    (sys_clk),
    .rst_n      (rst_n),
    .state      (state),
    .spec_valid (spec_valid)
);
