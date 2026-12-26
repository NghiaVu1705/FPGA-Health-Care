`timescale 1ns/1ps
module primitive_fft_tb(input sys_clk,input rst_n,input signed[15:0] x_in,input x_valid,input frame_start,output signed[31:0] re_out,output signed[31:0] im_out,output bin_valid,output frame_done);
wire[4:0] ta;wire[31:0] td;
GSR GSR(.GSRI(rst_n));
gowin_bsram_twiddle t(sys_clk,ta,td);
fft_radix2_64 fft(sys_clk,rst_n,x_in,x_valid,frame_start,re_out,im_out,bin_valid,frame_done,ta,td);
endmodule
