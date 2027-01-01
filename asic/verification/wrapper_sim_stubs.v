// SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
// SPDX-License-Identifier: Apache-2.0
`timescale 1ns/1ps
`default_nettype none
// =============================================================================
// wrapper_sim_stubs.v — Simulation-ONLY Behavioral Stubs for Wrapper Cocotb
// =============================================================================
// NEVER included in synthesis or LVS! Provides lightweight behavioral models
// for:
//   - sky130_sram_1rw1r_64x256_8 (OpenRAM 256x64 with 8-bit byte write mask)
//   - sky130_analog_subsystem_top (windowed BGR_OK gated by bias_en + realistic
//     sticky-EOC SAR ADC model requiring adc_en re-arm pulse between samples)
// =============================================================================
`ifndef SYNTHESIS
/* verilator lint_off DECLFILENAME */

module sky130_sram_1rw1r_64x256_8 (
    input  wire        clk0,
    input  wire        csb0,
    input  wire        web0,
    input  wire [7:0]  wmask0,
    input  wire [7:0]  addr0,
    input  wire [63:0] din0,
    output reg  [63:0] dout0,
    input  wire        clk1,
    input  wire        csb1,
    input  wire [7:0]  addr1,
    output reg  [63:0] dout1
);
    reg [63:0] mem [0:255];
    integer b;

    always @(posedge clk0) begin
        if (!csb0) begin
            if (!web0) begin
                for (b = 0; b < 8; b = b + 1) begin
                    if (wmask0[b]) begin
                        mem[addr0][b*8 +: 8] <= din0[b*8 +: 8];
                    end
                end
            end else begin
                dout0 <= mem[addr0];
            end
        end
    end

    always @(posedge clk1) begin
        if (!csb1) begin
            dout1 <= mem[addr1];
        end
    end
endmodule

`ifdef USE_CF_SRAM_1024X32
// Clean-room Apache-2.0 behavioral simulation stub for CF_SRAM_1024x32
// (1024 x 32-bit 1RW write-through; strictly sim-only — NEVER committed
// proprietary vendor HDL).
module CF_SRAM_1024x32 (
`ifdef USE_POWER_PINS
    input  wire        vgnd,
    input  wire        vnb,
    input  wire        vpb,
    input  wire        vpwra,
    input  wire        vpwrm,
    input  wire        vpwrp,
`endif
    input  wire        CLKin,
    input  wire        EN,
    input  wire        R_WB,
    input  wire [31:0] BEN,
    input  wire [9:0]  AD,
    input  wire [31:0] DI,
    output reg  [31:0] DO,
    input  wire        TM,
    input  wire        SM,
    input  wire        WLBI,
    input  wire        WLOFF,
    input  wire        ScanInCC,
    input  wire        ScanInDL,
    input  wire        ScanInDR,
    output wire        ScanOutCC,
    input  wire        vpwrac,
    input  wire        vpwrpc
);
    reg [31:0] mem [0:1023];
    integer    bi;

    assign ScanOutCC = 1'b0;

    always @(posedge CLKin) begin
        if (EN) begin
            if (!R_WB) begin
                for (bi = 0; bi < 32; bi = bi + 1) begin
                    if (BEN[bi]) begin
                        mem[AD][bi] <= DI[bi];
                    end
                end
                DO <= (DI & BEN) | (mem[AD] & ~BEN);
            end else begin
                DO <= mem[AD];
            end
        end
    end

    /* verilator lint_off UNUSEDSIGNAL */
    wire _unused_cf = TM ^ SM ^ WLBI ^ WLOFF ^ ScanInCC ^ ScanInDL ^ ScanInDR ^ vpwrac ^ vpwrpc;
    /* verilator lint_on UNUSEDSIGNAL */
endmodule
`endif

module sky130_analog_subsystem_top (
`ifdef USE_POWER_PINS
    inout  wire        vdda1,
    inout  wire        vssa1,
