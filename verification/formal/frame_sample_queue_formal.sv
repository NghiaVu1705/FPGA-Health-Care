// Reduced-parameter control proof (DEPTH4/FRAME2). Target4096/2048 is exercised
// by simulation; this harness does not claim target-depth memory proof.
module frame_sample_queue_formal(input clk,rst,flush,reserve,ready,sample_valid,
 input [15:0] sample_in, input [31:0] timestamp);
 wire [15:0] data;
 wire valid,frame_ready,reserved,discontinuity,queue_accept,overflow_error;
 wire [2:0] occupancy;
 wire [31:0] accepted_count,drop_count,flush_count,high_water,flushed_samples;
 wire [31:0] frame_id,epoch,frame_timestamp;
 frame_sample_queue #(.DEPTH(4),.AW(2),.FRAME_SAMPLES(2)) dut(
 .clk(clk),.rst_n(!rst),.flush(flush),.reserve(reserve),.ready(ready),.sample_valid(sample_valid),.sample_in(sample_in),
 .acquisition_timestamp(timestamp),.data(data),.valid(valid),.frame_ready(frame_ready),.reserved(reserved),
 .discontinuity(discontinuity),.queue_accept(queue_accept),.overflow_error(overflow_error),.occupancy(occupancy),
 .accepted_count(accepted_count),.drop_count(drop_count),.flush_count(flush_count),.high_water(high_water),
 .flushed_samples(flushed_samples),.frame_id(frame_id),.epoch(epoch),.frame_timestamp(frame_timestamp));
 reg past_valid=0;
 reg [15:0] expected[0:3];
 reg [2:0] count=0;
 reg [31:0] delivered=0;
 wire clear=flush || (sample_valid && occupancy==4);
 integer i;
 always @(posedge clk) begin
  past_valid <= 1;
  if (!past_valid) assume(rst);
  if (rst) begin count<=0;delivered<=0;end
  else begin
   if (past_valid) begin
    assert(occupancy == count);
    assert(occupancy <= 4);
    assert(accepted_count == delivered + occupancy + flushed_samples);
    assert(!valid || reserved);
    assert(!frame_ready || occupancy >= 2);
    if(valid) begin assert(count!=0);assert(data==expected[0]);end
    if(past_valid && $past(!rst && valid && !ready) && !clear && !$past(clear)) assert($stable(data));
   end
   if(clear) count<=0;
   else begin
    case({queue_accept,valid&&ready})
     2'b10: count<=count+1;
     2'b01: count<=count-1;
    endcase
    if(valid&&ready) begin
     for(i=0;i<3;i=i+1) expected[i]<=expected[i+1];
     delivered<=delivered+1;
    end
    if(queue_accept) expected[count-(valid&&ready)]<=sample_in;
   end
   cover(valid&&ready);
   cover(occupancy==4);
   cover(drop_count!=0 && delivered>=2);
  end
 end
endmodule
