// i2c_slave.v — slave I²C chế độ chuẩn (100 kHz)
// Bản đồ thanh ghi:
//   0x00: spo2_raw  (UINT8, [0..100] %)
//   0x01: temp_raw  (UINT8, 0.5°C/LSB; 72=36.0°C)
//
// Giao thức: Master ghi địa chỉ thanh ghi rồi đến dữ liệu.
// Địa chỉ slave 7 bit = I2C_ADDR (mặc định 0x48).
//
// Định thời ACK: slave kéo SDA xuống thấp trong TOÀN BỘ xung SCL thứ 9 — nó bắt
// đầu điều khiển ở cạnh xuống SCL thứ 8 (sau khi master nhả SDA), giữ
// qua mức cao SCL thứ 9, và nhả ở cạnh xuống SCL thứ 9. Do đó một master thật
// lấy mẫu ACK khi SCL ở mức cao sẽ đọc được 0. Trạng thái ACK cũng
// tiêu thụ trọn chu kỳ thứ 9, nên luồng bit của byte kế tiếp vẫn căn đúng.
module i2c_slave #(
    parameter I2C_ADDR = 7'h48,
    parameter integer CLK_FRE = 50
)(
    input  sys_clk,
    input  rst_n,

    // Các chân I²C
    input  scl,
    inout  sda,

    // Đầu ra thanh ghi
    output reg [7:0] spo2_raw,
    output reg [7:0] temp_raw,
    output reg       data_updated,
    output reg spo2_valid, temp_valid, spo2_updated, temp_updated,
    output reg [31:0] spo2_timestamp, temp_timestamp,
    output reg input_invalid,
    output reg [31:0] accepted_count, protocol_error_count
);

// ── Đồng bộ các đầu vào I²C ───────────────────────────────────────────────────

reg scl_d0, scl_d1, scl_d2;
reg sda_d0, sda_d1, sda_d2;

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        scl_d0<=1'b1; scl_d1<=1'b1; scl_d2<=1'b1;
        sda_d0<=1'b1; sda_d1<=1'b1; sda_d2<=1'b1;
    end else begin
        scl_d0<=scl;   scl_d1<=scl_d0; scl_d2<=scl_d1;
        sda_d0<=sda;   sda_d1<=sda_d0; sda_d2<=sda_d1;
    end
end

wire scl_rise   = ( scl_d1 & ~scl_d2);
wire scl_fall   = (~scl_d1 &  scl_d2);
wire sda_start  = (~sda_d1 &  sda_d2 &  scl_d1);  // SDA xuống khi SCL ở mức cao
wire sda_stop   = ( sda_d1 & ~sda_d2 &  scl_d1);  // SDA lên khi SCL ở mức cao

// ── FSM ──────────────────────────────────────────────────────────────────────

localparam [3:0]
    ST_IDLE    = 4'd0,
    ST_ADDR    = 4'd1,
    ST_ACK_A   = 4'd2,
    ST_REG     = 4'd3,
    ST_ACK_R   = 4'd4,
    ST_DATA    = 4'd5,
    ST_ACK_D   = 4'd6, ST_READ = 4'd7, ST_READ_ACK = 4'd8;

reg [3:0] state;
reg [7:0] read_byte;
reg master_ack;
reg [7:0] shift_reg;
reg [7:0] addr_byte;
reg [7:0] data_byte;
reg [2:0] bit_cnt;
reg [7:0] reg_addr;
reg       ack_drive;     // giữ kéo SDA xuống thấp suốt cả chu kỳ ACK (thứ 9)
reg       ack_clk_rose;  // đã thấy cạnh lên SCL thứ 9 trong một trạng thái ACK

localparam integer MS_CYCLES = CLK_FRE * 1000;
localparam integer MSW = $clog2(MS_CYCLES);
localparam integer MS_LAST_I = MS_CYCLES-1;
localparam [MSW-1:0] MS_LAST = MS_LAST_I[MSW-1:0];
reg [MSW-1:0] ms_divider;
reg [31:0] millis;
always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin ms_divider<=0;millis<=0;end
    else if (ms_divider == MS_LAST) begin ms_divider<=0;millis<=millis+1'b1;end
    else ms_divider<=ms_divider+1'b1;
end
function [31:0] sat_inc;
    input [31:0] x;
    begin sat_inc = (&x) ? x : x+1'b1;end
endfunction
wire reg_supported = reg_addr == 0 || reg_addr == 1;
wire addr_supported = addr_byte[7:1] == I2C_ADDR && (!addr_byte[0] || reg_supported);
wire [7:0] register_value = reg_addr == 0 ? spo2_raw : temp_raw;
assign sda = ack_drive ? 1'b0 : 1'bz;

// Cạnh xuống SCL thứ 9 trong trạng thái ACK (chỉ sau cạnh lên của nó): ACK xong.
wire ack_complete = ack_clk_rose && scl_fall;

