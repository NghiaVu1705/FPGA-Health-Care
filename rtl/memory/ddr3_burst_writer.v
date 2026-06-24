// =============================================================================
// ddr3_burst_writer.v — DDR3 Burst Write Engine (Gowin DDR3MI native interface)
// =============================================================================
//
// Purpose:
//   Converts a byte-wide input stream into aligned 256-bit write bursts for the
//   Gowin DDR3 Memory Interface (DDR3MI).  Every 32 stream bytes are packed into
//   one DDR beat.  The final (possibly partial) beat uses the byte-mask so no
//   garbage is written past the payload end.
//
// Key Parameters:
//   CMD_WRITE = 3'b000 — DDR3MI write-command opcode.  Set to match the
//                         Gowin video-frame-buffer wrapper convention in this
//                         project (burst-length 8, 256-bit data width).
//
// Interface:
//   - Stream side:  start, base_addr[28:0], byte_count[31:0],
//                   stream_data[7:0], stream_valid, stream_ready
//   - DDR3 side:    ddr_cmd[2:0], ddr_cmd_en, ddr_cmd_ready,
//                   ddr_addr[28:0], ddr_wr_data[255:0], ddr_wr_data_en,
//                   ddr_wr_data_end, ddr_wr_data_rdy, ddr_wr_data_mask[31:0]
//
// FSM (2-bit, 4 states):
//   ST_IDLE  — Wait for start pulse; latch base_addr and byte_count.
//   ST_FILL  — Accumulate stream bytes into the 256-bit word_buf shifter.
//              Transition to ST_ISSUE when word_buf is full (32 bytes) or
//              the final byte has been received.
//   ST_ISSUE — Present one CMD+DATA beat to the DDR3 controller.
//              Word address increments by 32 (256 bits = 32 bytes) per beat.
//              byte-mask is computed from send_count for the last beat.
//   ST_DONE  — Assert done for one cycle, then return to ST_IDLE.
//
// Timing / Throughput:
//   - 1 DDR beat issued every 32 stream bytes accepted.
//   - Back-pressure: stream_ready is only asserted in ST_FILL; the stream
//     source must respect it.
// =============================================================================
module ddr3_burst_writer #(
    parameter CMD_WRITE = 3'b000
)(
    input              sys_clk,
    input              rst_n,

    input              start,
    input      [28:0]  base_addr,
    input      [31:0]  byte_count,
    output reg         busy,
    output reg         done,

    input      [7:0]   stream_data,
    input              stream_valid,
    output             stream_ready,

    input              ddr_cmd_ready,
    output reg [2:0]   ddr_cmd,
    output reg         ddr_cmd_en,
    output reg [28:0]  ddr_addr,

    input              ddr_wr_data_rdy,
    output reg [255:0] ddr_wr_data,
    output reg         ddr_wr_data_en,
    output reg         ddr_wr_data_end,
    output reg [31:0]  ddr_wr_data_mask
);

// ---- FSM state encoding ---------------------------------------------------
localparam [1:0]
    ST_IDLE  = 2'd0,   // Waiting for start
    ST_FILL  = 2'd1,   // Accumulating bytes into word_buf
    ST_ISSUE = 2'd2,   // Issuing one DDR3 write command + 256-bit data beat
    ST_DONE  = 2'd3;   // Completion handshake (one cycle)

reg [1:0] state;
reg [255:0] word_buf;
reg [5:0] fill_count;
reg [5:0] send_count;
reg [31:0] remaining;
reg [28:0] addr_reg;

wire take_byte = stream_valid && stream_ready;
wire issue_beat = ddr_cmd_ready && ddr_wr_data_rdy;

assign stream_ready = (state == ST_FILL);

function [31:0] mask_for_count;
    input [5:0] count;
    integer i;
    begin
        mask_for_count = 32'hffff_ffff;
        for (i = 0; i < 32; i = i + 1) begin
            if (i < count)
                mask_for_count[i] = 1'b0;
        end
    end
endfunction

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        state            <= ST_IDLE;
        busy             <= 1'b0;
        done             <= 1'b0;
        word_buf         <= 256'd0;
        fill_count       <= 6'd0;
        send_count       <= 6'd0;
        remaining        <= 32'd0;
        addr_reg         <= 29'd0;
        ddr_cmd          <= CMD_WRITE;
        ddr_cmd_en       <= 1'b0;
        ddr_addr         <= 29'd0;
        ddr_wr_data      <= 256'd0;
        ddr_wr_data_en   <= 1'b0;
        ddr_wr_data_end  <= 1'b0;
        ddr_wr_data_mask <= 32'hffff_ffff;
    end else begin
        done            <= 1'b0;
        ddr_cmd_en      <= 1'b0;
        ddr_wr_data_en  <= 1'b0;
        ddr_wr_data_end <= 1'b0;

        // ---- Main FSM -------------------------------------------------------
        case (state)
            // IDLE: wait for start pulse — latch address, byte_count, reset
            // word_buf and counters.  Zero-byte payloads skip directly to DONE.
            ST_IDLE: begin
                busy <= 1'b0;
                if (start) begin
                    busy       <= 1'b1;
                    addr_reg   <= base_addr;
                    remaining  <= byte_count;
                    word_buf   <= 256'd0;
                    fill_count <= 6'd0;
                    send_count <= 6'd0;
                    if (byte_count == 32'd0)
                        state <= ST_DONE;
                    else
                        state <= ST_FILL;
                end
            end

            // FILL: shift each accepted byte into word_buf[255:0].
            // When 32 bytes are collected (or the last byte arrives), latch
            // send_count and move to ST_ISSUE.
            ST_FILL: begin
                if (take_byte) begin
                    word_buf[(fill_count*8)+:8] <= stream_data;
                    fill_count <= fill_count + 1'b1;
                    remaining  <= remaining - 1'b1;

                    if ((fill_count == 6'd31) || (remaining == 32'd1)) begin
                        send_count <= fill_count + 1'b1;
                        state      <= ST_ISSUE;
                    end
                end
            end

            // ISSUE: wait for DDR3 controller ready (both cmd and data lanes),
            // then assert cmd+data for one cycle.  Increment address by 32.
            // If more bytes remain, return to ST_FILL.
            ST_ISSUE: begin
                if (issue_beat) begin
                    ddr_cmd          <= CMD_WRITE;
                    ddr_cmd_en       <= 1'b1;
                    ddr_addr         <= addr_reg;
                    ddr_wr_data      <= word_buf;
                    ddr_wr_data_en   <= 1'b1;
                    ddr_wr_data_end  <= 1'b1;
                    ddr_wr_data_mask <= mask_for_count(send_count);

                    addr_reg   <= addr_reg + 29'd32;
                    word_buf   <= 256'd0;
                    fill_count <= 6'd0;

                    if (remaining == 32'd0)
                        state <= ST_DONE;
                    else
                        state <= ST_FILL;
                end
            end

            ST_DONE: begin
                busy <= 1'b0;
                done <= 1'b1;
                state <= ST_IDLE;
            end

            default: begin
                state <= ST_IDLE;
                busy  <= 1'b0;
            end
        endcase
    end
end

endmodule
