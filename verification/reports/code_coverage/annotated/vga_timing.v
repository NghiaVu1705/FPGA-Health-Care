//      // verilator_coverage annotation
        module vga_timing#(
        	parameter H_ACTIVE = 16'd1280,  	//thời gian tích cực ngang (điểm ảnh)
        	parameter H_FP 	   = 16'd110,		//hiên trước ngang - front porch (điểm ảnh)
        	parameter H_SYNC   = 16'd40,   		//thời gian đồng bộ ngang (điểm ảnh)
        	parameter H_BP	   = 16'd220,  		//hiên sau ngang - back porch (điểm ảnh)
        	parameter V_ACTIVE = 16'd720,		//thời gian tích cực dọc (dòng)
        	parameter V_FP     = 16'd5,  		//hiên trước dọc - front porch (dòng)
        	parameter V_SYNC   = 16'd5,  		//thời gian đồng bộ dọc (dòng)
        	parameter V_BP     = 16'd20, 		//hiên sau dọc - back porch (dòng)
        	parameter HS_POL   = 1'b1,   		//cực tính đồng bộ ngang, 1 : DƯƠNG, 0 : ÂM;
        	parameter VS_POL   = 1'b1    		//cực tính đồng bộ dọc, 1 : DƯƠNG, 0 : ÂM;
        )(
        	input                 clk,           //clock điểm ảnh
        	input                 rst,           //tín hiệu reset tích cực mức cao
        	output                hs,            //đồng bộ ngang (horizontal sync)
        	output                vs,            //đồng bộ dọc (vertical sync)
        	output                de,            //video hợp lệ

        	output reg [11:0] active_x,           //vị trí video theo trục x
        	output reg [11:0] active_y            //vị trí video theo trục y

        	);

        	localparam H_TOTAL  = H_ACTIVE + H_FP + H_SYNC + H_BP;//tổng thời gian ngang (điểm ảnh)
        	localparam V_TOTAL  = V_ACTIVE + V_FP + V_SYNC + V_BP;//tổng thời gian dọc (dòng)


        /***** ĐỂ THAM KHẢO *******/

        //VIDEO_1280_720
        ///-----------------------------------------------------------------------
        /*
        parameter H_ACTIVE = 16'd1280;           //thời gian tích cực ngang (điểm ảnh)
        parameter H_FP = 16'd110;                //hiên trước ngang - front porch (điểm ảnh)
        parameter H_SYNC = 16'd40;               //thời gian đồng bộ ngang (điểm ảnh)
        parameter H_BP = 16'd220;                //hiên sau ngang - back porch (điểm ảnh)
        parameter V_ACTIVE = 16'd720;            //thời gian tích cực dọc (dòng)
        parameter V_FP  = 16'd5;                 //hiên trước dọc - front porch (dòng)
        parameter V_SYNC  = 16'd5;               //thời gian đồng bộ dọc (dòng)
        parameter V_BP  = 16'd20;                //hiên sau dọc - back porch (dòng)
        parameter HS_POL = 1'b1;                 //cực tính đồng bộ ngang, 1 : DƯƠNG, 0 : ÂM;
        parameter VS_POL = 1'b1;                 //cực tính đồng bộ dọc, 1 : DƯƠNG, 0 : ÂM;
        parameter H_TOTAL = H_ACTIVE + H_FP + H_SYNC + H_BP;//tổng thời gian ngang (điểm ảnh)
        parameter V_TOTAL = V_ACTIVE + V_FP + V_SYNC + V_BP;//tổng thời gian dọc (dòng)
        */

        //VIDEO_1280_720_30_DMT
        /*//-----------------------------------------------------------------------
        parameter H_ACTIVE = 16'd1280;           //thời gian tích cực ngang (điểm ảnh)
        parameter H_FP = 16'd1760;                //hiên trước ngang - front porch (điểm ảnh)
        parameter H_SYNC = 16'd40;               //thời gian đồng bộ ngang (điểm ảnh)
        parameter H_BP = 16'd220;                //hiên sau ngang - back porch (điểm ảnh)
        parameter V_ACTIVE = 16'd720;            //thời gian tích cực dọc (dòng)
        parameter V_FP  = 16'd5;                 //hiên trước dọc - front porch (dòng)
        parameter V_SYNC  = 16'd5;               //thời gian đồng bộ dọc (dòng)
        parameter V_BP  = 16'd20;                //hiên sau dọc - back porch (dòng)
        parameter HS_POL = 1'b1;                 //cực tính đồng bộ ngang, 1 : DƯƠNG, 0 : ÂM;
        parameter VS_POL = 1'b1;                 //cực tính đồng bộ dọc, 1 : DƯƠNG, 0 : ÂM;

        parameter H_TOTAL = H_ACTIVE + H_FP + H_SYNC + H_BP;//tổng thời gian ngang (điểm ảnh)
        parameter V_TOTAL = V_ACTIVE + V_FP + V_SYNC + V_BP;//tổng thời gian dọc (dòng)
        */

        /*
        //VIDEO_800x600
        ///-----------------------------------------------------------------------
        parameter H_ACTIVE = 16'd800;           //thời gian tích cực ngang (điểm ảnh)
        parameter H_FP = 16'd40;                //hiên trước ngang - front porch (điểm ảnh)
        parameter H_SYNC = 16'd128;               //thời gian đồng bộ ngang (điểm ảnh)
        parameter H_BP = 16'd88;                //hiên sau ngang - back porch (điểm ảnh)
        parameter V_ACTIVE = 16'd600;            //thời gian tích cực dọc (dòng)
        parameter V_FP  = 16'd1;                 //hiên trước dọc - front porch (dòng)
        parameter V_SYNC  = 16'd4;               //thời gian đồng bộ dọc (dòng)
        parameter V_BP  = 16'd23;                //hiên sau dọc - back porch (dòng)
        parameter HS_POL = 1'b1;                 //cực tính đồng bộ ngang, 1 : DƯƠNG, 0 : ÂM;
        parameter VS_POL = 1'b1;                 //cực tính đồng bộ dọc, 1 : DƯƠNG, 0 : ÂM;
        parameter H_TOTAL = H_ACTIVE + H_FP + H_SYNC + H_BP;//tổng thời gian ngang (điểm ảnh)
        parameter V_TOTAL = V_ACTIVE + V_FP + V_SYNC + V_BP;//tổng thời gian dọc (dòng)
        */

        reg hs_reg;                      //thanh ghi đồng bộ ngang
        reg vs_reg;                      //thanh ghi đồng bộ dọc
        reg[11:0] h_cnt;                 //bộ đếm ngang
        reg[11:0] v_cnt;                 //bộ đếm dọc

        reg h_active;                    //vùng video tích cực theo ngang
        reg v_active;                    //vùng video tích cực theo dọc
        assign hs = hs_reg;
        assign vs = vs_reg;
        assign de = h_active & v_active;

        /* verilator lint_off WIDTHEXPAND */
        // h_cnt/v_cnt are 12-bit; comparisons with 16/32-bit parameters are bounded
        // and zero-extend unambiguously.

        //đếm cột
 156569 always@(posedge clk or posedge rst)
 156569 begin
