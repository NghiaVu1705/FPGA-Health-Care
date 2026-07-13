//      // verilator_coverage annotation
        /* verilator lint_off WIDTHEXPAND */
        /* verilator lint_off WIDTHTRUNC */
        // CYCLE_MAX = CYCLE-1: CYCLE-1 fits in CNT_W bits by construction.
        // cycle_cnt comparisons: CNT_W-bit counter vs 32-bit CYCLE — zero-extend safe.
        (* syn_noprune = 1 *) module uart_tx
        #(
        	parameter CLK_FRE = 50,      //tần số clock (Mhz)
        	parameter BAUD_RATE = 115200 //tốc độ baud nối tiếp
        )
        (
        	input                        clk,              //đầu vào clock
        	input                        rst_n,            //đầu vào reset bất đồng bộ, tích cực mức thấp
        	input[7:0]                   tx_data,          //dữ liệu cần gửi
        	input                        tx_data_valid,    //dữ liệu cần gửi hợp lệ
        	output                       tx_data_ready,    //sẵn sàng gửi
        	output                       tx_pin,           //đầu ra dữ liệu nối tiếp
            output                       tx_busy
        );
        //tính số chu kỳ clock cho tốc độ baud
        localparam              integer CYCLE = CLK_FRE * 1000000 / BAUD_RATE;
        localparam              integer CNT_W = (CYCLE <= 1) ? 1 : $clog2(CYCLE);
        localparam [CNT_W-1:0]          CYCLE_MAX = CYCLE-1;

        //initial begin
        //  if (CYCLE < 2) $error("CYCLE too small: check CLK_FRE and BAUD_RATE");
        //end

        //mã máy trạng thái
        localparam [2:0]                 S_IDLE       = 3'd1;
        localparam [2:0]                 S_START      = 3'd2;//bit khởi đầu (start bit)
        localparam [2:0]                 S_SEND_BYTE  = 3'd3;//các bit dữ liệu
        localparam [2:0]                 S_STOP       = 3'd4;//bit kết thúc (stop bit)

        reg[CNT_W-1:0]                   cycle_cnt;     //bộ đếm baud
        reg[2:0]                         state;
        reg[2:0]                         next_state;
        reg[2:0]                         bit_cnt;       //bộ đếm bit
        reg[7:0]                         tx_data_latch; //chốt dữ liệu cần gửi
        reg                              tx_reg;        //đầu ra dữ liệu nối tiếp

        wire   bit_tick = (cycle_cnt == CYCLE_MAX);
        wire   accept = (state == S_IDLE) && tx_data_valid;
        assign tx_data_ready = (state == S_IDLE);
        assign tx_busy = (state != S_IDLE);

        assign tx_pin = tx_reg;
 002578 always@(posedge clk or negedge rst_n)
 002578 begin
~002570 	if(rst_n == 1'b0)
%000008 		state <= S_IDLE;
        	else
 002570 		state <= next_state;
        end

 013122 always@(*)
 013122 begin
 013122 	case(state)
 012618 		S_IDLE:
~012613 			if(tx_data_valid == 1'b1)
%000005 				next_state = S_START;
        			else
 012613 				next_state = S_IDLE;
 000051 		S_START:
~000046 			if(bit_tick)
%000005 				next_state = S_SEND_BYTE;
        			else
 000046 				next_state = S_START;
 000400 		S_SEND_BYTE:
~000395 			if(bit_tick  && bit_cnt == 3'd7)
%000005 				next_state = S_STOP;
        			else
 000395 				next_state = S_SEND_BYTE;
 000050 		S_STOP:
~000045 			if(bit_tick)
%000005 				next_state = S_IDLE;
        			else
 000045 				next_state = S_STOP;
%000003 		default:
%000003 			next_state = S_IDLE;
        	endcase
        end

        /*
        always@(posedge clk or negedge rst_n)
        begin
        	if(rst_n == 1'b0)
        		begin
        			tx_data_ready <= 1'b0;
        		end
        	else if(state == S_IDLE)
        		if(tx_data_valid == 1'b1)
        			tx_data_ready <= 1'b0;
        		else
        			tx_data_ready <= 1'b1;
        	else if(state == S_STOP && cycle_cnt == CYCLE - 1)
        			tx_data_ready <= 1'b1;
        end
        */

 002578 always@(posedge clk or negedge rst_n)
 002578 begin
%000008 	if(rst_n == 1'b0)
%000008 		begin
%000008 			tx_data_latch <= 8'd0;
        		end
~002569 	else if(accept)
%000001 			tx_data_latch <= tx_data;

        end

 002578 always@(posedge clk or negedge rst_n)
 002578 begin
%000008 	if(rst_n == 1'b0)
%000008 		begin
%000008 			bit_cnt <= 3'd0;
        		end
 002490 	else if(state == S_SEND_BYTE)
~000072 		if(cycle_cnt == CYCLE - 1)
%000008 			bit_cnt <= bit_cnt + 3'd1;
        		else
 000072 			bit_cnt <= bit_cnt;
        	else
 002490 		bit_cnt <= 3'd0;
        end

        /*
        always@(posedge clk or negedge rst_n)
        begin
        	if(rst_n == 1'b0)
        		cycle_cnt <= 'd0;
        	else if((state == S_SEND_BYTE && cycle_cnt == CYCLE - 1) || next_state != state)
        		cycle_cnt <= 'd0;
        	else
        		cycle_cnt <= cycle_cnt + 'd1;
        end
        */

 002578 always @(posedge clk or negedge rst_n) begin
%000008    if(!rst_n) cycle_cnt <= 'd0;
 002470    else if (state == S_IDLE)
 002470      cycle_cnt <= 'd0;
 000090    else if (bit_tick)
 000010      cycle_cnt <= 'd0;
           else
 000090      cycle_cnt <= cycle_cnt + 1'b1;
        end


 002578 always@(posedge clk or negedge rst_n)
 002578 begin
~002570 	if(rst_n == 1'b0)
%000008 		tx_reg <= 1'b1;
        	else
 002570 		case(state)
 002480 			S_IDLE,S_STOP:
 002480 				tx_reg <= 1'b1;
 000010 			S_START:
 000010 				tx_reg <= 1'b0;
 000080 			S_SEND_BYTE:
 000080 				tx_reg <= tx_data_latch[bit_cnt];
%000000 			default:
%000000 				tx_reg <= 1'b1;
        		endcase
        end

        endmodule

