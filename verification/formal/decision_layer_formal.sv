// Formal harness for decision_layer (bounded model check).
// Prepared, requires sby (oss-cad-suite) to run.
//
// Properties:
//   - class_out is always in {0, 1, 2}.
//   - confidence is always in {0, 1, 2}.
//   - Outputs remain stable when no new class bundle is accepted.
//   - Every triggered-sensor bit corresponds to a non-normal input class.

module decision_layer_formal (
    input       clk,
    input       rst,
    input [1:0] eeg_class,
    input [1:0] ecg_class,
    input [1:0] emg_class,
    input [1:0] spo2_class,
    input [1:0] temp_class,
    input       classes_valid,
    output [1:0] class_out,
    output [4:0] triggered_sensors,
    output [1:0] confidence
);
    decision_layer u_dut (
        .sys_clk           (clk),
        .rst_n             (~rst),
        .eeg_class         (eeg_class),
        .ecg_class         (ecg_class),
        .emg_class         (emg_class),
        .spo2_class        (spo2_class),
        .temp_class        (temp_class),
        .classes_valid     (classes_valid),
        .class_out         (class_out),
        .triggered_sensors (triggered_sensors),
        .confidence        (confidence)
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

    always @(posedge clk) begin
        if (f_past_valid && !rst) begin
            assert (class_out <= 2'd2);
            assert (confidence <= 2'd2);
            if ($past(!rst && !classes_valid)) begin
                assert ($stable(class_out));
                assert ($stable(confidence));
                assert ($stable(triggered_sensors));
            end
            if ($past(!rst && classes_valid)) begin
                assert (triggered_sensors[4] == ($past(eeg_class)  != 2'd0));
                assert (triggered_sensors[3] == ($past(ecg_class)  != 2'd0));
                assert (triggered_sensors[2] == ($past(emg_class)  != 2'd0));
                assert (triggered_sensors[1] == ($past(spo2_class) != 2'd0));
                assert (triggered_sensors[0] == ($past(temp_class) != 2'd0));
            end
        end
    end

    wire [1:0] c = class_out;
    always @(posedge clk) begin
        cover(c == 2'd0);
        cover(c == 2'd1);
        cover(c == 2'd2);
    end
endmodule
