`default_nettype none
// =============================================================================
// biomed_ai_subsystem.v — Shared STFT + BioTF-MinGRU Accelerator Fabric &
//                             Locked APB3 CSR Slave (0xF800_0000)
// =============================================================================
//
// Time-multiplexed biomedical AI core sharing one BSRAM-backed `stft_top` and
// one `cnn_top` (`BioTF-MinGRU`, compact 26,624 B weight tile, 6 INT8 logits,
// 48 UINT8 `fc1` features, 1-ch & 4-ch stem modes) across EEG, ECG, and EMG.
//
// Dual scheduling modes controlled by `SYS_CTRL[0]` (`AUTO_SCHED_EN`, reset=1):
//   - AUTO_SCHED_EN = 1 (default on reset): Hardware round-robin scheduler
//     autonomously prefetches 26,624 B tiles from DDR3 (832 x 32 B beats),
//     checks CRC32, runs STFT+BioTF-MinGRU, and feeds `decision_layer`.
//   - AUTO_SCHED_EN = 0 (AE350 supervisor mode): RV32IMAC firmware controls
//     DDR3 prefetch / APB3 weight upload, hardware CRC32 verification, frame
//     dispatch, `fc1[48]` & raw waveform co-processing, 6-logit fusion, OSD
//     mailbox publication, and telemetry.
//
// APB3 Timing Rule:
//   - `apb_prdata` is registered on the APB SETUP cycle (`apb_psel && !apb_penable
//     && !apb_pwrite`) with `apb_pready = 1'b1`, eliminating any combinational
//     `APB_PADDR -> APB_PRDATA` loopback against Gowin's hardened `AE350_SOC`.
// =============================================================================
module biomed_ai_subsystem #(
    parameter         EXTENDED_CONTRACT     = 1'b0,
    parameter integer ENABLE_APB            = 1,
    parameter [31:0]  EEG_STALE_MS          = 32'd16020,
    parameter [31:0]  ECG_STALE_MS          = 32'd8212,
    parameter [31:0]  EMG_STALE_MS          = 32'd4116,
    parameter [31:0]  VITALS_STALE_MS       = 32'd3000,
    parameter [23:0]  MODEL_LOAD_TIMEOUT    = 24'd4096,
    parameter integer NUM_CLASSES           = 6,
    parameter integer CLASS_BITS            = (NUM_CLASSES <= 2) ? 1 : $clog2(NUM_CLASSES),
    parameter [28:0]  EEG_WEIGHT_BASE       = 29'h0000_0000,
    parameter [28:0]  ECG_WEIGHT_BASE       = 29'h0001_0000,
    parameter [28:0]  EMG_WEIGHT_BASE       = 29'h0002_0000,
    parameter [7:0]   EEG_NORMAL_CLASS      = 8'd0,
    parameter [7:0]   EEG_CRITICAL_CLASS    = 8'hFF,
    parameter [7:0]   ECG_NORMAL_CLASS      = 8'd0,
    parameter [7:0]   ECG_CRITICAL_CLASS    = 8'd1,
    parameter [7:0]   EMG_NORMAL_CLASS      = 8'd0,
    parameter [7:0]   EMG_CRITICAL_CLASS    = 8'hFF,
    parameter [4:0]   PIPELINE_FLUSH_CYCLES = 5'd15,
    parameter [9:0]   CNN_CACHE_LOAD_CYCLES = 10'd512,
    parameter [23:0]  CNN_INFER_TIMEOUT     = 24'd1_000_000
)(
    input  wire                  sys_clk,
    /* verilator lint_off SYNCASYNCNET */
    input  wire                  rst_n,
    /* verilator lint_on SYNCASYNCNET */

    // Channel frame queues
    input  wire signed [15:0]    eeg_sample,
    input  wire                  eeg_valid,
    input  wire                  eeg_frame_ready,
    output wire                  eeg_ready,

    input  wire signed [15:0]    ecg_sample,
    input  wire                  ecg_valid,
    input  wire                  ecg_frame_ready,
    output wire                  ecg_ready,

    input  wire signed [15:0]    emg_sample,
    input  wire                  emg_valid,
    input  wire                  emg_frame_ready,
    output wire                  emg_ready,

    // Vitals & DDR status
    input  wire [7:0]            spo2_raw,
    input  wire [7:0]            temp_raw,
    input  wire                  vitals_updated,
    input  wire                  ddr_calib_ok,

    // STFT ROM interfaces
    output wire [5:0]            hamming_rom_addr,
    input  wire [7:0]            hamming_rom_data,
    output wire [4:0]            twiddle_rom_addr,
    input  wire [31:0]           twiddle_rom_data,

    // DDR3 read port (2,048 B = 64 x 32 B bursts)
    input  wire                  ddr_cmd_ready,
    output wire [2:0]            ddr_cmd,
    output wire                  ddr_cmd_en,
    output wire [28:0]           ddr_addr,
    input  wire [255:0]          ddr_rd_data,
    input  wire                  ddr_rd_data_valid,
    input  wire                  ddr_rd_data_end,

    // Core status & hardware fallback decision outputs
    output wire [1:0]            active_channel,
    output wire                  ai_busy,
    output wire                  weights_ready,
    output wire                  weight_prefetch_error,
    output reg                   cnn_timeout_error,

    output wire [1:0]            final_class,
    output wire [4:0]            triggered_sensors,
    output wire [1:0]            confidence,
    output wire [CLASS_BITS-1:0] eeg_class_out,
    output wire [CLASS_BITS-1:0] ecg_class_out,
    output wire [CLASS_BITS-1:0] emg_class_out,
    output wire                  decision_update,

    // Extended contract metadata
    input  wire                  acquisition_flush,
    input  wire [31:0]           timestamp_now,
    input  wire [31:0]           eeg_epoch,
    input  wire [31:0]           ecg_epoch,
    input  wire [31:0]           emg_epoch,
    input  wire [31:0]           eeg_frame_id,
    input  wire [31:0]           ecg_frame_id,
    input  wire [31:0]           emg_frame_id,
    input  wire [31:0]           eeg_frame_timestamp,
    input  wire [31:0]           ecg_frame_timestamp,
    input  wire [31:0]           emg_frame_timestamp,
    input  wire                  eeg_discontinuity,
    input  wire                  ecg_discontinuity,
    input  wire                  emg_discontinuity,
    input  wire                  spo2_valid,
    input  wire                  temp_valid,
    input  wire [31:0]           spo2_timestamp,
    input  wire [31:0]           temp_timestamp,
    output wire                  eeg_reserve,
    output wire                  ecg_reserve,
    output wire                  emg_reserve,
    output reg                   result_valid,
    output reg  [1:0]            result_channel,
    output reg  [31:0]           result_frame_id,
    output reg  [31:0]           result_epoch,
    output reg  [31:0]           result_timestamp,
    output reg  [31:0]           result_model_id,
    output wire                  eeg_class_valid_out,
    output wire                  ecg_class_valid_out,
    output wire                  emg_class_valid_out,
    output wire [4:0]            source_valid_out,
    output wire [4:0]            source_stale_out,
    output wire [4:0]            source_error_out,
    output wire                  decision_valid,
    output wire [2:0]            warmup_count,
    output wire                  invalid_code_fault,
    output reg                   cnn_invalid_class_error,
    input  wire [31:0]           expected_eeg_crc,
    input  wire [31:0]           expected_ecg_crc,
    input  wire [31:0]           expected_emg_crc,
    input  wire                  expected_model_crc_valid,
    output reg                   model_integrity_error,

    // TinyCNN-v2 rich inference telemetry outputs
    output wire [47:0]           cnn_logits_out,
    output wire signed [7:0]     cnn_max_score_out,
    output wire [19:0]           cnn_cycle_count_out,

    // ── APB3 Slave Interface (Base 0xF800_0000, synchronous to sys_clk) ──────
    input  wire                  apb_psel,
    input  wire                  apb_penable,
    input  wire                  apb_pwrite,
    input  wire [31:0]           apb_paddr,
    input  wire [31:0]           apb_pwdata,
    input  wire [3:0]            apb_pstrb,
    output wire [31:0]           apb_prdata,
    output wire                  apb_pready,
    output wire                  apb_pslverr,
    output wire [15:0]           ext_irq,

    // ── System / Queue / Board CSR observation inputs (from healthcare_soc_top) ───
    input  wire                  csr_ddr_calib_sys,
    input  wire                  csr_boot_run_enable,
    input  wire                  csr_mode_replay,
    input  wire [1:0]            csr_replay_case,
    input  wire                  csr_ddr_bridge_err,
    input  wire                  csr_sensor_overflow_err,
    input  wire                  csr_vitals_invalid,
    input  wire [3:0]            csr_btn_status,
    input  wire [15:0]           csr_mode_epoch,
    input  wire [31:0]           csr_eeg_queue_stat,
    input  wire [31:0]           csr_ecg_queue_stat,
    input  wire [31:0]           csr_emg_queue_stat,
    input  wire [31:0]           csr_proto_err_cnt,

    // ── Software Override & OSD Mailbox Outputs (to healthcare_soc_top) ───────────
    output wire                  sw_auto_sched_en,
    output wire                  sw_mode_override,
    output wire [1:0]            sw_replay_case,
    (* syn_maxfan = 16 *) output reg sw_soft_reset_pulse,
    output wire                  sw_uart_tx_sel,
    output wire                  sw_led_override,
    output reg  [5:0]            sw_led_out,
    output wire                  osd_sw_override,
    output reg                   osd_sw_commit_pulse,
    output reg  [31:0]           osd_sw_summary,
    output reg  [31:0]           osd_sw_vitals,
    output reg  [127:0]          osd_sw_banner
);

