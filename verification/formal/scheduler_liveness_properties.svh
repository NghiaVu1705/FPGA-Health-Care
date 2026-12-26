// =============================================================================
// scheduler_liveness_properties.svh — Inserted inside run-local copy
//   of `biomed_ai_subsystem` by `run_formal.py` (FRAME_SAMPLES=2 control
//   abstraction, explicit downstream fairness envelope).
// Covers P-LIVE-01: bounded progress, no deadlock, and 3-way round-robin
// no-starvation under explicit fairness assumptions, with reachability covers
// proving ST_COLLECT, ST_WAIT, result_valid (all 3 modalities), and stalls.
// =============================================================================
// Exact worst-case bounds for FRAME_SAMPLES=2, PIPELINE_FLUSH_CYCLES=1,
// <=1 stall cycle in prefetch, <=1 stall cycle per sample, <=1 stall in CNN:
//   - Single reserved TX (`reserve` -> `result_valid`): <= 15 cycles
//   - Waiting ready channel (not currently running) -> `reserve` even under
//     3-way simultaneous contention: <= 32 cycles
//   - Waiting ready channel -> `result_valid` end-to-end: <= 47 cycles
localparam [5:0] F_TX_COMPLETE_BOUND = 6'd15;
localparam [5:0] F_WAIT_RES_BOUND    = 6'd32;
localparam [5:0] F_E2E_SERVE_BOUND   = 6'd47;

reg       f_past_valid = 1'b0;
reg       f_tx_active  = 1'b0;
reg [1:0] f_owner      = 2'd0;
reg [5:0] f_tx_age     = 6'd0;

// Waiting-to-reserve age for each channel (while ready & not currently active)
reg [5:0] f_wait_eeg   = 6'd0;
reg [5:0] f_wait_ecg   = 6'd0;
reg [5:0] f_wait_emg   = 6'd0;

// End-to-end age from ready-while-not-active to result_valid for each channel
reg       f_track_eeg  = 1'b0;
reg       f_track_ecg  = 1'b0;
reg       f_track_emg  = 1'b0;
reg [5:0] f_e2e_eeg    = 6'd0;
reg [5:0] f_e2e_ecg    = 6'd0;
reg [5:0] f_e2e_emg    = 6'd0;

reg       f_seen_eeg   = 1'b0;
reg       f_seen_ecg   = 1'b0;
reg       f_seen_emg   = 1'b0;
reg       f_seen_stall = 1'b0;

wire f_any_reserve = eeg_reserve || ecg_reserve || emg_reserve;
wire [1:0] f_reserved_ch = eeg_reserve ? CH_EEG : (ecg_reserve ? CH_ECG : CH_EMG);
wire f_eeg_running = f_tx_active && (f_owner == CH_EEG);
wire f_ecg_running = f_tx_active && (f_owner == CH_ECG);
wire f_emg_running = f_tx_active && (f_owner == CH_EMG);

