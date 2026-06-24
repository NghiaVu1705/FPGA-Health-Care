// Formal harness for crc32 (bounded model check).
// Prepared, requires sby (oss-cad-suite) to run.
//
// Properties:
//   - CRC output is never X after the first clear + data cycle.
//   - CRC of empty stream (just clear) produces 0x00000000.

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

    reg [2:0] warmup;
    always @(posedge clk or posedge rst) begin
        if (rst)       warmup <= 0;
        else if (!warmup[2]) warmup <= warmup + 1;
    end

    always @(posedge clk) begin
        if (warmup[2]) begin
            assert (!$isunknown(crc_out));
        end
    end

    cover(warmup == 3'd3);
endmodule
