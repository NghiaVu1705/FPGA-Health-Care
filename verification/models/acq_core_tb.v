`timescale 1ns/1ps
// Control/datapath harness, not a final-top/boot substitute. DDR is an explicit
// single-read logical-byte-address model with bounded independent stalls.
module acq_core_tb (
 input sys_clk,rst_n,flush,
 input [47:0] samples, input [2:0] sample_valid,
 input [31:0] timestamp_now,
 input ddr_calib_ok,ddr_allow,response_hold,
 input vitals_updated,spo2_valid,temp_valid,
 input [31:0] spo2_timestamp,temp_timestamp,
 input [31:0] expected_eeg_crc,expected_ecg_crc,expected_emg_crc,
 input expected_model_crc_valid,inject_prefetch_corruption,
 output model_integrity_error,
 output [2:0] frame_ready,queue_valid,reserve,queue_ready,
 output [38:0] occupancies,
 output result_valid, output [1:0] result_channel,
 output [31:0] result_frame_id,result_epoch,result_timestamp,result_model_id,
 output [8:0] classes,
 output weights_ready,weight_prefetch_error,cnn_timeout_error,decision_valid,
 output [4:0] source_valid_out,source_stale_out,source_error_out,
 output [2:0] warmup_count,
 output reg sample_fire_seen, output reg [15:0] sample_seen,
 output reg [1:0] channel_seen,
 output reg spec_valid_seen,output reg [7:0] spec_seen,
 output reg [31:0] cycle_count,read_commands
);
wire [15:0] data [0:2];
wire [31:0] ids [0:2], epochs[0:2], stamps[0:2];
wire [2:0] disc;
genvar g;
generate for(g=0;g<3;g=g+1) begin:queues
 frame_sample_queue q (.clk(sys_clk),.rst_n(rst_n),.flush(flush),
 .sample_in(samples[g*16+:16]),.sample_valid(sample_valid[g]),
 .acquisition_timestamp(timestamp_now),.reserve(reserve[g]),.ready(queue_ready[g]),
 .data(data[g]),.valid(queue_valid[g]),.frame_ready(frame_ready[g]),
 .frame_id(ids[g]),.epoch(epochs[g]),.frame_timestamp(stamps[g]),
 .discontinuity(disc[g]),.occupancy(occupancies[g*13+:13]));
end endgenerate
wire [5:0] haddr;
wire [4:0] taddr;
wire [7:0] hdata;
wire [31:0] tdata;
gowin_bsram_hamming ham (.clk(sys_clk),.addr(haddr),.dout(hdata));
gowin_bsram_twiddle tw (.clk(sys_clk),.addr(taddr),.dout(tdata));
wire [2:0] cmd;
wire cmd_en;
wire [28:0] addr;
wire cmd_ready=ddr_allow && cycle_count[2:0]!=3'd1 && cycle_count[2:0]!=3'd3;
reg [255:0] rd_data;
reg rd_valid;
reg [7:0] model0[0:26623],model1[0:26623],model2[0:26623];
integer i;
initial begin
 for(i=0;i<26624;i=i+1) begin model0[i]=0;model1[i]=0;model2[i]=0;end
 $readmemh("../rtl/roms/eeg/cnn_weights.hex",model0);
 $readmemh("../rtl/roms/ecg/cnn_weights.hex",model1);
 $readmemh("../rtl/roms/emg/cnn_weights.hex",model2);
end
reg pending;
reg [28:0] saved_addr;
reg [3:0] delay_count;
integer b;
always @(posedge sys_clk) begin
 if(!rst_n) begin
  cycle_count<=0;read_commands<=0;rd_valid<=0;rd_data<=0;pending<=0;delay_count<=0;saved_addr<=0;
 end else begin
  cycle_count<=cycle_count+1'b1;rd_valid<=0;
  if(cmd_en && cmd_ready) begin
   if(pending) $fatal(1,"multiple outstanding core reads");
   pending<=1;saved_addr<=addr;delay_count<=3+cycle_count[1:0];read_commands<=read_commands+1'b1;
  end
  if(pending && !response_hold) begin
   if(delay_count!=0) delay_count<=delay_count-1'b1;
   else begin
    for(b=0;b<32;b=b+1) begin
     if(saved_addr<26624)rd_data[b*8+:8]<=model0[saved_addr+b] ^ ((inject_prefetch_corruption && saved_addr==0 && b==0) ? 8'h01 : 8'h00);
     else if(saved_addr>=65536 && saved_addr<92160)rd_data[b*8+:8]<=model1[saved_addr-65536+b];
     else if(saved_addr>=131072 && saved_addr<157696)rd_data[b*8+:8]<=model2[saved_addr-131072+b];
     else $fatal(1,"unexpected byte address");
    end
    pending<=0;rd_valid<=1;
   end
  end
 end
end
biomed_ai_subsystem #(.EXTENDED_CONTRACT(1), .ENABLE_APB(0)) u_core (
 .sys_clk(sys_clk),.rst_n(rst_n),.acquisition_flush(flush),.timestamp_now(timestamp_now),
 .expected_eeg_crc(expected_eeg_crc),.expected_ecg_crc(expected_ecg_crc),.expected_emg_crc(expected_emg_crc),
 .expected_model_crc_valid(expected_model_crc_valid),.model_integrity_error(model_integrity_error),
 .eeg_sample(data[0]),.eeg_valid(queue_valid[0]),.eeg_ready(queue_ready[0]),.eeg_frame_ready(frame_ready[0]),.eeg_reserve(reserve[0]),
 .ecg_sample(data[1]),.ecg_valid(queue_valid[1]),.ecg_ready(queue_ready[1]),.ecg_frame_ready(frame_ready[1]),.ecg_reserve(reserve[1]),
 .emg_sample(data[2]),.emg_valid(queue_valid[2]),.emg_ready(queue_ready[2]),.emg_frame_ready(frame_ready[2]),.emg_reserve(reserve[2]),
 .eeg_epoch(epochs[0]),.ecg_epoch(epochs[1]),.emg_epoch(epochs[2]),
 .eeg_frame_id(ids[0]),.ecg_frame_id(ids[1]),.emg_frame_id(ids[2]),
 .eeg_frame_timestamp(stamps[0]),.ecg_frame_timestamp(stamps[1]),.emg_frame_timestamp(stamps[2]),
 .eeg_discontinuity(disc[0]),.ecg_discontinuity(disc[1]),.emg_discontinuity(disc[2]),
 .spo2_raw(8'd98),.temp_raw(8'd74),.vitals_updated(vitals_updated),
 .spo2_valid(spo2_valid),.temp_valid(temp_valid),.spo2_timestamp(spo2_timestamp),.temp_timestamp(temp_timestamp),
 .ddr_calib_ok(ddr_calib_ok),.hamming_rom_addr(haddr),.hamming_rom_data(hdata),.twiddle_rom_addr(taddr),.twiddle_rom_data(tdata),
 .ddr_cmd_ready(cmd_ready),.ddr_cmd(cmd),.ddr_cmd_en(cmd_en),.ddr_addr(addr),.ddr_rd_data(rd_data),.ddr_rd_data_valid(rd_valid),.ddr_rd_data_end(rd_valid),
 .weights_ready(weights_ready),.weight_prefetch_error(weight_prefetch_error),.cnn_timeout_error(cnn_timeout_error),
 .result_valid(result_valid),.result_channel(result_channel),.result_frame_id(result_frame_id),.result_epoch(result_epoch),.result_timestamp(result_timestamp),.result_model_id(result_model_id),
 .eeg_class_out(classes[2:0]),.ecg_class_out(classes[5:3]),.emg_class_out(classes[8:6]),
 .source_valid_out(source_valid_out),.source_stale_out(source_stale_out),.source_error_out(source_error_out),.decision_valid(decision_valid),.warmup_count(warmup_count)
);
always @(posedge sys_clk) begin
 sample_fire_seen<=rst_n && u_core.sample_fire;
 sample_seen<=u_core.selected_sample;channel_seen<=u_core.active_channel;
 spec_valid_seen<=rst_n && u_core.spec_shared_valid;spec_seen<=u_core.spec_shared;
end
endmodule
