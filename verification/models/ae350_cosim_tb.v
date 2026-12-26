`timescale 1ns/1ps

// ae350_cosim_tb.v - Open-source C-Firmware <-> RTL APB3 Co-Simulation Top
//
// Connects `ae350_apb_bfm` (driven by live C firmware `libae350_fw.{dylib,so}`
// MMIO hooks in cocotb) to `biomed_ai_subsystem`'s APB3 slave interface
// (0xF800_0000), along with `weight_boot_loader` (BMEDWGT1 v3), behavioral
// 128 KB DDR3 memory, and Hamming/Twiddle BSRAM ROMs.

module ae350_cosim_tb #(
    parameter integer DDR_BYTES = 131072
)(
    input  wire        sys_clk,
    input  wire        rst_n,

    // Weight boot loader flash stream (BMEDWGT1 v3)
    input  wire        boot_start,
    input  wire [7:0]  flash_data,
    input  wire        flash_valid,
    output wire        flash_ready,
    output wire        weight_load_done,
    output wire        weight_load_error,

    // APB3 BFM command interface (driven by C firmware via cocotb)
    input  wire        apb_cmd_valid,
    input  wire        apb_cmd_write,
    input  wire [31:0] apb_cmd_addr,
    input  wire [31:0] apb_cmd_wdata,
    input  wire [3:0]  apb_cmd_strb,
    output wire        apb_cmd_ready,
    output wire        apb_rsp_valid,
    output wire [31:0] apb_rsp_rdata,
    output wire        apb_rsp_slverr,

    // Direct 3-channel sample + vitals stimulus
    input  wire signed [15:0] eeg_sample,
    input  wire               eeg_valid,
    input  wire               eeg_frame_ready,
    output wire               eeg_ready,
    input  wire signed [15:0] ecg_sample,
    input  wire               ecg_valid,
    input  wire               ecg_frame_ready,
    output wire               ecg_ready,
    input  wire signed [15:0] emg_sample,
    input  wire               emg_valid,
    input  wire               emg_frame_ready,
    output wire               emg_ready,

    input  wire [7:0]  spo2_raw,
    input  wire [7:0]  temp_raw,
    input  wire        vitals_updated,
    input  wire        spo2_valid,
    input  wire        temp_valid,
    input  wire [31:0] timestamp_now,

    // Observability
    output wire [1:0]  active_channel,
    output wire        ai_busy,
    output wire        weights_ready,
    output wire [1:0]  final_class,
    output wire [4:0]  triggered_sensors,
    output wire [1:0]  confidence,
    output wire        decision_valid,
    output wire [2:0]  eeg_class_out,
    output wire [2:0]  ecg_class_out,
    output wire [2:0]  emg_class_out,
    output wire        sw_auto_sched_en,
    output wire        osd_sw_override,
    output wire [31:0] osd_sw_summary,
    output wire [31:0] osd_sw_vitals,
    output wire [127:0] osd_sw_banner,
    output wire [15:0] ext_irq,
    output reg  [31:0] osd_commit_count,
    output reg  [31:0] boot_write_count,
    output reg  [31:0] boot_read_count,
    output reg  [31:0] ai_read_count,
    output reg  [31:0] apb_txn_count
);
    // -----------------------------------------------------------------------
    // Weight Boot Loader (BMEDWGT1 v3) + Behavioral DDR3
    // -----------------------------------------------------------------------
    wire        boot_done;
    wire        boot_error;
    wire        boot_crc_error;

    wire [2:0]   boot_ddr_cmd;
    wire         boot_ddr_cmd_en;
    wire [28:0]  boot_ddr_addr;
    wire [255:0] boot_ddr_wr_data;
    wire         boot_ddr_wr_data_en;
    wire [31:0]  boot_ddr_wr_data_mask;

    wire [2:0]   ai_ddr_cmd;
    wire         ai_ddr_cmd_en;
    wire [28:0]  ai_ddr_addr;
    reg  [255:0] boot_ddr_rd_data;
    reg          boot_ddr_rd_data_valid;
    reg          boot_ddr_rd_data_end;
    reg  [255:0] ai_ddr_rd_data;
    reg          ai_ddr_rd_data_valid;
    reg          ai_ddr_rd_data_end;

    reg          weight_load_done_r;
    reg          weight_load_error_r;
    assign weight_load_done  = weight_load_done_r;
    assign weight_load_error = weight_load_error_r;

    wire run_enable = weight_load_done_r && !weight_load_error_r;

    wire [31:0] boot_eeg_crc;
    wire [31:0] boot_ecg_crc;
    wire [31:0] boot_emg_crc;
    wire        boot_crc_valid;

    /* verilator lint_off PINCONNECTEMPTY */
    weight_boot_loader u_weight_boot_loader (
        .sys_clk                   (sys_clk),
        .rst_n                     (rst_n),
        .start                     (boot_start),
        .busy                      (),
        .done                      (boot_done),
        .error                     (boot_error),
        .crc_error                 (boot_crc_error),
        .flash_data                (flash_data),
        .flash_valid               (flash_valid),
        .flash_ready               (flash_ready),
        .header_valid              (),
        .entry_valid               (),
        .entries_loaded            (),
        .entry_count_out           (),
        .image_len_out             (),
        .entry_kind_out            (),
        .entry_flash_offset_out    (),
        .entry_ddr_addr_out        (),
        .entry_size_out            (),
        .entry_crc32_out           (),
        .current_entry_flash_offset(),
        .current_entry_ddr_addr    (),
        .current_entry_size        (),
        .ddr_rd_data               (boot_ddr_rd_data),
        .ddr_rd_data_valid         (boot_ddr_rd_data_valid),
        .ddr_rd_data_end           (boot_ddr_rd_data_end),
        .ddr_cmd_ready             (!run_enable),
        .ddr_cmd                   (boot_ddr_cmd),
        .ddr_cmd_en                (boot_ddr_cmd_en),
        .ddr_addr                  (boot_ddr_addr),
        .ddr_wr_data_rdy           (!run_enable),
        .ddr_wr_data               (boot_ddr_wr_data),
        .ddr_wr_data_en            (boot_ddr_wr_data_en),
        .ddr_wr_data_end           (),
        .ddr_wr_data_mask          (boot_ddr_wr_data_mask),
        .eeg_model_crc             (boot_eeg_crc),
        .ecg_model_crc             (boot_ecg_crc),
        .emg_model_crc             (boot_emg_crc),
        .model_crc_valid           (boot_crc_valid)
    );
    /* verilator lint_on PINCONNECTEMPTY */

    reg [7:0] ddr_mem [0:DDR_BYTES-1];
    integer mem_i;
    integer byte_i;

    initial begin
        for (mem_i = 0; mem_i < DDR_BYTES; mem_i = mem_i + 1)
            ddr_mem[mem_i] = 8'd0;
    end

    always @(posedge sys_clk or negedge rst_n) begin
        if (!rst_n) begin
            weight_load_done_r     <= 1'b0;
            weight_load_error_r    <= 1'b0;
            boot_write_count       <= 32'd0;
            boot_read_count        <= 32'd0;
            ai_read_count          <= 32'd0;
            boot_ddr_rd_data       <= 256'd0;
            boot_ddr_rd_data_valid <= 1'b0;
            boot_ddr_rd_data_end   <= 1'b0;
            ai_ddr_rd_data         <= 256'd0;
            ai_ddr_rd_data_valid   <= 1'b0;
            ai_ddr_rd_data_end     <= 1'b0;
        end else begin
            boot_ddr_rd_data_valid <= 1'b0;
            boot_ddr_rd_data_end   <= 1'b0;
            ai_ddr_rd_data_valid   <= 1'b0;
            ai_ddr_rd_data_end     <= 1'b0;

            if (boot_start) begin
                weight_load_done_r  <= 1'b0;
                weight_load_error_r <= 1'b0;
            end
            if (boot_done)
                weight_load_done_r <= 1'b1;
            if (boot_error || boot_crc_error)
                weight_load_error_r <= 1'b1;

            if (!run_enable && boot_ddr_cmd_en && (boot_ddr_cmd == 3'b000) && boot_ddr_wr_data_en) begin
                boot_write_count <= boot_write_count + 32'd1;
                for (byte_i = 0; byte_i < 32; byte_i = byte_i + 1) begin
                    if (!boot_ddr_wr_data_mask[byte_i] &&
                        (({3'd0, boot_ddr_addr} + byte_i) < DDR_BYTES)) begin
                        ddr_mem[{3'd0, boot_ddr_addr} + byte_i] <= boot_ddr_wr_data[(byte_i * 8) +: 8];
                    end
                end
            end

            if (!run_enable && boot_ddr_cmd_en && (boot_ddr_cmd == 3'b001)) begin
                boot_read_count <= boot_read_count + 32'd1;
                for (byte_i = 0; byte_i < 32; byte_i = byte_i + 1) begin
                    if (({3'd0, boot_ddr_addr} + byte_i) < DDR_BYTES)
                        boot_ddr_rd_data[(byte_i * 8) +: 8] <= ddr_mem[{3'd0, boot_ddr_addr} + byte_i];
                    else
                        boot_ddr_rd_data[(byte_i * 8) +: 8] <= 8'd0;
                end
                boot_ddr_rd_data_valid <= 1'b1;
                boot_ddr_rd_data_end   <= 1'b1;
            end

            if (run_enable && ai_ddr_cmd_en && (ai_ddr_cmd == 3'b001)) begin
                ai_read_count <= ai_read_count + 32'd1;
                for (byte_i = 0; byte_i < 32; byte_i = byte_i + 1) begin
                    if (({3'd0, ai_ddr_addr} + byte_i) < DDR_BYTES)
                        ai_ddr_rd_data[(byte_i * 8) +: 8] <= ddr_mem[{3'd0, ai_ddr_addr} + byte_i];
                    else
                        ai_ddr_rd_data[(byte_i * 8) +: 8] <= 8'd0;
                end
                ai_ddr_rd_data_valid <= 1'b1;
                ai_ddr_rd_data_end   <= 1'b1;
            end
        end
    end

    // -----------------------------------------------------------------------
    // APB3 Master BFM (0xF800_0000)
    // -----------------------------------------------------------------------
    wire        apb_psel;
    wire        apb_penable;
    wire        apb_pwrite;
    wire [31:0] apb_paddr;
    wire [31:0] apb_pwdata;
    wire [3:0]  apb_pstrb;
    wire [31:0] apb_prdata;
    wire        apb_pready;
    wire        apb_pslverr;

    /* verilator lint_off PINCONNECTEMPTY */
    ae350_apb_bfm u_apb_bfm (
        .clk        (sys_clk),
        .rst_n      (rst_n),
        .cmd_valid  (apb_cmd_valid),
        .cmd_write  (apb_cmd_write),
        .cmd_addr   (apb_cmd_addr),
        .cmd_wdata  (apb_cmd_wdata),
        .cmd_strb   (apb_cmd_strb),
        .cmd_ready  (apb_cmd_ready),
        .rsp_valid  (apb_rsp_valid),
        .rsp_rdata  (apb_rsp_rdata),
        .rsp_slverr (apb_rsp_slverr),
        .apb_pclk   (),
        .apb_prstn  (),
        .apb_psel   (apb_psel),
        .apb_penable(apb_penable),
        .apb_pwrite (apb_pwrite),
        .apb_paddr  (apb_paddr),
        .apb_pwdata (apb_pwdata),
        .apb_pstrb  (apb_pstrb),
        .apb_pprot  (),
        .apb_prdata (apb_prdata),
        .apb_pready (apb_pready),
        .apb_pslverr(apb_pslverr)
    );
    /* verilator lint_on PINCONNECTEMPTY */

    wire osd_sw_commit_pulse;

    always @(posedge sys_clk or negedge rst_n) begin
        if (!rst_n) begin
            apb_txn_count    <= 32'd0;
            osd_commit_count <= 32'd0;
        end else begin
            if (apb_psel && apb_penable && apb_pready)
                apb_txn_count <= apb_txn_count + 32'd1;
            if (osd_sw_commit_pulse)
                osd_commit_count <= osd_commit_count + 32'd1;
        end
    end

    // -----------------------------------------------------------------------
    // STFT ROMs + biomed_ai_subsystem (with APB3 CSR slave)
    // -----------------------------------------------------------------------
    wire [5:0]  hamming_addr;
    wire [7:0]  hamming_data;
    wire [4:0]  twiddle_addr;
    wire [31:0] twiddle_data;

    gowin_bsram_hamming u_hamming_rom (
        .clk (sys_clk),
        .addr(hamming_addr),
        .dout(hamming_data)
    );

    gowin_bsram_twiddle u_twiddle_rom (
        .clk (sys_clk),
        .addr(twiddle_addr),
        .dout(twiddle_data)
    );

    wire [31:0] csr_eeg_qstat = {5'd0, 1'b0, 1'b0, eeg_frame_ready, 12'd2048, eeg_frame_ready ? 12'd2048 : 12'd0};
    wire [31:0] csr_ecg_qstat = {5'd0, 1'b0, 1'b0, ecg_frame_ready, 12'd2048, ecg_frame_ready ? 12'd2048 : 12'd0};
    wire [31:0] csr_emg_qstat = {5'd0, 1'b0, 1'b0, emg_frame_ready, 12'd2048, emg_frame_ready ? 12'd2048 : 12'd0};

    /* verilator lint_off PINCONNECTEMPTY */
    biomed_ai_subsystem #(
        .EXTENDED_CONTRACT(1'b1),
        .ENABLE_APB       (1)
    ) u_shared_ai (
        .sys_clk                 (sys_clk),
        .rst_n                   (rst_n),
        .eeg_sample              (eeg_sample),
        .eeg_valid               (eeg_valid),
        .eeg_frame_ready         (eeg_frame_ready),
        .eeg_ready               (eeg_ready),
        .ecg_sample              (ecg_sample),
        .ecg_valid               (ecg_valid),
        .ecg_frame_ready         (ecg_frame_ready),
        .ecg_ready               (ecg_ready),
        .emg_sample              (emg_sample),
        .emg_valid               (emg_valid),
        .emg_frame_ready         (emg_frame_ready),
        .emg_ready               (emg_ready),
        .spo2_raw                (spo2_raw),
        .temp_raw                (temp_raw),
        .vitals_updated          (vitals_updated),
        .ddr_calib_ok            (run_enable),
        .hamming_rom_addr        (hamming_addr),
        .hamming_rom_data        (hamming_data),
        .twiddle_rom_addr        (twiddle_addr),
        .twiddle_rom_data        (twiddle_data),
        .ddr_cmd_ready           (run_enable),
        .ddr_cmd                 (ai_ddr_cmd),
        .ddr_cmd_en              (ai_ddr_cmd_en),
        .ddr_addr                (ai_ddr_addr),
        .ddr_rd_data             (ai_ddr_rd_data),
        .ddr_rd_data_valid       (ai_ddr_rd_data_valid),
        .ddr_rd_data_end         (ai_ddr_rd_data_end),
        .active_channel          (active_channel),
        .ai_busy                 (ai_busy),
        .weights_ready           (weights_ready),
        .weight_prefetch_error   (),
        .cnn_timeout_error       (),
        .final_class             (final_class),
        .triggered_sensors       (triggered_sensors),
        .confidence              (confidence),
        .eeg_class_out           (eeg_class_out),
        .ecg_class_out           (ecg_class_out),
        .emg_class_out           (emg_class_out),
        .decision_update         (),
        .acquisition_flush       (1'b0),
        .timestamp_now           (timestamp_now),
        .eeg_epoch               (32'd0),
        .ecg_epoch               (32'd0),
        .emg_epoch               (32'd0),
        .eeg_frame_id            (32'd1),
        .ecg_frame_id            (32'd2),
        .emg_frame_id            (32'd3),
        .eeg_frame_timestamp     (timestamp_now),
        .ecg_frame_timestamp     (timestamp_now),
        .emg_frame_timestamp     (timestamp_now),
        .eeg_discontinuity       (1'b0),
        .ecg_discontinuity       (1'b0),
        .emg_discontinuity       (1'b0),
        .spo2_valid              (spo2_valid),
        .temp_valid              (temp_valid),
        .spo2_timestamp          (timestamp_now),
        .temp_timestamp          (timestamp_now),
        .eeg_reserve             (),
        .ecg_reserve             (),
        .emg_reserve             (),
        .result_valid            (),
        .result_channel          (),
        .result_frame_id         (),
        .result_epoch            (),
        .result_timestamp        (),
        .result_model_id         (),
        .eeg_class_valid_out     (),
        .ecg_class_valid_out     (),
        .emg_class_valid_out     (),
        .source_valid_out        (),
        .source_stale_out        (),
        .source_error_out        (),
        .decision_valid          (decision_valid),
        .warmup_count            (),
        .invalid_code_fault      (),
        .cnn_invalid_class_error (),
        .expected_eeg_crc        (boot_eeg_crc),
        .expected_ecg_crc        (boot_ecg_crc),
        .expected_emg_crc        (boot_emg_crc),
        .expected_model_crc_valid(boot_crc_valid),
        .model_integrity_error   (),
        .cnn_logits_out          (),
        .cnn_max_score_out       (),
        .cnn_cycle_count_out     (),
        // Extended APB3 Slave (0xF800_0000)
        .apb_psel                (apb_psel),
        .apb_penable             (apb_penable),
        .apb_pwrite              (apb_pwrite),
        .apb_paddr               (apb_paddr),
        .apb_pwdata              (apb_pwdata),
        .apb_pstrb               (apb_pstrb),
        .apb_prdata              (apb_prdata),
        .apb_pready              (apb_pready),
        .apb_pslverr             (apb_pslverr),
        .ext_irq                 (ext_irq),
        // CSR observation inputs
        .csr_ddr_calib_sys       (run_enable),
        .csr_boot_run_enable     (run_enable),
        .csr_mode_replay         (1'b1),
        .csr_replay_case         (2'd2),
        .csr_ddr_bridge_err      (1'b0),
        .csr_sensor_overflow_err (1'b0),
        .csr_vitals_invalid      (1'b0),
        .csr_btn_status          (4'd0),
        .csr_mode_epoch          (16'd0),
        .csr_eeg_queue_stat      (csr_eeg_qstat),
        .csr_ecg_queue_stat      (csr_ecg_qstat),
        .csr_emg_queue_stat      (csr_emg_qstat),
        .csr_proto_err_cnt       (32'd0),
        // SW Override & OSD Mailbox outputs
        .sw_auto_sched_en        (sw_auto_sched_en),
        .sw_mode_override        (),
        .sw_replay_case          (),
        .sw_soft_reset_pulse     (),
        .sw_uart_tx_sel          (),
        .sw_led_override         (),
        .sw_led_out              (),
        .osd_sw_override         (osd_sw_override),
        .osd_sw_commit_pulse     (osd_sw_commit_pulse),
        .osd_sw_summary          (osd_sw_summary),
        .osd_sw_vitals           (osd_sw_vitals),
        .osd_sw_banner           (osd_sw_banner)
    );
    /* verilator lint_on PINCONNECTEMPTY */
endmodule
