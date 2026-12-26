`default_nettype none
// =============================================================================
// ddr3_weight_prefetcher.v — 32,768-Byte (1024 x 32 B) DDR3 Weight Prefetcher
// =============================================================================
//
// Issues one outstanding 32-byte logical read at a time; requires exactly one
// valid+end response per command. Invalid/unsolicited/late responses or timeout
// quarantine the client until coordinated controller/bridge reset (rst_n).
// =============================================================================
module ddr3_weight_prefetcher #(
    parameter [2:0]   CMD_READ       = 3'b001,
    parameter integer BEATS          = 1024,
    parameter integer ADDR_W         = 15,
    parameter integer TIMEOUT_CYCLES = 65536
)(
    input  wire              sys_clk,
    input  wire              rst_n,
    input  wire              start,
    input  wire [28:0]       base_addr,
    output reg               busy,
    output reg               done,
    output reg               error,

    input  wire              ddr_cmd_ready,
    output wire [2:0]        ddr_cmd,
    output wire              ddr_cmd_en,
    output wire [28:0]       ddr_addr,
    input  wire [255:0]      ddr_rd_data,
    input  wire              ddr_rd_data_valid,
    input  wire              ddr_rd_data_end,

    output wire              cache_wr_en,
    output wire [ADDR_W-1:0] cache_wr_addr,
    output wire [7:0]        cache_wr_data
);

localparam [2:0]
    IDLE  = 3'd0,
    ISSUE = 3'd1,
    WAIT  = 3'd2,
    DRAIN = 3'd3,
    DONE  = 3'd4,
    FAULT = 3'd5;

localparam [31:0] TILE_BYTES = BEATS * 32;

reg [2:0]   state;
reg [9:0]   beat_idx;
reg [4:0]   byte_idx;
reg [255:0] rd_buf;
reg [28:0]  base_r;
reg [31:0]  wait_timer;

wire cmd_fire         = ddr_cmd_en && ddr_cmd_ready;
wire response_allowed = (state == WAIT) || ((state == ISSUE) && cmd_fire);
wire bad_response     = ddr_rd_data_valid && (!response_allowed || !ddr_rd_data_end);

/* verilator lint_off UNUSEDSIGNAL */
wire [14:0] full_wr_addr = {beat_idx, byte_idx};
/* verilator lint_on UNUSEDSIGNAL */

assign ddr_cmd       = CMD_READ;
assign ddr_cmd_en    = (state == ISSUE) && !error;
assign ddr_addr      = base_r + {14'd0, beat_idx, 5'd0};
// Pure FF-driven write enable decouples BSRAM fanout from cross-die ddr_rd_data_valid;
// any bad_response during DRAIN immediately latches sticky `error=1` & `state=FAULT`.
assign cache_wr_en   = (state == DRAIN) && !error;
assign cache_wr_addr = full_wr_addr[ADDR_W-1:0];
assign cache_wr_data = rd_buf[{byte_idx, 3'b000} +: 8];

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        state      <= IDLE;
        busy       <= 1'b0;
        done       <= 1'b0;
        error      <= 1'b0;
        beat_idx   <= 10'd0;
        byte_idx   <= 5'd0;
        rd_buf     <= 256'd0;
        wait_timer <= 32'd0;
        base_r     <= 29'd0;
    end else begin
        done <= 1'b0;
        if (bad_response) begin
            error <= 1'b1;
            busy  <= 1'b0;
            state <= FAULT;
        end else begin
            case (state)
                IDLE: begin
                    busy       <= 1'b0;
                    wait_timer <= 32'd0;
                    if (start) begin
                        base_r   <= base_addr;
                        beat_idx <= 10'd0;
                        byte_idx <= 5'd0;
                        busy     <= 1'b1;
                        if ((base_addr[4:0] != 5'd0) || (BEATS < 1) || (BEATS > 1024) ||
                            (({4'b0, base_addr} + {1'b0, TILE_BYTES}) > 33'h020000000)) begin
                            error <= 1'b1;
                            busy  <= 1'b0;
                            state <= FAULT;
                        end else begin
                            state <= ISSUE;
                        end
                    end
                end

                ISSUE: begin
                    if (cmd_fire) begin
                        wait_timer <= 32'd0;
                        if (ddr_rd_data_valid) begin
                            rd_buf   <= ddr_rd_data;
                            byte_idx <= 5'd0;
                            state    <= DRAIN;
                        end else begin
                            state <= WAIT;
                        end
                    end else if (wait_timer == (TIMEOUT_CYCLES - 1)) begin
                        error <= 1'b1;
                        busy  <= 1'b0;
                        state <= FAULT;
                    end else begin
                        wait_timer <= wait_timer + 32'd1;
                    end
                end

                WAIT: begin
                    if (ddr_rd_data_valid) begin
                        rd_buf   <= ddr_rd_data;
                        byte_idx <= 5'd0;
                        state    <= DRAIN;
                    end else if (wait_timer == (TIMEOUT_CYCLES - 1)) begin
                        error <= 1'b1;
                        busy  <= 1'b0;
                        state <= FAULT;
                    end else begin
                        wait_timer <= wait_timer + 32'd1;
                    end
                end

                DRAIN: begin
                    if (byte_idx == 5'd31) begin
                        byte_idx   <= 5'd0;
                        wait_timer <= 32'd0;
                        if ({22'd0, beat_idx} == (BEATS - 1)) begin
                            state <= DONE;
                        end else begin
                            beat_idx <= beat_idx + 10'd1;
                            state    <= ISSUE;
                        end
                    end else begin
                        byte_idx <= byte_idx + 5'd1;
                    end
                end

                DONE: begin
                    done  <= 1'b1;
                    busy  <= 1'b0;
                    state <= IDLE;
                end

                FAULT: begin
                    busy <= 1'b0;
                end

                default: begin
                    error <= 1'b1;
                    busy  <= 1'b0;
                    state <= FAULT;
                end
            endcase
        end
    end
end

endmodule
`default_nettype wire
