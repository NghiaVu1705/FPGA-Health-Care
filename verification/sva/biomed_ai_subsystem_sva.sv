// SVA checker for biomed_ai_subsystem (Verilator --assert; bound).
// DUT filename is biomed_ai_subsystem (toplevel = biomed_ai_subsystem).
// Properties:
//   - the extended scheduler FSM state is legal (including IDLE/CANCEL/FAULT/SW_PREFETCH).
//   - the active channel is always one of EEG/ECG/EMG (0..2), never 3.
//   - weights_ready never asserts while a prefetch is still busy.
module biomed_ai_subsystem_sva (
    input       sys_clk,
    input       rst_n,
    input [3:0] state,
    input [1:0] channel,
    input       weights_ready,
    input       sw_mode_active,
    input       prefetch_busy,
    input eeg_reserve,ecg_reserve,emg_reserve,
    input eeg_frame_ready,ecg_frame_ready,emg_frame_ready,
    input [11:0] sample_count,
    input result_valid,
    input commit_event
);
    a_state_legal: assert property (@(posedge sys_clk) disable iff (!rst_n)
        (state <= 4'd9) && (state != 4'd2));
    a_chan_legal:  assert property (@(posedge sys_clk) disable iff (!rst_n)
        channel <= 2'd2);
    a_ready_not_busy: assert property (@(posedge sys_clk) disable iff (!rst_n)
        weights_ready |-> !prefetch_busy);
    a_eeg_reserve: assert property (@(posedge sys_clk) disable iff (!rst_n)
        eeg_reserve |-> eeg_frame_ready);
    a_ecg_reserve: assert property (@(posedge sys_clk) disable iff (!rst_n)
        ecg_reserve |-> ecg_frame_ready);
    a_emg_reserve: assert property (@(posedge sys_clk) disable iff (!rst_n)
        emg_reserve |-> emg_frame_ready);
    a_reserve_onehot: assert property (@(posedge sys_clk) disable iff (!rst_n)
        $onehot0({eeg_reserve,ecg_reserve,emg_reserve}));
    a_commit_complete: assert property (@(posedge sys_clk) disable iff (!rst_n)
        commit_event |-> sample_count == 12'd2048 && (sw_mode_active || weights_ready));
    a_no_ghost_commit: assert property (@(posedge sys_clk) disable iff (!rst_n)
        result_valid |-> $past(commit_event));
endmodule

bind biomed_ai_subsystem biomed_ai_subsystem_sva u_sva (
    .sys_clk       (sys_clk),
    .rst_n         (rst_n),
    .state         (state),
    .channel       (channel),
    .weights_ready (weights_ready),
    .sw_mode_active(sw_mode_active),
    .prefetch_busy (prefetch_busy),
    .eeg_reserve(eeg_reserve),.ecg_reserve(ecg_reserve),.emg_reserve(emg_reserve),
    .eeg_frame_ready(eeg_frame_ready),.ecg_frame_ready(ecg_frame_ready),.emg_frame_ready(emg_frame_ready),
    .sample_count(sample_count),.result_valid(result_valid),.commit_event(commit_event)
);
