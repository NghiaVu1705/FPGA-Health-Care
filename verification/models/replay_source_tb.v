`timescale 1ns/1ps
module replay_source_tb(input clk,rst_n,enable,flush,
 output [3:0] valid, output [63:0] data, output [43:0] address);
 genvar k;
 generate for(k=0;k<4;k=k+1) begin:g
  localparam integer RATE = k==0 ? 256 : k==1 ? 500 : k==2 ? 1000 : 12500000;
  wire [10:0] a;
  reg [15:0] q;
  // Independent synchronous ROM: nonzero and signed bit patterns, every address unique.
  always @(posedge clk) q <= {5'b10101,a} ^ 16'h1357;
  replay_sample_source #(.SAMPLE_HZ(RATE)) u_source(.clk(clk),.rst_n(rst_n),
   .enable(enable),.flush(flush),.rom_data(q),.rom_addr(a),
   .sample_data(data[16*k+:16]),.sample_valid(valid[k]));
  assign address[11*k+:11]=a;
 end endgenerate
endmodule
