// SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
// SPDX-License-Identifier: Apache-2.0
`timescale 1ns/1ps
`default_nettype none
// =============================================================================
// wishbone_apb_bridge.v — Caravel/Caravan Wishbone B4 Classic Slave to APB3 Master
// =============================================================================
//
// Translates 32-bit Caravel/Caravan Wishbone B4 classic transactions to 32-bit
// AMBA APB3 master cycles with byte-strobe (`pstrb`), slave-error propagation
// (`pslverr` -> `wbs_err_o`), and programmable slave-hang timeout protection
// (`cfg_timeout_i` -> clean APB abort + `wbs_err_o` + `timeout_flag_o`).
//
// Caravan / Caravel Bus Non-Hang Mode (`ACK_ON_ERR = 1'b1`):
//   Official Caravel/Caravan `user_analog_project_wrapper` has NO `wbs_err_o`
//   port back to the Management SoC Wishbone master. When `ACK_ON_ERR = 1'b1`,
//   any APB `pslverr` or slave-hang timeout still asserts a single-cycle
//   `wbs_ack_o = 1'b1` (returning `ERR_RDATA` on reads) together with
//   `wbs_err_o = 1'b1` so the Management CPU never hangs, while internal
//   sticky error status / `user_irq[2]` / LA capture the fault cleanly.
//   Default `ACK_ON_ERR = 1'b0` preserves classic Wishbone B4 mutually
//   exclusive `wbs_ack_o` / `wbs_err_o` signaling.
//
// Pure synthesizable Verilog-2001 (SKY130 / Verilator / Icarus / Yosys clean).
// =============================================================================
module wishbone_apb_bridge #(
    parameter [15:0] DEFAULT_TIMEOUT = 16'd256,
    parameter [0:0]  ACK_ON_ERR      = 1'b0,
    parameter [31:0] ERR_RDATA       = 32'hDEAD_BEEF
)(
    input  wire        wb_clk_i,
    input  wire        wb_rst_i,

    // Wishbone B4 classic slave interface
    input  wire        wbs_stb_i,
    input  wire        wbs_cyc_i,
    input  wire        wbs_we_i,
    input  wire [3:0]  wbs_sel_i,
    input  wire [31:0] wbs_adr_i,
    input  wire [31:0] wbs_dat_i,
    output reg         wbs_ack_o,
    output reg  [31:0] wbs_dat_o,
    output reg         wbs_err_o,

    // Programmable slave-hang timeout (0 selects DEFAULT_TIMEOUT)
    input  wire [15:0] cfg_timeout_i,
    output reg         timeout_flag_o,

    // AMBA APB3 master interface (with APB4-compatible PSTRB byte enables)
    output reg  [31:0] paddr,
    output reg         psel,
    output reg         penable,
    output reg         pwrite,
    output reg  [31:0] pwdata,
    output reg  [3:0]  pstrb,
    input  wire [31:0] prdata,
    input  wire        pready,
    input  wire        pslverr
);

    localparam [1:0]
        ST_IDLE   = 2'd0,
        ST_SETUP  = 2'd1,
        ST_ACCESS = 2'd2,
        ST_RESP   = 2'd3;

    reg [1:0]  state;
    reg [15:0] timeout_cnt;
    reg        wb_aborted;

    wire [15:0] eff_timeout = (cfg_timeout_i != 16'd0) ? cfg_timeout_i :
                              ((DEFAULT_TIMEOUT != 16'd0) ? DEFAULT_TIMEOUT : 16'd1);
    wire [15:0] timeout_last = eff_timeout - 16'd1;
    wire        wb_req_valid = wbs_cyc_i && wbs_stb_i;

    always @(posedge wb_clk_i) begin
        if (wb_rst_i) begin
            state          <= ST_IDLE;
            wbs_ack_o      <= 1'b0;
            wbs_dat_o      <= 32'd0;
            wbs_err_o      <= 1'b0;
            timeout_flag_o <= 1'b0;
            paddr          <= 32'd0;
            psel           <= 1'b0;
            penable        <= 1'b0;
            pwrite         <= 1'b0;
            pwdata         <= 32'd0;
            pstrb          <= 4'd0;
            timeout_cnt    <= 16'd0;
            wb_aborted     <= 1'b0;
        end else begin
            // Default single-cycle response pulses
            wbs_ack_o      <= 1'b0;
            wbs_err_o      <= 1'b0;
            timeout_flag_o <= 1'b0;

            case (state)
                ST_IDLE: begin
                    psel        <= 1'b0;
                    penable     <= 1'b0;
                    timeout_cnt <= 16'd0;
                    wb_aborted  <= 1'b0;
                    if (wb_req_valid) begin
                        paddr   <= wbs_adr_i;
                        pwrite  <= wbs_we_i;
                        pwdata  <= wbs_dat_i;
                        pstrb   <= wbs_we_i ? wbs_sel_i : 4'b0000;
                        psel    <= 1'b1;
                        penable <= 1'b0;
                        state   <= ST_SETUP;
                    end
                end

                ST_SETUP: begin
                    // APB3 mandates SETUP -> ACCESS on the next clock edge
                    psel        <= 1'b1;
                    penable     <= 1'b1;
                    timeout_cnt <= 16'd0;
                    if (!wb_req_valid) begin
                        wb_aborted <= 1'b1;
                    end
                    state <= ST_ACCESS;
                end

                ST_ACCESS: begin
                    if (!wb_req_valid) begin
                        wb_aborted <= 1'b1;
                    end

                    if (pready) begin
                        psel    <= 1'b0;
                        penable <= 1'b0;
                        if (!pwrite) begin
                            wbs_dat_o <= (ACK_ON_ERR && pslverr) ? ERR_RDATA : prdata;
                        end
                        if (!wb_aborted && wb_req_valid) begin
                            wbs_ack_o <= ACK_ON_ERR ? 1'b1 : ~pslverr;
                            wbs_err_o <= pslverr;
                            state     <= ST_RESP;
                        end else begin
                            state <= ST_IDLE;
                        end
                    end else if (timeout_cnt >= timeout_last) begin
                        // Slave hung: cleanly abort APB and report Wishbone error
                        psel           <= 1'b0;
                        penable        <= 1'b0;
                        timeout_flag_o <= 1'b1;
                        if (!pwrite && ACK_ON_ERR) begin
                            wbs_dat_o <= ERR_RDATA;
                        end
                        if (!wb_aborted && wb_req_valid) begin
                            wbs_ack_o <= ACK_ON_ERR;
                            wbs_err_o <= 1'b1;
                            state     <= ST_RESP;
                        end else begin
                            state <= ST_IDLE;
                        end
                    end else begin
                        timeout_cnt <= timeout_cnt + 16'd1;
                    end
                end

                ST_RESP: begin
                    // Response pulse completes on this edge; return cleanly to IDLE
                    psel       <= 1'b0;
                    penable    <= 1'b0;
                    wb_aborted <= 1'b0;
                    state      <= ST_IDLE;
                end

                default: begin
                    psel       <= 1'b0;
                    penable    <= 1'b0;
                    wb_aborted <= 1'b0;
                    state      <= ST_IDLE;
                end
            endcase
        end
    end

endmodule
`default_nettype wire
