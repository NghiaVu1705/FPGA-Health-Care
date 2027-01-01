// SPDX-FileCopyrightText: 2026 Vu Hieu Nghia
// SPDX-License-Identifier: MIT
`timescale 1ns/1ps

// =============================================================================
// watchdog_timer.v — APB3 Windowed Watchdog Timer (SKY130 / FPGA synthesizable)
// Base offset contract: 0x0100
//
// Register Map (word-aligned, 32-bit APB3):
//   0x00 CTRL       : [0]=en, [1]=irq_en, [2]=reset_en, [3]=lock (RW1S; once 1,
//                     CTRL/LOAD/WINDOW_MIN writes are ignored until reset)
//   0x04 LOAD       : 32-bit reload value (default DEFAULT_LOAD = 32'h0001_0000)
//   0x08 VALUE      : RO current 32-bit down-counter
//   0x0C KICK       : WO magic key 32'h5A5A_A5A5 reloads counter; if enabled and
//                     WINDOW_MIN > 0 and VALUE > WINDOW_MIN, triggers early-kick
//                     fault (early_kick_err + timeout_irq + reset if reset_en)
//   0x10 STATUS     : [0]=timeout_irq (W1C), [1]=wdt_reset_latched (W1C),
//                     [2]=active (RO), [3]=early_kick_err (W1C)
//   0x14 WINDOW_MIN : 32-bit minimum countdown threshold before kick (0=disabled)
//
// APB3 behavior:
//   - pready is always 1'b1 (zero wait states).
//   - pslverr asserts during ACCESS (psel && penable) for unmapped paddr.
// =============================================================================
module watchdog_timer #(
    parameter [31:0] DEFAULT_LOAD       = 32'h0001_0000,
    parameter [3:0]  RESET_PULSE_CYCLES = 4'd4
)(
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

    input  wire        hw_kick_i,
    output wire        wdt_irq_o,
    output wire        wdt_reset_o
);

    localparam [7:0] ADDR_CTRL       = 8'h00;
    localparam [7:0] ADDR_LOAD       = 8'h04;
    localparam [7:0] ADDR_VALUE      = 8'h08;
    localparam [7:0] ADDR_KICK       = 8'h0C;
    localparam [7:0] ADDR_STATUS     = 8'h10;
    localparam [7:0] ADDR_WINDOW_MIN = 8'h14;

    localparam [31:0] KICK_MAGIC     = 32'h5A5A_A5A5;

    // Control registers
    reg        en_r;
    reg        irq_en_r;
    reg        reset_en_r;
    reg        lock_r;
    reg [31:0] load_r;
    reg [31:0] value_r;
    reg [31:0] window_min_r;

    // Status registers
    reg        timeout_irq_r;
    reg        wdt_reset_latched_r;
    reg        early_kick_err_r;
    reg [3:0]  reset_pulse_cnt_r;

    // Hardware kick rising-edge detector
    reg        hw_kick_d_r;
    wire       hw_kick_rise;

    // APB decode
    wire       apb_access;
    wire       apb_write;
    reg        addr_valid;

    wire       sw_kick_valid;
    wire       any_kick;
    wire       early_kick_hit;

    assign pready     = 1'b1;
    assign apb_access = psel && penable;
    assign apb_write  = apb_access && pwrite;
    assign pslverr    = apb_access && !addr_valid;

    assign hw_kick_rise   = hw_kick_i && !hw_kick_d_r;
    assign sw_kick_valid  = apb_write && (paddr == ADDR_KICK) && (pwdata == KICK_MAGIC);
    assign any_kick       = sw_kick_valid || hw_kick_rise;
    assign early_kick_hit = en_r && (window_min_r != 32'd0) && (value_r > window_min_r);

    assign wdt_irq_o   = timeout_irq_r && irq_en_r;
    assign wdt_reset_o = (reset_pulse_cnt_r != 4'd0);

    // Combinational APB read mux and address decode
    always @(*) begin
        addr_valid = 1'b1;
        prdata     = 32'd0;
        case (paddr)
            ADDR_CTRL: begin
                prdata = {28'd0, lock_r, reset_en_r, irq_en_r, en_r};
            end
            ADDR_LOAD: begin
                prdata = load_r;
            end
            ADDR_VALUE: begin
                prdata = value_r;
            end
            ADDR_KICK: begin
                prdata = 32'd0;
            end
            ADDR_STATUS: begin
                prdata = {28'd0, early_kick_err_r, en_r, wdt_reset_latched_r, timeout_irq_r};
            end
            ADDR_WINDOW_MIN: begin
                prdata = window_min_r;
            end
            default: begin
                addr_valid = 1'b0;
                prdata     = 32'd0;
            end
        endcase
    end

    // Synchronous state & counter logic (APB3 active-low presetn)
    always @(posedge pclk) begin
        if (!presetn) begin
            en_r                <= 1'b0;
            irq_en_r            <= 1'b0;
            reset_en_r          <= 1'b0;
            lock_r              <= 1'b0;
            load_r              <= DEFAULT_LOAD;
            value_r             <= DEFAULT_LOAD;
            window_min_r        <= 32'd0;
            timeout_irq_r       <= 1'b0;
            wdt_reset_latched_r <= 1'b0;
            early_kick_err_r    <= 1'b0;
            reset_pulse_cnt_r   <= 4'd0;
            hw_kick_d_r         <= 1'b0;
        end else begin
            hw_kick_d_r <= hw_kick_i;

            // Reset pulse countdown
            if (reset_pulse_cnt_r != 4'd0) begin
                reset_pulse_cnt_r <= reset_pulse_cnt_r - 4'd1;
            end

            // W1C status clearing (hardware events below take priority)
            if (apb_write && (paddr == ADDR_STATUS)) begin
                if (pwdata[0]) timeout_irq_r       <= 1'b0;
                if (pwdata[1]) wdt_reset_latched_r <= 1'b0;
                if (pwdata[3]) early_kick_err_r    <= 1'b0;
            end

            // Register writes (protected by lock_r for CTRL, LOAD, WINDOW_MIN)
            if (apb_write) begin
                case (paddr)
                    ADDR_CTRL: begin
                        if (!lock_r) begin
                            en_r       <= pwdata[0];
                            irq_en_r   <= pwdata[1];
                            reset_en_r <= pwdata[2];
                            if (pwdata[3]) begin
                                lock_r <= 1'b1;
                            end
                            // Reload counter cleanly on 0 -> 1 enable transition
                            if (!en_r && pwdata[0]) begin
                                value_r <= load_r;
                            end
                        end
                    end
                    ADDR_LOAD: begin
                        if (!lock_r) begin
                            load_r <= pwdata;
                            if (!en_r) begin
                                value_r <= pwdata;
                            end
                        end
                    end
                    ADDR_WINDOW_MIN: begin
                        if (!lock_r) begin
                            window_min_r <= pwdata;
                        end
                    end
                    default: begin
                        // KICK and STATUS handled separately
                    end
                endcase
            end

            // Counter & kick engine
            if (any_kick) begin
                value_r <= load_r;
                if (early_kick_hit) begin
                    early_kick_err_r <= 1'b1;
                    timeout_irq_r    <= 1'b1;
                    if (reset_en_r) begin
                        wdt_reset_latched_r <= 1'b1;
                        reset_pulse_cnt_r   <= (RESET_PULSE_CYCLES == 4'd0) ? 4'd1 : RESET_PULSE_CYCLES;
                    end
                end
            end else if (en_r) begin
                if (value_r == 32'd0) begin
                    timeout_irq_r <= 1'b1;
                    value_r       <= load_r;
                    if (reset_en_r) begin
                        wdt_reset_latched_r <= 1'b1;
                        reset_pulse_cnt_r   <= (RESET_PULSE_CYCLES == 4'd0) ? 4'd1 : RESET_PULSE_CYCLES;
                    end
                end else begin
                    value_r <= value_r - 32'd1;
                end
            end
        end
    end

endmodule
