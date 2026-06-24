// SVA checker for threshold_proc (Verilator --assert; bound).
// threshold_proc is purely combinational — use immediate assertions.
// Properties:
//   - spo2_class is always in {0=Normal, 1=Abnormal, 2=Critical}.
//   - temp_class is always in {0=Normal, 1=Abnormal, 2=Critical}.
module threshold_proc_sva (
    input [1:0] spo2_class,
    input [1:0] temp_class
);
    always_comb begin
        assert (spo2_class <= 2'd2) else $error("spo2_class out of range: %0d", spo2_class);
        assert (temp_class <= 2'd2) else $error("temp_class out of range: %0d", temp_class);
    end
endmodule

bind threshold_proc threshold_proc_sva u_sva (
    .spo2_class(spo2_class),
    .temp_class(temp_class)
);
