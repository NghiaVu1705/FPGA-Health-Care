`timescale 1ns/1ps
// Controller tests use real PLL_INIT and real CLKDIV; analog PLL lock is a stub.
// Stub serial clock is intentionally slow to isolate controller testing.
module control_tb;
reg clk50=0,reset=1,supplied_lock=0,serial_stub=0;
wire serial,pixel,ready;
integer checks=0;
realtime t0;
GSR GSR(.GSRI(1'b1));
always #10 clk50=~clk50;
always #5000 serial_stub=~serial_stub;
TMDS_PLL dut(.clkin(clk50),.init_clk(clk50),.reset(reset),.clkout0(serial),.clkout1(pixel),.lock(ready));
task ck; input cond; input [511:0] message;
 begin checks=checks+1;if(!cond)$fatal(1,"%0s",message);$display("CHECK %0d PASS %0s t_ns=%0t",checks,message,$time);end
endtask
initial begin #100000000;$fatal(1,"control timeout");end
initial begin
 #200;ck(!ready,"reset holds ready low");reset=0;supplied_lock=1;
 wait(dut.init_lock);t0=$realtime;
 ck(!ready,"calibration done still requires qualification");
 #500000;ck(!ready,"half millisecond not sufficient");
 // Sub-cycle low pulse before first ready must restart qualification.
 #3;supplied_lock=0;#5;supplied_lock=1;t0=$realtime;
 #1999990;ck(!ready,"5ns acquisition glitch restarts full 2ms");
 wait(ready);ck($realtime-t0>=2000000,"initial ready after fresh continuous 2ms");
 // Lose lock immediately after the FIRST ready edge, before a later init edge.
 #3;supplied_lock=0;#1;ck(!ready,"post-ready loss drops ready asynchronously");
 #4;supplied_lock=1;
 repeat(3) @(posedge clk50);#1;
 ck(dut.init_reset,"post-ready 5ns loss requests calibration restart");
 ck(dut.pll_rst,"restart actually asserts primitive and divider reset");
 wait(!dut.init_reset);ck(!ready,"no ready during restarted calibration");
 wait(dut.init_lock);t0=$realtime;
 #1999990;ck(!ready,"restarted calibration needs full 2ms");
 wait(ready);ck($realtime-t0>=2000000,"post-loss recovery qualified");
 // Global reset during ready must restart both calibration and qualification.
 #7;reset=1;#1;ck(!ready,"external reset asynchronously removes ready");
 #99;reset=0;
 wait(dut.init_lock);t0=$realtime;
 wait(ready);ck($realtime-t0>=2000000,"external reset recovery qualified");
 repeat(3) @(posedge clk50);
 supplied_lock=0;#1;ck(!ready,"sustained lock loss removes ready");
 #18000000;ck(!ready,"no false success when calibration finishes with lock low");
 supplied_lock=1;t0=$realtime;
 wait(ready);ck($realtime-t0>=2000000,"late return still needs 2ms qualification");
 $display("CONTROL_PASS checks=%0d independent_init_clk=1 real_PLL_INIT=1 analog_stub=1",checks);$finish;
end
endmodule

module TMDS_PLL_MOD(output lock,output clkout0,input clkin,input reset,
 input [5:0] icpsel,input [2:0] lpfres,input [1:0] lpfcap);
assign lock=control_tb.supplied_lock & ~reset;
assign clkout0=reset ? 1'b0 : control_tb.serial_stub;
endmodule
