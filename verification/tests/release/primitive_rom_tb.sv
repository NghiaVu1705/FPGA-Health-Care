`timescale 1ns/1ps
module primitive_rom_tb #(parameter EXPECTED_LATENCY=1);
reg clk=0;
reg [5:0] ha=0;
reg [4:0] ta=0;
wire [7:0] hd;
wire [31:0] td;
reg [7:0] he [0:63];
reg [31:0] te [0:31];
reg gsri=0;
GSR GSR(.GSRI(gsri));
gowin_bsram_hamming h(.clk(clk),.addr(ha),.dout(hd));
gowin_bsram_twiddle t(.clk(clk),.addr(ta),.dout(td));
integer i,passnum,last_h,last_t;
task tick;
begin #9;clk=1;#1;clk=0;#10;end
endtask
initial begin
 $readmemh("hamming.hex",he);$readmemh("twiddle.hex",te);
 #1;gsri=1;tick();tick();last_h=0;last_t=0;
 for(passnum=0;passnum<3;passnum=passnum+1)begin
  for(i=0;i<64;i=i+1)begin
   ha=6'((i*13+passnum*17)%64);ta=5'((i*7+passnum*11)%32);
   tick();
   if(hd!==he[EXPECTED_LATENCY==1 ? ha : last_h])$fatal(1,"hamming fullword/registered pipeline mismatch addr=%0d got=%h expected=%h",ha,hd,he[EXPECTED_LATENCY==1 ? ha : last_h]);
   if(td!==te[EXPECTED_LATENCY==1 ? ta : last_t])$fatal(1,"twiddle fullword/registered pipeline mismatch addr=%0d got=%h expected=%h",ta,td,te[EXPECTED_LATENCY==1 ? ta : last_t]);
   last_h=ha;last_t=ta;
  end
 end
 tick();if(hd!==he[last_h] || td!==te[last_t])$fatal(1,"last word lost");
 $display("CHECK_PASS actual_primitive_rom_all_words_and_registered_latency");
 $finish;
end
endmodule
