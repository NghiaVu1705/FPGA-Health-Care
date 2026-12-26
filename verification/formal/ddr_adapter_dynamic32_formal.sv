// P-DDR-01/02 digital multiclock control proof of the frozen real adapter.
// One logical transaction after an initial coordinated reset; all clocks may
// use2/4-global-tick periods, arbitrary initial UI phase and a two-tick UI pause.
// This is an explicit digital schedule envelope, not all async clock traces. TIMEOUT=16 is a legal
// reduced control parameter. No fairness / native-ready / response-end / reset
// assumptions hide faults. Source inputs and response data are arbitrary each global tick; independent
// scoreboards snapshot only accepted command/data/response edges,
// and each logical source half is submitted once. No metastability model.
module ddr_adapter_formal;
reg [6:0] tick=0;
(* anyconst *) reg ui_slow;
(* anyconst *) reg [1:0] ui_phase;
(* anyconst *) reg [5:0] pause_at;
wire [6:0] shifted_tick=tick+{5'd0,ui_phase};
reg sys_clk=0,ui_clk=0;
always @($global_clock)begin
 if(tick!=127)tick<=tick+1'b1;
 sys_clk<=tick[0];
 if(tick!={1'b0,pause_at}&&tick!=({1'b0,pause_at}+7'd1))
  ui_clk<=ui_slow?shifted_tick[1]:shifted_tick[0];
end
wire rst_n=tick>=2;
(* anyseq *) reg ui_rst_n,ui_calib_complete;
(* anyseq *) reg offer_command,offer_data;
(* anyconst *) reg is_read;
(* anyseq *) reg [23:0] address_words;
(* anyseq *) reg [255:0] payload,response_payload;
(* anyseq *) reg [31:0] mask;
(* anyseq *) reg m_cmd_ready,m_wr_data_rdy,m_rd_data_valid,m_rd_data_end;
wire [28:0] address={address_words,5'd0};
wire [2:0] s_cmd=is_read?3'd1:3'd0;
reg src_cmd_seen=0,src_data_seen=0;
reg [28:0] expected_addr=0;
reg [255:0] expected_data=0,expected_response=0;
reg [31:0] expected_mask=0;
reg native_response_seen=0;
wire s_cmd_en=offer_command&&!src_cmd_seen;
wire s_wr_data_en=offer_data&&!src_data_seen&&!is_read;
wire s_cmd_ready,s_wr_data_rdy,s_rd_data_valid,s_rd_data_end,busy,error,calib_complete_sys;
wire [255:0] s_rd_data,m_wr_data;
wire [2:0] m_cmd;wire m_cmd_en,m_wr_data_en,m_wr_data_end;
wire [28:0] m_addr;wire [31:0] m_wr_data_mask;
ddr_native_cdc_adapter #(.TIMEOUT_CYCLES(16),.NATIVE_ADDR_UNIT_BYTES(1),.SIMULATION_ONLY(1)) dut(
 .sys_clk(sys_clk),.rst_n(rst_n),.ui_clk(ui_clk),.ui_rst_n(ui_rst_n),.ui_calib_complete(ui_calib_complete),
 .calib_complete_sys(calib_complete_sys),.busy(busy),.error(error),
 .s_cmd(s_cmd),.s_cmd_en(s_cmd_en),.s_addr(address),.s_wr_data(payload),.s_wr_data_en(s_wr_data_en),
 .s_wr_data_end(1'b1),.s_wr_data_mask(mask),.s_cmd_ready(s_cmd_ready),.s_wr_data_rdy(s_wr_data_rdy),
 .s_rd_data(s_rd_data),.s_rd_data_valid(s_rd_data_valid),.s_rd_data_end(s_rd_data_end),
 .m_cmd(m_cmd),.m_cmd_en(m_cmd_en),.m_addr(m_addr),.m_wr_data(m_wr_data),.m_wr_data_en(m_wr_data_en),
 .m_wr_data_end(m_wr_data_end),.m_wr_data_mask(m_wr_data_mask),.m_cmd_ready(m_cmd_ready),
 .m_wr_data_rdy(m_wr_data_rdy),.m_rd_data(response_payload),.m_rd_data_valid(m_rd_data_valid),.m_rd_data_end(m_rd_data_end));
reg sys_past=0,ui_past=0;
reg native_cmd_seen=0,native_data_seen=0,returned_seen=0;
reg native_partial_seen=0,bad_end_seen=0,ui_reset_after_command=0;
wire command_fire=m_cmd_en&&m_cmd_ready;
wire data_fire=m_wr_data_en&&m_wr_data_rdy;
always @(posedge sys_clk)begin
 sys_past<=1;
 if(!rst_n)begin src_cmd_seen<=0;src_data_seen<=0;returned_seen<=0;end
 else begin
  if(s_cmd_en&&s_cmd_ready)begin src_cmd_seen<=1;expected_addr<=address;end
  if(s_wr_data_en&&s_wr_data_rdy)begin src_data_seen<=1;expected_data<=payload;expected_mask<=mask;end
  if(error)begin
   assert(!s_cmd_ready); // A01 no new command ownership after observed fault
   assert(!s_wr_data_rdy); // A02 no new data ownership after observed fault
   assert(!calib_complete_sys); // A03 fault overrides readiness
  end
  if(sys_past&&$past(rst_n&&error))begin
   assert(error); // A04 sticky quarantine
   assert(!s_rd_data_valid); // A05 no response after fault has been observed
  end
  if(s_rd_data_valid)begin
   assert(src_cmd_seen&&native_cmd_seen&&is_read); // A06 response has accepted owner
   assert(!returned_seen); // A07 no duplicate sys response
   assert(s_rd_data_end); // A08 valid framing
   assert(native_response_seen&&s_rd_data==expected_response); // A09 coherent full256-bit response
   returned_seen<=1;
  end
  cover(s_rd_data_valid); // C01 read completes, not just fault-only traces
  cover(error&&native_partial_seen); // C02 error after one native write half
  cover(error&&bad_end_seen&&native_cmd_seen); // C03 malformed returned framing
  cover(error&&ui_reset_after_command); // C04 UI-only reset during transaction
 end
end
always @(posedge ui_clk)begin
 ui_past<=1;
 if(!rst_n)begin
  native_cmd_seen<=0;native_data_seen<=0;native_partial_seen<=0;bad_end_seen<=0;ui_reset_after_command<=0;native_response_seen<=0;expected_response<=0;
 end else begin
  if(is_read&&(native_cmd_seen||command_fire)&&m_rd_data_valid&&m_rd_data_end&&!native_response_seen)begin
   expected_response<=response_payload;native_response_seen<=1;
  end
  if(command_fire)begin
   assert(src_cmd_seen); // A10 no command without accepted sys ownership
   assert(!native_cmd_seen); // A11 no duplicate native command
   assert(m_cmd==s_cmd&&m_addr==expected_addr); // A12 atomic cmd/address
   native_cmd_seen<=1;
  end
  if(data_fire)begin
   assert(src_cmd_seen&&src_data_seen&&!is_read); // A13 write data has matching owner
   assert(!native_data_seen); // A14 no duplicate native data half
   assert(m_wr_data==expected_data&&m_wr_data_mask==expected_mask&&m_wr_data_end); // A15 full256 data+mask+end bundle
   native_data_seen<=1;
  end
  if(ui_past&&$past(rst_n&&m_cmd_en&&!m_cmd_ready))
   assert(m_cmd==$past(m_cmd)&&m_addr==$past(m_addr)); // A16 payload stable while command pending, including abort
  if(ui_past&&$past(rst_n&&m_wr_data_en&&!m_wr_data_rdy))
   assert(m_wr_data==$past(m_wr_data)&&m_wr_data_mask==$past(m_wr_data_mask)); // A17 pending data stable
  if(!ui_rst_n||!ui_calib_complete)begin
   assert(!m_cmd_en); // A18 no native issue under UI reset/calibration low
   assert(!m_wr_data_en); // A19 no native data under UI reset/calibration low
  end
  if((native_cmd_seen&&!native_data_seen&&!is_read)||(native_data_seen&&!native_cmd_seen))native_partial_seen<=1;
  if(native_cmd_seen&&is_read&&m_rd_data_valid&&!m_rd_data_end)bad_end_seen<=1;
  if(native_cmd_seen&&!ui_rst_n)ui_reset_after_command<=1;
  cover(native_cmd_seen&&!native_data_seen&&!is_read); // C05 command-first independent acceptance
  cover(native_data_seen&&!native_cmd_seen); // C06 data-first independent acceptance
  cover(native_cmd_seen&&native_data_seen); // C07 complete write
  cover(m_cmd_en&&!m_cmd_ready); // C08 real native stall
 end
end
endmodule
