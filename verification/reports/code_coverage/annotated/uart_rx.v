//      // verilator_coverage annotation
        /* verilator lint_off WIDTHEXPAND */
        // cycle_cnt is CNT_W-bit (~9 bits); comparisons with 32-bit CYCLE parameter
        // are unambiguous (zero-extend), and cycle_cnt never exceeds CYCLE-1.
        module uart_rx #(
            parameter integer CLK_FRE   = 50,              //MHz
            parameter integer BAUD_RATE = 115200    	   //baud
        )(
        	input                        clk,
        	input                        rst_n,
        	output reg[7:0]              rx_data,          //dữ liệu nối tiếp đã nhận
        	output reg                   rx_data_valid,    //dữ liệu nối tiếp đã nhận hợp lệ
        	input                        rx_data_ready,    //module nhận dữ liệu đã sẵn sàng
        	input                        rx_pin            //đầu vào dữ liệu nối tiếp
        );
        localparam integer CYCLE = CLK_FRE * 1000000 / BAUD_RATE;
        localparam integer CNT_W = (CYCLE <= 1) ? 1 : $clog2(CYCLE+1);

        localparam [2:0] S_IDLE     = 3'd1;
        localparam [2:0] S_START    = 3'd2;					//bit khởi đầu (start bit)
        localparam [2:0] S_REC_BYTE = 3'd3;					//các bit dữ liệu
        localparam [2:0] S_STOP     = 3'd4;					//bit kết thúc (stop bit)
        localparam [2:0] S_DATA     = 3'd5;

        reg [2:0]  		state, next_state;
        reg        		rx_d0, rx_d1, rx_d2;				//chuỗi đồng bộ rx_pin (3 tầng)
        wire       		rx_negedge;

        reg [7:0]  		rx_bits;
        reg [CNT_W-1:0] cycle_cnt;
        reg [2:0]  		bit_cnt;							//bộ đếm bit

        // CDC: rx_d0 là tầng FF ĐẦU TIÊN sau chân bất đồng bộ — có thể metastable, nên
        // TUYỆT ĐỐI không dùng nó trong logic fabric. Mọi logic (phát hiện cạnh, lấy mẫu
        // bit) chỉ dùng rx_d1 (đã qua 2 FF) và rx_d2. Bản cũ dùng rx_d0 trong
        // rx_negedge/lấy mẫu — vi phạm quy tắc 2-FF kinh điển. Trễ thêm 1 chu kỳ sys_clk
        // (20 ns) là không đáng kể so với 1 bit UART (CYCLE ≈ 434 chu kỳ @115200).
        assign rx_negedge = rx_d2 & ~rx_d1;

        // đồng bộ 2-FF + 1 FF phát hiện cạnh (logic chỉ nhìn từ tầng 2 trở đi)
 002578 always @(posedge clk or negedge rst_n) begin
~002570     if(!rst_n) begin
%000008         rx_d0 <= 1'b1;
%000008         rx_d1 <= 1'b1;
%000008         rx_d2 <= 1'b1;
 002570     end else begin
 002570         rx_d0 <= rx_pin;
 002570         rx_d1 <= rx_d0;
 002570         rx_d2 <= rx_d1;
            end
        end

        // thanh ghi trạng thái
 002578 always @(posedge clk or negedge rst_n) begin
~002570     if(!rst_n) state <= S_IDLE;
 002570     else       state <= next_state;
        end

        // trạng thái kế tiếp
 013122 always @(*) begin
 013122     case(state)
 001872         S_IDLE: begin
 001757             if(rx_negedge) next_state = S_START;
 001757             else           next_state = S_IDLE;
                end

                // bit khởi đầu: xác nhận tại nửa-bit
 000575         S_START: begin
 000460             if(cycle_cnt == (CYCLE/2 - 1)) begin
~000115                 if(rx_d1 == 1'b0) next_state = S_REC_BYTE; // khởi đầu hợp lệ
%000000                 else              next_state = S_IDLE;     // nhiễu (glitch)
 000460             end else begin
 000460                 next_state = S_START;
                    end
                end

 009384         S_REC_BYTE: begin
 009269             if(cycle_cnt == (CYCLE - 1) && bit_cnt == 3'd7)
 000115                 next_state = S_STOP;
                    else
 009269                 next_state = S_REC_BYTE;
                end

                // bit kết thúc: lấy mẫu giữa-bit; yêu cầu phải là '1'
 001173         S_STOP: begin
 001058             if(cycle_cnt == (CYCLE - 1)) begin
~000115                 if(rx_d1 == 1'b1) next_state = S_DATA;  // bit kết thúc tốt
%000000                 else              next_state = S_IDLE;  // lỗi khung (framing) -> bỏ
 001058             end else begin
 001058                 next_state = S_STOP;
                    end
                end

 000115         S_DATA: begin
~000115             if(rx_data_ready) next_state = S_IDLE;
%000000             else              next_state = S_DATA;
                end

%000003         default: next_state = S_IDLE;
            endcase
        end

        // bộ đếm chu kỳ
 002578 always @(posedge clk or negedge rst_n) begin
~002570     if(!rst_n) begin
%000008         cycle_cnt <= {CNT_W{1'b0}};
 002570     end else begin
 002455         if(next_state != state) begin
 000115             cycle_cnt <= {CNT_W{1'b0}};
 002455         end else begin
                    // đếm trong phạm vi trạng thái
 001817             if(state == S_REC_BYTE) begin
 001656                 if(cycle_cnt == (CYCLE-1)) cycle_cnt <= {CNT_W{1'b0}};
 001656                 else                       cycle_cnt <= cycle_cnt + 1'b1;
 000638             end else begin
                        // với START/STOP ta chỉ cần đếm tới nửa-bit
 000611                 if(cycle_cnt == (CYCLE-1)) cycle_cnt <= {CNT_W{1'b0}};
 000611                 else                       cycle_cnt <= cycle_cnt + 1'b1;
                    end
                end
            end
        end

        // bộ đếm bit
 002578 always @(posedge clk or negedge rst_n) begin
%000008     if(!rst_n) begin
%000008         bit_cnt <= 3'd0;
 001840     end else if(state == S_REC_BYTE) begin
 001656         if(cycle_cnt == (CYCLE-1)) bit_cnt <= bit_cnt + 3'd1;
 000730     end else begin
 000730         bit_cnt <= 3'd0;
            end
        end

        // lấy mẫu các bit tại giữa-bit
 002578 always @(posedge clk or negedge rst_n) begin
%000008     if(!rst_n) begin
%000008         rx_bits <= 8'd0;
            end
 002386     else if(state == S_REC_BYTE && cycle_cnt == (CYCLE - 1)) begin
 000184         rx_bits[bit_cnt] <= rx_d1;
            end
        end

        // chốt ra đầu ra khi vào DATA (chỉ khi bit kết thúc tốt)
 002578 always @(posedge clk or negedge rst_n) begin
%000008     if(!rst_n) begin
%000008         rx_data <= 8'd0;
 002547     end else if(state == S_STOP && next_state == S_DATA) begin
 000023         rx_data <= rx_bits;
            end
        end

        // bắt tay valid
 002578 always @(posedge clk or negedge rst_n) begin
~002570     if(!rst_n) begin
%000008         rx_data_valid <= 1'b0;
 002570     end else begin
 000023         if(state == S_STOP && next_state == S_DATA)
 000023             rx_data_valid <= 1'b1;
 002524         else if(state == S_DATA && rx_data_ready)
 000023             rx_data_valid <= 1'b0;
            end
        end

        endmodule

