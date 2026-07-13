//      // verilator_coverage annotation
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
            parameter I2C_ADDR = 7'h48
        )(
            input  sys_clk,
            input  rst_n,

            // Các chân I²C
            input  scl,
            inout  sda,

            // Đầu ra thanh ghi
            output reg [7:0] spo2_raw,
            output reg [7:0] temp_raw,
            output reg       data_updated  // xung 1 chu kỳ khi có dữ liệu mới được ghi
        );

        // ── Đồng bộ các đầu vào I²C ───────────────────────────────────────────────────

        reg scl_d0, scl_d1, scl_d2;
        reg sda_d0, sda_d1, sda_d2;

 001206 always @(posedge sys_clk or negedge rst_n) begin
~001198     if (!rst_n) begin
%000008         scl_d0<=1'b1; scl_d1<=1'b1; scl_d2<=1'b1;
%000008         sda_d0<=1'b1; sda_d1<=1'b1; sda_d2<=1'b1;
 001198     end else begin
 001198         scl_d0<=scl;   scl_d1<=scl_d0; scl_d2<=scl_d1;
 001198         sda_d0<=sda;   sda_d1<=sda_d0; sda_d2<=sda_d1;
            end
        end

        wire scl_rise   = ( scl_d1 & ~scl_d2);
        wire scl_fall   = (~scl_d1 &  scl_d2);
        wire sda_start  = (~sda_d1 &  sda_d2 &  scl_d1);  // SDA xuống khi SCL ở mức cao
        wire sda_stop   = ( sda_d1 & ~sda_d2 &  scl_d1);  // SDA lên khi SCL ở mức cao

        // ── FSM ──────────────────────────────────────────────────────────────────────

        localparam [2:0]
            ST_IDLE    = 3'd0,
            ST_ADDR    = 3'd1,
            ST_ACK_A   = 3'd2,
            ST_REG     = 3'd3,
            ST_ACK_R   = 3'd4,
            ST_DATA    = 3'd5,
            ST_ACK_D   = 3'd6;

        reg [2:0] state;
        reg [7:0] shift_reg;
        reg [7:0] addr_byte;
        reg [7:0] data_byte;
        reg [2:0] bit_cnt;
        reg [7:0] reg_addr;
        reg       ack_drive;     // giữ kéo SDA xuống thấp suốt cả chu kỳ ACK (thứ 9)
        reg       ack_clk_rose;  // đã thấy cạnh lên SCL thứ 9 trong một trạng thái ACK

 005621 assign sda = ack_drive ? 1'b0 : 1'bz;

        // Cạnh xuống SCL thứ 9 trong trạng thái ACK (chỉ sau cạnh lên của nó): ACK xong.
        wire ack_complete = ack_clk_rose && scl_fall;

 001206 always @(posedge sys_clk or negedge rst_n) begin
~001198     if (!rst_n) begin
%000008         state        <= ST_IDLE;
%000008         shift_reg    <= 8'd0;
%000008         addr_byte    <= 8'd0;
%000008         data_byte    <= 8'd0;
%000008         bit_cnt      <= 3'd0;
%000008         reg_addr     <= 8'd0;
%000008         ack_drive    <= 1'b0;
%000008         ack_clk_rose <= 1'b0;
%000008         data_updated <= 1'b0;
%000008         spo2_raw     <= 8'd98;   // mặc định: SpO2=98%, Temp=36.0°C
%000008         temp_raw     <= 8'd72;
 001198     end else begin
 001198         data_updated <= 1'b0;

%000006         if (sda_start) begin
%000006             state        <= ST_ADDR;
%000006             bit_cnt      <= 3'd0;
%000006             ack_drive    <= 1'b0;
%000006             ack_clk_rose <= 1'b0;
~001187         end else if (sda_stop) begin
%000005             state        <= ST_IDLE;
%000005             ack_drive    <= 1'b0;
%000005             ack_clk_rose <= 1'b0;
 001187         end else begin
 001187             case (state)
 000153                 ST_IDLE: begin
 000153                     bit_cnt <= 3'd0;
                        end
 000355                 ST_ADDR: begin
 000314                     if (scl_rise) begin
 000041                         shift_reg <= {shift_reg[6:0], sda_d1};
