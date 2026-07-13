// Formal harness for cdc_bus_handshake (bounded model check).
// Prepared, requires sby (oss-cad-suite) to run.
//
// Properties:
//   - Each accepted source update arrives at the destination with identical data.
//   - dst_update is a one-cycle pulse under the documented update-rate contract.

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

    reg f_past_valid;
    initial f_past_valid = 1'b0;
    always @(posedge clk) begin
        f_past_valid <= 1'b1;
        if (!f_past_valid)
            assume (rst);
        else if ($past(!rst))
            assume (!rst);
    end

    // Model the module's documented source contract: updates are spaced far
    // enough for the two-flop toggle synchronizer to observe each transition.
    reg [2:0] update_gap;
    always @(posedge clk) begin
        if (rst) begin
            update_gap <= 3'd7;
        end else begin
            if (src_update) begin
                assume (update_gap >= 3'd4);
                update_gap <= 3'd0;
            end else if (update_gap != 3'd7) begin
                update_gap <= update_gap + 3'd1;
            end
        end
    end

    reg [8:0] expected_data;
    always @(posedge clk) begin
        if (rst)
            expected_data <= 9'd0;
        else if (src_update)
            expected_data <= src_data;
        if (!rst && dst_update)
            assert (dst_data == expected_data);
    end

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
        end
    end

    always @(posedge clk)
        cover(dst_update);
endmodule
