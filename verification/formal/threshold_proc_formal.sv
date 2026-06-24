// Formal harness for threshold_proc (combinational — bounded model check).
// Prepared, requires sby (oss-cad-suite) to run.
//
// Properties:
//   - spo2_class is always in {0, 1, 2}.
//   - temp_class is always in {0, 1, 2}.

module threshold_proc_formal (
    input [7:0]  spo2_raw,
    input [7:0]  temp_raw,
    output [1:0] spo2_class,
    output [1:0] temp_class
);
    threshold_proc u_dut (
        .spo2_raw   (spo2_raw),
        .temp_raw   (temp_raw),
        .spo2_class (spo2_class),
        .temp_class (temp_class)
    );

    always @* begin
        assert (spo2_class <= 2'd2);
        assert (temp_class <= 2'd2);
    end
endmodule
