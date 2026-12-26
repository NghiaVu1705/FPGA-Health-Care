module reset_sync_tb (
    input clk, rst_async_n,
    output released_2, released_3
);
reset_sync #(.STAGES(2)) u_two (.clk(clk), .rst_async_n(rst_async_n), .rst_sync_n(released_2));
reset_sync #(.STAGES(3)) u_three (.clk(clk), .rst_async_n(rst_async_n), .rst_sync_n(released_3));
endmodule
