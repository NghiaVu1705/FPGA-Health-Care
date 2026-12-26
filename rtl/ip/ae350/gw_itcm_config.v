// Embedded ITCM configuration for Gowin RiscV_AE350_SOC (gw_itcm.v)
// ITCM_SIZE 14 => 2^14 x 32-bit words = 64 KB (32 x 2 KB SP BSRAMs)
//
// IMPORTANT: GowinSynthesis resolves $readmemh paths inside encrypted gw_itcm.v
// relative to $IDE/ipcore/RiscV_AE350_SOC/data/, NOT the project CWD. Therefore
// ITCM_INIT_PATH MUST be an absolute directory containing the 4 byte-lane hex
// files: itcm0, itcm1, itcm2, itcm3.
//
// Relocated builds: generate a 2-line gw_itcm_config.v in $BUILD_ROOT/inc and
// place $BUILD_ROOT/inc FIRST in `set_option -include_path`. Build scripts MUST
// fail closed if GowinSynthesis emits WARN (EX3988) ("Cannot open file").

`define ITCM_SIZE 14
`ifndef ITCM_INIT_PATH
`define ITCM_INIT_PATH "/Users/m1/Documents/1/HealthCare_System/firmware/ae350/build"
`endif