always @(posedge sys_clk) begin
    f_past_valid <= 1'b1;
    if (!rst_n) begin
        f_tx_active  <= 1'b0;
        f_owner      <= 2'd0;
        f_tx_age     <= 6'd0;
        f_wait_eeg   <= 6'd0;
        f_wait_ecg   <= 6'd0;
        f_wait_emg   <= 6'd0;
        f_track_eeg  <= 1'b0;
        f_track_ecg  <= 1'b0;
        f_track_emg  <= 1'b0;
        f_e2e_eeg    <= 6'd0;
        f_e2e_ecg    <= 6'd0;
        f_e2e_emg    <= 6'd0;
        f_seen_eeg   <= 1'b0;
        f_seen_ecg   <= 1'b0;
        f_seen_emg   <= 1'b0;
        f_seen_stall <= 1'b0;
    end else begin
        // F4c: Active transaction's channel epoch remains stable until IDLE
        // (guaranteed structurally by constant modality epochs across healthy window).

        // ── P-LIVE-01: Healthy fairness envelope produces zero spurious faults
        assert(state != ST_FAULT);
        assert(state != ST_CANCEL);
        assert(!weight_prefetch_error && !cnn_timeout_error &&
               !cnn_invalid_class_error && !model_integrity_error && !calib_lost);

        // ── P-LIVE-01: Immediate dispatch when IDLE and any channel ready ────
        if ((state == ST_IDLE) && (eeg_frame_ready || ecg_frame_ready || emg_frame_ready)) begin
            assert(f_any_reserve);
        end

        // ── P-LIVE-01: Active transaction bounded completion (no deadlock) ───
        if (f_tx_active) begin
            assert(f_tx_age <= F_TX_COMPLETE_BOUND);
            if (f_tx_age == F_TX_COMPLETE_BOUND) begin
                assert(result_valid && (result_channel == f_owner));
            end
        end

        // ── P-LIVE-01: Per-channel bounded reservation (3-way RR no starvation)
        assert(f_wait_eeg <= F_WAIT_RES_BOUND);
        assert(f_wait_ecg <= F_WAIT_RES_BOUND);
        assert(f_wait_emg <= F_WAIT_RES_BOUND);
        if (f_wait_eeg == F_WAIT_RES_BOUND) assert(eeg_reserve);
        if (f_wait_ecg == F_WAIT_RES_BOUND) assert(ecg_reserve);
        if (f_wait_emg == F_WAIT_RES_BOUND) assert(emg_reserve);

        // ── P-LIVE-01: End-to-end ready -> result_valid bounded progress ─────
        assert(f_e2e_eeg <= F_E2E_SERVE_BOUND);
        assert(f_e2e_ecg <= F_E2E_SERVE_BOUND);
        assert(f_e2e_emg <= F_E2E_SERVE_BOUND);
        if (f_track_eeg && (f_e2e_eeg == F_E2E_SERVE_BOUND)) assert(result_valid && (result_channel == CH_EEG));
        if (f_track_ecg && (f_e2e_ecg == F_E2E_SERVE_BOUND)) assert(result_valid && (result_channel == CH_ECG));
        if (f_track_emg && (f_e2e_emg == F_E2E_SERVE_BOUND)) assert(result_valid && (result_channel == CH_EMG));

        // ── Ghost tracker updates ────────────────────────────────────────────
        if (f_any_reserve) begin
            f_tx_active <= 1'b1;
            f_owner     <= f_reserved_ch;
            f_tx_age    <= 6'd1;
        end else if (result_valid) begin
            f_tx_active <= 1'b0;
            f_tx_age    <= 6'd0;
        end else if (f_tx_active) begin
            f_tx_age    <= f_tx_age + 6'd1;
        end

        // Per-channel reservation wait counters
        if (!eeg_frame_ready || eeg_reserve || f_eeg_running) f_wait_eeg <= 6'd0;
        else                                                  f_wait_eeg <= f_wait_eeg + 6'd1;

        if (!ecg_frame_ready || ecg_reserve || f_ecg_running) f_wait_ecg <= 6'd0;
        else                                                  f_wait_ecg <= f_wait_ecg + 6'd1;

        if (!emg_frame_ready || emg_reserve || f_emg_running) f_wait_emg <= 6'd0;
        else                                                  f_wait_emg <= f_wait_emg + 6'd1;

        // Per-channel end-to-end ready -> result_valid trackers
        if (result_valid && (result_channel == CH_EEG)) begin
            f_track_eeg <= 1'b0;
            f_e2e_eeg   <= 6'd0;
        end else if (!f_track_eeg && eeg_frame_ready && !f_eeg_running) begin
            f_track_eeg <= 1'b1;
            f_e2e_eeg   <= 6'd1;
        end else if (f_track_eeg) begin
            f_e2e_eeg   <= f_e2e_eeg + 6'd1;
        end

        if (result_valid && (result_channel == CH_ECG)) begin
            f_track_ecg <= 1'b0;
            f_e2e_ecg   <= 6'd0;
        end else if (!f_track_ecg && ecg_frame_ready && !f_ecg_running) begin
            f_track_ecg <= 1'b1;
            f_e2e_ecg   <= 6'd1;
        end else if (f_track_ecg) begin
            f_e2e_ecg   <= f_e2e_ecg + 6'd1;
        end

        if (result_valid && (result_channel == CH_EMG)) begin
            f_track_emg <= 1'b0;
            f_e2e_emg   <= 6'd0;
        end else if (!f_track_emg && emg_frame_ready && !f_emg_running) begin
            f_track_emg <= 1'b1;
            f_e2e_emg   <= 6'd1;
        end else if (f_track_emg) begin
            f_e2e_emg   <= f_e2e_emg + 6'd1;
        end

        if (result_valid && (result_channel == CH_EEG)) f_seen_eeg <= 1'b1;
        if (result_valid && (result_channel == CH_ECG)) f_seen_ecg <= 1'b1;
        if (result_valid && (result_channel == CH_EMG)) f_seen_emg <= 1'b1;
        if ((state == ST_COLLECT) && !sample_fire)      f_seen_stall <= 1'b1;

        // ── Reachability covers (proving ST_COLLECT, ST_WAIT, result_valid,
        //    full 3-modality RR rotation, and stalled-progress completion) ────
        cover(state == ST_COLLECT);
        cover(state == ST_WAIT);
        cover(result_valid && (result_channel == CH_EEG));
        cover(result_valid && (result_channel == CH_ECG));
        cover(result_valid && (result_channel == CH_EMG));
        cover(f_seen_eeg && f_seen_ecg && result_valid && (result_channel == CH_EMG));
        cover(f_seen_stall && result_valid);
    end
end
