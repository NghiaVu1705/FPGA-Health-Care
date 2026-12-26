`default_nettype none
// Acknowledged coherent DISPLAY snapshot with one pending-latest slot.
// NOT a lossless stream: while a word is in flight, every src_update replaces
// the pending word. When idle, simultaneous update supersedes pending data.
// Each launched word is delivered once, in launch order. The final update is
// eventually delivered if both clocks continue running. Include sequence/epoch
// and ALL related fields in src_data. dst_update means receipt; the display
// owner separately latches at frame boundary.
//
// src_data_r is held through destination capture and two-FF return ack. Only
// single-bit request/ack cross synchronizers. Physical implementation needs a
// reviewed payload delay/skew constraint for the settling interval to capture.
//
// Reset cancellation: either reset asynchronously cancels BOTH halves and the
// pending word, including when either clock is stopped. Only the release
// synchronizers see the combined asynchronous reset. Their final stages reset
// the local functional controls: assertion propagates without a clock; release
// follows two local edges. The first functional operation is on the third
// edge, as before. Source updates during recovery are ignored: the producer
// must send a fresh snapshot after recovery. Wide payload storage is not reset;
// validity hides all old/uninitialized words until a fresh request is captured.
// This reset distribution still needs physical recovery/removal and STA review.
// Functional mode transitions
// use payload epochs, never reset toggle manipulation. Simulation is not MTBF
// or analog metastability evidence.
module cdc_bus_handshake #(parameter WIDTH = 8)(
    input wire src_clk,
    input wire src_rst_n,
    input wire [WIDTH-1:0] src_data,
    input wire src_update,
    input wire dst_clk,
    input wire dst_rst_n,
    output wire [WIDTH-1:0] dst_data,
    output reg dst_update
);
wire link_rst_n = src_rst_n && dst_rst_n;
// Gowin SUG550-2.4E sections 5.13/5.18: preserve the register stages and
// explicitly implement the shift chains as registers. ASYNC_REG is an intent
// marker for other flows, not a claimed Gowin placement/MTBF guarantee.
/* verilator lint_off SYNCASYNCNET */
(* ASYNC_REG = "TRUE", syn_preserve = 1, syn_srlstyle = "registers" *) reg [1:0] src_release, dst_release;
/* verilator lint_on SYNCASYNCNET */
always @(posedge src_clk or negedge link_rst_n)
    if (!link_rst_n) src_release <= 2'b00;
    else src_release <= {src_release[0], 1'b1};
always @(posedge dst_clk or negedge link_rst_n)
    if (!link_rst_n) dst_release <= 2'b00;
    else dst_release <= {dst_release[0], 1'b1};

(* syn_maxfan = 64 *) wire src_local_rst_n = src_release[1];
(* syn_maxfan = 64 *) wire dst_local_rst_n = dst_release[1];

(* syn_preserve = 1 *) reg [WIDTH-1:0] src_data_r;
reg [WIDTH-1:0] pending_data;
reg [WIDTH-1:0] dst_data_storage;
(* syn_maxfan = 32 *) reg dst_has_data;
reg pending_valid;
(* syn_preserve = 1 *) reg src_toggle;
reg dst_ack;
(* ASYNC_REG = "TRUE", syn_preserve = 1, syn_srlstyle = "registers" *) reg [1:0] ack_sync;
(* ASYNC_REG = "TRUE", syn_preserve = 1, syn_srlstyle = "registers" *) reg [1:0] req_sync;
wire src_busy = src_toggle != ack_sync[1];
assign dst_data = dst_has_data ? dst_data_storage : {WIDTH{1'b0}};

// Bound wide payload bank CE fanout (< 64 loads) so Gowin PnR keeps local LUT
// trees instead of promoting mailbox enables onto scarce LW global spines.
(* syn_maxfan = 64 *) wire src_load_en  = src_local_rst_n && !src_busy && (src_update || pending_valid);
(* syn_maxfan = 64 *) wire pend_load_en = src_local_rst_n && src_busy && src_update;
(* syn_maxfan = 64 *) wire dst_load_en  = dst_local_rst_n && (req_sync[1] != dst_ack);

// No asynchronous reset on wide data banks. Every use is guarded by control
// state that is cancelled asynchronously and released in its own clock domain.
always @(posedge src_clk) begin
    if (src_load_en)
        src_data_r <= src_update ? src_data : pending_data;
    if (pend_load_en)
        pending_data <= src_data;
end

always @(posedge src_clk or negedge src_local_rst_n) begin
    if (!src_local_rst_n) begin
        ack_sync <= 2'b00;
        pending_valid <= 1'b0;
        src_toggle <= 1'b0;
    end else begin
        ack_sync <= {ack_sync[0], dst_ack};
        if (!src_busy) begin
            if (src_update || pending_valid) begin
                src_toggle <= ~src_toggle;
                pending_valid <= 1'b0;
            end
        end else if (src_update) begin
            pending_valid <= 1'b1;
        end
    end
end

always @(posedge dst_clk) begin
    if (dst_load_en)
        dst_data_storage <= src_data_r;
end

always @(posedge dst_clk or negedge dst_local_rst_n) begin
    if (!dst_local_rst_n) begin
        req_sync <= 2'b00;
        dst_ack <= 1'b0;
        dst_has_data <= 1'b0;
        dst_update <= 1'b0;
    end else begin
        req_sync <= {req_sync[0], src_toggle};
        dst_update <= 1'b0;
        if (req_sync[1] != dst_ack) begin
            dst_has_data <= 1'b1;
            dst_update <= 1'b1;
            dst_ack <= req_sync[1];
        end
    end
end
endmodule
`default_nettype wire