always @(posedge sys_clk or negedge rst_n) begin
    if (!rst_n) begin
        state        <= ST_IDLE;
        shift_reg    <= 8'd0;
        addr_byte    <= 8'd0;
        data_byte    <= 8'd0;
        bit_cnt      <= 3'd0;
        reg_addr     <= 8'd0;
        ack_drive    <= 1'b0;
        ack_clk_rose <= 1'b0;
        data_updated <= 1'b0;
        spo2_raw     <= 8'd98;   // mặc định: SpO2=98%, Temp=36.0°C
        temp_raw     <= 8'd72;
        spo2_valid<=0;temp_valid<=0;spo2_updated<=0;temp_updated<=0;
        spo2_timestamp<=0;temp_timestamp<=0;input_invalid<=0;
        accepted_count<=0;protocol_error_count<=0;read_byte<=0;master_ack<=0;
    end else begin
        data_updated <= 1'b0;
        spo2_updated<=0;temp_updated<=0;

        if (sda_start) begin
            state        <= ST_ADDR;
            bit_cnt      <= 3'd0;
            ack_drive    <= 1'b0;
            ack_clk_rose <= 1'b0;
        end else if (sda_stop) begin
            state        <= ST_IDLE;
            ack_drive    <= 1'b0;
            ack_clk_rose <= 1'b0;
        end else begin
            case (state)
                ST_IDLE: begin
                    bit_cnt <= 3'd0;
                end
                ST_ADDR: begin
                    if (scl_rise) begin
                        shift_reg <= {shift_reg[6:0], sda_d1};
                        if (bit_cnt == 3'd7) begin
                            addr_byte <= {shift_reg[6:0], sda_d1};
                            state   <= ST_ACK_A;
                            bit_cnt <= 3'd0;
                        end else begin
                            bit_cnt <= bit_cnt + 1'b1;
                        end
                    end
                end
                ST_ACK_A: begin
                    // Chỉ ACK nếu địa chỉ khớp (bỏ qua bit R/W).
                    if (scl_fall && !ack_clk_rose)
                        ack_drive <= addr_supported;
                    if (scl_rise)
                        ack_clk_rose <= 1'b1;
                    if (ack_complete) begin
                        ack_drive    <= 1'b0;
                        ack_clk_rose <= 1'b0;
                        if (!addr_supported) begin
                            state<=ST_IDLE;protocol_error_count<=sat_inc(protocol_error_count);
                        end else if (addr_byte[0]) begin
                            state<=ST_READ;read_byte<=register_value;bit_cnt<=0;
                            ack_drive<=!register_value[7];
                        end else state<=ST_REG;
                    end
                end
                ST_REG: begin
                    if (scl_rise) begin
                        shift_reg <= {shift_reg[6:0], sda_d1};
                        if (bit_cnt == 3'd7) begin
                            reg_addr <= {shift_reg[6:0], sda_d1};
                            state    <= ST_ACK_R;
                            bit_cnt  <= 3'd0;
                        end else begin
                            bit_cnt <= bit_cnt + 1'b1;
                        end
                    end
                end
                ST_ACK_R: begin
                    if (scl_fall && !ack_clk_rose)
                        ack_drive <= reg_supported;
                    if (scl_rise)
                        ack_clk_rose <= 1'b1;
                    if (ack_complete) begin
                        ack_drive    <= 1'b0;
                        ack_clk_rose <= 1'b0;
                        state <= reg_supported ? ST_DATA : ST_IDLE;
                        if (!reg_supported) protocol_error_count<=sat_inc(protocol_error_count);
                    end
                end
                ST_DATA: begin
                    if (scl_rise) begin
                        shift_reg <= {shift_reg[6:0], sda_d1};
                        if (bit_cnt == 3'd7) begin
                            data_byte <= {shift_reg[6:0], sda_d1};
                            state <= ST_ACK_D;
                            bit_cnt <= 3'd0;
                        end else begin
                            bit_cnt <= bit_cnt + 1'b1;
                        end
                    end
                end
                ST_ACK_D: begin
                    if (scl_fall && !ack_clk_rose)
                        ack_drive <= reg_addr != 0 || data_byte <= 100;
                    if (scl_rise)
                        ack_clk_rose <= 1'b1;
                    if (ack_complete) begin
                        ack_drive    <= 1'b0;
                        ack_clk_rose <= 1'b0;
                        case (reg_addr)
                            8'h00: begin
                                spo2_raw     <= data_byte;
                                data_updated <= 1'b1;
                                spo2_updated<=1;spo2_valid<=data_byte<=100;
                                spo2_timestamp<=millis;
                                if (data_byte > 100) begin
                                    input_invalid<=1;protocol_error_count<=sat_inc(protocol_error_count);
                                end else accepted_count<=sat_inc(accepted_count);
                            end
                            8'h01: begin
                                temp_raw     <= data_byte;
                                data_updated <= 1'b1;
                                temp_updated<=1;temp_valid<=1;temp_timestamp<=millis;
                                accepted_count<=sat_inc(accepted_count);
                            end
                            default: begin
                                data_updated <= 1'b0;
                            end
                        endcase
                        state <= ST_IDLE;
                    end
                end

                ST_READ: begin
                    if (scl_rise) begin
                        if (bit_cnt == 7) begin
                            state<=ST_READ_ACK;ack_clk_rose<=0;
                        end else bit_cnt<=bit_cnt+1'b1;
                    end
                    if (scl_fall) begin
                        read_byte<={read_byte[6:0],1'b1};
                        ack_drive<=!read_byte[6];
                    end
                end
                ST_READ_ACK: begin
                    if (scl_fall && !ack_clk_rose) ack_drive<=0;
                    if (scl_rise) begin ack_clk_rose<=1;master_ack<=!sda_d1;end
                    if (ack_complete) begin
                        ack_clk_rose<=0;
                        if (master_ack && reg_addr == 0) begin
                            reg_addr<=1;read_byte<=temp_raw;bit_cnt<=0;
                            ack_drive<=!temp_raw[7];state<=ST_READ;
                        end else begin ack_drive<=0;state<=ST_IDLE;end
                    end
                end

                default: begin
                    state        <= ST_IDLE;
                    bit_cnt      <= 3'd0;
                    shift_reg    <= 8'd0;
                    addr_byte    <= 8'd0;
                    data_byte    <= 8'd0;
                    ack_drive    <= 1'b0;
                    ack_clk_rose <= 1'b0;
                end
            endcase
        end
    end
end

endmodule
