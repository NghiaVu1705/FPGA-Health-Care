// =============================================================================
// scheduler_safety_properties.svh — Inserted inside run-local copy
//   of `biomed_ai_subsystem` by `run_formal.py` (FRAME_SAMPLES=2 control
//   abstraction, zero fairness assumptions).
// Covers P-SCH-01 (owner/tag stability, ready-only RR dispatch, no non-ready
// reservation) and P-SCH-02 (single-modality mutual exclusion, no concurrent
// tile clobbering, complete-frame / CRC / epoch single-commit safety).
// =============================================================================
localparam [11:0] F_FRAME_SAMPLES = 12'd2;

reg        f_past_valid = 1'b0;
reg        f_tx_active = 1'b0;
reg [1:0]  f_owner = 2'd0;
reg [31:0] f_frame_id = 32'd0;
reg [31:0] f_epoch = 32'd0;
reg [31:0] f_timestamp = 32'd0;
reg [31:0] f_exp_crc = 32'd0;
reg        f_exp_crc_valid = 1'b0;
reg [11:0] f_tx_samples = 12'd0;
reg        f_tx_prefetch_ok = 1'b0;
reg        f_tx_committed = 1'b0;
reg        f_seen_eeg_commit = 1'b0;
reg        f_seen_cancel = 1'b0;
reg        f_seen_abort = 1'b0;

