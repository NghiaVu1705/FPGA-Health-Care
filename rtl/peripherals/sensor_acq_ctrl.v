// SPDX-FileCopyrightText: 2026 Vu Hieu Nghia
// SPDX-License-Identifier: MIT
`timescale 1ns/1ps

// =============================================================================
// sensor_acq_ctrl.v — APB3 Priority Sensor Acquisition Controller
// Base offset contract: 0x0400 (SKY130 / FPGA synthesizable)
//
// Features:
//   - 2-FF synchronizer + rising-edge detector on async external drdy_i
//   - 2-FF synchronizer on async external sensor_connected_i (reset HIGH)
//   - High-priority acquisition arbitration handshake (sample_req_o / sample_grant_i)
//   - 16-deep sample FIFO storing {seq[7:0], flags[3:0], ch_id[3:0], sample[15:0]}
//     paired with 16-deep 64-bit cycle timestamp FIFO
//       flags[0] = clip_hi (signed sample >= clip_hi)
//       flags[1] = clip_lo (signed sample <= clip_lo)
//       flags[2] = disconnect (!conn_sync2_r)
//       flags[3] = reserved (1'b0)
//   - Programmable SAMPLE_PERIOD (0=DRDY only, >0=periodic trigger + DRDY)
//   - Programmable TIMEOUT_LIMIT (0=disabled, >0=timeout_err if no sample within limit)
//   - Signed 16-bit CLIP_THRESH ({lo[15:0], hi[15:0]})
//   - Disconnect detection, FIFO overflow & saturating drop counter, monotonic SEQ_NUM
//   - 1-cycle wdt_kick_o pulse on every healthy non-fault accepted sample
//
// Register Map (word-aligned, 32-bit APB3):
//   0x00 CTRL          : [0]=en, [1]=drdy_irq_en, [2]=err_irq_en,
//                        [3]=fifo_clr (W1 self-clearing), [11:4]=chan_mask (ch 0..7)
//   0x04 STATUS        : [0]=drdy_irq (W1C), [1]=fifo_empty (RO), [2]=fifo_full (RO),
//                        [3]=fifo_ovf (W1C), [4]=timeout_err (W1C),
//                        [5]=clip_err (W1C), [6]=disconnect_err (W1C),
//                        [7]=sample_req_active (RO)
//   0x08 SAMPLE_PERIOD : 32-bit RW periodic trigger interval (0=DRDY-only)
//   0x0C TIMEOUT_LIMIT : 32-bit RW acquisition timeout in pclk cycles (0=disabled)
//   0x10 CLIP_THRESH   : [15:0]=clip_hi (signed), [31:16]=clip_lo (signed)
//   0x14 FIFO_DATA     : RO pops {seq[7:0], flags[3:0], ch_id[3:0], sample[15:0]}
//                        and latches its 64-bit timestamp into TIMESTAMP_LO/HI
//   0x18 TIMESTAMP_LO  : RO low 32 bits of last popped sample timestamp (or head/live)
//   0x1C TIMESTAMP_HI  : RO high 32 bits of last popped sample timestamp (or head/live)
//   0x20 FIFO_LEVEL    : [15:0]=count (RO), [31:16]=drop_count (RO)
//   0x24 SEQ_NUM       : 32-bit RO monotonic accepted-sample sequence counter
//
// APB3 behavior:
//   - pready is always 1'b1.
//   - pslverr asserts during ACCESS (psel && penable) for unmapped paddr.
// =============================================================================
module sensor_acq_ctrl (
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

    input  wire        drdy_i,
    output wire        sample_req_o,
    input  wire        sample_grant_i,
    input  wire        sample_in_valid_i,
    input  wire [15:0] sample_in_data_i,
    input  wire [3:0]  sample_in_ch_i,
    input  wire        sensor_connected_i,
    output wire        irq_o,
    output wire        wdt_kick_o
);

    localparam [7:0] ADDR_CTRL          = 8'h00;
    localparam [7:0] ADDR_STATUS        = 8'h04;
    localparam [7:0] ADDR_SAMPLE_PERIOD = 8'h08;
    localparam [7:0] ADDR_TIMEOUT_LIMIT = 8'h0C;
    localparam [7:0] ADDR_CLIP_THRESH   = 8'h10;
    localparam [7:0] ADDR_FIFO_DATA     = 8'h14;
    localparam [7:0] ADDR_TIMESTAMP_LO  = 8'h18;
    localparam [7:0] ADDR_TIMESTAMP_HI  = 8'h1C;
    localparam [7:0] ADDR_FIFO_LEVEL    = 8'h20;
    localparam [7:0] ADDR_SEQ_NUM       = 8'h24;

    // 2-FF synchronizer + edge detector for external async drdy_i
    reg        drdy_sync1_r;
    reg        drdy_sync2_r;
    reg        drdy_prev_r;
    wire       drdy_rise;

    // 2-FF synchronizer for external async sensor_connected_i (active-high healthy)
    reg        conn_sync1_r;
    reg        conn_sync2_r;

    // Control registers
    reg        en_r;
    reg        drdy_irq_en_r;
    reg        err_irq_en_r;
    reg [7:0]  chan_mask_r;
    reg [31:0] sample_period_r;
    reg [31:0] timeout_limit_r;
    reg signed [15:0] clip_hi_r;
    reg signed [15:0] clip_lo_r;

    // Status & fault registers
    reg        drdy_irq_r;
    reg        fifo_ovf_r;
    reg        timeout_err_r;
    reg        clip_err_r;
    reg        disconnect_err_r;
    reg        sample_req_r;
    reg        wdt_kick_r;

    // Counters
    reg [63:0] cycle_cnt_r;
    reg [31:0] period_cnt_r;
    reg [31:0] timeout_cnt_r;
    reg [31:0] seq_num_r;
    reg [15:0] drop_cnt_r;

    // 16-deep paired sample + timestamp FIFOs
    reg [31:0] data_fifo [0:15];
    reg [63:0] ts_fifo   [0:15];
    reg [3:0]  wr_ptr_r;
    reg [3:0]  rd_ptr_r;
    reg [4:0]  fifo_cnt_r;
    reg [63:0] latched_ts_r;
    reg        ts_latched_valid_r;

    // APB decode
    wire       apb_access;
    wire       apb_write;
    wire       apb_read;
    reg        addr_valid;

    wire       fifo_empty;
    wire       fifo_full;
    wire       fifo_clr_cmd;
    wire       fifo_pop;

    wire       period_tick;
    wire       ch_enabled;
    wire       sample_accept;
    wire       clip_hi_hit;
    wire       clip_lo_hit;
    wire       disc_hit;
    wire [3:0] sample_flags;
    wire [31:0] seq_next;
    wire [31:0] fifo_entry_word;
    wire [31:0] data_fifo_head;
    wire [63:0] ts_fifo_head;
    wire [63:0] ts_read_val;
    wire       any_err;
    wire       do_fifo_push;

    assign pready     = 1'b1;
    assign apb_access = psel && penable;
    assign apb_write  = apb_access && pwrite;
    assign apb_read   = apb_access && !pwrite;
    assign pslverr    = apb_access && !addr_valid;

    assign drdy_rise  = drdy_sync2_r && !drdy_prev_r;

    assign fifo_empty   = (fifo_cnt_r == 5'd0);
    assign fifo_full    = (fifo_cnt_r == 5'd16);
    assign fifo_clr_cmd = apb_write && (paddr == ADDR_CTRL) && pwdata[3];
    assign fifo_pop     = apb_read  && (paddr == ADDR_FIFO_DATA) && !fifo_empty;

    assign period_tick  = en_r && (sample_period_r != 32'd0) &&
                          (period_cnt_r >= (sample_period_r - 32'd1));

    assign ch_enabled   = (sample_in_ch_i[3] == 1'b0) && chan_mask_r[sample_in_ch_i[2:0]];
    assign sample_accept = en_r && sample_grant_i && sample_in_valid_i && ch_enabled;
    assign do_fifo_push = sample_accept && (!fifo_full || fifo_pop);

    assign clip_hi_hit  = ($signed(sample_in_data_i) >= clip_hi_r);
    assign clip_lo_hit  = ($signed(sample_in_data_i) <= clip_lo_r);
    assign disc_hit     = !conn_sync2_r;
    assign sample_flags = {1'b0, disc_hit, clip_lo_hit, clip_hi_hit};

    assign seq_next        = seq_num_r + 32'd1;
    assign fifo_entry_word = {seq_next[7:0], sample_flags, sample_in_ch_i, sample_in_data_i};
    assign data_fifo_head  = data_fifo[rd_ptr_r];
    assign ts_fifo_head    = ts_fifo[rd_ptr_r];

    // Timestamp readout: last popped sample's timestamp if popped, else FIFO head, else live counter
    assign ts_read_val = ts_latched_valid_r ? latched_ts_r :
                         (!fifo_empty ? ts_fifo_head : cycle_cnt_r);

    assign any_err      = fifo_ovf_r || timeout_err_r || clip_err_r || disconnect_err_r;
    assign sample_req_o = sample_req_r;
    assign wdt_kick_o   = wdt_kick_r;
    assign irq_o        = (drdy_irq_r && drdy_irq_en_r) || (any_err && err_irq_en_r);

    // Combinational APB read mux
    always @(*) begin
        addr_valid = 1'b1;
        prdata     = 32'd0;
        case (paddr)
            ADDR_CTRL: begin
                prdata = {20'd0, chan_mask_r, 1'b0, err_irq_en_r, drdy_irq_en_r, en_r};
            end
            ADDR_STATUS: begin
                prdata = {24'd0, sample_req_r, disconnect_err_r, clip_err_r,
                          timeout_err_r, fifo_ovf_r, fifo_full, fifo_empty, drdy_irq_r};
            end
            ADDR_SAMPLE_PERIOD: begin
                prdata = sample_period_r;
            end
            ADDR_TIMEOUT_LIMIT: begin
                prdata = timeout_limit_r;
            end
            ADDR_CLIP_THRESH: begin
                prdata = {clip_lo_r, clip_hi_r};
            end
            ADDR_FIFO_DATA: begin
                prdata = fifo_empty ? 32'd0 : data_fifo_head;
            end
            ADDR_TIMESTAMP_LO: begin
                prdata = ts_read_val[31:0];
            end
            ADDR_TIMESTAMP_HI: begin
                prdata = ts_read_val[63:32];
            end
            ADDR_FIFO_LEVEL: begin
                prdata = {drop_cnt_r, 11'd0, fifo_cnt_r};
            end
            ADDR_SEQ_NUM: begin
                prdata = seq_num_r;
            end
            default: begin
                addr_valid = 1'b0;
                prdata     = 32'd0;
            end
        endcase
    end

    integer idx;

    // Synchronous acquisition, FIFO, timestamp, and fault engine
    always @(posedge pclk) begin
        if (!presetn) begin
            drdy_sync1_r       <= 1'b0;
            drdy_sync2_r       <= 1'b0;
            drdy_prev_r        <= 1'b0;
            conn_sync1_r       <= 1'b1;
            conn_sync2_r       <= 1'b1;
            en_r               <= 1'b0;
            drdy_irq_en_r      <= 1'b0;
            err_irq_en_r       <= 1'b0;
            chan_mask_r        <= 8'hFF;
            sample_period_r    <= 32'd0;
            timeout_limit_r    <= 32'd0;
            clip_hi_r          <= 16'sh7FFF;
            clip_lo_r          <= 16'sh8000;
            drdy_irq_r         <= 1'b0;
            fifo_ovf_r         <= 1'b0;
            timeout_err_r      <= 1'b0;
            clip_err_r         <= 1'b0;
            disconnect_err_r   <= 1'b0;
            sample_req_r       <= 1'b0;
            wdt_kick_r         <= 1'b0;
            cycle_cnt_r        <= 64'd0;
            period_cnt_r       <= 32'd0;
            timeout_cnt_r      <= 32'd0;
            seq_num_r          <= 32'd0;
            drop_cnt_r         <= 16'd0;
            wr_ptr_r           <= 4'd0;
            rd_ptr_r           <= 4'd0;
            fifo_cnt_r         <= 5'd0;
            latched_ts_r       <= 64'd0;
            ts_latched_valid_r <= 1'b0;
            for (idx = 0; idx < 16; idx = idx + 1) begin
                data_fifo[idx] <= 32'd0;
                ts_fifo[idx]   <= 64'd0;
            end
        end else begin
            // Free-running 64-bit monotonic timestamp counter
            cycle_cnt_r <= cycle_cnt_r + 64'd1;

            // Default 1-cycle WDT kick pulse
            wdt_kick_r <= 1'b0;

            // 2-FF DRDY synchronizer & edge detector
            drdy_sync1_r <= drdy_i;
            drdy_sync2_r <= drdy_sync1_r;
            drdy_prev_r  <= drdy_sync2_r;

            // 2-FF sensor_connected_i synchronizer
            conn_sync1_r <= sensor_connected_i;
            conn_sync2_r <= conn_sync1_r;

            // W1C status clearing (hardware events below take priority)
            if (apb_write && (paddr == ADDR_STATUS)) begin
                if (pwdata[0]) drdy_irq_r       <= 1'b0;
                if (pwdata[3]) fifo_ovf_r       <= 1'b0;
                if (pwdata[4]) timeout_err_r    <= 1'b0;
                if (pwdata[5]) clip_err_r       <= 1'b0;
                if (pwdata[6]) disconnect_err_r <= 1'b0;
            end

            // Register writes
            if (apb_write) begin
                case (paddr)
                    ADDR_CTRL: begin
                        en_r          <= pwdata[0];
                        drdy_irq_en_r <= pwdata[1];
                        err_irq_en_r  <= pwdata[2];
                        chan_mask_r   <= pwdata[11:4];
                        if (!pwdata[0]) begin
                            sample_req_r  <= 1'b0;
                            period_cnt_r  <= 32'd0;
                            timeout_cnt_r <= 32'd0;
                        end
                    end
                    ADDR_SAMPLE_PERIOD: begin
                        sample_period_r <= pwdata;
                        period_cnt_r    <= 32'd0;
                    end
                    ADDR_TIMEOUT_LIMIT: begin
                        timeout_limit_r <= pwdata;
                        timeout_cnt_r   <= 32'd0;
                    end
                    ADDR_CLIP_THRESH: begin
                        clip_hi_r <= $signed(pwdata[15:0]);
                        clip_lo_r <= $signed(pwdata[31:16]);
                    end
                    default: begin
                        // STATUS / RO regs handled elsewhere
                    end
                endcase
            end

            // Periodic acquisition trigger counter
            if (en_r && (sample_period_r != 32'd0)) begin
                if (period_tick) begin
                    period_cnt_r <= 32'd0;
                end else begin
                    period_cnt_r <= period_cnt_r + 32'd1;
                end
            end else begin
                period_cnt_r <= 32'd0;
            end

            // Priority acquisition request arbitration & timeout watchdog
            if (!en_r) begin
                sample_req_r  <= 1'b0;
                timeout_cnt_r <= 32'd0;
            end else begin
                if (drdy_rise || period_tick) begin
                    sample_req_r <= 1'b1;
                    if (!conn_sync2_r) begin
                        disconnect_err_r <= 1'b1;
                    end
                end else if (sample_accept) begin
                    sample_req_r <= 1'b0;
                end

                // Timeout monitor while enabled
                if (sample_accept) begin
                    timeout_cnt_r <= 32'd0;
                end else if (timeout_limit_r != 32'd0) begin
                    if (timeout_cnt_r >= (timeout_limit_r - 32'd1)) begin
                        timeout_err_r <= 1'b1;
                        sample_req_r  <= 1'b0;
                        timeout_cnt_r <= 32'd0;
                    end else begin
                        timeout_cnt_r <= timeout_cnt_r + 32'd1;
                    end
                end else begin
                    timeout_cnt_r <= 32'd0;
                end
            end

            // FIFO clear / push / pop engine
            if (fifo_clr_cmd) begin
                wr_ptr_r           <= 4'd0;
                rd_ptr_r           <= 4'd0;
                fifo_cnt_r         <= 5'd0;
                drop_cnt_r         <= 16'd0;
                ts_latched_valid_r <= 1'b0;
            end else begin
                if (sample_accept) begin
                    seq_num_r  <= seq_next;
                    drdy_irq_r <= 1'b1;
                    if (clip_hi_hit || clip_lo_hit) begin
                        clip_err_r <= 1'b1;
                    end
                    if (disc_hit) begin
                        disconnect_err_r <= 1'b1;
                    end

                    if (do_fifo_push) begin
                        data_fifo[wr_ptr_r] <= fifo_entry_word;
                        ts_fifo[wr_ptr_r]   <= cycle_cnt_r;
                        wr_ptr_r            <= wr_ptr_r + 4'd1;
                        if (!clip_hi_hit && !clip_lo_hit && !disc_hit) begin
                            wdt_kick_r <= 1'b1;
                        end
                    end else begin
                        fifo_ovf_r <= 1'b1;
                        if (!(&drop_cnt_r)) begin
                            drop_cnt_r <= drop_cnt_r + 16'd1;
                        end
                    end
                end

                if (fifo_pop) begin
                    latched_ts_r       <= ts_fifo[rd_ptr_r];
                    ts_latched_valid_r <= 1'b1;
                    rd_ptr_r           <= rd_ptr_r + 4'd1;
                end

                case ({do_fifo_push, fifo_pop})
                    2'b10:   fifo_cnt_r <= fifo_cnt_r + 5'd1;
                    2'b01:   fifo_cnt_r <= fifo_cnt_r - 5'd1;
                    default: fifo_cnt_r <= fifo_cnt_r;
                endcase
            end
        end
    end

endmodule
