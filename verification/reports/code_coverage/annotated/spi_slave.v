//      // verilator_coverage annotation
        // spi_slave.v — slave SPI Mode 0, khung 16 bit MSB-first
        // Dùng để nhận mẫu EEG (256 Hz) và ECG (500 Hz) từ ESP32.
        //
        // Định dạng khung (CHUẨN — khớp docs/Spec.md §3 và test_spi_slave.py):
        //   {signal_type[3:0], sample[11:0]}
        //   signal_type nibble: 4'h0 = EEG, 4'h8 = ECG
        //   -> bit PHÂN KÊNH là bit15 của khung (= signal_type[3]); firmware ESP32 PHẢI
        //      gửi 0x0xxx cho EEG và 0x8xxx cho ECG. (Comment cũ ghi "4'h1 = ECG" là SAI
        //      so với RTL/spec/testbench: với 4'h1, bit15=0 nên mọi frame đều rơi vào EEG.)
        //   sample: giá trị ADC 12 bit không dấu, ánh xạ sang INT16 qua (sample - 2048)
        //
        // SPI Mode 0: CPOL=0, CPHA=0 (chốt ở cạnh lên SCK, dịch ở cạnh xuống).
        // Ràng buộc tần số: SCK được lấy mẫu bằng sys_clk 50 MHz qua 3-FF; yêu cầu
        // f_SCK <= sys_clk/6 (~8 MHz) để mọi cạnh đều được thấy.
        /* verilator lint_off WIDTHEXPAND */
        // ADC 12-bit value extended to 16-bit for signed subtraction; safe zero-extension.
        module spi_slave (
            input  sys_clk,
            input  rst_n,

            // Các chân SPI (từ master ESP32)
            input  spi_sck,
            input  spi_mosi,
            input  spi_cs_n,

            // Đầu ra tới FIFO
            output reg [15:0] rx_data,   // mẫu INT16 đã mở rộng dấu
            output reg        rx_valid,  // xung 1 chu kỳ khi khung hoàn tất
            output reg [1:0]  channel    // 0=EEG, 1=ECG
        );

        // ── Phát hiện cạnh SCK (đồng bộ về sys_clk) ──────────────────────────────────

        reg sck_d0, sck_d1, sck_d2;
        reg mosi_d0, mosi_d1;
        reg cs_d0,  cs_d1;

 000944 always @(posedge sys_clk or negedge rst_n) begin
~000936     if (!rst_n) begin
%000008         sck_d0 <= 1'b0; sck_d1 <= 1'b0; sck_d2 <= 1'b0;
%000008         mosi_d0 <= 1'b0; mosi_d1 <= 1'b0;
%000008         cs_d0 <= 1'b1;  cs_d1 <= 1'b1;
 000936     end else begin
 000936         sck_d0 <= spi_sck;  sck_d1 <= sck_d0;  sck_d2 <= sck_d1;
 000936         mosi_d0 <= spi_mosi; mosi_d1 <= mosi_d0;
 000936         cs_d0 <= spi_cs_n;   cs_d1 <= cs_d0;
            end
        end

        wire sck_rise = ( sck_d1 & ~sck_d2);  // cạnh lên của SCK đã đồng bộ
        wire cs_active = ~cs_d1;               // chip select tích cực mức thấp

        // ── Thanh ghi dịch ────────────────────────────────────────────────────────────

        reg [15:0] shift_reg;
        reg  [3:0] bit_cnt;

 000944 always @(posedge sys_clk or negedge rst_n) begin
~000936     if (!rst_n) begin
%000008         shift_reg <= 16'd0;
%000008         bit_cnt   <= 4'd0;
%000008         rx_valid  <= 1'b0;
%000008         rx_data   <= 16'd0;
%000008         channel   <= 2'd0;
 000936     end else begin
 000936         rx_valid <= 1'b0;

 000032         if (!cs_active) begin
 000032             bit_cnt <= 4'd0;
 000816         end else if (sck_rise) begin
 000088             shift_reg <= {shift_reg[14:0], mosi_d1};
~000083             if (bit_cnt == 4'd15) begin
%000005                 bit_cnt  <= 4'd0;
                        // mở rộng dấu ADC 12 bit sang INT16: (adc - 2048)
%000005                 rx_data  <= $signed({1'b0, shift_reg[10:0], mosi_d1}) - $signed(16'd2048);
                        // Sau 15 lần dịch, shift_reg[14] = bit ĐẦU TIÊN của khung = bit15
                        // = signal_type[3] (EEG nibble 0x0 -> 0, ECG nibble 0x8 -> 1).
%000005                 channel  <= {1'b0, shift_reg[14]};
%000005                 rx_valid <= 1'b1;
 000083             end else begin
 000083                 bit_cnt <= bit_cnt + 1'b1;
                    end
                end
            end
        end

        endmodule

