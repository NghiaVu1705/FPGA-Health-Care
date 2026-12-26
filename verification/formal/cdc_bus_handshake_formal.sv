// Multiclock digital safety harness. Source updates are unconstrained.
// Both clocks may pause indefinitely; no liveness claim is made. Initial
// cancellation reset is required; subsequent one-sided resets are arbitrary.
module cdc_bus_handshake_formal (
    input src_clk, dst_clk,
    input src_rst_n, dst_rst_n,
    input [8:0] src_data,
    input src_update,
    output [8:0] dst_data,
    output dst_update
);
    cdc_bus_handshake #(.WIDTH(9)) dut (
        .src_clk(src_clk), .dst_clk(dst_clk),
        .src_rst_n(src_rst_n), .dst_rst_n(dst_rst_n),
        .src_data(src_data), .src_update(src_update),
        .dst_data(dst_data), .dst_update(dst_update)
    );
    always @* if ($initstate) begin
        assume(!src_rst_n);
        assume(!dst_rst_n);
    end
    // Internal protocol properties are inserted from the owned checker into a
    // run-local copy. No hierarchical-reference implicit wires are permitted.
endmodule
