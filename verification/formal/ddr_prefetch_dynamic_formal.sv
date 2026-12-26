// P-DDR-02: real prefetch RTL with legal BEATS=1 / ADDR_W=15 / TIMEOUT=4 abstraction.
// Single sys-clock 64-edge bounded control/data proof; simulation covers 1024 beats (32,768 B).
// One start after initial reset. Ready, response valid/end/data are arbitrary;
// no assumption requires a response to belong to a request (faults permitted).
module ddr_prefetch_formal(input clk);
reg past_valid=0;
reg rst_n=0;
always @(posedge clk)begin past_valid<=1;rst_n<=1;end
(* anyseq *) reg offer_start,ddr_cmd_ready,ddr_rd_data_valid,ddr_rd_data_end;
(* anyseq *) reg [23:0] address_words;
(* anyseq *) reg [255:0] response_payload;
reg [255:0] accepted_response=0;
reg started=0;
wire start=offer_start&&!started;
wire [28:0] base_addr={address_words,5'd0};
wire busy,done,error,ddr_cmd_en,cache_wr_en;
wire [2:0] ddr_cmd;wire [28:0] ddr_addr;
wire [14:0] cache_wr_addr;wire [7:0] cache_wr_data;
ddr3_weight_prefetcher #(.BEATS(1),.ADDR_W(15),.TIMEOUT_CYCLES(4)) dut(
 .sys_clk(clk),.rst_n(rst_n),.start(start),.base_addr(base_addr),.busy(busy),.done(done),.error(error),
 .ddr_cmd_ready(ddr_cmd_ready),.ddr_cmd(ddr_cmd),.ddr_cmd_en(ddr_cmd_en),.ddr_addr(ddr_addr),
 .ddr_rd_data(response_payload),.ddr_rd_data_valid(ddr_rd_data_valid),.ddr_rd_data_end(ddr_rd_data_end),
 .cache_wr_en(cache_wr_en),.cache_wr_addr(cache_wr_addr),.cache_wr_data(cache_wr_data));
reg [28:0] accepted_base;
reg command_seen=0,response_seen=0,done_seen=0;
reg [5:0] count=0;
reg timeout_seen=0,malformed_seen=0;
wire fire=ddr_cmd_en&&ddr_cmd_ready;
always @(posedge clk)begin
 if(!rst_n)begin
  started<=0;accepted_base<=0;command_seen<=0;response_seen<=0;done_seen<=0;count<=0;timeout_seen<=0;malformed_seen<=0;
 end else begin
  if(start)begin started<=1;accepted_base<=base_addr;end
  if(fire)begin
   assert(started); // P01 no native command before client request
   assert(!command_seen); // P02 one command for BEATS1; never duplicate
   assert(ddr_cmd==1&&ddr_addr==accepted_base); // P03 latched logical-byte base
   command_seen<=1;
  end
  if((command_seen||fire)&&ddr_rd_data_valid&&ddr_rd_data_end&&!response_seen&&!error)
   begin response_seen<=1;accepted_response<=response_payload;end
  if(cache_wr_en)begin
   assert(command_seen&&response_seen); // P04 cache writes have accepted command+framed response
   assert(count<32); // P05 no duplicate/wrapped writes
   assert(cache_wr_addr=={9'd0,count}); // P06 byte order, including first/last
   assert(cache_wr_data==accepted_response[count[4:0]*8+:8]); // P07 independent complete byte oracle
   count<=count+1'b1;
  end
  if(done)begin
   assert(!error); // P08 fault cannot complete
   assert(count==32&&command_seen&&response_seen); // P09 all32 accepted byte writes before done
   assert(!done_seen); // P10 no duplicate completion
   done_seen<=1;
  end
  if(error)begin
   assert(!busy&&!done&&!ddr_cmd_en&&!cache_wr_en); // P11 fault quarantines command/cache/ready
  end
  if(past_valid&&$past(rst_n&&error))assert(error); // P12 sticky until coordinated reset
  if(past_valid&&$past(rst_n&&ddr_cmd_en&&!ddr_cmd_ready))
   assert(ddr_addr==$past(ddr_addr)); // P13 stable pending command through timeout
  if(ddr_rd_data_valid&&!ddr_rd_data_end)malformed_seen<=1;
  if(command_seen&&!response_seen&&error)timeout_seen<=1;
  cover(done&&count==32); // C01 genuine complete transfer
  cover(error&&!command_seen); // C02 command stall or unsolicited-response fault
  cover(error&&timeout_seen); // C03 response timeout/quarantine
  cover(error&&malformed_seen); // C04 missing end
  cover(error&&ddr_rd_data_valid&&start==0); // C05 late response after terminal error
  cover(cache_wr_en&&cache_wr_addr==31); // C06 final byte is reachable
 end
end
endmodule
