`default_nettype none
// =============================================================================
// healthcare_soc_top.v — Tang Mega 138K Pro Dock Full SoC Top-Level
//                   (Hardened RiscV_AE350_SOC + STFT + TinyCNN-v2 + DDR3 + DVI)
// =============================================================================
//
// Dual-mode top-level:
//   - ENABLE_AE350 = 1 (default for Gowin Pro Dock silicon):
//       Instantiates Gowin's hardened `ae350_soc_wrapper` (PLL_R[0]: 800 MHz
//       CORE_CLK + 50 MHz shared AHB/DDR/APB bus clock) directly driving
//       `sys_clk = apb_pclk` (zero-CDC synchronous APB3 at 0xF800_0000, saves
//       1 PLL & 1 PRIMARY clock buffer).
//   - ENABLE_AE350 = 0 (default under -DUSE_GOWIN_IP_STUBS open-source sim):
//       Bypasses encrypted AE350 IP; `sys_clk = clk` and APB3 stays idle so
//       `biomed_ai_subsystem` runs in autonomous hardware mode
//       (`SYS_CTRL[0] AUTO_SCHED_EN = 1`).
//
// Board Peripherals (GW5AST-LV138FPG676AC1/I0 Device B, Dock-4071f Rev 1.2):
//   - 50 MHz oscillator (P16)
//   - 1 GB 32-bit DDR3 (Banks 6-7, 400 MHz mem / 100 MHz 1:4 UI, PLL_L[0])
//   - 720p60 HDMI/DVI TX (Bank 2, TMDS_PLL 371.25/74.25 MHz)
//   - PMOD1 (J24) -> ESP32-S3 SPI/UART/I2C + muxable telemetry TX (B24)
//   - Onboard BL616C USB-UART -> AE350 UART1 CLI (P15 TX / N16 RX)
//   - 6 active-low user LEDs (J14, R26, L20, M25, N21, N23)
//   - 4 active-low user buttons (K16 rst_n, F15 S1, G15 S2, G16 S3)
// =============================================================================
module healthcare_soc_top #(
    parameter integer BOOT_TIMEOUT_CYCLES = 50_000_000,
`ifdef USE_GOWIN_IP_STUBS
    parameter integer ENABLE_AE350               = 0,
    parameter integer DDR_NATIVE_ADDR_UNIT_BYTES = 1,
    parameter integer DDR_SIMULATION_ONLY        = 1,
`else
    parameter integer ENABLE_AE350               = 1,
    parameter integer DDR_NATIVE_ADDR_UNIT_BYTES = 4,
    parameter integer DDR_SIMULATION_ONLY        = 0,
`endif
    parameter integer REPLAY_FAST   = 0,
    parameter integer REPLAY_EEG_HZ = 256,
    parameter integer REPLAY_ECG_HZ = 500,
    parameter integer REPLAY_EMG_HZ = 1000
)(
    input  wire            clk,          // P16 (50 MHz)
    input  wire            rst_n,        // K16 (S0, active-low)
    input  wire            case_next_n,  // F15 (S1, active-low)
    input  wire            btn2_n,       // G15 (S2, active-low)
    input  wire            btn3_n,       // G16 (S3, active-low)

    // PMOD1 (J24) -> ESP32-S3
    input  wire            uart_rx_emg,   // H14
    output wire            uart_tx_debug, // B24 (muxed: fabric telemetry / AE350 UART2)
    input  wire            spi_sck,       // E25
    input  wire            spi_mosi,      // L17
    input  wire            spi_cs_n,      // C24
    input  wire            i2c_scl,       // L18
    inout  wire            i2c_sda,       // D25

    // Onboard BL616C USB-UART -> AE350 UART1 CLI
    output wire            usb_uart_tx,   // P15
    input  wire            usb_uart_rx,   // N16 (requires -use_cpu_as_gpio 1)

    // 1 GB 32-bit DDR3 (Banks 6-7)
    output wire [14:0]     ddr_addr,
    output wire [2:0]      ddr_bank,
    output wire            ddr_cs,
    output wire            ddr_ras,
    output wire            ddr_cas,
    output wire            ddr_we,
    output wire            ddr_ck,
    output wire            ddr_ck_n,
    output wire            ddr_cke,
    output wire            ddr_odt,
    /* verilator lint_off SYNCASYNCNET */
    output wire            ddr_reset_n,
    /* verilator lint_on SYNCASYNCNET */
    output wire [3:0]      ddr_dm,
    inout  wire [31:0]     ddr_dq,
    inout  wire [3:0]      ddr_dqs,
    inout  wire [3:0]      ddr_dqs_n,

    // 720p60 HDMI/DVI TX (Bank 2)
    output wire            tmds_clk_n_0,
    output wire            tmds_clk_p_0,
    output wire [2:0]      tmds_d_n_0,
    output wire [2:0]      tmds_d_p_0,

    // 6 active-low user LEDs (J14, R26, L20, M25, N21, N23)
    output wire [5:0]      led_n
);

// ── Clocking, Reset & Hardened AE350 SoC Wrapper ──────────────────────────────
wire sys_clk;
wire pixel_clk;
wire serial_clk;
wire pll_sys_lock;
wire pll_hdmi_lock;
wire ae350_bus_clk_unused;
wire ae350_rstn_unused;

wire        apb_psel;
wire        apb_penable;
wire        apb_pwrite;
wire [31:0] apb_paddr;
wire [31:0] apb_pwdata;
wire [3:0]  apb_pstrb;
wire [2:0]  apb_pprot_unused;
wire [31:0] apb_prdata;
wire        apb_pready;
wire        apb_pslverr;
wire [15:0] ext_irq;

