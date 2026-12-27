// Complete-frame queue. All signals belong to clk; this is not a CDC FIFO.
// reserve accepts exactly FRAME_SAMPLES oldest entries. Q is registered by
// sync_fifo: valid describes that returned Q, never the current pop request.
// data/valid hold during !ready. occupancy includes the held Q entry, so total
// storage never exceeds DEPTH. A full queue rejects writes even with a read.
// A drop cancels/flushes the affected stream atomically and advances its epoch.
// Timestamp units are supplied by the caller (target: milliseconds modulo 2^32).
module frame_sample_queue #(
    parameter integer DEPTH = 4096,
    parameter integer AW = 12,
    parameter integer FRAME_SAMPLES = 2048
)(
    input clk, input rst_n, input flush,
    input [15:0] sample_in, input sample_valid,
    input [31:0] acquisition_timestamp,
    input reserve, input ready,
    output [15:0] data, output valid, output frame_ready,
    output reg [31:0] frame_id, output reg [31:0] epoch,
    output [31:0] frame_timestamp,
    output reg reserved, output discontinuity, output queue_accept,
    output reg overflow_error,
    output reg [AW:0] occupancy,
    output reg [31:0] accepted_count, output reg [31:0] drop_count,
    output reg [31:0] flush_count, output reg [31:0] high_water,
    output reg [31:0] flushed_samples
);
localparam integer FW = (FRAME_SAMPLES < 2) ? 1 : $clog2(FRAME_SAMPLES+1);
localparam integer META_DEPTH = DEPTH / FRAME_SAMPLES + 1;
localparam integer MW = (META_DEPTH < 2) ? 1 : $clog2(META_DEPTH);
localparam [AW:0] CAPACITY = DEPTH[AW:0];
localparam [AW:0] FRAME_LEVEL = FRAME_SAMPLES[AW:0];
localparam [FW-1:0] FRAME_COUNT = FRAME_SAMPLES[FW-1:0];
localparam [FW-1:0] FRAME_LAST = FRAME_COUNT-1'b1;
localparam integer META_LAST_I = META_DEPTH-1;
localparam [MW-1:0] META_LAST = META_LAST_I[MW-1:0];
reg [31:0] timestamps [0:META_DEPTH-1];
reg [MW-1:0] meta_wr, meta_rd;
reg [FW-1:0] fill_count, remaining;
reg held_valid, discontinuity_d, occ_full_r;
wire fifo_empty, fifo_full;
(* syn_keep = 1 *) wire full_hit_w = sample_valid && occ_full_r;
wire overflow_detect = full_hit_w && !flush;
wire clear_queue = flush || full_hit_w;
(* syn_keep = 1 *) wire disc_body_w = discontinuity_d || full_hit_w;
assign discontinuity = flush || disc_body_w;
assign queue_accept = sample_valid && !clear_queue && !fifo_full && !occ_full_r;
assign frame_ready = (occupancy >= FRAME_LEVEL) && !reserved && !clear_queue;
assign frame_timestamp = frame_ready ? timestamps[meta_rd] : 32'd0;
assign valid = held_valid && reserved && !clear_queue;
wire sample_fire = valid && ready;
wire pop_request = reserved && !clear_queue && !fifo_empty &&
                   (!held_valid || ready) && (remaining > {{(FW-1){1'b0}},held_valid});
wire [AW:0] fifo_count_unused;
wire        fifo_rdvalid_unused;
// Only the storage reset changes on flush; the counters and epoch remain live.
sync_fifo #(.DEPTH(DEPTH), .AW(AW), .CLEAR_ENABLE(1)) u_fifo (
    .clk(clk), .Reset(!rst_n), .Clear(clear_queue), .WrEn(queue_accept),
    .Data(sample_in), .RdEn(pop_request), .Q(data),
    .Empty(fifo_empty), .Full(fifo_full), .Count(fifo_count_unused), .RdValid(fifo_rdvalid_unused)
);
function [31:0] sat_inc;
    input [31:0] x;
    begin sat_inc = (&x) ? x : x + 32'd1; end
endfunction
wire [31:0] occupancy32 = {{(31-AW){1'b0}},occupancy};
wire [32:0] flush_sum = {1'b0,flushed_samples} + {1'b0,occupancy32};
always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        frame_id <= 0; epoch <= 0; reserved <= 0; held_valid <= 0;
        discontinuity_d <= 0; occ_full_r <= 0; overflow_error <= 0; occupancy <= 0;
        accepted_count <= 0; drop_count <= 0; flush_count <= 0;
        flushed_samples <= 0; high_water <= 0; fill_count <= 0;
        remaining <= 0; meta_wr <= 0; meta_rd <= 0;
    end else begin
        discontinuity_d <= clear_queue;
        if (clear_queue) begin
            occupancy <= 0; occ_full_r <= 0; reserved <= 0; held_valid <= 0;
            remaining <= 0; fill_count <= 0; meta_wr <= 0; meta_rd <= 0;
            epoch <= epoch + 32'd1; // modulo tag, never used without fresh valid
            frame_id <= frame_id + 32'd1;
            flush_count <= sat_inc(flush_count);
            flushed_samples <= flush_sum[32] ? 32'hffffffff : flush_sum[31:0];
            if (overflow_detect) begin
                overflow_error <= 1;
                drop_count <= sat_inc(drop_count);
            end
        end else begin
            if (queue_accept) begin
                accepted_count <= sat_inc(accepted_count);
                if (fill_count == FRAME_LAST) begin
                    fill_count <= {FW{1'b0}};
                    timestamps[meta_wr] <= acquisition_timestamp;
                    meta_wr <= (meta_wr == META_LAST) ? {MW{1'b0}} : (meta_wr + {{(MW-1){1'b0}}, 1'b1});
                end else fill_count <= fill_count + {{(FW-1){1'b0}}, 1'b1};
            end
            case ({queue_accept,sample_fire})
                2'b10: begin
                    occupancy <= occupancy + {{AW{1'b0}}, 1'b1};
                    occ_full_r <= (occupancy == (CAPACITY - {{AW{1'b0}}, 1'b1}));
                    if (occupancy32 + 32'd1 > high_water) high_water <= occupancy32 + 32'd1;
                end
                2'b01: begin
                    occupancy <= occupancy - {{AW{1'b0}}, 1'b1};
                    occ_full_r <= 1'b0;
                end
                default: begin end
            endcase
            if (reserve && frame_ready) begin
                reserved <= 1'b1;
                remaining <= FRAME_COUNT;
            end
            if (pop_request) held_valid <= 1'b1;
            else if (sample_fire) held_valid <= 1'b0;
            if (sample_fire) begin
                remaining <= remaining - {{(FW-1){1'b0}}, 1'b1};
                if (remaining == {{(FW-1){1'b0}}, 1'b1}) begin
                    reserved <= 1'b0;
                    frame_id <= frame_id + 32'd1;
                    meta_rd <= (meta_rd == META_LAST) ? {MW{1'b0}} : (meta_rd + {{(MW-1){1'b0}}, 1'b1});
                end
            end
        end
    end
end
`ifndef SYNTHESIS
initial begin
    if (DEPTH != (1 << AW) || FRAME_SAMPLES < 1 || DEPTH % FRAME_SAMPLES != 0)
        $fatal(1, "frame_sample_queue invalid DEPTH/AW/FRAME_SAMPLES");
end
`endif
endmodule
