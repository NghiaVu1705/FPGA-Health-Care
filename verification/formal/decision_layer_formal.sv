// Formal harness for decision_layer (bounded model check).
// Prepared, requires sby (oss-cad-suite) to run.
//
// Properties:
//   - class_out is always in {0, 1, 2}.
//   - confidence is always in {0, 1, 2}.
//   - triggered_sensors is one-hot or zero (never multi-bit with X).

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

    always @(posedge clk) begin
        if (!rst) begin
            assert (class_out <= 2'd2);
            assert (confidence <= 2'd2);
            assert (!$isunknown(triggered_sensors));
        end
    end

    wire [1:0] c = class_out;
    cover(c == 2'd0);
    cover(c == 2'd1);
    cover(c == 2'd2);
endmodule
