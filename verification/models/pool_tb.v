`timescale 1ns/1ps
module pool_tb;
reg clk=0;always #10 clk=~clk;
reg rst_n=0,x_valid=0,frame_start=0;
reg [31:0] x_in=0;wire [31:0] gap_out;wire gap_valid;
global_maxpool_unit #(.C(2),.H(2),.W(2)) dut(.sys_clk(clk),.rst_n(rst_n),.x_in(x_in),.x_valid(x_valid),.frame_start(frame_start),.gap_out(gap_out),.gap_valid(gap_valid));
task put(input signed[15:0] a,input signed[15:0] b,input first);
begin @(negedge clk);x_valid=1;frame_start=first;x_in={b,a};@(posedge clk);#1;end endtask
initial begin
 repeat(3)@(negedge clk);rst_n=1;
 put(-32768,-1,1);put(-2,-32768,0);put(-1,-2,0);put(-500,-300,0);
 if(!gap_valid||gap_out!==0)$fatal(1,"signed zero-init violation: %h",gap_out);
 put(5,100,1);put(9,-1,0);put(-4,300,0);put(7,127,0);
 if(!gap_valid||gap_out!=={16'd300,16'd9})$fatal(1,"mixed pool mismatch %h",gap_out);
 put(1,2,1);put(-1,-1,0);put(3,1,0);put(-2,0,0);
 if(!gap_valid||gap_out!=={16'd2,16'd3})$fatal(1,"frame_start reused previous max %h",gap_out);
 $display("PASS signed global max: all-negative, mixed, consecutive start+valid");$finish;
end
endmodule
