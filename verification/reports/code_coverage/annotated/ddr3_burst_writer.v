//      // verilator_coverage annotation
        // ddr3_burst_writer.v - Đóng gói luồng 8 bit thành các lần ghi DDR3 256 bit của Gowin.
        //
        // Cổng native DDR3MI của Gowin để lộ dữ liệu ghi 256 bit. Khối này nhận
        // một luồng byte, phát ra một nhịp lệnh/dữ liệu cho mỗi 32 byte, và dùng mask ở
        // nhịp dở dang cuối cùng. CMD_WRITE mặc định là 3'b000, khớp với quy ước wrapper
        // bộ đệm khung video Gowin hiện có trong dự án này.
        module ddr3_burst_writer #(
            parameter CMD_WRITE = 3'b000
        )(
            input              sys_clk,
            input              rst_n,
        
            input              start,
            input      [28:0]  base_addr,
            input      [31:0]  byte_count,
            output reg         busy,
            output reg         done,
        
            input      [7:0]   stream_data,
            input              stream_valid,
            output             stream_ready,
        
            input              ddr_cmd_ready,
            output reg [2:0]   ddr_cmd,
            output reg         ddr_cmd_en,
            output reg [28:0]  ddr_addr,
        
            input              ddr_wr_data_rdy,
            output reg [255:0] ddr_wr_data,
            output reg         ddr_wr_data_en,
            output reg         ddr_wr_data_end,
            output reg [31:0]  ddr_wr_data_mask
        );
        
        localparam [1:0]
            ST_IDLE  = 2'd0,
            ST_FILL  = 2'd1,
            ST_ISSUE = 2'd2,
            ST_DONE  = 2'd3;
        
        reg [1:0] state;
        reg [255:0] word_buf;
        reg [5:0] fill_count;
        reg [5:0] send_count;
        reg [31:0] remaining;
        reg [28:0] addr_reg;
        
        wire take_byte = stream_valid && stream_ready;
        wire issue_beat = ddr_cmd_ready && ddr_wr_data_rdy;
        
        assign stream_ready = (state == ST_FILL);
        
 000058 function [31:0] mask_for_count;
            input [5:0] count;
 000058     integer i;
 000058     begin
 000058         mask_for_count = 32'hffff_ffff;
 001856         for (i = 0; i < 32; i = i + 1) begin
~001847             if (i < count)
 001847                 mask_for_count[i] = 1'b0;
                end
            end
        endfunction
        
 138136 always @(posedge sys_clk or negedge rst_n) begin
~138128     if (!rst_n) begin
%000008         state            <= ST_IDLE;
%000008         busy             <= 1'b0;
%000008         done             <= 1'b0;
%000008         word_buf         <= 256'd0;
%000008         fill_count       <= 6'd0;
%000008         send_count       <= 6'd0;
%000008         remaining        <= 32'd0;
%000008         addr_reg         <= 29'd0;
%000008         ddr_cmd          <= CMD_WRITE;
%000008         ddr_cmd_en       <= 1'b0;
%000008         ddr_addr         <= 29'd0;
%000008         ddr_wr_data      <= 256'd0;
%000008         ddr_wr_data_en   <= 1'b0;
%000008         ddr_wr_data_end  <= 1'b0;
%000008         ddr_wr_data_mask <= 32'hffff_ffff;
 138128     end else begin
 138128         done            <= 1'b0;
 138128         ddr_cmd_en      <= 1'b0;
 138128         ddr_wr_data_en  <= 1'b0;
 138128         ddr_wr_data_end <= 1'b0;
        
 138128         case (state)
 136214             ST_IDLE: begin
 136214                 busy <= 1'b0;
~136205                 if (start) begin
%000009                     busy       <= 1'b1;
%000009                     addr_reg   <= base_addr;
%000009                     remaining  <= byte_count;
%000009                     word_buf   <= 256'd0;
%000009                     fill_count <= 6'd0;
%000009                     send_count <= 6'd0;
%000009                     if (byte_count == 32'd0)
%000000                         state <= ST_DONE;
                            else
%000009                         state <= ST_FILL;
                        end
                    end
        
 001847             ST_FILL: begin
~001847                 if (take_byte) begin
 001847                     word_buf[(fill_count*8)+:8] <= stream_data;
 001847                     fill_count <= fill_count + 1'b1;
 001847                     remaining  <= remaining - 1'b1;
        
 001789                     if ((fill_count == 6'd31) || (remaining == 32'd1)) begin
 000058                         send_count <= fill_count + 1'b1;
 000058                         state      <= ST_ISSUE;
                            end
                        end
                    end
        
 000058             ST_ISSUE: begin
~000058                 if (issue_beat) begin
 000058                     ddr_cmd          <= CMD_WRITE;
 000058                     ddr_cmd_en       <= 1'b1;
 000058                     ddr_addr         <= addr_reg;
 000058                     ddr_wr_data      <= word_buf;
 000058                     ddr_wr_data_en   <= 1'b1;
 000058                     ddr_wr_data_end  <= 1'b1;
 000058                     ddr_wr_data_mask <= mask_for_count(send_count);
        
 000058                     addr_reg   <= addr_reg + 29'd32;
 000058                     word_buf   <= 256'd0;
 000058                     fill_count <= 6'd0;
        
~000049                     if (remaining == 32'd0)
%000009                         state <= ST_DONE;
                            else
 000049                         state <= ST_FILL;
                        end
                    end
        
%000009             ST_DONE: begin
%000009                 busy <= 1'b0;
%000009                 done <= 1'b1;
%000009                 state <= ST_IDLE;
                    end
        
%000000             default: begin
%000000                 state <= ST_IDLE;
%000000                 busy  <= 1'b0;
                    end
                endcase
            end
        end
        
        endmodule
        
