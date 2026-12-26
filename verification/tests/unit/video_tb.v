`timescale 1ns/1ps
module video_tb (
    input sys_clk, pixel_clk, rst_n,
    input [7:0] eeg_sample, ecg_sample, emg_sample,
    input samples_valid,
    input [11:0] x, y,
    input de, hs, vs,
    input [3:0] health_state,
    input decision_valid,
    input [4:0] source_valid,
    input [1:0] class_out, confidence,
    input ai_ready, ai_error,
    output [23:0] wave_rgb, rgb,
    output hs_out, vs_out, de_out,
    output [7:0] selected_char
);
wire [31:0] unused_waveform_drop_count;
waveform_display #(.REQUIRE_METADATA(0)) u_wave (
    .sys_clk(sys_clk), .rst_n(rst_n), .pixel_clk(pixel_clk), .pixel_rst_n(rst_n),
    .eeg_sample(eeg_sample), .ecg_sample(ecg_sample), .emg_sample(emg_sample),
    .eeg_valid(samples_valid), .ecg_valid(samples_valid), .emg_valid(samples_valid),
    .hcount(x), .vcount(y), .de(de), .pixel_out(wave_rgb),
    .flush(1'b0), .acquisition_epoch(32'd0), .display_epoch(32'd0),
    .waveform_drop_count(unused_waveform_drop_count)
);
reg [11:0] xd[0:4], yd[0:4];
reg [9:0] ded, hsd, vsd;
integer i;
always @(posedge pixel_clk) begin
    if (!rst_n) begin
        for (i=0;i<5;i=i+1) begin xd[i]<=0; yd[i]<=0; end
        ded<=0; hsd<=0; vsd<=0;
    end else begin
        xd[0]<=x; yd[0]<=y;
        for (i=1;i<5;i=i+1) begin xd[i]<=xd[i-1]; yd[i]<=yd[i-1]; end
        ded<={ded[8:0],de}; hsd<={hsd[8:0],hs}; vsd<={vsd[8:0],vs};
    end
end
assign de_out=ded[9]; assign hs_out=hsd[9]; assign vs_out=vsd[9];
osd_overlay #(.REQUIRE_METADATA(1)) u_osd (
    .pixel_clk(pixel_clk), .rst_n(rst_n), .hcount(xd[4]), .vcount(yd[4]), .de(ded[4]),
    .class_out(class_out), .confidence(confidence), .triggered_sensors(5'd0),
    .health_state(health_state), .decision_valid(decision_valid), .source_valid(source_valid),
    .ai_ready(ai_ready), .ai_error(ai_error),
    .eeg_class(3'd0), .ecg_class(3'd0), .emg_class(3'd0),
    .spo2_raw(8'd98), .temp_raw(8'd72), .wave_pixel(wave_rgb),
    .r_out(rgb[23:16]), .g_out(rgb[15:8]), .b_out(rgb[7:0])
);
// Observation only; health-label test also checks actual font raster below.
assign selected_char=u_osd.char_ascii;
endmodule
