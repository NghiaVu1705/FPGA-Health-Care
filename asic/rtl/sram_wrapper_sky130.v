// SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
// SPDX-License-Identifier: Apache-2.0
`timescale 1ns/1ps
`default_nettype none
// =============================================================================
// sram_wrapper_sky130.v — Parameterized Dual-Backend SKY130 SRAM Wrapper
// =============================================================================
//
// Parameterized synchronous SRAM wrapper supporting:
//   - Arbitrary word depth (`ADDR_WIDTH`, e.g., 9 -> 2 KiB, 13 -> 32 KiB)
//   - Byte write enables (`wmask0[NUM_WMASKS-1:0]`)
//   - 1-port (1RW, `NUM_PORTS=1`) or 2-port (1RW + 1R, `NUM_PORTS=2`)
//   - `BACKEND = 0`: Synthesizable behavioral / FPGA-inferred synchronous RAM
//   - `BACKEND = 1`: Banked SKY130 OpenRAM 2 KiB (`sky130_sram_2kbyte_1rw1r_32x512_8`)
//                    wrapper (`ADDR_WIDTH >= 9`, `DATA_WIDTH == 32`).
//                    Define `USE_SKY130_OPENRAM_MACRO` when linking the real
//                    SKY130 OpenRAM macro (or blackbox stub for pre-layout STA).
//   - `BACKEND = 2`: ChipFoundry `CF_SRAM_1024x32` (4 KiB, 1024x32 1RW
//                    write-through) adapter (`DATA_WIDTH == 32`, `NUM_PORTS == 1`).
//                    Define `USE_CF_SRAM_1024X32_MACRO` when linking the IPM-
//                    installed proprietary macro outside git; defaults to a
//                    clean-room behavioral write-through model for RTL sim.
//
// Explicitly parameterized for non-AI scratch/BIST buffers AND AI 32 KiB+
// tile SRAM sensitivity analysis without hardcoding legacy 10 KiB sizing.
// =============================================================================
module sram_wrapper_sky130 #(
    parameter integer ADDR_WIDTH = 9,   // 9 -> 512x32b = 2 KiB; 10 -> 4 KiB; 13 -> 32 KiB
    parameter integer DATA_WIDTH = 32,
    parameter integer NUM_WMASKS = DATA_WIDTH / 8,
    parameter integer NUM_PORTS  = 2,   // 1 = 1RW, 2 = 1RW1R
    parameter integer BACKEND    = 0    // 0 = behavioral/FPGA, 1 = OpenRAM banked, 2 = CF_SRAM_1024x32
)(
    // Port 0: Read / Write (synchronous to clk0)
    input  wire                  clk0,
    input  wire                  csb0,    // Active-low chip select
    input  wire                  web0,    // Active-low write enable (0=write, 1=read)
    input  wire [NUM_WMASKS-1:0] wmask0,  // Active-high per-byte write mask
    input  wire [ADDR_WIDTH-1:0] addr0,
    input  wire [DATA_WIDTH-1:0] din0,
    output wire [DATA_WIDTH-1:0] dout0,

    // Port 1: Read-only (synchronous to clk1, active when NUM_PORTS == 2)
    input  wire                  clk1,
    input  wire                  csb1,    // Active-low chip select
    input  wire [ADDR_WIDTH-1:0] addr1,
    output wire [DATA_WIDTH-1:0] dout1
);

    localparam integer DEPTH     = (1 << ADDR_WIDTH);
    localparam integer BANK_AW   = 9; // 512 x 32-bit = 2 KiB per macro bank
    localparam integer NUM_BANKS = (ADDR_WIDTH > BANK_AW) ? (1 << (ADDR_WIDTH - BANK_AW)) : 1;
    localparam integer BANK_SELW = (ADDR_WIDTH > BANK_AW) ? (ADDR_WIDTH - BANK_AW) : 1;

    generate
        if (BACKEND == 0) begin : g_behav
            reg [DATA_WIDTH-1:0] mem [0:DEPTH-1];
            reg [DATA_WIDTH-1:0] dout0_r;
            integer b;

            always @(posedge clk0) begin
                if (!csb0) begin
                    if (!web0) begin
                        for (b = 0; b < NUM_WMASKS; b = b + 1) begin
                            if (wmask0[b]) begin
                                mem[addr0][b*8 +: 8] <= din0[b*8 +: 8];
                            end
                        end
                    end else begin
                        dout0_r <= mem[addr0];
                    end
                end
            end

            assign dout0 = dout0_r;

            if (NUM_PORTS >= 2) begin : g_port1_behav
                reg [DATA_WIDTH-1:0] dout1_r;
                always @(posedge clk1) begin
                    if (!csb1) begin
                        dout1_r <= mem[addr1];
                    end
                end
                assign dout1 = dout1_r;
            end else begin : g_port1_tieoff
                /* verilator lint_off UNUSEDSIGNAL */
                wire _unused_p1 = clk1 ^ csb1 ^ (^addr1);
                /* verilator lint_on UNUSEDSIGNAL */
                assign dout1 = {DATA_WIDTH{1'b0}};
            end
        end else if (BACKEND == 2) begin : g_cf_sram_1024x32
            // ChipFoundry CF_SRAM_1024x32 (1024 x 32-bit = 4 KiB, 1RW write-through)
            localparam integer CF_BANK_AW   = 10;
            localparam integer CF_NUM_BANKS = (ADDR_WIDTH > CF_BANK_AW) ? (1 << (ADDR_WIDTH - CF_BANK_AW)) : 1;
            localparam integer CF_SELW      = (ADDR_WIDTH > CF_BANK_AW) ? (ADDR_WIDTH - CF_BANK_AW) : 1;

            wire [CF_SELW-1:0]    cf_bank_sel0;
            wire [CF_BANK_AW-1:0] cf_bank_addr0;

            if (ADDR_WIDTH > CF_BANK_AW) begin : g_cf_multi_sel
                assign cf_bank_sel0  = addr0[ADDR_WIDTH-1:CF_BANK_AW];
                assign cf_bank_addr0 = addr0[CF_BANK_AW-1:0];
            end else if (ADDR_WIDTH == CF_BANK_AW) begin : g_cf_single_sel
                assign cf_bank_sel0  = 1'b0;
                assign cf_bank_addr0 = addr0;
            end else begin : g_cf_narrow_sel
                assign cf_bank_sel0  = 1'b0;
                assign cf_bank_addr0 = {{(CF_BANK_AW-ADDR_WIDTH){1'b0}}, addr0};
            end

            reg [CF_SELW-1:0] cf_bank_sel0_q;
            always @(posedge clk0) begin
                if (!csb0) begin
                    cf_bank_sel0_q <= cf_bank_sel0;
                end
            end

            wire [31:0] cf_ben32 = {
                {8{wmask0[3]}}, {8{wmask0[2]}}, {8{wmask0[1]}}, {8{wmask0[0]}}
            };
            wire [31:0] cf_bank_do [0:CF_NUM_BANKS-1];

            genvar cbi;
            for (cbi = 0; cbi < CF_NUM_BANKS; cbi = cbi + 1) begin : g_cf_bank
                /* verilator lint_off WIDTHTRUNC */
                localparam [CF_SELW-1:0] CF_BANK_ID = cbi;
                /* verilator lint_on WIDTHTRUNC */

                wire cf_en = !csb0 && (cf_bank_sel0 == CF_BANK_ID);

`ifdef USE_CF_SRAM_1024X32_MACRO
                /* verilator lint_off UNUSEDSIGNAL */
                wire cf_scan_out_unused;
                /* verilator lint_on UNUSEDSIGNAL */
                CF_SRAM_1024x32 u_cf_sram (
                    .CLKin     (clk0),
                    .EN        (cf_en),
                    .R_WB      (web0),
                    .BEN       (cf_ben32),
                    .AD        (cf_bank_addr0),
                    .DI        (din0[31:0]),
                    .DO        (cf_bank_do[cbi]),
                    .TM        (1'b0),
                    .SM        (1'b0),
                    .WLBI      (1'b0),
                    .WLOFF     (1'b0),
                    .ScanInCC  (1'b0),
                    .ScanInDL  (1'b0),
                    .ScanInDR  (1'b0),
                    .ScanOutCC (cf_scan_out_unused),
                    .vpwrac    (1'b1),
                    .vpwrpc    (1'b1)
                );
`else
                // Clean-room behavioral model matching CF_SRAM_1024x32 (1024x32 1RW write-through)
                reg [31:0] cf_mem [0:1023];
                reg [31:0] cf_do_r;
                integer    cb;

                always @(posedge clk0) begin
                    if (cf_en) begin
                        if (!web0) begin
                            for (cb = 0; cb < 32; cb = cb + 1) begin
                                if (cf_ben32[cb]) begin
                                    cf_mem[cf_bank_addr0][cb] <= din0[cb];
                                end
                            end
                            cf_do_r <= (din0[31:0] & cf_ben32) | (cf_mem[cf_bank_addr0] & ~cf_ben32);
                        end else begin
                            cf_do_r <= cf_mem[cf_bank_addr0];
                        end
                    end
                end
                assign cf_bank_do[cbi] = cf_do_r;
`endif
            end

            assign dout0 = cf_bank_do[cf_bank_sel0_q];
            assign dout1 = {DATA_WIDTH{1'b0}};
            /* verilator lint_off UNUSEDSIGNAL */
            wire _unused_cf_p1 = clk1 ^ csb1 ^ (^addr1);
            /* verilator lint_on UNUSEDSIGNAL */
        end else begin : g_sky130_banked
            // Banked 2 KiB SKY130 OpenRAM wrapper (512 x 32-bit per bank)
            wire [BANK_SELW-1:0] bank_sel0;
            wire [BANK_SELW-1:0] bank_sel1;
            wire [BANK_AW-1:0]   bank_addr0;
            wire [BANK_AW-1:0]   bank_addr1;

            if (ADDR_WIDTH > BANK_AW) begin : g_multi_sel
                assign bank_sel0  = addr0[ADDR_WIDTH-1:BANK_AW];
                assign bank_sel1  = addr1[ADDR_WIDTH-1:BANK_AW];
                assign bank_addr0 = addr0[BANK_AW-1:0];
                assign bank_addr1 = addr1[BANK_AW-1:0];
            end else if (ADDR_WIDTH == BANK_AW) begin : g_single_sel
                assign bank_sel0  = 1'b0;
                assign bank_sel1  = 1'b0;
                assign bank_addr0 = addr0;
                assign bank_addr1 = addr1;
            end else begin : g_narrow_sel
                assign bank_sel0  = 1'b0;
                assign bank_sel1  = 1'b0;
                assign bank_addr0 = {{(BANK_AW-ADDR_WIDTH){1'b0}}, addr0};
                assign bank_addr1 = {{(BANK_AW-ADDR_WIDTH){1'b0}}, addr1};
            end

            reg [BANK_SELW-1:0] bank_sel0_q;
            reg [BANK_SELW-1:0] bank_sel1_q;

            always @(posedge clk0) begin
                if (!csb0 && web0) begin
                    bank_sel0_q <= bank_sel0;
                end
            end

            if (NUM_PORTS >= 2) begin : g_p1_sel_reg
                always @(posedge clk1) begin
                    if (!csb1) begin
                        bank_sel1_q <= bank_sel1;
                    end
                end
            end else begin : g_p1_sel_tie
                always @(posedge clk0) begin
                    bank_sel1_q <= {BANK_SELW{1'b0}};
                end
            end

            wire [DATA_WIDTH-1:0] bank_dout0 [0:NUM_BANKS-1];
            wire [DATA_WIDTH-1:0] bank_dout1 [0:NUM_BANKS-1];

            genvar bi;
            for (bi = 0; bi < NUM_BANKS; bi = bi + 1) begin : g_bank
                /* verilator lint_off WIDTHTRUNC */
                localparam [BANK_SELW-1:0] BANK_ID = bi;
                /* verilator lint_on WIDTHTRUNC */

                wire bank_csb0 = csb0 || (bank_sel0 != BANK_ID);
                wire bank_csb1 = (NUM_PORTS >= 2) ? (csb1 || (bank_sel1 != BANK_ID)) : 1'b1;

`ifdef USE_SKY130_OPENRAM_MACRO
                sky130_sram_2kbyte_1rw1r_32x512_8 u_macro (
                    .clk0   (clk0),
                    .csb0   (bank_csb0),
                    .web0   (web0),
                    .wmask0 (wmask0[3:0]),
                    .addr0  (bank_addr0),
                    .din0   (din0[31:0]),
                    .dout0  (bank_dout0[bi]),
                    .clk1   ((NUM_PORTS >= 2) ? clk1 : clk0),
                    .csb1   (bank_csb1),
                    .addr1  (bank_addr1),
                    .dout1  (bank_dout1[bi])
                );
`else
                // Bit-exact behavioral fallback matching 2 KiB OpenRAM bank timing
                reg [DATA_WIDTH-1:0] bmem [0:(1<<BANK_AW)-1];
                reg [DATA_WIDTH-1:0] bdout0_r;
                reg [DATA_WIDTH-1:0] bdout1_r;
                integer bb;

                always @(posedge clk0) begin
                    if (!bank_csb0) begin
                        if (!web0) begin
                            for (bb = 0; bb < NUM_WMASKS; bb = bb + 1) begin
                                if (wmask0[bb]) begin
                                    bmem[bank_addr0][bb*8 +: 8] <= din0[bb*8 +: 8];
                                end
                            end
                        end else begin
                            bdout0_r <= bmem[bank_addr0];
                        end
                    end
                end

                if (NUM_PORTS >= 2) begin : g_bfall_p1
                    always @(posedge clk1) begin
                        if (!bank_csb1) begin
                            bdout1_r <= bmem[bank_addr1];
                        end
                    end
                end else begin : g_bfall_p1_off
                    /* verilator lint_off UNUSEDSIGNAL */
                    wire _unused_bcsb1 = bank_csb1;
                    /* verilator lint_on UNUSEDSIGNAL */
                    always @(posedge clk0) begin
                        bdout1_r <= {DATA_WIDTH{1'b0}};
                    end
                end

                assign bank_dout0[bi] = bdout0_r;
                assign bank_dout1[bi] = bdout1_r;
`endif
            end

            assign dout0 = bank_dout0[bank_sel0_q];
            if (NUM_PORTS >= 2) begin : g_out1_en
                assign dout1 = bank_dout1[bank_sel1_q];
            end else begin : g_out1_off
                /* verilator lint_off UNUSEDSIGNAL */
                wire _unused_p1_b = clk1 ^ csb1 ^ (^addr1) ^ (^bank_addr1) ^ (^bank_sel1) ^ (^bank_sel1_q) ^ (^bank_dout1[0]);
                /* verilator lint_on UNUSEDSIGNAL */
                assign dout1 = {DATA_WIDTH{1'b0}};
            end
        end
    endgenerate

endmodule

`ifdef SKY130_SRAM_BLACKBOX_STUB
// Blackbox macro shell for Yosys/OpenSTA pre-layout wrapper synthesis when
// sky130_sram_2kbyte_1rw1r_32x512_8 Verilog/Liberty is not linked directly.
/* verilator lint_off DECLFILENAME */
/* verilator lint_off UNUSEDSIGNAL */
/* verilator lint_off UNDRIVEN */
(* blackbox *)
module sky130_sram_2kbyte_1rw1r_32x512_8 (
    input  wire        clk0,
    input  wire        csb0,
    input  wire        web0,
    input  wire [3:0]  wmask0,
    input  wire [8:0]  addr0,
    input  wire [31:0] din0,
    output wire [31:0] dout0,
    input  wire        clk1,
    input  wire        csb1,
    input  wire [8:0]  addr1,
    output wire [31:0] dout1
);
endmodule
/* verilator lint_on UNDRIVEN */
/* verilator lint_on UNUSEDSIGNAL */
/* verilator lint_on DECLFILENAME */
`endif
`default_nettype wire
