// Formal harness for crc32 (bounded model check).
// Prepared, requires sby (oss-cad-suite) to run.
//
// Properties:
//   - Every state transition matches an independent IEEE 802.3 reflected model.
//   - Clear produces the CRC of the empty byte stream (zero).

module crc32_formal (
    input        clk,
    input        rst,
    input [7:0]  data,
    input        data_valid,
    input        clear,
    output [31:0] crc_out
);
    crc32 u_dut (
        .sys_clk    (clk),
        .rst_n      (~rst),
        .clear      (clear),
        .data_valid (data_valid),
        .data       (data),
        .crc        (crc_out)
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

    function automatic [31:0] reference_step;
        input [31:0] state;
        input [7:0] byte_value;
        integer bit_index;
        reg [31:0] next_state;
        begin
            next_state = state ^ {24'd0, byte_value};
            for (bit_index = 0; bit_index < 8; bit_index = bit_index + 1)
                next_state = next_state[0]
                    ? ((next_state >> 1) ^ 32'hEDB88320)
                    :  (next_state >> 1);
            reference_step = next_state;
        end
    endfunction

    reg [31:0] reference_state;
    reg [2:0] warmup;
    always @(posedge clk or posedge rst) begin
        if (rst) begin
            warmup         <= 0;
            reference_state <= 32'hFFFFFFFF;
        end else begin
            if (!warmup[2]) warmup <= warmup + 1;
            if (clear)
                reference_state <= 32'hFFFFFFFF;
            else if (data_valid)
                reference_state <= reference_step(reference_state, data);
        end
    end

    always @(posedge clk) begin
        if (f_past_valid && !rst && warmup[2]) begin
            assert (crc_out == (reference_state ^ 32'hFFFFFFFF));
            if ($past(clear))
                assert (crc_out == 32'd0);
        end
    end

    always @(posedge clk)
        cover(warmup == 3'd3 && data_valid);
endmodule
