// SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
// SPDX-License-Identifier: Apache-2.0
`timescale 1ns/1ps
`default_nettype none
// =============================================================================
// analog_ctrl_if.v — APB3 Analog Front-End & SAR ADC Control/Status Interface
// =============================================================================
//
// Bridges the SKY130 digital non-AI subsystem (Slot 8: 0x00800..0x008FF) to the
// analog bio-potential macro (AFE/PGA/RLD/LDO/BGR/Bias/POR + 12-bit SAR ADC).
//
// Key properties:
//   - Pure synthesizable Verilog-2001, compact (~450-700 SKY130 stdcells).
//   - APB3 slave with pready=1'b1 and pslverr=1'b1 on unmapped addresses.
//   - Mandatory 2-FF synchronizers on ALL async inputs coming from analog:
//       clip_flag_i, lead_off_flag_i, por_ok_i, bgr_ok_i, adc_eoc_i.
//   - Safe cold-reset defaults: `bias_en=0`, `ldo_en=0`, `afe_en=0`, `adc_en=0`
//     (firmware sequences POR_OK -> BIAS_EN -> BGR_OK -> LDO_EN -> AFE_EN ->
//     ADC_EN), and mid-code trims `bias_trim = bgr_trim = ldo_trim = 4'd8`.
//   - Registered glitch-free SAR ADC auto-rearm FSM: after latching data on
//     `adc_eoc_rise`, drops `adc_en_o` LOW for >= 4 pclk cycles (160 ns @ 25 MHz)
//     and until `adc_eoc_sync == 0`, then settles `adc_en_o` HIGH for 4 pclk
//     cycles (160 ns) before issuing the next `adc_start_o` (both one-shot
//     back-to-back and `adc_cont=1`), preventing `u_sup`/`sar_10b` Conv #2
//     latch deadlock. Also enforces 160 ns settle on cold `adc_en` 0->1 enable.
//   - 12-bit unsigned SAR ADC codes are zero-padded in LSBs when forwarded to
//     the 16-bit internal acquisition/UART/AI path:
//       adc_sample_data_o = {adc_data_latched_r[11:0], 4'b0000}
//
// Register Map (word-aligned, 32-bit APB3, base offset 0x00800 in top):
//   0x00 AFE_CTRL      (RW) : [0]=afe_en (reset 0)
//                             [1]=pga_gain_sel (0=40dB ECG/EMG, 1=60dB EEG)
//                             [2]=rld_en (reset 0)
//                             [3]=afe_bypass (reset 0)
//                             [5:4]=cal_mux_sel (reset 0)
//                             [6]=ldo_en (reset 0, firmware-sequenced)
//                             [7]=bias_en (reset 0, firmware-sequenced)
//                             [11:8]=adc_ch_id (4-bit handoff channel metadata)
//                             [12]=adc_to_acq_en (0=ext sensor, 1=internal ADC)
//   0x04 ADC_CTRL      (RW) : [0]=adc_en (0)
//                             [1]=adc_start (W1 self-clearing 1-cycle trigger)
//                             [2]=adc_cont (continuous conversion mode)
//                             [3]=adc_irq_en (0)
//                             [4]=fault_irq_en (0)
//                             [15:8]=adc_clk_div (reset 8'd4, clamped >= 1)
//                             [23:16]=adc_conv_gap (cycles between cont convs)
//   0x08 ADC_DATA      (RO) : [11:0]=adc_data_latched[11:0]
//                             [12]=adc_valid (auto-cleared on read / W1C)
//                             [13]=adc_eoc_sync
//                             [14]=adc_busy
//                             [15]=adc_overrun
//                             [31:16]=adc_sample_cnt[15:0]
//   0x0C ANALOG_STATUS (RO/W1C):
//                             [0]=clip_flag_sync (RO)
//                             [1]=lead_off_flag_sync (RO)
//                             [2]=por_ok_sync (RO)
//                             [3]=bgr_ok_sync (RO)
//                             [4]=clip_sticky (W1C)
//                             [5]=lead_off_sticky (W1C)
//                             [6]=por_drop_sticky (W1C)
//                             [7]=adc_overrun_sticky (W1C)
//                             [8]=adc_valid_w1c (W1C for adc_valid, reads 0)
//   0x10 ANALOG_TRIM   (RW) : [3:0]=bias_trim (reset 4'd8),
//                             [7:4]=bgr_trim  (reset 4'd8),
//                             [11:8]=ldo_trim (reset 4'd8)
//   0x14 ANALOG_ID     (RO) : 32'h414E_4131 ("ANA1")
// =============================================================================
module analog_ctrl_if (
    // APB3 Slave Interface
    input  wire        pclk,
    input  wire        presetn,
    input  wire        psel,
    input  wire        penable,
    input  wire        pwrite,
    input  wire [7:0]  paddr,
    input  wire [31:0] pwdata,
    output reg  [31:0] prdata,
    output wire        pready,
    output wire        pslverr,

    // Async status & SAR ADC inputs from Analog Macro
    input  wire        adc_eoc_i,
    input  wire [11:0] adc_data_i,
    input  wire        clip_flag_i,
    input  wire        lead_off_flag_i,
    input  wire        por_ok_i,
    input  wire        bgr_ok_i,

    // Registered glitch-free control outputs to Analog Macro
    output wire        afe_en_o,
    output wire        pga_gain_sel_o,
    output wire        rld_en_o,
    output wire        afe_bypass_o,
    output wire        afe_bypass_n_o,
    output wire [1:0]  cal_mux_sel_o,
    output wire        ldo_en_o,
    output wire        bias_en_o,
    output wire [3:0]  bias_trim_o,
    output wire [3:0]  bgr_trim_o,
    output wire [3:0]  ldo_trim_o,
    output wire        adc_en_o,
    output wire        adc_start_o,
    output wire        adc_clk_o,

    // Digital acquisition handoff & interrupt outputs
    output wire        adc_to_acq_en_o,
    output wire        adc_sample_valid_o,
    output wire [15:0] adc_sample_data_o,
    output wire [3:0]  adc_sample_ch_o,
    output wire        irq_o
);

    localparam [7:0]  ADDR_AFE_CTRL      = 8'h00;
    localparam [7:0]  ADDR_ADC_CTRL      = 8'h04;
    localparam [7:0]  ADDR_ADC_DATA      = 8'h08;
    localparam [7:0]  ADDR_ANALOG_STATUS = 8'h0C;
    localparam [7:0]  ADDR_ANALOG_TRIM   = 8'h10;
    localparam [7:0]  ADDR_ANALOG_ID     = 8'h14;
    localparam [31:0] ANALOG_ID_VAL      = 32'h414E_4131; // "ANA1"

    // -------------------------------------------------------------------------
    // APB3 decode
    // -------------------------------------------------------------------------
    wire apb_access = psel && penable;
    wire apb_write  = apb_access && pwrite;
    wire apb_read   = apb_access && !pwrite;
    reg  addr_valid;

    assign pready  = 1'b1;
    assign pslverr = apb_access && !addr_valid;

    // -------------------------------------------------------------------------
    // 2-FF Synchronizers for ALL async analog -> digital signals
    // -------------------------------------------------------------------------
    reg clip_sync1_r,     clip_sync2_r,     clip_prev_r;
    reg lead_off_sync1_r, lead_off_sync2_r, lead_off_prev_r;
    reg por_ok_sync1_r,   por_ok_sync2_r,   por_ok_prev_r;
    reg bgr_ok_sync1_r,   bgr_ok_sync2_r;
    reg adc_eoc_sync1_r,  adc_eoc_sync2_r,  adc_eoc_prev_r;

    wire clip_rise     = clip_sync2_r && !clip_prev_r;
    wire lead_off_rise = lead_off_sync2_r && !lead_off_prev_r;
    wire por_fall      = por_ok_prev_r && !por_ok_sync2_r;
    wire adc_eoc_rise  = adc_eoc_sync2_r && !adc_eoc_prev_r;

    // -------------------------------------------------------------------------
    // CSR & Datapath Registers
    // -------------------------------------------------------------------------
    // AFE_CTRL (0x00)
    reg       afe_en_r;
    reg       pga_gain_sel_r;
    reg       rld_en_r;
    reg       afe_bypass_r;
    reg       afe_bypass_n_r;
    reg [1:0] cal_mux_sel_r;
    reg       ldo_en_r;
    reg       bias_en_r;
    reg [3:0] adc_ch_id_r;
    reg       adc_to_acq_en_r;

    // ADC_CTRL (0x04)
    reg       adc_en_r;
    reg       adc_start_r;
    reg       adc_cont_r;
    reg       adc_irq_en_r;
    reg       fault_irq_en_r;
    reg [7:0] adc_clk_div_r;
    reg [7:0] adc_conv_gap_r;

    // Registered clock divider, SAR re-arm FSM & continuous conversion gap timer
    localparam [1:0]
        REARM_IDLE   = 2'd0,
        REARM_LOW    = 2'd1,
        REARM_SETTLE = 2'd2;
    localparam [2:0] REARM_CYCLES = 3'd3; // 4 pclk cycles = 160 ns @ 25 MHz

    reg [7:0] clk_div_cnt_r;
    reg       adc_clk_r;
    reg [7:0] gap_cnt_r;
    reg [1:0] rearm_state_r;
    reg [2:0] rearm_cnt_r;
    reg       adc_en_out_r;
    reg       sw_start_pend_r;

    // ADC_DATA (0x08) & handoff pulse
    reg [11:0] adc_data_latched_r;
    reg        adc_valid_r;
    reg        adc_busy_r;
    reg [15:0] adc_sample_cnt_r;
    reg        adc_sample_valid_r;

    // Sticky status / fault flags (0x0C)
    reg clip_sticky_r;
    reg lead_off_sticky_r;
    reg por_drop_sticky_r;
    reg adc_overrun_sticky_r;

    // ANALOG_TRIM (0x10)
    reg [3:0] bias_trim_r;
    reg [3:0] bgr_trim_r;
    reg [3:0] ldo_trim_r;

    // Registered interrupt output (glitch-free)
    reg irq_r;

    // Derived control signals
    wire adc_data_rd_clr  = apb_read  && (paddr == ADDR_ADC_DATA);
    wire adc_valid_w1c    = apb_write && (paddr == ADDR_ANALOG_STATUS) && pwdata[8];
    wire adc_valid_clr    = adc_data_rd_clr || adc_valid_w1c;
    wire apb_adc_ctrl_wr  = apb_write && (paddr == ADDR_ADC_CTRL);
    wire adc_disable_req  = apb_adc_ctrl_wr && !pwdata[0];
    wire adc_enable_rise  = apb_adc_ctrl_wr && pwdata[0] && !adc_en_r;
    wire sw_adc_start_req = apb_adc_ctrl_wr && pwdata[1] && pwdata[0];
    wire adc_en_next      = apb_adc_ctrl_wr ? pwdata[0] : adc_en_r;
    wire cont_can_start   = adc_en_r && adc_cont_r && !adc_busy_r && !adc_start_r &&
                            (rearm_state_r == REARM_IDLE) && !sw_start_pend_r &&
                            !adc_eoc_sync2_r && !adc_eoc_rise;
    wire cont_gap_hit     = cont_can_start && (gap_cnt_r >= adc_conv_gap_r);
    wire [7:0] div_limit  = (adc_clk_div_r == 8'd0) ? 8'd0 : (adc_clk_div_r - 8'd1);

    wire any_fault_sticky = clip_sticky_r || lead_off_sticky_r ||
                            por_drop_sticky_r || adc_overrun_sticky_r;

    // -------------------------------------------------------------------------
    // Combinational APB Read Mux
    // -------------------------------------------------------------------------
    always @(*) begin
        addr_valid = 1'b1;
        prdata     = 32'd0;
        case (paddr)
            ADDR_AFE_CTRL: begin
                prdata = {19'd0, adc_to_acq_en_r, adc_ch_id_r, bias_en_r, ldo_en_r,
                          cal_mux_sel_r, afe_bypass_r, rld_en_r, pga_gain_sel_r, afe_en_r};
            end
            ADDR_ADC_CTRL: begin
                prdata = {8'd0, adc_conv_gap_r, adc_clk_div_r, 3'd0,
                          fault_irq_en_r, adc_irq_en_r, adc_cont_r, 1'b0, adc_en_r};
            end
            ADDR_ADC_DATA: begin
                prdata = {adc_sample_cnt_r, adc_overrun_sticky_r, adc_busy_r,
                          adc_eoc_sync2_r, adc_valid_r, adc_data_latched_r};
            end
            ADDR_ANALOG_STATUS: begin
                prdata = {24'd0, adc_overrun_sticky_r, por_drop_sticky_r,
                          lead_off_sticky_r, clip_sticky_r,
                          bgr_ok_sync2_r, por_ok_sync2_r, lead_off_sync2_r, clip_sync2_r};
            end
            ADDR_ANALOG_TRIM: begin
                prdata = {20'd0, ldo_trim_r, bgr_trim_r, bias_trim_r};
            end
            ADDR_ANALOG_ID: begin
                prdata = ANALOG_ID_VAL;
            end
            default: begin
                addr_valid = 1'b0;
                prdata     = 32'd0;
            end
        endcase
    end

    // -------------------------------------------------------------------------
    // Synchronous State & Output Logic
    // -------------------------------------------------------------------------
    always @(posedge pclk) begin
        if (!presetn) begin
            clip_sync1_r         <= 1'b0;
            clip_sync2_r         <= 1'b0;
            clip_prev_r          <= 1'b0;
            lead_off_sync1_r     <= 1'b0;
            lead_off_sync2_r     <= 1'b0;
            lead_off_prev_r      <= 1'b0;
            por_ok_sync1_r       <= 1'b0;
            por_ok_sync2_r       <= 1'b0;
            por_ok_prev_r        <= 1'b0;
            bgr_ok_sync1_r       <= 1'b0;
            bgr_ok_sync2_r       <= 1'b0;
            adc_eoc_sync1_r      <= 1'b0;
            adc_eoc_sync2_r      <= 1'b0;
            adc_eoc_prev_r       <= 1'b0;

            afe_en_r             <= 1'b0;
            pga_gain_sel_r       <= 1'b0;
            rld_en_r             <= 1'b0;
            afe_bypass_r         <= 1'b0;
            afe_bypass_n_r       <= 1'b1;
            cal_mux_sel_r        <= 2'b00;
            ldo_en_r             <= 1'b0;
            bias_en_r            <= 1'b0;
            adc_ch_id_r          <= 4'd0;
            adc_to_acq_en_r      <= 1'b0;

            adc_en_r             <= 1'b0;
            adc_start_r          <= 1'b0;
            adc_cont_r           <= 1'b0;
            adc_irq_en_r         <= 1'b0;
            fault_irq_en_r       <= 1'b0;
            adc_clk_div_r        <= 8'd4;
            adc_conv_gap_r       <= 8'd0;

            clk_div_cnt_r        <= 8'd0;
            adc_clk_r            <= 1'b0;
            gap_cnt_r            <= 8'd0;
            rearm_state_r        <= REARM_IDLE;
            rearm_cnt_r          <= 3'd0;
            adc_en_out_r         <= 1'b0;
            sw_start_pend_r      <= 1'b0;

            adc_data_latched_r   <= 12'd0;
            adc_valid_r          <= 1'b0;
            adc_busy_r           <= 1'b0;
            adc_sample_cnt_r     <= 16'd0;
            adc_sample_valid_r   <= 1'b0;

            clip_sticky_r        <= 1'b0;
            lead_off_sticky_r    <= 1'b0;
            por_drop_sticky_r    <= 1'b0;
            adc_overrun_sticky_r <= 1'b0;

            bias_trim_r          <= 4'd8;
            bgr_trim_r           <= 4'd8;
            ldo_trim_r           <= 4'd8;

            irq_r                <= 1'b0;
        end else begin
            // 2-FF synchronizers & edge history
            clip_sync1_r     <= clip_flag_i;
            clip_sync2_r     <= clip_sync1_r;
            clip_prev_r      <= clip_sync2_r;

            lead_off_sync1_r <= lead_off_flag_i;
            lead_off_sync2_r <= lead_off_sync1_r;
            lead_off_prev_r  <= lead_off_sync2_r;

            por_ok_sync1_r   <= por_ok_i;
            por_ok_sync2_r   <= por_ok_sync1_r;
            por_ok_prev_r    <= por_ok_sync2_r;

            bgr_ok_sync1_r   <= bgr_ok_i;
            bgr_ok_sync2_r   <= bgr_ok_sync1_r;

            adc_eoc_sync1_r  <= adc_eoc_i;
            adc_eoc_sync2_r  <= adc_eoc_sync1_r;
            adc_eoc_prev_r   <= adc_eoc_sync2_r;

            // Default single-cycle pulses
            adc_start_r        <= 1'b0;
            adc_sample_valid_r <= 1'b0;

            // W1C clears on ANALOG_STATUS (hardware events below take priority)
            if (apb_write && (paddr == ADDR_ANALOG_STATUS)) begin
                if (pwdata[4]) clip_sticky_r        <= 1'b0;
                if (pwdata[5]) lead_off_sticky_r    <= 1'b0;
                if (pwdata[6]) por_drop_sticky_r    <= 1'b0;
                if (pwdata[7]) adc_overrun_sticky_r <= 1'b0;
            end

            // Hardware fault edge capture
            if (clip_rise)     clip_sticky_r     <= 1'b1;
            if (lead_off_rise) lead_off_sticky_r <= 1'b1;
            if (por_fall)      por_drop_sticky_r <= 1'b1;

            // Clear adc_valid on ADC_DATA read or W1C (overridden by new EOC below)
            if (adc_valid_clr) begin
                adc_valid_r <= 1'b0;
            end

            // APB register writes
            if (apb_write) begin
                case (paddr)
                    ADDR_AFE_CTRL: begin
                        afe_en_r        <= pwdata[0];
                        pga_gain_sel_r  <= pwdata[1];
                        rld_en_r        <= pwdata[2];
                        afe_bypass_r    <= pwdata[3];
                        afe_bypass_n_r  <= ~pwdata[3];
                        cal_mux_sel_r   <= pwdata[5:4];
                        ldo_en_r        <= pwdata[6];
                        bias_en_r       <= pwdata[7];
                        adc_ch_id_r     <= pwdata[11:8];
                        adc_to_acq_en_r <= pwdata[12];
                    end
                    ADDR_ADC_CTRL: begin
                        adc_en_r       <= pwdata[0];
                        adc_cont_r     <= pwdata[2];
                        adc_irq_en_r   <= pwdata[3];
                        fault_irq_en_r <= pwdata[4];
                        adc_clk_div_r  <= (pwdata[15:8] == 8'd0) ? 8'd1 : pwdata[15:8];
                        adc_conv_gap_r <= pwdata[23:16];
                        if (!pwdata[0]) begin
                            adc_busy_r    <= 1'b0;
                            gap_cnt_r     <= 8'd0;
                            clk_div_cnt_r <= 8'd0;
                            adc_clk_r     <= 1'b0;
                        end
                    end
                    ADDR_ANALOG_TRIM: begin
                        bias_trim_r <= pwdata[3:0];
                        bgr_trim_r  <= pwdata[7:4];
                        ldo_trim_r  <= pwdata[11:8];
                    end
                    default: begin
                        // RO / W1C handled above
                    end
                endcase
            end

            // Clean registered SAR ADC clock divider (no clock gating)
            if (adc_en_next) begin
                if (!(apb_write && (paddr == ADDR_ADC_CTRL) && !pwdata[0])) begin
                    if (clk_div_cnt_r >= div_limit) begin
                        clk_div_cnt_r <= 8'd0;
                        adc_clk_r     <= ~adc_clk_r;
                    end else begin
                        clk_div_cnt_r <= clk_div_cnt_r + 8'd1;
                    end
                end
            end else begin
                clk_div_cnt_r <= 8'd0;
                adc_clk_r     <= 1'b0;
            end

            // SAR ADC auto-rearm FSM, start trigger & continuous gap scheduler
            if (adc_disable_req) begin
                adc_en_out_r    <= 1'b0;
                rearm_state_r   <= REARM_IDLE;
                rearm_cnt_r     <= 3'd0;
                sw_start_pend_r <= 1'b0;
                adc_start_r     <= 1'b0;
                adc_busy_r      <= 1'b0;
                gap_cnt_r       <= 8'd0;
            end else if (adc_eoc_rise) begin
                // Capture SAR data stable BEFORE pulsing adc_en_o low for re-arm
                adc_data_latched_r <= adc_data_i;
                adc_valid_r        <= 1'b1;
                adc_sample_cnt_r   <= adc_sample_cnt_r + 16'd1;
                adc_sample_valid_r <= 1'b1;
                gap_cnt_r          <= 8'd0;
                if (adc_valid_r && !adc_valid_clr) begin
                    adc_overrun_sticky_r <= 1'b1;
                end
                if (adc_en_next) begin
                    adc_en_out_r  <= 1'b0;
                    rearm_state_r <= REARM_LOW;
                    rearm_cnt_r   <= REARM_CYCLES;
                end else begin
                    adc_en_out_r  <= 1'b0;
                    rearm_state_r <= REARM_IDLE;
                    rearm_cnt_r   <= 3'd0;
                end
                if (sw_adc_start_req) begin
                    sw_start_pend_r <= 1'b1;
                    adc_busy_r      <= 1'b1;
                end else begin
                    adc_busy_r      <= sw_start_pend_r;
                end
            end else if (adc_enable_rise) begin
                // Enforce 160 ns settle on cold adc_en 0->1 before issuing adc_start_o
                adc_en_out_r  <= 1'b1;
                rearm_state_r <= REARM_SETTLE;
                rearm_cnt_r   <= REARM_CYCLES;
                gap_cnt_r     <= 8'd0;
                if (sw_adc_start_req) begin
                    sw_start_pend_r <= 1'b1;
                    adc_busy_r      <= 1'b1;
                end
            end else begin
                case (rearm_state_r)
                    REARM_LOW: begin
                        adc_en_out_r <= 1'b0;
                        if (sw_adc_start_req) begin
                            sw_start_pend_r <= 1'b1;
                            adc_busy_r      <= 1'b1;
                        end
                        if (rearm_cnt_r != 3'd0) begin
                            rearm_cnt_r <= rearm_cnt_r - 3'd1;
                        end else if (!adc_eoc_sync2_r) begin
                            adc_en_out_r  <= adc_en_r;
                            rearm_state_r <= adc_en_r ? REARM_SETTLE : REARM_IDLE;
                            rearm_cnt_r   <= REARM_CYCLES;
                        end
                    end

                    REARM_SETTLE: begin
                        adc_en_out_r <= adc_en_r;
                        if (sw_adc_start_req) begin
                            sw_start_pend_r <= 1'b1;
                            adc_busy_r      <= 1'b1;
                        end
                        if (rearm_cnt_r != 3'd0) begin
                            rearm_cnt_r <= rearm_cnt_r - 3'd1;
                        end else begin
                            rearm_state_r <= REARM_IDLE;
                            if (adc_en_r && (sw_start_pend_r || sw_adc_start_req)) begin
                                sw_start_pend_r <= 1'b0;
                                adc_start_r     <= 1'b1;
                                adc_busy_r      <= 1'b1;
                                gap_cnt_r       <= 8'd0;
                            end
                        end
                    end

                    default: begin // REARM_IDLE
                        adc_en_out_r <= adc_en_r;
                        if (sw_adc_start_req || (adc_en_r && sw_start_pend_r)) begin
                            sw_start_pend_r <= 1'b0;
                            adc_start_r     <= 1'b1;
                            adc_busy_r      <= 1'b1;
                            gap_cnt_r       <= 8'd0;
                        end else if (cont_gap_hit) begin
                            adc_start_r <= 1'b1;
                            adc_busy_r  <= 1'b1;
                            gap_cnt_r   <= 8'd0;
                        end else if (cont_can_start) begin
                            gap_cnt_r <= gap_cnt_r + 8'd1;
                        end else if (!adc_cont_r || !adc_en_r) begin
                            gap_cnt_r <= 8'd0;
                        end
                    end
                endcase
            end

            // Registered, glitch-free IRQ output
            irq_r <= (adc_valid_r && adc_irq_en_r) || (any_fault_sticky && fault_irq_en_r);
        end
    end

    // -------------------------------------------------------------------------
    // Output Assignments (all driven directly from registers)
    // -------------------------------------------------------------------------
    assign afe_en_o           = afe_en_r;
    assign pga_gain_sel_o     = pga_gain_sel_r;
    assign rld_en_o           = rld_en_r;
    assign afe_bypass_o       = afe_bypass_r;
    assign afe_bypass_n_o     = afe_bypass_n_r;
    assign cal_mux_sel_o      = cal_mux_sel_r;
    assign ldo_en_o           = ldo_en_r;
    assign bias_en_o          = bias_en_r;
    assign bias_trim_o        = bias_trim_r;
    assign bgr_trim_o         = bgr_trim_r;
    assign ldo_trim_o         = ldo_trim_r;
    assign adc_en_o           = adc_en_out_r;
    assign adc_start_o        = adc_start_r;
    assign adc_clk_o          = adc_clk_r;
    assign adc_to_acq_en_o    = adc_to_acq_en_r;
    assign adc_sample_valid_o = adc_sample_valid_r;
    // Left-aligned 12-bit unsigned SAR code in 16-bit internal sample bus
    assign adc_sample_data_o  = {adc_data_latched_r, 4'b0000};
    assign adc_sample_ch_o    = adc_ch_id_r;
    assign irq_o              = irq_r;

    /* verilator lint_off UNUSEDSIGNAL */
    wire _unused_pwdata = ^pwdata[31:24];
    /* verilator lint_on UNUSEDSIGNAL */

endmodule
`default_nettype wire
