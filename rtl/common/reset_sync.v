// reset_sync.v — bộ đồng bộ reset bất đồng bộ dùng 2-FF
// Nhả reset một cách đồng bộ tại cạnh lên của clk.
// rst_async_n: nối với (pll_lock & button_n)
module reset_sync #(
    parameter STAGES = 2
)(
    input  clk,
    input  rst_async_n,
    output rst_sync_n
);

// Functional contract unchanged: asynchronous assertion, release after STAGES
// local rising edges. Gowin SUG550-2.4E sections 5.13/5.18 document register
// preservation and register-only shift chains. ASYNC_REG records intent;
// it does not establish physical
// placement, recovery/removal closure or MTBF in Gowin.
(* ASYNC_REG = "TRUE", syn_preserve = 1, syn_srlstyle = "registers" *) reg [STAGES-1:0] sync_ff;

always @(posedge clk or negedge rst_async_n) begin
    if (!rst_async_n)
        sync_ff <= {STAGES{1'b0}};
    else
        sync_ff <= {sync_ff[STAGES-2:0], 1'b1};
end

assign rst_sync_n = sync_ff[STAGES-1];

endmodule