wire        ae350_uart1_txd;
wire        ae350_uart2_txd;
wire [31:0] ae350_gpio_oe_unused;
wire [31:0] ae350_gpio_out;
wire [3:0]  btn_pressed_status;
wire [31:0] ae350_gpio_in = {28'd0, btn_pressed_status};

wire        sw_auto_sched_en;
wire        sw_mode_override;
wire [1:0]  sw_replay_case;
wire        sw_soft_reset_pulse;
wire        sw_uart_tx_sel;
wire        sw_led_override;
wire [5:0]  sw_led_out;
wire        osd_sw_override;
wire        osd_sw_commit_pulse;
wire [31:0] osd_sw_summary;
wire [31:0] osd_sw_vitals;
wire [127:0] osd_sw_banner;

generate
`ifndef USE_GOWIN_IP_STUBS
    if (ENABLE_AE350 != 0) begin : g_ae350
        wire ae350_apb_pclk;
        wire ae350_apb_prstn_unused;
        ae350_soc_wrapper u_ae350 (
            .clk_50m      (clk),
            .ext_rst_n    (rst_n),
            .pll_lock     (pll_sys_lock),
            .bus_clk_50m  (ae350_bus_clk_unused),
            .ae350_rstn_o (ae350_rstn_unused),
            .ext_int      (ext_irq),
            .apb_pclk     (ae350_apb_pclk),
            .apb_prstn    (ae350_apb_prstn_unused),
            .apb_psel     (apb_psel),
            .apb_penable  (apb_penable),
            .apb_pwrite   (apb_pwrite),
            .apb_paddr    (apb_paddr),
            .apb_pwdata   (apb_pwdata),
            .apb_pstrb    (apb_pstrb),
            .apb_pprot    (apb_pprot_unused),
            .apb_prdata   (apb_prdata),
            .apb_pready   (apb_pready),
            .apb_pslverr  (apb_pslverr),
            .uart1_txd    (ae350_uart1_txd),
            .uart1_rxd    (usb_uart_rx),
            .uart2_txd    (ae350_uart2_txd),
            .uart2_rxd    (uart_rx_emg),
            .gpio_in      (ae350_gpio_in),
            .gpio_oe      (ae350_gpio_oe_unused),
            .gpio_out     (ae350_gpio_out)
        );
        assign sys_clk = ae350_apb_pclk;
    end else begin : g_no_ae350
`else
    begin : g_no_ae350
`endif
        assign sys_clk               = clk;
        assign pll_sys_lock          = 1'b1;
        assign ae350_bus_clk_unused  = clk;
        assign ae350_rstn_unused     = rst_n;
        assign apb_psel              = 1'b0;
        assign apb_penable           = 1'b0;
        assign apb_pwrite            = 1'b0;
        assign apb_paddr             = 32'd0;
        assign apb_pwdata            = 32'd0;
        assign apb_pstrb             = 4'd0;
        assign apb_pprot_unused      = 3'd0;
        assign ae350_uart1_txd       = 1'b1;
        assign ae350_uart2_txd       = 1'b1;
        assign ae350_gpio_oe_unused  = 32'd0;
        assign ae350_gpio_out        = 32'd0;
    end
endgenerate

assign usb_uart_tx = ae350_uart1_txd;

TMDS_PLL u_tmds_pll (
    .reset    (~rst_n),
    .clkin    (clk),
    .init_clk (clk),
    .clkout0  (serial_clk),
    .clkout1  (pixel_clk),
    .lock     (pll_hdmi_lock)
);

wire ddr_mem_clk;
wire ddr_pll_aux0;
wire ddr_pll_aux1;
wire ddr_pll_lock;
wire ddr_pll_stop;

Gowin_PLL u_ddr_pll (
    .clkin    (clk),
    .init_clk (clk),
    .enclk0   (1'b1),
    .enclk1   (1'b1),
    .enclk2   (ddr_pll_stop),
    .clkout0  (ddr_pll_aux0),
    .clkout1  (ddr_pll_aux1),
    .clkout2  (ddr_mem_clk), // 400 MHz -> DDR3MI memory_clk
    .lock     (ddr_pll_lock),
    .reset    (~rst_n)
);

wire sys_rst_n;
wire pixel_rst_n;

reset_sync u_rst_sys (
    .clk         (sys_clk),
    .rst_async_n (pll_sys_lock & rst_n),
    .rst_sync_n  (sys_rst_n)
);

reset_sync u_rst_pix (
    .clk         (pixel_clk),
    .rst_async_n (pll_hdmi_lock & rst_n),
    .rst_sync_n  (pixel_rst_n)
);

// ── Timebase & Mode Epoch ─────────────────────────────────────────────────────
localparam integer SAMPLE_FIFO_DEPTH = 4096;
localparam integer SAMPLE_FIFO_AW    = 12;
localparam integer FRAME_SAMPLES     = 2048;
localparam integer FRAME_AW          = 11;

wire mode_flush_pulse;
wire invalid_code_fault;
wire hs, vs, de;

reg [15:0] millis_divider;
reg [31:0] timestamp_ms;
reg [63:0] cycle_tick;
reg [31:0] mode_epoch;

always @(posedge sys_clk or negedge sys_rst_n) begin
    if (!sys_rst_n) begin
        millis_divider <= 16'd0;
        timestamp_ms   <= 32'd0;
        cycle_tick     <= 64'd0;
        mode_epoch     <= 32'd0;
    end else begin
        cycle_tick <= cycle_tick + 64'd1;
        if (millis_divider == 16'd49999) begin
            millis_divider <= 16'd0;
            timestamp_ms   <= timestamp_ms + 32'd1;
        end else begin
            millis_divider <= millis_divider + 16'd1;
        end
        if (mode_flush_pulse) begin
            mode_epoch <= mode_epoch + 32'd1;
        end
    end
end

// ── Sensor Ingress (UART, SPI, I2C on PMOD1 J24) ──────────────────────────────
wire [15:0] emg_sample_uart;
wire        emg_valid_uart;
wire [7:0]  tx_data_r;
wire        tx_valid_r;
wire        tx_ready_w;
wire        fabric_uart_tx;
wire        spi_protocol_error, uart_protocol_error;
wire [31:0] spi_accepted_count, spi_protocol_error_count;
wire [31:0] spi_eeg_accepted_count, spi_ecg_accepted_count, spi_eeg_error_count, spi_ecg_error_count;
wire [31:0] uart_accepted_count, uart_protocol_error_count, uart_checksum_error_count;
wire [31:0] uart_framing_error_count, uart_timeout_error_count;

uart_top #(
    .CLK_FRE   (50),
    .BAUD_RATE (115200)
) u_uart (
    .sys_clk              (sys_clk),
    .rst_n                (sys_rst_n),
    .uart_rx              (uart_rx_emg),
    .uart_tx              (fabric_uart_tx),
    .emg_sample           (emg_sample_uart),
    .emg_valid            (emg_valid_uart),
    .dbg_data             (tx_data_r),
    .dbg_valid            (tx_valid_r),
    .dbg_ready            (tx_ready_w),
    .protocol_error       (uart_protocol_error),
    .accepted_count       (uart_accepted_count),
    .protocol_error_count (uart_protocol_error_count),
    .checksum_error_count (uart_checksum_error_count),
    .framing_error_count  (uart_framing_error_count),
    .timeout_error_count  (uart_timeout_error_count)
);

// Mux PMOD1 J24 TX (B24): SYS_CTRL[5]=0 -> fabric telemetry, =1 -> AE350 UART2
assign uart_tx_debug = sw_uart_tx_sel ? ae350_uart2_txd : fabric_uart_tx;

wire [15:0] spi_sample_raw;
wire        spi_valid_raw;
wire [1:0]  spi_channel_raw;

spi_slave u_spi (
    .sys_clk              (sys_clk),
    .rst_n                (sys_rst_n),
    .spi_sck              (spi_sck),
    .spi_mosi             (spi_mosi),
    .spi_cs_n             (spi_cs_n),
    .rx_data              (spi_sample_raw),
    .rx_valid             (spi_valid_raw),
    .channel              (spi_channel_raw),
    .protocol_error       (spi_protocol_error),
    .accepted_count       (spi_accepted_count),
    .protocol_error_count (spi_protocol_error_count),
    .eeg_accepted_count   (spi_eeg_accepted_count),
    .ecg_accepted_count   (spi_ecg_accepted_count),
    .eeg_error_count      (spi_eeg_error_count),
    .ecg_error_count      (spi_ecg_error_count)
);

wire [7:0]  spo2_raw;
wire [7:0]  temp_raw;
wire        vitals_updated;
wire        spo2_valid_live, temp_valid_live, spo2_updated, temp_updated, vitals_input_invalid;
wire [31:0] spo2_timestamp_live, temp_timestamp_live;
wire [31:0] vitals_accepted_count, vitals_protocol_error_count;

i2c_slave #(.I2C_ADDR(7'h48)) u_i2c (
    .sys_clk              (sys_clk),
    .rst_n                (sys_rst_n),
    .scl                  (i2c_scl),
    .sda                  (i2c_sda),
    .spo2_raw             (spo2_raw),
    .temp_raw             (temp_raw),
    .data_updated         (vitals_updated),
    .spo2_valid           (spo2_valid_live),
    .temp_valid           (temp_valid_live),
    .spo2_updated         (spo2_updated),
    .temp_updated         (temp_updated),
    .spo2_timestamp       (spo2_timestamp_live),
    .temp_timestamp       (temp_timestamp_live),
    .input_invalid        (vitals_input_invalid),
    .accepted_count       (vitals_accepted_count),
    .protocol_error_count (vitals_protocol_error_count)
);

// ── Button Synchronization (S1=F15, S2=G15, S3=G16) & Replay Mode Selection ───
reg [1:0]  btn_sync;
reg [1:0]  btn2_sync;
reg [1:0]  btn3_sync;
reg [15:0] btn_cnt;
reg [15:0] btn2_cnt;
reg [15:0] btn3_cnt;
reg        btn_stable;
reg        btn_stable_d;
reg        btn2_stable;
reg        btn3_stable;

always @(posedge sys_clk or negedge sys_rst_n) begin
    if (!sys_rst_n) begin
        btn_sync     <= 2'b11;
        btn2_sync    <= 2'b11;
        btn3_sync    <= 2'b11;
        btn_cnt      <= 16'd0;
        btn2_cnt     <= 16'd0;
        btn3_cnt     <= 16'd0;
        btn_stable   <= 1'b1;
        btn_stable_d <= 1'b1;
        btn2_stable  <= 1'b1;
        btn3_stable  <= 1'b1;
    end else begin
        btn_sync     <= {btn_sync[0], case_next_n};
        btn2_sync    <= {btn2_sync[0], btn2_n};
        btn3_sync    <= {btn3_sync[0], btn3_n};
        btn_stable_d <= btn_stable;
        if (btn_sync[1] != btn_stable) begin
            if (btn_cnt == 16'hFFFF) begin
                btn_stable <= btn_sync[1];
                btn_cnt    <= 16'd0;
            end else begin
                btn_cnt <= btn_cnt + 16'd1;
            end
        end else begin
            btn_cnt <= 16'd0;
        end
        if (btn2_sync[1] != btn2_stable) begin
            if (btn2_cnt == 16'hFFFF) begin
                btn2_stable <= btn2_sync[1];
                btn2_cnt    <= 16'd0;
            end else begin
                btn2_cnt <= btn2_cnt + 16'd1;
            end
        end else begin
            btn2_cnt <= 16'd0;
        end
        if (btn3_sync[1] != btn3_stable) begin
            if (btn3_cnt == 16'hFFFF) begin
                btn3_stable <= btn3_sync[1];
                btn3_cnt    <= 16'd0;
            end else begin
                btn3_cnt <= btn3_cnt + 16'd1;
            end
        end else begin
            btn3_cnt <= 16'd0;
        end
    end
end

assign btn_pressed_status = {~btn3_stable, ~btn2_stable, ~btn_stable, 1'b0};

wire hw_replay_trigger = btn_stable_d && !btn_stable;

localparam integer N_REPLAY_CASES   = 3;
localparam integer REPLAY_ROM_DEPTH = N_REPLAY_CASES * FRAME_SAMPLES;
localparam integer REPLAY_ROM_AW    = 13;

reg [1:0] hw_replay_case;
always @(posedge sys_clk or negedge sys_rst_n) begin
    if (!sys_rst_n) begin
        hw_replay_case <= 2'd0;
    end else if (sw_soft_reset_pulse || sw_mode_override) begin
        hw_replay_case <= 2'd0;
    end else if (hw_replay_trigger) begin
        hw_replay_case <= (hw_replay_case == N_REPLAY_CASES[1:0]) ? 2'd0 : (hw_replay_case + 2'd1);
    end
end

wire [1:0] replay_case_next = sw_mode_override ? sw_replay_case : hw_replay_case;
reg  [1:0] replay_case;
reg        mode_replay;
// Register `(replay_case_next != replay_case)` directly into a parallel-replicated FF
// (`mode_case_changed_r`) on the exact same clock edge as `replay_case <= replay_case_next`,
// eliminating the post-FF 2-bit comparator + cross-SoC routing bottleneck on `apb_pclk`
// while remaining 100% cycle-for-cycle identical to `(replay_case != replay_case_prev)`.
(* syn_preserve = 1 *) reg mode_case_changed_r;
(* syn_preserve = 1 *) reg mode_case_changed_fifo_r;
(* syn_preserve = 1 *) reg mode_case_changed_ai_r;
always @(posedge sys_clk or negedge sys_rst_n) begin
    if (!sys_rst_n) begin
        replay_case              <= 2'd0;
        mode_replay              <= 1'b0;
        mode_case_changed_r      <= 1'b0;
        mode_case_changed_fifo_r <= 1'b0;
        mode_case_changed_ai_r   <= 1'b0;
    end else begin
        replay_case              <= replay_case_next;
        mode_replay              <= (replay_case_next != 2'd0);
        mode_case_changed_r      <= (replay_case_next != replay_case);
        mode_case_changed_fifo_r <= (replay_case_next != replay_case);
        mode_case_changed_ai_r   <= (replay_case_next != replay_case);
    end
end

assign mode_flush_pulse     = mode_case_changed_r      || sw_soft_reset_pulse;
wire   mode_flush_fifo_w    = mode_case_changed_fifo_r || sw_soft_reset_pulse;
wire   mode_flush_ai_w      = mode_case_changed_ai_r   || sw_soft_reset_pulse;
wire [1:0] rep_win          = mode_replay ? (replay_case - 2'd1) : 2'd0;

// ── Per-Channel Frame Sample Queues & Replay ROMs ─────────────────────────────
wire [15:0] eeg_sample, ecg_sample, emg_sample;
wire        eeg_ready_core, ecg_ready_core, emg_ready_core;
wire        eeg_data_valid, ecg_data_valid, emg_data_valid;
wire        eeg_frame_ready, ecg_frame_ready, emg_frame_ready;
wire        eeg_reserve, ecg_reserve, emg_reserve;
wire        eeg_reserved, ecg_reserved, emg_reserved;
wire        eeg_discontinuity, ecg_discontinuity, emg_discontinuity;
wire [12:0] eeg_occupancy, ecg_occupancy, emg_occupancy;
wire [31:0] eeg_frame_id, ecg_frame_id, emg_frame_id;
wire [31:0] eeg_epoch, ecg_epoch, emg_epoch;
wire [31:0] eeg_frame_timestamp, ecg_frame_timestamp, emg_frame_timestamp;
wire [31:0] eeg_accepted_count, ecg_accepted_count, emg_accepted_count;
wire [31:0] eeg_drop_count, ecg_drop_count, emg_drop_count;
wire [31:0] eeg_flush_count, ecg_flush_count, emg_flush_count;
wire [31:0] eeg_high_water, ecg_high_water, emg_high_water;
wire [31:0] eeg_flushed_samples, ecg_flushed_samples, emg_flushed_samples;

wire eeg_fifo_full = (eeg_occupancy == 13'd4096);
wire ecg_fifo_full = (ecg_occupancy == 13'd4096);
wire emg_fifo_full = (emg_occupancy == 13'd4096);

wire [15:0] rep_eeg_data, rep_ecg_data, rep_emg_data;
wire [15:0] rep_eeg_sample, rep_ecg_sample, rep_emg_sample;
wire [FRAME_AW-1:0] rep_addr, rep_ecg_addr, rep_emg_addr;
wire        rep_eeg_we, rep_ecg_we, rep_emg_we;
wire [REPLAY_ROM_AW-1:0] rep_rom_addr     = {rep_win, rep_addr};
wire [REPLAY_ROM_AW-1:0] rep_ecg_rom_addr = {rep_win, rep_ecg_addr};
wire [REPLAY_ROM_AW-1:0] rep_emg_rom_addr = {rep_win, rep_emg_addr};

generate
    if (REPLAY_FAST != 0) begin : g_fast_replay
        localparam [1:0] R_IDLE = 2'd0, R_ADDR = 2'd1, R_WRITE = 2'd2;
        reg [1:0] state;
        reg [FRAME_AW-1:0] address;
        reg write_pulse;
        wire ready_all = !eeg_fifo_full && !ecg_fifo_full && !emg_fifo_full;
        assign rep_addr       = address;
        assign rep_ecg_addr   = address;
        assign rep_emg_addr   = address;
        assign rep_eeg_we     = write_pulse;
        assign rep_ecg_we     = write_pulse;
        assign rep_emg_we     = write_pulse;
        assign rep_eeg_sample = rep_eeg_data;
        assign rep_ecg_sample = rep_ecg_data;
        assign rep_emg_sample = rep_emg_data;
        always @(posedge sys_clk or negedge sys_rst_n) begin
            if (!sys_rst_n) begin
                state       <= R_IDLE;
                address     <= {FRAME_AW{1'b0}};
                write_pulse <= 1'b0;
            end else begin
                write_pulse <= 1'b0;
                if (mode_flush_pulse) begin
                    state   <= R_IDLE;
                    address <= {FRAME_AW{1'b0}};
                end else begin
                    case (state)
                        R_IDLE: begin
                            address <= {FRAME_AW{1'b0}};
                            if (mode_replay) state <= R_ADDR;
                        end
                        R_ADDR: state <= mode_replay ? R_WRITE : R_IDLE;
                        R_WRITE: begin
                            if (!mode_replay) state <= R_IDLE;
                            else if (ready_all) begin
                                write_pulse <= 1'b1;
                                address     <= address + {{(FRAME_AW-1){1'b0}}, 1'b1};
                                state       <= R_ADDR;
                            end
                        end
                        default: state <= R_IDLE;
                    endcase
                end
            end
        end
    end else begin : g_paced_replay
        replay_sample_source #(.SAMPLE_HZ(REPLAY_EEG_HZ)) u_eeg (
            .clk(sys_clk), .rst_n(sys_rst_n), .enable(mode_replay), .flush(mode_flush_pulse),
            .rom_data(rep_eeg_data), .rom_addr(rep_addr),
            .sample_data(rep_eeg_sample), .sample_valid(rep_eeg_we)
        );
        replay_sample_source #(.SAMPLE_HZ(REPLAY_ECG_HZ)) u_ecg (
            .clk(sys_clk), .rst_n(sys_rst_n), .enable(mode_replay), .flush(mode_flush_pulse),
            .rom_data(rep_ecg_data), .rom_addr(rep_ecg_addr),
            .sample_data(rep_ecg_sample), .sample_valid(rep_ecg_we)
        );
        replay_sample_source #(.SAMPLE_HZ(REPLAY_EMG_HZ)) u_emg (
            .clk(sys_clk), .rst_n(sys_rst_n), .enable(mode_replay), .flush(mode_flush_pulse),
            .rom_data(rep_emg_data), .rom_addr(rep_emg_addr),
            .sample_data(rep_emg_sample), .sample_valid(rep_emg_we)
        );
    end
endgenerate

reg        vitals_updated_rep;
reg        replay_mode_previous;
reg [9:0]  replay_vital_ms;
reg [31:0] replay_vitals_timestamp;
wire [31:0] replay_observation_time = timestamp_ms +
    ((millis_divider == 16'd49999) ? 32'd1 : 32'd0);

always @(posedge sys_clk or negedge sys_rst_n) begin
    if (!sys_rst_n) begin
        vitals_updated_rep      <= 1'b0;
        replay_mode_previous    <= 1'b0;
        replay_vital_ms         <= 10'd0;
        replay_vitals_timestamp <= 32'd0;
    end else begin
        vitals_updated_rep   <= 1'b0;
        replay_mode_previous <= mode_replay;
        if (mode_flush_pulse || !mode_replay) replay_vital_ms <= 10'd0;
        if (mode_replay && (!replay_mode_previous || mode_flush_pulse)) begin
            vitals_updated_rep      <= 1'b1;
            replay_vital_ms         <= 10'd0;
            replay_vitals_timestamp <= replay_observation_time;
        end else if (mode_replay && (millis_divider == 16'd49999)) begin
            if (replay_vital_ms == 10'd999) begin
                replay_vital_ms         <= 10'd0;
                vitals_updated_rep      <= 1'b1;
                replay_vitals_timestamp <= replay_observation_time;
            end else begin
                replay_vital_ms <= replay_vital_ms + 10'd1;
            end
        end
    end
end

// Power-gate all 24 pROM BSRAMs across `u_rom_{eeg,ecg,emg}` (`CE` asserts only
// on initial prime after flush/enable or immediately after each paced sample read).
reg replay_rom_prime;
always @(posedge sys_clk or negedge sys_rst_n) begin
    if (!sys_rst_n) replay_rom_prime <= 1'b1;
    else            replay_rom_prime <= mode_flush_pulse || !mode_replay;
end
wire rom_eeg_en = (REPLAY_FAST != 0) ? mode_replay : (mode_replay && (replay_rom_prime || rep_eeg_we));
wire rom_ecg_en = (REPLAY_FAST != 0) ? mode_replay : (mode_replay && (replay_rom_prime || rep_ecg_we));
wire rom_emg_en = (REPLAY_FAST != 0) ? mode_replay : (mode_replay && (replay_rom_prime || rep_emg_we));

replay_rom #(.INIT_FILE("../roms/replay_eeg.hex"), .AW(REPLAY_ROM_AW), .DEPTH(REPLAY_ROM_DEPTH)) u_rom_eeg (
    .clk(sys_clk), .en(rom_eeg_en), .addr(rep_rom_addr), .dout(rep_eeg_data)
);
replay_rom #(.INIT_FILE("../roms/replay_ecg.hex"), .AW(REPLAY_ROM_AW), .DEPTH(REPLAY_ROM_DEPTH)) u_rom_ecg (
    .clk(sys_clk), .en(rom_ecg_en), .addr(rep_ecg_rom_addr), .dout(rep_ecg_data)
);
replay_rom #(.INIT_FILE("../roms/replay_emg.hex"), .AW(REPLAY_ROM_AW), .DEPTH(REPLAY_ROM_DEPTH)) u_rom_emg (
    .clk(sys_clk), .en(rom_emg_en), .addr(rep_emg_rom_addr), .dout(rep_emg_data)
);

wire eeg_wr_sensor = spi_valid_raw && (spi_channel_raw == 2'd0);
wire ecg_wr_sensor = spi_valid_raw && (spi_channel_raw == 2'd1);
wire emg_wr_sensor = emg_valid_uart;

wire        eeg_wr_req  = mode_replay ? rep_eeg_we : eeg_wr_sensor;
wire        ecg_wr_req  = mode_replay ? rep_ecg_we : ecg_wr_sensor;
wire        emg_wr_req  = mode_replay ? rep_emg_we : emg_wr_sensor;
wire        eeg_wr_en, ecg_wr_en, emg_wr_en;
wire [15:0] eeg_wr_data = mode_replay ? rep_eeg_sample : spi_sample_raw;
wire [15:0] ecg_wr_data = mode_replay ? rep_ecg_sample : spi_sample_raw;
wire [15:0] emg_wr_data = mode_replay ? rep_emg_sample : emg_sample_uart;
wire        eeg_overflow_r, ecg_overflow_r, emg_overflow_r;
wire        sensor_overflow_error = eeg_overflow_r | ecg_overflow_r | emg_overflow_r;

reg [7:0] rep_spo2, rep_temp;
always @(*) begin
    case (replay_case)
        2'd1:    begin rep_spo2 = 8'd98; rep_temp = 8'd72; end
        2'd2:    begin rep_spo2 = 8'd92; rep_temp = 8'd72; end
        2'd3:    begin rep_spo2 = 8'd88; rep_temp = 8'd80; end
        default: begin rep_spo2 = 8'd98; rep_temp = 8'd72; end
    endcase
end

wire [7:0] spo2_disp      = mode_replay ? rep_spo2 : spo2_raw;
wire [7:0] temp_disp      = mode_replay ? rep_temp : temp_raw;
wire       vitals_upd_mux = mode_replay ? vitals_updated_rep : vitals_updated;

frame_sample_queue #(.DEPTH(SAMPLE_FIFO_DEPTH), .AW(SAMPLE_FIFO_AW)) u_fifo_eeg (
    .clk(sys_clk), .rst_n(sys_rst_n), .flush(mode_flush_fifo_w),
    .sample_in(eeg_wr_data), .sample_valid(eeg_wr_req),
    .acquisition_timestamp(timestamp_ms), .reserve(eeg_reserve), .ready(eeg_ready_core),
    .data(eeg_sample), .valid(eeg_data_valid), .frame_ready(eeg_frame_ready),
    .frame_id(eeg_frame_id), .epoch(eeg_epoch), .frame_timestamp(eeg_frame_timestamp),
    .reserved(eeg_reserved), .discontinuity(eeg_discontinuity),
    .queue_accept(eeg_wr_en), .overflow_error(eeg_overflow_r),
    .occupancy(eeg_occupancy), .accepted_count(eeg_accepted_count),
    .drop_count(eeg_drop_count), .flush_count(eeg_flush_count),
    .high_water(eeg_high_water), .flushed_samples(eeg_flushed_samples)
);

frame_sample_queue #(.DEPTH(SAMPLE_FIFO_DEPTH), .AW(SAMPLE_FIFO_AW)) u_fifo_ecg (
    .clk(sys_clk), .rst_n(sys_rst_n), .flush(mode_flush_fifo_w),
    .sample_in(ecg_wr_data), .sample_valid(ecg_wr_req),
    .acquisition_timestamp(timestamp_ms), .reserve(ecg_reserve), .ready(ecg_ready_core),
    .data(ecg_sample), .valid(ecg_data_valid), .frame_ready(ecg_frame_ready),
    .frame_id(ecg_frame_id), .epoch(ecg_epoch), .frame_timestamp(ecg_frame_timestamp),
    .reserved(ecg_reserved), .discontinuity(ecg_discontinuity),
    .queue_accept(ecg_wr_en), .overflow_error(ecg_overflow_r),
    .occupancy(ecg_occupancy), .accepted_count(ecg_accepted_count),
    .drop_count(ecg_drop_count), .flush_count(ecg_flush_count),
    .high_water(ecg_high_water), .flushed_samples(ecg_flushed_samples)
);

frame_sample_queue #(.DEPTH(SAMPLE_FIFO_DEPTH), .AW(SAMPLE_FIFO_AW)) u_fifo_emg (
    .clk(sys_clk), .rst_n(sys_rst_n), .flush(mode_flush_fifo_w),
    .sample_in(emg_wr_data), .sample_valid(emg_wr_req),
    .acquisition_timestamp(timestamp_ms), .reserve(emg_reserve), .ready(emg_ready_core),
    .data(emg_sample), .valid(emg_data_valid), .frame_ready(emg_frame_ready),
    .frame_id(emg_frame_id), .epoch(emg_epoch), .frame_timestamp(emg_frame_timestamp),
    .reserved(emg_reserved), .discontinuity(emg_discontinuity),
    .queue_accept(emg_wr_en), .overflow_error(emg_overflow_r),
    .occupancy(emg_occupancy), .accepted_count(emg_accepted_count),
    .drop_count(emg_drop_count), .flush_count(emg_flush_count),
    .high_water(emg_high_water), .flushed_samples(emg_flushed_samples)
);

// ── 80 KB BMEDWGT1 v5 Boot ROM -> DDR3 Loader & 32-Bit DDR3 Interface ────────
wire        ddr_clk_out;
wire        ddr_rst_native;
wire        ddr_ui_rst_n;
wire        ddr_calib_sys;
wire        ddr_bridge_busy, ddr_bridge_error;
wire        ddr_init_calib_complete;
wire        ddr_cmd_ready;
wire [2:0]  ddr_cmd_native;
wire        ddr_cmd_en_native;
wire [28:0] ddr_addr_native;
wire        ddr_wr_data_rdy;
wire [255:0] ddr_wr_data_native;
wire        ddr_wr_data_en_native;
wire        ddr_wr_data_end_native;
wire [31:0] ddr_wr_data_mask_native;
wire [255:0] ddr_rd_data;
wire        ddr_rd_data_valid;
wire        ddr_rd_data_end;
wire        ddr_sr_ack_unused;
wire        ddr_ref_ack_unused;

wire [2:0]   ddr_cmd_ai;
wire         ddr_cmd_en_ai;
wire [28:0]  ddr_addr_ai;
wire [2:0]   ddr_cmd_boot;
wire         ddr_cmd_en_boot;
wire [28:0]  ddr_addr_boot;
wire [255:0] ddr_wr_data_boot;
wire         ddr_wr_data_en_boot;
wire         ddr_wr_data_end_boot;
wire [31:0]  ddr_wr_data_mask_boot;

localparam [1:0]
    BOOT_RESET        = 2'd0,
    BOOT_LOAD_WEIGHTS = 2'd1,
    BOOT_WAIT_CALIB   = 2'd2,
    BOOT_RUN          = 2'd3;

localparam integer WEIGHT_IMAGE_BYTES = 81920;
localparam integer WEIGHT_IMAGE_AW    = 17;
localparam [WEIGHT_IMAGE_AW-1:0] WEIGHT_IMAGE_LAST = 17'd81919;

(* syn_maxfan = 16 *) reg [1:0] boot_state;
reg       weight_boot_start_r;
reg       weight_boot_started;
reg       weight_flash_valid_r;
reg       weight_flash_pending;
reg       weight_load_done_r;
reg       weight_load_error_r;
reg [WEIGHT_IMAGE_AW-1:0] weight_flash_addr;

wire [7:0] weight_flash_data;
wire       weight_flash_ready;
wire       weight_boot_busy;
wire       weight_boot_done;
wire       weight_boot_error;
wire       weight_boot_crc_error;

wire weight_load_done  = weight_load_done_r;
wire weight_load_error = weight_load_error_r;

reg [25:0] dbg_hb_cnt;
always @(posedge sys_clk or negedge sys_rst_n) begin
    if (!sys_rst_n)              dbg_hb_cnt <= 26'd0;
    else if (!sw_led_override)   dbg_hb_cnt <= dbg_hb_cnt + 26'd1;
end

wire boot_run_enable    = (boot_state == BOOT_RUN) && weight_load_done_r && !weight_load_error_r;
wire run_enable_eff     = boot_run_enable;
wire shared_ai_rst_n_r  = sys_rst_n;
wire ddr_boot_owns_port = !boot_run_enable;

reg [31:0] boot_watchdog;
wire boot_deadline = (boot_watchdog >= BOOT_TIMEOUT_CYCLES[31:0]);
always @(posedge sys_clk or negedge sys_rst_n) begin
    if (!sys_rst_n) boot_watchdog <= 32'd0;
    else if (!boot_run_enable && !weight_load_error_r && !boot_deadline)
        boot_watchdog <= boot_watchdog + 32'd1;
end

weight_image_rom #(
    .INIT_FILE ("../roms/biomed_weights.hex"),
    .AW        (WEIGHT_IMAGE_AW),
    .DEPTH     (WEIGHT_IMAGE_BYTES)
) u_weight_image_rom (
    .clk  (sys_clk),
    .en   (!boot_run_enable && !weight_load_error_r),
    .addr (weight_flash_addr),
    .dout (weight_flash_data)
);

wire        weight_header_valid_unused;
wire        weight_entry_valid_unused;
wire [15:0] weight_entries_loaded_unused;
wire [15:0] weight_entry_count_unused;
wire [31:0] weight_image_len_unused;
wire [15:0] weight_entry_kind_unused;
wire [31:0] weight_entry_flash_offset_unused;
wire [28:0] weight_entry_ddr_addr_unused;
wire [31:0] weight_entry_size_unused;
wire [31:0] weight_entry_crc32_unused;
wire [31:0] weight_current_flash_offset_unused;
wire [28:0] weight_current_ddr_addr_unused;
wire [31:0] weight_current_size_unused;

wire [31:0] boot_eeg_model_crc, boot_ecg_model_crc, boot_emg_model_crc;
wire        boot_model_crc_valid;
(* syn_preserve = 1 *) (* syn_maxfan = 12 *) reg boot_model_crc_valid_r;

always @(posedge sys_clk or negedge sys_rst_n) begin
    if (!sys_rst_n) boot_model_crc_valid_r <= 1'b0;
    else            boot_model_crc_valid_r <= boot_model_crc_valid;
end

weight_boot_loader #(
    .MAX_ENTRIES          (8),
    .EXPECTED_VERSION     (5),
    .CNN_TILE_BYTES       (26624),
    .ROM_DEPTH            (WEIGHT_IMAGE_BYTES),
    .REQUIRE_THREE_MODELS (1)
) u_weight_boot_loader (
    .sys_clk                   (sys_clk),
    .rst_n                     (sys_rst_n),
    .start                     (weight_boot_start_r),
    .busy                      (weight_boot_busy),
    .done                      (weight_boot_done),
    .error                     (weight_boot_error),
    .crc_error                 (weight_boot_crc_error),
    .flash_data                (weight_flash_data),
    .flash_valid               (weight_flash_valid_r),
    .flash_ready               (weight_flash_ready),
    .header_valid              (weight_header_valid_unused),
    .entry_valid               (weight_entry_valid_unused),
    .entries_loaded            (weight_entries_loaded_unused),
    .entry_count_out           (weight_entry_count_unused),
    .image_len_out             (weight_image_len_unused),
    .entry_kind_out            (weight_entry_kind_unused),
    .entry_flash_offset_out    (weight_entry_flash_offset_unused),
    .entry_ddr_addr_out        (weight_entry_ddr_addr_unused),
    .entry_size_out            (weight_entry_size_unused),
    .entry_crc32_out           (weight_entry_crc32_unused),
    .current_entry_flash_offset(weight_current_flash_offset_unused),
    .current_entry_ddr_addr    (weight_current_ddr_addr_unused),
    .current_entry_size        (weight_current_size_unused),
    .ddr_cmd_ready             (ddr_cmd_ready && ddr_boot_owns_port),
    .ddr_cmd                   (ddr_cmd_boot),
    .ddr_cmd_en                (ddr_cmd_en_boot),
    .ddr_addr                  (ddr_addr_boot),
    .ddr_wr_data_rdy           (ddr_wr_data_rdy && ddr_boot_owns_port),
    .ddr_wr_data               (ddr_wr_data_boot),
    .ddr_wr_data_en            (ddr_wr_data_en_boot),
    .ddr_wr_data_end           (ddr_wr_data_end_boot),
    .ddr_wr_data_mask          (ddr_wr_data_mask_boot),
    .ddr_rd_data               (ddr_rd_data),
    .ddr_rd_data_valid         (ddr_rd_data_valid && ddr_boot_owns_port),
    .ddr_rd_data_end           (ddr_rd_data_end),
    .eeg_model_crc             (boot_eeg_model_crc),
    .ecg_model_crc             (boot_ecg_model_crc),
    .emg_model_crc             (boot_emg_model_crc),
    .model_crc_valid           (boot_model_crc_valid)
);

always @(posedge sys_clk or negedge sys_rst_n) begin
    if (!sys_rst_n) begin
        boot_state           <= BOOT_RESET;
        weight_boot_start_r  <= 1'b0;
        weight_boot_started  <= 1'b0;
        weight_flash_valid_r <= 1'b0;
        weight_flash_pending <= 1'b0;
        weight_load_done_r   <= 1'b0;
        weight_load_error_r  <= 1'b0;
        weight_flash_addr    <= {WEIGHT_IMAGE_AW{1'b0}};
    end else begin
        weight_boot_start_r <= 1'b0;

        case (boot_state)
            BOOT_RESET: begin
                weight_boot_started  <= 1'b0;
                weight_flash_valid_r <= 1'b0;
                weight_flash_pending <= 1'b0;
                weight_load_done_r   <= 1'b0;
                weight_load_error_r  <= 1'b0;
                weight_flash_addr    <= {WEIGHT_IMAGE_AW{1'b0}};
                boot_state           <= BOOT_LOAD_WEIGHTS;
            end

            BOOT_LOAD_WEIGHTS: begin
                if (ddr_calib_sys) begin
                    if (!weight_boot_started) begin
                        weight_boot_started  <= 1'b1;
                        weight_boot_start_r  <= 1'b1;
                        weight_flash_addr    <= {WEIGHT_IMAGE_AW{1'b0}};
                        weight_flash_pending <= 1'b1;
                        weight_flash_valid_r <= 1'b0;
                    end else if (weight_flash_pending) begin
                        weight_flash_pending <= 1'b0;
                        weight_flash_valid_r <= 1'b1;
                    end else if (weight_flash_valid_r && weight_flash_ready) begin
                        if (weight_flash_addr == WEIGHT_IMAGE_LAST) begin
                            weight_flash_valid_r <= 1'b0;
                        end else begin
                            weight_flash_addr    <= weight_flash_addr + {{(WEIGHT_IMAGE_AW-1){1'b0}}, 1'b1};
                            weight_flash_valid_r <= 1'b0;
                            weight_flash_pending <= 1'b1;
                        end
                    end
                end

                if (weight_boot_done) begin
                    weight_load_done_r   <= 1'b1;
                    weight_flash_valid_r <= 1'b0;
                    weight_flash_pending <= 1'b0;
                    boot_state           <= BOOT_WAIT_CALIB;
                end else if (weight_boot_error) begin
                    weight_load_error_r  <= 1'b1;
                    weight_flash_valid_r <= 1'b0;
                    weight_flash_pending <= 1'b0;
                    boot_state           <= BOOT_WAIT_CALIB;
                end
            end

            BOOT_WAIT_CALIB: begin
                if (ddr_calib_sys && weight_load_done_r && !weight_load_error_r && !ddr_bridge_busy)
                    boot_state <= BOOT_RUN;
            end

            BOOT_RUN: begin
                if (!ddr_calib_sys || ddr_bridge_error) begin
                    weight_load_done_r  <= 1'b0;
                    weight_load_error_r <= 1'b1;
                    boot_state          <= BOOT_WAIT_CALIB;
                end
            end

            default: boot_state <= BOOT_RESET;
        endcase

        if (boot_deadline || ddr_bridge_error) begin
            weight_load_error_r  <= 1'b1;
            weight_load_done_r   <= 1'b0;
            weight_flash_valid_r <= 1'b0;
            weight_flash_pending <= 1'b0;
            boot_state           <= BOOT_WAIT_CALIB;
        end
    end
end

assign ddr_cmd_native          = ddr_boot_owns_port ? ddr_cmd_boot          : ddr_cmd_ai;
assign ddr_cmd_en_native       = ddr_boot_owns_port ? ddr_cmd_en_boot       : ddr_cmd_en_ai;
assign ddr_addr_native         = ddr_boot_owns_port ? ddr_addr_boot         : ddr_addr_ai;
assign ddr_wr_data_native      = ddr_boot_owns_port ? ddr_wr_data_boot      : 256'd0;
assign ddr_wr_data_en_native   = ddr_boot_owns_port ? ddr_wr_data_en_boot   : 1'b0;
assign ddr_wr_data_end_native  = ddr_boot_owns_port ? ddr_wr_data_end_boot  : 1'b0;
assign ddr_wr_data_mask_native = ddr_boot_owns_port ? ddr_wr_data_mask_boot : 32'hffff_ffff;

wire [2:0]   ui_cmd;
wire         ui_cmd_en, ui_cmd_ready, ui_wr_data_rdy;
wire [28:0]  ui_addr;
wire [255:0] ui_wr_data, ui_rd_data;
wire [31:0]  ui_wr_mask;
wire         ui_wr_en, ui_wr_end, ui_rd_valid, ui_rd_end;

reset_sync u_rst_ddr_ui (
    .clk         (ddr_clk_out),
    .rst_async_n (sys_rst_n && !ddr_rst_native),
    .rst_sync_n  (ddr_ui_rst_n)
);

ddr_native_cdc_adapter #(
    .NATIVE_ADDR_UNIT_BYTES (DDR_NATIVE_ADDR_UNIT_BYTES),
    .SIMULATION_ONLY        (DDR_SIMULATION_ONLY)
) u_ddr_bridge (
    .sys_clk            (sys_clk),
    .rst_n              (sys_rst_n),
    .ui_clk             (ddr_clk_out),
    .ui_rst_n           (ddr_ui_rst_n),
    .ui_calib_complete  (ddr_init_calib_complete),
    .calib_complete_sys (ddr_calib_sys),
    .busy               (ddr_bridge_busy),
    .error              (ddr_bridge_error),
    .s_cmd              (ddr_cmd_native),
    .s_cmd_en           (ddr_cmd_en_native),
    .s_addr             (ddr_addr_native),
    .s_wr_data          (ddr_wr_data_native),
    .s_wr_data_en       (ddr_wr_data_en_native),
    .s_wr_data_end      (ddr_wr_data_end_native),
    .s_wr_data_mask     (ddr_wr_data_mask_native),
    .s_cmd_ready        (ddr_cmd_ready),
    .s_wr_data_rdy      (ddr_wr_data_rdy),
    .s_rd_data          (ddr_rd_data),
    .s_rd_data_valid    (ddr_rd_data_valid),
    .s_rd_data_end      (ddr_rd_data_end),
    .m_cmd              (ui_cmd),
    .m_cmd_en           (ui_cmd_en),
    .m_addr             (ui_addr),
    .m_wr_data          (ui_wr_data),
    .m_wr_data_en       (ui_wr_en),
    .m_wr_data_end      (ui_wr_end),
    .m_wr_data_mask     (ui_wr_mask),
    .m_cmd_ready        (ui_cmd_ready),
    .m_wr_data_rdy      (ui_wr_data_rdy),
    .m_rd_data          (ui_rd_data),
    .m_rd_data_valid    (ui_rd_valid),
    .m_rd_data_end      (ui_rd_end)
);

`ifdef USE_GOWIN_IP_STUBS
DDR3MI u_ddr3 (
`else
DDR3_Memory_Interface_Top u_ddr3 (
`endif
    .clk                 (sys_clk),
    .pll_stop            (ddr_pll_stop),
    .memory_clk          (ddr_mem_clk),
    .pll_lock            (ddr_pll_lock),
    .rst_n               (sys_rst_n),
    .clk_out             (ddr_clk_out),
    .ddr_rst             (ddr_rst_native),
    .init_calib_complete (ddr_init_calib_complete),
    .cmd_ready           (ui_cmd_ready),
    .cmd                 (ui_cmd),
    .cmd_en              (ui_cmd_en),
    .addr                (ui_addr),
    .wr_data_rdy         (ui_wr_data_rdy),
    .wr_data             (ui_wr_data),
    .wr_data_en          (ui_wr_en),
    .wr_data_end         (ui_wr_end),
    .wr_data_mask        (ui_wr_mask),
    .rd_data             (ui_rd_data),
    .rd_data_valid       (ui_rd_valid),
    .rd_data_end         (ui_rd_end),
    .sr_req              (1'b0),
    .ref_req             (1'b0),
    .sr_ack              (ddr_sr_ack_unused),
    .ref_ack             (ddr_ref_ack_unused),
    .burst               (1'b1),
    .O_ddr_addr          (ddr_addr),
    .O_ddr_ba            (ddr_bank),
    .O_ddr_cs_n          (ddr_cs),
    .O_ddr_ras_n         (ddr_ras),
    .O_ddr_cas_n         (ddr_cas),
    .O_ddr_we_n          (ddr_we),
    .O_ddr_clk           (ddr_ck),
    .O_ddr_clk_n         (ddr_ck_n),
    .O_ddr_cke           (ddr_cke),
    .O_ddr_odt           (ddr_odt),
    .O_ddr_reset_n       (ddr_reset_n),
    .O_ddr_dqm           (ddr_dm),
    .IO_ddr_dq           (ddr_dq),
    .IO_ddr_dqs          (ddr_dqs),
    .IO_ddr_dqs_n        (ddr_dqs_n)
);

// ── Shared STFT + TinyCNN-v2 Accelerator Core & APB3 CSR Slave ────────────────
wire [5:0]  hamming_addr;
wire [7:0]  hamming_data;
wire [4:0]  twiddle_addr;
wire [31:0] twiddle_data;

gowin_bsram_hamming u_hamming_rom (
    .clk  (sys_clk),
    .addr (hamming_addr),
    .dout (hamming_data)
);

gowin_bsram_twiddle u_twiddle_rom (
    .clk  (sys_clk),
    .addr (twiddle_addr),
    .dout (twiddle_data)
);

wire [1:0]  active_channel;
wire        ai_busy;
wire        weights_ready;
wire        weight_prefetch_error;
wire        cnn_timeout_error;
wire        cnn_invalid_class_error;
wire        model_integrity_error;
wire [1:0]  final_class;
wire [4:0]  triggered_sensors;
wire [1:0]  confidence;
wire        decision_update;
wire [2:0]  eeg_class_core, ecg_class_core, emg_class_core;
wire        result_valid;
wire [1:0]  result_channel;
wire [31:0] result_frame_id, result_epoch, result_timestamp, result_model_id;
wire        eeg_class_valid_core, ecg_class_valid_core, emg_class_valid_core;
wire        decision_valid;
wire [4:0]  source_valid, source_stale, source_error;
wire [2:0]  warmup_count;
wire [47:0] cnn_logits_core;
wire signed [7:0] cnn_max_score_core;
wire [19:0] cnn_cycles_core;

wire [33:0] total_flushed_wide    = {2'd0, eeg_flushed_samples} + {2'd0, ecg_flushed_samples} + {2'd0, emg_flushed_samples};
wire [31:0] total_flushed_samples = (|total_flushed_wide[33:32]) ? 32'hffffffff : total_flushed_wide[31:0];

// Pack Queue & Protocol Error CSR words matching firmware/ae350/apb_regs.h
function [11:0] sat12_13;
    input [12:0] v;
    begin sat12_13 = v[12] ? 12'hFFF : v[11:0]; end
endfunction

function [11:0] sat12_32;
    input [31:0] v;
    begin sat12_32 = (|v[31:12]) ? 12'hFFF : v[11:0]; end
endfunction

function [4:0] sat5_32;
    input [31:0] v;
    begin sat5_32 = (|v[31:5]) ? 5'h1F : v[4:0]; end
endfunction

function [7:0] sat8_32;
    input [31:0] v;
    begin sat8_32 = (|v[31:8]) ? 8'hFF : v[7:0]; end
endfunction

wire [31:0] csr_eeg_qstat = {sat5_32(eeg_drop_count), eeg_discontinuity, eeg_overflow_r, eeg_frame_ready, sat12_32(eeg_high_water), sat12_13(eeg_occupancy)};
wire [31:0] csr_ecg_qstat = {sat5_32(ecg_drop_count), ecg_discontinuity, ecg_overflow_r, ecg_frame_ready, sat12_32(ecg_high_water), sat12_13(ecg_occupancy)};
wire [31:0] csr_emg_qstat = {sat5_32(emg_drop_count), emg_discontinuity, emg_overflow_r, emg_frame_ready, sat12_32(emg_high_water), sat12_13(emg_occupancy)};
wire [31:0] csr_proto_err = {sat8_32(total_flushed_samples), sat8_32(vitals_protocol_error_count), sat8_32(uart_protocol_error_count), sat8_32(spi_protocol_error_count)};

(* syn_keep = 1 *) wire ai_error_any = weight_load_error | weight_prefetch_error |
    cnn_timeout_error | cnn_invalid_class_error | model_integrity_error |
    sensor_overflow_error | ddr_bridge_error | vitals_input_invalid | invalid_code_fault;

biomed_ai_subsystem #(
    .EXTENDED_CONTRACT (1'b1),
    .ENABLE_APB        (1)
) u_shared_ai (
    .sys_clk                 (sys_clk),
    .rst_n                   (shared_ai_rst_n_r),
    .eeg_sample              (eeg_sample),
    .eeg_valid               (eeg_data_valid),
    .eeg_frame_ready         (eeg_frame_ready),
    .eeg_ready               (eeg_ready_core),
    .ecg_sample              (ecg_sample),
    .ecg_valid               (ecg_data_valid),
    .ecg_frame_ready         (ecg_frame_ready),
    .ecg_ready               (ecg_ready_core),
    .emg_sample              (emg_sample),
    .emg_valid               (emg_data_valid),
    .emg_frame_ready         (emg_frame_ready),
    .emg_ready               (emg_ready_core),
    .spo2_raw                (spo2_disp),
    .temp_raw                (temp_disp),
    .vitals_updated          (vitals_upd_mux),
    .ddr_calib_ok            (boot_run_enable && !ddr_bridge_error),
    .hamming_rom_addr        (hamming_addr),
    .hamming_rom_data        (hamming_data),
    .twiddle_rom_addr        (twiddle_addr),
    .twiddle_rom_data        (twiddle_data),
    .ddr_cmd_ready           (ddr_cmd_ready && !ddr_boot_owns_port),
    .ddr_cmd                 (ddr_cmd_ai),
    .ddr_cmd_en              (ddr_cmd_en_ai),
    .ddr_addr                (ddr_addr_ai),
    .ddr_rd_data             (ddr_rd_data),
    .ddr_rd_data_valid       (ddr_rd_data_valid && !ddr_boot_owns_port),
    .ddr_rd_data_end         (ddr_rd_data_end),
    .active_channel          (active_channel),
    .ai_busy                 (ai_busy),
    .weights_ready           (weights_ready),
    .weight_prefetch_error   (weight_prefetch_error),
    .cnn_timeout_error       (cnn_timeout_error),
    .cnn_invalid_class_error (cnn_invalid_class_error),
    .final_class             (final_class),
    .triggered_sensors       (triggered_sensors),
    .confidence              (confidence),
    .eeg_class_out           (eeg_class_core),
    .ecg_class_out           (ecg_class_core),
    .emg_class_out           (emg_class_core),
    .decision_update         (decision_update),
    .acquisition_flush       (mode_flush_ai_w),
    .timestamp_now           (timestamp_ms),
    .spo2_valid              (mode_replay || spo2_valid_live),
    .temp_valid              (mode_replay || temp_valid_live),
    .spo2_timestamp          (mode_replay ? replay_vitals_timestamp : spo2_timestamp_live),
    .temp_timestamp          (mode_replay ? replay_vitals_timestamp : temp_timestamp_live),
    .eeg_epoch               (eeg_epoch),
    .eeg_frame_id            (eeg_frame_id),
    .eeg_frame_timestamp     (eeg_frame_timestamp),
    .eeg_discontinuity       (eeg_discontinuity),
    .eeg_reserve             (eeg_reserve),
    .eeg_class_valid_out     (eeg_class_valid_core),
    .ecg_epoch               (ecg_epoch),
    .ecg_frame_id            (ecg_frame_id),
    .ecg_frame_timestamp     (ecg_frame_timestamp),
    .ecg_discontinuity       (ecg_discontinuity),
    .ecg_reserve             (ecg_reserve),
    .ecg_class_valid_out     (ecg_class_valid_core),
    .emg_epoch               (emg_epoch),
    .emg_frame_id            (emg_frame_id),
    .emg_frame_timestamp     (emg_frame_timestamp),
    .emg_discontinuity       (emg_discontinuity),
    .emg_reserve             (emg_reserve),
    .emg_class_valid_out     (emg_class_valid_core),
    .result_valid            (result_valid),
    .result_channel          (result_channel),
    .result_frame_id         (result_frame_id),
    .result_epoch            (result_epoch),
    .result_timestamp        (result_timestamp),
    .result_model_id         (result_model_id),
    .decision_valid          (decision_valid),
    .source_valid_out        (source_valid),
    .source_stale_out        (source_stale),
    .source_error_out        (source_error),
    .warmup_count            (warmup_count),
    .invalid_code_fault      (invalid_code_fault),
    .expected_eeg_crc        (boot_eeg_model_crc),
    .expected_ecg_crc        (boot_ecg_model_crc),
    .expected_emg_crc        (boot_emg_model_crc),
    .expected_model_crc_valid(boot_model_crc_valid_r),
    .model_integrity_error   (model_integrity_error),
    .cnn_logits_out          (cnn_logits_core),
    .cnn_max_score_out       (cnn_max_score_core),
    .cnn_cycle_count_out     (cnn_cycles_core),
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
    .csr_ddr_calib_sys       (ddr_calib_sys),
    .csr_boot_run_enable     (boot_run_enable),
    .csr_mode_replay         (mode_replay),
    .csr_replay_case         (replay_case),
    .csr_ddr_bridge_err      (ddr_bridge_error),
    .csr_sensor_overflow_err (sensor_overflow_error),
    .csr_vitals_invalid      (vitals_input_invalid),
    .csr_btn_status          (btn_pressed_status),
    .csr_mode_epoch          (mode_epoch[15:0]),
    .csr_eeg_queue_stat      (csr_eeg_qstat),
    .csr_ecg_queue_stat      (csr_ecg_qstat),
    .csr_emg_queue_stat      (csr_emg_qstat),
    .csr_proto_err_cnt       (csr_proto_err),
    .sw_auto_sched_en        (sw_auto_sched_en),
    .sw_mode_override        (sw_mode_override),
    .sw_replay_case          (sw_replay_case),
    .sw_soft_reset_pulse     (sw_soft_reset_pulse),
    .sw_uart_tx_sel          (sw_uart_tx_sel),
    .sw_led_override         (sw_led_override),
    .sw_led_out              (sw_led_out),
    .osd_sw_override         (osd_sw_override),
    .osd_sw_commit_pulse     (osd_sw_commit_pulse),
    .osd_sw_summary          (osd_sw_summary),
    .osd_sw_vitals           (osd_sw_vitals),
    .osd_sw_banner           (osd_sw_banner)
);

// ── Active-Low Pro Dock LEDs (J14, R26, L20, M25, N21, N23) ───────────────────
wire ai_model_ready = boot_run_enable && weights_ready && !ai_error_any;
wire [5:0] hw_led_status = {
    decision_valid,
    ai_model_ready,
    ddr_calib_sys,
    weight_load_error_r,
    weight_load_done_r,
    dbg_hb_cnt[25]
};
wire [5:0] led_active_high = sw_led_override ? sw_led_out : hw_led_status;
assign led_n = ~led_active_high;

// ── Coherent Display CDC Mailbox (Hardware Fallback or AE350 OSD Override) ────
(* syn_keep = 1 *) wire hw_any_stale = |source_stale;
(* syn_keep = 1 *) wire hw_all_valid = &source_valid;
(* syn_keep = 1 *) wire hw_any_valid = |source_valid;
wire [3:0] hw_health_state = ai_error_any ? 4'd6 : mode_replay ? 4'd7 :
    !boot_run_enable ? 4'd0 : hw_any_stale ? 4'd5 :
    decision_valid ? (ai_busy ? 4'd3 : 4'd2) :
    hw_all_valid ? 4'd1 : hw_any_valid ? 4'd4 : 4'd1;

wire [3:0]   disp_health_state   = osd_sw_override ? osd_sw_summary[3:0]   : hw_health_state;
wire         disp_decision_valid = osd_sw_override ? osd_sw_summary[16]    : decision_valid;
wire [4:0]   disp_source_valid   = osd_sw_override ? osd_sw_vitals[20:16]  : source_valid;
wire [4:0]   disp_source_stale   = osd_sw_override ? osd_sw_vitals[25:21]  : source_stale;
wire [4:0]   disp_source_error   = osd_sw_override ? osd_sw_vitals[30:26]  : source_error;
wire         disp_ai_ready       = osd_sw_override ? osd_sw_summary[17]    : ai_model_ready;
wire         disp_ai_error       = osd_sw_override ? osd_sw_summary[18]    : ai_error_any;
wire         disp_mode_replay    = osd_sw_override ? osd_sw_vitals[31]     : mode_replay;
wire [2:0]   disp_warmup_count   = osd_sw_override ? osd_sw_summary[15:13] : warmup_count;
wire [7:0]   disp_spo2           = osd_sw_override ? osd_sw_vitals[7:0]    : spo2_disp;
wire [7:0]   disp_temp           = osd_sw_override ? osd_sw_vitals[15:8]   : temp_disp;
wire [2:0]   disp_eeg_cls        = osd_sw_override ? osd_sw_summary[21:19] : eeg_class_core;
wire [2:0]   disp_ecg_cls        = osd_sw_override ? osd_sw_summary[24:22] : ecg_class_core;
wire [2:0]   disp_emg_cls        = osd_sw_override ? osd_sw_summary[27:25] : emg_class_core;
wire [1:0]   disp_final_cls      = osd_sw_override ? osd_sw_summary[5:4]   : final_class;
wire [4:0]   disp_triggered      = osd_sw_override ? osd_sw_summary[12:8]  : triggered_sensors;
wire [1:0]   disp_confidence     = osd_sw_override ? osd_sw_summary[7:6]   : confidence;
wire [127:0] disp_banner         = osd_sw_banner;
wire         disp_banner_en      = osd_sw_override;

localparam integer DISPLAY_PAYLOAD_WIDTH = 4+1+5+5+5+1+1+1+3+16+18+32+32+128+1;
wire [DISPLAY_PAYLOAD_WIDTH-1:0] display_payload = {
    disp_banner_en, disp_banner,
    disp_health_state, disp_decision_valid, disp_source_valid, disp_source_stale, disp_source_error,
    disp_ai_ready, disp_ai_error, disp_mode_replay, disp_warmup_count, disp_spo2, disp_temp,
    disp_eeg_cls, disp_ecg_cls, disp_emg_cls, disp_final_cls, disp_triggered, disp_confidence,
    mode_epoch, timestamp_ms
};

reg [DISPLAY_PAYLOAD_WIDTH-1:0] display_sample;
reg [9:0]                       display_refresh_count;
reg [DISPLAY_PAYLOAD_WIDTH-1:0] display_published;
reg [31:0]                      display_sequence;
reg                             display_update;
reg                             osd_sw_commit_d;

(* syn_maxfan = 64 *) wire display_pub_en = (display_refresh_count == 10'd1) || osd_sw_commit_d;

always @(posedge sys_clk or negedge sys_rst_n) begin
    if (!sys_rst_n) begin
        display_sample        <= {DISPLAY_PAYLOAD_WIDTH{1'b0}};
        display_refresh_count <= 10'd0;
        display_published     <= {DISPLAY_PAYLOAD_WIDTH{1'b0}};
        display_sequence      <= 32'd0;
        display_update        <= 1'b0;
        osd_sw_commit_d       <= 1'b0;
    end else begin
        display_sample        <= display_payload;
        osd_sw_commit_d       <= osd_sw_commit_pulse;
        display_refresh_count <= display_refresh_count + 10'd1;
        display_update        <= 1'b0;
        if (display_pub_en) begin
            display_published <= display_sample;
            display_sequence  <= display_sequence + 32'd1;
            display_update    <= 1'b1;
        end
    end
end

// Pipeline-registered status fields for hardware fallback telemetry (breaks
// cross-module combinational path from biomed_ai_subsystem -> u_telemetry).
wire         disp_banner_en_r;
wire [127:0] disp_banner_r;
wire [3:0]   disp_health_state_r;
wire         disp_decision_valid_r, disp_ai_ready_r, disp_ai_error_r, disp_mode_replay_r;
wire [4:0]   disp_source_valid_r, disp_source_stale_r, disp_source_error_r;
wire [2:0]   disp_warmup_count_r, disp_eeg_cls_r, disp_ecg_cls_r, disp_emg_cls_r;
wire [7:0]   disp_spo2_r, disp_temp_r;
wire [1:0]   disp_final_cls_r, disp_confidence_r;
wire [4:0]   disp_triggered_r;
wire [31:0]  disp_mode_epoch_r, disp_timestamp_r;
assign {disp_banner_en_r, disp_banner_r,
        disp_health_state_r, disp_decision_valid_r, disp_source_valid_r,
        disp_source_stale_r, disp_source_error_r, disp_ai_ready_r, disp_ai_error_r, disp_mode_replay_r,
        disp_warmup_count_r, disp_spo2_r, disp_temp_r,
        disp_eeg_cls_r, disp_ecg_cls_r, disp_emg_cls_r,
        disp_final_cls_r, disp_triggered_r, disp_confidence_r,
        disp_mode_epoch_r, disp_timestamp_r} = display_sample;

wire [DISPLAY_PAYLOAD_WIDTH+31:0] decision_bundle_src = {display_sequence, display_published};
wire [DISPLAY_PAYLOAD_WIDTH+31:0] decision_bundle_pix;
wire                              decision_pulse_pix;

cdc_bus_handshake #(.WIDTH(DISPLAY_PAYLOAD_WIDTH + 32)) u_cdc_decision (
    .src_clk    (sys_clk),
    .src_rst_n  (sys_rst_n),
    .src_data   (decision_bundle_src),
    .src_update (display_update),
    .dst_clk    (pixel_clk),
    .dst_rst_n  (pixel_rst_n),
    .dst_data   (decision_bundle_pix),
    .dst_update (decision_pulse_pix)
);

reg [DISPLAY_PAYLOAD_WIDTH+31:0] display_frame_bundle;
reg                              display_vs_previous;
always @(posedge pixel_clk or negedge pixel_rst_n) begin
    if (!pixel_rst_n) begin
        display_frame_bundle <= {(DISPLAY_PAYLOAD_WIDTH+32){1'b0}};
        display_vs_previous  <= 1'b0;
    end else begin
        display_vs_previous <= vs;
        if (vs && !display_vs_previous) display_frame_bundle <= decision_bundle_pix;
    end
end

wire         banner_en_pix;
wire [127:0] banner_pix;
wire [3:0]   health_state_pix;
wire         decision_valid_pix, ai_ready_osd, ai_error_osd, mode_replay_pix;
wire [4:0]   source_valid_pix, source_stale_pix, source_error_pix;
wire [2:0]   warmup_count_pix, eeg_class_pix, ecg_class_pix, emg_class_pix;
wire [7:0]   spo2_raw_pix, temp_raw_pix;
wire [1:0]   final_class_pix, confidence_pix;
wire [4:0]   triggered_sensors_pix;
wire [31:0]  display_sequence_pix, mode_epoch_pix, snapshot_timestamp_pix;

assign {display_sequence_pix, banner_en_pix, banner_pix,
        health_state_pix, decision_valid_pix, source_valid_pix,
        source_stale_pix, source_error_pix, ai_ready_osd, ai_error_osd, mode_replay_pix,
        warmup_count_pix, spo2_raw_pix, temp_raw_pix,
        eeg_class_pix, ecg_class_pix, emg_class_pix,
        final_class_pix, triggered_sensors_pix, confidence_pix,
        mode_epoch_pix, snapshot_timestamp_pix} = display_frame_bundle;

wire [4:0] osd_source_fresh = source_valid_pix & ~source_stale_pix & ~source_error_pix;

// ── 720p60 VGA Timing, Waveforms, OSD & DVI TX ────────────────────────────────
wire [11:0] hcount;
wire [11:0] vcount;

vga_timing #(
    .H_ACTIVE(1280), .H_FP(110), .H_SYNC(40), .H_BP(220),
    .V_ACTIVE(720),  .V_FP(5),   .V_SYNC(5),  .V_BP(20),
    .HS_POL(1'b1),   .VS_POL(1'b1)
) u_vga (
    .clk      (pixel_clk),
    .rst      (~pixel_rst_n),
    .hs       (hs),
    .vs       (vs),
    .de       (de),
    .active_x (hcount),
    .active_y (vcount)
);

wire [23:0] wave_pixel;
wire signed [15:0] eeg_wave_sh   = $signed(eeg_wr_data) >>> 2;
wire signed [15:0] ecg_wave_sh   = $signed(ecg_wr_data) >>> 2;
wire signed [15:0] emg_wave_sh   = $signed(emg_wr_data) >>> 2;
wire signed [15:0] eeg_wave_bias = eeg_wave_sh + 16'sd128;
wire signed [15:0] ecg_wave_bias = ecg_wave_sh + 16'sd128;
wire signed [15:0] emg_wave_bias = emg_wave_sh + 16'sd128;
wire [7:0] eeg_wave8 = (eeg_wave_sh > 16'sd127) ? 8'd255 : (eeg_wave_sh < -16'sd128) ? 8'd0 : eeg_wave_bias[7:0];
wire [7:0] ecg_wave8 = (ecg_wave_sh > 16'sd127) ? 8'd255 : (ecg_wave_sh < -16'sd128) ? 8'd0 : ecg_wave_bias[7:0];
wire [7:0] emg_wave8 = (emg_wave_sh > 16'sd127) ? 8'd255 : (emg_wave_sh < -16'sd128) ? 8'd0 : emg_wave_bias[7:0];

(* syn_keep = 1 *) wire [31:0] waveform_drop_count;
waveform_display #(.REQUIRE_METADATA(1)) u_wave (
    .sys_clk             (sys_clk),
    .rst_n               (sys_rst_n),
    .pixel_clk           (pixel_clk),
    .pixel_rst_n         (pixel_rst_n),
    .eeg_sample          (eeg_wave8),
    .eeg_valid           (eeg_wr_req && !mode_flush_pulse),
    .ecg_sample          (ecg_wave8),
    .ecg_valid           (ecg_wr_req && !mode_flush_pulse),
    .emg_sample          (emg_wave8),
    .emg_valid           (emg_wr_req && !mode_flush_pulse),
    .hcount              (hcount),
    .vcount              (vcount),
    .de                  (de),
    .pixel_out           (wave_pixel),
    .flush               (mode_flush_pulse),
    .acquisition_epoch   (mode_epoch),
    .display_epoch       (mode_epoch_pix),
    .waveform_drop_count (waveform_drop_count)
);

wire [7:0] r_osd, g_osd, b_osd;

localparam integer WAVE_PIPE_LATENCY = 5;
reg [11:0] osd_x_pipe [0:WAVE_PIPE_LATENCY-1];
reg [11:0] osd_y_pipe [0:WAVE_PIPE_LATENCY-1];
reg [WAVE_PIPE_LATENCY-1:0] osd_de_pipe;
integer video_i;
always @(posedge pixel_clk or negedge pixel_rst_n) begin
    if (!pixel_rst_n) begin
        osd_de_pipe <= {WAVE_PIPE_LATENCY{1'b0}};
        for (video_i = 0; video_i < WAVE_PIPE_LATENCY; video_i = video_i + 1) begin
            osd_x_pipe[video_i] <= 12'd0;
            osd_y_pipe[video_i] <= 12'd0;
        end
    end else begin
        osd_de_pipe   <= {osd_de_pipe[WAVE_PIPE_LATENCY-2:0], de};
        osd_x_pipe[0] <= hcount;
        osd_y_pipe[0] <= vcount;
        for (video_i = 1; video_i < WAVE_PIPE_LATENCY; video_i = video_i + 1) begin
            osd_x_pipe[video_i] <= osd_x_pipe[video_i-1];
            osd_y_pipe[video_i] <= osd_y_pipe[video_i-1];
        end
    end
end

osd_overlay #(
    .REQUIRE_METADATA     (1),
    .ENABLE_CUSTOM_BANNER (1)
) u_osd (
    .pixel_clk         (pixel_clk),
    .rst_n             (pixel_rst_n),
    .hcount            (osd_x_pipe[WAVE_PIPE_LATENCY-1]),
    .vcount            (osd_y_pipe[WAVE_PIPE_LATENCY-1]),
    .de                (osd_de_pipe[WAVE_PIPE_LATENCY-1]),
    .class_out         (final_class_pix),
    .triggered_sensors (triggered_sensors_pix),
    .confidence        (confidence_pix),
    .health_state      (health_state_pix),
    .decision_valid    (decision_valid_pix),
    .source_valid      (osd_source_fresh),
    .ai_ready          (ai_ready_osd),
    .ai_error          (ai_error_osd),
    .eeg_class         (eeg_class_pix),
    .ecg_class         (ecg_class_pix),
    .emg_class         (emg_class_pix),
    .spo2_raw          (spo2_raw_pix),
    .temp_raw          (temp_raw_pix),
    .custom_banner     (banner_pix),
    .custom_banner_en  (banner_en_pix),
    .wave_pixel        (wave_pixel),
    .r_out             (r_osd),
    .g_out             (g_osd),
    .b_out             (b_osd)
);

localparam integer OSD_PIPE_LATENCY = 10;
reg [OSD_PIPE_LATENCY-1:0] hs_pipe, vs_pipe, de_pipe;
always @(posedge pixel_clk or negedge pixel_rst_n) begin
    if (!pixel_rst_n) begin
        hs_pipe <= {OSD_PIPE_LATENCY{1'b0}};
        vs_pipe <= {OSD_PIPE_LATENCY{1'b0}};
        de_pipe <= {OSD_PIPE_LATENCY{1'b0}};
    end else begin
        hs_pipe <= {hs_pipe[OSD_PIPE_LATENCY-2:0], hs};
        vs_pipe <= {vs_pipe[OSD_PIPE_LATENCY-2:0], vs};
        de_pipe <= {de_pipe[OSD_PIPE_LATENCY-2:0], de};
    end
end

// ── Hardware Fallback Telemetry (active when SYS_CTRL[5] UART_TX_SEL == 0) ───
reg [31:0] last_result_frame_id, last_result_epoch, last_result_model_id, last_result_timestamp;
reg [1:0]  last_result_channel;
reg [63:0] last_result_cycle;
always @(posedge sys_clk or negedge sys_rst_n) begin
    if (!sys_rst_n) begin
        last_result_frame_id  <= 32'd0;
        last_result_epoch     <= 32'd0;
        last_result_model_id  <= 32'd0;
        last_result_timestamp <= 32'd0;
        last_result_channel   <= 2'd0;
        last_result_cycle     <= 64'd0;
    end else if (result_valid) begin
        last_result_frame_id  <= result_frame_id;
        last_result_epoch     <= result_epoch;
        last_result_model_id  <= result_model_id;
        last_result_timestamp <= result_timestamp;
        last_result_channel   <= result_channel;
        last_result_cycle     <= cycle_tick;
    end
end

wire [31:0] telemetry_sequence;
reg  [1023:0] telemetry_snapshot;
always @(*) begin
    telemetry_snapshot            = 1024'd0;
    telemetry_snapshot[0+:32]     = telemetry_sequence;
    telemetry_snapshot[32+:32]    = timestamp_ms;
    telemetry_snapshot[64+:64]    = cycle_tick;
    telemetry_snapshot[128+:8]    = {4'd0, disp_health_state_r};
    telemetry_snapshot[136+:8]    = {3'd0, disp_source_valid_r};
    telemetry_snapshot[144+:8]    = {3'd0, disp_source_stale_r};
    telemetry_snapshot[152+:8]    = {3'd0, disp_source_error_r};
    telemetry_snapshot[160+:8]    = {7'd0, disp_mode_replay_r};
    telemetry_snapshot[168+:8]    = {5'd0, disp_warmup_count_r};
    telemetry_snapshot[176+:8]    = {7'd0, disp_decision_valid_r};
    telemetry_snapshot[184+:8]    = {5'd0, disp_ai_ready_r, boot_run_enable, ddr_calib_sys};
    telemetry_snapshot[192+:32]   = eeg_accepted_count;
    telemetry_snapshot[224+:32]   = ecg_accepted_count;
    telemetry_snapshot[256+:32]   = emg_accepted_count;
    telemetry_snapshot[288+:32]   = eeg_drop_count;
    telemetry_snapshot[320+:32]   = ecg_drop_count;
    telemetry_snapshot[352+:32]   = emg_drop_count;
    telemetry_snapshot[384+:32]   = eeg_flush_count;
    telemetry_snapshot[416+:32]   = ecg_flush_count;
    telemetry_snapshot[448+:32]   = emg_flush_count;
    telemetry_snapshot[480+:32]   = {19'd0, eeg_occupancy};
    telemetry_snapshot[512+:32]   = {19'd0, ecg_occupancy};
    telemetry_snapshot[544+:32]   = {19'd0, emg_occupancy};
    telemetry_snapshot[576+:32]   = eeg_high_water;
    telemetry_snapshot[608+:32]   = ecg_high_water;
    telemetry_snapshot[640+:32]   = emg_high_water;
    telemetry_snapshot[672+:32]   = last_result_frame_id;
    telemetry_snapshot[704+:32]   = last_result_epoch;
    telemetry_snapshot[736+:32]   = last_result_model_id;
    telemetry_snapshot[768+:32]   = last_result_timestamp;
    telemetry_snapshot[800+:8]    = {6'd0, last_result_channel};
    telemetry_snapshot[808+:8]    = {5'd0, disp_eeg_cls_r};
    telemetry_snapshot[816+:8]    = {5'd0, disp_ecg_cls_r};
    telemetry_snapshot[824+:8]    = {5'd0, disp_emg_cls_r};
    telemetry_snapshot[832+:32]   = spi_protocol_error_count;
    telemetry_snapshot[864+:32]   = uart_protocol_error_count;
    telemetry_snapshot[896+:32]   = vitals_protocol_error_count;
    telemetry_snapshot[928+:32]   = mode_epoch;
    telemetry_snapshot[960+:32]   = total_flushed_samples;
    telemetry_snapshot[992+:8]    = {6'd0, disp_final_cls_r};
    telemetry_snapshot[1000+:8]   = {3'd0, disp_triggered_r};
    telemetry_snapshot[1008+:8]   = {6'd0, disp_confidence_r};
    telemetry_snapshot[1016+:8]   = {1'b0, model_integrity_error, cnn_invalid_class_error,
                                     invalid_code_fault, vitals_input_invalid,
                                     sensor_overflow_error, cnn_timeout_error, ddr_bridge_error};
end

healthcare_telemetry u_telemetry (
    .clk          (sys_clk),
    .rst_n        (sys_rst_n),
    .snapshot     (telemetry_snapshot),
    .tx_data      (tx_data_r),
    .tx_valid     (tx_valid_r),
    .tx_ready     (tx_ready_w),
    .packet_count (telemetry_sequence)
);

DVI_TX_Top dvi_tx_i (
    .I_rst_n       (pixel_rst_n),
    .I_serial_clk  (serial_clk),
    .I_rgb_clk     (pixel_clk),
    .I_rgb_vs      (vs_pipe[OSD_PIPE_LATENCY-1]),
    .I_rgb_hs      (hs_pipe[OSD_PIPE_LATENCY-1]),
    .I_rgb_de      (de_pipe[OSD_PIPE_LATENCY-1]),
    .I_rgb_r       (r_osd),
    .I_rgb_g       (g_osd),
    .I_rgb_b       (b_osd),
    .O_tmds_clk_p  (tmds_clk_p_0),
    .O_tmds_clk_n  (tmds_clk_n_0),
    .O_tmds_data_p (tmds_d_p_0),
    .O_tmds_data_n (tmds_d_n_0)
);

endmodule

// ── Synchronous BSRAM Replay ROM (6144 x 16 split 4096 + 2048 -> 6 pROMs) ────
module replay_rom #(
    parameter INIT_FILE = "",
    parameter integer AW    = 13,
    parameter integer DEPTH = 6144
)(
    input  wire          clk,
    input  wire          en,
    input  wire [AW-1:0] addr,
    output wire [15:0]   dout
);
    (* syn_ramstyle = "block_ram" *) reg [15:0] mem_lo [0:4095];
    (* syn_ramstyle = "block_ram" *) reg [15:0] mem_hi [0:2047];
    reg [15:0] init_mem [0:DEPTH-1];
    integer ri, rj;
    initial begin
        for (ri = 0; ri < 4; ri = ri + 1) begin
            for (rj = 0; rj < 1024; rj = rj + 1) begin
                mem_lo[ri * 1024 + rj] = 16'd0;
            end
        end
        for (ri = 0; ri < 2; ri = ri + 1) begin
            for (rj = 0; rj < 1024; rj = rj + 1) begin
                mem_hi[ri * 1024 + rj] = 16'd0;
            end
        end
        if (INIT_FILE != "") begin
            $readmemh(INIT_FILE, init_mem);
            for (ri = 0; ri < 4; ri = ri + 1) begin
                for (rj = 0; rj < 1024; rj = rj + 1) begin
                    mem_lo[ri * 1024 + rj] = init_mem[ri * 1024 + rj];
                end
            end
            for (ri = 0; ri < 2; ri = ri + 1) begin
                for (rj = 0; rj < 1024; rj = rj + 1) begin
                    mem_hi[ri * 1024 + rj] = init_mem[4096 + ri * 1024 + rj];
                end
            end
        end
    end

    reg [15:0] dout_lo;
    reg [15:0] dout_hi;
    reg        sel_hi;
    always @(posedge clk) begin
        if (en) begin
            sel_hi <= addr[12];
            if (!addr[12]) dout_lo <= mem_lo[addr[11:0]];
            else           dout_hi <= mem_hi[addr[10:0]];
        end
    end
    assign dout = sel_hi ? dout_hi : dout_lo;
endmodule

// ── Synchronous BSRAM Weight Image ROM (81,920 x 8 = 40 pROMs) ───────────────
module weight_image_rom #(
    parameter INIT_FILE = "",
    parameter integer AW    = 17,
    parameter integer DEPTH = 81920
)(
    input  wire          clk,
    input  wire          en,
    input  wire [AW-1:0] addr,
    output reg  [7:0]    dout
);
    (* syn_ramstyle = "block_ram" *) reg [7:0] mem [0:DEPTH-1];
    initial begin
        if (INIT_FILE != "")
            $readmemh(INIT_FILE, mem);
    end
    always @(posedge clk) begin
        if (en)
            dout <= mem[addr];
    end
endmodule
`default_nettype wire