localparam [31:0] BUILD_ID_CONST = 32'h4843_5632; // "HCV2"

localparam [1:0]
    CH_EEG = 2'd0,
    CH_ECG = 2'd1,
    CH_EMG = 2'd2;

localparam [3:0]
    ST_PREFETCH    = 4'd0,
    ST_RESET       = 4'd1,
    ST_COLLECT     = 4'd3,
    ST_WAIT        = 4'd4,
    ST_NEXT        = 4'd5,
    ST_IDLE        = 4'd6,
    ST_CANCEL      = 4'd7,
    ST_FAULT       = 4'd8,
    ST_SW_PREFETCH = 4'd9;

// ── APB3 Control & Mailbox Registers ──────────────────────────────────────────
reg [6:0]  sys_ctrl_r;       // reset: bit0 AUTO_SCHED_EN = 1
reg [4:0]  irq_en_r;
reg [4:0]  irq_stat_r;
reg [31:0] reset_count_r;
reg        vitals_updated_seen;

reg        osd_ctrl_override_r;
reg [31:0] osd_summary_shadow;
reg [31:0] osd_vitals_shadow;
reg [31:0] osd_banner0_shadow;
reg [31:0] osd_banner1_shadow;
reg [31:0] osd_banner2_shadow;
reg [31:0] osd_banner3_shadow;

reg        sw_load_wgt_req;
reg        sw_start_req;
reg        sw_crc_reset_req;
reg [1:0]  sw_ch_sel;
reg        sw_wgt_ready;
reg        sw_accel_done;
reg [2:0]  last_class_r;
reg signed [7:0] last_max_score_r;
reg [47:0] last_logits_r;
reg [19:0] last_cycles_r;
reg [15:0]  last_raw_mav_r;
reg [15:0]  last_spec_ac_q4_r;
reg [11:0]  last_rail_cnt_r;
reg [7:0]   last_margin_r;
reg [383:0] last_fc1_r;
reg [7:0]   last_tile_mode_r;

assign sw_auto_sched_en = sys_ctrl_r[0];
assign sw_mode_override = sys_ctrl_r[1];
assign sw_replay_case   = sys_ctrl_r[3:2];
assign sw_uart_tx_sel   = sys_ctrl_r[5];
assign sw_led_override  = sys_ctrl_r[6];
assign osd_sw_override  = osd_ctrl_override_r;

assign cnn_logits_out      = last_logits_r;
assign cnn_max_score_out   = last_max_score_r;
assign cnn_cycle_count_out = last_cycles_r;

