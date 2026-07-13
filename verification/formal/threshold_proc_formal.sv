// Formal harness for threshold_proc (combinational — bounded model check).
// Prepared, requires sby (oss-cad-suite) to run.
//
// Properties:
//   - Both classifiers exactly implement the clinical threshold table in config.py.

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
        assert (spo2_class == ((spo2_raw < 8'd90) ? 2'd2 :
                              (spo2_raw < 8'd95) ? 2'd1 : 2'd0));
        assert (temp_class == ((temp_raw > 8'd78 || temp_raw < 8'd70) ? 2'd2 :
                              (temp_raw > 8'd75 || temp_raw < 8'd72) ? 2'd1 : 2'd0));
    end
endmodule
