`timescale 1ns/1ps
module primitive_stft_tb(input sys_clk,input rst_n,input signed[15:0] sample_in,input sample_valid,input spec_ready,output[7:0] spec_out,output spec_valid);
wire[5:0] ha;wire[4:0] ta;wire[7:0] hd;wire[31:0] td;
GSR GSR(.GSRI(rst_n));
gowin_bsram_hamming h(sys_clk,ha,hd);
gowin_bsram_twiddle t(sys_clk,ta,td);
stft_top stft(sys_clk,rst_n,sample_in,sample_valid,spec_out,spec_valid,spec_ready,ha,hd,ta,td);
endmodule
