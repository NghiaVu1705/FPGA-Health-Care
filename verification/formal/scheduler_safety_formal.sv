`default_nettype none
// =============================================================================
// scheduler_safety_formal.sv — P-SCH-01 & P-SCH-02 Formal Top
// =============================================================================
// Verifies the REAL `rtl/soc/biomed_ai_subsystem.v` (EXTENDED_CONTRACT=1,
// ENABLE_APB=0, PIPELINE_FLUSH_CYCLES=1, CNN_INFER_TIMEOUT=4) with run-local
// FRAME_SAMPLES=2 control abstraction and unconstrained leaf stubs.
//
// Assumptions: ONLY initial startup reset (1 cycle). Zero fairness assumptions.
// All channel ready/valid/discontinuity/epoch/frame_id/timestamp/CRC/flush/
// calibration inputs and leaf stub behaviors are completely symbolic.
// Internal protocol assertions/covers are inserted immediately before
// `endmodule` of the run-local DUT copy from
// `scheduler_safety_properties.svh`.
// =============================================================================
module scheduler_safety_formal (
    input wire sys_clk
);
    (* anyseq *) reg        rst_n;
    (* anyseq *) reg signed [15:0] eeg_sample, ecg_sample, emg_sample;
    (* anyseq *) reg        eeg_valid, ecg_valid, emg_valid;
    (* anyseq *) reg        eeg_frame_ready, ecg_frame_ready, emg_frame_ready;
    (* anyseq *) reg [7:0]  spo2_raw, temp_raw;
    (* anyseq *) reg        vitals_updated, ddr_calib_ok;
    (* anyseq *) reg        acquisition_flush;
    (* anyseq *) reg [31:0] timestamp_now;
    (* anyseq *) reg [31:0] eeg_epoch, ecg_epoch, emg_epoch;
    (* anyseq *) reg [31:0] eeg_frame_id, ecg_frame_id, emg_frame_id;
    (* anyseq *) reg [31:0] eeg_frame_timestamp, ecg_frame_timestamp, emg_frame_timestamp;
    (* anyseq *) reg        eeg_discontinuity, ecg_discontinuity, emg_discontinuity;
    (* anyseq *) reg        spo2_valid, temp_valid;
    (* anyseq *) reg [31:0] spo2_timestamp, temp_timestamp;
    (* anyseq *) reg [31:0] expected_eeg_crc, expected_ecg_crc, expected_emg_crc;
    (* anyseq *) reg        expected_model_crc_valid;

    wire       eeg_ready, ecg_ready, emg_ready;
    wire       eeg_reserve, ecg_reserve, emg_reserve;
    wire [5:0] hamming_rom_addr;
    wire [4:0] twiddle_rom_addr;
    wire [2:0] ddr_cmd;
    wire       ddr_cmd_en;
    wire [28:0] ddr_addr;
    wire [1:0] active_channel;
    wire       ai_busy, weights_ready, weight_prefetch_error, cnn_timeout_error;
    wire [1:0] final_class, confidence;
    wire [4:0] triggered_sensors;
    wire [2:0] eeg_class_out, ecg_class_out, emg_class_out;
    wire       decision_update;
    wire       result_valid;
    wire [1:0] result_channel;
    wire [31:0] result_frame_id, result_epoch, result_timestamp, result_model_id;
    wire       eeg_class_valid_out, ecg_class_valid_out, emg_class_valid_out;
    wire [4:0] source_valid_out, source_stale_out, source_error_out;
    wire       decision_valid, invalid_code_fault, cnn_invalid_class_error, model_integrity_error;
    wire [2:0] warmup_count;
    wire [47:0] cnn_logits_out;
    wire signed [7:0] cnn_max_score_out;
    wire [19:0] cnn_cycle_count_out;
    wire [31:0] apb_prdata;
    wire       apb_pready, apb_pslverr;
    wire [15:0] ext_irq;
    wire       sw_auto_sched_en, sw_mode_override, sw_soft_reset_pulse;
    wire [1:0] sw_replay_case;
    wire       sw_uart_tx_sel, sw_led_override, osd_sw_override, osd_sw_commit_pulse;
    wire [5:0] sw_led_out;
    wire [31:0] osd_sw_summary, osd_sw_vitals;
    wire [127:0] osd_sw_banner;

    biomed_ai_subsystem #(
        .EXTENDED_CONTRACT     (1'b1),
        .ENABLE_APB            (0),
        .NUM_CLASSES           (6),
        .CLASS_BITS            (3),
        .PIPELINE_FLUSH_CYCLES (5'd1),
        .CNN_INFER_TIMEOUT     (24'd4)
    ) dut (
        .sys_clk                  (sys_clk),
        .rst_n                    (rst_n),
        .eeg_sample               (eeg_sample),
        .eeg_valid                (eeg_valid),
        .eeg_frame_ready          (eeg_frame_ready),
        .eeg_ready                (eeg_ready),
        .ecg_sample               (ecg_sample),
        .ecg_valid                (ecg_valid),
        .ecg_frame_ready          (ecg_frame_ready),
        .ecg_ready                (ecg_ready),
        .emg_sample               (emg_sample),
        .emg_valid                (emg_valid),
        .emg_frame_ready          (emg_frame_ready),
        .emg_ready                (emg_ready),
        .spo2_raw                 (spo2_raw),
        .temp_raw                 (temp_raw),
        .vitals_updated           (vitals_updated),
        .ddr_calib_ok             (ddr_calib_ok),
        .hamming_rom_addr         (hamming_rom_addr),
        .hamming_rom_data         (8'd0),
        .twiddle_rom_addr         (twiddle_rom_addr),
        .twiddle_rom_data         (32'd0),
        .ddr_cmd_ready            (1'b1),
        .ddr_cmd                  (ddr_cmd),
        .ddr_cmd_en               (ddr_cmd_en),
        .ddr_addr                 (ddr_addr),
        .ddr_rd_data              (256'd0),
        .ddr_rd_data_valid        (1'b0),
        .ddr_rd_data_end          (1'b0),
        .active_channel           (active_channel),
        .ai_busy                  (ai_busy),
        .weights_ready            (weights_ready),
        .weight_prefetch_error    (weight_prefetch_error),
        .cnn_timeout_error        (cnn_timeout_error),
        .final_class              (final_class),
        .triggered_sensors        (triggered_sensors),
        .confidence               (confidence),
        .eeg_class_out            (eeg_class_out),
        .ecg_class_out            (ecg_class_out),
        .emg_class_out            (emg_class_out),
        .decision_update          (decision_update),
        .acquisition_flush        (acquisition_flush),
        .timestamp_now            (timestamp_now),
        .eeg_epoch                (eeg_epoch),
        .ecg_epoch                (ecg_epoch),
        .emg_epoch                (emg_epoch),
        .eeg_frame_id             (eeg_frame_id),
        .ecg_frame_id             (ecg_frame_id),
        .emg_frame_id             (emg_frame_id),
        .eeg_frame_timestamp      (eeg_frame_timestamp),
        .ecg_frame_timestamp      (ecg_frame_timestamp),
        .emg_frame_timestamp      (emg_frame_timestamp),
        .eeg_discontinuity        (eeg_discontinuity),
        .ecg_discontinuity        (ecg_discontinuity),
        .emg_discontinuity        (emg_discontinuity),
        .spo2_valid               (spo2_valid),
        .temp_valid               (temp_valid),
        .spo2_timestamp           (spo2_timestamp),
        .temp_timestamp           (temp_timestamp),
        .eeg_reserve              (eeg_reserve),
        .ecg_reserve              (ecg_reserve),
        .emg_reserve              (emg_reserve),
        .result_valid             (result_valid),
        .result_channel           (result_channel),
        .result_frame_id          (result_frame_id),
        .result_epoch             (result_epoch),
        .result_timestamp         (result_timestamp),
        .result_model_id          (result_model_id),
        .eeg_class_valid_out      (eeg_class_valid_out),
        .ecg_class_valid_out      (ecg_class_valid_out),
        .emg_class_valid_out      (emg_class_valid_out),
        .source_valid_out         (source_valid_out),
        .source_stale_out         (source_stale_out),
        .source_error_out         (source_error_out),
        .decision_valid           (decision_valid),
        .warmup_count             (warmup_count),
        .invalid_code_fault       (invalid_code_fault),
        .cnn_invalid_class_error  (cnn_invalid_class_error),
        .expected_eeg_crc         (expected_eeg_crc),
        .expected_ecg_crc         (expected_ecg_crc),
        .expected_emg_crc         (expected_emg_crc),
        .expected_model_crc_valid (expected_model_crc_valid),
        .model_integrity_error    (model_integrity_error),
        .cnn_logits_out           (cnn_logits_out),
        .cnn_max_score_out        (cnn_max_score_out),
        .cnn_cycle_count_out      (cnn_cycle_count_out),
        .apb_psel                 (1'b0),
        .apb_penable              (1'b0),
        .apb_pwrite               (1'b0),
        .apb_paddr                (32'd0),
        .apb_pwdata               (32'd0),
        .apb_pstrb                (4'd0),
        .apb_prdata               (apb_prdata),
        .apb_pready               (apb_pready),
        .apb_pslverr              (apb_pslverr),
        .ext_irq                  (ext_irq),
        .csr_ddr_calib_sys        (ddr_calib_ok),
        .csr_boot_run_enable      (1'b1),
        .csr_mode_replay          (1'b0),
        .csr_replay_case          (2'd0),
        .csr_ddr_bridge_err       (1'b0),
        .csr_sensor_overflow_err  (1'b0),
        .csr_vitals_invalid       (1'b0),
        .csr_btn_status           (4'd0),
        .csr_mode_epoch           (16'd0),
        .csr_eeg_queue_stat       (32'd0),
        .csr_ecg_queue_stat       (32'd0),
        .csr_emg_queue_stat       (32'd0),
        .csr_proto_err_cnt        (32'd0),
        .sw_auto_sched_en         (sw_auto_sched_en),
        .sw_mode_override         (sw_mode_override),
        .sw_replay_case           (sw_replay_case),
        .sw_soft_reset_pulse      (sw_soft_reset_pulse),
        .sw_uart_tx_sel           (sw_uart_tx_sel),
        .sw_led_override          (sw_led_override),
        .sw_led_out               (sw_led_out),
        .osd_sw_override          (osd_sw_override),
        .osd_sw_commit_pulse      (osd_sw_commit_pulse),
        .osd_sw_summary           (osd_sw_summary),
        .osd_sw_vitals            (osd_sw_vitals),
        .osd_sw_banner            (osd_sw_banner)
    );

    reg f_past_valid = 1'b0;
    always @(posedge sys_clk) begin
        f_past_valid <= 1'b1;
        if (!f_past_valid) assume(!rst_n);
        else               assume(rst_n);

        // Top-level blackbox mutual-exclusion & modality-legality checks
        if (f_past_valid && rst_n) begin
            assert(active_channel <= 2'd2);
            assert($onehot0({eeg_reserve, ecg_reserve, emg_reserve}));
            assert($onehot0({eeg_ready, ecg_ready, emg_ready}));
            assert(!((eeg_reserve || ecg_reserve || emg_reserve) && (eeg_ready || ecg_ready || emg_ready)));
            if (result_valid) begin
                assert(result_channel <= 2'd2);
            end
        end
    end
endmodule
`default_nettype wire