%000009 	if(rst == 1'b1)
%000009 		h_cnt <= 12'd0;
~156466 	else if(h_cnt == H_TOTAL - 1)//giá trị tối đa của bộ đếm ngang
~000094 		h_cnt <= 12'd0;
        	else
 156466 		h_cnt <= h_cnt + 12'd1;
        end
        //đếm điểm ảnh
 156568 always@(posedge clk)
 156568 begin
 121410 	if(h_cnt >= H_FP + H_SYNC + H_BP)//vùng video tích cực theo ngang
 121410 		active_x <= h_cnt - (H_FP[11:0] + H_SYNC[11:0] + H_BP[11:0]);
        	else
 035158 		active_x <= active_x;
        end
 156568 always@(posedge clk)
 156568 begin
 108600 	if(v_cnt >= V_FP + V_SYNC + V_BP)//vùng video tích cực theo ngang
 108600 		active_y <= v_cnt - (V_FP[11:0] + V_SYNC[11:0] + V_BP[11:0]);
        	else
 047968 		active_y <= active_y;
        end
        //đếm hàng
 156569 always@(posedge clk or posedge rst)
 156569 begin
%000009 	if(rst == 1'b1)
%000009 		v_cnt <= 12'd0;
~156465 	else if(h_cnt == H_FP  - 1)//thời gian đồng bộ ngang
~000095 		if(v_cnt == V_TOTAL - 1)//giá trị tối đa của bộ đếm dọc
%000001 			v_cnt <= 12'd0;
        		else
~000095 			v_cnt <= v_cnt + 12'd1;
        	else
 156465 		v_cnt <= v_cnt;
        end
        //SINH HS
 156569 always@(posedge clk or posedge rst)
 156569 begin
%000009 	if(rst == 1'b1)
%000009 		hs_reg <= 1'b0;
~000095 	else if(h_cnt == H_FP - 1)//bắt đầu đồng bộ ngang
~000095 		hs_reg <= HS_POL;
~156370 	else if(h_cnt == H_FP + H_SYNC - 1)//kết thúc đồng bộ ngang
~000095 		hs_reg <= ~hs_reg;
        	else
 156370 		hs_reg <= hs_reg;
        end
        //Cột hợp lệ
 156569 always@(posedge clk or posedge rst)
 156569 begin
%000009 	if(rst == 1'b1)
%000009 		h_active <= 1'b0;
~000095 	else if(h_cnt == H_FP + H_SYNC + H_BP - 1)//bắt đầu vùng tích cực ngang
~000095 		h_active <= 1'b1;
~156371 	else if(h_cnt == H_TOTAL - 1)//kết thúc vùng tích cực ngang
~000094 		h_active <= 1'b0;
        	else
 156371 		h_active <= h_active;
        end
        //SINH VS
 156569 always@(posedge clk or posedge rst)
 156569 begin
%000009 	if(rst == 1'b1)
%000009 		vs_reg <= 1'd0;
%000002 	else if((v_cnt == V_FP - 1) && (h_cnt == H_FP - 1))//bắt đầu đồng bộ dọc
%000002 		vs_reg <= VS_POL;  // FIX: bản gốc (kế thừa example Sipeed) dùng nhầm HS_POL — sai cực tính VS khi HS_POL != VS_POL
~156558 	else if((v_cnt == V_FP + V_SYNC - 1) && (h_cnt == H_FP - 1))//kết thúc đồng bộ dọc
%000002 		vs_reg <= ~vs_reg;
        	else
 156558 		vs_reg <= vs_reg;
        end
        //Hàng hợp lệ
 156569 always@(posedge clk or posedge rst)
 156569 begin
%000009 	if(rst == 1'b1)
%000009 		v_active <= 1'd0;
%000001 	else if((v_cnt == V_FP + V_SYNC + V_BP - 1) && (h_cnt == H_FP - 1))//bắt đầu vùng tích cực dọc
%000001 		v_active <= 1'b1;
~156559 	else if((v_cnt == V_TOTAL - 1) && (h_cnt == H_FP - 1)) //kết thúc vùng tích cực dọc
%000001 		v_active <= 1'b0;
        	else
 156559 		v_active <= v_active;
        end


        endmodule

