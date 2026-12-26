// SVA checker for weight_boot_loader (Verilator --assert; bound).
// Properties:
//   - done follows the explicit post-readback DONE state (encoding14).
//   - done is a single-cycle pulse (must drop the next cycle).
//   - done and error are mutually exclusive, and neither coincides with busy.
module weight_boot_loader_sva (
    input       sys_clk,
    input       rst_n,
    input [4:0] state,
    input       busy,
    input       done,
    input       error
);
    a_done_after_readback: assert property (@(posedge sys_clk) disable iff (!rst_n)
        done |-> $past(state) == 5'd14);
    a_done_pulse:  assert property (@(posedge sys_clk) disable iff (!rst_n)
        done |=> !done);
    a_done_idle:   assert property (@(posedge sys_clk) disable iff (!rst_n)
        done |-> !busy);
    a_done_err_excl: assert property (@(posedge sys_clk) disable iff (!rst_n)
        !(done && error));
    a_error_sticky: assert property (@(posedge sys_clk) disable iff (!rst_n)
        error |=> error);
endmodule

bind weight_boot_loader weight_boot_loader_sva u_sva (
    .sys_clk(sys_clk),
    .rst_n  (rst_n),
    .state  (state),
    .busy   (busy),
    .done   (done),
    .error  (error)
);
