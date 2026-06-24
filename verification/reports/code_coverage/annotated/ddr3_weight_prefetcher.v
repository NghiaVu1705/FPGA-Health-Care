//      // verilator_coverage annotation
        // ddr3_weight_prefetcher.v - đọc một ô (tile) trọng số CNN 512 byte từ DDR3.
        //
        // Một mô hình CNN là 512 byte trong ảnh đóng gói hiện tại. Khối này phát ra
        // 16 lệnh đọc DDR3 native, nhận 16 nhịp trả về 256 bit, và ghi
        // chúng vào một cache cục bộ đánh địa chỉ theo byte.
        module ddr3_weight_prefetcher #(
            parameter CMD_READ = 3'b001,
            parameter BEATS    = 16
        )(
            input              sys_clk,
            input              rst_n,
        
            input              start,
            input      [28:0]  base_addr,
            output reg         busy,
            output reg         done,
            output reg         error,
        
            input              ddr_cmd_ready,
            output reg [2:0]   ddr_cmd,
            output reg         ddr_cmd_en,
            output reg [28:0]  ddr_addr,
        
            input      [255:0] ddr_rd_data,
            input              ddr_rd_data_valid,
            input              ddr_rd_data_end,
        
            output reg         cache_wr_en,
            output reg [8:0]   cache_wr_addr,
            output reg [7:0]   cache_wr_data
        );
        
        localparam [2:0]
            ST_IDLE  = 3'd0,
            ST_ISSUE = 3'd1,
            ST_WAIT  = 3'd2,
            ST_DRAIN = 3'd3,
            ST_DONE  = 3'd4,
            ST_ERROR = 3'd5;
        
        reg [2:0] state;
        reg [4:0] beat_idx;
        reg [4:0] byte_idx;
        reg [255:0] rd_buf;
        reg [15:0] wait_timer;
        
        wire last_beat = (beat_idx == (BEATS - 1));
        wire [8:0] cache_addr_base = {beat_idx[3:0], 5'd0};
        
 138136 always @(posedge sys_clk or negedge rst_n) begin
 134410     if (!rst_n) begin
 003726         state             <= ST_IDLE;
 003726         beat_idx          <= 5'd0;
 003726         byte_idx          <= 5'd0;
 003726         rd_buf            <= 256'd0;
 003726         wait_timer        <= 16'd0;
 003726         busy              <= 1'b0;
 003726         done              <= 1'b0;
 003726         error             <= 1'b0;
 003726         ddr_cmd           <= CMD_READ;
 003726         ddr_cmd_en        <= 1'b0;
 003726         ddr_addr          <= 29'd0;
 003726         cache_wr_en       <= 1'b0;
 003726         cache_wr_addr     <= 9'd0;
 003726         cache_wr_data     <= 8'd0;
 134410     end else begin
 134410         done        <= 1'b0;
 134410         ddr_cmd_en  <= 1'b0;
 134410         cache_wr_en <= 1'b0;
        
 134410         case (state)
 132710             ST_IDLE: begin
 132710                 busy       <= 1'b0;
 132710                 wait_timer <= 16'd0;
~132706                 if (start) begin
%000004                     busy     <= 1'b1;
%000004                     error    <= 1'b0;
%000004                     beat_idx <= 5'd0;
%000004                     byte_idx <= 5'd0;
%000004                     state    <= ST_ISSUE;
                        end
                    end
        
 000049             ST_ISSUE: begin
                        // Watchdog: nếu DDR không bao giờ nhả cmd_ready (vd: chưa calib),
                        // bỏ cuộc thay vì treo vĩnh viễn ở đây. Trước đây ST_ISSUE KHÔNG có
                        // timeout -> cmd_ready kẹt thấp làm prefetcher (và lõi AI ở
                        // ST_PREFETCH) deadlock; nay nó báo error để FSM trên xử lý.
 000049                 wait_timer <= wait_timer + 1'b1;
 000049                 if (ddr_cmd_ready) begin
 000049                     ddr_cmd    <= CMD_READ;
 000049                     ddr_cmd_en <= 1'b1;
 000049                     ddr_addr   <= base_addr + {19'd0, beat_idx, 5'd0};  // explicit 29-bit zero-extend
 000049                     wait_timer <= 16'd0;
 000049                     state      <= ST_WAIT;
%000000                 end else if (wait_timer == 16'hffff) begin
%000000                     state <= ST_ERROR;
                        end
                    end
        
 065568             ST_WAIT: begin
 065568                 wait_timer <= wait_timer + 1'b1;
 000049                 if (ddr_rd_data_valid) begin
 000049                     rd_buf   <= ddr_rd_data;
 000049                     byte_idx <= 5'd0;
 000049                     state    <= ST_DRAIN;
~065551                 end else if (wait_timer == 16'hffff) begin
%000001                     state <= ST_ERROR;
                        end
                    end
        
 001550             ST_DRAIN: begin
 001550                 cache_wr_en   <= 1'b1;
 001550                     cache_wr_addr <= cache_addr_base + {4'd0, byte_idx};  // explicit 9-bit zero-extend
 001550                 cache_wr_data <= rd_buf[(byte_idx * 8) +: 8];
        
 001502                 if (byte_idx == 5'd31) begin
 000048                     byte_idx <= 5'd0;
~000045                     if (last_beat) begin
%000003                         state <= ST_DONE;
 000045                     end else begin
 000045                         beat_idx   <= beat_idx + 1'b1;
 000045                         wait_timer <= 16'd0;        // nạp lại watchdog ST_ISSUE cho beat kế
 000045                         state      <= ST_ISSUE;
                            end
 001502                 end else begin
 001502                     byte_idx <= byte_idx + 1'b1;
                        end
                    end
        
%000003             ST_DONE: begin
%000003                 busy  <= 1'b0;
%000003                 done  <= 1'b1;
%000003                 state <= ST_IDLE;
                    end
        
%000001             ST_ERROR: begin
%000001                 busy  <= 1'b0;
%000001                 error <= 1'b1;
%000001                 state <= ST_IDLE;
                    end
        
%000000             default: begin
%000000                 busy  <= 1'b0;
%000000                 state <= ST_IDLE;
                    end
                endcase
            end
        end
        
        endmodule
        
