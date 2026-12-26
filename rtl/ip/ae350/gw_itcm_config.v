// Embedded ITCM configuration for Gowin RiscV_AE350_SOC (gw_itcm.v)
// ITCM_SIZE 14 => 2^14 x 32-bit words = 64 KB (32 x 2 KB SP BSRAMs)
//
// GowinSynthesis resolves $readmemh paths inside bundled rtl/ip/ae350/gw_itcm.v
// relative to rtl/ip/ae350/, so "../../../firmware/ae350/build" works portably
// in both Gowin IDE GUI (fpga/healthcare_soc.gprj) and CLI (build_gowin.sh)
// across any checkout directory.
//
// Relocated builds: override via a 2-line gw_itcm_config.v placed FIRST in
// `set_option -include_path`. Build scripts MUST fail closed if GowinSynthesis
// emits WARN (EX3988) ("Cannot open file").

`define ITCM_SIZE 14
`ifndef ITCM_INIT_PATH
`define ITCM_INIT_PATH "../../../firmware/ae350/build"
`endif
