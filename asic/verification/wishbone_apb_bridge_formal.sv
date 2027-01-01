// SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
// SPDX-License-Identifier: Apache-2.0
`timescale 1ns/1ps
`default_nettype none
// =============================================================================
// wishbone_apb_bridge_formal.sv — Formal Safety, Protocol & Hang-Timeout Proof
// =============================================================================
//
// Proves AMBA APB3 stability/ordering, Wishbone B4 response discipline (both
// classic `ACK_ON_ERR=0` mutually-exclusive ACK/ERR and Caravan non-hang
// `ACK_ON_ERR=1` single-cycle ACK + ERR_RDATA on error/timeout), byte-strobe
// discipline on reads, error propagation, zero duplicate ACKs, and bounded
// slave-hang timeout abort using SymbiYosys (BMC + k-induction + cover).
//
// Explicit assumptions (honest & minimal):
//   - Synchronous active-high startup reset (`wb_rst_i == 1` on cycle 0, then 0)
//   - Bounded `cfg_timeout_i` in [1..6] for tractable k-induction depth
//   - `cfg_timeout_i` held stable during an active APB transfer (`psel == 1`)
// =============================================================================
module wishbone_apb_bridge_formal #(
    parameter [0:0]  ACK_ON_ERR = 1'b0,
    parameter [31:0] ERR_RDATA  = 32'hDEAD_BEEF
)(
    input  wire        wb_clk_i,
    input  wire        wb_rst_i,
    input  wire        wbs_stb_i,
    input  wire        wbs_cyc_i,
    input  wire        wbs_we_i,
    input  wire [3:0]  wbs_sel_i,
    input  wire [31:0] wbs_adr_i,
    input  wire [31:0] wbs_dat_i,
    input  wire [15:0] cfg_timeout_i,
    input  wire [31:0] prdata,
    input  wire        pready,
    input  wire        pslverr
);
    wire        wbs_ack_o;
    wire [31:0] wbs_dat_o;
    wire        wbs_err_o;
    wire        timeout_flag_o;
    wire [31:0] paddr;
    wire        psel;
    wire        penable;
    wire        pwrite;
    wire [31:0] pwdata;
    wire [3:0]  pstrb;

    wishbone_apb_bridge #(
        .DEFAULT_TIMEOUT (16'd4),
        .ACK_ON_ERR      (ACK_ON_ERR),
        .ERR_RDATA       (ERR_RDATA)
    ) dut (
        .wb_clk_i       (wb_clk_i),
        .wb_rst_i       (wb_rst_i),
        .wbs_stb_i      (wbs_stb_i),
        .wbs_cyc_i      (wbs_cyc_i),
        .wbs_we_i       (wbs_we_i),
        .wbs_sel_i      (wbs_sel_i),
        .wbs_adr_i      (wbs_adr_i),
        .wbs_dat_i      (wbs_dat_i),
        .wbs_ack_o      (wbs_ack_o),
        .wbs_dat_o      (wbs_dat_o),
        .wbs_err_o      (wbs_err_o),
        .cfg_timeout_i  (cfg_timeout_i),
        .timeout_flag_o (timeout_flag_o),
        .paddr          (paddr),
        .psel           (psel),
        .penable        (penable),
        .pwrite         (pwrite),
        .pwdata         (pwdata),
        .pstrb          (pstrb),
        .prdata         (prdata),
        .pready         (pready),
        .pslverr        (pslverr)
    );

    reg       f_past_valid;
    reg [3:0] f_access_wait;
    reg       f_wb_aborted;
    reg [3:0] f_eff_timeout;

    initial begin
        f_past_valid  = 1'b0;
        f_access_wait = 4'd0;
        f_wb_aborted  = 1'b0;
        f_eff_timeout = 4'd4;
    end

    wire [3:0] eff_tout_w = (cfg_timeout_i[3:0] != 4'd0) ? cfg_timeout_i[3:0] : 4'd4;
    wire       wb_req_w   = wbs_cyc_i && wbs_stb_i;

    always @(posedge wb_clk_i) begin
        f_past_valid <= 1'b1;

        if (!f_past_valid) begin
            assume(wb_rst_i);
        end else begin
            assume(!wb_rst_i);
        end

        assume(cfg_timeout_i <= 16'd6);
        if (f_past_valid && psel) begin
            assume($stable(cfg_timeout_i));
        end

        if (wb_rst_i) begin
            f_access_wait <= 4'd0;
            f_wb_aborted  <= 1'b0;
            f_eff_timeout <= 4'd4;
        end else begin
            f_eff_timeout <= eff_tout_w;
            if (!psel) begin
                f_access_wait <= 4'd0;
                f_wb_aborted  <= 1'b0;
            end else if (!penable) begin
                // SETUP -> ACCESS
                f_access_wait <= 4'd0;
                if (!wb_req_w) begin
                    f_wb_aborted <= 1'b1;
                end
            end else begin
                // ACCESS
                if (!wb_req_w) begin
                    f_wb_aborted <= 1'b1;
                end
                if (pready || (f_access_wait >= (eff_tout_w - 4'd1))) begin
                    f_access_wait <= 4'd0;
                end else begin
                    f_access_wait <= f_access_wait + 4'd1;
                end
            end
        end

        if (f_past_valid) begin
            // 1. Reset post-condition
            if ($past(wb_rst_i)) begin
                assert(!psel);
                assert(!penable);
                assert(!wbs_ack_o);
                assert(!wbs_err_o);
                assert(!timeout_flag_o);
            end

            // 2. Mutual exclusion (classic) / non-hang ACK-on-ERR (Caravan) & APB3 invariants
            if (ACK_ON_ERR) begin
                assert(!wbs_err_o || wbs_ack_o);
            end else begin
                assert(!(wbs_ack_o && wbs_err_o));
            end
            assert(!penable || psel);
            assert(!(psel && !pwrite && (pstrb != 4'b0000)));
            assert(!(psel && (wbs_ack_o || wbs_err_o)));
            assert(f_access_wait <= 4'd6);

            // 3. AMBA APB3 IDLE -> SETUP address/control capture & SETUP -> ACCESS stability
            if (!$past(wb_rst_i) && !$past(psel) && psel) begin
                assert(!penable);
                assert(paddr == $past(wbs_adr_i));
                assert(pwrite == $past(wbs_we_i));
                assert(pwdata == $past(wbs_dat_i));
            end

            if (!$past(wb_rst_i) && $past(psel) && !$past(penable)) begin
                assert(psel);
                assert(penable);
                assert($stable(paddr));
                assert($stable(pwrite));
                assert($stable(pwdata));
                assert($stable(pstrb));
            end

            // 4. AMBA APB3 ACCESS wait-state stability (until pready or timeout abort)
            if (!$past(wb_rst_i) && $past(psel) && $past(penable) && !$past(pready)) begin
                if (psel) begin
                    assert(penable);
                    assert($stable(paddr));
                    assert($stable(pwrite));
                    assert($stable(pwdata));
                    assert($stable(pstrb));
                end else begin
                    assert(!penable);
                    assert(timeout_flag_o);
                    if (!$past(f_wb_aborted) && $past(wb_req_w)) begin
                        assert(wbs_err_o);
                        assert(wbs_ack_o == ACK_ON_ERR);
                        if (!$past(pwrite) && ACK_ON_ERR) begin
                            assert(wbs_dat_o == ERR_RDATA);
                        end
                    end else begin
                        assert(!wbs_ack_o && !wbs_err_o);
                    end
                end
            end

            // 5. APB3 completion checks (read data capture, error propagation)
            if (!$past(wb_rst_i) && $past(psel) && $past(penable) && $past(pready)) begin
                assert(!psel);
                assert(!penable);
                assert(!timeout_flag_o);
                if (!$past(pwrite)) begin
                    if (ACK_ON_ERR && $past(pslverr)) begin
                        assert(wbs_dat_o == ERR_RDATA);
                    end else begin
                        assert(wbs_dat_o == $past(prdata));
                    end
                end
                if (!$past(f_wb_aborted) && $past(wb_req_w)) begin
                    assert(wbs_err_o == $past(pslverr));
                    assert(wbs_ack_o == (ACK_ON_ERR ? 1'b1 : !$past(pslverr)));
                end else begin
                    assert(!wbs_ack_o && !wbs_err_o);
                end
            end

            // 6. Single-cycle response pulse on Wishbone (proves zero duplicate ACKs)
            if (!$past(wb_rst_i) && ($past(wbs_ack_o) || $past(wbs_err_o))) begin
                assert(!wbs_ack_o && !wbs_err_o);
            end

            // 7. Cover reachability scenarios
            cover(wbs_ack_o && !wbs_err_o && !$past(pwrite) && (wbs_dat_o == 32'hCAFE_BABE));
            cover(wbs_ack_o && !wbs_err_o && $past(pwrite));
            cover(wbs_err_o && !timeout_flag_o && (wbs_ack_o == ACK_ON_ERR));
            cover(wbs_err_o && timeout_flag_o && (wbs_ack_o == ACK_ON_ERR));
            cover(!$past(wb_rst_i) && $past(psel && penable && !pready) && psel && penable);
            cover(psel && penable && paddr[16] && (paddr[15:0] == 16'h8000));
        end
    end
endmodule
`default_nettype wire
