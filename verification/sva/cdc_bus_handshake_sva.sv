// Digital mailbox safety; no claim of lossless updates or analog CDC closure.
module cdc_bus_handshake_sva #(parameter WIDTH=8)(
 input src_clk, dst_clk, link_rst_n,
 input [1:0] src_release, dst_release,
 input src_busy, src_toggle, src_update, pending_valid,
 input [WIDTH-1:0] src_data, src_data_r, pending_data, dst_data,
 input [1:0] req_sync,
 input dst_ack, dst_update, dst_has_data
);
 a_hold: assert property (@(posedge src_clk)
   disable iff (!link_rst_n || !src_release[1]) src_busy |=> $stable(src_data_r));
 a_request: assert property (@(posedge src_clk)
   disable iff (!link_rst_n || !src_release[1]) src_busy |=> $stable(src_toggle));
 a_pending: assert property (@(posedge src_clk)
   disable iff (!link_rst_n || !src_release[1]) src_busy && src_update |=> pending_valid && pending_data == $past(src_data));
 a_capture: assert property (@(posedge dst_clk)
   disable iff (!link_rst_n || !dst_release[1]) req_sync[1] != dst_ack |=> dst_update && dst_data == $past(src_data_r));
 a_no_ghost: assert property (@(posedge dst_clk)
   disable iff (!link_rst_n || !dst_release[1]) req_sync[1] == dst_ack |=> !dst_update && $stable(dst_data));
 a_pulse: assert property (@(posedge dst_clk)
   disable iff (!link_rst_n || !dst_release[1]) dst_update |=> !dst_update);
 a_fresh_only: assert property (@(posedge dst_clk)
   !dst_has_data |-> dst_data == 0);
 a_recovery_zero: assert property (@(posedge dst_clk)
   !dst_release[1] |-> !dst_has_data && !dst_update && dst_data == 0);
 a_source_recovery: assert property (@(posedge src_clk)
   !src_release[1] |-> !src_toggle && !pending_valid);
endmodule
bind cdc_bus_handshake cdc_bus_handshake_sva #(.WIDTH(WIDTH)) u_sva (
 .src_clk(src_clk), .dst_clk(dst_clk), .link_rst_n(link_rst_n),
 .src_release(src_release), .dst_release(dst_release), .src_busy(src_busy),
 .src_toggle(src_toggle), .src_update(src_update), .pending_valid(pending_valid),
 .src_data(src_data), .src_data_r(src_data_r), .pending_data(pending_data),
 .dst_data(dst_data), .req_sync(req_sync), .dst_ack(dst_ack), .dst_update(dst_update),
 .dst_has_data(dst_has_data)
);
