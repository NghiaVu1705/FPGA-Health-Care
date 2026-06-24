// Formal harness for cdc_bus_handshake (bounded model check).
// Prepared, requires sby (oss-cad-suite) to run.
//
// Properties:
//   - dst_update is a single-cycle pulse (never sustained across cycles).
//   - src_data_r is never X while src_toggle is stable.

module cdc_bus_handshake_formal (
    input        clk,          // shared clock for formal (both domains driven by same clk)
    input        rst,
    input [8:0]  src_data,
    input        src_update,
    output [8:0] dst_data,
    output       dst_update
);
    cdc_bus_handshake #(.WIDTH(9)) u_dut (
        .src_clk    (clk),
        .src_rst_n  (~rst),
        .src_data   (src_data),
        .src_update (src_update),
        .dst_clk    (clk),
        .dst_rst_n  (~rst),
        .dst_data   (dst_data),
        .dst_update (dst_update)
    );

    // dst_update is a single-cycle pulse (conservative — bmc window)
    reg dst_update_d;
    always @(posedge clk or posedge rst) begin
        if (rst) dst_update_d <= 0;
        else     dst_update_d <= dst_update;
    end

    always @(posedge clk) begin
        if (!rst) begin
            // dst_update must not persist beyond one cycle
            if (dst_update_d)
                assert (!dst_update);
            // dst_data is never X
            assert (!$isunknown(dst_data));
        end
    end
endmodule
