`timescale 1ns/1ps
module serial_i2c_tb (
    input sys_clk, rst_n, scl, sda_drive_low,
    output sda_in,
    output [7:0] spo2_raw,temp_raw,
    output data_updated,spo2_valid,temp_valid,spo2_updated,temp_updated,
    output [31:0] spo2_timestamp,temp_timestamp,
    output input_invalid,
    output [31:0] accepted_count,protocol_error_count
);
tri1 bus_sda;
assign bus_sda = sda_drive_low ? 1'b0 : 1'bz;
assign sda_in=bus_sda;
i2c_slave u_dut (.sys_clk(sys_clk),.rst_n(rst_n),.scl(scl),.sda(bus_sda),
.spo2_raw(spo2_raw),.temp_raw(temp_raw),.data_updated(data_updated),
.spo2_valid(spo2_valid),.temp_valid(temp_valid),.spo2_updated(spo2_updated),.temp_updated(temp_updated),
.spo2_timestamp(spo2_timestamp),.temp_timestamp(temp_timestamp),.input_invalid(input_invalid),
.accepted_count(accepted_count),.protocol_error_count(protocol_error_count));
endmodule
