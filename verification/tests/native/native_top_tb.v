`timescale 1ps/1ps
// Read-only observability wrapper. Only clocks/reset and actual external serial
// pins drive the DUT. mem_addr selects the behavioral DDR observation window.
module native_top_tb(
 input clk,ui_clk,pixel_clk,serial_clk,rst_n,corrupt_ddr,case_next_n,
 input spi_sck,spi_mosi,spi_cs_n,uart_rx_emg,i2c_scl,i2c_master_low,
 input [16:0] mem_addr,
 output [7:0] mem_byte,
 output i2c_sda_value,uart_tx,
 output boot_done,boot_run,boot_error,ai_error,model_ready,model_integrity_error,
 output sample_fire,output [15:0] sample_value,output [1:0] channel,
 output [31:0] tx_frame,tx_epoch,tx_timestamp,
 output spec_valid,output [7:0] spec_value,
 output result_valid,output [1:0] result_channel,output [2:0] result_class,
 output [31:0] result_frame,result_epoch,result_timestamp,result_model,
 output [2:0] queue_accept,frame_ready,reserve,
 output [15:0] eeg_input,ecg_input,emg_input,
 output [31:0] now_ms,eeg_count,ecg_count,emg_count,eeg_drop,ecg_drop,emg_drop,
 output [12:0] eeg_occupancy,ecg_occupancy,emg_occupancy,
 output [31:0] eeg_hwm,ecg_hwm,emg_hwm,spi_errors,uart_errors,i2c_errors,
 output [7:0] spo2,temp,output spo2_valid,temp_valid,
 output [7:0] red,green,blue,output de,hs,vs,
 output ddr_cmd_fire,ddr_data_fire,ddr_read_valid,output [2:0] ddr_cmd,
 output [28:0] ddr_addr_obs,
 output replay_trigger,mode_replay,decision_valid,decision_update,cache_done,ai_busy,
 output [1:0] replay_case,
 output [31:0] mode_epoch,eeg_epoch,ecg_epoch,emg_epoch,
 output [31:0] eeg_frame,ecg_frame,emg_frame,eeg_stamp,ecg_stamp,emg_stamp,
 output [31:0] eeg_flush,ecg_flush,emg_flush,eeg_flushed,ecg_flushed,emg_flushed,
 output [4:0] source_valid,source_stale,source_error,
 output [3:0] health_state,
 output [11:0] wave_eeg_count,wave_ecg_count,wave_emg_count,
 output [10:0] wave_eeg_ptr,
 output [31:0] wave_drops,
 output frame_latch,
 output [31:0] display_epoch,display_sequence,
 output [3:0] display_health,
 output [4:0] display_sources,
 output display_decision_valid,clock_pixel,clock_serial
);
tri1 sda;
assign sda=i2c_master_low ? 1'b0:1'bz;
assign i2c_sda_value=sda;
// Explicit capacity-burst replay stress profile; physical top defaults remain paced.
healthcare_soc_top #(.DDR_NATIVE_ADDR_UNIT_BYTES(1),.DDR_SIMULATION_ONLY(1),.REPLAY_FAST(1)) dut(
 .clk(clk),.rst_n(rst_n),.case_next_n(case_next_n),.uart_rx_emg(uart_rx_emg),.uart_tx_debug(uart_tx),
 .spi_sck(spi_sck),.spi_mosi(spi_mosi),.spi_cs_n(spi_cs_n),.i2c_scl(i2c_scl),.i2c_sda(sda),
 .weight_load_done(boot_done),.weight_load_error(boot_error));
assign mem_byte=dut.u_ddr3.mem[mem_addr];
assign boot_run=dut.boot_run_enable;
assign ai_error=dut.ai_error_any;
assign model_ready=dut.ai_model_ready;
assign model_integrity_error=dut.model_integrity_error;
assign sample_fire=dut.u_shared_ai.sample_fire;
assign sample_value=dut.u_shared_ai.selected_sample;
assign channel=dut.u_shared_ai.channel;
assign tx_frame=dut.u_shared_ai.tx_frame_id;
assign tx_epoch=dut.u_shared_ai.tx_epoch;
assign tx_timestamp=dut.u_shared_ai.tx_timestamp;
assign spec_valid=dut.u_shared_ai.spec_shared_valid;
assign spec_value=dut.u_shared_ai.spec_shared;
assign result_valid=dut.result_valid;
assign result_channel=dut.result_channel;
assign result_class=result_channel==0?dut.eeg_class_core:result_channel==1?dut.ecg_class_core:dut.emg_class_core;
assign result_frame=dut.result_frame_id;
assign result_epoch=dut.result_epoch;
assign result_timestamp=dut.result_timestamp;
assign result_model=dut.result_model_id;
assign queue_accept={dut.u_fifo_emg.queue_accept,dut.u_fifo_ecg.queue_accept,dut.u_fifo_eeg.queue_accept};
assign frame_ready={dut.emg_frame_ready,dut.ecg_frame_ready,dut.eeg_frame_ready};
assign reserve={dut.emg_reserve,dut.ecg_reserve,dut.eeg_reserve};
assign eeg_input=dut.u_fifo_eeg.sample_in;
assign ecg_input=dut.u_fifo_ecg.sample_in;
assign emg_input=dut.u_fifo_emg.sample_in;
assign now_ms=dut.timestamp_ms;
assign eeg_count=dut.eeg_accepted_count;assign ecg_count=dut.ecg_accepted_count;assign emg_count=dut.emg_accepted_count;
assign eeg_drop=dut.eeg_drop_count;assign ecg_drop=dut.ecg_drop_count;assign emg_drop=dut.emg_drop_count;
assign eeg_occupancy=dut.eeg_occupancy;assign ecg_occupancy=dut.ecg_occupancy;assign emg_occupancy=dut.emg_occupancy;
assign eeg_hwm=dut.eeg_high_water;assign ecg_hwm=dut.ecg_high_water;assign emg_hwm=dut.emg_high_water;
assign spi_errors=dut.spi_protocol_error_count;assign uart_errors=dut.uart_protocol_error_count;assign i2c_errors=dut.vitals_protocol_error_count;
assign spo2=dut.u_i2c.spo2_raw;assign temp=dut.u_i2c.temp_raw;
assign spo2_valid=dut.u_i2c.spo2_valid;assign temp_valid=dut.u_i2c.temp_valid;
assign red=dut.r_osd;assign green=dut.g_osd;assign blue=dut.b_osd;
assign de=dut.de_dvi;assign hs=dut.hs_dvi;assign vs=dut.vs_dvi;
assign ddr_cmd_fire=dut.u_ddr3.cmd_en&&dut.u_ddr3.cmd_ready;
assign ddr_data_fire=dut.u_ddr3.wr_data_en&&dut.u_ddr3.wr_data_rdy;
assign ddr_read_valid=dut.u_ddr3.rd_data_valid;
assign ddr_cmd=dut.u_ddr3.cmd;assign ddr_addr_obs=dut.u_ddr3.addr;
assign replay_trigger=dut.replay_trigger;assign mode_replay=dut.mode_replay;
assign replay_case=dut.replay_case;assign mode_epoch=dut.mode_epoch;
assign eeg_epoch=dut.eeg_epoch;assign ecg_epoch=dut.ecg_epoch;assign emg_epoch=dut.emg_epoch;
assign eeg_frame=dut.eeg_frame_id;assign ecg_frame=dut.ecg_frame_id;assign emg_frame=dut.emg_frame_id;
assign eeg_stamp=dut.eeg_frame_timestamp;assign ecg_stamp=dut.ecg_frame_timestamp;assign emg_stamp=dut.emg_frame_timestamp;
assign eeg_flush=dut.eeg_flush_count;assign ecg_flush=dut.ecg_flush_count;assign emg_flush=dut.emg_flush_count;
assign eeg_flushed=dut.eeg_flushed_samples;assign ecg_flushed=dut.ecg_flushed_samples;assign emg_flushed=dut.emg_flushed_samples;
assign source_valid=dut.source_valid;assign source_stale=dut.source_stale;assign source_error=dut.source_error;
assign health_state=dut.health_state;assign decision_valid=dut.decision_valid;assign decision_update=dut.decision_update;
assign cache_done=dut.u_shared_ai.prefetch_done;assign ai_busy=dut.ai_busy;
assign wave_eeg_count=dut.u_wave.eeg_initialized;assign wave_ecg_count=dut.u_wave.ecg_initialized;assign wave_emg_count=dut.u_wave.emg_initialized;
assign wave_eeg_ptr=dut.u_wave.eeg_wr_ptr;assign wave_drops=dut.waveform_drop_count;
assign frame_latch=dut.vs&&!dut.display_vs_previous;
assign display_epoch=dut.mode_epoch_pix;assign display_sequence=dut.display_sequence_pix;
assign display_health=dut.health_state_pix;assign display_sources=dut.source_valid_pix;assign display_decision_valid=dut.decision_valid_pix;
assign clock_pixel=dut.pixel_clk;assign clock_serial=dut.serial_clk;
endmodule
