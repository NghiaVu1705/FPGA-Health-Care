`timescale 1ns/1ps
// Small depth sweep complements, never replaces, the target4096/2048 tests.
module acq_queue_corners_tb (
 input clk,rst_n,flush,sample_valid,reserve,ready,
 input [1:0] select_queue,
 input [15:0] sample_in,
 input [31:0] acquisition_timestamp,
 output [15:0] data,
 output valid,frame_ready,reserved,queue_accept,
 output [31:0] occupancy,frame_timestamp,epoch,accepted_count
);
wire [15:0] words[0:2];
wire [2:0] valids,frames,reservations,accepts;
wire [31:0] counts[0:2],stamps[0:2],epochs[0:2],accepted[0:2];
genvar g;
generate for(g=0;g<3;g=g+1) begin:queues
 localparam integer DEPTH=2<<g;
 wire [g+1:0] count;
 frame_sample_queue #(.DEPTH(DEPTH),.AW(g+1),.FRAME_SAMPLES(2)) q (
 .clk(clk),.rst_n(rst_n),.flush(flush && select_queue==g),
 .sample_in(sample_in),.sample_valid(sample_valid && select_queue==g),
 .acquisition_timestamp(acquisition_timestamp),.reserve(reserve && select_queue==g),.ready(ready && select_queue==g),
 .data(words[g]),.valid(valids[g]),.frame_ready(frames[g]),.reserved(reservations[g]),.queue_accept(accepts[g]),
 .occupancy(count),.frame_timestamp(stamps[g]),.epoch(epochs[g]),.accepted_count(accepted[g]));
 assign counts[g]={{(30-g){1'b0}},count};
end endgenerate
assign data=words[select_queue];assign valid=valids[select_queue];assign frame_ready=frames[select_queue];
assign reserved=reservations[select_queue];assign queue_accept=accepts[select_queue];
assign occupancy=counts[select_queue];assign frame_timestamp=stamps[select_queue];
assign epoch=epochs[select_queue];assign accepted_count=accepted[select_queue];
endmodule
