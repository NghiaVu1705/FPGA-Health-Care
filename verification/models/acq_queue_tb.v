`timescale 1ns/1ps
// Transparent target-size wrapper: unit presets address actual queue registers,
// rather than the simulator's top-level output mirror. No queue logic replaced.
module acq_queue_tb (
    input clk, rst_n, flush,
    input [15:0] sample_in,
    input sample_valid,
    input [31:0] acquisition_timestamp,
    input reserve, ready,
    output [15:0] data,
    output valid, frame_ready,
    output [31:0] frame_id, epoch, frame_timestamp,
    output reserved, discontinuity, queue_accept, overflow_error,
    output [12:0] occupancy,
    output [31:0] accepted_count, drop_count, flush_count, high_water, flushed_samples
);
    frame_sample_queue #(.DEPTH(4096), .AW(12), .FRAME_SAMPLES(2048)) u_queue (
        .clk(clk), .rst_n(rst_n), .flush(flush),
        .sample_in(sample_in), .sample_valid(sample_valid),
        .acquisition_timestamp(acquisition_timestamp), .reserve(reserve), .ready(ready),
        .data(data), .valid(valid), .frame_ready(frame_ready),
        .frame_id(frame_id), .epoch(epoch), .frame_timestamp(frame_timestamp),
        .reserved(reserved), .discontinuity(discontinuity), .queue_accept(queue_accept),
        .overflow_error(overflow_error), .occupancy(occupancy),
        .accepted_count(accepted_count), .drop_count(drop_count), .flush_count(flush_count),
        .high_water(high_water), .flushed_samples(flushed_samples)
    );
endmodule
