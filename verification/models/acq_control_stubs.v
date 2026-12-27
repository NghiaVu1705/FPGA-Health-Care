`timescale 1ns/1ps
// CONTROL ABSTRACTION ONLY. Numerical parity is separately tested with real
// stft_top/cnn_top in acq_core. This model preserves 2048 acquisition
// accepts and stretches load to 2000 cycles (real measured 484), then delays
// result by 47798 cycles (real measured last-pop to commit at 50MHz).
module stft_top (
 input sys_clk,rst_n,input signed [15:0] sample_in,input sample_valid,
 output reg [7:0] spec_out,output reg spec_valid,input spec_ready,
 output [5:0] hamming_rom_addr,input [7:0] hamming_rom_data,
 output [4:0] twiddle_rom_addr,input [31:0] twiddle_rom_data,
 input raw_rd_en,input [10:0] raw_rd_addr,output signed [15:0] raw_rd_data,
 output reg [15:0] raw_mav_counts,output reg [15:0] spec_ac_mean_q4,output reg [11:0] adc_rail_count
);
reg [11:0] accepted;
assign hamming_rom_addr=0;assign twiddle_rom_addr=0;assign raw_rd_data=16'sd0;
always @(posedge sys_clk) begin
 if(!rst_n)begin accepted<=0;spec_out<=0;spec_valid<=0;raw_mav_counts<=0;spec_ac_mean_q4<=0;adc_rail_count<=0;end
 else begin
  spec_valid<=0;
  if(sample_valid)begin
   accepted<=accepted+1'b1;
   if(accepted==2047)begin spec_valid<=1;spec_out<=0;end
  end
 end
end
endmodule
module cnn_top #(parameter integer NUM_CLASSES=6, parameter integer CLASS_BITS=3)(
 input sys_clk,rst_n,
 output raw_rd_en,output [10:0] raw_rd_addr,input signed [15:0] raw_rd_data,
 input [7:0] spec_in,input spec_valid,spec_start,
 output spec_ready,
 output wgt_rd_en,output [14:0] wgt_rd_addr,input [63:0] wgt_rd_data,
 output reg [CLASS_BITS-1:0] class_out,output reg signed [7:0] max_score,
 output reg [47:0] logits_flat,output reg [7:0] top1_top2_margin,
 output [383:0] fc1_flat,output [7:0] tile_mode,
 output reg done,output busy,output reg [19:0] cycle_count
);
reg [31:0] infer_count;
reg running;
assign raw_rd_en  = 1'b0;
assign raw_rd_addr= 11'd0;
assign spec_ready = !running;
assign busy       = running;
assign wgt_rd_en  = 1'b0;
assign wgt_rd_addr= 15'd0;
assign fc1_flat   = 384'd0;
assign tile_mode  = 8'd0;
always @(posedge sys_clk)begin
 if(!rst_n)begin
  infer_count<=0;running<=0;class_out<=0;max_score<=0;logits_flat<=0;top1_top2_margin<=0;done<=0;cycle_count<=0;
 end else begin
  done<=0;
  if(spec_start && !running)begin running<=1;infer_count<=0;end
  if(running)begin
   if(infer_count==47794)begin
    running<=0;done<=1;class_out<=1;max_score<=8'sd64;logits_flat<=48'd0;top1_top2_margin<=8'd32;cycle_count<=20'd47795;
   end else infer_count<=infer_count+1'b1;
  end
 end
end
endmodule
