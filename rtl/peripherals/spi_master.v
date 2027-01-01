// SPDX-FileCopyrightText: 2026 Vu Hieu Nghia
// SPDX-License-Identifier: MIT
`timescale 1ns/1ps

// =============================================================================
// spi_master.v — APB3 Full-Duplex SPI Master (SKY130 / FPGA synthesizable)
// Base offset contract: 0x0200
//
// Features:
//   - All 4 SPI modes (CPOL, CPHA), MSB-first
//   - Programmable clock divider: SCLK half-period = (clk_div + 1) pclk cycles
//   - 8-deep TX and RX FIFOs
//   - Auto CS (continuous active-low across multi-byte XFER_LEN transfer,
//     cs_sel[1:0] selects CS0..CS3) or manual CS_CTRL[3:0] active-low mask
//   - TX-underrun stall timeout (timeout_err) so stalled streaming transfers
//     never hang the bus or keep CS stuck low
//
// Register Map (word-aligned, 32-bit APB3):
//   0x00 CTRL       : [0]=en, [1]=cpol, [2]=cpha, [3]=cs_auto, [7:4]=cs_sel,
//                     [15:8]=clk_div
//   0x04 STATUS     : [0]=busy (RO), [1]=tx_empty (RO), [2]=tx_full (RO),
//                     [3]=rx_empty (RO), [4]=rx_full (RO),
//                     [5]=done_irq (W1C), [6]=timeout_err (W1C)
//   0x08 TXDATA     : [7:0] WO push to TX FIFO
//   0x0C RXDATA     : [7:0] RO pop from RX FIFO
//   0x10 XFER_LEN   : [15:0]=num_bytes (RW), [16]=start (W1 self-clearing)
//   0x14 CS_CTRL    : [3:0]=manual active-low CS mask when cs_auto=0
//   0x18 FIFO_LEVEL : [7:0]=tx_cnt (RO), [15:8]=rx_cnt (RO)
//
// APB3 behavior:
//   - pready is always 1'b1.
//   - pslverr asserts during ACCESS (psel && penable) for unmapped paddr.
// =============================================================================
module spi_master #(
    parameter [15:0] STALL_TIMEOUT_CYCLES = 16'd4096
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

    output wire        spi_sclk_o,
    output wire        spi_mosi_o,
    input  wire        spi_miso_i,
    output wire [3:0]  spi_cs_n_o,
    output wire        irq_o
);

    localparam [7:0] ADDR_CTRL       = 8'h00;
    localparam [7:0] ADDR_STATUS     = 8'h04;
    localparam [7:0] ADDR_TXDATA     = 8'h08;
    localparam [7:0] ADDR_RXDATA     = 8'h0C;
    localparam [7:0] ADDR_XFER_LEN   = 8'h10;
    localparam [7:0] ADDR_CS_CTRL    = 8'h14;
    localparam [7:0] ADDR_FIFO_LEVEL = 8'h18;

    localparam [2:0] ST_IDLE      = 3'd0;
    localparam [2:0] ST_LOAD_BYTE = 3'd1;
    localparam [2:0] ST_LEAD_WAIT = 3'd2;
    localparam [2:0] ST_TRAIL_WAIT= 3'd3;
    localparam [2:0] ST_CS_HOLD   = 3'd4;

    // Control registers
    reg        en_r;
    reg        cpol_r;
    reg        cpha_r;
    reg        cs_auto_r;
    reg [3:0]  cs_sel_r;
    reg [7:0]  clk_div_r;
    reg [15:0] xfer_len_r;
    reg [3:0]  cs_ctrl_r;

    // Status registers
    reg        done_irq_r;
    reg        timeout_err_r;

    // 8-deep TX FIFO
    reg [7:0]  tx_fifo [0:7];
    reg [2:0]  tx_wr_ptr_r;
    reg [2:0]  tx_rd_ptr_r;
    reg [3:0]  tx_cnt_r;

    // 8-deep RX FIFO
    reg [7:0]  rx_fifo [0:7];
    reg [2:0]  rx_wr_ptr_r;
    reg [2:0]  rx_rd_ptr_r;
    reg [3:0]  rx_cnt_r;

    // Shift engine state
    reg [2:0]  state_r;
    reg        sclk_r;
    reg        mosi_r;
    reg        cs_active_r;
    reg [7:0]  tx_shift_r;
    reg [7:0]  rx_shift_r;
    reg [2:0]  bit_cnt_r;
    reg [7:0]  div_cnt_r;
    reg [15:0] bytes_rem_r;
    reg [15:0] timeout_cnt_r;

    // APB decode
    wire       apb_access;
    wire       apb_write;
    wire       apb_read;
    reg        addr_valid;

    wire       tx_empty;
    wire       tx_full;
    wire       rx_empty;
    wire       rx_full;
    wire       busy;

    wire       tx_apb_push;
    wire       rx_apb_pop;
    wire       tx_fsm_pop;
    wire       rx_fsm_push;
    wire [7:0] rx_push_byte;
    wire [7:0] rx_fifo_head;

    reg  [3:0] cs_auto_mask;
    wire       _unused_ok;

    assign _unused_ok = &{1'b0, pwdata[31:17], cs_sel_r[3:2]};

    assign pready     = 1'b1;
    assign apb_access = psel && penable;
    assign apb_write  = apb_access && pwrite;
    assign apb_read   = apb_access && !pwrite;
    assign pslverr    = apb_access && !addr_valid;

    assign tx_empty   = (tx_cnt_r == 4'd0);
    assign tx_full    = (tx_cnt_r == 4'd8);
    assign rx_empty   = (rx_cnt_r == 4'd0);
    assign rx_full    = (rx_cnt_r == 4'd8);
    assign busy       = (state_r != ST_IDLE);

    assign tx_apb_push = apb_write && (paddr == ADDR_TXDATA) && !tx_full;
    assign rx_apb_pop  = apb_read  && (paddr == ADDR_RXDATA) && !rx_empty;

    assign tx_fsm_pop  = (state_r == ST_LOAD_BYTE) && !tx_empty;
    assign rx_fsm_push = (state_r == ST_TRAIL_WAIT) && (div_cnt_r == 8'd0) && (bit_cnt_r == 3'd0);
    assign rx_push_byte = cpha_r ? {rx_shift_r[6:0], spi_miso_i} : rx_shift_r;
    assign rx_fifo_head = rx_fifo[rx_rd_ptr_r];

    // Auto CS active-low decode from cs_sel_r[1:0]
    always @(*) begin
        case (cs_sel_r[1:0])
            2'd0: cs_auto_mask = 4'b1110;
            2'd1: cs_auto_mask = 4'b1101;
            2'd2: cs_auto_mask = 4'b1011;
            2'd3: cs_auto_mask = 4'b0111;
        endcase
    end

    assign spi_sclk_o = sclk_r;
    assign spi_mosi_o = mosi_r;
    assign spi_cs_n_o = cs_auto_r ? (cs_active_r ? cs_auto_mask : 4'b1111) : cs_ctrl_r;
    assign irq_o      = done_irq_r || timeout_err_r;

    // Combinational APB read mux
    always @(*) begin
        addr_valid = 1'b1;
        prdata     = 32'd0;
        case (paddr)
            ADDR_CTRL: begin
                prdata = {16'd0, clk_div_r, cs_sel_r, cs_auto_r, cpha_r, cpol_r, en_r};
            end
            ADDR_STATUS: begin
                prdata = {25'd0, timeout_err_r, done_irq_r, rx_full, rx_empty, tx_full, tx_empty, busy};
            end
            ADDR_TXDATA: begin
                prdata = 32'd0;
            end
            ADDR_RXDATA: begin
                prdata = rx_empty ? 32'd0 : {24'd0, rx_fifo_head};
            end
            ADDR_XFER_LEN: begin
                prdata = {16'd0, xfer_len_r};
            end
            ADDR_CS_CTRL: begin
                prdata = {28'd0, cs_ctrl_r};
            end
            ADDR_FIFO_LEVEL: begin
                prdata = {16'd0, 4'd0, rx_cnt_r, 4'd0, tx_cnt_r};
            end
            default: begin
                addr_valid = 1'b0;
                prdata     = 32'd0;
            end
        endcase
    end

    integer idx;

    // Synchronous logic
    always @(posedge pclk) begin
        if (!presetn) begin
            en_r          <= 1'b0;
            cpol_r        <= 1'b0;
            cpha_r        <= 1'b0;
            cs_auto_r     <= 1'b1;
            cs_sel_r      <= 4'd0;
            clk_div_r     <= 8'd3;
            xfer_len_r    <= 16'd0;
            cs_ctrl_r     <= 4'b1111;
            done_irq_r    <= 1'b0;
            timeout_err_r <= 1'b0;
            tx_wr_ptr_r   <= 3'd0;
            tx_rd_ptr_r   <= 3'd0;
            tx_cnt_r      <= 4'd0;
            rx_wr_ptr_r   <= 3'd0;
            rx_rd_ptr_r   <= 3'd0;
            rx_cnt_r      <= 4'd0;
            state_r       <= ST_IDLE;
            sclk_r        <= 1'b0;
            mosi_r        <= 1'b0;
            cs_active_r   <= 1'b0;
            tx_shift_r    <= 8'd0;
            rx_shift_r    <= 8'd0;
            bit_cnt_r     <= 3'd0;
            div_cnt_r     <= 8'd0;
            bytes_rem_r   <= 16'd0;
            timeout_cnt_r <= 16'd0;
            for (idx = 0; idx < 8; idx = idx + 1) begin
                tx_fifo[idx] <= 8'd0;
                rx_fifo[idx] <= 8'd0;
            end
        end else begin
            // W1C status clear (hardware sets below take priority)
            if (apb_write && (paddr == ADDR_STATUS)) begin
                if (pwdata[5]) done_irq_r    <= 1'b0;
                if (pwdata[6]) timeout_err_r <= 1'b0;
            end

            // Register writes
            if (apb_write) begin
                case (paddr)
                    ADDR_CTRL: begin
                        en_r      <= pwdata[0];
                        cpol_r    <= pwdata[1];
                        cpha_r    <= pwdata[2];
                        cs_auto_r <= pwdata[3];
                        cs_sel_r  <= pwdata[7:4];
                        clk_div_r <= pwdata[15:8];
                        if (state_r == ST_IDLE) begin
                            sclk_r <= pwdata[1];
                        end
                    end
                    ADDR_XFER_LEN: begin
                        xfer_len_r <= pwdata[15:0];
                    end
                    ADDR_CS_CTRL: begin
                        cs_ctrl_r <= pwdata[3:0];
                    end
                    default: begin
                        // TXDATA / STATUS handled below
                    end
                endcase
            end

            // TX FIFO push/pop
            if (tx_apb_push) begin
                tx_fifo[tx_wr_ptr_r] <= pwdata[7:0];
                tx_wr_ptr_r          <= tx_wr_ptr_r + 3'd1;
            end
            if (tx_fsm_pop) begin
                tx_rd_ptr_r <= tx_rd_ptr_r + 3'd1;
            end
            case ({tx_apb_push, tx_fsm_pop})
                2'b10:   tx_cnt_r <= tx_cnt_r + 4'd1;
                2'b01:   tx_cnt_r <= tx_cnt_r - 4'd1;
                default: tx_cnt_r <= tx_cnt_r;
            endcase

            // RX FIFO push/pop
            if (rx_fsm_push && (!rx_full || rx_apb_pop)) begin
                rx_fifo[rx_wr_ptr_r] <= rx_push_byte;
                rx_wr_ptr_r          <= rx_wr_ptr_r + 3'd1;
            end
            if (rx_apb_pop) begin
                rx_rd_ptr_r <= rx_rd_ptr_r + 3'd1;
            end
            case ({(rx_fsm_push && (!rx_full || rx_apb_pop)), rx_apb_pop})
                2'b10:   rx_cnt_r <= rx_cnt_r + 4'd1;
                2'b01:   rx_cnt_r <= rx_cnt_r - 4'd1;
                default: rx_cnt_r <= rx_cnt_r;
            endcase

            // SPI transfer FSM
            case (state_r)
                ST_IDLE: begin
                    cs_active_r   <= 1'b0;
                    timeout_cnt_r <= 16'd0;
                    if (!(apb_write && (paddr == ADDR_CTRL))) begin
                        sclk_r <= cpol_r;
                    end
                    if (apb_write && (paddr == ADDR_XFER_LEN) && pwdata[16] && en_r) begin
                        if (pwdata[15:0] == 16'd0) begin
                            done_irq_r <= 1'b1;
                        end else begin
                            bytes_rem_r <= pwdata[15:0];
                            cs_active_r <= 1'b1;
                            sclk_r      <= cpol_r;
                            state_r     <= ST_LOAD_BYTE;
                        end
                    end
                end

                ST_LOAD_BYTE: begin
                    if (!en_r) begin
                        cs_active_r <= 1'b0;
                        sclk_r      <= cpol_r;
                        state_r     <= ST_IDLE;
                    end else if (!tx_empty) begin
                        tx_shift_r    <= tx_fifo[tx_rd_ptr_r];
                        rx_shift_r    <= 8'd0;
                        bit_cnt_r     <= 3'd7;
                        div_cnt_r     <= clk_div_r;
                        timeout_cnt_r <= 16'd0;
                        if (!cpha_r) begin
                            mosi_r <= tx_fifo[tx_rd_ptr_r][7];
                        end
                        state_r <= ST_LEAD_WAIT;
                    end else begin
                        if (timeout_cnt_r >= STALL_TIMEOUT_CYCLES) begin
                            timeout_err_r <= 1'b1;
                            cs_active_r   <= 1'b0;
                            sclk_r        <= cpol_r;
                            state_r       <= ST_IDLE;
                        end else begin
                            timeout_cnt_r <= timeout_cnt_r + 16'd1;
                        end
                    end
                end

                ST_LEAD_WAIT: begin
                    if (div_cnt_r == 8'd0) begin
                        sclk_r    <= ~cpol_r;
                        div_cnt_r <= clk_div_r;
                        if (!cpha_r) begin
                            // CPHA=0: sample MISO on leading edge
                            rx_shift_r <= {rx_shift_r[6:0], spi_miso_i};
                        end else begin
                            // CPHA=1: drive MOSI on leading edge
                            mosi_r <= tx_shift_r[7];
                        end
                        state_r <= ST_TRAIL_WAIT;
                    end else begin
                        div_cnt_r <= div_cnt_r - 8'd1;
                    end
                end

                ST_TRAIL_WAIT: begin
                    if (div_cnt_r == 8'd0) begin
                        sclk_r    <= cpol_r;
                        div_cnt_r <= clk_div_r;
                        if (!cpha_r) begin
                            // CPHA=0: shift MOSI on trailing edge
                            tx_shift_r <= {tx_shift_r[6:0], 1'b0};
                            if (bit_cnt_r != 3'd0) begin
                                mosi_r <= tx_shift_r[6];
                            end
                        end else begin
                            // CPHA=1: sample MISO on trailing edge
                            rx_shift_r <= {rx_shift_r[6:0], spi_miso_i};
                            tx_shift_r <= {tx_shift_r[6:0], 1'b0};
                        end

                        if (bit_cnt_r == 3'd0) begin
                            if (bytes_rem_r == 16'd1) begin
                                state_r <= ST_CS_HOLD;
                            end else begin
                                bytes_rem_r <= bytes_rem_r - 16'd1;
                                state_r     <= ST_LOAD_BYTE;
                            end
                        end else begin
                            bit_cnt_r <= bit_cnt_r - 3'd1;
                            state_r   <= ST_LEAD_WAIT;
                        end
                    end else begin
                        div_cnt_r <= div_cnt_r - 8'd1;
                    end
                end

                ST_CS_HOLD: begin
                    if (div_cnt_r == 8'd0) begin
                        cs_active_r <= 1'b0;
                        sclk_r      <= cpol_r;
                        done_irq_r  <= 1'b1;
                        state_r     <= ST_IDLE;
                    end else begin
                        div_cnt_r <= div_cnt_r - 8'd1;
                    end
                end

                default: begin
                    state_r     <= ST_IDLE;
                    cs_active_r <= 1'b0;
                    sclk_r      <= cpol_r;
                end
            endcase
        end
    end

endmodule
