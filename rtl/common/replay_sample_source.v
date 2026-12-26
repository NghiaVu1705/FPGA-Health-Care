`default_nettype none
// Fixed-rate ROM source for a visible, continuously running replay.
// The address is presented to a one-edge synchronous ROM. It remains stable
// for at least four clocks before the sample is copied to the output register.
// The receiving queue may reject a sample when full, exactly as for a physical
// source. Queue backpressure must not freeze the acquisition waveform.
module replay_sample_source #(
    parameter integer CLOCK_HZ = 50_000_000,
    parameter integer SAMPLE_HZ = 1000,
    parameter integer ADDRESS_WIDTH = 11
)(
    input wire clk,
    input wire rst_n,
    input wire enable,
    input wire flush,
    input wire [15:0] rom_data,
    output reg [ADDRESS_WIDTH-1:0] rom_addr,
    output reg [15:0] sample_data,
    output reg sample_valid
);
localparam integer PHASE_WIDTH = $clog2(CLOCK_HZ);
localparam [PHASE_WIDTH:0] CLOCK_LIMIT = CLOCK_HZ[PHASE_WIDTH:0];
localparam [PHASE_WIDTH:0] RATE_STEP = SAMPLE_HZ[PHASE_WIDTH:0];
reg [PHASE_WIDTH-1:0] phase;
wire [PHASE_WIDTH:0] phase_next = {1'b0,phase} + RATE_STEP;
wire [PHASE_WIDTH:0] phase_wrapped = phase_next - CLOCK_LIMIT;

always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
        phase<=0; rom_addr<=0; sample_data<=0; sample_valid<=0;
    end else if (flush || !enable) begin
        phase<=0; rom_addr<=0; sample_data<=0; sample_valid<=0;
    end else begin
        sample_valid<=0;
        if (phase_next >= CLOCK_LIMIT) begin
            phase<=phase_wrapped[PHASE_WIDTH-1:0];
            sample_data<=rom_data;
            sample_valid<=1;
            rom_addr<=rom_addr+1'b1;
        end else phase<=phase_next[PHASE_WIDTH-1:0];
    end
end
`ifndef SYNTHESIS
initial begin
    if (CLOCK_HZ < 4 || SAMPLE_HZ < 1 || SAMPLE_HZ > CLOCK_HZ/4)
        $fatal(1,"replay_sample_source requires 1 <= SAMPLE_HZ <= CLOCK_HZ/4");
end
`endif
endmodule
`default_nettype wire
