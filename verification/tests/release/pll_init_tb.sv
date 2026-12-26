`timescale 1ns/1ps
module pll_init_tb;
reg clk=0,rst=1,rawlock=0;
wire reset22,lock22,reset24,lock24;
wire [5:0] icp22,icp24;
wire [2:0] lpf22,lpf24;
PLL_INIT #(.CLK_PERIOD(20),.MULTI_FAC(22)) a(clk,rst,rawlock,reset22,icp22,lpf22,lock22);
PLL_INIT #(.CLK_PERIOD(20),.MULTI_FAC(24)) b(clk,rst,rawlock,reset24,icp24,lpf24,lock24);
integer n;
task tick;begin #9;clk=1;#1;clk=0;#10;end endtask
task reset_check;
begin
 rst=1;#1;
 if(reset22!==1 || reset24!==1 || lock22!==0 || lock24!==0)$fatal(1,"asynchronous reset/lock qualification failed");
 #100;if(reset22!==1 || lock22!==0)$fatal(1,"paused reset state changed");
 tick();rst=0;tick();
 if(reset22!==1 || lock22!==0)$fatal(1,"first local release edge escaped");
 tick();
end
endtask
initial begin
 #1;rst=0;#1;reset_check();rawlock=1;
 for(n=0;n<100;n=n+1)begin tick();if(lock22||lock24)$fatal(1,"uncalibrated lock exposed");end
 reset_check();
 n=0;
 while((lock22!==1 || lock24!==1) && n<1000000)begin
  tick();n=n+1;
  if(lock22!==lock24 || reset22!==reset24 || icp22!==icp24 || lpf22!==lpf24)$fatal(1,"target22/24 calibration-table bin differs");
 end
 if(n>=1000000)$fatal(1,"actual CLK_PERIOD20 calibration did not complete within bound");
 if(n<700000)$fatal(1,"calibration waits bypassed");
 $display("MEASURE calibration_cycles=%0d",n);
 rawlock=0;#1;if(lock22!==0 || lock24!==0)$fatal(1,"raw lock loss left qualified lock set");
 rawlock=1;#1;if(lock22!==1 || lock24!==1)$fatal(1,"terminal digital lock qualifier mismatch");
 rawlock=0;reset_check();
 for(n=0;n<950000;n=n+1)begin tick();if(lock22||lock24)$fatal(1,"missing raw lock manufactured success");end
 $display("CHECK_PASS pll_init_actual_period_calibration_reset_lock_gate");$finish;
end
endmodule
