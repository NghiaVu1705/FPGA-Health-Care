// SPDX-FileCopyrightText: 2026 Vu Hieu Nghia
// SPDX-License-Identifier: MIT
`timescale 1ns/1ps
`default_nettype none
// uart_waveform_streamer -- independent APB3-controlled 8N1 UART waveform
// and status frame streamer (SKY130-friendly, no vendor IP, no OSD/AI dep).
//
// Frame format (7 bytes per sample, 8N1 LSB-first UART):
//   Byte 0: SOF0      = 8'hAA
//   Byte 1: SOF1      = 8'h55
//   Byte 2: SEQ       = 8-bit wrapping monotonic frame sequence counter
//   Byte 3: CH_STATUS = {flags[3:0], ch[3:0]}
//   Byte 4: SAMPLE_LO = sample[7:0]
//   Byte 5: SAMPLE_HI = sample[15:8]
//   Byte 6: CRC8      = CRC-8/SMBUS (poly 0x07, init 0x00, MSB-first)
//                       computed over bytes [SEQ, CH_STATUS, SAMPLE_LO, SAMPLE_HI]
//
// APB3 Register Map (32-bit aligned, local paddr[7:0]):
//   0x00 CTRL        (R/W)   [0]=en, [1]=stream_en, [2]=pause_en, [3]=irq_en,
//                            [4]=fifo_clr (W1P), [5]=cnt_clr (W1P)
//   0x04 STATUS      (R/W1C) [0]=busy (RO), [1]=frame_done_irq (W1C),
//                            [2]=fifo_empty (RO), [3]=fifo_full (RO),
//                            [4]=paused (RO), [5]=drop_sticky (W1C),
//                            [12:8]=fifo_level (RO, 0..16),
//                            [23:16]=tech_status_i[7:0] (RO live)
//   0x08 BAUD_DIV    (R/W)   [15:0]=pclk cycles per UART bit (clamped >= 2)
//   0x0C TX_SAMPLE   (R/W)   Write pushes sample when CTRL[0]=1:
//                            [15:0]=sample, [19:16]=ch, [23:20]=flags;
//                            Read returns last written 32-bit word.
//   0x10 FRAME_COUNT (RO)    Total 7-byte frames completely transmitted
//   0x14 DROP_COUNT  (RO)    Total samples dropped due to FIFO full / collision
//   0x18 SEQ_NUM     (RO)    [7:0]=next sequence number to be assigned
//
// Priority pause (`priority_pause_i`):
//   When CTRL[2] (pause_en) is 1 and priority_pause_i is asserted (e.g. by
//   sensor_acq_ctrl.sample_req_o), any in-flight 8N1 UART byte completes its
//   stop bit cleanly so no byte is truncated; subsequent bytes/frames wait
//   with uart_tx_o high (idle mark) and STATUS[4] (paused) asserted until
//   priority_pause_i deasserts. Incoming samples still buffer into the
//   16-entry internal FIFO during pause.
module uart_waveform_streamer #(
    parameter [15:0] DEFAULT_BAUD_DIV = 16'd217
) (
    // APB3 32-bit slave interface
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
    // Hardware waveform streaming & priority coordination interface
    input  wire        sample_valid_i,
    input  wire [15:0] sample_data_i,
    input  wire [3:0]  sample_ch_i,
    input  wire [7:0]  tech_status_i,
    input  wire        priority_pause_i,
    // UART TX & status/IRQ outputs
    output wire        uart_tx_o,
    output wire        busy_o,
    output wire        frame_done_irq_o
);
    // ---------------------------------------------------------------
    // Register address map
    // ---------------------------------------------------------------
    localparam [7:0] ADDR_CTRL        = 8'h00;
    localparam [7:0] ADDR_STATUS      = 8'h04;
    localparam [7:0] ADDR_BAUD_DIV    = 8'h08;
    localparam [7:0] ADDR_TX_SAMPLE   = 8'h0C;
    localparam [7:0] ADDR_FRAME_COUNT = 8'h10;
    localparam [7:0] ADDR_DROP_COUNT  = 8'h14;
    localparam [7:0] ADDR_SEQ_NUM     = 8'h18;

    localparam [7:0] SOF0_BYTE = 8'hAA;
    localparam [7:0] SOF1_BYTE = 8'h55;

    // ---------------------------------------------------------------
    // CRC-8/SMBUS (polynomial 0x07, MSB-first, init 0x00)
    // ---------------------------------------------------------------
    function [7:0] crc8_update;
        input [7:0] crc_in;
        input [7:0] data_in;
        reg   [7:0] c;
        integer     k;
        begin
            c = crc_in ^ data_in;
            for (k = 0; k < 8; k = k + 1) begin
                if (c[7])
                    c = {c[6:0], 1'b0} ^ 8'h07;
                else
                    c = {c[6:0], 1'b0};
            end
            crc8_update = c;
        end
    endfunction

    // ---------------------------------------------------------------
    // APB3 decode
    // ---------------------------------------------------------------
    wire apb_access = psel && penable;
    wire apb_write  = apb_access && pwrite;

    wire addr_valid = (paddr == ADDR_CTRL)        ||
                      (paddr == ADDR_STATUS)      ||
                      (paddr == ADDR_BAUD_DIV)    ||
                      (paddr == ADDR_TX_SAMPLE)   ||
                      (paddr == ADDR_FRAME_COUNT) ||
                      (paddr == ADDR_DROP_COUNT)  ||
                      (paddr == ADDR_SEQ_NUM);

    assign pready  = 1'b1;
    assign pslverr = apb_access && !addr_valid;

    // ---------------------------------------------------------------
    // Configuration, status & counter registers
    // ---------------------------------------------------------------
    reg        ctrl_en_r;
    reg        ctrl_stream_en_r;
    reg        ctrl_pause_en_r;
    reg        ctrl_irq_en_r;
    reg [15:0] baud_div_r;
    reg [31:0] last_tx_sample_r;
    reg [31:0] frame_count_r;
    reg [31:0] drop_count_r;
    reg [7:0]  seq_num_r;
    reg        frame_done_irq_r;
    reg        drop_sticky_r;

    wire [15:0] baud_div_eff = (baud_div_r < 16'd2) ? 16'd2 : baud_div_r;

    wire apb_fifo_clr = apb_write && (paddr == ADDR_CTRL) && pwdata[4];
    wire apb_cnt_clr  = apb_write && (paddr == ADDR_CTRL) && pwdata[5];
    wire apb_tx_push  = apb_write && (paddr == ADDR_TX_SAMPLE) && ctrl_en_r;
    wire hw_tx_push   = sample_valid_i && ctrl_en_r && ctrl_stream_en_r;

    // ---------------------------------------------------------------
    // 16-entry internal sample FIFO: {flags[3:0], ch[3:0], sample[15:0]}
    // ---------------------------------------------------------------
    reg [23:0] fifo_mem [0:15];
    reg [3:0]  fifo_wr_ptr;
    reg [3:0]  fifo_rd_ptr;
    reg [4:0]  fifo_count;

    wire fifo_empty = (fifo_count == 5'd0);
    wire fifo_full  = (fifo_count == 5'd16);

    wire        push_any    = apb_tx_push || hw_tx_push;
    wire        push_both   = apb_tx_push && hw_tx_push;
    wire [23:0] push_word   = apb_tx_push
                              ? {pwdata[23:20], pwdata[19:16], pwdata[15:0]}
                              : {tech_status_i[3:0], sample_ch_i[3:0], sample_data_i[15:0]};

    // ---------------------------------------------------------------
    // Frame FSM & self-contained 8N1 UART TX serializer
    // ---------------------------------------------------------------
    localparam [1:0]
        F_IDLE      = 2'd0,
        F_LAUNCH    = 2'd1,
        F_WAIT_BYTE = 2'd2;

    reg [1:0]  fstate;
    reg [2:0]  byte_idx;
    reg [7:0]  cur_seq;
    reg [7:0]  cur_ch_status;
    reg [7:0]  cur_sample_lo;
    reg [7:0]  cur_sample_hi;
    reg [7:0]  cur_crc;

    // UART 8N1 byte serializer state
    reg        tx_active;
    reg [8:0]  tx_shift;     // {stop_bit(1), data[7:0]}
    reg [3:0]  tx_bit_cnt;   // 0=start, 1..8=data, 9=stop
    reg [15:0] tx_baud_cnt;
    reg        uart_tx_r;

    wire pause_active = ctrl_pause_en_r && priority_pause_i;
    wire paused_now   = pause_active && !tx_active;

    wire fifo_pop = (fstate == F_IDLE) && !fifo_empty && !pause_active && !apb_fifo_clr;
    wire do_push  = push_any && !fifo_full && !apb_fifo_clr;

    wire [23:0] fifo_head = fifo_mem[fifo_rd_ptr];

    reg [7:0] next_tx_byte;
    always @* begin
        case (byte_idx)
            3'd0:    next_tx_byte = SOF0_BYTE;
            3'd1:    next_tx_byte = SOF1_BYTE;
            3'd2:    next_tx_byte = cur_seq;
            3'd3:    next_tx_byte = cur_ch_status;
            3'd4:    next_tx_byte = cur_sample_lo;
            3'd5:    next_tx_byte = cur_sample_hi;
            default: next_tx_byte = cur_crc;
        endcase
    end

    wire byte_tick = tx_active && (tx_baud_cnt == (baud_div_eff - 16'd1));
    wire byte_done = byte_tick && (tx_bit_cnt == 4'd9);

    assign uart_tx_o        = uart_tx_r;
    assign busy_o           = (fstate != F_IDLE) || !fifo_empty || tx_active;
    assign frame_done_irq_o = frame_done_irq_r && ctrl_irq_en_r;

    integer i;

    always @(posedge pclk or negedge presetn) begin
        if (!presetn) begin
            ctrl_en_r        <= 1'b0;
            ctrl_stream_en_r <= 1'b0;
            ctrl_pause_en_r  <= 1'b0;
            ctrl_irq_en_r    <= 1'b0;
            baud_div_r       <= DEFAULT_BAUD_DIV;
            last_tx_sample_r <= 32'd0;
            frame_count_r    <= 32'd0;
            drop_count_r     <= 32'd0;
            seq_num_r        <= 8'd0;
            frame_done_irq_r <= 1'b0;
            drop_sticky_r    <= 1'b0;
            fifo_wr_ptr      <= 4'd0;
            fifo_rd_ptr      <= 4'd0;
            fifo_count       <= 5'd0;
            for (i = 0; i < 16; i = i + 1) begin
                fifo_mem[i] <= 24'd0;
            end
            fstate           <= F_IDLE;
            byte_idx         <= 3'd0;
            cur_seq          <= 8'd0;
            cur_ch_status    <= 8'd0;
            cur_sample_lo    <= 8'd0;
            cur_sample_hi    <= 8'd0;
            cur_crc          <= 8'd0;
            tx_active        <= 1'b0;
            tx_shift         <= 9'h1FF;
            tx_bit_cnt       <= 4'd0;
            tx_baud_cnt      <= 16'd0;
            uart_tx_r        <= 1'b1;
        end else begin
            // -------------------------------------------------------
            // APB register writes
            // -------------------------------------------------------
            if (apb_write) begin
                case (paddr)
                    ADDR_CTRL: begin
                        ctrl_en_r        <= pwdata[0];
                        ctrl_stream_en_r <= pwdata[1];
                        ctrl_pause_en_r  <= pwdata[2];
                        ctrl_irq_en_r    <= pwdata[3];
                    end
                    ADDR_STATUS: begin
                        if (pwdata[1])
                            frame_done_irq_r <= 1'b0;
                        if (pwdata[5])
                            drop_sticky_r <= 1'b0;
                    end
                    ADDR_BAUD_DIV: begin
                        baud_div_r <= pwdata[15:0];
                    end
                    ADDR_TX_SAMPLE: begin
                        last_tx_sample_r <= pwdata;
                    end
                    default: begin
                        // RO or unmapped registers ignore writes
                    end
                endcase
            end

            // -------------------------------------------------------
            // Counter clear (W1P)
            // -------------------------------------------------------
            if (apb_cnt_clr) begin
                frame_count_r <= 32'd0;
                drop_count_r  <= 32'd0;
                seq_num_r     <= 8'd0;
            end

            // -------------------------------------------------------
            // Sample FIFO push / pop / drop accounting
            // -------------------------------------------------------
            if (apb_fifo_clr) begin
                fifo_wr_ptr <= 4'd0;
                fifo_rd_ptr <= 4'd0;
                fifo_count  <= 5'd0;
            end else begin
                if (do_push) begin
                    fifo_mem[fifo_wr_ptr] <= push_word;
                    fifo_wr_ptr           <= fifo_wr_ptr + 4'd1;
                end
                if (fifo_pop) begin
                    fifo_rd_ptr <= fifo_rd_ptr + 4'd1;
                end
                case ({do_push, fifo_pop})
                    2'b10:   fifo_count <= fifo_count + 5'd1;
                    2'b01:   fifo_count <= fifo_count - 5'd1;
                    default: fifo_count <= fifo_count;
                endcase

                if (!apb_cnt_clr) begin
                    if (push_both && fifo_full) begin
                        drop_count_r  <= drop_count_r + 32'd2;
                        drop_sticky_r <= 1'b1;
                    end else if ((push_any && fifo_full) || push_both) begin
                        drop_count_r  <= drop_count_r + 32'd1;
                        drop_sticky_r <= 1'b1;
                    end
                end
            end

            // -------------------------------------------------------
            // UART 8N1 byte serializer
            // -------------------------------------------------------
            if (tx_active) begin
                if (byte_tick) begin
                    tx_baud_cnt <= 16'd0;
                    if (tx_bit_cnt == 4'd9) begin
                        tx_active <= 1'b0;
                        uart_tx_r <= 1'b1;
                    end else begin
                        tx_bit_cnt <= tx_bit_cnt + 4'd1;
                        uart_tx_r  <= tx_shift[0];
                        tx_shift   <= {1'b1, tx_shift[8:1]};
                    end
                end else begin
                    tx_baud_cnt <= tx_baud_cnt + 16'd1;
                end
            end

            // -------------------------------------------------------
            // 7-byte Frame FSM
            // -------------------------------------------------------
            case (fstate)
                F_IDLE: begin
                    if (fifo_pop) begin
                        cur_seq       <= seq_num_r;
                        if (!apb_cnt_clr)
                            seq_num_r <= seq_num_r + 8'd1;
                        cur_ch_status <= fifo_head[23:16];
                        cur_sample_lo <= fifo_head[7:0];
                        cur_sample_hi <= fifo_head[15:8];
                        cur_crc       <= 8'h00;
                        byte_idx      <= 3'd0;
                        fstate        <= F_LAUNCH;
                    end
                end

                F_LAUNCH: begin
                    if (!pause_active && !tx_active) begin
                        tx_active   <= 1'b1;
                        uart_tx_r   <= 1'b0;  // start bit
                        tx_shift    <= {1'b1, next_tx_byte};
                        tx_bit_cnt  <= 4'd0;
                        tx_baud_cnt <= 16'd0;
                        if ((byte_idx >= 3'd2) && (byte_idx <= 3'd5)) begin
                            cur_crc <= crc8_update(cur_crc, next_tx_byte);
                        end
                        fstate <= F_WAIT_BYTE;
                    end
                end

                F_WAIT_BYTE: begin
                    if (byte_done) begin
                        if (byte_idx == 3'd6) begin
                            if (!apb_cnt_clr)
                                frame_count_r <= frame_count_r + 32'd1;
                            frame_done_irq_r <= 1'b1;
                            fstate           <= F_IDLE;
                        end else begin
                            byte_idx <= byte_idx + 3'd1;
                            fstate   <= F_LAUNCH;
                        end
                    end
                end

                default: begin
                    fstate <= F_IDLE;
                end
            endcase
        end
    end

    // ---------------------------------------------------------------
    // APB3 read mux
    // ---------------------------------------------------------------
    always @* begin
        case (paddr)
            ADDR_CTRL: begin
                prdata = {28'd0, ctrl_irq_en_r, ctrl_pause_en_r,
                          ctrl_stream_en_r, ctrl_en_r};
            end
            ADDR_STATUS: begin
                prdata = {8'd0, tech_status_i, 3'd0, fifo_count,
                          2'd0, drop_sticky_r, paused_now,
                          fifo_full, fifo_empty, frame_done_irq_r, busy_o};
            end
            ADDR_BAUD_DIV: begin
                prdata = {16'd0, baud_div_r};
            end
            ADDR_TX_SAMPLE: begin
                prdata = last_tx_sample_r;
            end
            ADDR_FRAME_COUNT: begin
                prdata = frame_count_r;
            end
            ADDR_DROP_COUNT: begin
                prdata = drop_count_r;
            end
            ADDR_SEQ_NUM: begin
                prdata = {24'd0, seq_num_r};
            end
            default: begin
                prdata = 32'd0;
            end
        endcase
    end
endmodule

`default_nettype wire
