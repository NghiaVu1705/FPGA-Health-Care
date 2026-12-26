// Mode-0/MSB-first. Commit only at CS rising, after exactly 16 SCK rises.
// This intentionally changes the old bit-16 pulse: oversized CS transactions
// must not leak an already-committed prefix. Target SCK <=1MHz at sys=50MHz.
module spi_slave (
    input sys_clk, input rst_n,
    input spi_sck, input spi_mosi, input spi_cs_n,
    output reg [15:0] rx_data, output reg rx_valid, output reg [1:0] channel,
    output reg protocol_error, output reg [31:0] accepted_count,
    output reg [31:0] protocol_error_count,
    output reg [31:0] eeg_accepted_count, ecg_accepted_count,
    output reg [31:0] eeg_error_count, ecg_error_count
);
reg sck_d0,sck_d1,sck_d2,mosi_d0,mosi_d1,cs_d0,cs_d1,cs_d2;
always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        sck_d0<=0;sck_d1<=0;sck_d2<=0;mosi_d0<=0;mosi_d1<=0;
        cs_d0<=1;cs_d1<=1;cs_d2<=1;
    end else begin
        sck_d0<=spi_sck;sck_d1<=sck_d0;sck_d2<=sck_d1;
        mosi_d0<=spi_mosi;mosi_d1<=mosi_d0;
        cs_d0<=spi_cs_n;cs_d1<=cs_d0;cs_d2<=cs_d1;
    end
end
reg [15:0] shift_reg;
reg [4:0] bit_cnt;
reg first_bit;
wire cs_start = !cs_d1 && cs_d2;
wire cs_end = cs_d1 && !cs_d2;
wire sck_rise = sck_d1 && !sck_d2;
function [31:0] sat_inc;
    input [31:0] x;
    begin sat_inc = (&x) ? x : x+1'b1; end
endfunction
always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        shift_reg<=0;bit_cnt<=0;first_bit<=0;rx_data<=0;rx_valid<=0;channel<=0;
        protocol_error<=0;accepted_count<=0;protocol_error_count<=0;
        eeg_accepted_count<=0;ecg_accepted_count<=0;eeg_error_count<=0;ecg_error_count<=0;
    end else begin
        rx_valid<=0;protocol_error<=0;
        if (cs_start) begin bit_cnt<=0;shift_reg<=0;first_bit<=0; end
        else if (cs_end) begin
            if (bit_cnt == 16 && (shift_reg[15:12] == 0 || shift_reg[15:12] == 8)) begin
                rx_data <= {4'd0,shift_reg[11:0]} - 16'd2048;
                channel <= {1'b0,shift_reg[15]};rx_valid<=1;
                accepted_count<=sat_inc(accepted_count);
                if (shift_reg[15]) ecg_accepted_count<=sat_inc(ecg_accepted_count);
                else eeg_accepted_count<=sat_inc(eeg_accepted_count);
            end else begin
                protocol_error<=1;protocol_error_count<=sat_inc(protocol_error_count);
                // Attribution uses observed first type bit; zero-bit CS is unassigned.
                if (bit_cnt != 0) begin
                    if (first_bit) ecg_error_count<=sat_inc(ecg_error_count);
                    else eeg_error_count<=sat_inc(eeg_error_count);
                end
            end
            bit_cnt<=0;
        end else if (!cs_d1 && sck_rise) begin
            if (bit_cnt == 0) first_bit<=mosi_d1;
            if (bit_cnt < 16) shift_reg<={shift_reg[14:0],mosi_d1};
            if (bit_cnt < 17) bit_cnt<=bit_cnt+1'b1; // saturate oversized frame
        end
    end
end
endmodule