assign apb_pready  = 1'b1;
assign apb_pslverr = 1'b0;
assign ext_irq     = {11'd0, (irq_stat_r & irq_en_r)};

wire apb_en_cfg     = (ENABLE_APB != 0);
wire apb_setup_rd   = apb_en_cfg && apb_psel && !apb_penable && !apb_pwrite;
wire apb_write_en   = apb_en_cfg && apb_psel && apb_penable && apb_pwrite;
wire [15:0] apb_off = apb_paddr[15:0];
wire apb_is_wgt_win = apb_off[15];                      // 0x8000..0xFFFF (32,768 B = 8192 x 32b)
wire apb_is_raw_win = (apb_off[15:13] == 3'b010);       // 0x4000..0x5FFF (2048 x 32b RO sample view)

// ── Core State & Weight Cache Interconnect ────────────────────────────────────
reg [3:0]  state;
(* syn_maxfan = 12 *) reg [1:0] channel;
reg [11:0] sample_count;
reg [4:0]  reset_count;
reg [23:0] wait_count;
reg        prefetch_started;
reg        prefetch_start;
reg        sw_mode_active;   // 1 if current transaction was launched via APB

wire        prefetch_busy;
wire        prefetch_done;
wire        cache_wr_en;
wire [14:0] cache_wr_addr;
wire [7:0]  cache_wr_data;
wire        wgt_rd_en;
wire [14:0] wgt_rd_addr;
wire [63:0] wgt_rd_data64;
/* verilator lint_off UNUSEDSIGNAL */
wire [7:0]  wgt_rd_data_unused;
/* verilator lint_on UNUSEDSIGNAL */
wire [31:0] wgt_apb_rdata;

assign active_channel = channel;
assign ai_busy        = (state != ST_IDLE) && (state != ST_FAULT);

reg        model_valid;
reg        calib_seen;
reg        calib_lost;
reg [1:0]  rr_next;
reg [31:0] tx_frame_id;
reg [31:0] tx_epoch;
reg [31:0] tx_timestamp;
reg [31:0] legacy_frame_id;
reg [31:0] model_crc;
reg [31:0] tx_expected_crc;
reg        tx_expected_crc_valid;

wire [31:0] selected_expected_crc =
    (channel == CH_EEG) ? expected_eeg_crc :
    (channel == CH_ECG) ? expected_ecg_crc : expected_emg_crc;

wire [31:0] expected_crc_diff = selected_expected_crc ^ tx_expected_crc;
reg         expected_crc_mismatch_r;
wire        expected_crc_mismatch = expected_crc_mismatch_r;

wire [31:0] model_crc_diff = (~model_crc) ^ tx_expected_crc;
wire model_crc_mismatch = |model_crc_diff;

wire integrity_matches = !EXTENDED_CONTRACT || (tx_expected_crc_valid &&
    expected_model_crc_valid && !expected_crc_mismatch && !model_crc_mismatch);

wire integrity_revoked = sw_auto_sched_en && EXTENDED_CONTRACT && tx_expected_crc_valid &&
    ((state == ST_PREFETCH) || (state == ST_RESET) || model_valid) &&
    (!expected_model_crc_valid || expected_crc_mismatch);

reg [2:0]  committed_valid;
reg [31:0] eeg_result_epoch, ecg_result_epoch, emg_result_epoch;
reg [31:0] eeg_result_time, ecg_result_time, emg_result_time;

wire flush_w  = (EXTENDED_CONTRACT ? acquisition_flush : 1'b0) || sw_soft_reset_pulse;
wire eeg_disc = EXTENDED_CONTRACT ? eeg_discontinuity : 1'b0;
wire ecg_disc = EXTENDED_CONTRACT ? ecg_discontinuity : 1'b0;
wire emg_disc = EXTENDED_CONTRACT ? emg_discontinuity : 1'b0;
wire [31:0] now_ms = EXTENDED_CONTRACT ? timestamp_now : 32'd0;
wire selected_discontinuity =
    (channel == CH_EEG) ? eeg_disc : (channel == CH_ECG) ? ecg_disc : emg_disc;

// Pre-compute per-channel 32-bit epoch mismatch in parallel shallow 4-bit
// LUT4 OR-trees (zero carry chain) so `channel[1:0]` enters only a 1-bit mux.
wire [31:0] eeg_ep_xor_w = EXTENDED_CONTRACT ? (eeg_epoch ^ tx_epoch) : 32'd0;
wire [31:0] ecg_ep_xor_w = EXTENDED_CONTRACT ? (ecg_epoch ^ tx_epoch) : 32'd0;
wire [31:0] emg_ep_xor_w = EXTENDED_CONTRACT ? (emg_epoch ^ tx_epoch) : 32'd0;
(* syn_keep = 1 *) wire [7:0] eeg_ep_n_w = {
    (|eeg_ep_xor_w[31:28]), (|eeg_ep_xor_w[27:24]), (|eeg_ep_xor_w[23:20]), (|eeg_ep_xor_w[19:16]),
    (|eeg_ep_xor_w[15:12]), (|eeg_ep_xor_w[11:8]),  (|eeg_ep_xor_w[7:4]),   (|eeg_ep_xor_w[3:0])
};
(* syn_keep = 1 *) wire [7:0] ecg_ep_n_w = {
    (|ecg_ep_xor_w[31:28]), (|ecg_ep_xor_w[27:24]), (|ecg_ep_xor_w[23:20]), (|ecg_ep_xor_w[19:16]),
    (|ecg_ep_xor_w[15:12]), (|ecg_ep_xor_w[11:8]),  (|ecg_ep_xor_w[7:4]),   (|ecg_ep_xor_w[3:0])
};
(* syn_keep = 1 *) wire [7:0] emg_ep_n_w = {
    (|emg_ep_xor_w[31:28]), (|emg_ep_xor_w[27:24]), (|emg_ep_xor_w[23:20]), (|emg_ep_xor_w[19:16]),
    (|emg_ep_xor_w[15:12]), (|emg_ep_xor_w[11:8]),  (|emg_ep_xor_w[7:4]),   (|emg_ep_xor_w[3:0])
};
(* syn_keep = 1 *) wire eeg_ep_mm_w = (|eeg_ep_n_w[7:4]) || (|eeg_ep_n_w[3:0]);
(* syn_keep = 1 *) wire ecg_ep_mm_w = (|ecg_ep_n_w[7:4]) || (|ecg_ep_n_w[3:0]);
(* syn_keep = 1 *) wire emg_ep_mm_w = (|emg_ep_n_w[7:4]) || (|emg_ep_n_w[3:0]);
(* syn_keep = 1 *) wire tx_ep_mismatch =
    (channel == CH_EEG) ? eeg_ep_mm_w :
    (channel == CH_ECG) ? ecg_ep_mm_w : emg_ep_mm_w;

(* syn_keep = 1 *) wire tx_bad_common   = flush_w || selected_discontinuity || weight_prefetch_error;
(* syn_keep = 1 *) wire tx_bad_auto     = tx_ep_mismatch || !ddr_calib_ok || calib_lost || model_integrity_error || integrity_revoked;
(* syn_keep = 1 *) wire transaction_bad = sw_mode_active ? tx_bad_common : (tx_bad_common || tx_bad_auto);
(* syn_keep = 1 *) wire wgt_tx_bad      = sw_mode_active ? tx_bad_common : (tx_bad_common || tx_bad_auto);

assign weights_ready = sw_auto_sched_en ?
    (model_valid && !wgt_tx_bad && !cnn_timeout_error) :
    (sw_wgt_ready && !weight_prefetch_error && !cnn_timeout_error);

reg [1:0] selected_ready_channel;
reg       any_frame_ready;
always @(*) begin
    any_frame_ready        = 1'b1;
    selected_ready_channel = rr_next;
    case (rr_next)
        CH_EEG: begin
            if (eeg_frame_ready && !eeg_disc)      selected_ready_channel = CH_EEG;
            else if (ecg_frame_ready && !ecg_disc) selected_ready_channel = CH_ECG;
            else if (emg_frame_ready && !emg_disc) selected_ready_channel = CH_EMG;
            else                                   any_frame_ready = 1'b0;
        end
        CH_ECG: begin
            if (ecg_frame_ready && !ecg_disc)      selected_ready_channel = CH_ECG;
            else if (emg_frame_ready && !emg_disc) selected_ready_channel = CH_EMG;
            else if (eeg_frame_ready && !eeg_disc) selected_ready_channel = CH_EEG;
            else                                   any_frame_ready = 1'b0;
        end
        default: begin
            if (emg_frame_ready && !emg_disc)      selected_ready_channel = CH_EMG;
            else if (eeg_frame_ready && !eeg_disc) selected_ready_channel = CH_EEG;
            else if (ecg_frame_ready && !ecg_disc) selected_ready_channel = CH_ECG;
            else                                   any_frame_ready = 1'b0;
        end
    endcase
end

wire core_fault_local = weight_prefetch_error || cnn_timeout_error ||
                        cnn_invalid_class_error || model_integrity_error || calib_lost;

wire auto_reserve_fire = sw_auto_sched_en && (state == ST_IDLE) && any_frame_ready &&
                         ddr_calib_ok && !core_fault_local && !flush_w;

wire sw_chan_ready = (sw_ch_sel == CH_EEG) ? (eeg_frame_ready && !eeg_disc) :
                     (sw_ch_sel == CH_ECG) ? (ecg_frame_ready && !ecg_disc) :
                                             (emg_frame_ready && !emg_disc);

wire sw_reserve_fire = !sw_auto_sched_en && (state == ST_IDLE) && sw_start_req &&
                       sw_chan_ready && !flush_w;

(* syn_maxfan = 16 *) wire reserve_fire_tx = auto_reserve_fire || sw_reserve_fire;
(* syn_keep = 1 *) wire [1:0] res_ch_sel_w = sw_auto_sched_en ? selected_ready_channel : sw_ch_sel;
(* syn_maxfan = 16 *) wire res_sel_eeg = (res_ch_sel_w == CH_EEG);
(* syn_maxfan = 16 *) wire res_sel_ecg = (res_ch_sel_w == CH_ECG);

assign eeg_reserve = (auto_reserve_fire && (selected_ready_channel == CH_EEG)) ||
                     (sw_reserve_fire   && (sw_ch_sel == CH_EEG));
assign ecg_reserve = (auto_reserve_fire && (selected_ready_channel == CH_ECG)) ||
                     (sw_reserve_fire   && (sw_ch_sel == CH_ECG));
assign emg_reserve = (auto_reserve_fire && (selected_ready_channel == CH_EMG)) ||
                     (sw_reserve_fire   && (sw_ch_sel == CH_EMG));

// IEEE 802.3 CRC-32 byte step
function [31:0] crc_byte;
    input [31:0] c;
    input [7:0]  b;
    reg [31:0] x;
    integer i;
    begin
        x = c ^ {24'd0, b};
        for (i = 0; i < 8; i = i + 1) begin
            x = x[0] ? ((x >> 1) ^ 32'hedb88320) : (x >> 1);
        end
        crc_byte = x;
    end
endfunction

function [28:0] weight_base_for_channel;
    input [1:0] ch;
    begin
        case (ch)
            CH_EEG:  weight_base_for_channel = EEG_WEIGHT_BASE;
            CH_ECG:  weight_base_for_channel = ECG_WEIGHT_BASE;
            default: weight_base_for_channel = EMG_WEIGHT_BASE;
        endcase
    end
endfunction

// ── DDR3 26,624-Byte Weight Prefetcher & Dual-Access BSRAM Weight Cache ───────
ddr3_weight_prefetcher #(
    .BEATS  (832),
    .ADDR_W (15)
) u_weight_prefetch (
    .sys_clk           (sys_clk),
    .rst_n             (rst_n),
    .start             (prefetch_start),
    .base_addr         (weight_base_for_channel(channel)),
    .busy              (prefetch_busy),
    .done              (prefetch_done),
    .error             (weight_prefetch_error),
    .ddr_cmd_ready     (ddr_cmd_ready),
    .ddr_cmd           (ddr_cmd),
    .ddr_cmd_en        (ddr_cmd_en),
    .ddr_addr          (ddr_addr),
    .ddr_rd_data       (ddr_rd_data),
    .ddr_rd_data_valid (ddr_rd_data_valid),
    .ddr_rd_data_end   (ddr_rd_data_end),
    .cache_wr_en       (cache_wr_en),
    .cache_wr_addr     (cache_wr_addr),
    .cache_wr_data     (cache_wr_data)
);

// Gate APB3 weight window writes while auto-scheduler, inference, or DDR3 prefetch is active
// (and require non-zero byte strobes); block APB3 reads while CNN owns the weight-cache port.
wire apb_wgt_we = apb_write_en && apb_is_wgt_win && !sw_auto_sched_en && !ai_busy && !prefetch_busy && (|apb_pstrb);
wire apb_wgt_re = apb_setup_rd && apb_is_wgt_win && !wgt_rd_en;

weight_cache u_weight_cache (
    .clk       (sys_clk),
    .wr_en     (cache_wr_en),
    .wr_addr   (cache_wr_addr),
    .wr_data   (cache_wr_data),
    .apb_we    (apb_wgt_we),
    .apb_re    (apb_wgt_re),
    .apb_addr  (apb_off[14:2]),
    .apb_wstrb (apb_pstrb),
    .apb_wdata (apb_pwdata),
    .apb_rdata (wgt_apb_rdata),
    .rd_en     (wgt_rd_en),
    .rd_addr   (wgt_rd_addr),
    .rd_data64 (wgt_rd_data64),
    .rd_data   (wgt_rd_data_unused)
);

// ── STFT + TinyCNN-v2 Shared Compute Pipeline ─────────────────────────────────
wire channel_is_eeg = (channel == CH_EEG);
wire channel_is_ecg = (channel == CH_ECG);
wire channel_is_emg = (channel == CH_EMG);
(* syn_keep = 1 *) wire collect_wgt_ok = sw_mode_active || weights_ready;
(* syn_keep = 1 *) wire collecting = (state == ST_COLLECT) && (sample_count < 12'd2048) && collect_wgt_ok;

assign eeg_ready = collecting && channel_is_eeg;
assign ecg_ready = collecting && channel_is_ecg;
assign emg_ready = collecting && channel_is_emg;

wire selected_valid = (channel_is_eeg && eeg_valid) ||
                      (channel_is_ecg && ecg_valid) ||
                      (channel_is_emg && emg_valid);

wire signed [15:0] selected_sample =
    channel_is_eeg ? eeg_sample :
    channel_is_ecg ? ecg_sample : emg_sample;

wire sample_fire = collecting && selected_valid;

// Synchronous per-block reset release aligned with ST_COLLECT entry
/* verilator lint_off SYNCASYNCNET */
(* syn_preserve = 1 *) reg pipe_run_stft;
/* verilator lint_on SYNCASYNCNET */
(* syn_preserve = 1 *) reg pipe_run_cnn;
reg pipe_active_next;

wire [7:0] spec_shared;
wire       spec_shared_valid;
wire       spec_shared_ready;
reg        spec_shared_valid_d;
wire       spec_shared_start = spec_shared_valid && !spec_shared_valid_d;

wire               raw_cnn_rd_en;
wire [10:0]        raw_cnn_rd_addr;
wire signed [15:0] raw_shared_rd_data;
wire [15:0]        stft_raw_mav_counts;
wire [15:0]        stft_spec_ac_mean_q4;
wire [11:0]        stft_adc_rail_count;

wire [CLASS_BITS-1:0] cnn_class;
wire signed [7:0]     cnn_max_score;
wire [47:0]           cnn_logits_flat;
wire [7:0]            cnn_margin;
wire [383:0]          cnn_fc1_flat;
wire [7:0]            cnn_tile_mode;
wire                  cnn_done;
wire                  cnn_busy_w;
wire [19:0]           cnn_cycle_count;

// H4: Read-only APB3 window into stft_top.u_sample_buf (0x4000..0x5FFF) when idle
wire        raw_buf_busy_w   = cnn_busy_w || pipe_run_stft;
wire        apb_raw_re       = apb_setup_rd && apb_is_raw_win && !raw_buf_busy_w;
wire        raw_shared_rd_en = raw_buf_busy_w ? raw_cnn_rd_en : apb_raw_re;
wire [10:0] raw_shared_rd_addr = raw_buf_busy_w ? raw_cnn_rd_addr : apb_off[12:2];

stft_top u_shared_stft (
    .sys_clk          (sys_clk),
    .rst_n            (pipe_run_stft),
    .sample_in        (selected_sample),
    .sample_valid     (sample_fire),
    .spec_out         (spec_shared),
    .spec_valid       (spec_shared_valid),
    .spec_ready       (spec_shared_ready),
    .hamming_rom_addr (hamming_rom_addr),
    .hamming_rom_data (hamming_rom_data),
    .twiddle_rom_addr (twiddle_rom_addr),
    .twiddle_rom_data (twiddle_rom_data),
    .raw_rd_en        (raw_shared_rd_en),
    .raw_rd_addr      (raw_shared_rd_addr),
    .raw_rd_data      (raw_shared_rd_data),
    .raw_mav_counts   (stft_raw_mav_counts),
    .spec_ac_mean_q4  (stft_spec_ac_mean_q4),
    .adc_rail_count   (stft_adc_rail_count)
);

cnn_top #(
    .NUM_CLASSES (NUM_CLASSES),
    .CLASS_BITS  (CLASS_BITS)
) u_shared_cnn (
    .sys_clk          (sys_clk),
    .rst_n            (pipe_run_cnn),
    .raw_rd_en        (raw_cnn_rd_en),
    .raw_rd_addr      (raw_cnn_rd_addr),
    .raw_rd_data      (raw_shared_rd_data),
    .spec_in          (spec_shared),
    .spec_valid       (spec_shared_valid),
    .spec_start       (spec_shared_start),
    .spec_ready       (spec_shared_ready),
    .wgt_rd_en        (wgt_rd_en),
    .wgt_rd_addr      (wgt_rd_addr),
    .wgt_rd_data      (wgt_rd_data64),
    .class_out        (cnn_class),
    .max_score        (cnn_max_score),
    .logits_flat      (cnn_logits_flat),
    .top1_top2_margin (cnn_margin),
    .fc1_flat         (cnn_fc1_flat),
    .tile_mode        (cnn_tile_mode),
    .done             (cnn_done),
    .busy             (cnn_busy_w),
    .cycle_count      (cnn_cycle_count)
);

// ── Hardware Fallback Fusion (active in AUTO mode / standalone sim) ───────────
wire [1:0] spo2_class;
wire [1:0] temp_class;

threshold_proc u_threshold (
    .spo2_raw   (spo2_raw),
    .temp_raw   (temp_raw),
    .spo2_class (spo2_class),
    .temp_class (temp_class)
);

reg [CLASS_BITS-1:0] eeg_class_r;
reg [CLASS_BITS-1:0] ecg_class_r;
reg [CLASS_BITS-1:0] emg_class_r;

assign eeg_class_out = eeg_class_r;
assign ecg_class_out = ecg_class_r;
assign emg_class_out = emg_class_r;

localparam [1:0]
    SEVERITY_NORMAL   = 2'd0,
    SEVERITY_ABNORMAL = 2'd1,
    SEVERITY_CRITICAL = 2'd2;

function [1:0] eeg_severity_map;
    input [CLASS_BITS-1:0] c;
    reg [7:0] c8;
    begin
        c8 = {{(8-CLASS_BITS){1'b0}}, c};
        if (c8 == EEG_CRITICAL_CLASS)        eeg_severity_map = SEVERITY_CRITICAL;
        else if (EEG_CRITICAL_CLASS == 8'hFF) eeg_severity_map = SEVERITY_NORMAL;
        else if (c8 == EEG_NORMAL_CLASS)     eeg_severity_map = SEVERITY_NORMAL;
        else                                 eeg_severity_map = SEVERITY_ABNORMAL;
    end
endfunction

function [1:0] ecg_severity_map;
    input [CLASS_BITS-1:0] c;
    reg [7:0] c8;
    begin
        c8 = {{(8-CLASS_BITS){1'b0}}, c};
        if (c8 == ECG_NORMAL_CLASS)          ecg_severity_map = SEVERITY_NORMAL;
        else if (c8 == ECG_CRITICAL_CLASS)   ecg_severity_map = SEVERITY_CRITICAL;
        else                                 ecg_severity_map = SEVERITY_ABNORMAL;
    end
endfunction

function [1:0] emg_severity_map;
    input [CLASS_BITS-1:0] c;
    reg [7:0] c8;
    begin
        c8 = {{(8-CLASS_BITS){1'b0}}, c};
        if (c8 == EMG_CRITICAL_CLASS)        emg_severity_map = SEVERITY_CRITICAL;
        else if (EMG_CRITICAL_CLASS == 8'hFF) emg_severity_map = SEVERITY_NORMAL;
        else if (c8 == EMG_NORMAL_CLASS)     emg_severity_map = SEVERITY_NORMAL;
        else                                 emg_severity_map = SEVERITY_ABNORMAL;
    end
endfunction

(* syn_keep = 1 *) wire commit_cnn_hit = (state == ST_WAIT) && (sample_count == 12'd2048) &&
                    cnn_done && ({{(32-CLASS_BITS){1'b0}}, cnn_class} < NUM_CLASSES);
(* syn_keep = 1 *) wire commit_wgt_ok  = sw_mode_active || weights_ready;
(* syn_maxfan = 32 *) wire commit_event = commit_cnn_hit && commit_wgt_ok;

wire [CLASS_BITS-1:0] eeg_class_dec = (commit_event && channel_is_eeg) ? cnn_class : eeg_class_r;
wire [CLASS_BITS-1:0] ecg_class_dec = (commit_event && channel_is_ecg) ? cnn_class : ecg_class_r;
wire [CLASS_BITS-1:0] emg_class_dec = (commit_event && channel_is_emg) ? cnn_class : emg_class_r;

wire [1:0] eeg_severity = eeg_severity_map(eeg_class_dec);
wire [1:0] ecg_severity = ecg_severity_map(ecg_class_dec);
wire [1:0] emg_severity = emg_severity_map(emg_class_dec);

(* syn_keep = 1 *) wire eeg_base_cur = committed_valid[2] && (!EXTENDED_CONTRACT || (eeg_result_epoch == eeg_epoch));
(* syn_keep = 1 *) wire ecg_base_cur = committed_valid[1] && (!EXTENDED_CONTRACT || (ecg_result_epoch == ecg_epoch));
(* syn_keep = 1 *) wire emg_base_cur = committed_valid[0] && (!EXTENDED_CONTRACT || (emg_result_epoch == emg_epoch));

wire eeg_current = eeg_base_cur || (commit_event && channel_is_eeg);
wire ecg_current = ecg_base_cur || (commit_event && channel_is_ecg);
wire emg_current = emg_base_cur || (commit_event && channel_is_emg);

wire [31:0] eeg_stored_age  = now_ms - eeg_result_time;
wire [31:0] ecg_stored_age  = now_ms - ecg_result_time;
wire [31:0] emg_stored_age  = now_ms - emg_result_time;
wire [31:0] transaction_age = now_ms - tx_timestamp;
(* syn_keep = 1 *) wire tx_exp_eeg = (transaction_age > EEG_STALE_MS);
(* syn_keep = 1 *) wire tx_exp_ecg = (transaction_age > ECG_STALE_MS);
(* syn_keep = 1 *) wire tx_exp_emg = (transaction_age > EMG_STALE_MS);
(* syn_keep = 1 *) wire st_exp_eeg = (eeg_stored_age  > EEG_STALE_MS);
(* syn_keep = 1 *) wire st_exp_ecg = (ecg_stored_age  > ECG_STALE_MS);
(* syn_keep = 1 *) wire st_exp_emg = (emg_stored_age  > EMG_STALE_MS);
wire [31:0] spo2_age = now_ms - spo2_timestamp;
wire [31:0] temp_age = now_ms - temp_timestamp;
(* syn_keep = 1 *) wire spo2_exp_w = spo2_valid && (spo2_age > VITALS_STALE_MS);
(* syn_keep = 1 *) wire temp_exp_w = temp_valid && (temp_age > VITALS_STALE_MS);

wire global_ai_error = model_integrity_error || integrity_revoked || weight_prefetch_error ||
                       cnn_invalid_class_error || cnn_timeout_error || calib_lost || !ddr_calib_ok;

// Exact Shannon cofactoring around 1-bit `commit_event` reduces `commit_event ->
// source_valid_out / source_stale_out` from 5 LUT levels to 1 final 2:1 LUT mux.
(* syn_keep = 1 *) wire [4:0] src_valid_c0 = EXTENDED_CONTRACT ?
    {eeg_base_cur, ecg_base_cur, emg_base_cur, spo2_valid, temp_valid} : 5'b11111;
(* syn_keep = 1 *) wire [4:0] src_valid_c1 = EXTENDED_CONTRACT ?
    {eeg_base_cur || channel_is_eeg, ecg_base_cur || channel_is_ecg, emg_base_cur || channel_is_emg, spo2_valid, temp_valid} : 5'b11111;

assign source_valid_out = commit_event ? src_valid_c1 : src_valid_c0;

wire eeg_age_expired = (commit_event && channel_is_eeg) ? tx_exp_eeg : st_exp_eeg;
wire ecg_age_expired = (commit_event && channel_is_ecg) ? tx_exp_ecg : st_exp_ecg;
wire emg_age_expired = (commit_event && channel_is_emg) ? tx_exp_emg : st_exp_emg;

wire [4:0] age_expired = {
    eeg_current && eeg_age_expired,
    ecg_current && ecg_age_expired,
    emg_current && emg_age_expired,
    spo2_exp_w,
    temp_exp_w
};

reg [4:0]  expired_latched;
reg [31:0] spo2_stamp_seen;
reg [31:0] temp_stamp_seen;
(* syn_keep = 1 *) wire spo2_fresh_w = (spo2_timestamp != spo2_stamp_seen);
(* syn_keep = 1 *) wire temp_fresh_w = (temp_timestamp != temp_stamp_seen);
wire [4:0] fresh_event = {
    commit_event && channel_is_eeg,
    commit_event && channel_is_ecg,
    commit_event && channel_is_emg,
    spo2_fresh_w,
    temp_fresh_w
};

(* syn_keep = 1 *) wire [4:0] src_stale_c0 = EXTENDED_CONTRACT ? {
    (eeg_base_cur && st_exp_eeg) || expired_latched[4],
    (ecg_base_cur && st_exp_ecg) || expired_latched[3],
    (emg_base_cur && st_exp_emg) || expired_latched[2],
    spo2_exp_w || (expired_latched[1] && !spo2_fresh_w),
    temp_exp_w || (expired_latched[0] && !temp_fresh_w)
} : 5'd0;

(* syn_keep = 1 *) wire [4:0] src_stale_c1 = EXTENDED_CONTRACT ? {
    channel_is_eeg ? tx_exp_eeg : src_stale_c0[4],
    channel_is_ecg ? tx_exp_ecg : src_stale_c0[3],
    channel_is_emg ? tx_exp_emg : src_stale_c0[2],
    src_stale_c0[1],
    src_stale_c0[0]
} : 5'd0;

assign source_stale_out = commit_event ? src_stale_c1 : src_stale_c0;

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        expired_latched <= 5'd0;
        spo2_stamp_seen <= 32'd0;
        temp_stamp_seen <= 32'd0;
    end else begin
        spo2_stamp_seen <= spo2_timestamp;
        temp_stamp_seen <= temp_timestamp;
        if (flush_w) expired_latched <= 5'd0;
        else         expired_latched <= (expired_latched & ~fresh_event) | age_expired;
    end
end

assign source_error_out = EXTENDED_CONTRACT ? {
    global_ai_error || eeg_disc || flush_w,
    global_ai_error || ecg_disc || flush_w,
    global_ai_error || emg_disc || flush_w,
    (spo2_raw > 8'd100),
    1'b0
} : 5'd0;

assign eeg_class_valid_out = source_valid_out[4] && !source_stale_out[4] && !source_error_out[4];
assign ecg_class_valid_out = source_valid_out[3] && !source_stale_out[3] && !source_error_out[3];
assign emg_class_valid_out = source_valid_out[2] && !source_stale_out[2] && !source_error_out[2];

wire classes_valid_w = commit_event || vitals_updated;

decision_layer #(
    .REQUIRE_METADATA (EXTENDED_CONTRACT)
) u_decision (
    .sys_clk           (sys_clk),
    .rst_n             (rst_n),
    .eeg_class         (eeg_severity),
    .ecg_class         (ecg_severity),
    .emg_class         (emg_severity),
    .spo2_class        (spo2_class),
    .temp_class        (temp_class),
    .classes_valid     (classes_valid_w),
    .source_valid      (source_valid_out),
    .source_stale      (source_stale_out),
    .source_error      (source_error_out),
    .epoch_clear       (flush_w || eeg_disc || ecg_disc || emg_disc),
    .class_out         (final_class),
    .triggered_sensors (triggered_sensors),
    .confidence        (confidence),
    .decision_valid    (decision_valid),
    .decision_update   (decision_update),
    .warmup_count      (warmup_count),
    .invalid_code_fault(invalid_code_fault)
);

// ── Pipe reset lookahead ──────────────────────────────────────────────────────
always @(*) begin
    pipe_active_next = 1'b0;
    if (!integrity_revoked && !transaction_bad) begin
        case (state)
            ST_RESET:   pipe_active_next = (reset_count == PIPELINE_FLUSH_CYCLES);
            ST_COLLECT: pipe_active_next = sample_fire || (wait_count < (CNN_INFER_TIMEOUT - 24'd1));
            ST_WAIT:    pipe_active_next = !cnn_done && (wait_count < (CNN_INFER_TIMEOUT - 24'd1));
            default:    pipe_active_next = 1'b0;
        endcase
    end
end

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        pipe_run_stft <= 1'b0;
        pipe_run_cnn  <= 1'b0;
    end else begin
        pipe_run_stft <= pipe_active_next;
        pipe_run_cnn  <= pipe_active_next;
    end
end

// ── Streaming IEEE CRC-32 over 2,048 B Weight Tile (DDR3 or APB3 upload) ──────
wire [31:0] apb_crc_b0 = apb_pstrb[0] ? crc_byte(model_crc,  apb_pwdata[7:0])   : model_crc;
wire [31:0] apb_crc_b1 = apb_pstrb[1] ? crc_byte(apb_crc_b0, apb_pwdata[15:8])  : apb_crc_b0;
wire [31:0] apb_crc_b2 = apb_pstrb[2] ? crc_byte(apb_crc_b1, apb_pwdata[23:16]) : apb_crc_b1;
wire [31:0] apb_crc_b3 = apb_pstrb[3] ? crc_byte(apb_crc_b2, apb_pwdata[31:24]) : apb_crc_b2;

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        model_crc <= 32'hffffffff;
    end else if (sw_crc_reset_req || (sw_auto_sched_en && (state == ST_IDLE))) begin
        model_crc <= 32'hffffffff;
    end else if (cache_wr_en) begin
        model_crc <= crc_byte(model_crc, cache_wr_data);
    end else if (apb_wgt_we) begin
        model_crc <= apb_crc_b3;
    end
end

// ── Transaction metadata capture ──────────────────────────────────────────────
always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        tx_expected_crc         <= 32'd0;
        tx_expected_crc_valid   <= 1'b0;
        expected_crc_mismatch_r <= 1'b0;
        tx_frame_id             <= 32'd0;
        tx_epoch                <= 32'd0;
        tx_timestamp            <= 32'd0;
        legacy_frame_id         <= 32'd0;
    end else if (reserve_fire_tx) begin
        tx_epoch                <= !EXTENDED_CONTRACT ? 32'd0 : (res_sel_eeg ? eeg_epoch : res_sel_ecg ? ecg_epoch : emg_epoch);
        tx_frame_id             <= !EXTENDED_CONTRACT ? legacy_frame_id : (res_sel_eeg ? eeg_frame_id : res_sel_ecg ? ecg_frame_id : emg_frame_id);
        tx_timestamp            <= !EXTENDED_CONTRACT ? 32'd0 : (res_sel_eeg ? eeg_frame_timestamp : res_sel_ecg ? ecg_frame_timestamp : emg_frame_timestamp);
        legacy_frame_id         <= legacy_frame_id + 32'd1;
        tx_expected_crc         <= !EXTENDED_CONTRACT ? 32'd0 : (res_sel_eeg ? expected_eeg_crc : res_sel_ecg ? expected_ecg_crc : expected_emg_crc);
        tx_expected_crc_valid   <= !EXTENDED_CONTRACT || expected_model_crc_valid;
        expected_crc_mismatch_r <= 1'b0;
    end else begin
        expected_crc_mismatch_r <= |expected_crc_diff;
    end
end

// ── Main Scheduler FSM (Supports both AUTO and AE350 SW Scheduling) ───────────
always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        state                   <= ST_IDLE;
        channel                 <= CH_EEG;
        rr_next                 <= CH_EEG;
        sample_count            <= 12'd0;
        reset_count             <= 5'd0;
        wait_count              <= 24'd0;
        cnn_timeout_error       <= 1'b0;
        cnn_invalid_class_error <= 1'b0;
        prefetch_started        <= 1'b0;
        prefetch_start          <= 1'b0;
        sw_mode_active          <= 1'b0;
        spec_shared_valid_d     <= 1'b0;
        eeg_class_r             <= {CLASS_BITS{1'b0}};
        ecg_class_r             <= {CLASS_BITS{1'b0}};
        emg_class_r             <= {CLASS_BITS{1'b0}};
        model_valid             <= 1'b0;
        calib_seen              <= 1'b0;
        calib_lost              <= 1'b0;
        model_integrity_error   <= 1'b0;
        result_valid            <= 1'b0;
        result_channel          <= 2'd0;
        result_frame_id         <= 32'd0;
        result_epoch            <= 32'd0;
        result_timestamp        <= 32'd0;
        result_model_id         <= 32'd0;
        committed_valid         <= 3'd0;
        eeg_result_epoch        <= 32'd0;
        ecg_result_epoch        <= 32'd0;
        emg_result_epoch        <= 32'd0;
        eeg_result_time         <= 32'd0;
        ecg_result_time         <= 32'd0;
        emg_result_time         <= 32'd0;
        sw_wgt_ready            <= 1'b0;
        sw_accel_done           <= 1'b0;
        last_class_r            <= 3'd0;
        last_max_score_r        <= 8'sd0;
        last_logits_r           <= 48'd0;
        last_cycles_r           <= 20'd0;
        last_raw_mav_r          <= 16'd0;
        last_spec_ac_q4_r       <= 16'd0;
        last_rail_cnt_r         <= 12'd0;
        last_margin_r           <= 8'd0;
        last_fc1_r              <= 384'd0;
        last_tile_mode_r        <= 8'd0;
    end else begin
        prefetch_start      <= 1'b0;
        result_valid        <= 1'b0;
        spec_shared_valid_d <= spec_shared_valid;

        if (ddr_calib_ok) calib_seen <= 1'b1;
        if (calib_seen && !ddr_calib_ok) calib_lost <= 1'b1;

        if (sw_soft_reset_pulse) begin
            cnn_timeout_error       <= 1'b0;
            cnn_invalid_class_error <= 1'b0;
            model_integrity_error   <= 1'b0;
            sw_wgt_ready            <= 1'b0;
            sw_accel_done           <= 1'b0;
        end else if (flush_w) begin
            sw_accel_done           <= 1'b0;
        end

        if (apb_wgt_we && ((apb_off[14:2] == 13'd6655) || (apb_off[14:2] == 13'd8191))) begin
            sw_wgt_ready <= 1'b1;
        end

        if (flush_w || (sw_auto_sched_en && global_ai_error)) begin
            committed_valid <= 3'd0;
        end else begin
            if (eeg_disc) committed_valid[2] <= 1'b0;
            if (ecg_disc) committed_valid[1] <= 1'b0;
            if (emg_disc) committed_valid[0] <= 1'b0;
        end

        if (integrity_revoked) begin
            model_integrity_error <= 1'b1;
            model_valid           <= 1'b0;
            committed_valid       <= 3'd0;
            if ((state == ST_PREFETCH) && prefetch_started && !prefetch_done && !weight_prefetch_error) begin
                state <= ST_CANCEL;
            end else begin
                state <= ST_FAULT;
            end
        end else if (transaction_bad && (state != ST_IDLE) && (state != ST_FAULT) &&
                     (state != ST_NEXT) && (state != ST_CANCEL) && (state != ST_SW_PREFETCH)) begin
            model_valid <= 1'b0;
            if ((state == ST_PREFETCH) && prefetch_started && !prefetch_done && !weight_prefetch_error) begin
                state <= ST_CANCEL;
            end else begin
                state <= ST_NEXT;
            end
        end else begin
            case (state)
                ST_IDLE: begin
                    model_valid      <= 1'b0;
                    sample_count     <= 12'd0;
                    prefetch_started <= 1'b0;
                    reset_count      <= 5'd0;
                    wait_count       <= 24'd0;
                    sw_mode_active   <= 1'b0;

                    if (sw_auto_sched_en) begin
                        if (core_fault_local) begin
                            state <= ST_FAULT;
                        end else if (auto_reserve_fire) begin
                            channel <= selected_ready_channel;
                            rr_next <= (selected_ready_channel == CH_EMG) ? CH_EEG : (selected_ready_channel + 2'd1);
                            state   <= ST_PREFETCH;
                        end
                    end else begin
                        if (sw_load_wgt_req) begin
                            channel          <= sw_ch_sel;
                            sw_wgt_ready     <= 1'b0;
                            sw_accel_done    <= 1'b0;
                            sw_mode_active   <= 1'b1;
                            prefetch_started <= 1'b0;
                            state            <= ST_SW_PREFETCH;
                        end else if (sw_start_req) begin
                            sw_accel_done <= 1'b0;
                            if (sw_chan_ready && !flush_w) begin
                                channel        <= sw_ch_sel;
                                sw_mode_active <= 1'b1;
                                reset_count    <= 5'd0;
                                state          <= ST_RESET;
                            end
                        end
                    end
                end

                ST_SW_PREFETCH: begin
                    if (weight_prefetch_error) begin
                        prefetch_started <= 1'b0;
                        sw_wgt_ready     <= 1'b0;
                        state            <= ST_IDLE;
                    end else if (!prefetch_started) begin
                        prefetch_started <= 1'b1;
                        prefetch_start   <= 1'b1;
                    end else if (prefetch_done) begin
                        prefetch_started <= 1'b0;
                        sw_wgt_ready     <= 1'b1;
                        state            <= ST_IDLE;
                    end
                end

                ST_PREFETCH: begin
                    if (!prefetch_started) begin
                        prefetch_started <= 1'b1;
                        prefetch_start   <= 1'b1;
                    end else if (prefetch_done) begin
                        prefetch_started <= 1'b0;
                        if (integrity_matches) begin
                            state <= ST_RESET;
                        end else begin
                            model_integrity_error <= 1'b1;
                            model_valid           <= 1'b0;
                            committed_valid       <= 3'd0;
                            state                 <= ST_FAULT;
                        end
                    end
                end

                ST_RESET: begin
                    reset_count <= reset_count + 5'd1;
                    if (reset_count == PIPELINE_FLUSH_CYCLES) begin
                        model_valid <= 1'b1;
                        wait_count  <= 24'd0;
                        state       <= ST_COLLECT;
                    end
                end

                ST_COLLECT: begin
                    if (sample_fire) begin
                        sample_count <= sample_count + 12'd1;
                        wait_count   <= 24'd0;
                        if (sample_count == 12'd2047) begin
                            state <= ST_WAIT;
                        end
                    end else if (wait_count >= (CNN_INFER_TIMEOUT - 24'd1)) begin
                        cnn_timeout_error <= 1'b1;
                        model_valid       <= 1'b0;
                        committed_valid   <= 3'd0;
                        state             <= sw_mode_active ? ST_IDLE : ST_FAULT;
                    end else begin
                        wait_count <= wait_count + 24'd1;
                    end
                end

                ST_WAIT: begin
                    if (commit_event) begin
                        result_valid     <= 1'b1;
                        result_channel   <= channel;
                        result_frame_id  <= tx_frame_id;
                        result_epoch     <= tx_epoch;
                        result_timestamp <= tx_timestamp;
                        result_model_id  <= ~model_crc;
                        last_class_r      <= cnn_class[2:0];
                        last_max_score_r  <= cnn_max_score;
                        last_logits_r     <= cnn_logits_flat;
                        last_cycles_r     <= cnn_cycle_count;
                        last_raw_mav_r    <= stft_raw_mav_counts;
                        last_spec_ac_q4_r <= stft_spec_ac_mean_q4;
                        last_rail_cnt_r   <= stft_adc_rail_count;
                        last_margin_r     <= cnn_margin;
                        last_fc1_r        <= cnn_fc1_flat;
                        last_tile_mode_r  <= cnn_tile_mode;
                        sw_accel_done    <= 1'b1;
                        case (channel)
                            CH_EEG: begin
                                eeg_class_r        <= cnn_class;
                                committed_valid[2] <= 1'b1;
                                eeg_result_epoch   <= tx_epoch;
                                eeg_result_time    <= tx_timestamp;
                            end
                            CH_ECG: begin
                                ecg_class_r        <= cnn_class;
                                committed_valid[1] <= 1'b1;
                                ecg_result_epoch   <= tx_epoch;
                                ecg_result_time    <= tx_timestamp;
                            end
                            default: begin
                                emg_class_r        <= cnn_class;
                                committed_valid[0] <= 1'b1;
                                emg_result_epoch   <= tx_epoch;
                                emg_result_time    <= tx_timestamp;
                            end
                        endcase
                        state <= ST_NEXT;
                    end else if (cnn_done) begin
                        cnn_invalid_class_error <= 1'b1;
                        model_valid             <= 1'b0;
                        committed_valid         <= 3'd0;
                        state                   <= sw_mode_active ? ST_IDLE : ST_FAULT;
                    end else if (wait_count >= (CNN_INFER_TIMEOUT - 24'd1)) begin
                        cnn_timeout_error <= 1'b1;
                        model_valid       <= 1'b0;
                        committed_valid   <= 3'd0;
                        state             <= sw_mode_active ? ST_IDLE : ST_FAULT;
                    end else begin
                        wait_count <= wait_count + 24'd1;
                    end
                end

                ST_CANCEL: begin
                    model_valid <= 1'b0;
                    if (prefetch_done || weight_prefetch_error || (!prefetch_busy && !prefetch_start)) begin
                        prefetch_started <= 1'b0;
                        state            <= ST_NEXT;
                    end
                end

                ST_NEXT: begin
                    model_valid <= 1'b0;
                    state       <= ST_IDLE;
                end

                ST_FAULT: begin
                    model_valid     <= 1'b0;
                    committed_valid <= 3'd0;
                    if (!sw_auto_sched_en && sw_soft_reset_pulse) begin
                        state <= ST_IDLE;
                    end
                end

                default: state <= ST_FAULT;
            endcase
        end
    end
end

// ── APB3 CSR Write Path & W1C IRQ Tracking ────────────────────────────────────
wire [4:0] irq_events_w = {
    (weight_prefetch_error || cnn_timeout_error || cnn_invalid_class_error || model_integrity_error || csr_ddr_bridge_err),
    emg_frame_ready,
    ecg_frame_ready,
    eeg_frame_ready,
    commit_event
};

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        sys_ctrl_r          <= 7'b000_0001; // AUTO_SCHED_EN = 1 by default
        irq_en_r            <= 5'd0;
        irq_stat_r          <= 5'd0;
        sw_led_out          <= 6'd0;
        reset_count_r       <= 32'd1;
        sw_soft_reset_pulse <= 1'b0;
        vitals_updated_seen <= 1'b0;
        sw_load_wgt_req     <= 1'b0;
        sw_start_req        <= 1'b0;
        sw_crc_reset_req    <= 1'b0;
        sw_ch_sel           <= 2'd0;
        osd_ctrl_override_r <= 1'b0;
        osd_sw_commit_pulse <= 1'b0;
        osd_summary_shadow  <= 32'd0;
        osd_vitals_shadow   <= 32'd0;
        osd_banner0_shadow  <= 32'h2020_2020;
        osd_banner1_shadow  <= 32'h2020_2020;
        osd_banner2_shadow  <= 32'h2020_2020;
        osd_banner3_shadow  <= 32'h2020_2020;
        osd_sw_summary      <= 32'd0;
        osd_sw_vitals       <= 32'd0;
        osd_sw_banner       <= {16{8'h20}};
    end else begin
        sw_soft_reset_pulse <= 1'b0;
        sw_load_wgt_req     <= 1'b0;
        sw_start_req        <= 1'b0;
        sw_crc_reset_req    <= 1'b0;
        osd_sw_commit_pulse <= 1'b0;

        if (vitals_updated) vitals_updated_seen <= 1'b1;
        else if (flush_w || (&source_stale_out[1:0])) vitals_updated_seen <= 1'b0;

        // Sticky IRQ status bits (W1C takes priority on write)
        irq_stat_r <= irq_stat_r | irq_events_w;

        if (apb_write_en && !apb_is_wgt_win) begin
            case (apb_off)
                16'h0004: begin // REG_SYS_CTRL
                    sys_ctrl_r <= {apb_pwdata[6:5], 1'b0, apb_pwdata[3:0]};
                    if (apb_pwdata[4]) begin
                        sw_soft_reset_pulse <= 1'b1;
                        reset_count_r       <= reset_count_r + 32'd1;
                    end
                end
                16'h000C: irq_en_r   <= apb_pwdata[4:0];
                16'h0010: irq_stat_r <= (irq_stat_r & ~apb_pwdata[4:0]) | irq_events_w;
                16'h0018: sw_led_out <= apb_pwdata[5:0];

                16'h0200: begin // REG_ACCEL_CTRL
                    sw_ch_sel        <= apb_pwdata[2:1];
                    sw_start_req     <= apb_pwdata[0];
                    sw_load_wgt_req  <= apb_pwdata[3];
                    sw_crc_reset_req <= apb_pwdata[4];
                end

                16'h2000: begin // REG_OSD_CTRL
                    osd_ctrl_override_r <= apb_pwdata[0];
                    if (apb_pwdata[1]) begin
                        osd_sw_summary      <= osd_summary_shadow;
                        osd_sw_vitals       <= osd_vitals_shadow;
                        osd_sw_banner       <= {osd_banner3_shadow, osd_banner2_shadow,
                                                osd_banner1_shadow, osd_banner0_shadow};
                        osd_sw_commit_pulse <= 1'b1;
                    end
                end
                16'h2004: osd_summary_shadow <= apb_pwdata;
                16'h2008: osd_vitals_shadow  <= apb_pwdata;
                16'h200C: osd_banner0_shadow <= apb_pwdata;
                16'h2010: osd_banner1_shadow <= apb_pwdata;
                16'h2014: osd_banner2_shadow <= apb_pwdata;
                16'h2018: osd_banner3_shadow <= apb_pwdata;
                default: ;
            endcase
        end
    end
end

// ── APB3 Read Path (Registered on APB SETUP cycle for >=75 MHz against AE350) ─
wire [31:0] sys_status_word = {
    csr_mode_epoch,
    csr_btn_status,
    cnn_invalid_class_error,
    cnn_timeout_error,
    csr_vitals_invalid,
    csr_sensor_overflow_err,
    model_integrity_error,
    (csr_ddr_bridge_err || weight_prefetch_error),
    csr_replay_case,
    csr_mode_replay,
    weights_ready,
    csr_boot_run_enable,
    csr_ddr_calib_sys
};

wire [31:0] vitals_raw_word = {
    12'd0,
    csr_vitals_invalid,
    vitals_updated_seen,
    (temp_valid && !source_stale_out[0]),
    (spo2_valid && !source_stale_out[1]),
    temp_raw,
    spo2_raw
};

wire sw_load_pending_w  = !sw_auto_sched_en && (state == ST_IDLE) && sw_load_wgt_req;
wire sw_start_pending_w = !sw_auto_sched_en && (state == ST_IDLE) && sw_start_req;
wire wgt_loading_w      = (state == ST_SW_PREFETCH) || (state == ST_PREFETCH) || sw_load_pending_w;

wire [31:0] accel_status_word = {
    11'd0,
    channel,
    last_max_score_r,
    last_class_r,
    1'b0,
    weight_prefetch_error,
    cnn_invalid_class_error,
    cnn_timeout_error,
    wgt_loading_w,
    (sw_wgt_ready && !sw_load_pending_w),
    (sw_accel_done && !sw_load_pending_w && !sw_start_pending_w),
    ai_busy
};

reg [31:0] csr_rd_mux;
always @(*) begin
    case (apb_off)
        16'h0000: csr_rd_mux = BUILD_ID_CONST;
        16'h0004: csr_rd_mux = {25'd0, sys_ctrl_r};
        16'h0008: csr_rd_mux = sys_status_word;
        16'h000C: csr_rd_mux = {27'd0, irq_en_r};
        16'h0010: csr_rd_mux = {27'd0, irq_stat_r};
        16'h0014: csr_rd_mux = timestamp_now;
        16'h0018: csr_rd_mux = {26'd0, sw_led_out};
        16'h001C: csr_rd_mux = reset_count_r;

        16'h0100: csr_rd_mux = csr_eeg_queue_stat;
        16'h0104: csr_rd_mux = csr_ecg_queue_stat;
        16'h0108: csr_rd_mux = csr_emg_queue_stat;
        16'h010C: csr_rd_mux = vitals_raw_word;
        16'h0110: csr_rd_mux = csr_proto_err_cnt;
        16'h0114: csr_rd_mux = {eeg_epoch[15:0], eeg_frame_id[15:0]};
        16'h0118: csr_rd_mux = {ecg_epoch[15:0], ecg_frame_id[15:0]};
        16'h011C: csr_rd_mux = {emg_epoch[15:0], emg_frame_id[15:0]};

        16'h0200: csr_rd_mux = {29'd0, sw_ch_sel, 1'b0};
        16'h0204: csr_rd_mux = accel_status_word;
        16'h0208: csr_rd_mux = last_logits_r[31:0];
        16'h020C: csr_rd_mux = {16'd0, last_logits_r[47:32]};
        16'h0210: csr_rd_mux = {12'd0, last_cycles_r};
        16'h0214: csr_rd_mux = ~model_crc;
        16'h0218: csr_rd_mux = expected_model_crc_valid ? expected_eeg_crc : 32'd0;
        16'h021C: csr_rd_mux = expected_model_crc_valid ? expected_ecg_crc : 32'd0;
        16'h0220: csr_rd_mux = expected_model_crc_valid ? expected_emg_crc : 32'd0;
        16'h0224: csr_rd_mux = {last_raw_mav_r, last_spec_ac_q4_r};
        16'h0228: csr_rd_mux = {12'd0, last_margin_r, last_rail_cnt_r};
        16'h0230: csr_rd_mux = last_fc1_r[ 31:  0];
        16'h0234: csr_rd_mux = last_fc1_r[ 63: 32];
        16'h0238: csr_rd_mux = last_fc1_r[ 95: 64];
        16'h023C: csr_rd_mux = last_fc1_r[127: 96];
        16'h0240: csr_rd_mux = last_fc1_r[159:128];
        16'h0244: csr_rd_mux = last_fc1_r[191:160];
        16'h0248: csr_rd_mux = last_fc1_r[223:192];
        16'h024C: csr_rd_mux = last_fc1_r[255:224];
        16'h0250: csr_rd_mux = last_fc1_r[287:256];
        16'h0254: csr_rd_mux = last_fc1_r[319:288];
        16'h0258: csr_rd_mux = last_fc1_r[351:320];
        16'h025C: csr_rd_mux = last_fc1_r[383:352];
        16'h0260: csr_rd_mux = {24'd0, last_tile_mode_r};

        16'h2000: csr_rd_mux = {31'd0, osd_ctrl_override_r};
        16'h2004: csr_rd_mux = osd_summary_shadow;
        16'h2008: csr_rd_mux = osd_vitals_shadow;
        16'h200C: csr_rd_mux = osd_banner0_shadow;
        16'h2010: csr_rd_mux = osd_banner1_shadow;
        16'h2014: csr_rd_mux = osd_banner2_shadow;
        16'h2018: csr_rd_mux = osd_banner3_shadow;
        default:  csr_rd_mux = 32'd0;
    endcase
end

reg        apb_rd_is_wgt_r;
reg        apb_rd_is_raw_r;
reg [31:0] apb_prdata_csr_r;

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        apb_rd_is_wgt_r  <= 1'b0;
        apb_rd_is_raw_r  <= 1'b0;
        apb_prdata_csr_r <= 32'd0;
    end else if (apb_setup_rd) begin
        apb_rd_is_wgt_r  <= apb_is_wgt_win && !wgt_rd_en;
        apb_rd_is_raw_r  <= apb_raw_re;
        apb_prdata_csr_r <= (apb_is_wgt_win || apb_is_raw_win) ? 32'd0 : csr_rd_mux;
    end
end

assign apb_prdata = apb_rd_is_wgt_r ? wgt_apb_rdata :
                    apb_rd_is_raw_r ? {{16{raw_shared_rd_data[15]}}, raw_shared_rd_data} :
                                      apb_prdata_csr_r;

endmodule
`default_nettype wire
