// Proposed replacement; not live until parent integration approval.
// GUI-verified FPG676/B PLL: 50/2*(37+1/8)/(2+4/8) = 371.25 MHz.
// Native HCLK CLKDIV /5 supplies 74.25 MHz (60% high, 40% low).
module TMDS_PLL(
    input clkin, input init_clk, input reset,
    output clkout0, output clkout1, output lock
);
wire [5:0] icpsel;
wire [2:0] lpfres;
wire pll_lock, pll_rst, init_lock;

// Cold-start and reinitialization are clocked solely from the independent
// 50 MHz reference. A post-ready loss restarts calibration, even for a pulse
// shorter than one init_clk cycle: loss asynchronously clears lock_sync,
// and reacquisition requires a fresh 100000-cycle qualification interval.
reg [3:0] restart_left = 4'hf;
reg was_ready = 1'b0;
wire first_ready_edge;
wire init_reset = reset | (restart_left != 0);
always @(posedge init_clk or posedge reset) begin
    if (reset) begin
        restart_left <= 4'hf;
        was_ready <= 1'b0;
    end else if (restart_left != 0) begin
        restart_left <= restart_left - 1'b1;
        was_ready <= 1'b0;
    end else if (was_ready && !lock) begin
        restart_left <= 4'hf;
        was_ready <= 1'b0;
    end else if (lock || first_ready_edge) begin
        was_ready <= 1'b1;
    end
end

TMDS_PLL_MOD u_pll(
    .clkout0(clkout0), .lock(pll_lock), .clkin(clkin), .reset(pll_rst),
    .icpsel(icpsel), .lpfres(lpfres), .lpfcap(2'b00)
);
PLL_INIT #(.CLK_PERIOD(20), .MULTI_FAC(37)) u_pll_init(
    .CLKIN(init_clk), .I_RST(init_reset), .O_RST(pll_rst), .PLLLOCK(pll_lock),
    .O_LOCK(init_lock), .ICPSEL(icpsel), .LPFRES(lpfres)
);

wire qualify_reset = init_reset | ~init_lock;
(* ASYNC_REG="TRUE", syn_preserve=1, syn_srlstyle="registers" *)
reg [1:0] lock_sync = 2'b00;
always @(posedge init_clk or posedge qualify_reset) begin
    if (qualify_reset) lock_sync <= 2'b00;
    else lock_sync <= {lock_sync[0],1'b1};
end
reg [16:0] stable_count = 17'd0;
reg stable_done = 1'b0;
// Arm on the same edge that publishes first ready, closing the 20ns gap.
assign first_ready_edge = lock_sync[1] && stable_count == 17'd99999;
always @(posedge init_clk) begin
    if (!lock_sync[1]) begin
        stable_count <= 17'd0;
        stable_done <= 1'b0;
    end else if (!stable_done) begin
        if (stable_count == 17'd99999) stable_done <= 1'b1;
        else stable_count <= stable_count + 1'b1;
    end
end
assign lock = stable_done & lock_sync[1];

// Run the divider throughout acquisition, resetting it with the PLL itself.
// All consumers remain reset until qualified lock, long after /5 is stable.
CLKDIV #(.DIV_MODE("5")) u_div5(
    .HCLKIN(clkout0), .RESETN(~pll_rst), .CALIB(1'b0), .CLKOUT(clkout1)
);
endmodule
