// Version1: C3 3C 01 80, 128-byte atomic little-endian payload, XOR of all
// preceding132bytes. Periodic snapshot; transmission never stalls acquisition.
module healthcare_telemetry #(
    parameter integer PERIOD_CYCLES = 5_000_000
)(
    input clk,input rst_n,input [1023:0] snapshot,
    output reg [7:0] tx_data,output tx_valid,input tx_ready,
    output reg [31:0] packet_count
);
reg [1023:0] held;
reg [31:0] period_count;
reg [7:0] index,checksum;
reg sending;
assign tx_valid=sending;
// Split the 1024-bit snapshot latch CE into 8x128-bit preserved enable nets
// so Gowin PnR does not promote the telemetry load pulse onto a PRIMARY clock spine.
wire snap_trigger = !sending && (period_count == 32'd0);
(* syn_keep = 1 *) wire snap_en_0 = snap_trigger;
(* syn_keep = 1 *) wire snap_en_1 = snap_trigger;
(* syn_keep = 1 *) wire snap_en_2 = snap_trigger;
(* syn_keep = 1 *) wire snap_en_3 = snap_trigger;
(* syn_keep = 1 *) wire snap_en_4 = snap_trigger;
(* syn_keep = 1 *) wire snap_en_5 = snap_trigger;
(* syn_keep = 1 *) wire snap_en_6 = snap_trigger;
(* syn_keep = 1 *) wire snap_en_7 = snap_trigger;
always @(*) begin
    case(index)
        0:tx_data=8'hc3;
        1:tx_data=8'h3c;
        2:tx_data=8'h01;
        3:tx_data=8'h80;
        132:tx_data=checksum;
        default:tx_data=held[(index-4)*8+:8];
    endcase
end
always @(posedge clk or negedge rst_n) begin
    if(!rst_n) begin
        held<=0;
    end else begin
        if(snap_en_0) held[  0+:128] <= snapshot[  0+:128];
        if(snap_en_1) held[128+:128] <= snapshot[128+:128];
        if(snap_en_2) held[256+:128] <= snapshot[256+:128];
        if(snap_en_3) held[384+:128] <= snapshot[384+:128];
        if(snap_en_4) held[512+:128] <= snapshot[512+:128];
        if(snap_en_5) held[640+:128] <= snapshot[640+:128];
        if(snap_en_6) held[768+:128] <= snapshot[768+:128];
        if(snap_en_7) held[896+:128] <= snapshot[896+:128];
    end
end
always @(posedge clk or negedge rst_n) begin
    if(!rst_n) begin
        period_count<=0;index<=0;checksum<=0;sending<=0;packet_count<=0;
    end else begin
        if(period_count == PERIOD_CYCLES-1)period_count<=0;
        else period_count<=period_count+1'b1;
        if(snap_trigger)begin
            index<=0;checksum<=0;sending<=1;
        end else if(sending && tx_ready)begin
            if(index==132)begin
                sending<=0;
                if(!(&packet_count))packet_count<=packet_count+1'b1;
            end else begin checksum<=checksum^tx_data;index<=index+1'b1;end
        end
    end
end
endmodule
