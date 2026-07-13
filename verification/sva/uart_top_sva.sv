// SVA checker for uart_top (Verilator --assert; bound).
// Properties:
//   - emg_sample is never X when emg_valid is asserted.
//   - a completed frame returns to sync and valid is a one-cycle pulse.
module uart_top_sva (
    input            sys_clk,
    input            rst_n,
    input [1:0]      frame_st,
    input [15:0]     emg_sample,
    input            emg_valid
);
    a_emg_no_x:   assert property (@(posedge sys_clk) disable iff (!rst_n)
        emg_valid |-> !$isunknown(emg_sample));
    a_valid_at_sync: assert property (@(posedge sys_clk) disable iff (!rst_n)
        emg_valid |-> frame_st == 2'd0);
    a_valid_one_cycle: assert property (@(posedge sys_clk) disable iff (!rst_n)
        emg_valid |=> !emg_valid);

    c_frame_sync: cover property (@(posedge sys_clk) disable iff (!rst_n) frame_st == 2'd0);
    c_frame_hi:   cover property (@(posedge sys_clk) disable iff (!rst_n) frame_st == 2'd1);
    c_frame_lo:   cover property (@(posedge sys_clk) disable iff (!rst_n) frame_st == 2'd2);
    c_frame_chk:  cover property (@(posedge sys_clk) disable iff (!rst_n) frame_st == 2'd3);
endmodule

bind uart_top uart_top_sva u_sva (
    .sys_clk    (sys_clk),
    .rst_n      (rst_n),
    .frame_st   (frame_st),
    .emg_sample (emg_sample),
    .emg_valid  (emg_valid)
);