`endif
    inout  wire        afe_in_p,
    inout  wire        afe_in_n,
    inout  wire        vbg_ref_out,
    inout  wire        afe_rld_out,
    inout  wire        afe_vcm_buf,
    inout  wire        afe_cal_in,
    inout  wire        afe_pga_out_mon,
    inout  wire        afe_lpf_out_mon,
    inout  wire        afe_ibias_ext,
    inout  wire        afe_bypass_p,
    inout  wire        ldo_vout_mon,
    input  wire        afe_en,
    input  wire        pga_gain_sel,
    input  wire        rld_en,
    input  wire        afe_bypass,
    input  wire        afe_bypass_n,
    input  wire [1:0]  cal_mux_sel,
    input  wire        ldo_en,
    input  wire        bias_en,
    input  wire [3:0]  bias_trim,
    input  wire [3:0]  bgr_trim,
    input  wire [3:0]  ldo_trim,
    input  wire        adc_en,
    input  wire        adc_start,
    input  wire        adc_clk,
    output reg         adc_eoc,
    output reg  [11:0] adc_data,
    output wire        clip_flag,
    output wire        lead_off_flag,
    output wire        por_ok,
    output wire        bgr_ok
);
    // Realistic analog status defaults:
    //   - por_ok=1 once VDDA1 is up
    //   - windowed bgr_ok=1 ONLY when bias_en=1 (mirrors real u_sup/u_bgr closed loop)
    assign clip_flag     = 1'b0;
    assign lead_off_flag = 1'b0;
    assign por_ok        = 1'b1;
    assign bgr_ok        = bias_en;

    // Realistic SAR ADC + u_sup latch model:
    //   - Catches 1-pclk adc_start pulse only when adc_en==1 && !adc_eoc
    //   - Holds adc_eoc HIGH after conversion until adc_en pulses LOW (models real
    //     sar_10b + u_sup sticky-EOC behavior so DV proves analog_ctrl_if re-arm!)
    //   - Increments sample_idx across conversions so back-to-back reads return
    //     distinct codes (0x5A0, 0x5A1, ... or 0x320, 0x321, ...).
    reg [2:0] conv_cnt;
    reg       converting;
    reg [1:0] sample_idx;

    initial begin
        adc_eoc    = 1'b0;
        adc_data   = 12'd0;
        conv_cnt   = 3'd0;
        converting = 1'b0;
        sample_idx = 2'd0;
    end

    /* verilator lint_off SYNCASYNCNET */
    always @(posedge adc_clk or posedge adc_start or negedge adc_en) begin
        if (!adc_en) begin
            adc_eoc    <= 1'b0;
            conv_cnt   <= 3'd0;
            converting <= 1'b0;
        end else if (adc_start) begin
            if (!converting && !adc_eoc) begin
                converting <= 1'b1;
                conv_cnt   <= 3'd2;
            end
        end else if (converting) begin
            if (conv_cnt == 3'd0) begin
                converting <= 1'b0;
                adc_eoc    <= 1'b1;
                adc_data   <= pga_gain_sel ? (12'h5A0 + {10'd0, sample_idx})
                                           : (12'h320 + {10'd0, sample_idx});
                sample_idx <= sample_idx + 2'd1;
            end else begin
                conv_cnt <= conv_cnt - 3'd1;
            end
        end
    end
    /* verilator lint_on SYNCASYNCNET */

    /* verilator lint_off UNUSEDSIGNAL */
    wire _unused_ana = afe_en ^ rld_en ^ afe_bypass ^ afe_bypass_n ^
                       (^cal_mux_sel) ^ ldo_en ^
                       (^bias_trim) ^ (^bgr_trim) ^ (^ldo_trim) ^
                       afe_in_p ^ afe_in_n ^ vbg_ref_out ^ afe_rld_out ^
                       afe_vcm_buf ^ afe_cal_in ^ afe_pga_out_mon ^
                       afe_lpf_out_mon ^ afe_ibias_ext ^ afe_bypass_p ^ ldo_vout_mon;
    /* verilator lint_on UNUSEDSIGNAL */
endmodule

/* verilator lint_on DECLFILENAME */
`endif
`default_nettype wire
