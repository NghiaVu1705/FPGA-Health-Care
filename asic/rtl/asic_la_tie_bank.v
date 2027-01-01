// SPDX-FileCopyrightText: 2026 HealthCare_System Contributors
// SPDX-License-Identifier: Apache-2.0
`timescale 1ns/1ps
`default_nettype none
// =============================================================================
// asic_la_tie_bank.v — Clean Tie-Low Cell Bank for Unused Caravan LA Outputs
// =============================================================================
//
// Drives `la_data_out[127:32]` (96 unused Logic Analyzer outputs) through 96
// independent tie-low outputs so `user_analog_project_wrapper.v` NEVER shorts
// signal pins directly to the `vssd1` metal rail and Magic/Netgen LVS preserves
// all 96 distinct subckt ports cleanly.
//
// Physical L2 implementation (South edge strip): 96 independent
// `sky130_fd_sc_hd__conb_1` `LO` pins (1 per bit) + well taps + decaps.
// =============================================================================
module asic_la_tie_bank (
`ifdef USE_POWER_PINS
    inout  wire        VPWR,
    inout  wire        VGND,
`endif
    output wire [95:0] la_lo_o
);

    assign la_lo_o = 96'd0;

endmodule
`default_nettype wire