~000036                         if (bit_cnt == 3'd7) begin
%000005                             addr_byte <= {shift_reg[6:0], sda_d1};
%000005                             state   <= ST_ACK_A;
%000005                             bit_cnt <= 3'd0;
 000036                         end else begin
 000036                             bit_cnt <= bit_cnt + 1'b1;
                                end
                            end
                        end
 000080                 ST_ACK_A: begin
                            // Chỉ ACK nếu địa chỉ khớp (bỏ qua bit R/W).
~000075                     if (scl_fall && !ack_clk_rose)
%000005                         ack_drive <= (addr_byte[7:1] == I2C_ADDR);
~000075                     if (scl_rise)
%000005                         ack_clk_rose <= 1'b1;
~000075                     if (ack_complete) begin
%000005                         ack_drive    <= 1'b0;
%000005                         ack_clk_rose <= 1'b0;
%000005                         state <= (addr_byte[7:1] == I2C_ADDR) ? ST_REG : ST_IDLE;
                            end
                        end
 000272                 ST_REG: begin
 000240                     if (scl_rise) begin
 000032                         shift_reg <= {shift_reg[6:0], sda_d1};
~000028                         if (bit_cnt == 3'd7) begin
%000004                             reg_addr <= {shift_reg[6:0], sda_d1};
%000004                             state    <= ST_ACK_R;
%000004                             bit_cnt  <= 3'd0;
 000028                         end else begin
 000028                             bit_cnt <= bit_cnt + 1'b1;
                                end
                            end
                        end
 000064                 ST_ACK_R: begin
~000060                     if (scl_fall && !ack_clk_rose)
%000004                         ack_drive <= 1'b1;
~000060                     if (scl_rise)
%000004                         ack_clk_rose <= 1'b1;
~000060                     if (ack_complete) begin
%000004                         ack_drive    <= 1'b0;
%000004                         ack_clk_rose <= 1'b0;
%000004                         state        <= ST_DATA;
                            end
                        end
 000215                 ST_DATA: begin
 000190                     if (scl_rise) begin
 000025                         shift_reg <= {shift_reg[6:0], sda_d1};
~000022                         if (bit_cnt == 3'd7) begin
%000003                             data_byte <= {shift_reg[6:0], sda_d1};
%000003                             state <= ST_ACK_D;
%000003                             bit_cnt <= 3'd0;
 000022                         end else begin
 000022                             bit_cnt <= bit_cnt + 1'b1;
                                end
                            end
                        end
 000048                 ST_ACK_D: begin
~000045                     if (scl_fall && !ack_clk_rose)
%000003                         ack_drive <= 1'b1;
~000045                     if (scl_rise)
%000003                         ack_clk_rose <= 1'b1;
~000045                     if (ack_complete) begin
%000003                         ack_drive    <= 1'b0;
%000003                         ack_clk_rose <= 1'b0;
%000003                         case (reg_addr)
%000001                             8'h00: begin
%000001                                 spo2_raw     <= data_byte;
%000001                                 data_updated <= 1'b1;
                                    end
%000001                             8'h01: begin
%000001                                 temp_raw     <= data_byte;
%000001                                 data_updated <= 1'b1;
                                    end
%000001                             default: begin
%000001                                 data_updated <= 1'b0;
                                    end
                                endcase
%000003                         state <= ST_IDLE;
                            end
                        end

%000000                 default: begin
%000000                     state        <= ST_IDLE;
%000000                     bit_cnt      <= 3'd0;
%000000                     shift_reg    <= 8'd0;
%000000                     addr_byte    <= 8'd0;
%000000                     data_byte    <= 8'd0;
%000000                     ack_drive    <= 1'b0;
%000000                     ack_clk_rose <= 1'b0;
                        end
                    endcase
                end
            end
        end

        endmodule

