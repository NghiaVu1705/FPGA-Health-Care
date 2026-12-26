// Lossless one-transaction mailbox for the declared SIMULATION_ONLY native
// profile: 256 data bits, active-high byte mask, write=0/read=1, one response
// with end=1 per read, command/data independent. Client addresses are BYTEs.
// Held bundled payload crosses after a two-flop request synchronizer; source
// does not overwrite it until a synchronized acknowledgement. Response bundle
// is likewise held until the next request. Constrain these stable bundles to
// their destination capture registers; this RTL is not a physical CDC proof.
// rst_n must reset BOTH controller and all clients. ui_rst_n alone or lost
// calibration after arming quarantines until rst_n; never reuse an ID-less
// controller after local cancellation. Native reset polarity is parent-owned.
module ddr_native_cdc_adapter #(
 parameter integer NATIVE_ADDR_UNIT_BYTES=1,
 parameter integer SIMULATION_ONLY=1,
 parameter integer TIMEOUT_CYCLES=65536
)(
 input sys_clk,input rst_n,input ui_clk,input ui_rst_n,input ui_calib_complete,
 output calib_complete_sys,output busy,output error,
 input [2:0] s_cmd,input s_cmd_en,input [28:0] s_addr,
 input [255:0] s_wr_data,input s_wr_data_en,input s_wr_data_end,input [31:0] s_wr_data_mask,
 output s_cmd_ready,output s_wr_data_rdy,
 output reg [255:0] s_rd_data,output reg s_rd_data_valid,output reg s_rd_data_end,
 output [2:0] m_cmd,output m_cmd_en,output [28:0] m_addr,
 output [255:0] m_wr_data,output m_wr_data_en,output m_wr_data_end,output [31:0] m_wr_data_mask,
 input m_cmd_ready,input m_wr_data_rdy,
 input [255:0] m_rd_data,input m_rd_data_valid,input m_rd_data_end
);
localparam integer ADDR_SHIFT=$clog2(NATIVE_ADDR_UNIT_BYTES);
localparam IDLE=0,ISSUE=1,READ=2,FAULT=3;
// Only the release chains use raw coordinated reset. Functional registers
// assert reset asynchronously but leave it on their own clock boundary.
/* verilator lint_off SYNCASYNCNET */
(* ASYNC_REG="TRUE", syn_preserve=1, syn_srlstyle="registers" *) reg [1:0] sys_release,ui_release;
/* verilator lint_on SYNCASYNCNET */
always @(posedge sys_clk or negedge rst_n)
 if(!rst_n)sys_release<=0;else sys_release<={sys_release[0],1'b1};
always @(posedge ui_clk or negedge rst_n)
 if(!rst_n)ui_release<=0;else ui_release<={ui_release[0],1'b1};
(* syn_maxfan=32 *) wire sys_local_rst_n=sys_release[1];
(* syn_maxfan=32 *) wire ui_local_rst_n=ui_release[1];
reg [2:0] cmd_hold;
reg [28:0] addr_hold;
reg [255:0] data_hold;
reg [31:0] mask_hold;
reg have_cmd,have_data,inflight,req_toggle,sys_fault;
reg ack_toggle,ui_fault,ui_calib_r;
reg [255:0] response_hold;
reg response_end;
(* ASYNC_REG="TRUE", syn_preserve=1, syn_srlstyle="registers" *) reg [1:0] ack_sync,req_sync,calib_sync,error_sync;
reg [31:0] sys_timer;
assign calib_complete_sys=calib_sync[1]&&!error&&sys_release[1];
assign error=sys_fault||error_sync[1];
assign busy=have_cmd||have_data||inflight;
assign s_cmd_ready=calib_complete_sys&&!have_cmd&&!inflight;
assign s_wr_data_rdy=calib_complete_sys&&!have_data&&!inflight&&(!have_cmd||cmd_hold==0);
// Decouple wide 256-bit data_hold/s_rd_data CE trees into 4x64-bit preserved banks
// to cut fanout and keep calib/error off the 288-bit write-data enable cone.
// Control FSM below retains exact ownership/fault priority; speculative idle
// loads to data_hold before have_data=1 can never launch a native transfer.
wire wr_data_capture_en = s_wr_data_en && !have_data && !inflight && (!have_cmd || cmd_hold==0);
(* syn_keep = 1 *) wire wr_cap_b0 = wr_data_capture_en;
(* syn_keep = 1 *) wire wr_cap_b1 = wr_data_capture_en;
(* syn_keep = 1 *) wire wr_cap_b2 = wr_data_capture_en;
(* syn_keep = 1 *) wire wr_cap_b3 = wr_data_capture_en;
wire rd_data_capture_en = !error && sys_release[1] && inflight && (ack_sync[1]==req_toggle) && (cmd_hold==1);
(* syn_keep = 1 *) wire rd_cap_b0 = rd_data_capture_en;
(* syn_keep = 1 *) wire rd_cap_b1 = rd_data_capture_en;
(* syn_keep = 1 *) wire rd_cap_b2 = rd_data_capture_en;
(* syn_keep = 1 *) wire rd_cap_b3 = rd_data_capture_en;
always @(posedge sys_clk or negedge sys_local_rst_n) begin
 if(!sys_local_rst_n)begin
  data_hold<=0;mask_hold<=0;s_rd_data<=0;
 end else begin
  if(wr_cap_b0)begin data_hold[  0+:64]<=s_wr_data[  0+:64];mask_hold[ 0+:8]<=s_wr_data_mask[ 0+:8];end
  if(wr_cap_b1)begin data_hold[ 64+:64]<=s_wr_data[ 64+:64];mask_hold[ 8+:8]<=s_wr_data_mask[ 8+:8];end
  if(wr_cap_b2)begin data_hold[128+:64]<=s_wr_data[128+:64];mask_hold[16+:8]<=s_wr_data_mask[16+:8];end
  if(wr_cap_b3)begin data_hold[192+:64]<=s_wr_data[192+:64];mask_hold[24+:8]<=s_wr_data_mask[24+:8];end
  if(rd_cap_b0)s_rd_data[  0+:64]<=response_hold[  0+:64];
  if(rd_cap_b1)s_rd_data[ 64+:64]<=response_hold[ 64+:64];
  if(rd_cap_b2)s_rd_data[128+:64]<=response_hold[128+:64];
  if(rd_cap_b3)s_rd_data[192+:64]<=response_hold[192+:64];
 end
end
always @(posedge sys_clk or negedge sys_local_rst_n) begin
 if(!sys_local_rst_n)begin
  cmd_hold<=0;addr_hold<=0;have_cmd<=0;have_data<=0;
  inflight<=0;req_toggle<=0;sys_fault<=0;ack_sync<=0;calib_sync<=0;error_sync<=0;
  s_rd_data_valid<=0;s_rd_data_end<=0;sys_timer<=0;
 end else begin
  ack_sync<={ack_sync[0],ack_toggle};
  calib_sync<={calib_sync[0],ui_calib_r};
  error_sync<={error_sync[0],ui_fault};
  s_rd_data_valid<=0;s_rd_data_end<=0;
  if(!error && sys_release[1])begin
   if(s_cmd_en&&s_cmd_ready)begin
    have_cmd<=1;cmd_hold<=s_cmd;addr_hold<=s_addr;
    if((s_cmd!=0&&s_cmd!=1)||s_addr[4:0]!=0||
       (s_cmd==1&&(have_data||(s_wr_data_en&&s_wr_data_rdy))))sys_fault<=1;
   end
   if(s_wr_data_en&&s_wr_data_rdy)begin
    have_data<=1;
    if(!s_wr_data_end)sys_fault<=1;
   end
   if(!inflight&&have_cmd&&(cmd_hold==1||have_data))begin
    req_toggle<=~req_toggle;inflight<=1;sys_timer<=0;
   end else if(inflight&&ack_sync[1]==req_toggle)begin
    inflight<=0;have_cmd<=0;have_data<=0;sys_timer<=0;
    if(cmd_hold==1)begin
     s_rd_data_valid<=1;s_rd_data_end<=response_end;
    end
   end else if(busy)begin
    // Includes partial command/data collection and a paused UI clock. This
    // watchdog is in sys cycles, independently of UI native watchdogs.
    if(sys_timer==TIMEOUT_CYCLES-1)sys_fault<=1;
    else sys_timer<=sys_timer+1'b1;
   end else sys_timer<=0;
  end
 end
end
reg [1:0] state;
reg [2:0] cmd_ui;
reg [28:0] addr_ui;
reg [255:0] data_ui;
reg [31:0] mask_ui,cmd_timer,data_timer,read_timer;
reg cmd_done,data_done,armed;
(* ASYNC_REG="TRUE", syn_preserve=1, syn_srlstyle="registers" *) reg [1:0] sys_fault_sync;
wire cmd_fire=m_cmd_en&&m_cmd_ready;
wire data_fire=m_wr_data_en&&m_wr_data_rdy;
wire response_allowed=state==READ||(state==ISSUE&&cmd_ui==1&&cmd_fire);
assign m_cmd=cmd_ui;
assign m_addr=addr_ui;
assign m_cmd_en=state==ISSUE&&!cmd_done&&!ui_fault&&!sys_fault_sync[1]&&ui_rst_n&&ui_calib_complete;
assign m_wr_data=data_ui;
assign m_wr_data_mask=mask_ui;
assign m_wr_data_en=state==ISSUE&&cmd_ui==0&&!data_done&&!ui_fault&&!sys_fault_sync[1]&&ui_rst_n&&ui_calib_complete;
assign m_wr_data_end=m_wr_data_en;
// Payload storage has a short state/request enable. Fault priority stays in
// the control FSM below: speculative storage on a fault edge cannot issue a
// native transfer or acknowledge a response, and FAULT prevents any reuse.
always @(posedge ui_clk or negedge ui_local_rst_n)begin
 if(!ui_local_rst_n)begin
  cmd_ui<=0;addr_ui<=0;data_ui<=0;mask_ui<=0;
  response_hold<=0;response_end<=0;
 end else begin
  if(state==IDLE&&req_sync[1]!=ack_toggle)begin
   cmd_ui<=cmd_hold;addr_ui<=addr_hold>>ADDR_SHIFT;
   data_ui<=data_hold;mask_ui<=mask_hold;
  end
  if(m_rd_data_valid&&(state==READ||(state==ISSUE&&cmd_ui==1&&!cmd_done)))begin
   response_hold<=m_rd_data;response_end<=m_rd_data_end;
  end
 end
end
always @(posedge ui_clk or negedge ui_local_rst_n)begin
 if(!ui_local_rst_n)begin
  req_sync<=0;ack_toggle<=0;ui_fault<=0;ui_calib_r<=0;
  state<=IDLE;
  cmd_timer<=0;data_timer<=0;read_timer<=0;cmd_done<=0;data_done<=0;armed<=0;sys_fault_sync<=0;
 end else begin
  ui_calib_r<=ui_calib_complete&&ui_rst_n&&ui_release[1];
  req_sync<={req_sync[0],req_toggle};sys_fault_sync<={sys_fault_sync[0],sys_fault};
  if(ui_release[1]&&ui_rst_n&&ui_calib_complete)armed<=1;
  if((armed&&(!ui_rst_n||!ui_calib_complete))||sys_fault_sync[1]||
     (m_rd_data_valid&&(!response_allowed||!m_rd_data_end)))begin
   ui_fault<=1;state<=FAULT;
  end else if(ui_release[1]&&ui_rst_n&&ui_calib_complete&&!ui_fault)case(state)
   IDLE:if(req_sync[1]!=ack_toggle)begin
    cmd_done<=0;data_done<=0;cmd_timer<=0;data_timer<=0;read_timer<=0;state<=ISSUE;
   end
   ISSUE:begin
    if(cmd_fire)cmd_done<=1;
    if(data_fire)data_done<=1;
    if(cmd_ui==1&&cmd_fire)begin
     if(m_rd_data_valid)begin
      ack_toggle<=req_sync[1];state<=IDLE;
     end else state<=READ;
    end else if(cmd_ui==0&&(cmd_done||cmd_fire)&&(data_done||data_fire))begin
     ack_toggle<=req_sync[1];state<=IDLE;
    end else if((!cmd_done&&!cmd_fire&&cmd_timer==TIMEOUT_CYCLES-1)||
                (cmd_ui==0&&!data_done&&!data_fire&&data_timer==TIMEOUT_CYCLES-1))begin
     ui_fault<=1;state<=FAULT;
    end else begin
     if(!cmd_done&&!cmd_fire)cmd_timer<=cmd_timer+1'b1;
     if(!data_done&&!data_fire)data_timer<=data_timer+1'b1;
    end
   end
   READ:begin
    if(m_rd_data_valid)begin
     ack_toggle<=req_sync[1];state<=IDLE;
    end else if(read_timer==TIMEOUT_CYCLES-1)begin ui_fault<=1;state<=FAULT;end
    else read_timer<=read_timer+1'b1;
   end
   FAULT:begin end
   default:begin ui_fault<=1;state<=FAULT;end
  endcase
 end
end
// Elaboration guards are also exercised in prebuild/DV. No vendor assertion is
// implied by the generic translation parameter; verified profiles are gated by
// integration/build policy.
initial begin
 if(NATIVE_ADDR_UNIT_BYTES!=1&&NATIVE_ADDR_UNIT_BYTES!=2&&NATIVE_ADDR_UNIT_BYTES!=4&&NATIVE_ADDR_UNIT_BYTES!=8)
  $error("unsupported native address unit");
 if(TIMEOUT_CYCLES<1)$error("TIMEOUT_CYCLES must be positive");
end
endmodule
