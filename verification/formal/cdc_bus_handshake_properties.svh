// Inserted only into a run-local copy by run_formal.py. Arbitrary digital
// independent clocks; no source-update spacing or clock fairness assumption.
// Safety covers pending-latest coalescing, not lossless delivery or MTBF.
reg f_src_valid = 0;
reg f_dst_valid = 0;
reg [2:0] f_deliveries = 0;
reg f_received_since_reset = 0;
always @(posedge dst_clk or negedge dst_local_rst_n)
    if (!dst_local_rst_n) f_received_since_reset <= 0;
    else if (req_sync[1] != dst_ack) f_received_since_reset <= 1;
always @(posedge src_clk or negedge link_rst_n)
    if (!link_rst_n) f_src_valid <= 0;
    else f_src_valid <= 1;
always @(posedge dst_clk or negedge link_rst_n)
    if (!link_rst_n) f_dst_valid <= 0;
    else f_dst_valid <= 1;
always @(posedge src_clk) begin
    if (f_src_valid && !src_local_rst_n) begin
        assert(!src_toggle);
        assert(!pending_valid);
        assert(ack_sync == 0);
    end
    if (link_rst_n && f_src_valid && src_release[1] && $past(src_release[1])) begin
        if ($past(src_busy)) begin
            assert(src_data_r == $past(src_data_r));
            assert(src_toggle == $past(src_toggle));
            if ($past(src_update)) begin
                assert(pending_valid);
                assert(pending_data == $past(src_data));
            end
        end else if ($past(src_update || pending_valid)) begin
            assert(src_toggle != $past(src_toggle));
            assert(src_data_r == ($past(src_update) ? $past(src_data) : $past(pending_data)));
            assert(!pending_valid);
        end else begin
            assert(src_toggle == $past(src_toggle));
        end
        cover(src_busy && pending_valid && src_update);
    end
end
always @(posedge dst_clk or negedge link_rst_n)
    if (!link_rst_n) f_deliveries <= 0;
    else if (dst_update && f_deliveries != 7) f_deliveries <= f_deliveries + 1;
always @(posedge dst_clk) begin
    if (f_dst_valid && !dst_local_rst_n) begin
        assert(!dst_update);
        assert(!dst_has_data);
        assert(dst_data == 0);
        assert(req_sync == 0 && !dst_ack);
    end
    if (f_dst_valid) begin
        assert(dst_has_data == f_received_since_reset);
        if (!f_received_since_reset) assert(dst_data == 0);
    end
    if (link_rst_n && f_dst_valid && dst_release[1] && $past(dst_release[1])) begin
        if ($past(req_sync[1] != dst_ack)) begin
            assert(dst_update);
            assert(dst_data == $past(src_data_r));
            assert(dst_ack == $past(req_sync[1]));
        end else begin
            assert(!dst_update);
            assert(dst_data == $past(dst_data));
        end
        if ($past(dst_update)) assert(!dst_update);
        cover(dst_update);
        cover(f_deliveries >= 2);
    end
end
