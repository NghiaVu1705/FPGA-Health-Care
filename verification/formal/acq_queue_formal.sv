// Bounded control/data conservation proof, DEPTH=4 FRAME=2 abstraction.
// Real 4096/2048 configuration is tested by acq_queue/core.
module acq_queue_formal(input clk);
(* anyseq *) reg rst_n,flush,sample_valid,reserve,ready;
(* anyseq *) reg [15:0] sample_in;
wire [15:0] data;
wire valid,frame_ready,reserved,queue_accept,overflow_error;
wire [2:0] occupancy;
wire [31:0] epoch,accepted_count;
frame_sample_queue #(.DEPTH(4),.AW(2),.FRAME_SAMPLES(2)) dut (
 .clk(clk),.rst_n(rst_n),.flush(flush),.sample_in(sample_in),.sample_valid(sample_valid),
 .acquisition_timestamp(32'd0),.reserve(reserve),.ready(ready),
 .data(data),.valid(valid),.frame_ready(frame_ready),.reserved(reserved),
 .queue_accept(queue_accept),.occupancy(occupancy),.epoch(epoch),
 .overflow_error(overflow_error),.accepted_count(accepted_count)
);
reg past_valid=0;
reg [15:0] oracle[0:3];
reg [1:0] wptr,rptr;
reg [2:0] count;
wire reject_new=sample_valid&&count==4&&!flush;
always @(posedge clk) begin
 past_valid<=1;
 if(!past_valid)assume(!rst_n);
 else assume(rst_n); // One startup reset; arbitrary synchronous stream flush.
 if(!rst_n)begin count<=0;wptr<=0;rptr<=0;end
 else begin
  assert(occupancy==count);
  assert(occupancy<=4);
  assert(!valid||reserved);
  assert(!frame_ready||(!reserved&&count>=2));
  assert(!queue_accept||(sample_valid&&count<4&&!flush));
  if(valid&&ready)assert(data==oracle[rptr]);
  if(past_valid&&$past(rst_n&&valid&&!ready)&&!flush&&!reject_new) begin
   assert(valid);
   assert(data==$past(data));
  end
  if(flush||reject_new)begin count<=0;wptr<=0;rptr<=0;end
  else begin
   if(queue_accept)begin oracle[wptr]<=sample_in;wptr<=wptr+1'b1;end
   if(valid&&ready)rptr<=rptr+1'b1;
   case({queue_accept,valid&&ready})
    2'b10:count<=count+1'b1;
    2'b01:count<=count-1'b1;
    default:begin end
   endcase
  end
  cover(reserved&&valid);
  cover(overflow_error&&epoch!=0);
  cover(accepted_count>=8&&count==0);
 end
end
endmodule
