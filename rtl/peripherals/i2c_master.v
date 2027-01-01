// SPDX-FileCopyrightText: 2026 Vu Hieu Nghia
// SPDX-License-Identifier: MIT
`timescale 1ns/1ps

// =============================================================================
// i2c_master.v — APB3 Open-Drain I2C Master (SKY130 / FPGA synthesizable)
// Base offset contract: 0x0300
//
// Features:
//   - Split open-drain signals (no internal tristates): *_oe_o=1 pulls line low
//   - 2-FF input synchronizers on scl_i and sda_i (initialized high for idle bus)
//   - START, repeated START, STOP, byte WRITE (ACK/NACK capture), byte READ
//     (master ACK/NACK generation)
//   - Clock stretching (scl_i == 0 hold) with programmable TIMEOUT_CFG recovery
//   - Multi-master arbitration loss detection (arb_lost) with clean bus release
//
// Register Map (word-aligned, 32-bit APB3):
//   0x00 CTRL        : [0]=en, [15:8]=prescale (quarter-bit period = max(prescale,4)+1)
//   0x04 CMD         : [0]=start, [1]=stop, [2]=read, [3]=write,
//                      [4]=ack_nack (0=ACK, 1=NACK), [5]=go (W1 self-clearing)
//   0x08 STATUS      : [0]=busy (RO), [1]=rx_ack_err (W1C), [2]=arb_lost (W1C),
//                      [3]=done (W1C), [4]=timeout_err (W1C), [5]=bus_busy (RO)
//   0x0C TXDATA      : [7:0] RW transmit byte
//   0x10 RXDATA      : [7:0] RO received byte
//   0x14 TIMEOUT_CFG : [15:0] RW stretch timeout in pclk cycles (default 16'h0400)
//
// APB3 behavior:
//   - pready is always 1'b1.
//   - pslverr asserts during ACCESS (psel && penable) for unmapped paddr.
// =============================================================================
module i2c_master #(
    parameter [15:0] DEFAULT_TIMEOUT = 16'h0400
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

    input  wire        scl_i,
    output wire        scl_oe_o,
    input  wire        sda_i,
    output wire        sda_oe_o,
    output wire        irq_o
);

    localparam [7:0] ADDR_CTRL        = 8'h00;
    localparam [7:0] ADDR_CMD         = 8'h04;
    localparam [7:0] ADDR_STATUS      = 8'h08;
    localparam [7:0] ADDR_TXDATA      = 8'h0C;
    localparam [7:0] ADDR_RXDATA      = 8'h10;
    localparam [7:0] ADDR_TIMEOUT_CFG = 8'h14;

    // FSM states
    localparam [4:0] ST_IDLE        = 5'd0;
    localparam [4:0] ST_START_PREP  = 5'd1;
    localparam [4:0] ST_START_SCLH  = 5'd2;
    localparam [4:0] ST_START_FALL  = 5'd3;
    localparam [4:0] ST_START_SCLL  = 5'd4;
    localparam [4:0] ST_BIT_SETUP   = 5'd5;
    localparam [4:0] ST_BIT_SCLH    = 5'd6;
    localparam [4:0] ST_BIT_HIGH    = 5'd7;
    localparam [4:0] ST_BIT_SCLL    = 5'd8;
    localparam [4:0] ST_ACK_SETUP   = 5'd9;
    localparam [4:0] ST_ACK_SCLH    = 5'd10;
    localparam [4:0] ST_ACK_HIGH    = 5'd11;
    localparam [4:0] ST_ACK_SCLL    = 5'd12;
    localparam [4:0] ST_STOP_PREP   = 5'd13;
    localparam [4:0] ST_STOP_SCLH   = 5'd14;
    localparam [4:0] ST_STOP_HIGH   = 5'd15;
    localparam [4:0] ST_STOP_RISE   = 5'd16;

    // 2-FF input synchronizers (idle bus = 1)
    reg        scl_sync1_r;
    reg        scl_sync2_r;
    reg        sda_sync1_r;
    reg        sda_sync2_r;
    reg        sda_prev_r;

    // Control & data registers
    reg        en_r;
    reg [7:0]  prescale_r;
    reg [7:0]  txdata_r;
    reg [7:0]  rxdata_r;
    reg [15:0] timeout_cfg_r;

    // Active command flags
    reg        cmd_start_r;
    reg        cmd_stop_r;
    reg        cmd_read_r;
    reg        cmd_write_r;
    reg        cmd_ack_nack_r;

    // Status registers
    reg        rx_ack_err_r;
    reg        arb_lost_r;
    reg        done_r;
    reg        timeout_err_r;
    reg        bus_owned_r;
    reg        ext_bus_busy_r;

    // FSM & shift registers
    reg [4:0]  state_r;
    reg        scl_oe_r;
    reg        sda_oe_r;
    reg [7:0]  shift_r;
    reg [2:0]  bit_cnt_r;
    reg [7:0]  phase_cnt_r;
    reg [1:0]  settle_cnt_r;
    reg [15:0] stretch_cnt_r;

    // APB decode
    wire       apb_access;
    wire       apb_write;
    reg        addr_valid;
    wire       busy;
    wire       bus_busy;
    wire [7:0] q_ticks;
    wire       _unused_ok;

    assign _unused_ok = &{1'b0, pwdata[31:16]};

    assign pready     = 1'b1;
    assign apb_access = psel && penable;
    assign apb_write  = apb_access && pwrite;
    assign pslverr    = apb_access && !addr_valid;

    assign busy     = (state_r != ST_IDLE);
    assign bus_busy = bus_owned_r || ext_bus_busy_r;
    assign scl_oe_o = scl_oe_r;
    assign sda_oe_o = sda_oe_r;
    assign irq_o    = done_r || rx_ack_err_r || arb_lost_r || timeout_err_r;

    // Enforce minimum quarter-period >= 5 cycles so 2-FF sync settles cleanly
    assign q_ticks = (prescale_r < 8'd4) ? 8'd4 : prescale_r;

    // Combinational APB read mux
    always @(*) begin
        addr_valid = 1'b1;
        prdata     = 32'd0;
        case (paddr)
            ADDR_CTRL: begin
                prdata = {16'd0, prescale_r, 7'd0, en_r};
            end
            ADDR_CMD: begin
                prdata = {27'd0, cmd_ack_nack_r, cmd_write_r, cmd_read_r, cmd_stop_r, cmd_start_r};
            end
            ADDR_STATUS: begin
                prdata = {26'd0, bus_busy, timeout_err_r, done_r, arb_lost_r, rx_ack_err_r, busy};
            end
            ADDR_TXDATA: begin
                prdata = {24'd0, txdata_r};
            end
            ADDR_RXDATA: begin
                prdata = {24'd0, rxdata_r};
            end
            ADDR_TIMEOUT_CFG: begin
                prdata = {16'd0, timeout_cfg_r};
            end
            default: begin
                addr_valid = 1'b0;
                prdata     = 32'd0;
            end
        endcase
    end

    // Synchronous state machine and synchronizers
    always @(posedge pclk) begin
        if (!presetn) begin
            scl_sync1_r    <= 1'b1;
            scl_sync2_r    <= 1'b1;
            sda_sync1_r    <= 1'b1;
            sda_sync2_r    <= 1'b1;
            sda_prev_r     <= 1'b1;
            en_r           <= 1'b0;
            prescale_r     <= 8'd4;
            txdata_r       <= 8'd0;
            rxdata_r       <= 8'd0;
            timeout_cfg_r  <= DEFAULT_TIMEOUT;
            cmd_start_r    <= 1'b0;
            cmd_stop_r     <= 1'b0;
            cmd_read_r     <= 1'b0;
            cmd_write_r    <= 1'b0;
            cmd_ack_nack_r <= 1'b0;
            rx_ack_err_r   <= 1'b0;
            arb_lost_r     <= 1'b0;
            done_r         <= 1'b0;
            timeout_err_r  <= 1'b0;
            bus_owned_r    <= 1'b0;
            ext_bus_busy_r <= 1'b0;
            state_r        <= ST_IDLE;
            scl_oe_r       <= 1'b0;
            sda_oe_r       <= 1'b0;
            shift_r        <= 8'd0;
            bit_cnt_r      <= 3'd0;
            phase_cnt_r    <= 8'd0;
            settle_cnt_r   <= 2'd0;
            stretch_cnt_r  <= 16'd0;
        end else begin
            // 2-FF input synchronizers
            scl_sync1_r <= scl_i;
            scl_sync2_r <= scl_sync1_r;
            sda_sync1_r <= sda_i;
            sda_sync2_r <= sda_sync1_r;
            sda_prev_r  <= sda_sync2_r;

            // Bus-busy edge monitor
            if (scl_sync2_r && sda_prev_r && !sda_sync2_r) begin
                ext_bus_busy_r <= 1'b1;
            end else if (scl_sync2_r && !sda_prev_r && sda_sync2_r) begin
                ext_bus_busy_r <= 1'b0;
            end

            // W1C status clear (hardware sets below take priority)
            if (apb_write && (paddr == ADDR_STATUS)) begin
                if (pwdata[1]) rx_ack_err_r  <= 1'b0;
                if (pwdata[2]) arb_lost_r    <= 1'b0;
                if (pwdata[3]) done_r        <= 1'b0;
                if (pwdata[4]) timeout_err_r <= 1'b0;
            end

            // Register writes
            if (apb_write) begin
                case (paddr)
                    ADDR_CTRL: begin
                        en_r       <= pwdata[0];
                        prescale_r <= pwdata[15:8];
                    end
                    ADDR_TXDATA: begin
                        txdata_r <= pwdata[7:0];
                    end
                    ADDR_TIMEOUT_CFG: begin
                        timeout_cfg_r <= pwdata[15:0];
                    end
                    default: begin
                        // CMD / STATUS handled separately
                    end
                endcase
            end

            // I2C Master FSM
            case (state_r)
                ST_IDLE: begin
                    stretch_cnt_r <= 16'd0;
                    if (!en_r) begin
                        scl_oe_r    <= 1'b0;
                        sda_oe_r    <= 1'b0;
                        bus_owned_r <= 1'b0;
                    end else if (apb_write && (paddr == ADDR_CMD) && pwdata[5]) begin
                        cmd_start_r    <= pwdata[0];
                        cmd_stop_r     <= pwdata[1];
                        cmd_read_r     <= pwdata[2];
                        cmd_write_r    <= pwdata[3];
                        cmd_ack_nack_r <= pwdata[4];
                        shift_r        <= txdata_r;
                        bit_cnt_r      <= 3'd7;
                        phase_cnt_r    <= q_ticks;
                        settle_cnt_r   <= 2'd3;
                        stretch_cnt_r  <= 16'd0;

                        if (pwdata[0]) begin
                            // START or Repeated START: release SDA while SCL keeps state
                            sda_oe_r <= 1'b0;
                            state_r  <= ST_START_PREP;
                        end else if (pwdata[3] || pwdata[2]) begin
                            // WRITE or READ without START
                            scl_oe_r <= 1'b1;
                            if (pwdata[3]) begin
                                sda_oe_r <= ~txdata_r[7];
                            end else begin
                                sda_oe_r <= 1'b0;
                            end
                            state_r <= ST_BIT_SETUP;
                        end else if (pwdata[1]) begin
                            // Standalone STOP
                            scl_oe_r <= 1'b1;
                            sda_oe_r <= 1'b1;
                            state_r  <= ST_STOP_PREP;
                        end else begin
                            // Empty GO command completes immediately
                            done_r <= 1'b1;
                        end
                    end
                end

                // ---- START / Repeated START sequence ----
                ST_START_PREP: begin
                    // SDA released high (while SCL low on repeated START, or high on initial)
                    if (phase_cnt_r == 8'd0) begin
                        scl_oe_r      <= 1'b0; // Release SCL high
                        settle_cnt_r  <= 2'd3;
                        stretch_cnt_r <= 16'd0;
                        phase_cnt_r   <= q_ticks;
                        state_r       <= ST_START_SCLH;
                    end else begin
                        phase_cnt_r <= phase_cnt_r - 8'd1;
                    end
                end

                ST_START_SCLH: begin
                    // Wait for SCL to rise (clock-stretch protected)
                    if (settle_cnt_r != 2'd0) begin
                        settle_cnt_r <= settle_cnt_r - 2'd1;
                    end else if (!scl_sync2_r) begin
                        if ((timeout_cfg_r != 16'd0) && (stretch_cnt_r >= timeout_cfg_r)) begin
                            timeout_err_r <= 1'b1;
                            scl_oe_r      <= 1'b0;
                            sda_oe_r      <= 1'b0;
                            bus_owned_r   <= 1'b0;
                            state_r       <= ST_IDLE;
                        end else begin
                            stretch_cnt_r <= stretch_cnt_r + 16'd1;
                        end
                    end else if (!sda_sync2_r) begin
                        // Bus SDA held low by another master -> arbitration lost
                        arb_lost_r  <= 1'b1;
                        scl_oe_r    <= 1'b0;
                        sda_oe_r    <= 1'b0;
                        bus_owned_r <= 1'b0;
                        state_r     <= ST_IDLE;
                    end else if (phase_cnt_r == 8'd0) begin
                        // Pull SDA low while SCL is high => START condition
                        sda_oe_r    <= 1'b1;
                        bus_owned_r <= 1'b1;
                        phase_cnt_r <= q_ticks;
                        state_r     <= ST_START_FALL;
                    end else begin
                        phase_cnt_r <= phase_cnt_r - 8'd1;
                    end
                end

                ST_START_FALL: begin
                    if (phase_cnt_r == 8'd0) begin
                        scl_oe_r    <= 1'b1; // Pull SCL low
                        phase_cnt_r <= q_ticks;
                        state_r     <= ST_START_SCLL;
                    end else begin
                        phase_cnt_r <= phase_cnt_r - 8'd1;
                    end
                end

                ST_START_SCLL: begin
                    if (phase_cnt_r == 8'd0) begin
                        if (cmd_write_r || cmd_read_r) begin
                            bit_cnt_r   <= 3'd7;
                            shift_r     <= txdata_r;
                            sda_oe_r    <= cmd_write_r ? ~txdata_r[7] : 1'b0;
                            phase_cnt_r <= q_ticks;
                            state_r     <= ST_BIT_SETUP;
                        end else if (cmd_stop_r) begin
                            sda_oe_r    <= 1'b1;
                            phase_cnt_r <= q_ticks;
                            state_r     <= ST_STOP_PREP;
                        end else begin
                            done_r  <= 1'b1;
                            state_r <= ST_IDLE;
                        end
                    end else begin
                        phase_cnt_r <= phase_cnt_r - 8'd1;
                    end
                end

                // ---- 8-bit WRITE / READ data loop ----
                ST_BIT_SETUP: begin
                    if (phase_cnt_r == 8'd0) begin
                        scl_oe_r      <= 1'b0; // Release SCL high
                        settle_cnt_r  <= 2'd3;
                        stretch_cnt_r <= 16'd0;
                        phase_cnt_r   <= q_ticks;
                        state_r       <= ST_BIT_SCLH;
                    end else begin
                        phase_cnt_r <= phase_cnt_r - 8'd1;
                    end
                end

                ST_BIT_SCLH: begin
                    if (settle_cnt_r != 2'd0) begin
                        settle_cnt_r <= settle_cnt_r - 2'd1;
                    end else if (!scl_sync2_r) begin
                        if ((timeout_cfg_r != 16'd0) && (stretch_cnt_r >= timeout_cfg_r)) begin
                            timeout_err_r <= 1'b1;
                            scl_oe_r      <= 1'b0;
                            sda_oe_r      <= 1'b0;
                            bus_owned_r   <= 1'b0;
                            state_r       <= ST_IDLE;
                        end else begin
                            stretch_cnt_r <= stretch_cnt_r + 16'd1;
                        end
                    end else begin
                        phase_cnt_r <= q_ticks;
                        state_r     <= ST_BIT_HIGH;
                    end
                end

                ST_BIT_HIGH: begin
                    // Arbitration check during WRITE when master releases SDA=1
                    if (cmd_write_r && !sda_oe_r && !sda_sync2_r) begin
                        arb_lost_r  <= 1'b1;
                        scl_oe_r    <= 1'b0;
                        sda_oe_r    <= 1'b0;
                        bus_owned_r <= 1'b0;
                        state_r     <= ST_IDLE;
                    end else if (phase_cnt_r == 8'd0) begin
                        if (cmd_read_r) begin
                            shift_r <= {shift_r[6:0], sda_sync2_r};
                            if (bit_cnt_r == 3'd0) begin
                                rxdata_r <= {shift_r[6:0], sda_sync2_r};
                            end
                        end else begin
                            shift_r <= {shift_r[6:0], 1'b0};
                        end
                        scl_oe_r    <= 1'b1; // Pull SCL low
                        phase_cnt_r <= q_ticks;
                        state_r     <= ST_BIT_SCLL;
                    end else begin
                        phase_cnt_r <= phase_cnt_r - 8'd1;
                    end
                end

                ST_BIT_SCLL: begin
                    if (phase_cnt_r == 8'd0) begin
                        if (bit_cnt_r == 3'd0) begin
                            // Move to ACK/NACK 9th bit
                            sda_oe_r    <= cmd_read_r ? ~cmd_ack_nack_r : 1'b0;
                            phase_cnt_r <= q_ticks;
                            state_r     <= ST_ACK_SETUP;
                        end else begin
                            bit_cnt_r   <= bit_cnt_r - 3'd1;
                            sda_oe_r    <= cmd_write_r ? ~shift_r[7] : 1'b0;
                            phase_cnt_r <= q_ticks;
                            state_r     <= ST_BIT_SETUP;
                        end
                    end else begin
                        phase_cnt_r <= phase_cnt_r - 8'd1;
                    end
                end

                // ---- 9th bit ACK / NACK phase ----
                ST_ACK_SETUP: begin
                    if (phase_cnt_r == 8'd0) begin
                        scl_oe_r      <= 1'b0; // Release SCL high
                        settle_cnt_r  <= 2'd3;
                        stretch_cnt_r <= 16'd0;
                        phase_cnt_r   <= q_ticks;
                        state_r       <= ST_ACK_SCLH;
                    end else begin
                        phase_cnt_r <= phase_cnt_r - 8'd1;
                    end
                end

                ST_ACK_SCLH: begin
                    if (settle_cnt_r != 2'd0) begin
                        settle_cnt_r <= settle_cnt_r - 2'd1;
                    end else if (!scl_sync2_r) begin
                        if ((timeout_cfg_r != 16'd0) && (stretch_cnt_r >= timeout_cfg_r)) begin
                            timeout_err_r <= 1'b1;
                            scl_oe_r      <= 1'b0;
                            sda_oe_r      <= 1'b0;
                            bus_owned_r   <= 1'b0;
                            state_r       <= ST_IDLE;
                        end else begin
                            stretch_cnt_r <= stretch_cnt_r + 16'd1;
                        end
                    end else begin
                        phase_cnt_r <= q_ticks;
                        state_r     <= ST_ACK_HIGH;
                    end
                end

                ST_ACK_HIGH: begin
                    if (phase_cnt_r == 8'd0) begin
                        if (cmd_write_r && sda_sync2_r) begin
                            // Slave did not pull SDA low => NACK
                            rx_ack_err_r <= 1'b1;
                        end
                        scl_oe_r    <= 1'b1; // Pull SCL low
                        phase_cnt_r <= q_ticks;
                        state_r     <= ST_ACK_SCLL;
                    end else begin
                        phase_cnt_r <= phase_cnt_r - 8'd1;
                    end
                end

                ST_ACK_SCLL: begin
                    if (phase_cnt_r == 8'd0) begin
                        if (cmd_stop_r) begin
                            sda_oe_r    <= 1'b1; // Pull SDA low before STOP
                            phase_cnt_r <= q_ticks;
                            state_r     <= ST_STOP_PREP;
                        end else begin
                            done_r  <= 1'b1;
                            state_r <= ST_IDLE;
                        end
                    end else begin
                        phase_cnt_r <= phase_cnt_r - 8'd1;
                    end
                end

                // ---- STOP sequence ----
                ST_STOP_PREP: begin
                    if (phase_cnt_r == 8'd0) begin
                        scl_oe_r      <= 1'b0; // Release SCL high while SDA is low
                        settle_cnt_r  <= 2'd3;
                        stretch_cnt_r <= 16'd0;
                        phase_cnt_r   <= q_ticks;
                        state_r       <= ST_STOP_SCLH;
                    end else begin
                        phase_cnt_r <= phase_cnt_r - 8'd1;
                    end
                end

                ST_STOP_SCLH: begin
                    if (settle_cnt_r != 2'd0) begin
                        settle_cnt_r <= settle_cnt_r - 2'd1;
                    end else if (!scl_sync2_r) begin
                        if ((timeout_cfg_r != 16'd0) && (stretch_cnt_r >= timeout_cfg_r)) begin
                            timeout_err_r <= 1'b1;
                            scl_oe_r      <= 1'b0;
                            sda_oe_r      <= 1'b0;
                            bus_owned_r   <= 1'b0;
                            state_r       <= ST_IDLE;
                        end else begin
                            stretch_cnt_r <= stretch_cnt_r + 16'd1;
                        end
                    end else begin
                        phase_cnt_r <= q_ticks;
                        state_r     <= ST_STOP_HIGH;
                    end
                end

                ST_STOP_HIGH: begin
                    if (phase_cnt_r == 8'd0) begin
                        sda_oe_r    <= 1'b0; // Release SDA high while SCL high => STOP
                        bus_owned_r <= 1'b0;
                        phase_cnt_r <= q_ticks;
                        state_r     <= ST_STOP_RISE;
                    end else begin
                        phase_cnt_r <= phase_cnt_r - 8'd1;
                    end
                end

                ST_STOP_RISE: begin
                    if (phase_cnt_r == 8'd0) begin
                        done_r  <= 1'b1;
                        state_r <= ST_IDLE;
                    end else begin
                        phase_cnt_r <= phase_cnt_r - 8'd1;
                    end
                end

                default: begin
                    state_r     <= ST_IDLE;
                    scl_oe_r    <= 1'b0;
                    sda_oe_r    <= 1'b0;
                    bus_owned_r <= 1'b0;
                end
            endcase
        end
    end

endmodule