wire [2:0] f_reserve_vec = {eeg_reserve, ecg_reserve, emg_reserve};
wire [2:0] f_ready_vec   = {eeg_ready, ecg_ready, emg_ready};
wire       f_any_reserve = |f_reserve_vec;
wire       f_any_ready   = |f_ready_vec;
wire [1:0] f_reserved_ch = eeg_reserve ? CH_EEG : (ecg_reserve ? CH_ECG : CH_EMG);
wire [1:0] f_next_rr_exp = (f_reserved_ch == CH_EMG) ? CH_EEG : (f_reserved_ch + 2'd1);
wire       f_in_active   = (state != ST_IDLE) && (state != ST_FAULT);

// Independent expected ready-only round-robin selection oracle
wire f_eeg_ok = eeg_frame_ready && !eeg_disc;
wire f_ecg_ok = ecg_frame_ready && !ecg_disc;
wire f_emg_ok = emg_frame_ready && !emg_disc;
wire [1:0] f_rr_expected_ch =
    (rr_next == CH_EEG) ? (f_eeg_ok ? CH_EEG : (f_ecg_ok ? CH_ECG : CH_EMG)) :
    (rr_next == CH_ECG) ? (f_ecg_ok ? CH_ECG : (f_emg_ok ? CH_EMG : CH_EEG)) :
                          (f_emg_ok ? CH_EMG : (f_eeg_ok ? CH_EEG : CH_ECG));

always @(posedge sys_clk) begin
    f_past_valid <= 1'b1;
    if (!rst_n) begin
        f_tx_active       <= 1'b0;
        f_owner           <= 2'd0;
        f_frame_id        <= 32'd0;
        f_epoch           <= 32'd0;
        f_timestamp       <= 32'd0;
        f_exp_crc         <= 32'd0;
        f_exp_crc_valid   <= 1'b0;
        f_tx_samples      <= 12'd0;
        f_tx_prefetch_ok  <= 1'b0;
        f_tx_committed    <= 1'b0;
        f_seen_eeg_commit <= 1'b0;
        f_seen_cancel     <= 1'b0;
        f_seen_abort      <= 1'b0;
    end else begin
        // ── P-SCH-01: Legal FSM/channel encoding ─────────────────────────────
        assert((state == ST_IDLE) || (state == ST_PREFETCH) || (state == ST_RESET) ||
               (state == ST_COLLECT) || (state == ST_WAIT) || (state == ST_NEXT) ||
               (state == ST_CANCEL) || (state == ST_FAULT));
        assert(channel <= CH_EMG);
        assert(rr_next <= CH_EMG);
        assert(sw_auto_sched_en && !sw_mode_active);

        // ── P-SCH-01: Ready-only reservation (no non-ready/discontinuous/faulted dispatch)
        if (eeg_reserve) assert((state == ST_IDLE) && eeg_frame_ready && !eeg_disc && ddr_calib_ok && !flush_w && !core_fault_local);
        if (ecg_reserve) assert((state == ST_IDLE) && ecg_frame_ready && !ecg_disc && ddr_calib_ok && !flush_w && !core_fault_local);
        if (emg_reserve) assert((state == ST_IDLE) && emg_frame_ready && !emg_disc && ddr_calib_ok && !flush_w && !core_fault_local);

        // ── P-SCH-01: Exact round-robin priority selection & pointer advance ─
        if (f_any_reserve) begin
            assert(f_reserved_ch == f_rr_expected_ch);
        end
        if (f_past_valid && $past(rst_n)) begin
            if ($past(f_any_reserve)) begin
                assert(channel == $past(f_reserved_ch));
                assert(rr_next == $past(f_next_rr_exp));
            end else begin
                assert(rr_next == $past(rr_next));
            end
        end

        // ── P-SCH-01: Single owner & tag stability throughout active transaction
        if (f_in_active) begin
            assert(f_tx_active);
            assert(channel == f_owner);
            assert(tx_frame_id == f_frame_id);
            assert(tx_epoch == f_epoch);
            assert(tx_timestamp == f_timestamp);
            assert(tx_expected_crc == f_exp_crc);
            assert(tx_expected_crc_valid == f_exp_crc_valid);
            assert(!f_any_reserve);
        end
        if (prefetch_start) begin
            assert(state == ST_PREFETCH);
            assert(channel == f_owner);
            assert(!prefetch_busy);
        end

        // ── P-SCH-02: Single active modality mutual exclusion & ready ownership
        assert($onehot0(f_reserve_vec));
        assert($onehot0(f_ready_vec));
        assert(!(f_any_reserve && f_any_ready));
        if (eeg_ready) assert((state == ST_COLLECT) && (channel == CH_EEG) && weights_ready && (sample_count < F_FRAME_SAMPLES));
        if (ecg_ready) assert((state == ST_COLLECT) && (channel == CH_ECG) && weights_ready && (sample_count < F_FRAME_SAMPLES));
        if (emg_ready) assert((state == ST_COLLECT) && (channel == CH_EMG) && weights_ready && (sample_count < F_FRAME_SAMPLES));

        // ── P-SCH-02: No concurrent weight-tile clobbering (prefetch vs CNN) ─
        assert(!(pipe_run_stft && prefetch_busy));
        assert(!(pipe_run_cnn  && prefetch_busy));
        assert(!(cache_wr_en   && wgt_rd_en));
        if (weights_ready) begin
            assert(!prefetch_busy && !prefetch_start && !weight_prefetch_error);
        end
        if (cache_wr_en) begin
            assert(((state == ST_PREFETCH) || (state == ST_CANCEL)) && !model_valid && !weights_ready && !pipe_run_cnn);
        end

        // ── P-SCH-02: Complete-frame, model-integrity, epoch single-commit ───
        assert(sample_count <= F_FRAME_SAMPLES);
        if (f_in_active) begin
            assert(sample_count == f_tx_samples);
        end
        if (commit_event) begin
            assert(f_tx_active);
            assert((state == ST_WAIT) && (sample_count == F_FRAME_SAMPLES) && (f_tx_samples == F_FRAME_SAMPLES));
            assert(f_tx_prefetch_ok && model_valid && weights_ready);
            assert(integrity_matches && ((~model_crc) == f_exp_crc) && expected_model_crc_valid && !expected_crc_mismatch);
            if (f_past_valid && $past(rst_n && !f_any_reserve)) begin
                assert($past(selected_expected_crc) == f_exp_crc);
            end
            assert(((channel == CH_EEG) ? eeg_epoch : (channel == CH_ECG) ? ecg_epoch : emg_epoch) == f_epoch);
            assert(!tx_ep_mismatch);
            assert(!flush_w && !selected_discontinuity && ddr_calib_ok && !calib_lost && !core_fault_local && !integrity_revoked);
            assert(cnn_done && ({{(32-CLASS_BITS){1'b0}}, cnn_class} < NUM_CLASSES));
            assert(!f_tx_committed);
        end
        if (result_valid) begin
            assert(f_past_valid && $past(rst_n && commit_event));
            assert(!$past(result_valid));
            assert(state == ST_NEXT);
            assert(result_channel == f_owner);
            assert(result_frame_id == f_frame_id);
            assert(result_epoch == f_epoch);
            assert(result_timestamp == f_timestamp);
            assert(result_model_id == f_exp_crc);
            // Non-active modalities' committed class registers are never clobbered
            if (result_channel == CH_EEG) begin
                assert($stable(ecg_class_r) && $stable(emg_class_r));
            end else if (result_channel == CH_ECG) begin
                assert($stable(eeg_class_r) && $stable(emg_class_r));
            end else begin
                assert($stable(eeg_class_r) && $stable(ecg_class_r));
            end
        end

        // ── P-SCH-02: Registered 1-cycle CRC-mismatch detection contract ────
        if (f_past_valid && $past(rst_n && !f_any_reserve && (selected_expected_crc != tx_expected_crc))) begin
            assert(expected_crc_mismatch);
        end

        // ── P-SCH-02: Sticky fault isolation (no commit/reserve/ready after fault)
        if (f_past_valid && $past(rst_n && core_fault_local)) begin
            assert(core_fault_local);
        end
        if (core_fault_local) begin
            assert(!weights_ready && !commit_event && !f_any_reserve && !f_any_ready);
        end
        if (state == ST_FAULT) begin
            assert(!model_valid && (committed_valid == 3'd0) && !ai_busy && !result_valid && !f_any_reserve && !f_any_ready);
        end

        // ── Ghost oracle state transitions ───────────────────────────────────
        if (f_any_reserve) begin
            f_tx_active      <= 1'b1;
            f_owner          <= f_reserved_ch;
            f_frame_id       <= eeg_reserve ? eeg_frame_id : (ecg_reserve ? ecg_frame_id : emg_frame_id);
            f_epoch          <= eeg_reserve ? eeg_epoch : (ecg_reserve ? ecg_epoch : emg_epoch);
            f_timestamp      <= eeg_reserve ? eeg_frame_timestamp : (ecg_reserve ? ecg_frame_timestamp : emg_frame_timestamp);
            f_exp_crc        <= eeg_reserve ? expected_eeg_crc : (ecg_reserve ? expected_ecg_crc : expected_emg_crc);
            f_exp_crc_valid  <= expected_model_crc_valid;
            f_tx_samples     <= 12'd0;
            f_tx_prefetch_ok <= 1'b0;
            f_tx_committed   <= 1'b0;
        end else begin
            if ((state == ST_PREFETCH) && prefetch_started && prefetch_done &&
                integrity_matches && !integrity_revoked && !transaction_bad) begin
                f_tx_prefetch_ok <= 1'b1;
            end
            if ((state == ST_COLLECT) && sample_fire && !integrity_revoked && !transaction_bad) begin
                f_tx_samples <= f_tx_samples + 12'd1;
            end
            if (commit_event) begin
                f_tx_committed <= 1'b1;
            end
            if ((state == ST_NEXT) || (state == ST_FAULT) || (state == ST_IDLE)) begin
                f_tx_active <= 1'b0;
            end
        end

        if (result_valid && (result_channel == CH_EEG)) f_seen_eeg_commit <= 1'b1;
        if (state == ST_CANCEL)                         f_seen_cancel     <= 1'b1;
        if (((state == ST_COLLECT) || (state == ST_WAIT)) && transaction_bad && !integrity_revoked) begin
            f_seen_abort <= 1'b1;
        end

        // ── Reachability covers (non-vacuity across normal + fault paths) ────
        cover(result_valid && (result_channel == CH_EEG));
        cover(f_seen_eeg_commit && result_valid && (result_channel == CH_ECG));
        cover(f_seen_cancel && f_any_reserve);
        cover(model_integrity_error && (state == ST_FAULT));
        cover(cnn_timeout_error && (state == ST_FAULT));
        cover(cnn_invalid_class_error && (state == ST_FAULT));
        cover(f_seen_abort && (state == ST_IDLE));
    end
end
