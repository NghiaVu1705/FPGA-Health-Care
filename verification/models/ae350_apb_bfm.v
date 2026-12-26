`timescale 1ns/1ps

// ae350_apb_bfm.v - Open-source Verilog-2001 APB3 Master BFM stand-in for
// Gowin RiscV_AE350_SOC Extended APB Slave interface (0xF800_0000).
//
// Compatible with Icarus Verilog 13.0, Verilator 5.050 (-Wall clean), and
// cocotb C+RTL co-simulation (libae350_fw.dylib MMIO hooks drive cmd_* ports).
//
// Protocol:
//   - Standard AMBA APB3 (SETUP cycle: psel=1, penable=0; ACCESS cycle: psel=1,
//     penable=1 until pready=1).
//   - Address, write control, write data, and strobes remain stable throughout
//     SETUP and all wait-state ACCESS cycles.
//   - Single-request command interface: assert cmd_valid while cmd_ready=1 to
//     launch one read or write; rsp_valid pulses for 1 cycle when the transfer
//     completes with rsp_rdata and rsp_slverr captured.

module ae350_apb_bfm (
    input  wire        clk,
    input  wire        rst_n,

    // Host / cocotb command interface
    input  wire        cmd_valid,
    input  wire        cmd_write,
    input  wire [31:0] cmd_addr,
    input  wire [31:0] cmd_wdata,
    input  wire [3:0]  cmd_strb,
    output wire        cmd_ready,
    output reg         rsp_valid,
    output reg  [31:0] rsp_rdata,
    output reg         rsp_slverr,

    // Matching APB3 master ports (mirrors ae350_soc_wrapper)
    output wire        apb_pclk,
    output wire        apb_prstn,
    output reg         apb_psel,
    output reg         apb_penable,
    output reg         apb_pwrite,
    output reg  [31:0] apb_paddr,
    output reg  [31:0] apb_pwdata,
    output reg  [3:0]  apb_pstrb,
    output wire [2:0]  apb_pprot,
    input  wire [31:0] apb_prdata,
    input  wire        apb_pready,
    input  wire        apb_pslverr
);
    localparam [1:0] ST_IDLE   = 2'd0;
    localparam [1:0] ST_SETUP  = 2'd1;
    localparam [1:0] ST_ACCESS = 2'd2;

    reg [1:0] state;

    assign apb_pclk  = clk;
    assign apb_prstn = rst_n;
    assign apb_pprot = 3'b000;
    assign cmd_ready = (state == ST_IDLE);

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state       <= ST_IDLE;
            apb_psel    <= 1'b0;
            apb_penable <= 1'b0;
            apb_pwrite  <= 1'b0;
            apb_paddr   <= 32'd0;
            apb_pwdata  <= 32'd0;
            apb_pstrb   <= 4'd0;
            rsp_valid   <= 1'b0;
            rsp_rdata   <= 32'd0;
            rsp_slverr  <= 1'b0;
        end else begin
            rsp_valid <= 1'b0;
            case (state)
                ST_IDLE: begin
                    apb_psel    <= 1'b0;
                    apb_penable <= 1'b0;
                    if (cmd_valid) begin
                        apb_psel    <= 1'b1;
                        apb_penable <= 1'b0;
                        apb_pwrite  <= cmd_write;
                        apb_paddr   <= cmd_addr;
                        apb_pwdata  <= cmd_wdata;
                        apb_pstrb   <= cmd_write ? cmd_strb : 4'b0000;
                        state       <= ST_SETUP;
                    end
                end

                ST_SETUP: begin
                    apb_psel    <= 1'b1;
                    apb_penable <= 1'b1;
                    state       <= ST_ACCESS;
                end

                ST_ACCESS: begin
                    if (apb_pready) begin
                        apb_psel    <= 1'b0;
                        apb_penable <= 1'b0;
                        rsp_valid   <= 1'b1;
                        rsp_rdata   <= apb_prdata;
                        rsp_slverr  <= apb_pslverr;
                        state       <= ST_IDLE;
                    end
                end

                default: begin
                    apb_psel    <= 1'b0;
                    apb_penable <= 1'b0;
                    state       <= ST_IDLE;
                end
            endcase
        end
    end
endmodule
