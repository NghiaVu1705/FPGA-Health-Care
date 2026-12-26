// Metadata-enabled decision safety. Initial reset required; arbitrary input
// severities/events/valid/stale/error/epoch clear thereafter. No oracle changes.
module decision_layer_formal (
 input clk, rst, classes_valid, epoch_clear,
 input [1:0] eeg_class, ecg_class, emg_class, spo2_class, temp_class,
 input [4:0] source_valid, source_stale, source_error,
 output [1:0] class_out, confidence,
 output [4:0] triggered_sensors
);
 wire decision_valid, decision_update, invalid_code_fault;
 wire [2:0] warmup_count;
 wire bad_code = eeg_class == 3 || ecg_class == 3 || emg_class == 3 || spo2_class == 3 || temp_class == 3;
 wire metadata_ok = (&source_valid) && !(|source_stale) && !(|source_error);
 wire eligible = metadata_ok && !bad_code;
 decision_layer #(.REQUIRE_METADATA(1)) dut (
  .sys_clk(clk), .rst_n(!rst), .classes_valid(classes_valid),
  .eeg_class(eeg_class), .ecg_class(ecg_class), .emg_class(emg_class), .spo2_class(spo2_class), .temp_class(temp_class),
  .source_valid(source_valid), .source_stale(source_stale), .source_error(source_error), .epoch_clear(epoch_clear),
  .class_out(class_out), .confidence(confidence), .triggered_sensors(triggered_sensors),
  .decision_valid(decision_valid), .decision_update(decision_update), .warmup_count(warmup_count), .invalid_code_fault(invalid_code_fault)
 );
 reg past_valid=0;
 always @(posedge clk) begin
  past_valid <= 1;
  if (!past_valid) assume(rst);
  if (past_valid && !rst && $past(!rst)) begin
   assert(class_out <= 2);
   assert(confidence <= 2);
   assert(warmup_count <= 5);
   if (decision_valid) begin
    assert(eligible && !epoch_clear && !invalid_code_fault);
    assert(warmup_count == 5);
   end
   if ($past(epoch_clear)) begin
    assert(warmup_count == 0);
    assert(!decision_update);
   end else begin
    assert(decision_update == $past(classes_valid && eligible));
    if ($past(!classes_valid || !metadata_ok)) begin
     assert($stable(class_out));
     assert($stable(confidence));
     assert($stable(triggered_sensors));
    end
    if ($past(classes_valid && metadata_ok && bad_code)) begin
     assert(!decision_update);
     assert(class_out == 2);
     assert($stable(warmup_count));
    end
    if ($past(classes_valid && eligible)) begin
     assert(triggered_sensors == {$past(eeg_class)!=0,$past(ecg_class)!=0,$past(emg_class)!=0,$past(spo2_class)!=0,$past(temp_class)!=0});
    end
   end
   cover(decision_valid);
   cover(decision_update && class_out == 2);
   cover(invalid_code_fault && !decision_valid);
  end
 end
endmodule
