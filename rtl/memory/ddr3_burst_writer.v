// Logical BYTE-address stream writer. SIMULATION_ONLY 256-bit/active-high mask
// profile; native address conversion belongs to ddr_native_cdc_adapter.
// Command and data are independent ready/valid channels. Each half is held
// until its own acceptance and is never replayed. Timeout is N consecutive
// stalled owner-clock edges; acceptance at the Nth edge wins. Error requires
// coordinated controller/bridge/client reset (rst_n), never automatic retry.
module ddr3_burst_writer #(
    parameter CMD_WRITE = 3'b000,
    parameter integer TIMEOUT_CYCLES = 65536
)(
    input sys_clk, input rst_n, input start,
    input [28:0] base_addr, input [31:0] byte_count,
    output reg busy, output reg done, output reg error,
    input [7:0] stream_data, input stream_valid, output stream_ready,
    input ddr_cmd_ready, output [2:0] ddr_cmd, output ddr_cmd_en,
    output [28:0] ddr_addr,
    input ddr_wr_data_rdy, output [255:0] ddr_wr_data,
    output ddr_wr_data_en, output ddr_wr_data_end,
    output [31:0] ddr_wr_data_mask
);
localparam IDLE=0,FILL=1,ISSUE=2,DONE=3,FAULT=4;
reg [2:0] state;
reg [255:0] word_buf;
reg [5:0] fill_count;
reg [31:0] remaining, mask_buf, stream_timer, cmd_timer, data_timer;
reg [28:0] addr_reg;
reg cmd_accepted, data_accepted;
wire cmd_fire = ddr_cmd_en && ddr_cmd_ready;
wire data_fire = ddr_wr_data_en && ddr_wr_data_rdy;
assign stream_ready = state==FILL && !error;
assign ddr_cmd = CMD_WRITE;
assign ddr_cmd_en = state==ISSUE && !cmd_accepted && !error;
assign ddr_addr = addr_reg;
assign ddr_wr_data = word_buf;
assign ddr_wr_data_en = state==ISSUE && !data_accepted && !error;
assign ddr_wr_data_end = ddr_wr_data_en;
assign ddr_wr_data_mask = mask_buf;
always @(posedge sys_clk or negedge rst_n) begin
 if(!rst_n) begin
  state<=IDLE; busy<=0;done<=0;error<=0;word_buf<=0;fill_count<=0;
  remaining<=0;addr_reg<=0;mask_buf<=32'hffffffff;
  stream_timer<=0;cmd_timer<=0;data_timer<=0;cmd_accepted<=0;data_accepted<=0;
 end else begin
  done<=0;
  case(state)
   IDLE: begin
    busy<=0;
    if(start) begin
     busy<=1;addr_reg<=base_addr;remaining<=byte_count;word_buf<=0;
     fill_count<=0;mask_buf<=32'hffffffff;stream_timer<=0;
     if(base_addr[4:0]!=0 || ({4'b0,base_addr}+{1'b0,byte_count})>33'h020000000) begin
      error<=1;busy<=0;state<=FAULT;
     end else if(byte_count==0) state<=DONE;
     else state<=FILL;
    end
   end
   FILL: begin
    if(stream_valid) begin
     stream_timer<=0; word_buf[fill_count*8+:8]<=stream_data;
     mask_buf[fill_count[4:0]]<=0;fill_count<=fill_count+1'b1;remaining<=remaining-1'b1;
     if(fill_count==31 || remaining==1) begin
      state<=ISSUE;cmd_accepted<=0;data_accepted<=0;cmd_timer<=0;data_timer<=0;
     end
    end else if(stream_timer==TIMEOUT_CYCLES-1) begin error<=1;busy<=0;state<=FAULT;end
    else stream_timer<=stream_timer+1'b1;
   end
   ISSUE: begin
    if(cmd_fire) cmd_accepted<=1;
    if(data_fire) data_accepted<=1;
    if((cmd_accepted||cmd_fire)&&(data_accepted||data_fire)) begin
     addr_reg<=addr_reg+29'd32;word_buf<=0;fill_count<=0;mask_buf<=32'hffffffff;
     stream_timer<=0;state<=(remaining==0)?DONE:FILL;
    end else if((!cmd_accepted&&!cmd_fire&&cmd_timer==TIMEOUT_CYCLES-1)||
                (!data_accepted&&!data_fire&&data_timer==TIMEOUT_CYCLES-1)) begin
     error<=1;busy<=0;state<=FAULT;
    end else begin
     if(!cmd_accepted&&!cmd_fire)cmd_timer<=cmd_timer+1'b1;
     if(!data_accepted&&!data_fire)data_timer<=data_timer+1'b1;
    end
   end
   DONE:begin done<=1;busy<=0;state<=IDLE;end
   FAULT:begin busy<=0;end
   default:begin error<=1;busy<=0;state<=FAULT;end
  endcase
 end
end
endmodule
